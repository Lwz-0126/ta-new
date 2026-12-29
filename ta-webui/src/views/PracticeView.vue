<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { useRoute, useRouter } from "vue-router";

import { getDiagnosis } from "@/api/agent.ts";
import PracticePanel from "@/components/practice/PracticePanel.vue";
import ErrorBanner from "@/components/ui/ErrorBanner.vue";
import PageHeader from "@/components/ui/PageHeader.vue";
import StatusBadge from "@/components/ui/StatusBadge.vue";
import { useCoursesStore } from "@/stores/courses.ts";
import { useProgressStore } from "@/stores/progress.ts";
import type { PracticeDiagnosis, UnitStatus } from "@/types/index.ts";
import { unitStatusBadge } from "@/utils/labels.ts";

const route = useRoute();
const router = useRouter();
const courses = useCoursesStore();
const progress = useProgressStore();

const selectedUnitId = ref<string | null>(null);
const diagnosis = ref<PracticeDiagnosis | null>(null);

async function loadDiagnosis(unitId: string | null): Promise<void> {
  diagnosis.value = null;
  if (!unitId || !/^\d+$/.test(unitId)) {
    return;
  }
  try {
    diagnosis.value = await getDiagnosis(Number(unitId));
  } catch {
    diagnosis.value = null;
  }
}

const statuses = computed<Record<string, UnitStatus>>(() =>
  Object.fromEntries((progress.current?.units ?? []).map((item) => [item.unit_id, item.status])),
);

const currentUnitTitle = computed(
  () => courses.units.find((item) => item.id === selectedUnitId.value)?.title ?? "当前单元",
);

async function load(): Promise<void> {
  await courses.loadCourses();
  const queryCourse = typeof route.query.course === "string" ? route.query.course : undefined;
  const queryUnit = typeof route.query.unit === "string" ? route.query.unit : undefined;
  const courseId =
    courses.courses.find((item) => item.id === queryCourse)?.id ??
    courses.courses[0]?.id ??
    null;

  if (courseId === null) {
    selectedUnitId.value = null;
    return;
  }

  await courses.loadCourse(courseId, queryUnit);
  const unitId =
    courses.units.find((item) => item.id === queryUnit)?.id ??
    courses.currentUnitId ??
    courses.units[0]?.id ??
    null;
  selectedUnitId.value = unitId;
  if (unitId !== null) {
    await courses.selectUnit(unitId);
  }
  await Promise.all([progress.loadCourse(courseId), loadDiagnosis(unitId)]);
}

async function onCourseChange(event: Event): Promise<void> {
  const courseId = (event.target as HTMLSelectElement).value;
  await router.replace({ path: "/practice", query: { course: courseId } });
}

async function selectUnit(unitId: string): Promise<void> {
  selectedUnitId.value = unitId;
  await courses.selectUnit(unitId);
  await loadDiagnosis(unitId);
  await router.replace({
    path: "/practice",
    query: { course: String(route.query.course ?? courses.currentCourse?.id ?? ""), unit: unitId },
  });
}

watch(() => [route.query.course, route.query.unit], () => void load(), { immediate: true });
</script>

