import { demoMode } from "@/config.ts";
import { ApiError } from "@/types/errors.ts";
import type {
  BindResult,
  CourseCreate,
  CourseDetail,
  CoursePublic,
  CourseSummary,
  CourseUpdate,
  DeleteResult,
  NodeCreate,
  NodeDetail,
  NodeSummary,
  NodeUpdate,
  ResourceRef,
  ReviewAllResult,
  ReviewStatus,
  UnitDetail,
} from "@/types/index.ts";
import { request, requestBlob } from "./client.ts";

function draftsQuery(includeDrafts: boolean): string {
  return includeDrafts ? "?include_drafts=true" : "";
}

export interface CourseListParams {
  q?: string;
  offset?: number;
  limit?: number;
  includeDrafts?: boolean;
}

export async function listCourses(params: CourseListParams = {}): Promise<CourseSummary[]> {
  const keyword = params.q?.trim() ?? "";
  const offset = params.offset ?? 0;
  if (demoMode) {
    const { listDemoCourses } = await import("@/demo/courses.ts");
    let items = listDemoCourses();
    if (!params.includeDrafts) {
      items = items.filter((course) => course.status === "published");
    }
    if (keyword) {
      const lower = keyword.toLowerCase();
      items = items.filter(
        (course) =>
          course.title.toLowerCase().includes(lower) ||
          course.description.toLowerCase().includes(lower),
      );
    }
    return params.limit === undefined
      ? items.slice(offset)
      : items.slice(offset, offset + params.limit);
  }

  const search = new URLSearchParams();
  if (keyword) {
    search.set("q", keyword);
  }
  if (offset > 0) {
    search.set("offset", String(offset));
  }
  if (params.limit !== undefined) {
    search.set("limit", String(params.limit));
  }
  if (params.includeDrafts) {
    search.set("include_drafts", "true");
  }
  const query = search.toString();
  return request<CourseSummary[]>(`/courses${query ? `?${query}` : ""}`);
}

export async function getCourse(
  courseId: string,
  includeDrafts = false,
): Promise<CourseDetail> {
  if (demoMode) {
    const { getDemoCourseDetail } = await import("@/demo/courses.ts");
    const course = getDemoCourseDetail(courseId);
    if (!course) {
      throw new ApiError(404, "没有找到这门课程");
    }
    return course;
  }

  return request<CourseDetail>(`/courses/${courseId}${draftsQuery(includeDrafts)}`);
}

export async function getUnit(
  courseId: string,
  unitId: string,
  includeDrafts = false,
): Promise<UnitDetail> {
  if (demoMode) {
    const { demoUnits } = await import("@/demo/units.ts");
    const unit = demoUnits[unitId];
    if (!unit) {
      throw new ApiError(404, "没有找到这个知识单元");
    }
    return { ...unit };
  }

  return request<UnitDetail>(
    `/courses/${courseId}/units/${unitId}${draftsQuery(includeDrafts)}`,
  );
}

/** L1/L2 大纲：只有结构 + 审阅状态，不含正文（审阅页用它渲染左侧树）。 */
export async function getOutline(
  courseId: string,
  includeDrafts = false,
): Promise<NodeSummary[]> {
  if (demoMode) {
    const { demoOutline } = await import("@/demo/courses.ts");
    return demoOutline(courseId);
  }

  return request<NodeSummary[]>(`/courses/${courseId}/outline${draftsQuery(includeDrafts)}`);
}

export async function createCourse(payload: CourseCreate): Promise<CoursePublic> {
  if (demoMode) {
    const { createDemoCourse } = await import("@/demo/courses.ts");
    return createDemoCourse(payload);
  }

  return request<CoursePublic>("/courses", { method: "POST", body: payload });
}

export async function createNode(courseId: string, payload: NodeCreate): Promise<NodeDetail> {
  if (demoMode) {
    const { createDemoNode } = await import("@/demo/courses.ts");
    return createDemoNode(courseId, payload);
  }

  return request<NodeDetail>(`/courses/${courseId}/nodes`, { method: "POST", body: payload });
}

/** 人工闸门：draft <-> approved。 */
export async function reviewNode(
  courseId: string,
  nodeId: string,
  reviewStatus: ReviewStatus,
): Promise<NodeDetail> {
  if (demoMode) {
    const { reviewDemoNode } = await import("@/demo/courses.ts");
    return reviewDemoNode(courseId, nodeId, reviewStatus);
  }

  return request<NodeDetail>(`/courses/${courseId}/nodes/${nodeId}/review`, {
    method: "PATCH",
    body: { review_status: reviewStatus },
  });
}

/** 一键确认全部叶子知识点（章节分组在发布时自动确认）。 */
export async function reviewAllNodes(courseId: string): Promise<ReviewAllResult> {
  if (demoMode) {
    const { demoOutline, reviewDemoNode } = await import("@/demo/courses.ts");
    const leaves: NodeSummary[] = [];
    const collect = (nodes: NodeSummary[]): void => {
      for (const node of nodes) {
        if (node.children.length === 0) {
          leaves.push(node);
        } else {
          collect(node.children);
        }
      }
    };
    collect(demoOutline(courseId));
    for (const leaf of leaves) {
      reviewDemoNode(courseId, leaf.id, "approved");
    }
    return { approved: leaves.length };
  }

  return request<ReviewAllResult>(`/courses/${courseId}/review-all`, {
    method: "POST",
  });
}

export async function bindCourseResource(
  courseId: string,
  resourceId: string,
): Promise<BindResult> {
  if (demoMode) {
    const { bindDemoCourseResource } = await import("@/demo/courses.ts");
    return bindDemoCourseResource(courseId, resourceId);
  }

  return request<BindResult>(`/courses/${courseId}/resources/${resourceId}`, { method: "POST" });
}

