<script setup lang="ts">
import { computed, ref, watch } from "vue";

import { createSession, evaluatePractice, generatePractice } from "@/api/agent.ts";
import { useProgressStore } from "@/stores/progress.ts";
import type { PracticeVerdict } from "@/types/index.ts";
import { errorMessage } from "@/utils/errors.ts";
import {
  applyEvaluationResult,
  applyGeneratedQuestion,
  getDraft,
  saveDraft,
} from "@/utils/practiceDraft.ts";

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

const submitting = ref(false);
const generating = ref(false);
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

/** 草稿按单元隔离：切到其他单元再回来，未提交的作答仍保留。 */
const draft = computed(() =>
  getDraft(props.nodeId, props.suggestedQuestion?.trim() || defaultQuestion.value),
);
const calibrated = computed(() => draft.value.calibrated);
const result = computed(() => draft.value.result);

const question = computed({
  get: () => draft.value.question,
  set: (value: string) => {
    draft.value.question = value;
    persist();
  },
});

const answer = computed({
  get: () => draft.value.answer,
  set: (value: string) => {
    draft.value.answer = value;
    persist();
  },
});

function persist(): void {
  saveDraft(props.nodeId, draft.value);
}

watch(() => props.nodeId, () => {
  error.value = null;
});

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

const difficultyLabels: Record<number, string> = {
  1: "基础概念",
  2: "思路应用",
  3: "综合迁移",
};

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

async function generate(): Promise<void> {
  const nodeId = numericNodeId.value;
  if (nodeId === null || generating.value) {
    return;
  }
  const targetNodeId = props.nodeId;
  const target = draft.value;
  generating.value = true;
  error.value = null;
  try {
    const sessionId = await ensureSession();
    const item = await generatePractice(sessionId, { node_id: nodeId });
    applyGeneratedQuestion(target, item);
    saveDraft(targetNodeId, target);
  } catch (cause) {
    error.value = errorMessage(cause, "生成校准题失败，请稍后重试");
  } finally {
    generating.value = false;
  }
}

async function submit(): Promise<void> {
  const nodeId = numericNodeId.value;
  const q = question.value.trim();
  const a = answer.value.trim();
  if (nodeId === null || q.length === 0 || a.length === 0 || submitting.value) {
    return;
  }

  const targetNodeId = props.nodeId;
  const target = draft.value;
  submitting.value = true;
  error.value = null;
  try {
    const sessionId = await ensureSession();
    const practiceId = calibrated.value && calibrated.value.question === q ? calibrated.value.id : null;
    const evaluated = await evaluatePractice(sessionId, {
      node_id: nodeId,
      question: q,
      answer: a,
      practice_id: practiceId,
    });
    applyEvaluationResult(target, evaluated);
    saveDraft(targetNodeId, target);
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
          Adaptive Practice
        </p>
        <h3 class="mt-1 text-sm font-semibold text-slate-900">单元自测 · {{ unitTitle }}</h3>
      </div>
      <span class="text-[11px] text-slate-400">按掌握度与错因校准难度，规则由后端执行</span>
    </div>

    <div class="mt-4 space-y-3">
      <div class="flex flex-wrap items-center gap-2">
        <button
          type="button"
          class="rounded-md border border-slate-300 bg-white px-3 py-1.5 text-xs font-medium text-slate-700 transition hover:border-slate-400 disabled:cursor-not-allowed disabled:opacity-40"
          :disabled="generating || submitting || numericNodeId === null"
          @click="generate"
        >
          {{ generating ? "正在校准出题…" : "生成校准题" }}
        </button>
        <span v-if="calibrated" class="text-[11px] text-slate-500">
          难度 {{ calibrated.difficulty }} · {{ difficultyLabels[calibrated.difficulty] ?? "自定义" }}
        </span>
      </div>

      <div
        v-if="calibrated"
        class="rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-[11px] leading-5 text-slate-500"
      >
        <p v-if="calibrated.focus"><span class="font-medium text-slate-700">聚焦：</span>{{ calibrated.focus }}</p>
        <p><span class="font-medium text-slate-700">校准依据：</span>{{ calibrated.calibration_reason }}</p>
      </div>

      <label class="block">
        <span class="flex items-center gap-2 text-[11px] font-medium text-slate-500">
          题目
          <span v-if="draft.questionLocked" class="font-normal text-slate-400">
            校准生成 · 只读
          </span>
        </span>
        <textarea
          v-model="question"
          :readonly="draft.questionLocked"
          rows="2"
          :class="
            draft.questionLocked
              ? 'mt-1 w-full resize-y rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-xs leading-5 text-slate-500 outline-none'
              : 'mt-1 w-full resize-y rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs leading-5 text-slate-700 outline-none transition focus:border-slate-400'
          "
          placeholder="可点「生成校准题」，或粘贴导师在对话里出的题"
        />
      </label>

      <label class="block">
        <span class="text-[11px] font-medium text-slate-500">我的作答</span>
        <textarea
          v-model="answer"
          rows="3"
          class="mt-1 w-full resize-y rounded-lg border border-slate-200 bg-white px-3 py-2 text-xs leading-5 text-slate-700 outline-none transition focus:border-slate-400"
          placeholder="用你自己的话回答，提交后会更新本单元的掌握度与错因轨迹"
        />
      </label>

      <div class="flex flex-wrap items-center gap-3">
        <button
          type="button"
          class="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-40"
          :disabled="submitting || generating || numericNodeId === null || !question.trim() || !answer.trim()"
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
          <span v-if="result.hint_level !== undefined" class="text-slate-400">
            建议提示层级 {{ result.hint_level }}/3
          </span>
        </div>
        <p class="mt-2">{{ result.feedback }}</p>
        <p v-if="result.misconception" class="mt-1.5 text-amber-700">
          错因记录：{{ result.misconception }}
        </p>
        <p v-if="result.error_tags?.length" class="mt-1 text-slate-400">
          高频错因：{{ result.error_tags.map((item) => `${item.tag}×${item.count}`).join("、") }}
        </p>
        <div
          v-if="result.remediation?.suggestion"
          class="mt-2.5 rounded-lg border border-amber-200 bg-amber-50/70 p-2.5 text-amber-900"
        >
          <p class="font-medium">诊断回溯</p>
          <p class="mt-1">{{ result.remediation.suggestion }}</p>
          <ul v-if="result.remediation.weak_prerequisites.length" class="mt-1.5 list-disc pl-4">
            <li v-for="item in result.remediation.weak_prerequisites" :key="item.node_id">
              {{ item.title }}（{{ item.reason }}）
            </li>
          </ul>
        </div>
      </div>
    </div>
  </section>
</template>
