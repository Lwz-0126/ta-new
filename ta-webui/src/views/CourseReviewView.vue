<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from "vue";
import { useRoute, useRouter } from "vue-router";

import ReviewTree from "@/components/knowledge/ReviewTree.vue";
import AppModal from "@/components/ui/AppModal.vue";
import ErrorBanner from "@/components/ui/ErrorBanner.vue";
import MarkdownContent from "@/components/ui/MarkdownContent.vue";
import PageHeader from "@/components/ui/PageHeader.vue";
import StatusBadge from "@/components/ui/StatusBadge.vue";
import { isUnitNode, useCourseAdminStore } from "@/stores/courseAdmin.ts";
import type { NodeCreate, NodeSummary, NodeUpdate } from "@/types/index.ts";
import { courseStatusBadge, reviewStatusBadge } from "@/utils/labels.ts";

const route = useRoute();
const router = useRouter();
const admin = useCourseAdminStore();

const courseId = computed(() => String(route.params.courseId ?? ""));

interface FlatNode {
  node: NodeSummary;
  depth: number;
}

const flat = computed<FlatNode[]>(() => {
  const rows: FlatNode[] = [];
  const walk = (nodes: NodeSummary[], depth: number): void => {
    for (const node of nodes) {
      rows.push({ node, depth });
      walk(node.children, depth + 1);
    }
  };
  walk(admin.outline, 0);
  return rows;
});

const addOpen = ref(false);
const adding = ref(false);
const notice = ref<string | null>(null);
const form = reactive<{
  parentId: string;
  title: string;
  summary: string;
  content: string;
  difficulty: number;
  orderIndex: number;
  prerequisites: string[];
  sourceResourceId: string;
}>({
  parentId: "",
  title: "",
  summary: "",
  content: "",
  difficulty: 2,
  orderIndex: 0,
  prerequisites: [],
  sourceResourceId: "",
});

const editOpen = ref(false);
const editForm = reactive<{
  title: string;
  summary: string;
  content: string;
  difficulty: number;
  orderIndex: number;
  prerequisites: string[];
  sourceResourceId: string;
}>({
  title: "",
  summary: "",
  content: "",
  difficulty: 2,
  orderIndex: 0,
  prerequisites: [],
  sourceResourceId: "",
});

const generateOpen = ref(false);
const generateResourceId = ref("");

const bindResourceId = ref("");
const locator = ref("");
const courseBindId = ref("");

const deleteConfirm = ref(false);
const publishConfirm = ref(false);
const unpublishConfirm = ref(false);
const reviewAllConfirm = ref(false);
const courseEditOpen = ref(false);
const courseSaving = ref(false);
const courseEditForm = reactive({ title: "", description: "" });

const selectedIsUnit = computed(() => (admin.selected ? isUnitNode(admin.selected) : false));
const hasNodes = computed(() => admin.outline.length > 0);
const pendingReviewCount = computed(() => Math.max(0, admin.total - admin.approved));

/** 编辑节点时，先修候选项排除自己与自己的后代，避免形成环。 */
const prerequisiteCandidates = computed<FlatNode[]>(() => {
  const selected = admin.selected;
  if (!selected) {
    return flat.value;
  }
  const hidden = new Set<string>([selected.id]);
  const walk = (nodes: NodeSummary[]): void => {
    for (const node of nodes) {
      hidden.add(node.id);
      walk(node.children);
    }
  };
  walk(selected.children);
  return flat.value.filter(({ node }) => !hidden.has(node.id));
});

const titleById = computed(() => new Map(flat.value.map(({ node }) => [node.id, node.title])));
const selectedPrerequisiteTitles = computed(() =>
  (admin.unit?.prerequisites ?? []).map((id) => titleById.value.get(id) ?? id),
);
const selectedSuccessorTitles = computed(() =>
  (admin.unit?.successors ?? []).map((id) => titleById.value.get(id) ?? id),
);

let pollTimer: number | null = null;

function stopPolling(): void {
  if (pollTimer !== null) {
    window.clearTimeout(pollTimer);
    pollTimer = null;
  }
}

