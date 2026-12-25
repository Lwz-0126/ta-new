import { demoMode } from "@/config.ts";
import { ApiError } from "@/types/errors.ts";
import type {
  SpeechFormat,
  SpeechHealth,
  Transcript,
  VoiceDeleted,
  VoiceInfo,
  VoiceList,
} from "@/types/index.ts";
import { request, requestBlob, requestForm, requestStream } from "./client.ts";

export type SpeechProvider = "backend" | "browser";
export type SpeechKind = "tts" | "asr";

// 后端转写本身很快，但远端首次加载模型 / 排队可能较慢，留足余量
const TRANSCRIBE_TIMEOUT_MS = 120_000;
// 后端按 120 字一段串行合成：1500 字实测约 467s，固定 15 分钟覆盖 2000 字上限
const TTS_TIMEOUT_MS = 15 * 60_000;
const HEALTH_TIMEOUT_MS = 15_000;
const HEALTH_TTL_MS = 60_000;

export function speechProvider(): SpeechProvider {
  return demoMode ? "browser" : "backend";
}

function audioFilename(blob: Blob): string {
  const type = blob.type.toLowerCase();
  if (type.includes("wav")) {
    return "recording.wav";
  }
  if (type.includes("webm")) {
    return "recording.webm";
  }
  if (type.includes("ogg")) {
    return "recording.ogg";
  }
  if (type.includes("mpeg") || type.includes("mp3")) {
    return "recording.mp3";
  }
  if (type.includes("mp4") || type.includes("m4a")) {
    return "recording.m4a";
  }
  return "recording.webm";
}

export function transcribe(
  audio: Blob,
  options: { signal?: AbortSignal } = {},
): Promise<Transcript> {
  const form = new FormData();
  // 后端字段名固定是 file（旧代码写的 audio 会 422）
  form.append("file", audio, audioFilename(audio));
  return requestForm<Transcript>("/speech/transcribe", form, {
    signal: options.signal,
    timeoutMs: TRANSCRIBE_TIMEOUT_MS,
  });
}

export function synthesize(
  text: string,
  options: { format?: SpeechFormat; referenceId?: string; signal?: AbortSignal } = {},
): Promise<Blob> {
  const body: Record<string, string> = { text, format: options.format ?? "wav" };
  // 不传 reference_id 时后端用默认音色
  if (options.referenceId) {
    body.reference_id = options.referenceId;
  }
  return requestBlob("/speech/tts", {
    method: "POST",
    body,
    signal: options.signal,
    timeoutMs: TTS_TIMEOUT_MS,
  });
}

/**
 * 流式合成：返回连续的 WAV 字节流（单声道 16bit PCM，头部 44 字节 + 分批 PCM）。
 * 后端边收远端分段音频边转发，前端边读边排队播放；中断/停止由 signal 控制。
 */
export function synthesizeStream(
  text: string,
  options: { referenceId?: string; signal?: AbortSignal } = {},
): Promise<ReadableStream<Uint8Array>> {
  const body: Record<string, string> = { text };
  if (options.referenceId) {
    body.reference_id = options.referenceId;
  }
  return requestStream("/speech/tts/stream", {
    method: "POST",
    body,
    signal: options.signal,
  }).then((response) => {
    if (response.body === null) {
      throw new ApiError(0, "无法读取流式响应");
    }
    return response.body;
  });
}

let cachedHealth: SpeechHealth | null = null;
let healthCheckedAt = 0;
let healthInFlight: Promise<SpeechHealth | null> | null = null;

/**
 * 查后端 `/speech/health`（两个远端的连通性）。
 *
 * 结果缓存 60s：健康检查内部最多要探两个远端，不能每次点击都同步阻塞。
 * 请求失败返回 null，调用方把它当作「未知」，不要直接判死。
 */
export function speechHealth(force = false): Promise<SpeechHealth | null> {
  if (!force && healthCheckedAt > 0 && Date.now() - healthCheckedAt < HEALTH_TTL_MS) {
    return Promise.resolve(cachedHealth);
  }
  if (healthInFlight !== null) {
    return healthInFlight;
  }

  healthInFlight = request<SpeechHealth>("/speech/health", { timeoutMs: HEALTH_TIMEOUT_MS })
    .then((health) => {
      cachedHealth = health;
      return health;
    })
    .catch(() => {
      cachedHealth = null;
      return null;
    })
    .finally(() => {
      healthCheckedAt = Date.now();
      healthInFlight = null;
    });

  return healthInFlight;
}

/** 调用失败后把缓存标记为不可用，后续同类操作直接降级。 */
export function markSpeechUnavailable(kind: SpeechKind): void {
  if (cachedHealth === null) {
    return;
  }
  cachedHealth =
    kind === "tts"
      ? { ...cachedHealth, tts: { ...cachedHealth.tts, ok: false } }
      : { ...cachedHealth, asr: { ...cachedHealth.asr, ok: false } };
  healthCheckedAt = Date.now();
}

/** 仅测试用：清空健康检查缓存。 */
export function resetSpeechHealthCache(): void {
  cachedHealth = null;
  healthCheckedAt = 0;
  healthInFlight = null;
}

export function isSpeechUnavailable(error: unknown): boolean {
  return error instanceof ApiError && error.code === "SPEECH_UNAVAILABLE";
}

// ---- 参考音色管理 ----
const VOICE_TIMEOUT_MS = 30_000;
// 上传注册要等远端编码参考音频（几秒）+ 写盘，留足余量
const VOICE_UPLOAD_TIMEOUT_MS = 120_000;

export function listVoices(): Promise<VoiceList> {
  return request<VoiceList>("/speech/voices", { timeoutMs: VOICE_TIMEOUT_MS });
}

/**
 * 上传参考音频 + 逐字文本，注册一个新的参考音色。
 * audio 需与 text 逐字一致（含标点），前端统一转成 16k 单声道 WAV 再传。
 */
export function createVoice(input: { id: string; text: string; audio: Blob }): Promise<VoiceInfo> {
  const form = new FormData();
  form.append("id", input.id);
  form.append("text", input.text);
  form.append("file", input.audio, "voice.wav");
  return requestForm<VoiceInfo>("/speech/voices", form, { timeoutMs: VOICE_UPLOAD_TIMEOUT_MS });
}

export function deleteVoice(id: string): Promise<VoiceDeleted> {
  return request<VoiceDeleted>(`/speech/voices/${encodeURIComponent(id)}`, {
    method: "DELETE",
    timeoutMs: VOICE_TIMEOUT_MS,
  });
}
