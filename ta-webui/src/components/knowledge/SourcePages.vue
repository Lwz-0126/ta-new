<script setup lang="ts">
import { computed, onBeforeUnmount, reactive, watch } from "vue";

import { getResourcePage } from "@/api/resource.ts";
import { demoMode } from "@/config.ts";
import type { ResourceRef } from "@/types/index.ts";
import {
  buildSourcePreviewGroups,
  sourcePreviewExtension,
  type SourcePreviewGroup,
} from "@/utils/sourcePreview.ts";

interface PreviewImage {
  url: string | null;
  loading: boolean;
  error: boolean;
}

const props = defineProps<{ resources: ResourceRef[] }>();

const groups = computed<SourcePreviewGroup[]>(() =>
  demoMode ? [] : buildSourcePreviewGroups(props.resources),
);

const images = reactive<Record<string, PreviewImage>>({});
const hasPreviewError = computed(() =>
  Object.values(images).some((item) => item.error),
);
let runSeq = 0;

function imageKey(resourceId: string, page: number): string {
  return `${resourceId}:${page}`;
}

function revokeAll(): void {
  for (const item of Object.values(images)) {
    if (item.url) {
      URL.revokeObjectURL(item.url);
    }
  }
}

async function loadImages(next: SourcePreviewGroup[]): Promise<void> {
  const current = ++runSeq;
  revokeAll();
  for (const key of Object.keys(images)) {
    delete images[key];
  }

  for (const group of next) {
    for (const page of group.pages) {
      images[imageKey(group.resource.resource_id, page)] = {
        url: null,
        loading: true,
        error: false,
      };
    }
  }

  // 逐页加载：第一张尽快出现；PPTX 首次请求会触发后端整份导出，后续页走缓存。
  for (const group of next) {
    for (const page of group.pages) {
      if (current !== runSeq) {
        return;
      }
      const key = imageKey(group.resource.resource_id, page);
      const state = images[key];
      if (!state) {
        continue;
      }
      try {
        const blob = await getResourcePage(group.resource.resource_id, page);
        if (current !== runSeq) {
          return;
        }
        const url = URL.createObjectURL(blob);
        if (current !== runSeq) {
          URL.revokeObjectURL(url);
          return;
        }
        images[key] = { url, loading: false, error: false };
      } catch {
        if (current === runSeq) {
          images[key] = { url: null, loading: false, error: true };
          // PPTX 是整份一次性导出：第一页失败通常意味着整份都失败，不再逐页重试拖时间。
          if (sourcePreviewExtension(group.resource) === ".pptx") {
            for (const otherPage of group.pages) {
              const otherKey = imageKey(group.resource.resource_id, otherPage);
              const other = images[otherKey];
              if (other?.loading) {
                images[otherKey] = { url: null, loading: false, error: true };
              }
            }
            break;
          }
        }
      }
    }
  }
}

watch(
  groups,
  (next) => {
    void loadImages(next);
  },
  { immediate: true },
);

onBeforeUnmount(() => {
  runSeq += 1;
  revokeAll();
});
</script>

<template>
  <aside
    v-if="groups.length"
    class="rounded-2xl border border-slate-200 bg-slate-50/60 p-4"
    aria-label="来源原页"
  >
    <div class="border-b border-slate-100 pb-3">
      <p class="text-sm font-semibold text-slate-900">来源原页</p>
      <p class="mt-1 text-[11px] leading-5 text-slate-400">
        直接来自原资料，点击图片可在新窗口放大查看
      </p>
    </div>

    <div class="mt-3 space-y-4">
      <section v-for="group in groups" :key="group.resource.resource_id">
        <p class="truncate text-xs font-medium text-slate-700" :title="group.resource.title">
          {{ group.resource.title }}
        </p>
        <p v-if="group.resource.locator" class="mt-0.5 text-[10px] text-slate-400">
          {{ group.resource.locator }}
        </p>

        <div class="mt-2 grid grid-cols-2 gap-2">
          <div
            v-for="page in group.pages"
            :key="page"
            class="overflow-hidden rounded-lg border border-slate-200 bg-white"
          >
            <a
              v-if="images[imageKey(group.resource.resource_id, page)]?.url"
              :href="images[imageKey(group.resource.resource_id, page)]?.url ?? undefined"
              target="_blank"
              rel="noopener noreferrer"
              class="block"
              :title="`在新窗口查看第 ${page} 页`"
            >
              <img
                :src="images[imageKey(group.resource.resource_id, page)]?.url ?? ''"
                :alt="`${group.resource.title} 第 ${page} 页`"
                loading="lazy"
                class="block h-24 w-full bg-white object-contain"
              />
            </a>
            <div
              v-else
              class="flex h-24 items-center justify-center px-2 text-center text-[10px]"
              :class="
                images[imageKey(group.resource.resource_id, page)]?.error
                  ? 'text-slate-400'
                  : 'text-slate-300'
              "
            >
              {{
                images[imageKey(group.resource.resource_id, page)]?.error
                  ? "无法预览"
                  : "加载中…"
              }}
            </div>
            <p class="border-t border-slate-100 px-1.5 py-1 text-[10px] text-slate-400">
              第 {{ page }} 页
            </p>
          </div>
        </div>

        <p
          v-if="group.totalPages > group.pages.length"
          class="mt-1.5 text-[10px] text-slate-400"
        >
          仅显示前 {{ group.pages.length }} 页（共 {{ group.totalPages }} 页）
        </p>
      </section>
    </div>

    <p
      v-if="hasPreviewError"
      class="mt-3 rounded-md bg-amber-50 px-2.5 py-2 text-[10px] leading-5 text-amber-700"
    >
      部分页面无法预览。PPTX 预览需要本机 PowerPoint 能正常打开该文件；如果原文件本身打不开，请先修复或另存后再上传。
    </p>
  </aside>
</template>
