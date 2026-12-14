import { computed, ref } from "vue";
import { defineStore } from "pinia";

import * as authApi from "@/api/auth.ts";
import { setAuthToken } from "@/api/client.ts";
import { agentBackendMode, demoMode } from "@/config.ts";
import type { Credentials, Role } from "@/types/index.ts";
import { resetDomainStores } from "./reset.ts";

const STORAGE_KEY = "ta.session";

interface Session {
  readonly token: string;
  readonly username: string;
  readonly role: Role;
}

const DEMO_SESSION: Session = {
  token: "demo-token",
  username: "demo",
  role: "admin",
};

function loadSession(): Session | null {
  const raw = localStorage.getItem(STORAGE_KEY);

  // 纯前端演示：没有本地登录态时直接进入 demo 管理员。
  // 混合模式必须走真实后端登录，不能用 demo-token 冒充 JWT。
  if (raw === null) {
    return demoMode && !agentBackendMode ? DEMO_SESSION : null;
  }

  try {
    const parsed = JSON.parse(raw) as Partial<Session>;
    if (typeof parsed.token === "string" && typeof parsed.username === "string") {
      // 从纯演示切到后端模式时，旧的 demo-token 不再可用。
      if (agentBackendMode && parsed.token === DEMO_SESSION.token) {
        localStorage.removeItem(STORAGE_KEY);
        return null;
      }

      return {
        token: parsed.token,
        username: parsed.username,
        role: parsed.role === "admin" ? "admin" : "learner",
      };
    }
  } catch {
    // 损坏的本地状态直接丢弃。
  }

  localStorage.removeItem(STORAGE_KEY);
  return demoMode && !agentBackendMode ? DEMO_SESSION : null;
}

export const useSessionStore = defineStore("session", () => {
  const session = ref<Session | null>(loadSession());

  setAuthToken(session.value?.token ?? null);

  const username = computed(() => session.value?.username ?? null);
  const role = computed<Role>(() => session.value?.role ?? "learner");
  const isAuthenticated = computed(() => session.value !== null);
  const isAdmin = computed(() => session.value?.role === "admin");
  const userName = computed(() => session.value?.username ?? "学习者");
  const initial = computed(() => (userName.value.slice(0, 1) || "?").toUpperCase());

  function persist(next: Session | null): void {
    session.value = next;
    setAuthToken(next?.token ?? null);

    if (next === null) {
      localStorage.removeItem(STORAGE_KEY);
    } else {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
    }
  }

  function adopt(token: string, loginUsername: string, nextRole: Role): void {
    persist({ token, username: loginUsername, role: nextRole });
  }

  function roleFor(loginUsername: string, nextRole?: Role): Role {
    if (nextRole !== undefined) {
      return nextRole;
    }
    // 后端目前只返回 token，没有角色字段；演示账号默认给管理员权限，
    // 其他账号按学习者处理，避免把管理页暴露给普通用户。
    return agentBackendMode && loginUsername === "demo" ? "admin" : "learner";
  }

  async function login(credentials: Credentials): Promise<void> {
    const result = await authApi.login(credentials);
    adopt(result.access_token, credentials.username, roleFor(credentials.username, result.role));
  }

  async function register(credentials: Credentials): Promise<void> {
    // 后端注册接口只返回用户信息，不返回 token；注册成功后立刻登录。
    await authApi.register(credentials);
    await login(credentials);
  }

  async function enterDemo(): Promise<void> {
    if (!demoMode) {
      return;
    }
    adopt(DEMO_SESSION.token, DEMO_SESSION.username, DEMO_SESSION.role);
  }

  function logout(): void {
    persist(null);
    resetDomainStores();
  }

  return {
    session,
    username,
    role,
    isAuthenticated,
    isAdmin,
    userName,
    initial,
    login,
    register,
    enterDemo,
    logout,
  };
});
