<script setup lang="ts">
import { onMounted, onUnmounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";

import { createCourse, deleteCourse, listCourses, updateCourse } from "@/api/course.ts";
import AppModal from "@/components/ui/AppModal.vue";
import ErrorBanner from "@/components/ui/ErrorBanner.vue";
import PageHeader from "@/components/ui/PageHeader.vue";
import StatusBadge from "@/components/ui/StatusBadge.vue";
import type { CourseSummary } from "@/types/index.ts";
import { errorMessage } from "@/utils/errors.ts";
import { courseStatusBadge } from "@/utils/labels.ts";

const router = useRouter();

const courses = ref<CourseSummary[]>([]);
const loading = ref(false);
const error = ref<string | null>(null);
const query = ref("");
const hasMore = ref(false);
const loadingMore = ref(false);
const PAGE_SIZE = 12;

const createOpen = ref(false);
const submitting = ref(false);
const form = reactive({ title: "", description: "" });
const deleting = ref<string | null>(null);
const editOpen = ref(false);
const editId = ref("");
const savingEdit = ref(false);
const editForm = reactive({ title: "", description: "" });
let pollTimer: number | null = null;

function stopPolling(): void {
  if (pollTimer !== null) {
    window.clearTimeout(pollTimer);
    pollTimer = null;
  }
}

/** 有课程正在后台生成时，每 3 秒刷新一次当前已加载的课程直到生成结束。 */
function schedulePolling(): void {
  stopPolling();
  if (!courses.value.some((course) => course.generation_status === "running")) {
    return;
  }
  pollTimer = window.setTimeout(() => {
    void refreshLoaded();
  }, 3000);
}

function openEdit(course: CourseSummary): void {
  editId.value = course.id;
  editForm.title = course.title;
  editForm.description = course.description;
  editOpen.value = true;
}

async function submitEdit(): Promise<void> {
  const title = editForm.title.trim();
  if (!title) {
    error.value = "请先填写课程标题";
    return;
  }
  savingEdit.value = true;
  error.value = null;
  try {
    await updateCourse(editId.value, { title, description: editForm.description });
    editOpen.value = false;
    await refreshLoaded();
  } catch (cause) {
    error.value = errorMessage(cause);
  } finally {
    savingEdit.value = false;
  }
}

async function removeCourse(courseId: string): Promise<void> {
  if (deleting.value !== courseId) {
    deleting.value = courseId;
    return;
  }

  submitting.value = true;
  error.value = null;
  try {
    await deleteCourse(courseId);
    deleting.value = null;
    await refreshLoaded();
  } catch (cause) {
    error.value = errorMessage(cause);
  } finally {
    submitting.value = false;
  }
}

async function load(): Promise<void> {
  loading.value = true;
  error.value = null;

  try {
    const page = await listCourses({
      q: query.value,
      offset: 0,
      limit: PAGE_SIZE,
      includeDrafts: true,
    });
    courses.value = page;
    hasMore.value = page.length === PAGE_SIZE;
    schedulePolling();
  } catch (cause) {
    error.value = errorMessage(cause);
  } finally {
    loading.value = false;
  }
}

async function loadMore(): Promise<void> {
  if (!hasMore.value || loadingMore.value) {
    return;
  }
  loadingMore.value = true;
  try {
    const page = await listCourses({
      q: query.value,
      offset: courses.value.length,
      limit: PAGE_SIZE,
      includeDrafts: true,
    });
    courses.value = [...courses.value, ...page];
    hasMore.value = page.length === PAGE_SIZE;
  } catch (cause) {
    error.value = errorMessage(cause);
  } finally {
    loadingMore.value = false;
  }
}

async function refreshLoaded(): Promise<void> {
  const limit = Math.min(500, Math.max(courses.value.length, PAGE_SIZE));
  try {
    const page = await listCourses({
      q: query.value,
      offset: 0,
      limit,
      includeDrafts: true,
    });
    courses.value = page;
    hasMore.value = page.length === limit;
    schedulePolling();
  } catch (cause) {
    error.value = errorMessage(cause);
  }
}

async function submitCreate(): Promise<void> {
  const title = form.title.trim();
  if (!title) {
    error.value = "请先填写课程标题";
    return;
  }

  submitting.value = true;
  error.value = null;

  try {
    const created = await createCourse({
      title,
      description: form.description.trim(),
      status: "draft",
    });
    createOpen.value = false;
    form.title = "";
    form.description = "";
    await router.push(`/admin/courses/${created.id}/review`);
  } catch (cause) {
    error.value = errorMessage(cause);
  } finally {
    submitting.value = false;
  }
}

onMounted(() => {
  void load();
});

onUnmounted(() => {
  stopPolling();
});
</script>

<template>
  <div class="space-y-6">
    <PageHeader
      eyebrow="Admin / Courses"
      title="课程管理"
      description="新建课程、进入审阅页逐条确认知识点；草稿课程确认完再发布。"
    >
      <template #actions>
        <button
          type="button"
          class="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900"
          @click="load"
        >
          刷新
        </button>
        <button
          type="button"
          class="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-slate-800"
          @click="createOpen = true"
        >
          新建课程
        </button>
      </template>
    </PageHeader>

    <ErrorBanner v-if="error">{{ error }}</ErrorBanner>

    <div class="flex flex-wrap items-center gap-2">
      <input
        v-model="query"
        placeholder="搜索课程标题 / 简介…"
        class="h-9 min-w-[240px] rounded-md border border-slate-200 bg-white px-2.5 text-xs text-slate-600 outline-none focus:border-slate-400"
        @keyup.enter="load"
      />
      <button
        type="button"
        class="h-9 rounded-md border border-slate-200 bg-white px-3 text-xs font-medium text-slate-600 transition hover:border-slate-300"
        @click="load"
      >
        搜索
      </button>
    </div>

    <div v-if="courses.length" class="grid gap-4 sm:grid-cols-2 xl:grid-cols-3">
      <div
        v-for="course in courses"
        :key="course.id"
        class="flex flex-col rounded-2xl border border-slate-200 bg-white p-5 shadow-[0_1px_3px_rgba(0,0,0,0.02)]"
      >
        <div class="flex items-start justify-between gap-3">
          <div class="min-w-0">
            <h2 class="truncate text-base font-semibold text-slate-900">{{ course.title }}</h2>
            <p class="mt-1 line-clamp-2 text-sm leading-6 text-slate-500">
              {{ course.description || "暂无简介" }}
            </p>
          </div>
          <StatusBadge :badge="courseStatusBadge(course.status)" class="shrink-0" />
        </div>

        <p v-if="course.generation_status === 'running'" class="mt-2 text-[11px] leading-5 text-sky-600">
          正在生成知识树，请稍候…
        </p>

        <p v-if="course.generation_error" class="mt-2 line-clamp-2 text-[11px] leading-5 text-red-500">
          {{ course.generation_error }}
        </p>

        <p class="mt-4 text-[11px] text-slate-400">{{ course.unit_count }} 个知识单元</p>

        <div class="mt-4 flex items-center gap-2">
          <button
            type="button"
            class="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-slate-800"
            @click="router.push(`/admin/courses/${course.id}/review`)"
          >
            审阅
          </button>
          <button
            v-if="course.status === 'published'"
            type="button"
            class="rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900"
            @click="router.push(`/knowledge/${course.id}`)"
          >
            查看知识库
          </button>
          <button
            type="button"
            class="rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900"
            @click="openEdit(course)"
          >
            编辑
          </button>
          <button
            type="button"
            class="rounded-md border px-3 py-1.5 text-xs font-medium transition"
            :class="
              deleting === course.id
                ? 'border-red-300 bg-red-50 text-red-600'
                : 'border-slate-200 text-slate-500 hover:border-red-200 hover:text-red-600'
            "
            :disabled="submitting"
            @click="removeCourse(course.id)"
          >
            {{ deleting === course.id ? "确认删除" : "删除" }}
          </button>
        </div>
      </div>
    </div>

    <div
      v-else-if="!loading"
      class="rounded-2xl border border-dashed border-slate-200 bg-white px-6 py-12 text-center"
    >
      <p class="text-sm text-slate-500">还没有课程，点右上角「新建课程」开始。</p>
    </div>

    <div v-if="courses.length && hasMore" class="text-center">
      <button
        type="button"
        class="rounded-md border border-slate-200 bg-white px-4 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900 disabled:opacity-50"
        :disabled="loadingMore"
        @click="loadMore"
      >
        {{ loadingMore ? "加载中…" : "加载更多" }}
      </button>
    </div>

    <AppModal :open="editOpen" title="编辑课程信息" @close="editOpen = false">
      <div class="space-y-4">
        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">课程标题</span>
          <input
            v-model="editForm.title"
            class="h-10 w-full rounded-lg border border-slate-200 bg-slate-50 px-3 text-sm outline-none focus:border-slate-400 focus:bg-white"
          />
        </label>

        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">简介</span>
          <textarea
            v-model="editForm.description"
            rows="4"
            class="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-sm outline-none focus:border-slate-400 focus:bg-white"
          />
        </label>

        <p class="text-[11px] leading-5 text-slate-400">
          已发布的课程要先在审阅页「撤回发布」后才能修改。
        </p>

        <button
          type="button"
          class="flex h-10 w-full items-center justify-center rounded-lg bg-slate-900 text-sm font-medium text-white transition hover:bg-slate-800 disabled:opacity-60"
          :disabled="savingEdit"
          @click="submitEdit"
        >
          {{ savingEdit ? "保存中…" : "保存" }}
        </button>
      </div>
    </AppModal>

    <AppModal :open="createOpen" title="新建课程" @close="createOpen = false">
      <div class="space-y-4">
        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">课程标题</span>
          <input
            v-model="form.title"
            class="h-10 w-full rounded-lg border border-slate-200 bg-slate-50 px-3 text-sm outline-none focus:border-slate-400 focus:bg-white"
            placeholder="例如：数据结构与算法"
          />
        </label>

        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">简介（可选）</span>
          <textarea
            v-model="form.description"
            rows="3"
            class="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-sm outline-none focus:border-slate-400 focus:bg-white"
            placeholder="一句话说明这门课讲什么"
          />
        </label>

        <p class="text-[11px] leading-5 text-slate-400">
          新建的课程状态是「草稿」，进入审阅页逐条确认知识点后即可发布。
        </p>

        <button
          type="button"
          class="flex h-10 w-full items-center justify-center rounded-lg bg-slate-900 text-sm font-medium text-white transition hover:bg-slate-800 disabled:opacity-60"
          :disabled="submitting"
          @click="submitCreate"
        >
          {{ submitting ? "创建中…" : "创建并进入审阅" }}
        </button>
      </div>
    </AppModal>
  </div>
</template>
