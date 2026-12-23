import { demoMode } from "@/config.ts";
import { ApiError } from "@/types/errors.ts";
import type {
  DeleteResult,
  Fragment,
  FragmentUpdate,
  ResourceContent,
  ResourceDetail,
  ResourceSummary,
} from "@/types/index.ts";
import { request, requestBlob, requestForm } from "./client.ts";

export async function listResources(
  query = "",
  offset = 0,
  limit?: number,
): Promise<ResourceSummary[]> {
  const keyword = query.trim();
  if (demoMode) {
    const { listDemoResources } = await import("@/demo/resources.ts");
    let items = listDemoResources();
    if (keyword) {
      const lower = keyword.toLowerCase();
      items = items.filter(
        (item) =>
          item.title.toLowerCase().includes(lower) ||
          (item.filename ?? "").toLowerCase().includes(lower),
      );
    }
    return limit === undefined ? items.slice(offset) : items.slice(offset, offset + limit);
  }

  const search = new URLSearchParams();
  if (keyword) {
    search.set("q", keyword);
  }
  if (offset > 0) {
    search.set("offset", String(offset));
  }
  if (limit !== undefined) {
    search.set("limit", String(limit));
  }
  const queryString = search.toString();
  return request<ResourceSummary[]>(`/resources${queryString ? `?${queryString}` : ""}`);
}

export async function getResource(resourceId: string): Promise<ResourceDetail> {
  if (demoMode) {
    const { getDemoResource } = await import("@/demo/resources.ts");
    const resource = getDemoResource(resourceId);
    if (!resource) {
      throw new ApiError(404, "没有找到这份材料");
    }
    return resource;
  }

  return request<ResourceDetail>(`/resources/${resourceId}`);
}

export async function uploadResource(
  file: File,
  title: string,
  generateKb = false,
): Promise<ResourceSummary> {
  if (demoMode) {
    const { uploadDemoResource } = await import("@/demo/resources.ts");
    return uploadDemoResource(file, title);
  }

  const form = new FormData();
  form.append("file", file);
  form.append("title", title);
  if (generateKb) {
    form.append("generate_kb", "true");
  }

  return requestForm<ResourceSummary>("/resources", form);
}

/** 解析后的完整 Markdown（给调试 / 查看全文用）。 */
export async function getResourceContent(resourceId: string): Promise<ResourceContent> {
  if (demoMode) {
    const { demoResourceContent } = await import("@/demo/resources.ts");
    return demoResourceContent(resourceId);
  }

  return request<ResourceContent>(`/resources/${resourceId}/content`);
}

export async function deleteResource(resourceId: string): Promise<DeleteResult> {
  if (demoMode) {
    const { deleteDemoResource } = await import("@/demo/resources.ts");
    return deleteDemoResource(resourceId);
  }

  return request<DeleteResult>(`/resources/${resourceId}`, { method: "DELETE" });
}

/** 重新解析：失败重试，或解析器升级后重跑。 */
export async function reparseResource(resourceId: string): Promise<ResourceSummary> {
  if (demoMode) {
    const { reparseDemoResource } = await import("@/demo/resources.ts");
    return reparseDemoResource(resourceId);
  }

  return request<ResourceSummary>(`/resources/${resourceId}/reparse`, { method: "POST" });
}

/** 取原始文件（带登录态走 blob）；PPTX 等浏览器打不开的格式由前端改为下载。 */
export async function getResourceFile(resourceId: string): Promise<Blob> {
  if (demoMode) {
    const { demoResourceFile } = await import("@/demo/resources.ts");
    return demoResourceFile(resourceId);
  }

  return requestBlob(`/resources/${resourceId}/file`);
}

/** 取 PDF / PPTX 的某一页预览图（后端按需渲染，首次打开 PPTX 可能较慢）。 */
export async function getResourcePage(
  resourceId: string,
  page: number,
  signal?: AbortSignal,
): Promise<Blob> {
  return requestBlob(`/resources/${resourceId}/pages/${page}`, {
    signal,
    timeoutMs: 200_000,
  });
}

/** 替换文件：保留资料 id 和课程引用，重新解析。 */
export async function replaceResourceFile(
  resourceId: string,
  file: File,
): Promise<ResourceSummary> {
  if (demoMode) {
    const { replaceDemoResource } = await import("@/demo/resources.ts");
    return replaceDemoResource(resourceId, file);
  }

  const form = new FormData();
  form.append("file", file);
  return requestForm<ResourceSummary>(`/resources/${resourceId}/file`, form, {
    method: "PUT",
  });
}

/** 人工修正片段（定位 / 文字 / 体裁）。 */
export async function updateFragment(
  resourceId: string,
  fragmentId: string,
  payload: FragmentUpdate,
): Promise<Fragment> {
  if (demoMode) {
    const { updateDemoFragment } = await import("@/demo/resources.ts");
    return updateDemoFragment(resourceId, fragmentId, payload);
  }

  return request<Fragment>(`/resources/${resourceId}/fragments/${fragmentId}`, {
    method: "PATCH",
    body: payload,
  });
}
