<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref } from "vue";

import { synthesize } from "@/api/speech.ts";
import AppIcon from "@/components/ui/AppIcon.vue";
import ErrorBanner from "@/components/ui/ErrorBanner.vue";
import PageHeader from "@/components/ui/PageHeader.vue";
import { blobToWav } from "@/composables/audio.ts";
import { useToastStore } from "@/stores/toast.ts";
import { useVoiceStore, voiceLabel } from "@/stores/voice.ts";
import type { VoiceInfo } from "@/types/index.ts";
import { micErrorMessage, voiceErrorMessage } from "@/utils/errors.ts";
import { wavDurationSeconds } from "@/utils/wav.ts";

const RECORD_MAX_SECONDS = 30;
const VOICE_MIN_SECONDS = 3;
const VOICE_MAX_SECONDS = 30;
const VOICE_MAX_FILE_BYTES = 20 * 1024 * 1024;
const PREVIEW_TEXT = "你好，我是小教，你的课程助教。";
const EXAMPLE_REFERENCE_TEXT =
  "清晨的空气有点凉，胡同口早餐铺的香味飘上来。老板正忙着煎锅贴，油条在锅里滋滋地响。这条路我走了三四年，风一吹，梧桐叶落了又长，日子过得踏实又安稳。";

const voice = useVoiceStore();
const toast = useToastStore();

const nameInput = ref("");
const textInput = ref("");
const audioBlob = ref<Blob | null>(null);
const audioSeconds = ref<number | null>(null);
const audioSource = ref<"file" | "record" | null>(null);
const audioName = ref("");
const formError = ref<string | null>(null);
const saving = ref(false);

const fileInput = ref<HTMLInputElement | null>(null);
const recording = ref(false);
const recordSeconds = ref(0);
const previewingId = ref<string | null>(null);

const namePattern = /^[A-Za-z0-9_-]{1,40}$/;
const usingCustom = computed(() => voice.selectedId !== null);
const durationLabel = computed(() =>
  audioSeconds.value === null ? "" : `${audioSeconds.value.toFixed(1)} 秒`,
);

// ---- 试听：点击时先恢复 AudioContext，避免 await 合成后被浏览器自动播放策略拦截 ----
let previewContext: AudioContext | null = null;
let previewSource: AudioBufferSourceNode | null = null;
let previewController: AbortController | null = null;

function stopPreview(): void {
  previewController?.abort();
  previewController = null;
  if (previewSource !== null) {
    previewSource.onended = null;
    try {
      previewSource.stop();
    } catch {
      // 已经播完的 source 再 stop 会抛错，忽略
    }
    previewSource.disconnect();
    previewSource = null;
  }
  previewingId.value = null;
}

async function preview(item: VoiceInfo): Promise<void> {
  if (previewingId.value === item.id) {
    stopPreview();
    return;
  }
  stopPreview();
  previewingId.value = item.id;
  const controller = new AbortController();
  previewController = controller;
  try {
    if (typeof AudioContext === "undefined") {
      throw new Error("当前浏览器不支持音频播放");
    }
    const context = (previewContext ??= new AudioContext());
    if (context.state === "suspended") {
      void context.resume().catch(() => undefined);
    }
    const blob = await synthesize(PREVIEW_TEXT, {
      referenceId: item.id,
      signal: controller.signal,
    });
    if (controller.signal.aborted) {
      return;
    }
    const buffer = await context.decodeAudioData(await blob.arrayBuffer());
    if (controller.signal.aborted) {
      return;
    }
    const source = context.createBufferSource();
    source.buffer = buffer;
    source.connect(context.destination);
    source.onended = () => {
      if (previewingId.value === item.id) {
        previewingId.value = null;
        previewSource = null;
      }
    };
    previewSource = source;
    source.start();
  } catch (cause) {
    if (!controller.signal.aborted) {
      toast.show(voiceErrorMessage(cause));
    }
    if (previewingId.value === item.id) {
      previewingId.value = null;
    }
  } finally {
    if (previewController === controller) {
      previewController = null;
    }
  }
}

