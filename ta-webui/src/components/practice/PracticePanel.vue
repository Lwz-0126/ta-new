<script setup lang="ts">
import { computed, ref, watch } from "vue";

import { createSession, evaluatePractice } from "@/api/agent.ts";
import { useProgressStore } from "@/stores/progress.ts";
import type { PracticeEvaluateResult, PracticeVerdict } from "@/types/index.ts";
import { errorMessage } from "@/utils/errors.ts";

const props = withDefaults(
  defineProps<{
    nodeId: string | null;
    unitTitle: string;
    courseId: string | null;
    sessionId?: string | null;
    suggestedQuestion?: string | null;
    compact?: boolean;
  }>(),
  { sessionId: null, suggestedQuestion: null, compact: false },
);

const progress = useProgressStore();
const PRACTICE_SESSION_KEY = "ta.practiceSession";

const question = ref("");
const answer = ref("");
const result = ref<PracticeEvaluateResult | null>(null);
const submitting = ref(false);
const error = ref<string | null>(null);
const localSessionId = ref<string | null>(sessionStorage.getItem(PRACTICE_SESSION_KEY));

const numericNodeId = computed<number | null>(() => {
  const raw = props.nodeId;
  return raw && /^\d+$/.test(raw) ? Number(raw) : null;
});

const defaultQuestion = computed(() =>
  props.unitTitle
    ? `请解释「${props.unitTitle}」的核心概念，并说明它的关键特点或适用场景。`
    : "",
);

const verdictLabels: Record<PracticeVerdict, string> = {
  correct: "正确",
  partial: "部分正确",
  incorrect: "有误",
};

const verdictClasses: Record<PracticeVerdict, string> = {
  correct: "border-emerald-200 bg-emerald-50 text-emerald-700",
  partial: "border-amber-200 bg-amber-50 text-amber-700",
  incorrect: "border-rose-200 bg-rose-50 text-rose-700",
};

watch(
  () => [props.nodeId, props.unitTitle, props.suggestedQuestion],
  () => {
    question.value = props.suggestedQuestion?.trim() || defaultQuestion.value;
    answer.value = "";
    result.value = null;
    error.value = null;
  },
  { immediate: true },
);

async function ensureSession(): Promise<string> {
  if (props.sessionId) {
    return props.sessionId;
  }
  if (localSessionId.value) {
    return localSessionId.value;
  }
  const created = await createSession(props.courseId);
  localSessionId.value = created.id;
  sessionStorage.setItem(PRACTICE_SESSION_KEY, created.id);
  return created.id;
}

async function submit(): Promise<void> {
  const nodeId = numericNodeId.value;
  const q = question.value.trim();
  const a = answer.value.trim();
  if (nodeId === null || q.length === 0 || a.length === 0 || submitting.value) {
    return;
  }

  submitting.value = true;
  error.value = null;
  try {
    const sessionId = await ensureSession();
    result.value = await evaluatePractice(sessionId, {
      node_id: nodeId,
      question: q,
      answer: a,
    });
    // 评估落库后立即刷新进度：学情诊断与知识库页的百分比、单元状态、雷达同步变化。
    await Promise.all([
      progress.loadAll(),
      props.courseId ? progress.loadCourse(props.courseId) : Promise.resolve(),
    ]);
  } catch (cause) {
    error.value = errorMessage(cause, "作答评估失败，请稍后重试");
  } finally {
    submitting.value = false;
  }
}
</script>

<template>
  <section
    :class="
      compact
        ? 'rounded-2xl border border-slate-200 bg-white p-4'
        : 'mt-5 rounded-2xl border border-slate-200 bg-slate-50/60 p-5'
    "
  >
    <div class="flex flex-wrap items-center justify-between gap-2">
      <div>
        <p class="font-mono text-[10px] uppercase tracking-[0.16em] text-slate-400">
          Self Check
        </p>
        <h3 class="mt-1 text-sm font-semibold text-slate-900">单元自测 · {{ unitTitle }}</h3>
      </div>
      <span class="text-[11px] text-slate-400">判定由模型给出，掌握等级由后端规则更新</span>
    </div>

    <div class="mt-4 space-y-3">
      <label class="block">
        <span class="text-[11px] font-medium text-slate-500">题目</span>
        <textarea
          v-model="question"
          rows="2"
          class="mt-1 w-full resize-y rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs leading-5 text-slate-700 outline-none transition focus:border-slate-400"
          placeholder="可直接使用默认题，或粘贴导师在对话里出的题"
        />
      </label>

      <label class="block">
        <span class="text-[11px] font-medium text-slate-500">我的作答</span>
        <textarea
          v-model="answer"
          rows="3"
          class="mt-1 w-full resize-y rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs leading-5 text-slate-700 outline-none transition focus:border-slate-400"
          placeholder="用你自己的话回答，提交后会更新本单元的掌握度"
        />
      </label>

      <div class="flex flex-wrap items-center gap-3">
        <button
          type="button"
          class="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"
          :disabled="submitting || numericNodeId === null || !question.trim() || !answer.trim()"
          @click="submit"
        >
          {{ submitting ? "正在评估…" : "提交作答" }}
        </button>
        <span v-if="numericNodeId === null" class="text-[11px] text-amber-600">
          当前未选择可评估的知识单元
        </span>
      </div>

      <p v-if="error" class="text-xs text-rose-600">{{ error }}</p>

      <div
        v-if="result"
        class="rounded-xl border border-slate-200 bg-white p-3.5 text-xs leading-5 text-slate-600"
      >
        <div class="flex flex-wrap items-center gap-2">
          <span
            class="rounded border px-2 py-0.5 font-medium"
            :class="verdictClasses[result.verdict]"
          >
            {{ verdictLabels[result.verdict] }}
          </span>
          <span class="font-medium text-slate-800">
            掌握度 {{ result.level }}/5 · {{ result.level_label }}
          </span>
          <span class="text-slate-400">累计 {{ result.evaluations }} 次评估</span>
        </div>
        <p class="mt-2">{{ result.feedback }}</p>
      </div>
    </div>
  </section>
</template>
