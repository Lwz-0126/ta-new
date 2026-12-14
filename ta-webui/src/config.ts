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
 * 混合演示模式：课程 / 知识库 / 学情等页面继续用 src/demo 数据，
 * 但 Agent 聊天走真实后端 SSE。适合只演示 agent 模块时使用。
 *
 * 需要同时保持 demoMode=true，否则课程接口会去请求尚未实现的 /courses。
 */
export const agentBackendMode =
  import.meta.env.VITE_AGENT_BACKEND === "true" && import.meta.env.MODE !== "test";
