import type {
  BindResult,
  CourseCreate,
  CourseDetail,
  CoursePublic,
  CourseSummary,
  CourseTreeNode,
  NodeCreate,
  NodeDetail,
  NodeSummary,
  ResourceRef,
  ReviewStatus,
} from "@/types/index.ts";
import { demoUnits } from "./units.ts";
import { demoResources } from "./resources.ts";

export const demoCourses: CourseSummary[] = [
  {
    id: "dsa",
    title: "数据结构与算法",
    description: "从线性结构到树与图，用可运行的例子理解复杂度、结构与取舍。",
    status: "published",
    unit_count: 7,
    progress: 42,
  },
  {
    id: "prob",
    title: "概率论与数理统计",
    description: "从样本空间出发，建立条件概率、随机变量与期望的直觉。",
    status: "verified",
    unit_count: 5,
    progress: 20,
  },
];

const dsaTree = [
  {
    id: "dsa-ch1",
    title: "第 1 章 线性结构",
    kind: "chapter" as const,
    children: [
      { id: "array-list", title: "数组与链表", kind: "unit" as const, children: [] },
      { id: "stack-queue", title: "栈与队列", kind: "unit" as const, children: [] },
    ],
  },
  {
    id: "dsa-ch2",
    title: "第 2 章 树",
    kind: "chapter" as const,
    children: [
      { id: "binary-tree", title: "二叉树基础", kind: "unit" as const, children: [] },
      { id: "bst", title: "二叉搜索树", kind: "unit" as const, children: [] },
      { id: "avl", title: "平衡树", kind: "unit" as const, children: [] },
    ],
  },
  {
    id: "dsa-ch3",
    title: "第 3 章 图",
    kind: "chapter" as const,
    children: [
      { id: "graph-repr", title: "图的表示", kind: "unit" as const, children: [] },
      { id: "shortest-path", title: "最短路径", kind: "unit" as const, children: [] },
    ],
  },
];

const probTree = [
  {
    id: "prob-ch1",
    title: "第 1 章 概率基础",
    kind: "chapter" as const,
    children: [
      { id: "sample-space", title: "样本空间与事件", kind: "unit" as const, children: [] },
      { id: "conditional", title: "条件概率", kind: "unit" as const, children: [] },
    ],
  },
  {
    id: "prob-ch2",
    title: "第 2 章 随机变量",
    kind: "chapter" as const,
    children: [
      { id: "discrete-rv", title: "离散随机变量", kind: "unit" as const, children: [] },
      { id: "continuous-rv", title: "连续随机变量", kind: "unit" as const, children: [] },
      { id: "expectation", title: "期望与方差", kind: "unit" as const, children: [] },
    ],
  },
];

export const demoCourseDetails: Record<string, CourseDetail> = {
  dsa: {
    id: "dsa",
    title: "数据结构与算法",
    description: demoCourses[0]?.description ?? "",
    status: "published",
    tree: dsaTree,
  },
  prob: {
    id: "prob",
    title: "概率论与数理统计",
    description: demoCourses[1]?.description ?? "",
    status: "verified",
    tree: probTree,
  },
};

export function demoUnitTitle(unitId: string): string {
  return demoUnits[unitId]?.title ?? unitId;
}

/* ── 可变的演示状态：演示模式下也能「新建 / 审阅 / 绑定」 ─────────────── */

function cloneTree(nodes: CourseTreeNode[]): CourseTreeNode[] {
  return nodes.map((node) => ({ ...node, children: cloneTree(node.children) }));
}

let localCourses: CourseSummary[] = demoCourses.map((course) => ({ ...course }));
let localDetails: Record<string, CourseDetail> = Object.fromEntries(
  Object.entries(demoCourseDetails).map(([key, value]) => [key, { ...value, tree: cloneTree(value.tree) }]),
);

const reviewState = new Map<string, ReviewStatus>();
const nodeSummary = new Map<string, string>();
const nodeDifficulty = new Map<string, number>();
const nodeContent = new Map<string, string>();
const nodePrerequisites = new Map<string, string>();
const nodeResources = new Map<string, ResourceRef[]>();

