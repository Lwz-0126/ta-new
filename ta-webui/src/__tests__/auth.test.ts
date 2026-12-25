import { afterEach, describe, expect, it, vi } from "vite-plus/test";

import { login, register } from "@/api/auth.ts";

describe("api/auth", () => {
  const originalFetch = globalThis.fetch;

  afterEach(() => {
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it("posts username and password to /auth/login", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify({ access_token: "token-1", token_type: "bearer" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    globalThis.fetch = fetchMock;

    const result = await login({ username: "learner", password: "secret" });

    expect(result.access_token).toBe("token-1");
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/auth/login");
    expect(init?.body).toBe(JSON.stringify({ username: "learner", password: "secret" }));
  });

  it("posts credentials to /auth/register and returns the public user", async () => {
    const fetchMock = vi.fn<typeof fetch>().mockResolvedValue(
      new Response(JSON.stringify({ id: 7, username: "new_user" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );
    globalThis.fetch = fetchMock;

    const result = await register({ username: "new_user", password: "secret" });

    expect(result).toEqual({ id: 7, username: "new_user" });
    const [url, init] = fetchMock.mock.calls[0]!;
    expect(url).toBe("/api/auth/register");
    expect(init?.body).toBe(JSON.stringify({ username: "new_user", password: "secret" }));
  });
});
