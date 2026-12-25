import { defineStore } from "pinia";
import { computed, ref } from "vue";

import { createVoice, deleteVoice, listVoices } from "@/api/speech.ts";
import type { VoiceInfo } from "@/types/index.ts";
import { voiceErrorMessage } from "@/utils/errors.ts";

// 用户手动选择的音色（只存浏览器本地）；没选或选中的已不存在时用后端默认音色
const STORAGE_KEY = "ta.voiceId";

const VOICE_LABELS: Record<string, string> = {
  xiaojiao: "小教音色",
  qingya: "清雅音色",
};

/** 音色的展示名：内置音色用中文名，自定义音色直接用 id。 */
export function voiceLabel(voiceId: string | null | undefined): string {
  if (!voiceId) {
    return "";
  }
  return VOICE_LABELS[voiceId] ?? voiceId;
}

function readStoredVoiceId(): string | null {
  try {
    if (typeof localStorage === "undefined") {
      return null;
    }
    return localStorage.getItem(STORAGE_KEY);
  } catch {
    return null;
  }
}

function writeStoredVoiceId(voiceId: string | null): void {
  try {
    if (typeof localStorage === "undefined") {
      return;
    }
    if (voiceId) {
      localStorage.setItem(STORAGE_KEY, voiceId);
    } else {
      localStorage.removeItem(STORAGE_KEY);
    }
  } catch {
    // localStorage 不可用（隐私模式等）时只在内存里生效
  }
}

export const useVoiceStore = defineStore("voice", () => {
  const voices = ref<VoiceInfo[]>([]);
  const defaultId = ref<string | null>(null);
  const selectedId = ref<string | null>(readStoredVoiceId());
  const loading = ref(false);
  const error = ref<string | null>(null);

  /** 朗读实际使用的音色：null 表示用后端默认音色（不传 reference_id）。 */
  const currentVoiceId = computed<string | null>(() => {
    if (selectedId.value && voices.value.length === 0) {
      // 列表还没加载完：沿用本地记住的选择，后端会校验存在性
      return selectedId.value;
    }
    if (selectedId.value && voices.value.some((voice) => voice.id === selectedId.value)) {
      return selectedId.value;
    }
    return defaultId.value;
  });

  const currentVoiceLabel = computed(() => voiceLabel(currentVoiceId.value) || "默认音色");

  async function load(): Promise<void> {
    loading.value = true;
    error.value = null;
    try {
      const result = await listVoices();
      voices.value = result.voices;
      defaultId.value =
        result.default_id ?? result.voices.find((voice) => voice.is_default)?.id ?? null;
      // 之前选的音色已经不在了（被删）：清掉选择，回退默认音色
      if (selectedId.value && !voices.value.some((voice) => voice.id === selectedId.value)) {
        select(null);
      }
    } catch (cause) {
      error.value = voiceErrorMessage(cause);
    } finally {
      loading.value = false;
    }
  }

  /** 设为当前使用音色；传 null 表示恢复默认音色。 */
  function select(voiceId: string | null): void {
    selectedId.value = voiceId;
    writeStoredVoiceId(voiceId);
  }

  async function create(input: { id: string; text: string; audio: Blob }): Promise<VoiceInfo> {
    const created = await createVoice(input);
    await load();
    return created;
  }

  async function remove(voiceId: string): Promise<void> {
    await deleteVoice(voiceId);
    if (selectedId.value === voiceId) {
      select(null);
    }
    await load();
  }

  return {
    voices,
    defaultId,
    selectedId,
    loading,
    error,
    currentVoiceId,
    currentVoiceLabel,
    load,
    select,
    create,
    remove,
  };
});
