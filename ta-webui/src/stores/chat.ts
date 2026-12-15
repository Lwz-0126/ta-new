import { computed, ref } from "vue";
import { defineStore } from "pinia";

import {
  createSession,
  deleteSession,
  listMessages,
  listRuns,
  listSessions,
  renameSession,
  streamMessage,
} from "@/api/agent.ts";
import { agentBackendMode } from "@/config.ts";
import {
  ApiError,
  type ChatMessage,
  type RunSummary,
  type SessionInfo,
} from "@/types/index.ts";
import { errorMessage } from "@/utils/errors.ts";

const VOICE_KEY = "ta.voice";
const SESSION_KEY = "ta.chatSession";

function loadVoiceEnabled(): boolean {
  const stored = localStorage.getItem(VOICE_KEY);
  return stored === null ? true : stored === "true";
}

function loadSessionId(): string | null {
  return agentBackendMode ? localStorage.getItem(SESSION_KEY) : null;
}

function saveSessionId(id: string | null): void {
  if (id === null) {
    localStorage.removeItem(SESSION_KEY);
  } else {
    localStorage.setItem(SESSION_KEY, id);
  }
}

export const useChatStore = defineStore("chat", () => {
  const messages = ref<ChatMessage[]>([]);
  const sessions = ref<SessionInfo[]>([]);
  const sessionId = ref<string | null>(loadSessionId());
  const sending = ref(false);
  const initialized = ref(false);
  const error = ref<string | null>(null);
  const courseId = ref<string | null>(null);
  const unitId = ref<string | null>(null);
  const voiceEnabled = ref(loadVoiceEnabled());
  const toolStatus = ref<string | null>(null);
  const runsById = ref(new Map<string, RunSummary>());
  let streamController: AbortController | null = null;

  const lastAssistantMessage = computed(() =>
    [...messages.value].reverse().find((message) => message.role === "assistant"),
  );

  function attachRuns(): void {
    for (const message of messages.value) {
      if (message.role === "assistant" && message.run_id) {
        message.run = runsById.value.get(message.run_id) ?? null;
      }
    }
  }

  async function loadRuns(sessionId: string): Promise<void> {
    runsById.value = new Map();
    try {
      const runs = await listRuns(sessionId);
      runsById.value = new Map(runs.map((run) => [run.id, run]));
    } catch {
      // 运行统计可选，加载失败不影响消息展示。
    }
    attachRuns();
  }

  async function loadSessions(): Promise<void> {
    sessions.value = await listSessions();
  }

  async function renameCurrentSession(title: string): Promise<void> {
    if (sessionId.value === null) {
      return;
    }
    const updated = await renameSession(sessionId.value, title);
    const index = sessions.value.findIndex((item) => item.id === updated.id);
    if (index >= 0) {
      sessions.value[index] = updated;
    }
  }

  async function deleteById(id: string): Promise<void> {
    await deleteSession(id);
    sessions.value = sessions.value.filter((item) => item.id !== id);
    if (sessionId.value === id) {
      clear();
    }
  }

  async function init(nextCourseId: string | null, nextUnitId: string | null): Promise<void> {
    setContext(nextCourseId, nextUnitId);

    if (initialized.value) {
      return;
    }

    initialized.value = true;
    error.value = null;

    const context = { courseId: nextCourseId, unitId: nextUnitId };

    try {
      // 后端模式下刷新页面时优先恢复上一个会话；会话不属于当前用户或被删除时，
      // 后端返回 AGENT_SESSION_NOT_FOUND，这里自动新建，不把错误抛给页面。
      const stored = loadSessionId();
      if (stored !== null) {
        try {
          messages.value = await listMessages(stored, context);
          await loadRuns(stored);
          sessionId.value = stored;
          return;
        } catch (cause) {
          if (!(cause instanceof ApiError && cause.code === "AGENT_SESSION_NOT_FOUND")) {
            throw cause;
          }
          saveSessionId(null);
          sessionId.value = null;
        }
      }

      const created = await createSession(nextCourseId);
      sessionId.value = created.id;
      saveSessionId(agentBackendMode ? created.id : null);
      messages.value = await listMessages(created.id, context);
      await loadRuns(created.id);
    } catch (cause) {
      error.value = errorMessage(cause);
      // 初始化失败不能把 store 锁死在 initialized=true，否则网络恢复后也无法重试。
      initialized.value = false;
    }
  }

  function setContext(nextCourseId: string | null, nextUnitId: string | null): void {
    courseId.value = nextCourseId;
    unitId.value = nextUnitId;
  }

  async function switchContext(
    nextCourseId: string | null,
    nextUnitId: string | null,
  ): Promise<void> {
    // 后端会话在创建时绑定 course_id，换课后必须新建会话，否则提示词仍按旧课程运行。
    const courseChanged = nextCourseId !== courseId.value;
    setContext(nextCourseId, nextUnitId);
    if (courseChanged) {
      await reset();
    }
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
        saveSessionId(agentBackendMode ? currentSessionId : null);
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
          onToolStarted: (tool) => {
            toolStatus.value =
              tool === "search_course_materials"
                ? "正在查阅课程资料…"
                : `正在调用 ${tool}…`;
          },
          onToolCompleted: () => {
            toolStatus.value = null;
          },
          onCompleted: (run) => {
            runsById.value.set(run.id, run);
            if (assistantId !== null) {
              const message = findMessage(assistantId);
              if (message) {
                message.run = run;
              }
            }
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
    saveSessionId(null);
    error.value = null;
    initialized.value = false;
    await init(courseId.value, unitId.value);
  }

  function clear(): void {
    streamController?.abort();
    messages.value = [];
    sessions.value = [];
    sessionId.value = null;
    saveSessionId(null);
    sending.value = false;
    initialized.value = false;
    error.value = null;
    courseId.value = null;
    unitId.value = null;
    toolStatus.value = null;
  }

  return {
    messages,
    sessions,
    sessionId,
    sending,
    error,
    courseId,
    unitId,
    voiceEnabled,
    toolStatus,
    lastAssistantMessage,
    loadSessions,
    renameCurrentSession,
    deleteById,
    init,
    setContext,
    switchContext,
    setVoiceEnabled,
    send,
    reset,
    clear,
  };
});
