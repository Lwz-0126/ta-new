# ta-webui

教学智能体前端应用，基于 Vue 3、TypeScript 与 Tailwind CSS 构建，内置可离线体验的演示模式。

```bash
pnpm install
pnpm dev        # 默认监听 http://localhost:5173，/api 代理到 127.0.0.1:3000
```

## 页面

| 路径 | 页面 | 说明 |
| --- | --- | --- |
| `/` | 智能家教 | 对话主入口，支持课程与单元上下文、录音及朗读 |
| `/knowledge` | 知识库 | 课程列表 |
| `/knowledge/:courseId` | 课程结构 | 知识树、单元 Markdown、先修关系与引用资源 |
| `/progress` | 学情诊断 | 课程进度、单元状态与专项诊断 |
| `/admin` | 管理控制台 | 服务状态与管理入口 |
| `/admin/resources` | 资源库 | 资料上传、解析状态与切片详情 |
| `/admin/agent` | 智能体 | 工具与提示词版本管理 |
| `/admin/voices` | 音色管理 | 查看 / 试听 / 上传（或现场录制）/ 切换 / 删除自定义音色 |
| `/login` | 登录 / 注册 | 接入 FastAPI 认证，使用用户名和密码 |
| `/system` | 系统状态 | `/health` 与 `/ready` 状态探针 |

## 技术栈

- Vue 3 + TypeScript + Vue Router + Pinia
- Tailwind CSS，本地构建，不依赖外部 CDN
- markdown-it + DOMPurify

## 目录结构

```text
src/
├── main.ts / App.vue      应用入口与 401 全局失效处理
├── assets/styles.css      Tailwind 入口、Markdown 与 Toast 过渡样式
├── router/index.ts        路由表与登录、管理员权限守卫
├── config.ts              统一导出 apiBaseUrl、demoMode 与 agentBackendMode 开关
├── types/                 最底层领域模型、ApiError 与 FieldError
├── api/                   唯一 HTTP 请求层，统一超时、Bearer Token、401 与取消控制
├── utils/                 纯函数工具层，仅依赖 types/
├── stores/                Pinia 状态管理与登出重置
├── composables/           浏览器语音能力适配：useRecorder 与 useTts
├── demo/                  演示数据与内存导师会话，仅由 api 层在演示模式下动态导入
├── components/            按 layout、ui、chat、knowledge、progress 拆分的组件
└── views/                 对话、知识库、学情、管理、登录、系统与 404 页面
```

## 依赖方向

单向依赖，上层依赖下层，同层之间不互相引用：

```text
views ─┐
       ├─→ stores ─┐
components ─┘      ├─→ api ──(dynamic)─→ demo（演示分支）
       └─→ composables ─┘
                            ↓
               utils ───→ types（叶子层，无外部依赖）
```

- **`types/` 是最底层**：存放领域模型与 `ApiError`，不依赖任何内部模块。
- **`utils/` 是纯函数叶子**：只允许依赖 `types/`，不导入 `api/`、`stores/` 或组件。
- **`views/` 不直接调用业务 API**，也不导入 `demo/`，只读取 store 与配置。
- **`components/ui/` 是无业务耦合的通用组件**；布局壳与状态轮询组件放在 `components/layout/`。
- **`api/` 是唯一的请求出口**：`demo/` 通过动态 `import("@/demo/...")` 隔离在此，关闭演示后生产包不会打入演示数据。

## 认证与演示

- 除 `/login` 外，所有页面均通过路由守卫要求先登录，未登录会跳转到 `/login?next=...`。
- 真实登录与注册调用 `/api/auth/login` 与 `/api/auth/register`，请求体字段是 `username` 和 `password`；会话保存在 `localStorage` 的 `ta.session` 中。
- 开发环境 `demoMode` 默认开启，课程、进度、资源来自 `src/demo/`；纯演示模式会自动进入 demo 管理员。
- **混合演示模式**：保持 `VITE_DEMO_MODE=true`，同时设置 `VITE_AGENT_BACKEND=true`。这样课程和知识库仍用演示数据，但聊天、工具清单、提示词清单走真实后端。
- 后端默认运行在 `3000`，Vite 的 `/api` 代理目标已对齐；聊天会话 id 存在 `localStorage` 的 `ta.chatSession`，刷新页面会恢复上一个后端会话。
- 管理员页面按 `session.isAdmin` 控制，路由通过 `meta.requiresAdmin` 守卫；后端暂未返回角色字段，混合模式下演示账号 `demo` 默认按管理员处理。
- 完全关闭演示模式：在 `.env.local` 中设置 `VITE_DEMO_MODE=false`。注意课程、资源等接口尚未实现，聊天以外的页面会报错，演示 agent 模块时不要这样配。

### 混合模式启动

```bash
# 终端 1：真实后端（读 .env 里的模型配置）
cd ta-backend
uv run dev

# 终端 2：前端
cd ta-webui
pnpm dev
```

打开 `http://localhost:5173`，用真实账号登录（首次先在登录页注册）。聊天页右上角出现“后端 Agent”标记，说明 SSE 请求已经打到后端。

## 对话与语音

- 对话使用 `/api/agent/sessions` 与 `/api/agent/sessions/{id}/messages`。
- 录音：`MediaRecorder` 录制后在浏览器转成 16k 单声道 WAV → `POST /api/speech/transcribe`（multipart 字段 `file`）；演示模式使用浏览器 `SpeechRecognition`。
- 朗读：`POST /api/speech/tts/stream`（JSON `{ text, format, reference_id }`）流式返回音频分片，由 WebAudio 边收边播；演示模式使用 `speechSynthesis`。
- 音色：`useVoiceStore` 从 `GET /api/speech/voices` 拉取已注册音色，本地用 `localStorage["ta.voiceId"]` 记住当前选择；对话消息卡片显示 `1.0x · 音色名`。选中音色若在服务端已不存在（合成返回 `SPEECH_VOICE_NOT_FOUND`），自动回退到默认音色。
- 音色管理页 `/admin/voices`：上传自定义音色（名称 `^[A-Za-z0-9_-]{1,40}$`、逐字文本、选择 WAV 或现场录制最长 30 秒并自动转 16k 单声道），创建后自动设为当前音色；默认 / 内置音色受保护不可删除。
- 语音接口需要登录（Bearer token），`/api/speech/health` 免登录，用于判断远端 TTS/ASR 是否可用；远端不可用时朗读 / 识别自动降级到浏览器能力。
- 长文本合成较慢：后端按 120 字一段串行合成，前端对 TTS 请求设置了 15 分钟超时。
- 消息始终显示文字，语音作为增强能力。

## 命令

```bash
pnpm dev          # 启动开发服务器，默认端口 5173
pnpm build        # 类型检查并构建生产包到 dist/
pnpm typecheck    # 运行 vue-tsc 类型检查
pnpm check        # 格式 + Lint + 类型检查
pnpm test         # 运行单元测试
pnpm lint         # 代码 Lint 检查
pnpm format       # Oxfmt 自动格式化
```
