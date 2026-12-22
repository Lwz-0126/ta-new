import { computed, ref } from "vue";
import { defineStore } from "pinia";

import { getResource, listResources, uploadResource } from "@/api/resource.ts";
import type { ResourceDetail, ResourceSummary } from "@/types/index.ts";
import { errorMessage } from "@/utils/errors.ts";
import { isLoading, type LoadStatus } from "@/utils/status.ts";

const PAGE_SIZE = 20;

export const useResourcesStore = defineStore("resources", () => {
  const items = ref<ResourceSummary[]>([]);
  const current = ref<ResourceDetail | null>(null);

  const status = ref<LoadStatus>("idle");
  const error = ref<string | null>(null);
  const loading = computed(() => isLoading(status.value));
  const hasMore = ref(false);
  const loadingMore = ref(false);

  const detailLoading = ref(false);
  let detailSeq = 0;

  async function loadAll(query = ""): Promise<void> {
    status.value = "loading";
    error.value = null;

    try {
      items.value = await listResources(query, 0, PAGE_SIZE);
      hasMore.value = items.value.length === PAGE_SIZE;
      status.value = "ready";
    } catch (cause) {
      error.value = errorMessage(cause, "无法加载资源列表");
      status.value = "error";
    }
  }

  async function loadMore(query = ""): Promise<void> {
    if (!hasMore.value || loadingMore.value) {
      return;
    }
    loadingMore.value = true;
    try {
      const page = await listResources(query, items.value.length, PAGE_SIZE);
      items.value = [...items.value, ...page];
      hasMore.value = page.length === PAGE_SIZE;
    } catch (cause) {
      error.value = errorMessage(cause, "无法加载更多资源");
    } finally {
      loadingMore.value = false;
    }
  }

  /** 轮询解析状态时刷新当前已加载的页数，不把用户「加载更多」的页数打回第一页。 */
  async function refreshLoaded(query = ""): Promise<void> {
    const limit = Math.min(500, Math.max(items.value.length, PAGE_SIZE));
    try {
      const page = await listResources(query, 0, limit);
      items.value = page;
      hasMore.value = page.length === limit;
    } catch (cause) {
      error.value = errorMessage(cause, "无法刷新资源列表");
    }
  }

  /** 上传后直接把返回的条目插到列表头部，与后端的创建顺序一致。 */
  async function upload(
    file: File,
    title: string,
    generateKb = false,
  ): Promise<ResourceSummary> {
    const created = await uploadResource(file, title, generateKb);
    items.value.unshift(created);
    return created;
  }

  /**
   * 读取单份材料详情。失败时抛出，由调用方决定提示和是否关闭弹窗。
   */
  async function loadDetail(resourceId: string): Promise<void> {
    const seq = ++detailSeq;
    detailLoading.value = true;
    current.value = null;

    try {
      const detail = await getResource(resourceId);
      if (seq === detailSeq) {
        current.value = detail;
      }
    } finally {
      if (seq === detailSeq) {
        detailLoading.value = false;
      }
    }
  }

  function clearDetail(): void {
    detailSeq++;
    current.value = null;
    detailLoading.value = false;
  }

  function clear(): void {
    clearDetail();
    items.value = [];
    status.value = "idle";
    error.value = null;
    hasMore.value = false;
    loadingMore.value = false;
  }

  return {
    items,
    current,
    status,
    error,
    loading,
    hasMore,
    loadingMore,
    detailLoading,
    loadAll,
    loadMore,
    refreshLoaded,
    upload,
    loadDetail,
    clearDetail,
    clear,
  };
});