/** 后台生成中时每 3 秒刷新一次，生成完成或失败后自动停下。 */
function schedulePolling(): void {
  stopPolling();
  if (admin.course?.generation_status !== "running") {
    return;
  }
  pollTimer = window.setTimeout(async () => {
    await admin.load(courseId.value);
    schedulePolling();
  }, 3000);
}

onMounted(async () => {
  if (courseId.value) {
    await admin.load(courseId.value);
    schedulePolling();
  }
});

onUnmounted(() => {
  stopPolling();
});

async function select(node: NodeSummary): Promise<void> {
  notice.value = null;
  deleteConfirm.value = false;
  reviewAllConfirm.value = false;
  await admin.selectNode(courseId.value, node);
}

async function toggleReview(node: NodeSummary): Promise<void> {
  reviewAllConfirm.value = false;
  await admin.toggleReview(courseId.value, node);
}

async function submitReviewAll(): Promise<void> {
  if (admin.course?.status === "published") {
    return;
  }
  if (!reviewAllConfirm.value) {
    reviewAllConfirm.value = true;
    notice.value = null;
    return;
  }

  const approved = await admin.approveAll(courseId.value);
  reviewAllConfirm.value = false;
  if (approved !== null) {
    notice.value = `已一键确认 ${approved} 条知识点。`;
  }
}

function openEdit(): void {
  const node = admin.selected;
  if (!node) {
    return;
  }
  editForm.title = node.title;
  editForm.summary = node.summary;
  editForm.content = admin.unit?.content_md ?? "";
  editForm.difficulty = node.difficulty;
  editForm.orderIndex = node.order_index;
  editForm.prerequisites = [...(admin.unit?.prerequisites ?? [])];
  editForm.sourceResourceId = node.source_resource_id ?? "";
  editOpen.value = true;
}

async function submitEdit(): Promise<void> {
  const node = admin.selected;
  if (!node || !editForm.title.trim()) {
    notice.value = "标题不能为空";
    return;
  }

  const payload: NodeUpdate = {
    title: editForm.title.trim(),
    summary: editForm.summary,
    difficulty: editForm.difficulty,
    order_index: editForm.orderIndex,
    prerequisites: editForm.prerequisites.join(","),
    // 传空串表示清空来源资料；不传字段则保持原值。
    source_resource_id: editForm.sourceResourceId,
  };
  if (selectedIsUnit.value) {
    payload.content_md = editForm.content;
  }

  const ok = await admin.saveNode(courseId.value, node.id, payload);
  if (ok) {
    editOpen.value = false;
    notice.value = "节点已保存。";
  }
}

async function submitDeleteNode(): Promise<void> {
  const node = admin.selected;
  if (!node) {
    return;
  }
  if (!deleteConfirm.value) {
    deleteConfirm.value = true;
    return;
  }

  const ok = await admin.removeNode(courseId.value, node.id);
  deleteConfirm.value = false;
  if (ok) {
    notice.value = "节点及其子节点已删除。";
  }
}

async function submitPublish(): Promise<void> {
  if (!publishConfirm.value) {
    publishConfirm.value = true;
    return;
  }

  const ok = await admin.publish(courseId.value);
  publishConfirm.value = false;
  if (ok) {
    notice.value = "课程已发布。";
  }
}

async function submitUnpublish(): Promise<void> {
  if (!unpublishConfirm.value) {
    unpublishConfirm.value = true;
    return;
  }
  const ok = await admin.unpublish(courseId.value);
  unpublishConfirm.value = false;
  if (ok) {
    notice.value = "已撤回发布，现在可以继续修改；改动过的知识点需要重新确认。";
  }
}

function openCourseEdit(): void {
  if (!admin.course) {
    return;
  }
  courseEditForm.title = admin.course.title;
  courseEditForm.description = admin.course.description;
  courseEditOpen.value = true;
}

async function submitCourseEdit(): Promise<void> {
  if (!courseEditForm.title.trim()) {
    notice.value = "课程标题不能为空";
    return;
  }
  courseSaving.value = true;
  try {
    const ok = await admin.updateCourseInfo(courseId.value, {
      title: courseEditForm.title.trim(),
      description: courseEditForm.description,
    });
    if (ok) {
      courseEditOpen.value = false;
      notice.value = "课程信息已保存。";
    }
  } finally {
    courseSaving.value = false;
  }
}