// ---- 参考音频：选择文件 / 现场录制，统一转 16k 单声道 WAV ----
async function acceptAudio(blob: Blob, source: "file" | "record", name: string): Promise<void> {
  formError.value = null;
  const wav = await blobToWav(blob);
  const seconds = wavDurationSeconds(await wav.arrayBuffer());
  if (seconds === null) {
    formError.value = "无法解析这个音频，请换 wav / mp3 / m4a 文件，或直接用页面录制";
    return;
  }
  if (seconds < VOICE_MIN_SECONDS) {
    formError.value = `参考音频太短（${seconds.toFixed(1)} 秒），至少 3 秒，建议 10–30 秒`;
    return;
  }
  if (seconds > VOICE_MAX_SECONDS) {
    formError.value = `参考音频太长（${seconds.toFixed(1)} 秒），最多 30 秒`;
    return;
  }
  audioBlob.value = wav;
  audioSeconds.value = seconds;
  audioSource.value = source;
  audioName.value = name;
}

async function onFileChange(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement;
  const file = input.files?.[0];
  input.value = ""; // 允许重复选同一个文件
  if (!file) {
    return;
  }
  if (file.size > VOICE_MAX_FILE_BYTES) {
    formError.value = "音频文件过大（不超过 20MB），请先裁剪到 30 秒以内";
    return;
  }
  await acceptAudio(file, "file", file.name);
}

let mediaRecorder: MediaRecorder | null = null;
let recordStream: MediaStream | null = null;
let recordChunks: BlobPart[] = [];
let recordTimer: number | null = null;

function stopRecordTracks(): void {
  recordStream?.getTracks().forEach((track) => track.stop());
  recordStream = null;
}

function clearRecordTimer(): void {
  if (recordTimer !== null) {
    window.clearInterval(recordTimer);
    recordTimer = null;
  }
}

async function handleRecorded(blob: Blob): Promise<void> {
  if (blob.size === 0) {
    formError.value = "没有录到声音，请靠近麦克风再试一次";
    return;
  }
  await acceptAudio(blob, "record", "页面录制");
}

function stopRecording(): void {
  clearRecordTimer();
  recording.value = false;
  if (mediaRecorder !== null && mediaRecorder.state !== "inactive") {
    mediaRecorder.stop();
  }
}

async function toggleRecord(): Promise<void> {
  if (recording.value) {
    stopRecording();
    return;
  }
  formError.value = null;
  if (
    typeof navigator.mediaDevices?.getUserMedia !== "function" ||
    typeof MediaRecorder === "undefined"
  ) {
    formError.value = "当前浏览器不支持录音，请改用「选择音频文件」";
    return;
  }
  try {
    recordStream = await navigator.mediaDevices.getUserMedia({
      audio: { echoCancellation: true, noiseSuppression: true },
    });
    const mimeType = MediaRecorder.isTypeSupported("audio/webm;codecs=opus")
      ? "audio/webm;codecs=opus"
      : "";
    const recorder = new MediaRecorder(recordStream, mimeType ? { mimeType } : undefined);
    recordChunks = [];
    recorder.ondataavailable = (event) => {
      if (event.data.size > 0) {
        recordChunks.push(event.data);
      }
    };
    recorder.onstop = () => {
      recordStream?.getTracks().forEach((track) => track.stop());
      recordStream = null;
      void handleRecorded(new Blob(recordChunks, { type: recorder.mimeType || "audio/webm" }));
    };
    mediaRecorder = recorder;
    recorder.start();
    recording.value = true;
    recordSeconds.value = 0;
    recordTimer = window.setInterval(() => {
      recordSeconds.value += 1;
      if (recordSeconds.value >= RECORD_MAX_SECONDS) {
        stopRecording();
      }
    }, 1000);
  } catch (cause) {
    formError.value = micErrorMessage(cause);
    stopRecordTracks();
    recording.value = false;
  }
}

