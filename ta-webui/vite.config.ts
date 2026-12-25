import tailwindcss from "@tailwindcss/vite";
import vue from "@vitejs/plugin-vue";
import { defineConfig, loadEnv } from "vite-plus";

// 配置文件在 Node 里运行，但浏览器侧的 tsconfig 没装 @types/node，这里补一个最小声明。
declare const process: { cwd(): string };

// 本地后端默认 3000；如本机端口被系统保留，可在 .env.local 里用
// VITE_API_PROXY_TARGET=http://127.0.0.1:8000 覆盖，不需要改这里。
export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const apiProxy = {
    "/api": {
      target: env.VITE_API_PROXY_TARGET || "http://127.0.0.1:3000",
      changeOrigin: true,
      rewrite: (path: string) => path.replace(/^\/api/, ""),
    },
  };

  return {
    plugins: [vue(), tailwindcss()],
    resolve: {
      alias: {
        "@": decodeURIComponent(new URL("./src", import.meta.url).pathname),
      },
    },
    test: {
      environment: "node",
      // 测试固定使用纯前端演示环境，避免受本地 .env.local 切换真实后端的影响。
      env: {
        VITE_DEMO_MODE: "true",
        VITE_AGENT_BACKEND: "false",
      },
    },
    server: {
      port: 5173,
      host: true,
      proxy: apiProxy,
    },
    preview: {
      proxy: apiProxy,
    },
    fmt: {
      printWidth: 100,
    },
    lint: {
      jsPlugins: [{ name: "vite-plus", specifier: "vite-plus/oxlint-plugin" }],
      rules: {
        "vite-plus/prefer-vite-plus-imports": "error",
      },
      options: {
        typeAware: true,
        typeCheck: true,
      },
      overrides: [
        {
          files: ["**/*.ts", "**/*.vue"],
          env: { browser: true },
        },
        {
          files: ["**/*.config.ts"],
          env: { node: true },
        },
      ],
    },
  };
});
