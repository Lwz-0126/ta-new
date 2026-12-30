import { createPinia, setActivePinia } from "pinia";
import { afterEach, beforeEach, describe, expect, it, vi } from "vite-plus/test";

vi.mock("@/config.ts", () => ({
  apiBaseUrl: "/api",
  demoMode: false,
  agentBackendMode: true,
}));

import { useProgressStore } from "@/stores/progress.ts";

const courses = [
  {
    course_id: "1", title: "数据结构", percent: 0, completed_units: 0,
    total_units: 5, last_activity_at: "2026-12-01T10:00:00Z", units: [],
  },
  {
    course_id: "2", title: "操作系统", percent: 20, completed_units: 1,
    total_units: 5, last_activity_at: "2026-12-30T10:00:00Z", units: [],
  },
];

function jsonResponse(data: unknown): Response {
  return new Response(JSON.stringify(data), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

describe("progress store mastery scope", () => {
  const originalFetch = globalThis.fetch;
  let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>;

  beforeEach(() => {
    setActivePinia(createPinia());
    const scoresByScope: Record<string, unknown> = {
      "": [{ label: "概念理解", score: 100 }],
      "?course_id=1": [{ label: "概念理解", score: 20 }],
      "?course_id=2": [{ label: "概念理解", score: 80 }],
    };
    fetchMock = vi.fn<typeof fetch>().mockImplementation(async (input) => {
      const url = input as string;
      if (url.includes("/learner/progress")) return jsonResponse(courses);
      if (url.includes("/learner/activity")) return jsonResponse([]);
      const query = url.includes("?") ? url.slice(url.indexOf("?")) : "";
      return jsonResponse(scoresByScope[query] ?? null);
    });
    globalThis.fetch = fetchMock;
  });

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("defaults to the most recently active course and switches scope on demand", async () => {
    const progress = useProgressStore();
    await progress.loadAll();

    expect(progress.masteryScope).toBe("2");
    expect(progress.mastery?.[0]?.score).toBe(80);
    expect(fetchMock.mock.calls.some(([url]) => (url as string).includes("?course_id=2"))).toBe(true);

    await progress.setMasteryScope("1");
    expect(progress.masteryScope).toBe("1");
    expect(progress.mastery?.[0]?.score).toBe(20);

    await progress.setMasteryScope("all");
    expect(progress.masteryScope).toBe("all");
    expect(progress.mastery?.[0]?.score).toBe(100);
    expect(fetchMock.mock.calls.some(([url]) => (url as string).endsWith("/learner/mastery"))).toBe(true);
  });
});
