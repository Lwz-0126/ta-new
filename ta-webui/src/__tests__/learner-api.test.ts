import { afterEach, describe, expect, it, vi } from "vite-plus/test";

vi.mock("@/config.ts", () => ({
  apiBaseUrl: "/api",
  demoMode: false,
  agentBackendMode: true,
}));

import { getMastery } from "@/api/learner.ts";

describe("learner api (real backend)", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("requests /learner/mastery and returns dimension scores", async () => {
    const scores = [
      { label: "概念理解", score: 100 },
      { label: "思路跟随", score: 67 },
      { label: "独立作答", score: 33 },
      { label: "熟练应用", score: 0 },
      { label: "讲解输出", score: 0 },
    ];
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify(scores), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    globalThis.fetch = fetchMock;

    await expect(getMastery()).resolves.toEqual(scores);
    expect(String(fetchMock.mock.calls[0]![0] as string)).toContain("/api/learner/mastery");
  });

  it("passes course_id to /learner/mastery when scoped to a course", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify([{ label: "概念理解", score: 100 }]), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    globalThis.fetch = fetchMock;

    await expect(getMastery("7")).resolves.toEqual([{ label: "概念理解", score: 100 }]);
    expect(String(fetchMock.mock.calls[0]![0] as string)).toContain("/api/learner/mastery?course_id=7");
  });

  it("returns null when no evaluation exists", async () => {
    globalThis.fetch = vi.fn<typeof fetch>().mockResolvedValue(
      new Response("null", {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    await expect(getMastery()).resolves.toBeNull();
  });
});
