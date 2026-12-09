import { demoMode } from "@/config.ts";
import { ApiError } from "@/types/errors.ts";
import type {
  BindResult,
  CourseCreate,
  CourseDetail,
  CoursePublic,
  CourseSummary,
  NodeCreate,
  NodeDetail,
  NodeSummary,
  ReviewStatus,
  UnitDetail,
} from "@/types/index.ts";
import { request, requestBlob } from "./client.ts";

export async function listCourses(): Promise<CourseSummary[]> {
  if (demoMode) {
    const { listDemoCourses } = await import("@/demo/courses.ts");
    return listDemoCourses();
  }

  return request<CourseSummary[]>("/courses");
}

export async function getCourse(courseId: string): Promise<CourseDetail> {
  if (demoMode) {
    const { getDemoCourseDetail } = await import("@/demo/courses.ts");
    const course = getDemoCourseDetail(courseId);
    if (!course) {
      throw new ApiError(404, "没有找到这门课程");
    }
    return course;
  }

  return request<CourseDetail>(`/courses/${courseId}`);
}

export async function getUnit(courseId: string, unitId: string): Promise<UnitDetail> {
  if (demoMode) {
    const { demoUnits } = await import("@/demo/units.ts");
    const unit = demoUnits[unitId];
    if (!unit) {
      throw new ApiError(404, "没有找到这个知识单元");
    }
    return { ...unit };
  }

  return request<UnitDetail>(`/courses/${courseId}/units/${unitId}`);
}

/** L1/L2 大纲：只有结构 + 审阅状态，不含正文（审阅页用它渲染左侧树）。 */
export async function getOutline(courseId: string): Promise<NodeSummary[]> {
  if (demoMode) {
    const { demoOutline } = await import("@/demo/courses.ts");
    return demoOutline(courseId);
  }

  return request<NodeSummary[]>(`/courses/${courseId}/outline`);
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
  return request<BindResult>(`/courses/${courseId}/nodes/${nodeId}/resources/${resourceId}${query}`, {
    method: "POST",
  });
}

/** 导出审阅视图（纯文本 Markdown，需带登录态，所以走 blob）。 */
export async function getKnowledgeMarkdown(courseId: string): Promise<string> {
  if (demoMode) {
    const { demoKnowledgeMarkdown } = await import("@/demo/courses.ts");
    return demoKnowledgeMarkdown(courseId);
  }

  const blob = await requestBlob(`/courses/${courseId}/knowledge.md`);
  return blob.text();
}
