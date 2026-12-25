import { onBeforeUnmount, ref } from "vue";

import {
  isSpeechUnavailable,
  markSpeechUnavailable,
  speechHealth,
  speechProvider,
  synthesizeStream,
} from "@/api/speech.ts";
import { useVoiceStore } from "@/stores/voice.ts";
import { ApiError } from "@/types/errors.ts";
import { speechErrorMessage } from "@/utils/errors.ts";
import {
  concatBytes,
  parseWavHeader,
  pcm16ToSamples,
  type PcmFormat,
} from "@/utils/streamAudio.ts";

const MAX_SPEAK_LENGTH = 1_500;
// 流式 PCM 块到齐后最早多久开播：留一点调度余量，避免 start 时间落在当前时刻之后太紧
const FIRST_CHUNK_LEAD_SECONDS = 0.05;
const NEXT_CHUNK_LEAD_SECONDS = 0.01;

function plainText(markdown: string): string {
  return (
    markdown
      .replace(/```[\s\S]*?```/g, " ")
      .replace(/[#>*_`|~-]/g, " ")
      // 表情符号 TTS 读不好，还可能拖慢合成，直接去掉
      .replace(/[\p{Extended_Pictographic}\uFE0F\u200D]/gu, " ")
      .replace(/\s+/g, " ")
      .trim()
      .slice(0, MAX_SPEAK_LENGTH)
  );
}

function canSpeakInBrowser(): boolean {
  return typeof window !== "undefined" && "speechSynthesis" in window;
}

/** 音频解码 / 播放失败（区别于接口错误） */
class PlaybackError extends Error {}

/** 可被 signal 中断的等待（等最后几块音频播完）。 */
function waitWithSignal(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve, reject) => {
    if (signal.aborted) {
      reject(new Error("aborted"));
      return;
    }
    const timer = window.setTimeout(() => {
      signal.removeEventListener("abort", handleAbort);
      resolve();
    }, ms);
    function handleAbort(): void {
      window.clearTimeout(timer);
      reject(new Error("aborted"));
    }
    signal.addEventListener("abort", handleAbort, { once: true });
  });
}