<template>
  <div class="space-y-6">
    <PageHeader
      eyebrow="Learner / Self Check"
      title="单元自测"
      description="作答后由后端评估并更新知识点掌握度，课程进度与学情诊断同步刷新。"
    >
      <template #actions>
        <button
          type="button"
          class="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300"
          @click="router.push('/progress')"
        >
          学情诊断
        </button>
      </template>
    </PageHeader>

    <ErrorBanner v-if="courses.error">{{ courses.error }}</ErrorBanner>

    <div class="flex flex-wrap items-center gap-3 rounded-2xl border border-slate-200 bg-white p-4">
      <span class="text-xs font-medium text-slate-500">课程</span>
      <select
        :value="String(route.query.course ?? courses.currentCourse?.id ?? '')"
        class="max-w-[260px] rounded-md border border-slate-200 bg-white px-2 py-1.5 text-xs text-slate-700 outline-none transition focus:border-slate-400"
        :disabled="courses.courses.length === 0"
        @change="onCourseChange"
      >
        <option v-for="course in courses.courses" :key="course.id" :value="course.id">
          {{ course.title }}
        </option>
      </select>
      <span v-if="progress.current" class="ml-auto text-xs text-slate-500">
        课程进度 {{ progress.current.percent }}%（已完成 {{ progress.current.completed_units }} /
        {{ progress.current.total_units }} 单元）
      </span>
    </div>

    <div v-if="courses.courses.length === 0" class="rounded-2xl border border-dashed border-slate-200 bg-white p-10 text-center text-sm text-slate-500">
      暂无可自测的课程
    </div>

    <div v-else class="grid gap-4 lg:grid-cols-[300px_1fr]">
      <aside class="h-fit rounded-2xl border border-slate-200 bg-white p-4">
        <p class="font-mono text-[10px] uppercase tracking-[0.14em] text-slate-400">Units</p>
        <h2 class="mt-1 text-sm font-semibold text-slate-900">选择自测单元</h2>
        <div class="mt-3 space-y-1">
          <button
            v-for="unit in courses.units"
            :key="unit.id"
            type="button"
            class="flex w-full items-center justify-between gap-2 rounded-lg px-2.5 py-2 text-left text-xs transition"
            :class="
              selectedUnitId === unit.id
                ? 'bg-slate-900 text-white'
                : 'text-slate-600 hover:bg-slate-50'
            "
            @click="selectUnit(unit.id)"
          >
            <span class="min-w-0 flex-1 truncate">{{ unit.title }}</span>
            <span
              v-if="selectedUnitId !== unit.id && statuses[unit.id]"
              class="shrink-0 text-[10px] opacity-70"
            >
              {{ statuses[unit.id] === "completed" ? "已完成" : "进行中" }}
            </span>
          </button>
        </div>
        <div v-if="diagnosis" class="mt-4 border-t border-slate-100 pt-3 text-[11px] leading-5">
          <p class="font-medium text-slate-700">学情诊断 · {{ diagnosis.title }}</p>
          <p class="mt-1 text-slate-500">
            掌握度 {{ diagnosis.level }}/5（{{ diagnosis.level_label }}）·
            建议提示层级 {{ diagnosis.hint_level }}/3
          </p>
          <p v-if="diagnosis.last_misconception" class="mt-1 text-amber-700">
            上次错因：{{ diagnosis.last_misconception }}
          </p>
          <p v-if="diagnosis.error_tags.length" class="mt-1 text-slate-500">
            高频错因：{{ diagnosis.error_tags.map((item) => `${item.tag}×${item.count}`).join("、") }}
          </p>
          <div v-if="diagnosis.prerequisites.length" class="mt-2">
            <p class="text-slate-500">先修依赖</p>
            <ul class="mt-0.5 space-y-0.5 text-slate-500">
              <li v-for="item in diagnosis.prerequisites" :key="item.node_id">
                {{ item.title }} · {{ item.reason }}
              </li>
            </ul>
          </div>
        </div>
        <p class="mt-4 border-t border-slate-100 pt-3 text-[11px] leading-5 text-slate-400">
          答对最多升 1 级，累计答对 3 次达到「能独立作答」后，单元才计入课程完成进度。
        </p>
      </aside>

      <div class="min-w-0">
        <div class="mb-3 flex items-center justify-between gap-3 rounded-xl border border-slate-200 bg-white px-4 py-2.5">
          <span class="text-xs font-medium text-slate-700">{{ currentUnitTitle }}</span>
          <StatusBadge :badge="unitStatusBadge(statuses[selectedUnitId ?? ''], 'mastery')" />
        </div>
        <PracticePanel
          :node-id="selectedUnitId"
          :unit-title="currentUnitTitle"
          :course-id="String(route.query.course ?? courses.currentCourse?.id ?? '')"
        />
      </div>
    </div>
  </div>
</template>
