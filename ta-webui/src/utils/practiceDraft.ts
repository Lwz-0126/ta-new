import { reactive } from "vue";

import type {
  PracticeEvaluateResult,
  PracticeQuestion,
} from "@/types/index.ts";

/** 单个知识点的自测草稿：切单元、刷新页面后仍保留未提交的作答。 */
export interface PracticeDraft {
  question: string;
  answer: string;
  calibrated: PracticeQuestion | null;
  result: PracticeEvaluateResult | null;
  /** 后端校准生成的题面只读，避免学生改动题意后误关联校准记录。 */
  questionLocked: boolean;
}

const STORAGE_PREFIX = "ta.practiceDraft.";
const drafts = new Map<string, PracticeDraft>();

/** 统一包成响应式对象：直接改草稿属性也要立即反映到输入框和结果区。 */
function storeDraft(nodeId: string, draft: PracticeDraft): PracticeDraft {
  const existing = drafts.get(nodeId);
  if (existing === draft) {
    return existing;
  }
  const reactiveDraft = reactive(draft);
  drafts.set(nodeId, reactiveDraft);
  return reactiveDraft;
}
let loaded = false;

function storage(): Storage | null {
  try {
    return typeof sessionStorage === "undefined" ? null : sessionStorage;
  } catch {
    return null;
  }
}

function emptyDraft(question: string): PracticeDraft {
  return { question, answer: "", calibrated: null, result: null, questionLocked: false };
}

function materialize(raw: unknown): PracticeDraft | null {
  if (!raw || typeof raw !== "object") {
    return null;
  }
  const item = raw as Record<string, unknown>;
  const calibrated = item.calibrated && typeof item.calibrated === "object"
    ? (item.calibrated as PracticeQuestion)
    : null;
  return {
    question: typeof item.question === "string" ? item.question : "",
    answer: typeof item.answer === "string" ? item.answer : "",
    calibrated,
    result: item.result && typeof item.result === "object"
      ? (item.result as PracticeEvaluateResult)
      : null,
    questionLocked: item.questionLocked === true || calibrated !== null,
  };
}

function loadAll(): void {
  if (loaded) {
    return;
  }
  loaded = true;
  const store = storage();
  if (!store) {
    return;
  }
  for (let index = 0; index < store.length; index += 1) {
    const key = store.key(index);
    if (!key?.startsWith(STORAGE_PREFIX)) {
      continue;
    }
    const nodeId = key.slice(STORAGE_PREFIX.length);
    if (!/^\d+$/.test(nodeId)) {
      continue;
    }
    try {
      const draft = materialize(JSON.parse(store.getItem(key) ?? ""));
      if (draft) {
        storeDraft(nodeId, draft);
      }
    } catch {
      // 损坏的草稿忽略，不影响其他单元
    }
  }
}

/** 取某个知识点的草稿；首次进入时用默认题目初始化。 */
export function getDraft(nodeId: string | null, defaultQuestion: string): PracticeDraft {
  loadAll();
  if (nodeId === null || !/^\d+$/.test(nodeId)) {
    return emptyDraft(defaultQuestion);
  }
  const existing = drafts.get(nodeId);
  if (existing) {
    if (!existing.question && defaultQuestion) {
      existing.question = defaultQuestion;
    }
    return existing;
  }
  const created = storeDraft(nodeId, emptyDraft(defaultQuestion));
  saveDraft(nodeId, created);
  return created;
}

/** 同步当前草稿到内存与 sessionStorage。 */
export function saveDraft(nodeId: string | null, draft: PracticeDraft): void {
  if (nodeId === null || !/^\d+$/.test(nodeId)) {
    return;
  }
  const current = storeDraft(nodeId, draft);
  const store = storage();
  if (!store) {
    return;
  }
  try {
    store.setItem(
      STORAGE_PREFIX + nodeId,
      JSON.stringify({
        question: current.question,
        answer: current.answer,
        calibrated: current.calibrated,
        result: current.result,
        questionLocked: current.questionLocked,
      }),
    );
  } catch {
    // 禁用存储或超配额时仅保留内存草稿，不影响作答
  }
}

/** 生成校准题成功后替换题目、锁定题面并清空作答栏，防止把旧题答案误判给新题。 */
export function applyGeneratedQuestion(draft: PracticeDraft, item: PracticeQuestion): void {
  draft.question = item.question;
  draft.answer = "";
  draft.calibrated = item;
  draft.result = null;
  draft.questionLocked = true;
}

/** 评估落库后清掉待提交草稿，保留本次评估结果与错因展示。 */
export function applyEvaluationResult(
  draft: PracticeDraft,
  result: PracticeEvaluateResult,
): void {
  draft.result = result;
  draft.calibrated = null;
  draft.answer = "";
}
