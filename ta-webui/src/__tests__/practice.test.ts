import { afterEach, describe, expect, it, vi } from "vite-plus/test";

vi.mock("@/config.ts", () => ({
  apiBaseUrl: "/api",
  demoMode: false,
  agentBackendMode: true,
}));

import { evaluatePractice } from "@/api/agent.ts";
import { setAuthToken } from "@/api/client.ts";

describe("api/agent evaluatePractice", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    setAuthToken(null);
    vi.restoreAllMocks();
  });

  it("submits an answer to the backend evaluate endpoint and returns mastery", async () => {
    setAuthToken("jwt-123");
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(
        JSON.stringify({
          node_id: 12,
          verdict: "correct",
          feedback: "答对了，概念与特点都准确。",
          level: 2,
          level_label: "能跟思路",
          evaluations: 2,
        }),
        { status: 200, headers: { "Content-Type": "application/json" } },
      ),
    );
    globalThis.fetch = fetchMock;

    const result = await evaluatePractice("sess-1", {
      node_id: 12,
      question: "什么是数组？",
      answer: "连续存储，支持随机访问",
    });

    expect(result).toMatchObject({ verdict: "correct", level: 2, evaluations: 2 });
    expect(fetchMock).toHaveBeenCalledTimes(1);
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url as string).toContain("/agent/sessions/sess-1/practice/evaluate");
    expect(init?.method).toBe("POST");
    expect(JSON.parse(init?.body as string)).toEqual({
      node_id: 12,
      question: "什么是数组？",
      answer: "连续存储，支持随机访问",
    });
  });
});
