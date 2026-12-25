import { encodePcm16Wav } from "@/utils/wav.ts";

// 云端 ASR 内部也是 16k 单声道，浏览器端先转好可避免 webm/opus 解码兼容问题
export const TARGET_SAMPLE_RATE = 16_000;

type AudioContextConstructor = new () => AudioContext;

interface AudioWindow {
  AudioContext?: AudioContextConstructor;
  webkitAudioContext?: AudioContextConstructor;
}

function getAudioContextConstructor(): AudioContextConstructor | null {
  if (typeof window === "undefined") {
    return null;
  }
  const audioWindow = window as unknown as AudioWindow;
  return audioWindow.AudioContext ?? audioWindow.webkitAudioContext ?? null;
}

async function decodeToMono(
  blob: Blob,
  Context: AudioContextConstructor,
): Promise<AudioBuffer | null> {
  const context = new Context();
  try {
    const decoded = await context.decodeAudioData(await blob.arrayBuffer());
    if (decoded.numberOfChannels === 1 && decoded.sampleRate === TARGET_SAMPLE_RATE) {
      return decoded;
    }

    // 用 OfflineAudioContext 完成下混与重采样
    const length = Math.max(1, Math.ceil(decoded.duration * TARGET_SAMPLE_RATE));
    const offline = new OfflineAudioContext(1, length, TARGET_SAMPLE_RATE);
    const source = offline.createBufferSource();
    source.buffer = decoded;
    source.connect(offline.destination);
    source.start();
    return await offline.startRendering();
  } finally {
    void context.close().catch(() => undefined);
  }
}

/**
 * 把 MediaRecorder 录出的音频（通常是 webm/opus）转成 16k 单声道 WAV。
 * 浏览器不支持解码时原样返回，让后端/ASR 自行尝试。
 */
export async function blobToWav(blob: Blob): Promise<Blob> {
  if (blob.size === 0 || typeof OfflineAudioContext === "undefined") {
    return blob;
  }
  const Constructor = getAudioContextConstructor();
  if (Constructor === null) {
    return blob;
  }

  try {
    const rendered = await decodeToMono(blob, Constructor);
    if (rendered === null) {
      return blob;
    }
    const wav = encodePcm16Wav(rendered.getChannelData(0), rendered.sampleRate);
    return new Blob([wav], { type: "audio/wav" });
  } catch (cause) {
    // 解码失败（常见于极短录音）时退回原始 blob，保留日志便于排障
    console.warn("[speech] blobToWav failed, fallback to original blob", cause);
    return blob;
  }
}
