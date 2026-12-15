import { agentBackendMode, demoMode } from "@/config.ts";
import { ApiError } from "@/types/errors.ts";
import type {
  ChatMessage,
  PromptInfo,
  RunSummary,
  Session,
  ToolInfo,
  TutorContext,
} from "@/types/index.ts";
import { request, streamSse } from "./client.ts";

export async function createSession(courseId?: string | null): Promise<Session> {
  if (demoMode && !agentBackendMode) {
    const { createDemoSession } = await import("@/demo/tutor.ts");
    return createDemoSession(courseId);
  }

  return request<Session>("/agent/sessions", {
    method: "POST",
    body: { course_id: courseId ?? null },
  });
}

export async function listMessages(
  sessionId: string,
  context: TutorContext = { courseId: null, unitId: null },
): Promise<ChatMessage[]> {
  if (demoMode && !agentBackendMode) {
    const { listDemoMessages } = await import("@/demo/tutor.ts");
    return listDemoMessages(sessionId, context);
  }

  return request<ChatMessage[]>(`/agent/sessions/${sessionId}/messages`);
}

export interface StreamHandlers {
  onDelta?: (text: string) => void;
  onToolStarted?: (tool: string) => void;
  onToolCompleted?: (tool: string) => void;
  onCompleted?: (run: RunSummary) => void;
}

function asString(value: unknown): string {
  return typeof value === "string" ? value : "";
}

export async function streamMessage(
  sessionId: string,
  text: string,
  context: TutorContext,
  handlers: StreamHandlers,
  signal?: AbortSignal,
): Promise<void> {
  if (demoMode && !agentBackendMode) {
    const { sendDemoMessage } = await import("@/demo/tutor.ts");
    const reply = await sendDemoMessage(sessionId, text, context);
    handlers.onDelta?.(reply.message.content);
    return;
  }

  for await (const ev of streamSse(`/agent/sessions/${sessionId}/messages/stream`, {
    body: { text, unit_id: context.unitId },
    signal,
  })) {
    const data = JSON.parse(ev.data) as Record<string, unknown>;
    if (ev.event === "message.delta") {
      handlers.onDelta?.(asString(data.text));
    } else if (ev.event === "tool.started") {
      handlers.onToolStarted?.(asString(data.tool));
    } else if (ev.event === "tool.completed") {
      handlers.onToolCompleted?.(asString(data.tool));
    } else if (ev.event === "run.completed") {
      handlers.onCompleted?.(data as unknown as RunSummary);
    } else if (ev.event === "error") {
      throw new ApiError(0, asString(data.detail) || "模型请求未正常完成");
    }
  }
}

export async function listRuns(sessionId: string): Promise<RunSummary[]> {
  if (demoMode && !agentBackendMode) {
    return [];
  }

  return request<RunSummary[]>(`/agent/sessions/${sessionId}/runs`);
}

export async function listTools(): Promise<ToolInfo[]> {
  if (demoMode && !agentBackendMode) {
    const { demoTools } = await import("@/demo/agent.ts");
    return demoTools.map((tool) => ({ ...tool }));
  }

  return request<ToolInfo[]>("/agent/tools");
}

export async function listPrompts(): Promise<PromptInfo[]> {
  if (demoMode && !agentBackendMode) {
    const { demoPrompts } = await import("@/demo/agent.ts");
    return demoPrompts.map((prompt) => ({ ...prompt }));
  }

  return request<PromptInfo[]>("/agent/prompts");
}
