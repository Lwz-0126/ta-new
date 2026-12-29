import { nextTick, watch } from "vue";
import { afterEach, describe, expect, it, vi } from "vite-plus/test";

vi.mock("@/config.ts", () => ({
  apiBaseUrl: "/api",
  demoMode: false,
  agentBackendMode: true,
}));

import { evaluatePractice, generatePractice, getDiagnosis } from "@/api/agent.ts";
import { setAuthToken } from "@/api/client.ts";
import {
  applyEvaluationResult,
  applyGeneratedQuestion,
  getDraft,
  saveDraft,
} from "@/utils/practiceDraft.ts";

describe("api/agent adaptive practice", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    setAuthToken(null);
    vi.restoreAllMocks();
  });

  it("submits an answer with practice_id and returns mastery, misconception and remediation", async () => {
    setAuthToken("jwt-123");
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          node_id: 12,
          verdict: "incorrect",
          feedback: "数组是连续存储，不是链式存储。",
          level: 1,
          level_label: "听过概念",
          evaluations: 2,
          misconception: "混淆了连续存储与链式存储",
          error_tags: [{ tag: "概念混淆", count: 1 }],
          hint_level: 2,
          remediation: {
            suggestion: "建议先回溯补强前置知识点：线性表。",
            confirmation_needed: false,
            weak_prerequisites: [{ node_id: 3, title: "线性表", level: 1, reason: "掌握度 1/5" }],
          },
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    globalThis.fetch = fetchMock;

    const result = await evaluatePractice("sess-1", {
      node_id: 12,
      question: "数组如何存储？",
      answer: "用指针串联",
      practice_id: "p-1",
    });

    expect(result).toMatchObject({
      verdict: "incorrect",
      level: 1,
      misconception: "混淆了连续存储与链式存储",
      hint_level: 2,
    });
    expect(result.remediation?.weak_prerequisites[0]?.title).toBe("线性表");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url as string).toContain("/agent/sessions/sess-1/practice/evaluate");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      node_id: 12,
      question: "数组如何存储？",
      answer: "用指针串联",
      practice_id: "p-1",
    });
  });

  it("generates a calibrated question from the backend", async () => {
    setAuthToken("jwt-123");
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          id: "p-1",
          node_id: 12,
          course_id: "1",
          question: "连续存储为什么能 O(1) 访问？",
          difficulty: 1,
          focus: "下标寻址",
          calibration_reason: "上次判定「有误」且存在未消化错因，降一级聚焦巩固",
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    globalThis.fetch = fetchMock;

    const result = await generatePractice("sess-1", { node_id: 12 });
    expect(result).toMatchObject({ id: "p-1", difficulty: 1, focus: "下标寻址" });
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url as string).toContain("/agent/sessions/sess-1/practice/generate");
    expect(JSON.parse(init?.body as string)).toEqual({ node_id: 12 });
  });

  it("reads the diagnosis trail for a single knowledge node", async () => {
    setAuthToken("jwt-123");
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          node_id: 12,
          title: "数组",
          level: 1,
          level_label: "听过概念",
          evaluations: 1,
          last_verdict: "partial",
          error_tags: [{ tag: "步骤不完整", count: 1 }],
          last_misconception: "漏了下标寻址",
          hint_level: 1,
          last_answer_at: null,
          prerequisites: [{ node_id: 3, title: "线性表", level: 0, reason: "尚未评估" }],
          pending_question: null,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    globalThis.fetch = fetchMock;

    const result = await getDiagnosis(12);
    expect(result).toMatchObject({ title: "数组", hint_level: 1, last_misconception: "漏了下标寻址" });
    expect(result.error_tags[0]?.tag).toBe("步骤不完整");
    expect(result.prerequisites[0]?.title).toBe("线性表");
    expect(fetchMock.mock.calls[0]![0] as string).toContain("/learner/diagnosis/12");
  });
});