async function submitAdd(): Promise<void> {
  const title = form.title.trim();
  if (!title) {
    notice.value = "请先填写节点标题";
    return;
  }

  const payload: NodeCreate = {
    parent_id: form.parentId || null,
    title,
    summary: form.summary.trim(),
    content_md: form.content,
    difficulty: form.difficulty,
    order_index: form.orderIndex,
    prerequisites: form.prerequisites.join(","),
    source_resource_id: form.sourceResourceId || null,
  };

  adding.value = true;
  try {
    const ok = await admin.addNode(courseId.value, payload);
    if (ok) {
      addOpen.value = false;
      form.parentId = "";
      form.title = "";
      form.summary = "";
      form.content = "";
      form.difficulty = 2;
      form.orderIndex = 0;
      form.prerequisites = [];
      form.sourceResourceId = "";
      notice.value = "节点已创建。";
    }
  } finally {
    adding.value = false;
  }
}

async function submitGenerate(): Promise<void> {
  if (!generateResourceId.value) {
    notice.value = "请先选择一份资料";
    return;
  }
  const ok = await admin.generate(courseId.value, generateResourceId.value);
  if (ok) {
    generateOpen.value = false;
    generateResourceId.value = "";
    notice.value = "已生成草稿，请逐条确认。";
  }
}

async function submitBind(): Promise<void> {
  const node = admin.selected;
  if (!node || !bindResourceId.value) {
    notice.value = "请先选择一个知识点和一份资料";
    return;
  }

  const ok = await admin.bindResource(courseId.value, node.id, bindResourceId.value, locator.value.trim());
  if (ok) {
    locator.value = "";
    notice.value = "资料已绑定到该知识点。";
  }
}

async function removeNodeResource(resourceId: string): Promise<void> {
  const node = admin.selected;
  if (!node) {
    return;
  }
  const ok = await admin.removeResourceLink(courseId.value, node.id, resourceId);
  if (ok) {
    notice.value = "已解除该知识点的资料引用。";
  }
}

async function submitBindCourse(): Promise<void> {
  if (!courseBindId.value) {
    notice.value = "请先选择一份资料";
    return;
  }
  const ok = await admin.bindCourseLink(courseId.value, courseBindId.value);
  if (ok) {
    courseBindId.value = "";
    notice.value = "已绑定到整门课程。";
  }
}

async function removeCourseResource(resourceId: string): Promise<void> {
  const ok = await admin.removeCourseLink(courseId.value, resourceId);
  if (ok) {
    notice.value = "已解除课程级资料绑定。";
  }
}

function exportMarkdown(): void {
  void admin.exportMarkdown(courseId.value);
}
</script>

