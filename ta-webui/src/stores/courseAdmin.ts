import { computed, ref } from "vue";
import { defineStore } from "pinia";

import {
  bindCourseResource,
  bindNodeResource,
  createNode,
  deleteNode,
  generateCourse,
  getCourse,
  getCourseResources,
  getKnowledgeMarkdown,
  getOutline,
  getUnit,
  publishCourse,
  reviewAllNodes,
  reviewNode,
  unbindCourseResource,
  unbindNodeResource,
  unpublishCourse,
  updateCourse,
  updateNode,
} from "@/api/course.ts";
import { listResources } from "@/api/resource.ts";
import type {
  CourseDetail,
  CourseUpdate,
  NodeCreate,
  NodeSummary,
  NodeUpdate,
  ResourceRef,
  ResourceSummary,
  ReviewStatus,
  UnitDetail,
} from "@/types/index.ts";
import { errorMessage } from "@/utils/errors.ts";

function findNode(nodes: NodeSummary[], nodeId: string): NodeSummary | null {
  for (const node of nodes) {
    if (node.id === nodeId) {
      return node;
    }
    const found = findNode(node.children, nodeId);
    if (found !== null) {
      return found;
    }
  }
  return null;
}

function countNodes(nodes: NodeSummary[]): number {
  // 章节只是分组，不参与“已确认 / 总数”的审阅进度；只统计叶子知识点。
  return nodes.reduce(
    (total, node) =>
      total + (node.children.length === 0 ? 1 : countNodes(node.children)),
    0,
  );
}

function countApproved(nodes: NodeSummary[]): number {
  return nodes.reduce(
    (total, node) =>
      total +
      (node.children.length === 0 && node.review_status === "approved" ? 1 : 0) +
      countApproved(node.children),
    0,
  );
}

/** 大纲里没有 kind：没有子节点的就是可审阅的知识单元。 */
export function isUnitNode(node: NodeSummary): boolean {
  return node.children.length === 0;
}

function firstLeaf(nodes: NodeSummary[]): NodeSummary | null {
  for (const node of nodes) {
    if (node.children.length === 0) {
      return node;
    }
    const found = firstLeaf(node.children);
    if (found !== null) {
      return found;
    }
  }
  return null;
}