class MemoryStorage implements Storage {
  private data = new Map<string, string>();

  get length(): number {
    return this.data.size;
  }

  key(index: number): string | null {
    return [...this.data.keys()][index] ?? null;
  }

  getItem(key: string): string | null {
    return this.data.get(key) ?? null;
  }

  setItem(key: string, value: string): void {
    this.data.set(key, value);
  }

  removeItem(key: string): void {
    this.data.delete(key);
  }

  clear(): void {
    this.data.clear();
  }
}

describe("utils/practiceDraft", () => {
  it("keeps unsubmitted answers per unit when switching units", () => {
    vi.stubGlobal("sessionStorage", new MemoryStorage());
    const first = getDraft("901", "解释数组");
    first.answer = "连续存储，下标 O(1) 随机访问";
    saveDraft("901", first);

    const second = getDraft("902", "解释链表");
    second.answer = "指针串联";
    saveDraft("902", second);

    expect(getDraft("901", "解释数组").answer).toBe("连续存储，下标 O(1) 随机访问");
    expect(getDraft("902", "解释链表").answer).toBe("指针串联");
    expect(sessionStorage.getItem("ta.practiceDraft.901")).toContain("连续存储");
    vi.unstubAllGlobals();
  });

  it("locks the generated question as readonly and clears the answer", () => {
    const draft = getDraft("903", "旧题目");
    expect(draft.questionLocked).toBe(false);
    draft.answer = "旧题答案";
    applyGeneratedQuestion(draft, {
      id: "p-9",
      node_id: 903,
      course_id: "1",
      question: "连续存储为什么能 O(1) 访问？",
      difficulty: 1,
      focus: "下标寻址",
      calibration_reason: "摸底",
    });
    expect(draft.question).toBe("连续存储为什么能 O(1) 访问？");
    expect(draft.answer).toBe("");
    expect(draft.calibrated?.id).toBe("p-9");
    expect(draft.questionLocked).toBe(true);
  });

  it("clears the submitted draft while keeping the evaluation result", () => {
    const draft = getDraft("904", "解释栈");
    draft.answer = "后进先出";
    applyEvaluationResult(draft, {
      node_id: 904,
      verdict: "correct",
      feedback: "回答准确。",
      level: 2,
      level_label: "能跟思路",
      evaluations: 1,
      misconception: "",
      error_tags: [],
      hint_level: 0,
      remediation: { suggestion: "", confirmation_needed: false, weak_prerequisites: [] },
    });
    expect(draft.answer).toBe("");
    expect(draft.result?.level).toBe(2);
  });

  it("notifies Vue immediately when the answer or evaluation result changes", async () => {
    const draft = getDraft("905", "解释队列");
    applyGeneratedQuestion(draft, {
      id: "p-10",
      node_id: 905,
      course_id: "1",
      question: "队列的出队顺序是什么？",
      difficulty: 1,
      focus: "先进先出",
      calibration_reason: "摸底",
    });
    const answers: string[] = [];
    const levels: number[] = [];
    const stopAnswer = watch(() => draft.answer, (value) => answers.push(value));
    const stopResult = watch(() => draft.result?.level, (value) => {
      if (value !== undefined) {
        levels.push(value);
      }
    });

    draft.answer = "先进先出";
    await nextTick();
    expect(answers).toEqual(["先进先出"]);

    applyEvaluationResult(draft, {
      node_id: 905,
      verdict: "correct",
      feedback: "回答准确。",
      level: 3,
      level_label: "能独立作答",
      evaluations: 1,
      misconception: "",
      error_tags: [],
      hint_level: 0,
      remediation: { suggestion: "", confirmation_needed: false, weak_prerequisites: [] },
    });
    await nextTick();
    expect(levels).toEqual([3]);
    expect(draft.answer).toBe("");
    expect(draft.questionLocked).toBe(true);
    stopAnswer();
    stopResult();
  });
});
