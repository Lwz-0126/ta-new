import { computed, ref } from "vue";
import { defineStore } from "pinia";

import {
  bindNodeResource,
  createNode,
  getCourse,
  getKnowledgeMarkdown,
  getOutline,
  getUnit,
  reviewNode,
} from "@/api/course.ts";
import { listResources } from "@/api/resource.ts";
import type {
  CourseDetail,
  NodeCreate,
  NodeSummary,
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
  return nodes.reduce((total, node) => total + 1 + countNodes(node.children), 0);
}

function countApproved(nodes: NodeSummary[]): number {
  return nodes.reduce(
    (total, node) =>
      total + (node.review_status === "approved" ? 1 : 0) + countApproved(node.children),
    0,
  );
}

/** 大纲里没有 kind：没有子节点的就是可审阅的知识单元。 */
export function isUnitNode(node: NodeSummary): boolean {
  return node.children.length === 0;
}

export const useCourseAdminStore = defineStore("courseAdmin", () => {
  const course = ref<CourseDetail | null>(null);
  const outline = ref<NodeSummary[]>([]);
  const selected = ref<NodeSummary | null>(null);
  const unit = ref<UnitDetail | null>(null);
  const resources = ref<ResourceSummary[]>([]);
  const loading = ref(false);
  const saving = ref(false);
  const error = ref<string | null>(null);

  const total = computed(() => countNodes(outline.value));
  const approved = computed(() => countApproved(outline.value));

  async function loadUnit(courseId: string, nodeId: string): Promise<void> {
    try {
      unit.value = await getUnit(courseId, nodeId);
    } catch {
      unit.value = null;
    }
  }

  async function load(courseId: string): Promise<void> {
    loading.value = true;
    error.value = null;

    try {
      const [detail, nodes, items] = await Promise.all([
        getCourse(courseId),
        getOutline(courseId),
        listResources().catch(() => [] as ResourceSummary[]),
      ]);

      course.value = detail;
      outline.value = nodes;
      resources.value = items;

      const first = nodes[0] ?? null;
      selected.value = first;
      unit.value = null;
      if (first !== null && isUnitNode(first)) {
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
    if (isUnitNode(node)) {
      await loadUnit(courseId, node.id);
    }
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

  async function addNode(courseId: string, payload: NodeCreate): Promise<boolean> {
    saving.value = true;
    error.value = null;

    try {
      const node = await createNode(courseId, payload);
      outline.value = await getOutline(courseId);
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

  async function exportMarkdown(courseId: string): Promise<void> {
    try {
      const markdown = await getKnowledgeMarkdown(courseId);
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
    loading,
    saving,
    error,
    total,
    approved,
    load,
    selectNode,
    toggleReview,
    addNode,
    bindResource,
    exportMarkdown,
  };
});