function resetAudio(): void {
  audioBlob.value = null;
  audioSeconds.value = null;
  audioSource.value = null;
  audioName.value = "";
}

function fillExampleText(): void {
  textInput.value = EXAMPLE_REFERENCE_TEXT;
}

function resetForm(): void {
  nameInput.value = "";
  textInput.value = "";
  resetAudio();
}

async function submit(): Promise<void> {
  formError.value = null;
  const id = nameInput.value.trim();
  const text = textInput.value.trim();
  if (!namePattern.test(id)) {
    formError.value = "音色名称只能用字母、数字、- 和 _，最长 40 个字符";
    return;
  }
  if (text.length === 0) {
    formError.value = "请填写与录音一字不差的逐字文本";
    return;
  }
  if (audioBlob.value === null || audioSeconds.value === null) {
    formError.value = "请先录制或选择一个参考音频";
    return;
  }
  saving.value = true;
  try {
    const created = await voice.create({ id, text, audio: audioBlob.value });
    voice.select(created.id);
    resetForm();
    toast.show(`音色「${voiceLabel(created.id)}」已创建并设为当前朗读音色`);
  } catch (cause) {
    formError.value = voiceErrorMessage(cause);
  } finally {
    saving.value = false;
  }
}

function useVoice(id: string): void {
  voice.select(id);
  toast.show(`已切换朗读音色为「${voiceLabel(id)}」`);
}

function restoreDefault(): void {
  voice.select(null);
  toast.show(`已恢复默认音色「${voice.currentVoiceLabel}」`);
}

async function remove(item: VoiceInfo): Promise<void> {
  if (!window.confirm(`确定删除音色「${voiceLabel(item.id)}」？删除后不可恢复。`)) {
    return;
  }
  try {
    if (previewingId.value === item.id) {
      stopPreview();
    }
    await voice.remove(item.id);
    toast.show(`已删除音色「${voiceLabel(item.id)}」`);
  } catch (cause) {
    toast.show(voiceErrorMessage(cause));
  }
}

function voiceNote(id: string): string {
  if (id === "xiaojiao") {
    return "正式助教音色（小教），全站默认朗读音色";
  }
  if (id === "qingya") {
    return "早期占位音色";
  }
  return "自定义音色";
}

onMounted(() => {
  void voice.load();
});

onBeforeUnmount(() => {
  stopPreview();
  if (recording.value) {
    stopRecording();
  }
  clearRecordTimer();
  stopRecordTracks();
  void previewContext?.close().catch(() => undefined);
  previewContext = null;
});
</script>

