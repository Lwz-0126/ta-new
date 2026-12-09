# ta-backend

基于 FastAPI 与 SQLModel 的教学智能体后端服务，当前已提供用户认证与智能体问答接口。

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
| `OPENAI_API_KEY` | OpenAI API 密钥，供智能体模块调用大模型 | **必填** |
| `OPENAI_MODEL` | OpenAI 模型名 | `gpt-4.1` |
| `AGENT_MAX_TURNS` | 单轮问答最多允许几次工具调用 | `5` |
| `AGENT_HISTORY_MESSAGES` | `previous_response_id` 失效时重放的历史消息条数 | `20` |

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
| POST | `/agent/sessions` | 新建教学会话，返回会话 id |
| GET | `/agent/sessions/{id}/messages` | 会话消息历史 |
| POST | `/agent/sessions/{id}/messages` | 发送消息（非流式），返回助教回复 |
| POST | `/agent/sessions/{id}/messages/stream` | 发送消息（SSE 流式），逐字输出并落库 |
| GET | `/agent/tools` | 已注册工具清单 |
| GET | `/agent/prompts` | 提示词版本清单 |
| GET | `/resources` | 资料列表（当前用户） |
| POST | `/resources` | 上传资料（multipart：`file` + 可选 `title`） |
| GET | `/resources/{id}` | 资料详情：解析片段（页码 / 时间轴） |
| GET | `/resources/{id}/content` | 解析出的完整 Markdown（给 Agent） |
| DELETE | `/resources/{id}` | 删除资料（仍被引用时返回 `RESOURCE_IN_USE`） |
| GET | `/courses` | 课程列表（含单元数与进度） |
| POST | `/courses` | 建课 |
| GET | `/courses/{id}` | 课程详情：整棵知识树（章 -> 单元） |
| GET | `/courses/{id}/units/{unit_id}` | 单元详情：正文 + 先修 / 后继 + 引用资料 |
| POST | `/courses/{id}/nodes` | 新增章或知识点 |
| PATCH | `/courses/{id}/nodes/{node_id}/review` | 审阅：draft / approved |
| POST | `/courses/{id}/resources/{rid}` | 课程绑定资料 |
| POST | `/courses/{id}/nodes/{nid}/resources/{rid}?locator=` | 知识点引用资料并记录定位 |
| GET | `/courses/{id}/outline` | L1/L2 大纲树（不含正文，给 Agent 省 Token） |
| GET | `/courses/{id}/knowledge.md` | 渐进式披露的审阅视图（总览 + `<details>` 折叠正文） |

成功响应一律返回 200；业务错误由全局处理器统一转为 `{code, detail}`，HTTP 层不编写 `try/except`。

### Agent 模块要点

- 会话、消息与运行记录分别落在 `agent_session` / `agent_message` / `agent_run` 三张表，服务重启不丢历史；
- 每次运行记录状态、工具调用、token 用量与耗时，便于核算成本与排错；
- 工具统一做超时（默认 5s）与异常降级，失败结果会作为 `function_call_output` 交回模型，不会中断 SSE 流；
- `previous_response_id` 失效时，后端用最近 `AGENT_HISTORY_MESSAGES` 条消息重放上下文，不依赖模型侧长期保存；
- SSE 事件固定为 `message.delta`、`tool.started`、`tool.completed`、`run.completed`、`error`；
- 同一会话的请求在进程内串行执行，避免并发改写对话指针；多 worker 部署时需替换为分布式锁。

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
