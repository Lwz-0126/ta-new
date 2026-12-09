import { request } from "./client.ts";
import type { Credentials, TokenResponse } from "@/types/index.ts";

export type { Credentials };

/**
 * 后端登录用的是 `username`，而前端表单里的标识字段历史上叫 `email`。
 * 在这里统一映射，避免「前端发 email、后端要 username」的 422。
 * 允许直接填用户名（如 demo），也允许填邮箱（邮箱本身就是合法用户名）。
 */
function toPayload(credentials: Credentials): { username: string; password: string } {
  return { username: credentials.email.trim(), password: credentials.password };
}

export function login(credentials: Credentials): Promise<TokenResponse> {
  return request<TokenResponse>("/auth/login", {
    method: "POST",
    body: toPayload(credentials),
  });
}

/** 后端注册只返回用户信息（不含 token）；注册成功后立刻登录拿 token。 */
export async function register(credentials: Credentials): Promise<TokenResponse> {
  await request<{ id: number; username: string }>("/auth/register", {
    method: "POST",
    body: toPayload(credentials),
  });
  return login(credentials);
}
