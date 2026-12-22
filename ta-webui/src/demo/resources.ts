import type {
  DeleteResult,
  Fragment,
  FragmentUpdate,
  ResourceContent,
  ResourceDetail,
  ResourceSummary,
} from "@/types/index.ts";

export const demoResources: ResourceSummary[] = [
  {
    id: "bst-slides",
    title: "二叉搜索树 · 课堂讲义",
    type: "ppt",
    status: "ready",
    size_bytes: 2_400_000,
    created_at: "2026-11-02T10:12:00+08:00",
  },
  {
    id: "bst-video",
    title: "BST 删除演示",
    type: "video",
    status: "ready",
    size_bytes: 88_000_000,
    created_at: "2026-11-03T15:30:00+08:00",
  },
  {
    id: "complexity-slides",
    title: "复杂度与线性结构 · 课堂讲义",
    type: "ppt",
    status: "ready",
    size_bytes: 1_800_000,
    created_at: "2026-10-28T09:00:00+08:00",
  },
  {
    id: "prob-slides",
    title: "条件概率 · 课堂讲义",
    type: "ppt",
    status: "parsing",
    size_bytes: 3_100_000,
    created_at: "2026-11-06T11:20:00+08:00",
  },
];

export const demoResourceDetails: Record<string, ResourceDetail> = {
  "bst-slides": {
    ...demoResources[0]!,
    fragments: [
      {
        id: "f1",
        text: "对任意节点，左子树所有键都小于它，右子树所有键都大于它。",
        locator: "第 12 页",
        genre: "讲解",
      },
      {
        id: "f2",
        text: "删除有两个孩子的节点时，用中序后继替换，再删除后继。",
        locator: "第 16 页",
        genre: "讲解",
      },
      {
        id: "f3",
        text: "给定序列 8, 3, 10, 1, 6, 14，画出插入后的 BST。",
        locator: "第 18 页",
        genre: "习题",
      },
    ],
  },
  "bst-video": {
    ...demoResources[1]!,
    fragments: [
      {
        id: "f4",
        text: "演示删除叶子节点、单孩子节点和双孩子节点三种情况。",
        locator: "00:03:20–00:06:10",
        genre: "例题",
      },
    ],
  },
  "complexity-slides": {
    ...demoResources[2]!,
    fragments: [
      {
        id: "f5",
        text: "数组随机访问 O(1)，链表头部插入 O(1)，选择取决于读写比例。",
        locator: "第 6 页",
        genre: "讲解",
      },
    ],
  },
  "prob-slides": {
    ...demoResources[3]!,
    fragments: [],
    parse_error: null,
  },
};

let localResources: ResourceSummary[] = demoResources.map((item) => ({ ...item }));
let localDetails: Record<string, ResourceDetail> = Object.fromEntries(
  Object.entries(demoResourceDetails).map(([key, value]) => [
    key,
    { ...value, fragments: value.fragments.map((fragment) => ({ ...fragment })) },
  ]),
);

export function listDemoResources(): ResourceSummary[] {
  return localResources.map((item) => ({ ...item }));
}

export function getDemoResource(resourceId: string): ResourceDetail | null {
  const detail = localDetails[resourceId];
  if (!detail) {
    return null;
  }
  return {
    ...detail,
    fragments: detail.fragments.map((fragment) => ({ ...fragment })),
  };
}

export function uploadDemoResource(file: File, title: string): ResourceSummary {
  const created: ResourceDetail = {
    id: crypto.randomUUID(),
    title: title || file.name,
    type: file.name.toLowerCase().endsWith(".mp4") ? "video" : "ppt",
    status: "parsing",
    size_bytes: file.size,
    created_at: new Date().toISOString(),
    fragments: [],
    parse_error: null,
  };
  localResources.unshift(created);
  localDetails[created.id] = created;
  return {
    id: created.id,
    title: created.title,
    type: created.type,
    status: created.status,
    size_bytes: created.size_bytes,
    created_at: created.created_at,
  };
}

export function resetDemoResources(): void {
  localResources = demoResources.map((item) => ({ ...item }));
  localDetails = Object.fromEntries(
    Object.entries(demoResourceDetails).map(([key, value]) => [
      key,
      { ...value, fragments: value.fragments.map((fragment) => ({ ...fragment })) },
    ]),
  );
}

/** 演示模式下的「解析全文」：用片段拼回一份 Markdown。 */
export function demoResourceContent(resourceId: string): ResourceContent {
  const detail = localDetails[resourceId];
  if (!detail) {
    throw new Error("没有找到这份材料");
  }
  return {
    id: detail.id,
    title: detail.title,
    status: detail.status,
    parsed_markdown: detail.fragments
      .map((fragment) => (fragment.locator ? `## ${fragment.locator}\n\n${fragment.text}` : fragment.text))
      .join("\n\n"),
  };
}

export function deleteDemoResource(resourceId: string): DeleteResult {
  localResources = localResources.filter((item) => item.id !== resourceId);
  delete localDetails[resourceId];
  return { deleted: true };
}

/** 演示模式没有真实解析器：重新解析就直接返回当前摘要。 */
export function reparseDemoResource(resourceId: string): ResourceSummary {
  const resource = localResources.find((item) => item.id === resourceId);
  if (!resource) {
    throw new Error("没有找到这份材料");
  }
  return { ...resource };
}

/** 演示模式下「打开原件」：用解析全文拼一个文本 Blob。 */
export function demoResourceFile(resourceId: string): Blob {
  return new Blob([demoResourceContent(resourceId).parsed_markdown], {
    type: "text/plain;charset=utf-8",
  });
}

export function replaceDemoResource(resourceId: string, file: File): ResourceSummary {
  const resource = localResources.find((item) => item.id === resourceId);
  if (!resource) {
    throw new Error("没有找到这份材料");
  }
  const dot = file.name.lastIndexOf(".");
  const ext = dot >= 0 ? file.name.slice(dot).toLowerCase() : "";
  const video = /\.(mp4|mov|m4v|webm|mkv|avi)$/i.test(file.name);
  resource.filename = file.name;
  resource.file_ext = ext;
  resource.type = video ? "video" : "ppt";
  resource.status = video ? "imported" : "ready";
  resource.size_bytes = file.size;
  const detail = localDetails[resourceId];
  if (detail) {
    detail.filename = file.name;
    detail.file_ext = ext;
    detail.type = resource.type;
    detail.status = resource.status;
    detail.size_bytes = file.size;
    detail.fragments = [];
  }
  return { ...resource };
}

export function updateDemoFragment(
  resourceId: string,
  fragmentId: string,
  payload: FragmentUpdate,
): Fragment {
  const detail = localDetails[resourceId];
  const fragment = detail?.fragments.find((item) => item.id === fragmentId);
  if (!fragment) {
    throw new Error("没有找到这个片段");
  }
  if (payload.locator !== undefined) {
    fragment.locator = payload.locator;
  }
  if (payload.text !== undefined) {
    fragment.text = payload.text;
  }
  if (payload.genre !== undefined) {
    fragment.genre = payload.genre;
  }
  return { ...fragment };
}
