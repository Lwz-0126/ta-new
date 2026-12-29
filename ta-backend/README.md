# ta-backend

基于 FastAPI 与 SQLModel 的教学智能体后端服务：提供认证鉴权、资料解析、课程知识管理、教学智能体编排（工具循环 / SSE / 学情闭环）与语音服务对接。

## 环境要求

- Python 3.14 及以上版本
- [uv](https://docs.astral.sh/uv/) 用于管理依赖与虚拟环境

## 本地启动

```bash
cd ta-backend
cp .env.example .env  # 首次启动前复制配置模板
uv sync               # 安装依赖到 .venv
uv run dev            # 启动开发服务器
```

- `uv run dev` 默认监听 `http://127.0.0.1:3000` 并开启热重载，默认地址由 `scripts/dev.py` 中的 `DEV_HOST` 与 `DEV_PORT` 控制。
- **Windows 下若终端已激活 conda（如 `base`）**，热重载模式会用系统 Python（缺少项目依赖）启动 worker，导致对话报「模型请求未正常完成」；此时改用 `uv run dev --no-reload`，或先 `conda deactivate` 再启动。
- 交互式接口文档：<http://127.0.0.1:3000/docs>，OpenAPI 描述：`/openapi.json`。
- 可通过 `uv run dev --help` 查看全部参数，例如 `--port 3001` 更换端口、`--host` 指定监听地址、`--no-reload` 关闭热重载。
- 也可使用原生 uvicorn 启动：`uv run uvicorn main:app --port 3000 --reload`。
- 对外提供服务时建议关闭热重载：`uv run dev --host 0.0.0.0 --no-reload`。

首次启动会自动在 `ta-backend/` 下创建 SQLite 文件 `ta.db` 并建表。也可以先激活虚拟环境，再直接运行 `dev`：

```bash
source .venv/bin/activate
dev
```

## 配置

配置通过 `core/config.py` 读取，优先级为：**系统环境变量 > `.env` > 默认值**，具体机制可参考 [FastAPI 设置与环境变量](https://fastapi.tiangolo.com/zh/advanced/settings/)。

仓库仅提交配置模板 `.env.example`，本地运行前请复制为 `.env`：

| 环境变量 | 含义 | 默认值 |
| --- | --- | --- |
| `DATABASE_URL` | 数据库连接串 | `sqlite:///./ta.db` |
| `SECRET_KEY` | JWT 签名密钥，泄露将导致登录态可被伪造 | **必填**，生产环境务必使用随机长串 |
| `ALGORITHM` | JWT 签名算法 | `HS256` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | Token 有效期，单位为分钟 | `1440` |
| `SPEECH_TTS_URL` | 语音合成服务地址（经本机 SSH 隧道到云端 GPU 容器） | `http://127.0.0.1:25770` |
| `SPEECH_ASR_URL` | 语音转写服务地址（经本机 SSH 隧道到云端 GPU 容器） | `http://127.0.0.1:25051` |
| `SPEECH_TIMEOUT_SECONDS` | 单次语音请求超时（秒） | `120` |
| `SPEECH_TTS_REFERENCE_ID` | 默认参考音色 id（留空则用远端模型默认音色）；本地 `.env` 现为 `xiaojiao` | 空 |
| `SPEECH_TTS_SEED` | 合成随机种子，固定后同一文本输出更稳定 | `42` |
| `SPEECH_PROTECTED_VOICES` | 受保护音色 id（逗号分隔，禁止通过接口删除）；默认音色会自动加入 | `xiaojiao` |
| `OPENAI_API_KEY` | 模型 API 密钥（OpenAI / DeepSeek 等），供智能体模块调用大模型 | **必填** |
| `OPENAI_MODEL` | 默认模型名 | `gpt-4.1` |
| `GENERATION_MODEL` | 知识树生成专用模型；留空沿用 `OPENAI_MODEL`（DeepSeek 用 `deepseek-flash`，即 V4.1 Flash，当前强于 V4 Pro） | 空 |
| `GENERATION_TIMEOUT_SECONDS` | 单次知识树生成调用的超时，单位秒 | `180` |
| `AGENT_MODELS` | 前端可切换模型白名单，英文逗号分隔；留空时允许任意模型 id（本地自由切换） | 空 |
| `OPENAI_BASE_URL` | 兼容 Responses API 的中转地址，例如 DeepSeek | 空，使用官方地址 |
| `OPENAI_TOOL_HISTORY` | 工具调用历史模式：`previous_response` 或 `full` | `previous_response` |
| `AGENT_MAX_TURNS` | 单轮问答最多允许几次工具调用 | `5` |
| `AGENT_HISTORY_MESSAGES` | `previous_response_id` 失效时重放的历史消息条数 | `20` |
| `AGENT_RUN_TIMEOUT_SECONDS` | 单次问答总超时，兜住慢模型与长循环 | `180` |
| `AGENT_ALLOW_EXTERNAL_TOOLS` | 是否放行 `external` 副作用工具 | `false` |
| `AGENT_ALLOW_PAID_TOOLS` | 是否放行 `paid` 副作用工具 | `false` |

## 目录结构

```text
main.py                  应用入口：生命周期管理、全局错误处理与路由挂载
.env.example             环境变量配置模板
core/                    应用运行期基础设施，供 main.py 与各业务模块共用
  config.py              全局配置，从环境变量与 .env 读取
  database.py            数据库引擎、建表逻辑与请求级会话依赖 SessionDep
  llm.py                 异步大模型客户端，随应用启停创建与释放
  security.py            密码哈希与 JWT 签发及校验
  errors.py              ServiceError 与全局错误处理器
modules/<业务>/          按业务领域拆分的模块
  router.py              HTTP 层：接收参数、调用 service、返回 Schema
  service.py             业务逻辑层，业务失败抛出 ServiceError
  models.py              SQLModel 表模型
  schemas.py             请求与响应模型
  deps.py                请求级依赖，如 get_current_user
tests/                   单元测试：内存 SQLite + 假模型客户端，不访问外部服务
scripts/                 开发期工具脚本，应用运行时不导入
  dev.py                 本地开发启动入口
```

### 数据库注意点

- `init_db()` 调用 `SQLModel.metadata.create_all`，仅创建缺失的新表，**不会修改已有表结构**；变更字段需引入 Alembic 等迁移工具。
- 新增 `table=True` 的模型必须在 `core/database.py` 的 `init_db()` 中导入，否则建表时不会识别。
- 接口通过 `session: SessionDep` 获取请求级会话，请求结束后自动关闭。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/auth/register` | 用户注册 |
| POST | `/auth/login` | 用户登录，返回 `access_token` |
| GET | `/auth/me` | 获取当前用户信息，需携带 `Authorization: Bearer <token>` |
| GET | `/speech/health` | 远端 TTS / ASR 连通性，不需要登录 |
| POST | `/speech/tts` | 文本转语音，返回音频二进制（`format` 可选 wav/mp3/opus/pcm，`reference_id` 可选），需登录 |
| POST | `/speech/tts/stream` | 流式文本转语音（SSE 返回音频分片，请求体同上），需登录 |
| POST | `/speech/transcribe` | multipart `file` 上传音频，返回 `text` + 分段，需登录 |
| GET | `/speech/voices` | 已注册音色列表 `{voices: [{id, is_default, protected}], default_id}`，默认音色排第一，需登录 |
| POST | `/speech/voices` | 注册自定义音色（multipart：`id` + `text` + `file`），音频 3–30 秒 WAV，文本须与录音逐字一致，需登录 |
| DELETE | `/speech/voices/{voice_id}` | 删除自定义音色；默认 / 受保护音色返回 `SPEECH_VOICE_PROTECTED`，需登录 |
| POST | `/agent/sessions` | 新建教学会话（可指定 `course_id` / `model`），返回会话 id |
| GET | `/agent/sessions` | 当前用户的会话列表（标题、模型、更新时间） |
| PATCH | `/agent/sessions/{id}` | 更新会话标题和/或模型 |
| DELETE | `/agent/sessions/{id}` | 删除会话及消息、运行记录 |
| GET | `/agent/models` | 可切换的模型列表 |
| GET | `/agent/sessions/{id}/messages` | 会话消息历史（支持 `limit` / `offset`） |
| GET | `/agent/sessions/{id}/runs` | 会话运行统计（模型调用、工具、耗时） |
| POST | `/agent/sessions/{id}/messages` | 发送消息（非流式），返回助教回复 |
| POST | `/agent/sessions/{id}/messages/stream` | 发送消息（SSE 流式），逐字输出并落库 |
| POST | `/agent/sessions/{id}/practice/evaluate` | 评估学生作答，由后端按规则更新掌握度与错因轨迹，并给出先修诊断回溯建议（可带 `practice_id` 回写练习） |
| POST | `/agent/sessions/{id}/practice/generate` | 按当前掌握度与错因确定性校准难度，生成一道基于课程正文的练习题并落库 |
| GET | `/learner/progress` | 学情诊断：已发布课程与单元进度（由掌握度推导） |
| GET | `/learner/progress/{course_id}` | 单门课程进度；草稿仅所有者可见 |
| GET | `/learner/mastery` | 掌握维度分布；无评估记录时返回 `null` |
| GET | `/learner/activity` | 近期问答与工具/模型调用统计（来自运行审计） |
| GET | `/learner/diagnosis/{node_id}` | 单知识点错因轨迹、提示层级、先修薄弱点与待答校准题 |
| GET | `/agent/tools` | 已注册工具清单 |
| GET | `/agent/prompts` | 提示词版本清单 |
| GET | `/resources` | 资料列表（当前用户，支持 `q` / `offset` / `limit`） |
| POST | `/resources` | 上传资料（multipart：`file` + 可选 `title`）；解析在后台进行，先返回 `parsing`；传 `generate_kb=true` 时解析完自动建课并生成知识树草稿；同内容重复上传返回 `DUPLICATE_RESOURCE` |
| GET | `/resources/{id}` | 资料详情：解析片段（页码 / 时间轴） |
| PUT | `/resources/{id}/file` | 替换文件：保留资料 id / 引用，清空旧解析结果并重新解析 |
| GET | `/resources/{id}/file` | 读取原始文件（需登录态；前端用来预览 / 下载原件） |
| PATCH | `/resources/{id}/fragments/{fid}` | 人工修正片段（定位 / 文字 / 体裁） |
| GET | `/resources/{id}/content` | 解析出的完整 Markdown（给 Agent） |
| DELETE | `/resources/{id}` | 删除资料（仍被引用时返回 `RESOURCE_IN_USE`） |
| POST | `/resources/{id}/reparse` | 重新解析（失败重试 / 解析器升级后重跑） |
| GET | `/courses` | 课程列表；**默认只返回已发布课程**，管理端传 `include_drafts=true` 查看草稿 |
| POST | `/courses` | 建课（无论传什么 `status` 一律草稿，必须审阅后发布） |
| PATCH | `/courses/{id}` | 修改课程标题 / 简介（已发布课程需先撤回发布） |
| POST | `/courses/from-resource/{rid}` | 一键生成知识库：新建草稿课程并按资料生成知识树（失败不留空课程） |
| GET | `/courses/{id}` | 课程详情：整棵知识树（章 -> 单元）；默认仅已发布课程的已确认节点，管理端传 `include_drafts=true` |
| GET | `/courses/{id}/units/{unit_id}` | 单元详情：正文 + 先修 / 后继 + 引用资料（同样支持 `include_drafts`） |
| POST | `/courses/{id}/nodes` | 新增章或知识点（已发布课程需先撤回发布） |
| PATCH | `/courses/{id}/nodes/{node_id}` | 编辑节点；修改已确认节点会自动退回待确认 |
| PATCH | `/courses/{id}/nodes/{node_id}/review` | 审阅：draft / approved |
| POST | `/courses/{id}/review-all` | 一键确认全部叶子知识点（不改变已发布课程，需先撤回发布） |
| POST | `/courses/{id}/generate` | 用一份已解析资料让模型生成知识树草稿（含难度、先修关系、资料定位；全部 draft） |
| POST | `/courses/{id}/publish` | 发布课程：只检查叶子知识点是否确认；章/节作为分组在发布时自动确认（空课程不能发布） |
| POST | `/courses/{id}/unpublish` | 撤回发布：回到草稿，可以继续修改 |
| POST | `/courses/{id}/resources/{rid}` | 课程绑定资料 |
| GET | `/courses/{id}/resources` | 课程级绑定的资料列表（支持 `include_drafts`） |
| DELETE | `/courses/{id}/resources/{rid}` | 解除课程级绑定 |
| POST | `/courses/{id}/nodes/{nid}/resources/{rid}?locator=` | 知识点引用资料并记录定位 |
| DELETE | `/courses/{id}/nodes/{nid}/resources/{rid}` | 解除知识点引用 |
| DELETE | `/courses/{id}/nodes/{nid}` | 删除节点及其子树（清理引用与别人的先修） |
| DELETE | `/courses/{id}` | 删除整门课（节点 + 引用 + 课程绑定） |
| GET | `/courses/{id}/outline` | L1/L2 大纲树（不含正文）；默认只给已确认节点，管理端传 `include_drafts=true` |
> **审核闸门**：课程建好后一律是 `draft`；发布后所有修改（节点、审阅、绑定、改课程信息）都会返回 `COURSE_PUBLISHED`，必须先 `POST /courses/{id}/unpublish`。默认读接口只返回已发布课程 + 已确认节点（学生 / Agent 视角），管理端 / 审阅端显式带 `include_drafts=true`。服务启动时会把上次中断的 `parsing` / 「生成中」任务标记为失败并写明原因，前端可重试。

成功响应一律返回 200；业务错误由全局处理器统一转为 `{code, detail}`，HTTP 层不编写 `try/except`。

语音接口转发到云端模型服务（Fish Speech S2-Pro、faster-whisper large-v3-turbo），接口形状和本地一致，换机器改 `SPEECH_*_URL` 即可。本地需先运行 `speech-stack/_deploy/cpu_tunnel.py`（当前默认 SSH 端口 25560）把 `127.0.0.1:25051/25770` 转发进容器。合成前会做符号/百分比预处理并按 120 字切段串行合成，转写结果会做繁→简兜底。

**音色管理**：`/speech/voices` 封装云端 `/v1/references/{list,add,delete}`。注册要求：id 满足 `^[A-Za-z0-9_-]{1,40}$`；WAV 时长 3–30 秒（建议 10–30 秒单人干净录音）；逐字文本与录音一字不差（含标点，≤500 字）；音频 ≤8MB。合成时代理会先校验 `reference_id` 是否存在，未知音色直接返回 404 `SPEECH_VOICE_NOT_FOUND`（列表查询失败时放行，不阻断合成）。错误码：`SPEECH_VOICE_INVALID`(400) / `SPEECH_VOICE_EXISTS`(409) / `SPEECH_VOICE_NOT_FOUND`(404) / `SPEECH_VOICE_PROTECTED`(400)。列表接口带 15 秒内存缓存，增删后自动失效。

### Agent 模块要点

- 会话、消息、运行记录、掌握度与校准练习分别落在 `agent_session` / `agent_message` / `agent_run` / `agent_mastery` / `agent_practice` 五张表，服务重启不丢历史；
- 当前注册 5 个工具（课程资料检索、资料切片定位、学习路径、掌握度查询、安全计算），提示词版本 `tutor.system.v7`；
- 轻量意图闸：纯问候、告别、致谢、闲聊等明确无需工具的输入不下发工具清单，避免模型过度检索；检索工具按「课程资料 → 资料切片」分级；
- 学情闭环与错因轨迹：`POST /agent/sessions/{id}/practice/evaluate` 用 Structured Outputs 只让模型给出判定、评语、具体错因与错因标签，掌握度等级、提示层级、高频错因由 `mastery.py` 的确定性规则更新（答对最多升 1 级、有误最多降 1 级；答错上调提示层级、答对下调），下一轮对话自动把「掌握度 + 上次错因 + 建议提示层级」注入提示词；模型不能直接写分；
- 自适应练习与诊断回溯：`POST /agent/sessions/{id}/practice/generate` 按掌握度和未消化错因确定性校准难度（1 基础概念 / 2 思路应用 / 3 综合迁移），由模型基于课程正文出题并落 `agent_practice`；答错后 `practice.py` 沿课程先修依赖图找薄弱前置节点，若先修均已达标则建议先用确认题复核，避免盲目回退；`GET /learner/diagnosis/{node_id}` 提供错因轨迹、先修状态与待答校准题；前端「学情诊断」页由 `modules/agent/learner.py` 提供只读接口，展示真实课程进度、掌握维度与近期问答，不伪造学习记录；
- 会话绑定模型，可在页面上切换；切换只影响后续运行，历史消息与运行审计保持当时的模型；模型 id 必须在 `AGENT_MODELS` 白名单内；
- 每次运行记录状态、模型调用次数、工具调用、token 用量与耗时，便于核算成本与排错；
- 工具统一做超时（默认 5s）与异常降级，失败结果会作为 `function_call_output` 交回模型，不会中断 SSE 流；
- `previous_response_id` 失效时，后端用最近 `AGENT_HISTORY_MESSAGES` 条消息重放上下文，不依赖模型侧长期保存；
- SSE 事件固定为 `message.delta`、`tool.started`、`tool.completed`、`run.completed`、`error`；其中 `run.completed` 携带本次运行摘要（模型、调用次数、工具、耗时、token），前端据此展示统计；
- 同一会话的请求在进程内串行执行（进程内锁，带引用计数，超长任务持锁期间不会被误清理），避免并发改写对话指针；
- **部署约束**：会话锁是进程内 `asyncio.Lock`，只对单 worker 有效。多 worker / 多实例部署时各进程持有各自的锁，仍会并发写同一会话的 `last_response_id` 与消息顺序，需替换为数据库锁或 Redis 分布式锁后再横向扩展；当前请按单 worker 运行（`uvicorn main:app` 不加 `--workers`）。

### 使用真实模型

`uv run dev` 启动的是真实后端，模型客户端在启动时读取 `.env`（见上方「配置」表）。首次启动前确认已按 `.env.example` 填好 `OPENAI_API_KEY`、`OPENAI_MODEL`、`OPENAI_BASE_URL` 等字段。

DeepSeek 示例（**不要提交 `.env`**）：

```dotenv
OPENAI_API_KEY=你的密钥
OPENAI_BASE_URL=https://api.deepseek.com
OPENAI_MODEL=deepseek-flash
# 生成知识树草稿单独用更强的模型（V4.1 Flash，已强于 V4 Pro）；不填则沿用 OPENAI_MODEL
GENERATION_MODEL=deepseek-flash
AGENT_MODELS=deepseek-flash,deepseek-v4-pro
OPENAI_TOOL_HISTORY=full
```

DeepSeek 兼容 Responses API，但跨响应不认上一轮的 `function_call_output`，因此工具循环必须把 `function_call` 和 `function_call_output` 一起放回 `input` 重放；这就是 `OPENAI_TOOL_HISTORY=full` 的作用。使用 OpenAI 官方接口时保持 `previous_response` 即可。

工具按 `side_effect` 分级：`read` 工具自动执行；`external` 和 `paid` 工具默认拒绝，模型会收到“需要审批或配置未启用”的可读反馈。确认风险后再把对应 `AGENT_ALLOW_*_TOOLS` 设为 `true`，并接入正式的审批流程。注册工具时参数模型必须是 strict 的：所有字段都必填，不能有默认值。

每次运行会把当轮实际下发给模型的完整提示词与 SHA-256 摘要写入 `agent_run`，修改教学规范时请同步提升 `PROMPT_VERSION`。老数据库在启动时由 Agent 模块的轻量列检查补齐 `prompt_text` / `prompt_hash`，无需手动迁移。

前端 `ta-webui` 已默认切真实后端（`VITE_DEMO_MODE=false`、`VITE_AGENT_BACKEND=true`），课程 / 知识库 / 聊天 / 工具清单和提示词清单全部走真实接口；如需切回离线演示可调整 `ta-webui/.env.local`。启动后端后，在 `ta-webui` 运行 `pnpm dev`，打开 `http://localhost:5173` 即可。

### 资料与课程的约定

- **文件存磁盘、元数据存库**：落盘目录由 `UPLOAD_DIR` 控制（默认 `storage/resources`，已加入 `.gitignore`）；
  用户文件名只做展示，落盘一律 `uuid4().hex + 后缀`，接口出参不含 `storage_path`。
- **解析出口统一为带定位标记的 Markdown**：PPT/PDF 是 `## 第 N 页`，字幕是 `## 00:03:20–00:03:24`，
  读取时按 `## ` 切成片段（`locator` 就是页码或时间轴）。
- **支持格式**：`.md` `.txt` `.pdf` `.pptx` `.srt` `.vtt`；`.mp4` / `.mov` 等视频只收文件不解析
  （转写归 speech 模块），状态停在 `imported`。
- **课程知识树**：`KnowledgeNode.parent_id` 自引用；没有子节点的节点是「单元」，有子节点的是「章 / 节」。
  先修关系存在 `prerequisites`（逗号分隔的节点 id），后继由全量节点反查得到。

## 演示数据

不想手动造数据时，用 seed 脚本一键灌入：

```bash
uv run python -m scripts.seed --samples           # 用仓库自带的 samples/（一份 md + 一份字幕）
uv run python -m scripts.seed --dir D:\课件\数据结构   # 用真实课件目录（PPT / PDF / 字幕）
uv run python -m scripts.seed --samples --reset   # 先清空演示账号再导入
```

脚本会建演示账号 `demo / demo123456`、导入资料、建一门「数据结构与算法」（2 章 5 单元）、
串好先修关系、绑定资料并把前三个单元标成已审阅，最后把课程设为已发布。
它调用的是 `resource.service.create_resource`，和网页上传走完全相同的校验与解析路径。

## 常用命令

```bash
uv sync                # 按 uv.lock 安装或同步依赖
uv run dev             # 启动开发服务器并开启热重载
uv run ruff check .    # 代码 Lint 检查
uv run ruff format .   # 代码格式化
uv run python -m unittest discover -s tests -v  # agent 模块单测（不调用外部 API）
```
