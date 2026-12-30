<script setup lang="ts">
import { computed, onMounted, ref } from "vue";
import { useRouter } from "vue-router";

import { getDiagnosis } from "@/api/agent.ts";
import MasteryRadar from "@/components/progress/MasteryRadar.vue";
import AppIcon from "@/components/ui/AppIcon.vue";
import ErrorBanner from "@/components/ui/ErrorBanner.vue";
import PageHeader from "@/components/ui/PageHeader.vue";
import StatusBadge from "@/components/ui/StatusBadge.vue";
import { demoMode } from "@/config.ts";
import { useProgressStore } from "@/stores/progress.ts";
import { useSessionStore } from "@/stores/session.ts";
import type { CourseProgress, PracticeDiagnosis } from "@/types/index.ts";
import {
  HINT_LABELS,
  pickDiagnosisCandidates,
  weakPrerequisiteLabels,
} from "@/utils/diagnosis.ts";
import { unitStatusBadge } from "@/utils/labels.ts";

const router = useRouter();
const session = useSessionStore();
const progress = useProgressStore();

const mastery = computed(() => progress.mastery);
const recent = computed(() => progress.recent);
const masteryScopeLabel = computed(() => {
  const scope = progress.masteryScope;
  if (scope === "all") {
    return "全部课程";
  }
  return progress.courses.find((item) => item.course_id === scope)?.title ?? "当前课程";
});

/** 当前口径下已有评估记录的单元数，与后端只统计已评估知识点的口径一致。 */
const evaluatedUnits = computed(() => {
  const courses =
    progress.masteryScope === "all"
      ? progress.courses
      : progress.courses.filter((item) => item.course_id === progress.masteryScope);
  return courses.reduce(
    (total, course) =>
      total + course.units.filter((unit) => unit.status !== "not_started").length,
    0,
  );
});

function onMasteryScopeChange(event: Event): void {
  void progress.setMasteryScope((event.target as HTMLSelectElement).value).then(() => {
    void loadDiagnosis();
  });
}

const summary = computed(() => {
  const courseCount = progress.courses.length;
  const completed = progress.courses.reduce((total, item) => total + item.completed_units, 0);
  const units = progress.courses.reduce((total, item) => total + item.total_units, 0);
  const last = progress.courses
    .map((item) => item.last_activity_at)
    .filter((item): item is string => Boolean(item))
    .sort()
    .at(-1);

  return { courseCount, completed, units, last };
});

interface DiagnosisCard {
  course: CourseProgress;
  unitId: string;
  unitTitle: string;
  diagnosis: PracticeDiagnosis | null;
}

const diagnosisCards = ref<DiagnosisCard[]>([]);
const diagnosisLoading = ref(false);
const hintLabels = HINT_LABELS;

/** 在当前课程口径下挑出待继续的单元，再逐个读取 /learner/diagnosis/{node_id} 的真实错因。 */
const diagnosisCandidates = computed(() =>
  pickDiagnosisCandidates(progress.courses, progress.masteryScope),
);

async function loadDiagnosis(): Promise<void> {
  const candidates = diagnosisCandidates.value;
  if (demoMode || candidates.length === 0) {
    diagnosisCards.value = [];
    return;
  }
  diagnosisLoading.value = true;
  try {
    diagnosisCards.value = await Promise.all(
      candidates.map(async (item) => {
        let diagnosis: PracticeDiagnosis | null = null;
        if (/^\d+$/.test(item.unitId)) {
          try {
            diagnosis = await getDiagnosis(Number(item.unitId));
          } catch {
            diagnosis = null;
          }
        }
        return { ...item, diagnosis };
      }),
    );
  } finally {
    diagnosisLoading.value = false;
  }
}

function lastActivity(value: string | null | undefined): string {
  if (!value) {
    return "暂无记录";
  }
  return new Date(value).toLocaleDateString("zh-CN", {
    month: "short",
    day: "numeric",
  });
}

function firstOpenUnit(course: CourseProgress): string | undefined {
  return (
    course.units.find((unit) => unit.status === "in_progress")?.unit_id ??
    course.units.find((unit) => unit.status === "not_started")?.unit_id ??
    course.units[0]?.unit_id
  );
}