<template>
  <div class="space-y-6">
    <PageHeader
      eyebrow="Admin / Courses"
      title="课程审阅"
      :description="admin.course?.title ?? '逐条确认知识点，确认完再发布。'"
    >
      <template #actions>
        <button
          type="button"
          class="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900"
          @click="router.push('/admin/courses')"
        >
          返回课程管理
        </button>
        <button
          type="button"
          class="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900"
          @click="exportMarkdown"
        >
          导出 knowledge.md
        </button>
        <button
          type="button"
          class="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900"
          @click="openCourseEdit"
        >
          编辑信息
        </button>
        <button
          v-if="!admin.loading && !hasNodes"
          type="button"
          class="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900 disabled:cursor-not-allowed disabled:opacity-50"
          :disabled="admin.saving || admin.course?.status === 'published'"
          @click="generateOpen = true"
        >
          从资料生成草稿
        </button>
        <button
          type="button"
          class="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900"
          :disabled="admin.saving || admin.course?.status === 'published'"
          @click="submitPublish"
        >
          {{
            admin.course?.status === "published"
              ? "已发布"
              : publishConfirm
                ? "确认发布"
                : "发布课程"
          }}
        </button>
        <button
          type="button"
          class="rounded-md border border-amber-200 bg-white px-3 py-1.5 text-xs font-medium text-amber-700 transition hover:border-amber-300"
          :disabled="admin.saving || admin.course?.status !== 'published'"
          @click="submitUnpublish"
        >
          {{ unpublishConfirm ? "确认撤回发布" : "撤回发布" }}
        </button>
        <button
          type="button"
          class="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-slate-800 disabled:cursor-not-allowed disabled:opacity-50"
          :disabled="admin.course?.status === 'published'"
          @click="addOpen = true"
        >
          新建章 / 知识点
        </button>
      </template>
    </PageHeader>

    <ErrorBanner v-if="admin.error">{{ admin.error }}</ErrorBanner>
    <ErrorBanner v-if="admin.course?.generation_error">
      {{ admin.course.generation_error }}
    </ErrorBanner>

    <p
      v-if="admin.course?.generation_status === 'running'"
      class="rounded-lg bg-sky-50 px-3 py-2 text-xs text-sky-700"
    >
      正在生成知识树，页面会自动刷新…
    </p>
    <p
      v-if="admin.course?.status === 'published'"
      class="rounded-lg bg-amber-50 px-3 py-2 text-xs text-amber-700"
    >
      课程已发布，内容已锁定；要修改请先点右上角「撤回发布」。
    </p>

    <div class="flex flex-wrap items-center gap-3 rounded-xl border border-slate-200 bg-white px-4 py-3 text-xs text-slate-500">
      <span>
        审阅进度：<span class="font-medium text-slate-900">{{ admin.approved }}</span> / {{ admin.total }} 已确认
      </span>
      <StatusBadge v-if="admin.course" :badge="courseStatusBadge(admin.course.status)" />
      <div
        v-if="admin.course?.status !== 'published' && pendingReviewCount > 0"
        class="ml-auto flex items-center gap-2"
      >
        <button
          v-if="reviewAllConfirm"
          type="button"
          class="text-[11px] text-slate-400 transition hover:text-slate-600"
          @click="reviewAllConfirm = false"
        >
          取消
        </button>
        <button
          type="button"
          class="rounded-md border px-3 py-1.5 text-xs font-medium transition disabled:opacity-50"
          :class="
            reviewAllConfirm
              ? 'border-amber-300 bg-amber-50 text-amber-700 hover:border-amber-300'
              : 'border-slate-200 bg-white text-slate-600 hover:border-slate-300 hover:text-slate-900'
          "
          :disabled="admin.saving"
          @click="submitReviewAll"
        >
          {{
            reviewAllConfirm
              ? `确认全部 ${pendingReviewCount} 条？`
              : `一键确认全部（${pendingReviewCount}）`
          }}
        </button>
      </div>
    </div>

    <div v-if="admin.loading" class="text-sm text-slate-400">加载中…</div>

    <div v-else class="grid gap-4 lg:grid-cols-[320px_1fr]">
      <aside class="rounded-2xl border border-slate-200 bg-white p-3">
        <p v-if="!admin.outline.length" class="px-2 py-6 text-center text-xs text-slate-400">
          还没有节点，从资料生成。
        </p>

        <ReviewTree
          v-else
          :nodes="admin.outline"
          :active-id="admin.selected?.id ?? null"
          @select="select"
        />
      </aside>

      <section class="space-y-4">
        <div class="rounded-2xl border border-slate-200 bg-white p-5">
          <p v-if="!admin.selected" class="text-sm text-slate-400">从左侧选择一个节点。</p>

          <div v-else class="space-y-5">
            <div class="flex flex-wrap items-start justify-between gap-3">
              <div class="min-w-0">
                <h2 class="text-lg font-semibold text-slate-900">{{ admin.selected.title }}</h2>
                <p class="mt-1 text-[11px] text-slate-400">
                  {{ selectedIsUnit ? "知识单元" : "章节节点" }} · 难度 {{ admin.selected.difficulty }}/5 ·
                  ID {{ admin.selected.id }}
                </p>
              </div>
              <div class="flex flex-wrap items-center gap-2">
                <StatusBadge :badge="reviewStatusBadge(admin.selected.review_status)" />
                <button
                  type="button"
                  class="rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900"
                  @click="openEdit"
                >
                  编辑
                </button>
                <button
                  type="button"
                  class="rounded-md px-3 py-1.5 text-xs font-medium transition"
                  :class="
                    admin.selected.review_status === 'approved'
                      ? 'border border-slate-200 text-slate-600 hover:border-slate-300 hover:text-slate-900'
                      : 'bg-slate-900 text-white hover:bg-slate-800'
                  "
                  :disabled="admin.saving"
                  @click="toggleReview(admin.selected)"
                >
                  {{ admin.selected.review_status === "approved" ? "撤回为草稿" : "确认这条" }}
                </button>
                <button
                  type="button"
                  class="rounded-md border px-3 py-1.5 text-xs font-medium transition"
                  :class="
                    deleteConfirm
                      ? 'border-red-300 bg-red-50 text-red-600'
                      : 'border-slate-200 text-slate-500 hover:border-red-200 hover:text-red-600'
                  "
                  :disabled="admin.saving"
                  @click="submitDeleteNode"
                >
                  {{ deleteConfirm ? "确认删除整棵子树" : "删除节点" }}
                </button>
              </div>
            </div>

            <p v-if="notice" class="rounded-lg bg-emerald-50 px-3 py-2 text-xs text-emerald-700">
              {{ notice }}
            </p>

            <div v-if="admin.selected.summary">
              <p class="mb-1.5 text-[11px] font-medium text-slate-400">一句话摘要</p>
              <p class="text-sm leading-6 text-slate-600">{{ admin.selected.summary }}</p>
            </div>

            <div v-if="admin.unit" class="grid gap-3 rounded-xl border border-slate-100 bg-slate-50/60 p-3 sm:grid-cols-2">
              <div>
                <p class="mb-1.5 text-[11px] font-medium text-slate-400">先修知识点</p>
                <p class="text-xs leading-5 text-slate-600">
                  {{ selectedPrerequisiteTitles.length ? selectedPrerequisiteTitles.join("、") : "无" }}
                </p>
              </div>
              <div>
                <p class="mb-1.5 text-[11px] font-medium text-slate-400">后继知识点（由先修自动推导）</p>
                <p class="text-xs leading-5 text-slate-600">
                  {{ selectedSuccessorTitles.length ? selectedSuccessorTitles.join("、") : "无" }}
                </p>
              </div>
            </div>

            <div>
              <p class="mb-1.5 text-[11px] font-medium text-slate-400">正文</p>
              <MarkdownContent v-if="admin.unit?.content_md" :content="admin.unit.content_md" />
              <p v-else class="text-sm text-slate-400">（这个节点还没有正文）</p>
            </div>

            <div v-if="admin.unit">
              <p class="mb-1.5 text-[11px] font-medium text-slate-400">来源资料</p>
              <p v-if="!admin.unit.resources.length" class="text-sm text-slate-400">还没有绑定资料。</p>
              <ul v-else class="space-y-1.5">
                <li
                  v-for="ref in admin.unit.resources"
                  :key="ref.resource_id"
                  class="flex flex-wrap items-center gap-2 text-xs text-slate-600"
                >
                  <span class="font-medium text-slate-800">{{ ref.title }}</span>
                  <span v-if="ref.locator" class="text-slate-400">{{ ref.locator }}</span>
                  <button
                    type="button"
                    class="rounded border border-slate-200 px-1.5 py-0.5 text-[10px] text-slate-400 transition hover:border-red-200 hover:text-red-600"
                    :disabled="admin.saving"
                    @click="removeNodeResource(ref.resource_id)"
                  >
                    解除
                  </button>
                </li>
              </ul>

              <div v-if="admin.resources.length" class="mt-4 space-y-2">
                <div class="flex flex-wrap gap-2">
                  <select
                    v-model="bindResourceId"
                    class="h-9 min-w-[220px] rounded-lg border border-slate-200 bg-slate-50 px-2 text-xs text-slate-600 outline-none focus:border-slate-400 focus:bg-white"
                  >
                    <option value="">选择一份资料…</option>
                    <option v-for="resource in admin.resources" :key="resource.id" :value="resource.id">
                      {{ resource.title }}
                    </option>
                  </select>
                  <input
                    v-model="locator"
                    class="h-9 min-w-[180px] rounded-lg border border-slate-200 bg-slate-50 px-2 text-xs outline-none focus:border-slate-400 focus:bg-white"
                    placeholder='定位，如 "第 3–11 页"'
                  />
                  <button
                    type="button"
                    class="h-9 rounded-md border border-slate-200 px-3 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900 disabled:opacity-60"
                    :disabled="admin.saving"
                    @click="submitBind"
                  >
                    绑定资料
                  </button>
                </div>
                <p class="text-[10px] text-slate-400">
                  定位是自由文本：课件写「第 3–11 页」，视频写「00:03:20–00:06:10」。
                </p>
              </div>
              <p v-else class="mt-3 text-[11px] text-slate-400">资源库还没有资料，先去「资源库」上传。</p>
            </div>
          </div>
        </div>

        <div class="rounded-2xl border border-slate-200 bg-white p-5">
          <div class="flex flex-wrap items-center justify-between gap-2">
            <div>
              <h3 class="text-sm font-semibold text-slate-900">课程级资料</h3>
              <p class="mt-1 text-[11px] text-slate-400">
                绑定到整门课（不定位），用于课程总览里的「关联资料」。
              </p>
            </div>
            <div class="flex flex-wrap items-center gap-2">
              <select
                v-model="courseBindId"
                class="h-9 min-w-[200px] rounded-lg border border-slate-200 bg-slate-50 px-2 text-xs text-slate-600 outline-none focus:border-slate-400 focus:bg-white"
              >
                <option value="">选择一份资料…</option>
                <option v-for="resource in admin.resources" :key="resource.id" :value="resource.id">
                  {{ resource.title }}
                </option>
              </select>
              <button
                type="button"
                class="h-9 rounded-md border border-slate-200 px-3 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900"
                :disabled="admin.saving"
                @click="submitBindCourse"
              >
                绑定到课程
              </button>
            </div>
          </div>

          <p v-if="!admin.courseResources.length" class="mt-3 text-xs text-slate-400">还没有课程级绑定。</p>
          <ul v-else class="mt-3 space-y-1.5">
            <li
              v-for="ref in admin.courseResources"
              :key="ref.resource_id"
              class="flex flex-wrap items-center gap-2 text-xs text-slate-600"
            >
              <span class="font-medium text-slate-800">{{ ref.title }}</span>
              <button
                type="button"
                class="rounded border border-slate-200 px-1.5 py-0.5 text-[10px] text-slate-400 transition hover:border-red-200 hover:text-red-600"
                :disabled="admin.saving"
                @click="removeCourseResource(ref.resource_id)"
              >
                解除
              </button>
            </li>
          </ul>
        </div>
      </section>
    </div>

    <AppModal :open="addOpen" title="新建章 / 知识点" @close="addOpen = false">
      <div class="space-y-4">
        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">挂在哪一层</span>
          <select
            v-model="form.parentId"
            class="h-10 w-full rounded-lg border border-slate-200 bg-slate-50 px-3 text-sm outline-none focus:border-slate-400 focus:bg-white"
          >
            <option value="">顶层（新建一章）</option>
            <option v-for="chapter in admin.outline" :key="chapter.id" :value="chapter.id">
              {{ chapter.title }} 之下（新建知识点）
            </option>
          </select>
        </label>

        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">标题</span>
          <input
            v-model="form.title"
            class="h-10 w-full rounded-lg border border-slate-200 bg-slate-50 px-3 text-sm outline-none focus:border-slate-400 focus:bg-white"
            placeholder="例如：数组与链表"
          />
        </label>

        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">一句话摘要（可选）</span>
          <input
            v-model="form.summary"
            class="h-10 w-full rounded-lg border border-slate-200 bg-slate-50 px-3 text-sm outline-none focus:border-slate-400 focus:bg-white"
            placeholder="连续内存与指针跳转的取舍"
          />
        </label>

        <div class="flex flex-wrap items-center gap-3">
          <label class="flex items-center gap-2 text-xs text-slate-600">
            难度
            <input
              v-model.number="form.difficulty"
              type="number"
              min="1"
              max="5"
              class="h-9 w-16 rounded-lg border border-slate-200 bg-slate-50 px-2 text-sm outline-none focus:border-slate-400 focus:bg-white"
            />
          </label>
          <label class="flex items-center gap-2 text-xs text-slate-600">
            同层排序
            <input
              v-model.number="form.orderIndex"
              type="number"
              class="h-9 w-20 rounded-lg border border-slate-200 bg-slate-50 px-2 text-sm outline-none focus:border-slate-400 focus:bg-white"
            />
          </label>
          <span class="text-[11px] text-slate-400">数字越小越靠前；1–5 是难度，默认 2</span>
        </div>

        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">主要来源资料（可选）</span>
          <select
            v-model="form.sourceResourceId"
            class="h-10 w-full rounded-lg border border-slate-200 bg-slate-50 px-3 text-sm outline-none focus:border-slate-400 focus:bg-white"
          >
            <option value="">不指定</option>
            <option v-for="resource in admin.resources" :key="resource.id" :value="resource.id">
              {{ resource.title }}
            </option>
          </select>
        </label>

        <fieldset class="block">
          <legend class="mb-1.5 text-xs font-medium text-slate-600">先修知识点（可多选）</legend>
          <div class="max-h-36 space-y-1 overflow-auto rounded-lg border border-slate-200 bg-slate-50 p-2">
            <label
              v-for="row in flat"
              :key="row.node.id"
              class="flex items-center gap-2 text-[11px] text-slate-600"
            >
              <input
                v-model="form.prerequisites"
                type="checkbox"
                :value="row.node.id"
                class="h-3.5 w-3.5 rounded border-slate-300"
              />
              <span :style="{ paddingLeft: `${row.depth * 10}px` }">{{ row.node.title }}</span>
            </label>
            <p v-if="!flat.length" class="text-[11px] text-slate-400">
              还没有可选的节点，先创建其他节点。
            </p>
          </div>
        </fieldset>

        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">正文 Markdown（可选）</span>
          <textarea
            v-model="form.content"
            rows="6"
            class="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-xs leading-5 outline-none focus:border-slate-400 focus:bg-white"
            placeholder="## 数组与链表&#10;&#10;正文…"
          />
        </label>

        <button
          type="button"
          class="flex h-10 w-full items-center justify-center rounded-lg bg-slate-900 text-sm font-medium text-white transition hover:bg-slate-800 disabled:opacity-60"
          :disabled="adding"
          @click="submitAdd"
        >
          {{ adding ? "创建中…" : "创建节点" }}
        </button>
      </div>
    </AppModal>

    <AppModal :open="editOpen" title="编辑节点" @close="editOpen = false">
      <div class="space-y-4">
        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">标题</span>
          <input
            v-model="editForm.title"
            class="h-10 w-full rounded-lg border border-slate-200 bg-slate-50 px-3 text-sm outline-none focus:border-slate-400 focus:bg-white"
          />
        </label>

        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">一句话摘要</span>
          <input
            v-model="editForm.summary"
            class="h-10 w-full rounded-lg border border-slate-200 bg-slate-50 px-3 text-sm outline-none focus:border-slate-400 focus:bg-white"
          />
        </label>

        <div class="flex flex-wrap items-center gap-3">
          <label class="flex items-center gap-2 text-xs text-slate-600">
            难度
            <input
              v-model.number="editForm.difficulty"
              type="number"
              min="1"
              max="5"
              class="h-9 w-16 rounded-lg border border-slate-200 bg-slate-50 px-2 text-sm outline-none focus:border-slate-400 focus:bg-white"
            />
          </label>
          <label class="flex items-center gap-2 text-xs text-slate-600">
            同层排序
            <input
              v-model.number="editForm.orderIndex"
              type="number"
              class="h-9 w-20 rounded-lg border border-slate-200 bg-slate-50 px-2 text-sm outline-none focus:border-slate-400 focus:bg-white"
            />
          </label>
          <span class="text-[11px] text-slate-400">数字越小越靠前</span>
        </div>

        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">主要来源资料（可选）</span>
          <select
            v-model="editForm.sourceResourceId"
            class="h-10 w-full rounded-lg border border-slate-200 bg-slate-50 px-3 text-sm outline-none focus:border-slate-400 focus:bg-white"
          >
            <option value="">不指定</option>
            <option v-for="resource in admin.resources" :key="resource.id" :value="resource.id">
              {{ resource.title }}
            </option>
          </select>
        </label>

        <fieldset class="block">
          <legend class="mb-1.5 text-xs font-medium text-slate-600">先修知识点（可多选）</legend>
          <div class="max-h-36 space-y-1 overflow-auto rounded-lg border border-slate-200 bg-slate-50 p-2">
            <label
              v-for="row in prerequisiteCandidates"
              :key="row.node.id"
              class="flex items-center gap-2 text-[11px] text-slate-600"
            >
              <input
                v-model="editForm.prerequisites"
                type="checkbox"
                :value="row.node.id"
                class="h-3.5 w-3.5 rounded border-slate-300"
              />
              <span :style="{ paddingLeft: `${row.depth * 10}px` }">{{ row.node.title }}</span>
            </label>
            <p v-if="!prerequisiteCandidates.length" class="text-[11px] text-slate-400">
              没有可选作先修的节点（自己与下级节点已排除）。
            </p>
          </div>
        </fieldset>

        <label v-if="selectedIsUnit" class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">正文 Markdown</span>
          <textarea
            v-model="editForm.content"
            rows="8"
            class="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 font-mono text-xs leading-5 outline-none focus:border-slate-400 focus:bg-white"
          />
        </label>

        <button
          type="button"
          class="flex h-10 w-full items-center justify-center rounded-lg bg-slate-900 text-sm font-medium text-white transition hover:bg-slate-800 disabled:opacity-60"
          :disabled="admin.saving"
          @click="submitEdit"
        >
          {{ admin.saving ? "保存中…" : "保存" }}
        </button>
      </div>
    </AppModal>

    <AppModal :open="generateOpen" title="从资料生成草稿" @close="generateOpen = false">
      <div class="space-y-4">
        <p class="text-xs leading-5 text-slate-500">
          选一份已解析完成的资料，让模型按它草拟「章 → 知识点」。模型会同时填好难度、先修关系和资料定位，
          后继由先修自动推导；结果全部是「待确认」，你只需逐条审阅。课程已有节点时不能生成（先删掉再生成）。
        </p>

        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">资料</span>
          <select
            v-model="generateResourceId"
            class="h-10 w-full rounded-lg border border-slate-200 bg-slate-50 px-3 text-sm outline-none focus:border-slate-400 focus:bg-white"
          >
            <option value="">选择一份资料…</option>
            <option v-for="resource in admin.resources" :key="resource.id" :value="resource.id">
              {{ resource.title }}（{{ resource.status === "ready" ? "已解析" : "未就绪" }}）
            </option>
          </select>
        </label>

        <p v-if="hasNodes" class="text-[11px] text-amber-600">
          当前课程已有节点，生成会被拒绝。
        </p>

        <button
          type="button"
          class="flex h-10 w-full items-center justify-center rounded-lg bg-slate-900 text-sm font-medium text-white transition hover:bg-slate-800 disabled:opacity-60"
          :disabled="admin.saving || !generateResourceId || hasNodes"
          @click="submitGenerate"
        >
          {{ admin.saving ? "生成中（可能要几十秒）…" : "开始生成" }}
        </button>
      </div>
    </AppModal>

    <AppModal :open="courseEditOpen" title="编辑课程信息" @close="courseEditOpen = false">
      <div class="space-y-4">
        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">课程标题</span>
          <input
            v-model="courseEditForm.title"
            class="h-10 w-full rounded-lg border border-slate-200 bg-slate-50 px-3 text-sm outline-none focus:border-slate-400 focus:bg-white"
          />
        </label>

        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">简介</span>
          <textarea
            v-model="courseEditForm.description"
            rows="4"
            class="w-full rounded-lg border border-slate-200 bg-slate-50 px-3 py-2 text-sm outline-none focus:border-slate-400 focus:bg-white"
          />
        </label>

        <p class="text-[11px] leading-5 text-slate-400">
          已发布的课程要先撤回发布后才能修改。
        </p>

        <button
          type="button"
          class="flex h-10 w-full items-center justify-center rounded-lg bg-slate-900 text-sm font-medium text-white transition hover:bg-slate-800 disabled:opacity-60"
          :disabled="courseSaving"
          @click="submitCourseEdit"
        >
          {{ courseSaving ? "保存中…" : "保存" }}
        </button>
      </div>
    </AppModal>
  </div>
</template>
