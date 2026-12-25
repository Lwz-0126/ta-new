import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

import {
  createVoice,
  deleteVoice,
  listVoices,
  resetSpeechHealthCache,
  speechHealth,
  synthesize,
  synthesizeStream,
  transcribe,
} from "@/api/speech.ts";
import { voiceLabel } from "@/stores/voice.ts";
import { ApiError } from "@/types/errors.ts";
import { micErrorMessage, speechErrorMessage, voiceErrorMessage } from "@/utils/errors.ts";
import { encodePcm16Wav, wavDurationSeconds } from "@/utils/wav.ts";

describe("api/speech", () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    resetSpeechHealthCache();
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("uploads to /speech/transcribe with the backend file field", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify({ text: "你好，这是语音测试。" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    globalThis.fetch = fetchMock;

    const result = await transcribe(new Blob(["wav"], { type: "audio/wav" }));

    expect(result.text).toBe("你好，这是语音测试。");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/speech/transcribe");
    expect(init?.method).toBe("POST");

    const form = init?.body as FormData;
    expect(form.has("file")).toBe(true);
    expect(form.has("audio")).toBe(false);
    expect((form.get("file") as File).name).toBe("recording.wav");
  });

  it("posts text and format to /speech/tts and returns the audio blob", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(new Blob(["RIFF"], { type: "audio/wav" }), {
        status: 200,
        headers: { "Content-Type": "audio/wav" },
      }),
    );
    globalThis.fetch = fetchMock;

    const audio = await synthesize("你好", { format: "wav" });

    expect(await audio.text()).toBe("RIFF");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/speech/tts");
    const headers = (init?.headers ?? {}) as Record<string, string>;
    expect(headers["Content-Type"]).toBe("application/json");
    expect(init?.body).toBe(JSON.stringify({ text: "你好", format: "wav" }));
  });

  it("streams raw wav bytes from /speech/tts/stream", async () => {
    const body = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.enqueue(new Uint8Array([1, 2, 3]));
        controller.close();
      },
    });
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(body, {
        status: 200,
        headers: { "Content-Type": "audio/wav" },
      }),
    );
    globalThis.fetch = fetchMock;

    const stream = await synthesizeStream("你好");
    const reader = stream.getReader();
    const first = await reader.read();

    expect(Array.from(first.value ?? [])).toEqual([1, 2, 3]);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/speech/tts/stream");
    expect(init?.method).toBe("POST");
    expect(init?.body).toBe(JSON.stringify({ text: "你好" }));
  });

  it("caches /speech/health and maps SPEECH_UNAVAILABLE to a friendly message", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          tts: { ok: true, detail: "ok" },
          asr: { ok: false, detail: "down" },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    globalThis.fetch = fetchMock;

    const first = await speechHealth();
    const second = await speechHealth();

    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(first?.asr.ok).toBe(false);
    expect(second?.tts.ok).toBe(true);

    const unavailable = new ApiError(503, "ASR 服务连不上", [], "SPEECH_UNAVAILABLE");
    expect(speechErrorMessage(unavailable, "asr")).toBe("语音识别服务暂不可用，请稍后再试");
    expect(speechErrorMessage(new ApiError(400, "文本不能为空"), "tts")).toBe("文本不能为空");
  });

  it("maps SPEECH_FAILED to a readable message without leaking upstream detail", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);
    const failed = new ApiError(400, "ASR 返回 500: Internal Server Error", [], "SPEECH_FAILED");

    expect(speechErrorMessage(failed, "asr")).toBe(
      "语音识别失败，请重试（音频可能过短或无法解析）",
    );
    expect(speechErrorMessage(failed, "tts")).toBe("语音合成失败，请稍后再试");
    expect(warn).toHaveBeenCalled();
  });

  it("maps microphone permission errors to Chinese", () => {
    const denied = Object.assign(new Error("Permission denied"), { name: "NotAllowedError" });
    const missing = Object.assign(new Error("Requested device not found"), {
      name: "NotFoundError",
    });

    expect(micErrorMessage(denied)).toBe("麦克风权限被拒绝，请在浏览器设置里允许");
    expect(micErrorMessage(missing)).toBe("没有找到可用的麦克风设备");
    expect(micErrorMessage(new Error("录音失败原因"))).toBe("录音失败原因");
  });

  it("passes reference_id to tts and tts/stream when a voice is selected", async () => {
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockImplementation(() =>
        Promise.resolve(new Response(new Blob(["RIFF"], { type: "audio/wav" }), { status: 200 })),
      );
    globalThis.fetch = fetchMock;

    await synthesize("你好", { referenceId: "xiaojiao" });
    const [, blobInit] = fetchMock.mock.calls[0]!;
    expect(blobInit?.body).toBe(
      JSON.stringify({ text: "你好", format: "wav", reference_id: "xiaojiao" }),
    );

    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        controller.close();
      },
    });
    fetchMock.mockResolvedValueOnce(
      new Response(stream, { status: 200, headers: { "Content-Type": "audio/wav" } }),
    );
    await synthesizeStream("你好", { referenceId: "xiaojiao" });
    const [, streamInit] = fetchMock.mock.calls[1]!;
    expect(streamInit?.body).toBe(JSON.stringify({ text: "你好", reference_id: "xiaojiao" }));
  });

  it("lists, creates and deletes voices through /speech/voices", async () => {
    const json = (body: unknown) =>
      new Response(JSON.stringify(body), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    const fetchMock = vi
      .fn<typeof fetch>()
      .mockResolvedValueOnce(
        json({
          voices: [{ id: "xiaojiao", is_default: true, protected: true }],
          default_id: "xiaojiao",
        }),
      )
      .mockResolvedValueOnce(json({ id: "teacher-01", is_default: false, protected: false }))
      .mockResolvedValueOnce(json({ deleted: true }));
    globalThis.fetch = fetchMock;

    const list = await listVoices();
    expect(list.voices[0]?.id).toBe("xiaojiao");
    expect(list.default_id).toBe("xiaojiao");

    const created = await createVoice({
      id: "teacher-01",
      text: "逐字文本",
      audio: new Blob(["wav"], { type: "audio/wav" }),
    });
    expect(created.id).toBe("teacher-01");

    const deleted = await deleteVoice("teacher-01");
    expect(deleted.deleted).toBe(true);

    const [listUrl, listInit] = fetchMock.mock.calls[0]!;
    expect(listUrl).toBe("/api/speech/voices");
    expect(listInit?.method).toBe("GET");

    const [createUrl, createInit] = fetchMock.mock.calls[1]!;
    expect(createUrl).toBe("/api/speech/voices");
    expect(createInit?.method).toBe("POST");
    const form = createInit?.body as FormData;
    expect(form.get("id")).toBe("teacher-01");
    expect(form.get("text")).toBe("逐字文本");
    expect((form.get("file") as File).name).toBe("voice.wav");

    const [deleteUrl, deleteInit] = fetchMock.mock.calls[2]!;
    expect(deleteUrl).toBe("/api/speech/voices/teacher-01");
    expect(deleteInit?.method).toBe("DELETE");
  });

  it("keeps business detail for voice errors and maps voice labels", () => {
    const warn = vi.spyOn(console, "warn").mockImplementation(() => undefined);

    expect(
      voiceErrorMessage(
        new ApiError(409, "音色名称「demo」已存在，请换一个", [], "SPEECH_VOICE_EXISTS"),
      ),
    ).toBe("音色名称「demo」已存在，请换一个");
    expect(voiceErrorMessage(new ApiError(503, "TTS 连不上", [], "SPEECH_UNAVAILABLE"))).toBe(
      "语音服务暂不可用，请稍后再试",
    );
    expect(voiceErrorMessage(new ApiError(500, "boom", [], "SPEECH_FAILED"))).toBe(
      "音色服务处理失败，请稍后再试",
    );
    expect(warn).toHaveBeenCalled();

    expect(voiceLabel("xiaojiao")).toBe("小教音色");
    expect(voiceLabel("teacher-01")).toBe("teacher-01");
    expect(voiceLabel(null)).toBe("");
  });
});