function goChat(course: CourseProgress): void {
  void router.push({
    path: "/",
    query: { course: course.course_id, unit: firstOpenUnit(course) },
  });
}

function goChatUnit(courseId: string, unitId: string): void {
  void router.push({ path: "/", query: { course: courseId, unit: unitId } });
}

function goPracticeUnit(courseId: string, unitId: string): void {
  void router.push({ path: "/practice", query: { course: courseId, unit: unitId } });
}

onMounted(async () => {
  await progress.loadAll();
  await loadDiagnosis();
});
</script>

<template>
  <div class="space-y-6">
    <PageHeader
      eyebrow="Learner"
      title="学情诊断"
      description="按课程查看进度、单元状态和下一步建议。"
    />

    <ErrorBanner v-if="progress.error">{{ progress.error }}</ErrorBanner>

    <section class="rounded-2xl border border-slate-200 bg-white p-5 sm:p-6">
      <div class="flex flex-wrap items-center justify-between gap-5">
        <div class="flex items-center gap-4">
          <div
            class="flex h-14 w-14 items-center justify-center rounded-full bg-slate-900 text-lg font-semibold text-white"
          >
            {{ session.initial }}
          </div>
          <div>
            <div class="flex flex-wrap items-center gap-2">
              <h2 class="text-base font-semibold text-slate-900">{{ session.userName }}</h2>
              <span
                class="rounded-full border border-slate-200 bg-slate-50 px-2 py-0.5 text-[10px] text-slate-500"
              >
                {{ session.isAdmin ? "管理员" : "学习者" }}
              </span>
            </div>
            <p class="mt-1 text-xs text-slate-400">{{ session.username ?? "未登录" }}</p>
          </div>
        </div>

        <div class="grid grid-cols-3 gap-6 text-right">
          <div>
            <p class="text-[10px] uppercase tracking-wide text-slate-400">课程</p>
            <p class="mt-1 text-xl font-semibold tabular-nums text-slate-900">
              {{ summary.courseCount }}
            </p>
          </div>
          <div>
            <p class="text-[10px] uppercase tracking-wide text-slate-400">完成单元</p>
            <p class="mt-1 text-xl font-semibold tabular-nums text-slate-900">
              {{ summary.completed
              }}<span class="text-xs text-slate-400"> / {{ summary.units }}</span>
            </p>
          </div>
          <div>
            <p class="text-[10px] uppercase tracking-wide text-slate-400">最近活动</p>
            <p class="mt-1 text-sm font-medium text-slate-700">{{ lastActivity(summary.last) }}</p>
          </div>
        </div>
      </div>
    </section>

    <div v-if="progress.courses.length" class="grid gap-4 xl:grid-cols-[1.35fr_1fr]">
      <section class="rounded-2xl border border-slate-200 bg-white p-5 sm:p-6">
        <div class="flex items-center justify-between border-b border-slate-100 pb-3">
          <h2 class="text-sm font-semibold text-slate-900">课程进度</h2>
          <span class="text-[11px] text-slate-400">{{ progress.courses.length }} 门课</span>
        </div>

        <div class="divide-y divide-slate-100">
          <article
            v-for="course in progress.courses"
            :key="course.course_id"
            class="py-4 first:pt-4 last:pb-0"
          >
            <div class="flex flex-wrap items-start justify-between gap-3">
              <div class="min-w-0">
                <h3 class="text-sm font-medium text-slate-900">{{ course.title }}</h3>
                <p class="mt-0.5 text-[11px] text-slate-400">
                  最近活动：{{ lastActivity(course.last_activity_at) }}
                </p>
              </div>
              <div class="flex items-center gap-2">
                <button
                  type="button"
                  class="rounded-md border border-slate-200 bg-white px-2.5 py-1 text-[11px] text-slate-600 transition hover:border-slate-300"
                  @click="router.push(`/knowledge/${course.course_id}`)"
                >
                  课程内容
                </button>
                <button
                  type="button"
                  class="rounded-md bg-slate-900 px-2.5 py-1 text-[11px] font-medium text-white transition hover:bg-slate-800"
                  @click="goChat(course)"
                >
                  继续学习
                </button>
              </div>
            </div>

            <div class="mt-3 flex items-center gap-3">
              <div class="h-1 flex-1 overflow-hidden rounded-full bg-slate-100">
                <div
                  class="h-full rounded-full bg-slate-900"
                  :style="{ width: `${course.percent}%` }"
                />
              </div>
              <span class="w-10 text-right text-[11px] font-medium tabular-nums text-slate-600">
                {{ course.percent }}%
              </span>
            </div>

            <details class="mt-2">
              <summary
                class="cursor-pointer list-none text-[11px] text-slate-400 hover:text-slate-600"
              >
                查看 {{ course.units.length }} 个单元
              </summary>
              <ul class="mt-2 divide-y divide-slate-100">
                <li
                  v-for="unit in course.units"
                  :key="unit.unit_id"
                  class="flex items-center justify-between gap-3 py-2 text-xs"
                >
                  <span class="text-slate-600">{{ unit.title }}</span>
                  <StatusBadge :badge="unitStatusBadge(unit.status, 'progress')" />
                </li>
              </ul>
            </details>
          </article>
        </div>
      </section>

      <div class="space-y-4">
        <section class="rounded-2xl border border-slate-200 bg-white p-5 sm:p-6">
          <div class="flex items-center justify-between gap-2 border-b border-slate-100 pb-3">
            <h2 class="text-sm font-semibold text-slate-900">知识掌握多维评估</h2>
            <select
              v-if="progress.courses.length > 1"
              :value="progress.masteryScope"
              class="max-w-[150px] rounded-md border border-slate-200 bg-white px-2 py-1 text-[11px] text-slate-600 outline-none transition focus:border-slate-400"
              aria-label="选择多维评估的课程口径"
              @change="onMasteryScopeChange"
            >
              <option value="all">全部课程</option>
              <option
                v-for="course in progress.courses"
                :key="course.course_id"
                :value="course.course_id"
              >
                {{ course.title }}
              </option>
            </select>
          </div>

          <p class="mt-2 text-[10px] text-slate-400">
            当前口径：{{ masteryScopeLabel }} · 仅统计可见课程已确认节点（{{ evaluatedUnits }} 个已评估单元）
          </p>

          <template v-if="mastery">
            <div class="mt-4 flex flex-col items-center gap-4 sm:flex-row">
              <MasteryRadar :scores="mastery" />
              <div class="w-full space-y-2.5">
                <div v-for="item in mastery" :key="item.label">
                  <div class="flex items-center justify-between text-[10px] text-slate-500">
                    <span>{{ item.label }}</span>
                    <span class="tabular-nums">{{ item.score }}%</span>
                  </div>
                  <div class="mt-1 h-1 overflow-hidden rounded-full bg-slate-100">
                    <div
                      class="h-full rounded-full"
                      :class="item.score >= 70 ? 'bg-slate-900' : 'bg-red-400'"
                      :style="{ width: `${item.score}%` }"
                    />
                  </div>
                </div>
              </div>
            </div>
          </template>
          <p v-else class="py-8 text-center text-xs text-slate-400">
            该口径暂无评估记录，完成一次单元自测后显示。
          </p>
        </section>

        <section class="rounded-2xl border border-slate-200 bg-white p-5 sm:p-6">
          <div class="flex items-center justify-between border-b border-slate-100 pb-3">
            <h2 class="text-sm font-semibold text-slate-900">AI 家教专项诊断</h2>
            <span class="text-[10px] text-slate-400">基于真实作答</span>
          </div>

          <div v-if="diagnosisLoading" class="py-8 text-center text-xs text-slate-400">
            正在读取错因轨迹…
          </div>
          <div v-else-if="diagnosisCards.length" class="mt-3 space-y-2">
            <div
              v-for="item in diagnosisCards"
              :key="`${item.course.course_id}-${item.unitId}`"
              class="rounded-xl border border-slate-200 bg-slate-50/60 p-3"
            >
              <div class="flex items-center justify-between gap-3">
                <div class="min-w-0">
                  <p class="truncate text-xs font-medium text-slate-800">{{ item.unitTitle }}</p>
                  <p class="mt-0.5 truncate text-[10px] text-slate-400">{{ item.course.title }}</p>
                </div>
                <div class="flex shrink-0 items-center gap-1.5">
                  <button
                    type="button"
                    class="rounded-md border border-slate-200 bg-white px-2 py-1 text-[10px] text-slate-600 transition hover:border-slate-300"
                    @click="goPracticeUnit(item.course.course_id, item.unitId)"
                  >
                    自测
                  </button>
                  <button
                    type="button"
                    class="rounded-md bg-slate-900 px-2 py-1 text-[10px] font-medium text-white"
                    @click="goChatUnit(item.course.course_id, item.unitId)"
                  >
                    继续
                  </button>
                </div>
              </div>

              <template v-if="item.diagnosis && item.diagnosis.evaluations > 0">
                <p class="mt-2 text-[10px] text-slate-600">
                  掌握度 {{ item.diagnosis.level }}/5（{{ item.diagnosis.level_label }}）·
                  已评估 {{ item.diagnosis.evaluations }} 次 ·
                  建议提示：{{ hintLabels[item.diagnosis.hint_level] ?? "直接推进" }}
                </p>
                <p
                  v-if="item.diagnosis.last_misconception"
                  class="mt-1 text-[10px] leading-4 text-rose-600"
                >
                  上次错因：{{ item.diagnosis.last_misconception }}
                </p>
                <div v-if="item.diagnosis.error_tags.length" class="mt-1.5 flex flex-wrap gap-1">
                  <span
                    v-for="tag in item.diagnosis.error_tags.slice(0, 3)"
                    :key="String(tag.tag)"
                    class="rounded border border-amber-200 bg-amber-50 px-1.5 py-0.5 text-[10px] text-amber-700"
                  >
                    {{ tag.tag }} ×{{ tag.count }}
                  </span>
                </div>
                <p
                  v-if="weakPrerequisiteLabels(item.diagnosis).length"
                  class="mt-1.5 text-[10px] leading-4 text-slate-500"
                >
                  先修薄弱：{{ weakPrerequisiteLabels(item.diagnosis).join("、") }}
                </p>
                <p
                  v-else-if="item.diagnosis.prerequisites.length"
                  class="mt-1.5 text-[10px] text-slate-400"
                >
                  先修均达标
                </p>
                <p
                  v-if="item.diagnosis.pending_question"
                  class="mt-1.5 text-[10px] text-slate-400"
                >
                  有待答校准题：{{ item.diagnosis.pending_question.question }}
                </p>
              </template>
              <p v-else class="mt-2 text-[10px] text-slate-400">
                暂无评估记录，完成一次单元自测后生成错因与提示建议。
              </p>
            </div>
          </div>
          <p v-else class="py-8 text-center text-xs text-slate-400">暂时没有待继续的单元。</p>
        </section>
      </div>
    </div>

    <section v-if="recent.length" class="rounded-2xl border border-slate-200 bg-white p-5 sm:p-6">
      <div class="flex items-center justify-between border-b border-slate-100 pb-3">
        <h2 class="text-sm font-semibold text-slate-900">近期问答与测试历程</h2>
      </div>
      <ul class="divide-y divide-slate-100">
        <li
          v-for="item in recent"
          :key="item.title"
          class="flex flex-wrap items-center justify-between gap-2 py-3 text-xs"
        >
          <div class="min-w-0">
            <p class="truncate font-medium text-slate-700">{{ item.title }}</p>
            <p class="mt-0.5 text-[10px] text-slate-400">{{ item.detail }}</p>
          </div>
          <span class="text-[10px] text-slate-400">{{ item.when }}</span>
        </li>
      </ul>
    </section>

    <div
      v-if="!progress.loading && progress.courses.length === 0"
      class="rounded-2xl border border-dashed border-slate-200 bg-white px-6 py-12 text-center"
    >
      <AppIcon name="insights" class="mx-auto text-3xl text-slate-300" />
      <p class="mt-2 text-sm text-slate-500">还没有开始学习的课程。</p>
      <button
        type="button"
        class="mt-3 rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white"
        @click="router.push('/knowledge')"
      >
        浏览课程
      </button>
    </div>
  </div>
</template>