export const useCourseAdminStore = defineStore("courseAdmin", () => {
  const course = ref<CourseDetail | null>(null);
  const outline = ref<NodeSummary[]>([]);
  const selected = ref<NodeSummary | null>(null);
  const unit = ref<UnitDetail | null>(null);
  const resources = ref<ResourceSummary[]>([]);
  const courseResources = ref<ResourceRef[]>([]);
  const loading = ref(false);
  const saving = ref(false);
  const error = ref<string | null>(null);

  const total = computed(() => countNodes(outline.value));
  const approved = computed(() => countApproved(outline.value));

  async function loadUnit(courseId: string, nodeId: string): Promise<void> {
    try {
      unit.value = await getUnit(courseId, nodeId, true);
    } catch {
      unit.value = null;
    }
  }

  async function load(courseId: string): Promise<void> {
    loading.value = true;
    error.value = null;

    try {
      const [detail, nodes, items, linked] = await Promise.all([
        getCourse(courseId, true),
        getOutline(courseId, true),
        listResources().catch(() => [] as ResourceSummary[]),
        getCourseResources(courseId, true).catch(() => [] as ResourceRef[]),
      ]);

      course.value = detail;
      outline.value = nodes;
      resources.value = items;
      courseResources.value = linked;

      const first = firstLeaf(nodes);
      selected.value = first;
      unit.value = null;
      if (first !== null) {
        await loadUnit(courseId, first.id);
      }
    } catch (cause) {
      error.value = errorMessage(cause);
    } finally {
      loading.value = false;
    }
  }

  async function selectNode(courseId: string, node: NodeSummary): Promise<void> {
    selected.value = node;
    unit.value = null;
    await loadUnit(courseId, node.id);
  }

  async function toggleReview(courseId: string, node: NodeSummary): Promise<void> {
    const next: ReviewStatus = node.review_status === "approved" ? "draft" : "approved";
    saving.value = true;
    error.value = null;

    try {
      const updated = await reviewNode(courseId, node.id, next);
      const target = findNode(outline.value, node.id);
      if (target !== null) {
        target.review_status = updated.review_status;
      }
      if (selected.value?.id === node.id) {
        selected.value = { ...selected.value, review_status: updated.review_status };
      }
    } catch (cause) {
      error.value = errorMessage(cause);
    } finally {
      saving.value = false;
    }
  }

  async function approveAll(courseId: string): Promise<number | null> {
    saving.value = true;
    error.value = null;
    try {
      const result = await reviewAllNodes(courseId);
      await refreshOutline(courseId);
      return result.approved;
    } catch (cause) {
      error.value = errorMessage(cause);
      return null;
    } finally {
      saving.value = false;
    }
  }

  async function addNode(courseId: string, payload: NodeCreate): Promise<boolean> {
    saving.value = true;
    error.value = null;

    try {
      const node = await createNode(courseId, payload);
      outline.value = await getOutline(courseId, true);
      const created = findNode(outline.value, node.id);
      if (created !== null) {
        selected.value = created;
        await selectNode(courseId, created);
      }
      return true;
    } catch (cause) {
      error.value = errorMessage(cause);
      return false;
    } finally {
      saving.value = false;
    }
  }

  async function bindResource(
    courseId: string,
    nodeId: string,
    resourceId: string,
    locator: string,
  ): Promise<boolean> {
    saving.value = true;
    error.value = null;

    try {
      await bindNodeResource(courseId, nodeId, resourceId, locator);
      await loadUnit(courseId, nodeId);
      return true;
    } catch (cause) {
      error.value = errorMessage(cause);
      return false;
    } finally {
      saving.value = false;
    }
  }

  async function refreshOutline(courseId: string): Promise<void> {
    outline.value = await getOutline(courseId, true);
    if (selected.value !== null) {
      const fresh = findNode(outline.value, selected.value.id);
      selected.value =
        fresh !== null && isUnitNode(fresh) ? fresh : firstLeaf(outline.value);
      unit.value = null;
      if (selected.value !== null) {
        await loadUnit(courseId, selected.value.id);
      }
    }
  }

  async function saveNode(
    courseId: string,
    nodeId: string,
    payload: NodeUpdate,
  ): Promise<boolean> {
    saving.value = true;
    error.value = null;
    try {
      await updateNode(courseId, nodeId, payload);
      await refreshOutline(courseId);
      return true;
    } catch (cause) {
      error.value = errorMessage(cause);
      return false;
    } finally {
      saving.value = false;
    }
  }

  async function removeNode(courseId: string, nodeId: string): Promise<boolean> {
    saving.value = true;
    error.value = null;
    try {
      await deleteNode(courseId, nodeId);
      const wasSelected = selected.value?.id === nodeId;
      outline.value = await getOutline(courseId, true);
      if (wasSelected) {
        selected.value = firstLeaf(outline.value);
        unit.value = null;
        if (selected.value !== null) {
          await loadUnit(courseId, selected.value.id);
        }
      } else {
        await refreshOutline(courseId);
      }
      return true;
    } catch (cause) {
      error.value = errorMessage(cause);
      return false;
    } finally {
      saving.value = false;
    }
  }

  async function publish(courseId: string): Promise<boolean> {
    saving.value = true;
    error.value = null;
    try {
      await publishCourse(courseId);
      course.value = await getCourse(courseId, true);
      return true;
    } catch (cause) {
      error.value = errorMessage(cause);
      return false;
    } finally {
      saving.value = false;
    }
  }

  async function generate(courseId: string, resourceId: string): Promise<boolean> {
    saving.value = true;
    error.value = null;
    try {
      await generateCourse(courseId, resourceId);
      outline.value = await getOutline(courseId, true);
      selected.value = firstLeaf(outline.value);
      unit.value = null;
      if (selected.value !== null) {
        await loadUnit(courseId, selected.value.id);
      }
      return true;
    } catch (cause) {
      error.value = errorMessage(cause);
      return false;
    } finally {
      saving.value = false;
    }
  }

  async function removeResourceLink(
    courseId: string,
    nodeId: string,
    resourceId: string,
  ): Promise<boolean> {
    saving.value = true;
    error.value = null;
    try {
      await unbindNodeResource(courseId, nodeId, resourceId);
      await loadUnit(courseId, nodeId);
      return true;
    } catch (cause) {
      error.value = errorMessage(cause);
      return false;
    } finally {
      saving.value = false;
    }
  }

  async function bindCourseLink(courseId: string, resourceId: string): Promise<boolean> {
    saving.value = true;
    error.value = null;
    try {
      await bindCourseResource(courseId, resourceId);
      courseResources.value = await getCourseResources(courseId, true);
      return true;
    } catch (cause) {
      error.value = errorMessage(cause);
      return false;
    } finally {
      saving.value = false;
    }
  }

  async function removeCourseLink(courseId: string, resourceId: string): Promise<boolean> {
    saving.value = true;
    error.value = null;
    try {
      await unbindCourseResource(courseId, resourceId);
      courseResources.value = await getCourseResources(courseId, true);
      return true;
    } catch (cause) {
      error.value = errorMessage(cause);
      return false;
    } finally {
      saving.value = false;
    }
  }

  async function updateCourseInfo(courseId: string, payload: CourseUpdate): Promise<boolean> {
    saving.value = true;
    error.value = null;
    try {
      await updateCourse(courseId, payload);
      course.value = await getCourse(courseId, true);
      return true;
    } catch (cause) {
      error.value = errorMessage(cause);
      return false;
    } finally {
      saving.value = false;
    }
  }

  async function unpublish(courseId: string): Promise<boolean> {
    saving.value = true;
    error.value = null;
    try {
      await unpublishCourse(courseId);
      course.value = await getCourse(courseId, true);
      return true;
    } catch (cause) {
      error.value = errorMessage(cause);
      return false;
    } finally {
      saving.value = false;
    }
  }

  async function exportMarkdown(courseId: string): Promise<void> {
    try {
      const markdown = await getKnowledgeMarkdown(courseId, true);
      const blob = new Blob([markdown], { type: "text/markdown;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const anchor = document.createElement("a");
      anchor.href = url;
      anchor.download = `${course.value?.title ?? "course"}-knowledge.md`;
      anchor.click();
      URL.revokeObjectURL(url);
    } catch (cause) {
      error.value = errorMessage(cause);
    }
  }

  return {
    course,
    outline,
    selected,
    unit,
    resources,
    courseResources,
    loading,
    saving,
    error,
    total,
    approved,
    load,
    selectNode,
    toggleReview,
    approveAll,
    addNode,
    bindResource,
    saveNode,
    removeNode,
    publish,
    unpublish,
    generate,
    removeResourceLink,
    bindCourseLink,
    removeCourseLink,
    updateCourseInfo,
    exportMarkdown,
  };
});
