<script setup lang="ts">
import { computed, onMounted, onUnmounted, reactive, ref } from "vue";
import { useRouter } from "vue-router";

import { generateCourseFromResource } from "@/api/course.ts";
import {
  deleteResource,
  getResourceContent,
  getResourceFile,
  reparseResource,
  replaceResourceFile,
  updateFragment,
} from "@/api/resource.ts";
import AppIcon from "@/components/ui/AppIcon.vue";
import AppModal from "@/components/ui/AppModal.vue";
import ErrorBanner from "@/components/ui/ErrorBanner.vue";
import PageHeader from "@/components/ui/PageHeader.vue";
import StatusBadge from "@/components/ui/StatusBadge.vue";
import { useResourcesStore } from "@/stores/resources.ts";
import { useToastStore } from "@/stores/toast.ts";
import type { Fragment, Genre, ResourceContent } from "@/types/index.ts";
import { errorMessage } from "@/utils/errors.ts";
import { genreBadge, resourceStatusBadge } from "@/utils/labels.ts";

const toast = useToastStore();
const resources = useResourcesStore();
const router = useRouter();

const typeFilter = ref("all");
const statusFilter = ref("all");

const uploadOpen = ref(false);
const uploadTitle = ref("");
const uploadFile = ref<File | null>(null);
const uploading = ref(false);
const fileInput = ref<HTMLInputElement | null>(null);
const generateKb = ref(false);
const generating = ref(false);

const detailOpen = ref(false);
const detail = computed(() => resources.current);
const query = ref("");
const contentOpen = ref(false);
const contentLoading = ref(false);
const content = ref<ResourceContent | null>(null);
const deleteConfirm = ref(false);
const reparsing = ref(false);
const reparseConfirm = ref(false);
const replacing = ref(false);
const replaceInput = ref<HTMLInputElement | null>(null);
const visibleFragmentCount = ref(20);
const editingFragmentId = ref<string | null>(null);
const fragmentForm = reactive<{ locator: string; text: string; genre: Genre }>({
  locator: "",
  text: "",
  genre: "讲解",
});
let pollTimer: ReturnType<typeof setTimeout> | null = null;

const filtered = computed(() =>
  resources.items.filter((item) => {
    const typeMatches = typeFilter.value === "all" || item.type === typeFilter.value;
    const statusMatches = statusFilter.value === "all" || item.status === statusFilter.value;
    return typeMatches && statusMatches;
  }),
);

const visibleFragments = computed(
  () => detail.value?.fragments.slice(0, visibleFragmentCount.value) ?? [],
);

const GENRES: Genre[] = ["讲解", "例题", "习题", "参考", "其他"];

function formatBytes(bytes: number): string {
  if (bytes >= 1024 * 1024) {
    return `${(bytes / 1024 / 1024).toFixed(1)} MB`;
  }
  if (bytes >= 1024) {
    return `${(bytes / 1024).toFixed(1)} KB`;
  }
  return `${bytes} B`;
}