describe("utils/wav", () => {
  it("writes a valid 16k mono 16bit PCM wav header and samples", () => {
    const buffer = encodePcm16Wav(new Float32Array([0, 0.5, -0.5, 1, -1]), 16_000);
    const view = new DataView(buffer);
    const ascii = (offset: number, length: number) =>
      String.fromCharCode(...new Uint8Array(buffer, offset, length));

    expect(ascii(0, 4)).toBe("RIFF");
    expect(ascii(8, 4)).toBe("WAVE");
    expect(ascii(12, 4)).toBe("fmt ");
    expect(ascii(36, 4)).toBe("data");
    expect(view.getUint32(4, true)).toBe(buffer.byteLength - 8);
    expect(view.getUint16(20, true)).toBe(1);
    expect(view.getUint16(22, true)).toBe(1);
    expect(view.getUint32(24, true)).toBe(16_000);
    expect(view.getUint16(34, true)).toBe(16);
    expect(view.getUint32(40, true)).toBe(10);
    expect(buffer.byteLength).toBe(54);

    expect(view.getInt16(44, true)).toBe(0);
    expect(view.getInt16(46, true)).toBe(16_384);
    expect(view.getInt16(48, true)).toBe(-16_384);
    expect(view.getInt16(50, true)).toBe(32_767);
    expect(view.getInt16(52, true)).toBe(-32_768);
  });

  it("computes duration from wav header and rejects invalid input", () => {
    const oneSecond = encodePcm16Wav(new Float32Array(16_000), 16_000);
    expect(wavDurationSeconds(oneSecond)).toBeCloseTo(1, 5);

    const twoAndHalf = encodePcm16Wav(new Float32Array(40_000), 16_000);
    expect(wavDurationSeconds(twoAndHalf)).toBeCloseTo(2.5, 5);

    expect(wavDurationSeconds(new ArrayBuffer(10))).toBeNull();
    const garbage = new TextEncoder().encode("0123456789abcdefghij0123456789abcdefghij01234567");
    expect(wavDurationSeconds(garbage.buffer as ArrayBuffer)).toBeNull();
  });
});
