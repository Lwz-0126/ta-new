import type { ResourceRef } from "@/types/index.ts";

export interface SourcePreviewGroup {
  resource: ResourceRef;
  /** 本次实际展示的页码；超过上限时只保留前几页 */
  pages: number[];
  totalPages: number;
}

export const MAX_SOURCE_PREVIEW_PAGES = 12;

// 资料解析器/模型给出的定位，例如「第 3–11 页」「第 2、5 页」「第 4 页」。
const PAGE_LOCATOR =
  /第\s*(\d+(?:\s*[、,，]\s*\d+)*)(?:\s*(?:[–—\-~～至到])\s*(\d+))?\s*页/g;

/** 从 locator 中解析出要展示的页码；不是页码定位（例如时间段、段落）时返回空数组。 */
export function parseLocatorPages(locator?: string | null): number[] {
  if (!locator) {
    return [];
  }

  const pages = new Set<number>();
  for (const match of locator.matchAll(PAGE_LOCATOR)) {
    const [, rawStarts, rawEnd] = match;
    if (!rawStarts) {
      continue;
    }

    if (rawEnd) {
      const start = Number.parseInt(rawStarts.split(/[、,，]/)[0]?.trim() ?? "", 10);
      const end = Number.parseInt(rawEnd, 10);
      if (!Number.isFinite(start) || !Number.isFinite(end)) {
        continue;
      }
      const low = Math.min(start, end);
      const high = Math.max(start, end);
      // 防止异常范围一次渲染几百页；正常范围远小于这个上限。
      for (let page = low; page <= Math.min(high, low + 99); page += 1) {
        if (page > 0) {
          pages.add(page);
        }
      }
    } else {
      for (const token of rawStarts.split(/[、,，]/)) {
        const page = Number.parseInt(token.trim(), 10);
        if (Number.isFinite(page) && page > 0) {
          pages.add(page);
        }
      }
    }
  }

  return [...pages].sort((a, b) => a - b);
}

/** 只有 PDF / PPTX 能按页生成原页图片预览。 */
export function sourcePreviewExtension(resource: ResourceRef): string {
  const ext = (resource.file_ext ?? "").toLowerCase();
  if (ext) {
    return ext;
  }
  const filename = (resource.filename ?? resource.title ?? "").toLowerCase();
  for (const candidate of [".pdf", ".pptx"]) {
    if (filename.endsWith(candidate)) {
      return candidate;
    }
  }
  return "";
}

export function buildSourcePreviewGroups(resources: ResourceRef[]): SourcePreviewGroup[] {
  return resources.flatMap((resource) => {
    const ext = sourcePreviewExtension(resource);
    if (ext !== ".pdf" && ext !== ".pptx") {
      return [];
    }
    const pages = parseLocatorPages(resource.locator);
    if (!pages.length) {
      return [];
    }
    return [
      {
        resource,
        pages: pages.slice(0, MAX_SOURCE_PREVIEW_PAGES),
        totalPages: pages.length,
      },
    ];
  });
}
