import { demoMode } from "@/config.ts";
import { ApiError } from "@/types/errors.ts";
import type { DeleteResult, ResourceContent, ResourceDetail, ResourceSummary } from "@/types/index.ts";
import { request, requestForm } from "./client.ts";

export async function listResources(query = ""): Promise<ResourceSummary[]> {
  if (demoMode) {
    const { listDemoResources } = await import("@/demo/resources.ts");
    return listDemoResources();
  }

  const q = query.trim();
  return request<ResourceSummary[]>(`/resources${q ? `?q=${encodeURIComponent(q)}` : ""}`);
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
