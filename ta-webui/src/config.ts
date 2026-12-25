const DEFAULT_BASE_URL = "/api";
const configuredBaseUrl = import.meta.env.VITE_API_BASE_URL?.trim();

export const apiBaseUrl = (configuredBaseUrl || DEFAULT_BASE_URL).replace(/\/+$/, "");

/**
 * 演示模式：开发环境默认开启，生产环境必须显式设置 VITE_DEMO_MODE=true。
 * 演示数据全部隔离在 src/demo/，通过 api 层动态按需加载，接入真实接口后可整目录删除。
 */
export const demoMode = import.meta.env.DEV
  ? import.meta.env.VITE_DEMO_MODE !== "false"
  : import.meta.env.VITE_DEMO_MODE === "true";

/**
 * 后端 Agent 模式：聊天、会话与模型列表走真实后端接口。
 * demoMode=false 时课程 / 知识库 / 学情等页面也都走真实后端；
 * 该开关独立保留，用于控制聊天页的后端专有 UI（模型下拉、历史会话等）。
 */
export const agentBackendMode =
  import.meta.env.VITE_AGENT_BACKEND === "true" && import.meta.env.MODE !== "test";
