import { request } from "./client.ts";
import type { Credentials, TokenResponse, UserPublic } from "@/types/index.ts";

export type { Credentials };

function payload(credentials: Credentials): { username: string; password: string } {
  return {
    username: credentials.username,
    password: credentials.password,
  };
}

export function login(credentials: Credentials): Promise<TokenResponse> {
  return request<TokenResponse>("/auth/login", { method: "POST", body: payload(credentials) });
}

export function register(credentials: Credentials): Promise<UserPublic> {
  return request<UserPublic>("/auth/register", { method: "POST", body: payload(credentials) });
}
