import { describe, expect, it } from "vite-plus/test";

import type { ResourceRef } from "@/types/index.ts";
import { buildSourcePreviewGroups, parseLocatorPages } from "@/utils/sourcePreview.ts";

describe("source page locator", () => {
  it("expands ranges, lists, and ignores timeline locators", () => {
    expect(parseLocatorPages("第 3–11 页")).toEqual([3, 4, 5, 6, 7, 8, 9, 10, 11]);
    expect(parseLocatorPages("第 2、5 页")).toEqual([2, 5]);
    expect(parseLocatorPages("第 4 页；第 8–9 页")).toEqual([4, 8, 9]);
    expect(parseLocatorPages("00:03:20–00:06:10")).toEqual([]);
    expect(parseLocatorPages("第 1 段")).toEqual([]);
    expect(parseLocatorPages(null)).toEqual([]);
  });

  it("only build groups for PDF/PPTX with page locators", () => {
    const resources: ResourceRef[] = [
      {
        resource_id: "1",
        title: "PDF",
        type: "ppt",
        file_ext: ".pdf",
        locator: "第 1–12 页",
      },
      {
        resource_id: "2",
        title: "Markdown",
        type: "ppt",
        file_ext: ".md",
        locator: "第 1 页",
      },
      {
        resource_id: "3",
        title: "Subtitles",
        type: "ppt",
        file_ext: ".srt",
        locator: "00:00:00–00:01:00",
      },
      {
        resource_id: "4",
        title: "PPTX",
        type: "ppt",
        file_ext: ".pptx",
        locator: "第 1–20 页",
      },
    ];

    const groups = buildSourcePreviewGroups(resources);
    expect(groups).toHaveLength(2);
    expect(groups[0]?.resource.resource_id).toBe("1");
    expect(groups[0]?.pages).toHaveLength(12);
    expect(groups[0]?.totalPages).toBe(12);
    expect(groups[1]?.resource.resource_id).toBe("4");
    expect(groups[1]?.pages).toHaveLength(12);
    expect(groups[1]?.totalPages).toBe(20);
  });
});
