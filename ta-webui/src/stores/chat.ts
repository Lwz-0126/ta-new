import { computed, ref } from "vue";
import { defineStore } from "pinia";

import { createSession, listMessages, streamMessage } from "@/api/agent.ts";
import type { ChatMessage } from "@/types/index.ts";
import { errorMessage } from "@/utils/errors.ts";

const VOICE_KEY = "ta.voice";

function loadVoiceEnabled(): boolean {
  const stored = localStorage.getItem(VOICE_KEY);
  return stored === null ? true : stored === "true";
}

export const useChatStore = defineStore("chat", () => {
  const messages = ref<ChatMessage[]>([]);
  const sessionId = ref<string | null>(null);
  const sending = ref(false);
  const initialized = ref(false);
  const error = ref<string | null>(null);
  const courseId = ref<string | null>(null);
  const unitId = ref<string | null>(null);
  const voiceEnabled = ref(loadVoiceEnabled());
  const toolStatus = ref<string | null>(null);
  let streamController: AbortController | null = null;

  const lastAssistantMessage = computed(() =>
    [...messages.value].reverse().find((message) => message.role === "assistant"),
  );

  async function init(nextCourseId: string | null, nextUnitId: string | null): Promise<void> {
    setContext(nextCourseId, nextUnitId);

    if (initialized.value) {
      return;
    }

    initialized.value = true;
    error.value = null;

    try {
      const created = await createSession(nextCourseId);
      sessionId.value = created.id;
      messages.value = await listMessages(created.id, {
        courseId: nextCourseId,
        unitId: nextUnitId,
      });
    } catch (cause) {
      error.value = errorMessage(cause);
    }
  }

  function setContext(nextCourseId: string | null, nextUnitId: string | null): void {
    courseId.value = nextCourseId;
    unitId.value = nextUnitId;
  }

  function setVoiceEnabled(enabled: boolean): void {
    voiceEnabled.value = enabled;
    localStorage.setItem(VOICE_KEY, String(enabled));
  }

  async function send(text: string): Promise<ChatMessage | null> {
    const content = text.trim();
    if (content.length === 0 || sending.value) {
      return null;
    }

    let currentSessionId = sessionId.value;

    if (currentSessionId === null) {
      try {
        const created = await createSession(courseId.value);
        currentSessionId = created.id;
        sessionId.value = currentSessionId;
      } catch (cause) {
        error.value = errorMessage(cause);
        return null;
      }
    }

    messages.value.push({
      id: crypto.randomUUID(),
      role: "user",
      content,
      created_at: new Date().toISOString(),
    });

    let assistantId: string | null = null;

    sending.value = true;
    error.value = null;
    toolStatus.value = null;
    streamController = new AbortController();

    try {
      await streamMessage(
        currentSessionId,
        content,
        { courseId: courseId.value, unitId: unitId.value },
        {
          onDelta: (chunk) => {
            if (assistantId === null) {
              assistantId = crypto.randomUUID();
              messages.value.push({
                id: assistantId,
                role: "assistant",
                content: "",
                created_at: new Date().toISOString(),
              });
            }
            appendText(assistantId, chunk);
          },
          onToolStarted: () => {
            toolStatus.value = "正在查阅资料…";
          },
          onToolCompleted: () => {
            toolStatus.value = null;
          },
        },
        streamController.signal,
      );
      return assistantId === null ? null : findMessage(assistantId);
    } catch (cause) {
      if (streamController?.signal.aborted) {
        // 主动取消（重置 / 清空会话），不算错误。
        return null;
      }
      error.value = errorMessage(cause);
      if (assistantId !== null) {
        removeMessage(assistantId);
      }
      return null;
    } finally {
      sending.value = false;
      toolStatus.value = null;
      streamController = null;
    }
  }

  function appendText(id: string, chunk: string): void {
    const message = messages.value.find((item) => item.id === id);
    if (message) {
      message.content += chunk;
    }
  }

  function findMessage(id: string): ChatMessage | null {
    return messages.value.find((item) => item.id === id) ?? null;
  }

  function removeMessage(id: string): void {
    messages.value = messages.value.filter((item) => item.id !== id);
  }

  async function reset(): Promise<void> {
    streamController?.abort();
    messages.value = [];
    sessionId.value = null;
    error.value = null;
    initialized.value = false;
    await init(courseId.value, unitId.value);
  }

  function clear(): void {
    streamController?.abort();
    messages.value = [];
    sessionId.value = null;
    sending.value = false;
    initialized.value = false;
    error.value = null;
    courseId.value = null;
    unitId.value = null;
    toolStatus.value = null;
  }

  return {
    messages,
    sessionId,
    sending,
    error,
    courseId,
    unitId,
    voiceEnabled,
    toolStatus,
    lastAssistantMessage,
    init,
    setContext,
    setVoiceEnabled,
    send,
    reset,
    clear,
  };
});