export async function bindNodeResource(
  courseId: string,
  nodeId: string,
  resourceId: string,
  locator: string,
): Promise<BindResult> {
  if (demoMode) {
    const { bindDemoNodeResource } = await import("@/demo/courses.ts");
    return bindDemoNodeResource(courseId, nodeId, resourceId, locator);
  }

  const query = locator ? `?locator=${encodeURIComponent(locator)}` : "";
  return request<BindResult>(
    `/courses/${courseId}/nodes/${nodeId}/resources/${resourceId}${query}`,
    {
      method: "POST",
    },
  );
}

/** 导出审阅视图（纯文本 Markdown，需带登录态，所以走 blob）。 */
export async function getKnowledgeMarkdown(
  courseId: string,
  includeDrafts = false,
): Promise<string> {
  if (demoMode) {
    const { demoKnowledgeMarkdown } = await import("@/demo/courses.ts");
    return demoKnowledgeMarkdown(courseId);
  }

  const blob = await requestBlob(
    `/courses/${courseId}/knowledge.md${draftsQuery(includeDrafts)}`,
  );
  return blob.text();
}

/** 修改课程标题 / 简介（已发布课程要先撤回发布）。 */
export async function updateCourse(
  courseId: string,
  payload: CourseUpdate,
): Promise<CoursePublic> {
  if (demoMode) {
    const { updateDemoCourse } = await import("@/demo/courses.ts");
    return updateDemoCourse(courseId, payload);
  }

  return request<CoursePublic>(`/courses/${courseId}`, {
    method: "PATCH",
    body: payload,
  });
}

/** 撤回发布：课程回到草稿，之后可以继续修改。 */
export async function unpublishCourse(courseId: string): Promise<CoursePublic> {
  if (demoMode) {
    const { unpublishDemoCourse } = await import("@/demo/courses.ts");
    return unpublishDemoCourse(courseId);
  }

  return request<CoursePublic>(`/courses/${courseId}/unpublish`, { method: "POST" });
}

/** 审阅时修正节点（只改给出的字段）。 */
export async function updateNode(
  courseId: string,
  nodeId: string,
  payload: NodeUpdate,
): Promise<NodeDetail> {
  if (demoMode) {
    const { updateDemoNode } = await import("@/demo/courses.ts");
    return updateDemoNode(courseId, nodeId, payload);
  }

  return request<NodeDetail>(`/courses/${courseId}/nodes/${nodeId}`, {
    method: "PATCH",
    body: payload,
  });
}

/** 发布课程：所有节点都确认后才会成功。 */
export async function publishCourse(courseId: string): Promise<CoursePublic> {
  if (demoMode) {
    const { publishDemoCourse } = await import("@/demo/courses.ts");
    return publishDemoCourse(courseId);
  }

  return request<CoursePublic>(`/courses/${courseId}/publish`, { method: "POST" });
}

/** 用一份已解析资料让模型生成知识树草稿（课程必须为空；模型调用可能几十秒）。 */
export async function generateCourse(courseId: string, resourceId: string): Promise<CourseDetail> {
  if (demoMode) {
    throw new ApiError(400, "当前模式不调用模型，请切换到后端模式后再试");
  }

  return request<CourseDetail>(`/courses/${courseId}/generate`, {
    method: "POST",
    body: { resource_id: resourceId },
    timeoutMs: 300_000,
  });
}

export async function deleteNode(courseId: string, nodeId: string): Promise<DeleteResult> {
  if (demoMode) {
    const { deleteDemoNode } = await import("@/demo/courses.ts");
    return deleteDemoNode(courseId, nodeId);
  }

  return request<DeleteResult>(`/courses/${courseId}/nodes/${nodeId}`, { method: "DELETE" });
}

export async function deleteCourse(courseId: string): Promise<DeleteResult> {
  if (demoMode) {
    const { deleteDemoCourse } = await import("@/demo/courses.ts");
    return deleteDemoCourse(courseId);
  }

  return request<DeleteResult>(`/courses/${courseId}`, { method: "DELETE" });
}

export async function unbindNodeResource(
  courseId: string,
  nodeId: string,
  resourceId: string,
): Promise<DeleteResult> {
  if (demoMode) {
    const { unbindDemoNodeResource } = await import("@/demo/courses.ts");
    return unbindDemoNodeResource(courseId, nodeId, resourceId);
  }

  return request<DeleteResult>(`/courses/${courseId}/nodes/${nodeId}/resources/${resourceId}`, {
    method: "DELETE",
  });
}

export async function unbindCourseResource(
  courseId: string,
  resourceId: string,
): Promise<DeleteResult> {
  if (demoMode) {
    const { unbindDemoCourseResource } = await import("@/demo/courses.ts");
    return unbindDemoCourseResource(courseId, resourceId);
  }

  return request<DeleteResult>(`/courses/${courseId}/resources/${resourceId}`, {
    method: "DELETE",
  });
}

export async function getCourseResources(
  courseId: string,
  includeDrafts = false,
): Promise<ResourceRef[]> {
  if (demoMode) {
    const { demoCourseResources } = await import("@/demo/courses.ts");
    return demoCourseResources(courseId);
  }

  return request<ResourceRef[]>(
    `/courses/${courseId}/resources${draftsQuery(includeDrafts)}`,
  );
}

/** 一步生成知识库：按资料新建草稿课程并生成知识树（全部待确认）。 */
export async function generateCourseFromResource(resourceId: string): Promise<CourseDetail> {
  if (demoMode) {
    throw new ApiError(400, "当前模式不调用模型，请切换到后端模式后再试");
  }

  return request<CourseDetail>(`/courses/from-resource/${resourceId}`, {
    method: "POST",
    timeoutMs: 300_000,
  });
}