<template>
  <div class="space-y-6">
    <PageHeader
      eyebrow="Admin / Voice"
      title="音色管理"
      description="试听与切换助教朗读音色，上传自己的参考音频定制专属音色。"
    >
      <template #actions>
        <button
          type="button"
          class="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 disabled:opacity-60"
          :disabled="voice.loading"
          @click="voice.load()"
        >
          刷新
        </button>
      </template>
    </PageHeader>

    <ErrorBanner v-if="voice.error" tone="warning">{{ voice.error }}</ErrorBanner>

    <div
      class="rounded-xl border border-blue-200 bg-blue-50 px-4 py-3 text-xs leading-5 text-blue-800"
    >
      当前朗读音色：<span class="font-semibold">{{ voice.currentVoiceLabel }}</span
      ><span v-if="voice.currentVoiceId">（{{ voice.currentVoiceId }}）</span>。
      <span v-if="usingCustom">已在本机选择自定义音色，只影响这个浏览器。</span>
      <span v-else>使用后端默认音色。</span>
      <button
        v-if="usingCustom"
        type="button"
        class="ml-2 rounded border border-blue-300 bg-white px-2 py-0.5 text-[11px] text-blue-700 transition hover:border-blue-400"
        @click="restoreDefault"
      >
        恢复默认音色
      </button>
    </div>

    <div class="grid gap-4 xl:grid-cols-[1.2fr_1fr]">
      <section class="rounded-2xl border border-slate-200 bg-white p-5 sm:p-6">
        <div class="flex items-center justify-between border-b border-slate-100 pb-3">
          <h2 class="text-sm font-semibold text-slate-900">已注册音色</h2>
          <span class="text-[11px] text-slate-400">{{ voice.voices.length }} 个</span>
        </div>

        <div v-if="voice.loading && voice.voices.length === 0" class="mt-3 space-y-2">
          <div v-for="index in 3" :key="index" class="h-16 animate-pulse rounded-xl bg-slate-100" />
        </div>

        <div v-else-if="voice.voices.length === 0" class="py-10 text-center">
          <AppIcon name="mic" class="mx-auto text-3xl text-slate-300" />
          <p class="mt-2 text-sm text-slate-500">还没有可用音色</p>
          <p class="mt-1 text-xs text-slate-400">可以在右侧上传一段参考音频创建音色</p>
        </div>

        <div v-else class="divide-y divide-slate-100">
          <div v-for="item in voice.voices" :key="item.id" class="py-3 first:pt-4 last:pb-0">
            <div class="flex flex-wrap items-center justify-between gap-2">
              <div class="flex min-w-0 flex-wrap items-center gap-2">
                <AppIcon name="mic" class="text-[18px] text-slate-400" />
                <span class="text-sm font-medium text-slate-900">{{ voiceLabel(item.id) }}</span>
                <code class="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-500">{{
                  item.id
                }}</code>
                <span
                  v-if="item.is_default"
                  class="rounded bg-slate-100 px-1.5 py-0.5 text-[10px] text-slate-500"
                  >默认</span
                >
                <span
                  v-if="item.protected"
                  class="rounded bg-amber-50 px-1.5 py-0.5 text-[10px] text-amber-700"
                  >内置受保护</span
                >
                <span
                  v-if="voice.currentVoiceId === item.id"
                  class="rounded bg-emerald-50 px-1.5 py-0.5 text-[10px] text-emerald-700"
                  >当前使用</span
                >
              </div>
              <div class="flex items-center gap-1.5">
                <button
                  type="button"
                  class="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-[11px] font-medium text-slate-600 transition hover:border-slate-300 disabled:opacity-50"
                  @click="preview(item)"
                >
                  <AppIcon
                    :name="previewingId === item.id ? 'stop_circle' : 'play_arrow'"
                    class="text-[15px]"
                  />
                  {{ previewingId === item.id ? "停止试听" : "试听" }}
                </button>
                <button
                  type="button"
                  class="rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-[11px] font-medium text-slate-600 transition hover:border-slate-300 disabled:opacity-50"
                  :disabled="voice.currentVoiceId === item.id"
                  @click="useVoice(item.id)"
                >
                  {{ voice.currentVoiceId === item.id ? "使用中" : "设为当前" }}
                </button>
                <button
                  type="button"
                  class="rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-[11px] font-medium text-rose-600 transition hover:border-rose-200 disabled:cursor-not-allowed disabled:opacity-40"
                  :disabled="item.protected"
                  :title="item.protected ? '默认音色或内置音色不能删除' : '删除这个自定义音色'"
                  @click="remove(item)"
                >
                  删除
                </button>
              </div>
            </div>
            <p class="mt-1 pl-7 text-[11px] text-slate-400">{{ voiceNote(item.id) }}</p>
          </div>
        </div>
      </section>

      <section class="rounded-2xl border border-slate-200 bg-white p-5 sm:p-6">
        <div class="border-b border-slate-100 pb-3">
          <h2 class="text-sm font-semibold text-slate-900">上传新音色</h2>
          <p class="mt-1 text-[11px] leading-5 text-slate-400">
            准备一段 10–30
            秒的干净人声（单人、安静房间、正常音量、一次念完不剪接），再配上与录音一字不差的逐字文本（含标点）。
          </p>
        </div>

        <form class="mt-4 space-y-4" @submit.prevent="submit">
          <label class="block">
            <span class="text-xs font-medium text-slate-700">音色名称</span>
            <input
              v-model="nameInput"
              type="text"
              maxlength="40"
              placeholder="例如 teacher-01（字母、数字、- 或 _）"
              class="mt-1 w-full rounded-md border border-slate-200 px-3 py-2 text-xs text-slate-800 outline-none transition focus:border-slate-400"
            />
          </label>

          <label class="block">
            <span class="flex items-center justify-between text-xs font-medium text-slate-700">
              <span>逐字文本</span>
              <button
                type="button"
                class="text-[11px] font-normal text-slate-500 underline-offset-2 hover:underline"
                @click="fillExampleText"
              >
                填入示例稿
              </button>
            </span>
            <textarea
              v-model="textInput"
              rows="4"
              placeholder="与录音逐字一致，含标点；对不上不会报错但音色质量会下降"
              class="mt-1 w-full resize-y rounded-md border border-slate-200 px-3 py-2 text-xs leading-5 text-slate-800 outline-none transition focus:border-slate-400"
            />
            <span class="mt-1 block text-[11px] text-slate-400"
              >{{ textInput.trim().length }} 字</span
            >
          </label>

          <div>
            <span class="text-xs font-medium text-slate-700"
              >参考音频（3–30 秒，推荐 10–30 秒）</span
            >
            <div class="mt-1.5 flex flex-wrap items-center gap-2">
              <input
                ref="fileInput"
                type="file"
                accept="audio/*"
                class="hidden"
                @change="onFileChange"
              />
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300"
                @click="fileInput?.click()"
              >
                <AppIcon name="arrow_upward" class="text-[15px]" />
                选择音频文件
              </button>
              <button
                type="button"
                class="inline-flex items-center gap-1 rounded-md border px-2.5 py-1.5 text-xs font-medium transition"
                :class="
                  recording
                    ? 'border-rose-200 bg-rose-50 text-rose-600'
                    : 'border-slate-200 bg-white text-slate-600 hover:border-slate-300'
                "
                @click="toggleRecord"
              >
                <AppIcon :name="recording ? 'stop_circle' : 'mic'" class="text-[15px]" />
                {{ recording ? `停止录制（${recordSeconds}s）` : "现场录制" }}
              </button>
            </div>

            <div
              v-if="audioBlob !== null && audioSeconds !== null"
              class="mt-2 flex items-center gap-2 rounded-md border border-emerald-200 bg-emerald-50 px-3 py-2 text-[11px] text-emerald-700"
            >
              <AppIcon name="check_circle" class="text-[15px]" />
              <span
                >已就绪：{{ audioName }} · {{ durationLabel }} · 16k 单声道 WAV{{
                  audioSource === "record" ? "（页面录制）" : ""
                }}</span
              >
              <button
                type="button"
                class="ml-auto text-emerald-600 underline-offset-2 hover:underline"
                @click="resetAudio"
              >
                移除
              </button>
            </div>
            <p v-else class="mt-2 text-[11px] leading-5 text-slate-400">
              支持网页现场录制（最长 30 秒自动结束）或选择 wav / mp3 / m4a
              文件；上传前会在浏览器里统一转成 16k 单声道 WAV。
            </p>
          </div>

          <ErrorBanner v-if="formError" tone="warning">{{ formError }}</ErrorBanner>

          <button
            type="submit"
            class="w-full rounded-md bg-slate-900 px-3 py-2 text-xs font-medium text-white transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
            :disabled="saving || recording"
          >
            {{ saving ? "正在上传并编码音色…" : "创建音色" }}
          </button>
          <p class="text-[11px] text-slate-400">
            创建成功后会自动设为当前朗读音色；首次试听需等待几秒编码。
          </p>
        </form>
      </section>
    </div>
  </div>
</template>