export function useTts() {
  const voice = useVoiceStore();
  const playingId = ref<string | null>(null);
  const loadingId = ref<string | null>(null);
  const error = ref<string | null>(null);
  // null 表示健康状态未知，不因此拦住用户
  const ttsAvailable = ref<boolean | null>(null);

  let context: AudioContext | null = null;
  let activeSources: AudioBufferSourceNode[] = [];
  let controller: AbortController | null = null;

  if (speechProvider() === "backend") {
    void speechHealth().then((health) => {
      ttsAvailable.value = health === null ? null : health.tts.ok;
    });
  }

  function ensureAudioContext(): AudioContext | null {
    if (typeof window === "undefined" || typeof window.AudioContext === "undefined") {
      return null;
    }
    context ??= new window.AudioContext();
    return context;
  }

  function cleanupPlayback(): void {
    for (const source of activeSources) {
      source.onended = null;
      try {
        source.stop();
      } catch {
        // 已经播完的 source 再 stop 会抛错，忽略
      }
      source.disconnect();
    }
    activeSources = [];
  }

  function stop(): void {
    controller?.abort();
    controller = null;
    cleanupPlayback();
    if (canSpeakInBrowser()) {
      window.speechSynthesis.cancel();
    }
    playingId.value = null;
    loadingId.value = null;
  }

  function speakInBrowser(id: string, text: string): void {
    if (!canSpeakInBrowser()) {
      error.value = "当前浏览器不支持语音合成";
      return;
    }

    stop();
    const utterance = new SpeechSynthesisUtterance(text);
    utterance.lang = "zh-CN";
    utterance.rate = 1;
    utterance.onend = () => {
      if (playingId.value === id) {
        playingId.value = null;
      }
    };
    utterance.onerror = () => {
      error.value = "语音合成失败";
      playingId.value = null;
    };

    playingId.value = id;
    window.speechSynthesis.speak(utterance);
  }

  /**
   * 播放一条流式 WAV：逐块解析 16bit PCM，转成 AudioBuffer 依次排到
   * WebAudio 的播放时间线上（不重新解码 WAV，也不等整段下完）。
   * 返回时最后一块音频已经播完；被 abort 时抛错，由外层按 signal 判断忽略。
   */
  async function playStream(
    stream: ReadableStream<Uint8Array>,
    signal: AbortSignal,
    onStart: () => void,
  ): Promise<void> {
    const audioContext = ensureAudioContext();
    if (audioContext === null) {
      throw new PlaybackError();
    }
    if (audioContext.state === "suspended") {
      try {
        await audioContext.resume();
      } catch {
        throw new PlaybackError();
      }
    }

    const reader = stream.getReader();
    const handleAbort = (): void => {
      cleanupPlayback();
      void reader.cancel().catch(() => undefined);
    };
    signal.addEventListener("abort", handleAbort, { once: true });

    let headerBuffer: Uint8Array = new Uint8Array(0);
    let format: PcmFormat | null = null;
    let leftover: Uint8Array = new Uint8Array(0);
    let nextStart = 0;
    let started = false;

    try {
      for (;;) {
        const { done, value } = await reader.read();
        if (done) {
          break;
        }
        if (signal.aborted) {
          throw new Error("aborted");
        }
        let chunk = value;
        if (format === null) {
          // 头部可能被拆在多个网络块里，攒够能解析出 fmt/data 再继续
          headerBuffer = concatBytes(headerBuffer, chunk);
          const header = parseWavHeader(headerBuffer);
          if (header === null) {
            if (headerBuffer.length > 4096) {
              throw new PlaybackError();
            }
            continue;
          }
          format = header.format;
          chunk = headerBuffer.subarray(header.dataOffset);
          headerBuffer = new Uint8Array(0);
          if (chunk.length === 0) {
            continue;
          }
        }
        if (leftover.length > 0) {
          chunk = concatBytes(leftover, chunk);
          leftover = new Uint8Array(0);
        }
        const { samples, rest } = pcm16ToSamples(chunk);
        leftover = rest;
        if (samples.length === 0) {
          continue;
        }

        const buffer = audioContext.createBuffer(1, samples.length, format.sampleRate);
        buffer.getChannelData(0).set(samples);
        const source = audioContext.createBufferSource();
        source.buffer = buffer;
        source.connect(audioContext.destination);
        const lead = started ? NEXT_CHUNK_LEAD_SECONDS : FIRST_CHUNK_LEAD_SECONDS;
        const startAt = Math.max(audioContext.currentTime + lead, nextStart);
        source.start(startAt);
        nextStart = startAt + buffer.duration;
        activeSources.push(source);
        source.onended = () => {
          const index = activeSources.indexOf(source);
          if (index !== -1) {
            activeSources.splice(index, 1);
          }
          source.disconnect();
        };
        if (!started) {
          // 第一块真正排进播放队列时才切到「停止朗读」状态
          started = true;
          onStart();
        }
      }

      if (!started || format === null) {
        throw new PlaybackError();
      }
      if (signal.aborted) {
        throw new Error("aborted");
      }
      const remainingMs = Math.max(0, (nextStart - audioContext.currentTime) * 1000);
      if (remainingMs > 0) {
        await waitWithSignal(remainingMs, signal);
      }
    } finally {
      signal.removeEventListener("abort", handleAbort);
      try {
        reader.releaseLock();
      } catch {
        // 流被中断时可能仍有悬挂的读取，忽略释放失败
      }
    }
  }

  async function speak(id: string, markdown: string): Promise<void> {
    if (playingId.value === id || loadingId.value === id) {
      stop();
      return;
    }

    const text = plainText(markdown);
    if (text.length === 0) {
      return;
    }

    stop();
    error.value = null;

    if (speechProvider() === "browser") {
      speakInBrowser(id, text);
      return;
    }

    // 云端 TTS 已知不可用时优先降级到浏览器朗读，避免白等一次失败请求
    if (ttsAvailable.value === false) {
      if (canSpeakInBrowser()) {
        speakInBrowser(id, text);
        error.value = "云端语音合成暂不可用，已切换为浏览器朗读";
        return;
      }
      error.value = "语音合成服务暂不可用，请稍后再试";
      return;
    }

    const audioContext = ensureAudioContext();
    if (audioContext === null) {
      if (canSpeakInBrowser()) {
        speakInBrowser(id, text);
        error.value = "当前浏览器不支持流式音频播放，已切换为浏览器朗读";
        return;
      }
      error.value = "当前浏览器不支持语音播放";
      return;
    }
    // 在用户点击的同步阶段恢复 AudioContext，避免被浏览器自动播放策略拦截
    if (audioContext.state === "suspended") {
      void audioContext.resume().catch(() => undefined);
    }

    loadingId.value = id;
    const myController = new AbortController();
    controller = myController;
    const signal = myController.signal;

    try {
      const stream = await synthesizeStream(text, {
        signal,
        referenceId: voice.currentVoiceId ?? undefined,
      });
      await playStream(stream, signal, () => {
        if (loadingId.value === id) {
          loadingId.value = null;
          playingId.value = id;
        }
      });
      if (!signal.aborted && playingId.value === id) {
        playingId.value = null;
      }
    } catch (cause) {
      if (signal.aborted) {
        return;
      }
      cleanupPlayback();
      if (isSpeechUnavailable(cause)) {
        ttsAvailable.value = false;
        markSpeechUnavailable("tts");
        playingId.value = null;
        loadingId.value = null;
        if (canSpeakInBrowser()) {
          speakInBrowser(id, text);
          error.value = "云端语音合成暂不可用，已切换为浏览器朗读";
          return;
        }
      }
      error.value =
        cause instanceof PlaybackError ? "音频播放失败" : speechErrorMessage(cause, "tts");
      if (cause instanceof ApiError && cause.code === "SPEECH_VOICE_NOT_FOUND") {
        // 记住的音色已被删除：清掉本地选择，下次朗读回到默认音色
        voice.select(null);
      }
      playingId.value = null;
      loadingId.value = null;
    } finally {
      if (controller === myController) {
        controller = null;
        loadingId.value = null;
      }
    }
  }

  onBeforeUnmount(stop);

  return { playingId, loadingId, error, speak, stop };
}
