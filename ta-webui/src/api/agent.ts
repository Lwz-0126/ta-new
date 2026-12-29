import { agentBackendMode, demoMode } from "@/config.ts";
import { ApiError } from "@/types/errors.ts";
import type {
  ChatMessage,
  ModelInfo,
  PracticeDiagnosis,
  PracticeEvaluateResult,
  PracticeQuestion,
  PromptInfo,
  RunSummary,
  Session,
  SessionInfo,
  ToolInfo,
  TutorContext,
} from "@/types/index.ts";
import { request, streamSse } from "./client.ts";

export async function createSession(
  courseId?: string | null,
  model?: string | null,
): Promise<Session> {
  if (demoMode && !agentBackendMode) {
    const { createDemoSession } = await import("@/demo/tutor.ts");
    return createDemoSession(courseId);
  }

  return request<Session>("/agent/sessions", {
    method: "POST",
    body: { course_id: courseId ?? null, model: model ?? null },
  });
}

export async function listModels(): Promise<ModelInfo[]> {
  if (demoMode && !agentBackendMode) {
    const { demoModels } = await import("@/demo/agent.ts");
    return demoModels.map((model) => ({ ...model }));
  }

  return request<ModelInfo[]>("/agent/models");
}

export async function listSessions(): Promise<SessionInfo[]> {
  if (demoMode && !agentBackendMode) {
    return [];
  }

  return request<SessionInfo[]>("/agent/sessions");
}

export async function updateSession(
  sessionId: string,
  patch: { title?: string; model?: string },
): Promise<SessionInfo> {
  if (demoMode && !agentBackendMode) {
    return {
      id: sessionId,
      title: patch.title ?? "新会话",
      course_id: null,
      model: patch.model ?? "demo-tutor",
      created_at: new Date().toISOString(),
      updated_at: new Date().toISOString(),
    };
  }

  return request<SessionInfo>(`/agent/sessions/${sessionId}`, {
    method: "PATCH",
    body: patch,
  });
}

export async function renameSession(
  sessionId: string,
  title: string,
): Promise<SessionInfo> {
  return updateSession(sessionId, { title });
}

export async function deleteSession(sessionId: string): Promise<void> {
  if (demoMode && !agentBackendMode) {
    return;
  }

  await request(`/agent/sessions/${sessionId}`, { method: "DELETE" });
}

export async function listMessages(
  sessionId: string,
  context: TutorContext = { courseId: null, unitId: null },
  limit = 200,
  offset = 0,
): Promise<ChatMessage[]> {
  if (demoMode && !agentBackendMode) {
    const { listDemoMessages } = await import("@/demo/tutor.ts");
    return listDemoMessages(sessionId, context).slice(offset, offset + limit);
  }

  return request<ChatMessage[]>(
    `/agent/sessions/${sessionId}/messages?limit=${limit}&offset=${offset}`,
  );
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

function asStatus(value: unknown): number {
  return typeof value === "number" && Number.isInteger(value) && value > 0 ? value : 500;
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
      throw new ApiError(
        asStatus(data.status),
        asString(data.detail) || "模型请求未正常完成",
        [],
        asString(data.code) || undefined,
      );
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

/** 提交一道题目的作答，由后端评估并更新该知识点的掌握度。 */
export async function evaluatePractice(
  sessionId: string,
  payload: { node_id: number; question: string; answer: string; practice_id?: string | null },
): Promise<PracticeEvaluateResult> {
  if (demoMode && !agentBackendMode) {
    return {
      node_id: payload.node_id,
      verdict: "correct",
      feedback: "演示模式模拟评估结果。",
      level: 1,
      level_label: "听过概念",
      evaluations: 1,
    };
  }

  return request<PracticeEvaluateResult>(`/agent/sessions/${sessionId}/practice/evaluate`, {
    method: "POST",
    body: payload,
  });
}

/** 按当前掌握度与错因确定性校准难度，生成一道基于课程正文的练习题。 */
export async function generatePractice(
  sessionId: string,
  payload: { node_id: number; difficulty?: number | null },
): Promise<PracticeQuestion> {
  return request<PracticeQuestion>(`/agent/sessions/${sessionId}/practice/generate`, {
    method: "POST",
    body: payload,
  });
}

/** 单个知识点的错因轨迹、提示层级、先修薄弱点与待答校准题。 */
export async function getDiagnosis(nodeId: number): Promise<PracticeDiagnosis> {
  return request<PracticeDiagnosis>(`/learner/diagnosis/${nodeId}`);
}