function findNode(nodes: CourseTreeNode[], nodeId: string): CourseTreeNode | null {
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

function parentOf(nodes: CourseTreeNode[], nodeId: string, parentId: string | null = null): string | null {
  for (const node of nodes) {
    if (node.id === nodeId) {
      return parentId;
    }
    const found = parentOf(node.children, nodeId, node.id);
    if (found !== null) {
      return found;
    }
  }
  return null;
}

function insertNode(nodes: CourseTreeNode[], parentId: string | null, node: CourseTreeNode): boolean {
  if (parentId === null) {
    nodes.push(node);
    return true;
  }
  for (const candidate of nodes) {
    if (candidate.id === parentId) {
      candidate.children.push(node);
      return true;
    }
    if (insertNode(candidate.children, parentId, node)) {
      return true;
    }
  }
  return false;
}

function detailOf(courseId: string): CourseDetail {
  const detail = localDetails[courseId];
  if (!detail) {
    throw new Error("没有找到这门课程");
  }
  return detail;
}

function buildNodeDetail(courseId: string, nodeId: string): NodeDetail {
  const detail = detailOf(courseId);
  const node = findNode(detail.tree, nodeId);
  if (!node) {
    throw new Error("没有找到这个知识点");
  }
  return {
    id: node.id,
    parent_id: parentOf(detail.tree, nodeId),
    order_index: 0,
    title: node.title,
    summary: nodeSummary.get(nodeId) ?? "",
    difficulty: nodeDifficulty.get(nodeId) ?? 2,
    review_status: reviewState.get(nodeId) ?? "draft",
    source_resource_id: null,
    children: [],
    content_md: nodeContent.get(nodeId) ?? "",
    prerequisites: nodePrerequisites.get(nodeId) ?? "",
  };
}

function toSummary(courseId: string, node: CourseTreeNode): NodeSummary {
  const detail = detailOf(courseId);
  return {
    id: node.id,
    parent_id: parentOf(detail.tree, node.id),
    order_index: 0,
    title: node.title,
    summary: nodeSummary.get(node.id) ?? "",
    difficulty: nodeDifficulty.get(node.id) ?? 2,
    review_status: reviewState.get(node.id) ?? "draft",
    source_resource_id: null,
    children: node.children.map((child) => toSummary(courseId, child)),
  };
}

export function listDemoCourses(): CourseSummary[] {
  return localCourses.map((course) => ({ ...course }));
}

export function getDemoCourseDetail(courseId: string): CourseDetail | null {
  const detail = localDetails[courseId];
  return detail ? { ...detail, tree: cloneTree(detail.tree) } : null;
}

export function createDemoCourse(payload: CourseCreate): CoursePublic {
  const id = crypto.randomUUID();
  const description = payload.description ?? "";
  const status = payload.status ?? "draft";
  const course: CourseSummary = { id, title: payload.title, description, status, unit_count: 0, progress: 0 };
  localCourses = [course, ...localCourses];
  localDetails[id] = { id, title: payload.title, description, status, tree: [] };
  return { id, title: payload.title, description, status };
}

export function demoOutline(courseId: string): NodeSummary[] {
  return detailOf(courseId).tree.map((node) => toSummary(courseId, node));
}

export function reviewDemoNode(courseId: string, nodeId: string, status: ReviewStatus): NodeDetail {
  detailOf(courseId);
  reviewState.set(nodeId, status);
  return buildNodeDetail(courseId, nodeId);
}

export function createDemoNode(courseId: string, payload: NodeCreate): NodeDetail {
  const detail = detailOf(courseId);
  const parentId = payload.parent_id ?? null;
  if (parentId !== null && !findNode(detail.tree, parentId)) {
    throw new Error("父节点不属于这门课程");
  }

  const id = crypto.randomUUID();
  const node: CourseTreeNode = {
    id,
    title: payload.title,
    kind: parentId === null ? "chapter" : "unit",
    children: [],
  };
  insertNode(detail.tree, parentId, node);

  if (payload.summary) {
    nodeSummary.set(id, payload.summary);
  }
  if (payload.difficulty !== undefined) {
    nodeDifficulty.set(id, payload.difficulty);
  }
  if (payload.content_md) {
    nodeContent.set(id, payload.content_md);
  }
  if (payload.prerequisites) {
    nodePrerequisites.set(id, payload.prerequisites);
  }

  const summaryCourse = localCourses.find((course) => course.id === courseId);
  if (summaryCourse && parentId !== null) {
    summaryCourse.unit_count += 1;
  }

  return buildNodeDetail(courseId, id);
}

export function bindDemoNodeResource(
  courseId: string,
  nodeId: string,
  resourceId: string,
  locator: string,
): BindResult {
  detailOf(courseId);
  const resource = demoResources.find((item) => item.id === resourceId);
  if (!resource) {
    throw new Error("没有找到这份材料");
  }

  const existing = nodeResources.get(nodeId) ?? [];
  const next = existing.filter((item) => item.resource_id !== resourceId);
  next.push({ resource_id: resource.id, title: resource.title, type: resource.type, locator: locator || null });
  nodeResources.set(nodeId, next);
  return { bound: true };
}

export function bindDemoCourseResource(courseId: string, resourceId: string): BindResult {
  detailOf(courseId);
  if (!demoResources.some((item) => item.id === resourceId)) {
    throw new Error("没有找到这份材料");
  }
  return { bound: true };
}

export function demoNodeResources(nodeId: string): ResourceRef[] {
  return (nodeResources.get(nodeId) ?? []).map((item) => ({ ...item }));
}

export function demoKnowledgeMarkdown(courseId: string): string {
  const detail = detailOf(courseId);
  const nodes = detail.tree.flatMap((chapter) => [chapter, ...chapter.children]);
  const approved = nodes.filter((node) => reviewState.get(node.id) === "approved").length;
  const lines: string[] = [
    `# ${detail.title}`,
    "",
    `> 审阅进度：\`${approved}/${nodes.length}\` 已确认 · 关联资料：0 份`,
    "",
    "## 课程总览（L1）",
    "",
    "| 章节 | 一句话摘要 | 难度 | 审阅状态 |",
    "| --- | --- | :---: | :---: |",
  ];
  for (const chapter of detail.tree) {
    lines.push(
      `| ${chapter.title} | ${nodeSummary.get(chapter.id) ?? "—"} | ${nodeDifficulty.get(chapter.id) ?? 2}/5 | ` +
        `\`${reviewState.get(chapter.id) ?? "draft"}\` |`,
    );
  }
  for (const [index, chapter] of detail.tree.entries()) {
    lines.push("", "---", "", `## ${index + 1}. ${chapter.title}（L2）`, "");
    for (const leaf of chapter.children) {
      const refs = nodeResources.get(leaf.id) ?? [];
      const source = refs.length
        ? " · 来源: " + refs.map((ref) => `\`${ref.title}\`${ref.locator ? ` ${ref.locator}` : ""}`).join("、")
        : "";
      lines.push(
        "<details>",
        `<summary><b>${leaf.title}</b> · 难度 ${nodeDifficulty.get(leaf.id) ?? 2}/5 · ` +
          `[${reviewState.get(leaf.id) ?? "draft"}]${source}</summary>`,
        "",
        nodeContent.get(leaf.id) ?? "_（待补充详细内容）_",
        "</details>",
        "",
      );
    }
  }
  return lines.join("\n") + "\n";
}