function formatDate(value: string): string {
  return new Date(value).toLocaleDateString("zh-CN", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

function load(): void {
  void resources.loadAll(query.value).then(schedulePolling);
}

function stopPolling(): void {
  if (pollTimer !== null) {
    clearTimeout(pollTimer);
    pollTimer = null;
  }
}

/** 有解析中的资料就每 2 秒刷新一次，直到没有 parsing。 */
function schedulePolling(): void {
  stopPolling();
  if (!resources.items.some((item) => item.status === "parsing")) {
    return;
  }
  pollTimer = window.setTimeout(async () => {
    await resources.refreshLoaded(query.value);
    schedulePolling();
  }, 2000);
}

function search(): void {
  load();
}

function loadMore(): void {
  void resources.loadMore(query.value).then(schedulePolling);
}

async function openContent(): Promise<void> {
  if (!detail.value) {
    return;
  }
  contentOpen.value = true;
  contentLoading.value = true;
  content.value = null;
  try {
    content.value = await getResourceContent(detail.value.id);
  } catch (cause) {
    toast.show(errorMessage(cause, "操作失败"));
    contentOpen.value = false;
  } finally {
    contentLoading.value = false;
  }
}

async function removeCurrentResource(): Promise<void> {
  if (!detail.value) {
    return;
  }
  if (!deleteConfirm.value) {
    deleteConfirm.value = true;
    return;
  }
  try {
    await deleteResource(detail.value.id);
    toast.show("材料已删除");
    deleteConfirm.value = false;
    closeDetail();
    await resources.loadAll(query.value);
  } catch (cause) {
    toast.show(errorMessage(cause, "操作失败"));
  }
}

async function reparseCurrent(): Promise<void> {
  if (!detail.value) {
    return;
  }
  if (!reparseConfirm.value) {
    reparseConfirm.value = true;
    return;
  }
  reparsing.value = true;
  try {
    await reparseResource(detail.value.id);
    toast.show("已重新提交解析");
    reparseConfirm.value = false;
    closeDetail();
    await resources.loadAll(query.value);
    schedulePolling();
  } catch (cause) {
    toast.show(errorMessage(cause, "操作失败"));
  } finally {
    reparsing.value = false;
  }
}

function locatorAnchor(locator: string): string {
  const resource = detail.value;
  if (!resource) {
    return "";
  }
  const ext = (resource.file_ext ?? "").toLowerCase();
  if (ext === ".pdf" || (resource.filename ?? "").toLowerCase().endsWith(".pdf")) {
    const match = locator.match(/第\s*(\d+)\s*页/);
    if (match) {
      return `#page=${match[1]}`;
    }
  }
  if (resource.type === "video") {
    const match = locator.match(/(\d{2}):(\d{2}):(\d{2})/);
    if (match) {
      return `#t=${Number(match[1]) * 3600 + Number(match[2]) * 60 + Number(match[3])}`;
    }
  }
  return resource.type === "video" ? "#t=0" : "";
}

async function openOriginal(locator?: string): Promise<void> {
  if (!detail.value) {
    return;
  }
  const ext = (detail.value.file_ext ?? "").toLowerCase();
  const inline =
    ext === ".pdf" ||
    detail.value.type === "video" ||
    [".md", ".txt", ".srt", ".vtt"].includes(ext);
  const win = inline ? window.open("about:blank", "_blank") : null;
  try {
    const blob = await getResourceFile(detail.value.id);
    const url = URL.createObjectURL(blob);
    if (inline) {
      const target = url + locatorAnchor(locator ?? "");
      if (win) {
        win.location.href = target;
      } else {
        window.open(target, "_blank");
      }
    } else {
      const link = document.createElement("a");
      link.href = url;
      link.download = detail.value.filename || detail.value.title || "resource";
      link.click();
      win?.close();
      toast.show("该格式浏览器无法直接预览，已开始下载原件");
    }
    window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
  } catch (cause) {
    win?.close();
    toast.show(errorMessage(cause, "打开失败"));
  }
}

function pickReplacement(): void {
  replaceInput.value?.click();
}

async function onReplaceFile(event: Event): Promise<void> {
  const target = event.target as HTMLInputElement;
  const file = target.files?.[0];
  target.value = "";
  if (!file || !detail.value) {
    return;
  }
  replacing.value = true;
  try {
    await replaceResourceFile(detail.value.id, file);
    toast.show("已替换文件，正在重新解析");
    await resources.loadDetail(detail.value.id);
    await resources.loadAll(query.value);
    schedulePolling();
  } catch (cause) {
    toast.show(errorMessage(cause, "操作失败"));
  } finally {
    replacing.value = false;
  }
}

function startEditFragment(fragment: Fragment): void {
  editingFragmentId.value = fragment.id;
  fragmentForm.locator = fragment.locator ?? "";
  fragmentForm.text = fragment.text;
  fragmentForm.genre = fragment.genre;
}

function cancelEditFragment(): void {
  editingFragmentId.value = null;
}

async function saveFragment(): Promise<void> {
  if (!detail.value || editingFragmentId.value === null) {
    return;
  }
  if (!fragmentForm.text.trim()) {
    toast.show("片段正文不能为空");
    return;
  }
  try {
    await updateFragment(detail.value.id, editingFragmentId.value, {
      locator: fragmentForm.locator,
      text: fragmentForm.text,
      genre: fragmentForm.genre,
    });
    editingFragmentId.value = null;
    await resources.loadDetail(detail.value.id);
    toast.show("片段已保存");
  } catch (cause) {
    toast.show(errorMessage(cause, "保存失败"));
  }
}

function pickFile(event: Event): void {
  const target = event.target as HTMLInputElement;
  uploadFile.value = target.files?.[0] ?? null;
}

async function submitUpload(): Promise<void> {
  if (!uploadFile.value) {
    toast.show("请选择要上传的文件");
    return;
  }

  uploading.value = true;
  const wantKb = generateKb.value;

  try {
    await resources.upload(
      uploadFile.value,
      uploadTitle.value.trim() || uploadFile.value.name,
      wantKb,
    );
    uploadOpen.value = false;
    uploadTitle.value = "";
    uploadFile.value = null;
    generateKb.value = false;
    if (fileInput.value) {
      fileInput.value.value = "";
    }
    toast.show(wantKb ? "已提交解析，完成后会自动生成知识库草稿" : "材料已提交解析");
    schedulePolling();
  } catch (cause) {
    toast.show(errorMessage(cause, "操作失败"));
  } finally {
    uploading.value = false;
  }
}

async function generateCourseFromCurrent(): Promise<void> {
  if (!detail.value) {
    return;
  }
  generating.value = true;
  try {
    const course = await generateCourseFromResource(detail.value.id);
    toast.show("知识库草稿已生成，请逐条确认");
    closeDetail();
    await router.push(`/admin/courses/${course.id}/review`);
  } catch (cause) {
    toast.show(errorMessage(cause, "操作失败"));
  } finally {
    generating.value = false;
  }
}

async function openDetail(resourceId: string): Promise<void> {
  detailOpen.value = true;
  deleteConfirm.value = false;
  reparseConfirm.value = false;
  visibleFragmentCount.value = 20;
  editingFragmentId.value = null;

  try {
    await resources.loadDetail(resourceId);
  } catch (cause) {
    toast.show(errorMessage(cause, "操作失败"));
    detailOpen.value = false;
  }
}

function closeDetail(): void {
  detailOpen.value = false;
  editingFragmentId.value = null;
  reparseConfirm.value = false;
  resources.clearDetail();
}

onMounted(() => {
  load();
});

onUnmounted(() => {
  stopPolling();
});
</script>

<template>
  <div class="space-y-6">
    <PageHeader
      eyebrow="Admin / Resources"
      title="资源库"
      description="上传 PPT / 视频，查看解析状态与结构化片段。"
    >
      <template #actions>
        <button
          type="button"
          class="rounded-md border border-slate-200 bg-white px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300"
          @click="load"
        >
          刷新
        </button>
        <button
          type="button"
          class="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-slate-800"
          @click="uploadOpen = true"
        >
          上传材料
        </button>
      </template>
    </PageHeader>

    <ErrorBanner v-if="resources.error">{{ resources.error }}</ErrorBanner>

    <div class="flex flex-wrap items-center gap-2">
      <input
        v-model="query"
        placeholder="搜索标题 / 文件名 / 正文…"
        class="h-9 min-w-[220px] rounded-md border border-slate-200 bg-white px-2.5 text-xs text-slate-600 outline-none focus:border-slate-400"
        @keyup.enter="search"
      />
      <button
        type="button"
        class="h-9 rounded-md border border-slate-200 bg-white px-3 text-xs font-medium text-slate-600 transition hover:border-slate-300"
        @click="search"
      >
        搜索
      </button>
      <select
        v-model="typeFilter"
        class="rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-600 outline-none focus:border-slate-400"
      >
        <option value="all">全部类型</option>
        <option value="ppt">PPT</option>
        <option value="video">视频</option>
      </select>
      <select
        v-model="statusFilter"
        class="rounded-md border border-slate-200 bg-white px-2.5 py-1.5 text-xs text-slate-600 outline-none focus:border-slate-400"
      >
        <option value="all">全部状态</option>
        <option value="ready">解析完成</option>
        <option value="parsing">解析中</option>
        <option value="imported">已导入（视频等）</option>
        <option value="failed">解析失败</option>
      </select>
      <span class="ml-auto text-[11px] text-slate-400">
        已加载 {{ resources.items.length }} 份材料{{ resources.hasMore ? "（还有更多）" : "" }}
      </span>
    </div>

    <div class="overflow-hidden rounded-2xl border border-slate-200 bg-white">
      <div
        class="hidden grid-cols-[2.2fr_0.7fr_0.8fr_0.7fr_0.5fr] gap-3 border-b border-slate-100 bg-slate-50/60 px-4 py-2.5 text-[10px] font-medium uppercase tracking-wide text-slate-400 md:grid"
      >
        <span>材料</span>
        <span>类型</span>
        <span>状态</span>
        <span>大小</span>
        <span class="text-right">操作</span>
      </div>

      <div v-if="resources.loading" class="space-y-3 p-4">
        <div v-for="index in 4" :key="index" class="h-10 animate-pulse rounded bg-slate-100" />
      </div>

      <div v-else-if="filtered.length === 0" class="px-6 py-12 text-center">
        <AppIcon name="folder_open" class="mx-auto text-3xl text-slate-300" />
        <p class="mt-2 text-sm text-slate-500">还没有材料</p>
      </div>

      <div v-else class="divide-y divide-slate-100">
        <button
          v-for="resource in filtered"
          :key="resource.id"
          type="button"
          class="grid w-full grid-cols-1 gap-2 px-4 py-3 text-left transition hover:bg-slate-50/70 md:grid-cols-[2.2fr_0.7fr_0.8fr_0.7fr_0.5fr] md:items-center md:gap-3"
          @click="openDetail(resource.id)"
        >
          <div class="min-w-0">
            <p class="truncate text-sm font-medium text-slate-800">{{ resource.title }}</p>
            <p class="text-[10px] text-slate-400">{{ formatDate(resource.created_at) }}</p>
          </div>
          <span
            class="w-fit rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[10px] text-slate-500"
          >
            {{ resource.type === "video" ? "VIDEO" : "SLIDE" }}
          </span>
          <StatusBadge :badge="resourceStatusBadge(resource.status)" class="w-fit" />
          <span class="text-[11px] text-slate-500">{{ formatBytes(resource.size_bytes) }}</span>
          <span class="text-right text-[11px] text-slate-400">详情</span>
        </button>
      </div>
    </div>

    <div v-if="resources.items.length && resources.hasMore" class="text-center">
      <button
        type="button"
        class="rounded-md border border-slate-200 bg-white px-4 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900 disabled:opacity-50"
        :disabled="resources.loadingMore"
        @click="loadMore"
      >
        {{ resources.loadingMore ? "加载中…" : "加载更多" }}
      </button>
    </div>

    <AppModal :open="uploadOpen" title="上传材料" @close="uploadOpen = false">
      <div class="space-y-4">
        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">标题（可选）</span>
          <input
            v-model="uploadTitle"
            placeholder="不填则使用文件名"
            class="h-10 w-full rounded-lg border border-slate-200 bg-slate-50 px-3 text-sm outline-none focus:border-slate-400 focus:bg-white"
          />
        </label>

        <label class="block">
          <span class="mb-1.5 block text-xs font-medium text-slate-600">文件</span>
          <input
            ref="fileInput"
            type="file"
            accept=".md,.txt,.pdf,.pptx,.srt,.vtt,.mp4,.mov,.m4v,.webm,.mkv,.avi"
            class="block w-full rounded-lg border border-dashed border-slate-300 bg-slate-50 px-3 py-6 text-xs text-slate-500 file:mr-3 file:rounded-md file:border-0 file:bg-slate-900 file:px-3 file:py-1.5 file:text-xs file:text-white"
            @change="pickFile"
          />
          <span class="mt-1 block text-[10px] text-slate-400">
            支持 MD / TXT / PDF / PPTX / SRT / VTT 与视频；课件建议上传原始 PPTX（PDF 对图示/数组还原度差）
          </span>
        </label>

        <label class="flex items-start gap-2 rounded-lg border border-slate-200 bg-slate-50/60 px-3 py-2">
          <input
            v-model="generateKb"
            type="checkbox"
            class="mt-0.5 h-3.5 w-3.5 rounded border-slate-300"
          />
          <span class="text-[11px] leading-5 text-slate-600">
            解析完成后自动生成知识库草稿
            <span class="block text-[10px] text-slate-400">
              会新建一门课程并调用模型（只取正文前 12000 字），自动填好难度、先修关系和资料定位；结果全部「待确认」，需要人工审核。
            </span>
          </span>
        </label>

        <p class="text-[11px] leading-5 text-slate-400">
          上传后先进入「解析中」，页面会自动刷新直到解析完成；PDF 里的图示/数组通常只能抽成带空格的数字文本。
        </p>

        <button
          type="button"
          class="flex h-10 w-full items-center justify-center rounded-lg bg-slate-900 text-sm font-medium text-white transition hover:bg-slate-800 disabled:cursor-progress disabled:opacity-60"
          :disabled="uploading"
          @click="submitUpload"
        >
          {{ uploading ? "上传中…" : "提交解析" }}
        </button>
      </div>
    </AppModal>

    <AppModal :open="detailOpen" :title="detail?.title ?? '材料详情'" wide @close="closeDetail">
      <div v-if="resources.detailLoading" class="space-y-3">
        <div v-for="index in 4" :key="index" class="h-8 animate-pulse rounded bg-slate-100" />
      </div>

      <div v-else-if="detail" class="space-y-4">
        <div class="flex flex-wrap items-center gap-2">
          <span
            class="rounded border border-slate-200 bg-slate-50 px-1.5 py-0.5 text-[10px] text-slate-500"
          >
            {{ detail.type === "video" ? "VIDEO" : "SLIDE" }}
          </span>
          <StatusBadge :badge="resourceStatusBadge(detail.status)" />
          <span class="text-[11px] text-slate-400">{{ formatBytes(detail.size_bytes) }}</span>
        </div>

        <ErrorBanner v-if="detail.parse_error">{{ detail.parse_error }}</ErrorBanner>

        <div>
          <div class="mb-2 flex items-center justify-between gap-2">
            <p class="text-[11px] font-medium text-slate-400">解析片段</p>
            <span
              v-if="detail.fragments.length > visibleFragmentCount"
              class="text-[10px] text-slate-400"
            >
              已显示 {{ visibleFragmentCount }} / {{ detail.fragments.length }}
            </span>
          </div>
          <div v-if="detail.fragments.length" class="space-y-2">
            <div
              v-for="fragment in visibleFragments"
              :key="fragment.id"
              class="rounded-xl border border-slate-200 bg-slate-50/60 p-3"
            >
              <div class="mb-1 flex flex-wrap items-center gap-2">
                <StatusBadge :badge="genreBadge(fragment.genre)" />
                <span v-if="fragment.locator" class="text-[10px] text-slate-400">
                  {{ fragment.locator }}
                </span>
                <span class="ml-auto flex items-center gap-1">
                  <button
                    v-if="fragment.locator"
                    type="button"
                    class="rounded border border-slate-200 px-1.5 py-0.5 text-[10px] text-slate-400 transition hover:border-slate-300 hover:text-slate-700"
                    @click="openOriginal(fragment.locator)"
                  >
                    打开原页
                  </button>
                  <button
                    v-if="detail.status === 'ready' && editingFragmentId !== fragment.id"
                    type="button"
                    class="rounded border border-slate-200 px-1.5 py-0.5 text-[10px] text-slate-400 transition hover:border-slate-300 hover:text-slate-700"
                    @click="startEditFragment(fragment)"
                  >
                    编辑
                  </button>
                </span>
              </div>

              <div v-if="editingFragmentId === fragment.id" class="space-y-2">
                <div class="flex flex-wrap items-center gap-2">
                  <select
                    v-model="fragmentForm.genre"
                    class="h-8 rounded-lg border border-slate-200 bg-white px-2 text-xs text-slate-600 outline-none focus:border-slate-400"
                  >
                    <option v-for="genre in GENRES" :key="genre" :value="genre">
                      {{ genre }}
                    </option>
                  </select>
                  <input
                    v-model="fragmentForm.locator"
                    placeholder="定位，如 第 3 页 / 00:03:20–00:06:10"
                    class="h-8 min-w-[200px] flex-1 rounded-lg border border-slate-200 bg-white px-2 text-xs outline-none focus:border-slate-400"
                  />
                  <button
                    type="button"
                    class="h-8 rounded-md bg-slate-900 px-3 text-xs font-medium text-white transition hover:bg-slate-800"
                    @click="saveFragment"
                  >
                    保存
                  </button>
                  <button
                    type="button"
                    class="h-8 rounded-md border border-slate-200 px-3 text-xs font-medium text-slate-600 transition hover:border-slate-300"
                    @click="cancelEditFragment"
                  >
                    取消
                  </button>
                </div>
                <textarea
                  v-model="fragmentForm.text"
                  rows="4"
                  class="w-full rounded-lg border border-slate-200 bg-white px-2.5 py-2 text-xs leading-5 outline-none focus:border-slate-400"
                />
              </div>
              <p v-else class="whitespace-pre-wrap text-xs leading-5 text-slate-600">
                {{ fragment.text }}
              </p>
            </div>

            <button
              v-if="detail.fragments.length > visibleFragmentCount"
              type="button"
              class="w-full rounded-lg border border-dashed border-slate-300 py-2 text-xs text-slate-500 transition hover:border-slate-400 hover:text-slate-700"
              @click="visibleFragmentCount += 20"
            >
              显示更多（还有 {{ detail.fragments.length - visibleFragmentCount }} 段）
            </button>
          </div>
          <p
            v-else
            class="rounded-xl border border-dashed border-slate-200 px-4 py-8 text-center text-xs text-slate-400"
          >
            还没有解析片段
          </p>
        </div>

        <div class="flex flex-wrap items-center justify-end gap-2 pt-2">
          <input
            ref="replaceInput"
            type="file"
            class="hidden"
            accept=".md,.txt,.pdf,.pptx,.srt,.vtt,.mp4,.mov,.m4v,.webm,.mkv,.avi"
            @change="onReplaceFile"
          />
          <button
            type="button"
            class="rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900"
            @click="openOriginal()"
          >
            打开原件
          </button>
          <button
            type="button"
            class="rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900 disabled:opacity-60"
            :disabled="replacing || detail.status === 'parsing'"
            @click="pickReplacement"
          >
            {{ replacing ? "替换中…" : "替换文件" }}
          </button>
          <button
            v-if="detail.type !== 'video' && detail.status === 'ready'"
            type="button"
            class="rounded-md bg-slate-900 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-slate-800 disabled:opacity-60"
            :disabled="generating"
            @click="generateCourseFromCurrent"
          >
            {{ generating ? "生成中（可能要几十秒）…" : "生成知识库" }}
          </button>
          <button
            v-if="detail.type !== 'video'"
            type="button"
            class="rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900 disabled:opacity-60"
            :disabled="reparsing"
            @click="reparseCurrent"
          >
            {{
              reparsing
                ? "重新解析中…"
                : reparseConfirm
                  ? "确认覆盖重解析"
                  : "重新解析"
            }}
          </button>
          <button
            v-if="detail.type !== 'video'"
            type="button"
            class="rounded-md border border-slate-200 px-3 py-1.5 text-xs font-medium text-slate-600 transition hover:border-slate-300 hover:text-slate-900"
            @click="openContent"
          >
            查看解析全文
          </button>
          <button
            type="button"
            class="rounded-md border px-3 py-1.5 text-xs font-medium transition"
            :class="
              deleteConfirm
                ? 'border-red-300 bg-red-50 text-red-600'
                : 'border-slate-200 text-slate-500 hover:border-red-200 hover:text-red-600'
            "
            @click="removeCurrentResource"
          >
            {{ deleteConfirm ? "确认删除" : "删除这份材料" }}
          </button>
        </div>
        <p v-if="reparseConfirm" class="text-right text-[11px] text-amber-600">
          重新解析会覆盖所有手工修改过的片段，再点一次「确认覆盖重解析」继续。
        </p>
      </div>
    </AppModal>

    <AppModal :open="contentOpen" title="解析全文" wide @close="contentOpen = false">
      <div v-if="contentLoading" class="space-y-2">
        <div v-for="index in 4" :key="index" class="h-8 animate-pulse rounded bg-slate-100" />
      </div>
      <div v-else-if="content" class="space-y-2">
        <p class="text-[11px] text-slate-400">{{ content.title }} · {{ content.status }}</p>
        <pre
          class="max-h-[60vh] overflow-auto whitespace-pre-wrap rounded-xl border border-slate-200 bg-slate-50 p-4 font-mono text-[11px] leading-5 text-slate-600"
        >{{ content.parsed_markdown }}</pre>
      </div>
    </AppModal>
  </div>
</template>
