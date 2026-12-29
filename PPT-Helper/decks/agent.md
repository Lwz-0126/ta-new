# Agent 模块设计与实现

从最小可用版本（MVP）起步，迭代到真实知识库检索、受控工具编排与学情闭环的教学智能体 Agent

> 本文前半部分保留 MVP 的演进过程（便于理解设计取舍），**当前实现状态与验收演示主线见文末「六、当前实现与验收」**。

---

## 目录

::: toc
:::

---

::: chapter 一、先想清楚教学智能体是什么、第一版做到哪
先建立整体画面，再把第一版范围切小，保证很快能跑出一个可演示的闭环
:::

---

## 教学智能体和普通聊天接口差在哪？

如果只是把学生的话转发给大模型、等它写完再原样返回，教学体验会很差。一个可用的教学智能体，核心要解决三件事：

::: cards 3

### 响应要快，靠流式输出
讲解一道题或一个概念，模型写完往往要 10–15 秒。必须边生成边往前端推送，让界面逐字显示，后续也能按句送给语音合成。

|||

### 回答要有据，靠工具调用
不能全靠模型记忆讲课。要允许模型按需查课程讲义、查学生进度，拿到真实资料后再组织讲解。

|||

### 流程要可控，由后端掌权
模型负责理解问题、生成讲解和**提出**工具调用请求；真正的权限校验、工具执行、数据落库和循环控制始终由后端掌握。

:::

---

## 先定义一个能很快跑通的最小版本（历史起点）

教学 Agent 涉及大模型、工具、流式协议、数据库、检索和语音，一次性全做很容易卡在半路。第一版刻意把范围切小，先跑通最小闭环再逐轮迭代（下表是初期规划，当前实现见文末）：

::: cols 1fr 1fr

### 第一版要做到

1. 后端能调用 OpenAI Responses API 回答问题；
2. 接入 **1 个只读工具**（先用内存里的几段示例讲义模拟课件检索），跑通“查资料 → 再回答”的循环；
3. 支持 **SSE 流式输出**，能实时推送工具状态和逐字文本。

|||

### 先不做，留到后续迭代

- 真实课程表和向量数据库（MVP 先用内存列表代替）；
- 答题评分、知识点掌握度更新等写入工具；
- 对话历史入库、语音（ASR / TTS）联动、多 Agent 分工。

:::

> **MVP 验收标准**：在终端用 `curl -N` 发出一个课程问题，能按顺序看到 `tool.started` → `tool.completed` → 逐字冒出的 `message.delta` → `run.completed`。

---

## 它在后端中的位置与整体链路

收到一个学生问题后，**模型只负责思考和提出“要查什么资料”，真正查讲义、控流程和往前端推字都由后端完成**：

::: tabs 一次提问的完整流程 | 模块目录结构

```mermaid
sequenceDiagram
  autonumber
  participant F as 前端
  participant B as Agent 后端
  participant M as 大模型
  participant T as 本地工具

  F->>B: 发送学生问题
  B->>M: 带上问题和工具清单
  M-->>B: 申请调用“查讲义”工具
  B->>T: 校验参数并查本地讲义
  T-->>B: 返回命中的讲义原文
  B->>M: 把讲义结果交回模型
  M-->>B: 逐字流式生成讲解
  B-->>F: 通过 SSE 实时推给前端
```

- 后端在中间做“**两段流中继**”：对上消费大模型流，对下转成项目自己的 SSE 事件，同时把工具执行过程（如“正在查阅课件…”）实时通知前端。

|||

沿用 `ta-backend` 的模块划分，在 `modules/agent/` 下按职责拆成 5 个文件：

```text
modules/agent/
  router.py   # HTTP 入口与 SSE 流式响应封装
  schemas.py  # 请求体与事件数据结构
  service.py  # Agent 循环：与大模型对话、调度工具、转发流
  prompts.py  # 助教角色与教学引导提示词
  tools.py    # 本地工具注册表与执行入口
```

- **路由层极薄**：`router.py` 只负责鉴权、收参和返回流，不写模型循环。
- **工具层独立**：`tools.py` 统一管理提供给模型的工具定义与执行，便于单独测试。

:::

---

::: chapter 二、一步步实现最小版本
拆成五小步，每完成一步就立刻验证一次，确认跑通再往后走
:::

---

## 第一步 装依赖、配密钥、准备异步客户端

沿用 `ta-backend` 的 `pydantic-settings` 配置体系，通过 `.env` 注入密钥和模型名：

::: cols 1.15fr 1fr

```bash
cd ta-backend
uv add openai
```

```ini
# ta-backend/.env（不要提交到仓库，同步在 .env.example 留模板）
OPENAI_API_KEY=替换为你的 API Key
OPENAI_MODEL=gpt-4.1
```

```python
# core/config.py（Settings 追加字段）
openai_api_key: str
openai_model: str = "gpt-4.1"
```

|||

```python
# 在应用启动时（main.py 的 lifespan）创建并复用，关闭时释放
from openai import AsyncOpenAI
from core.config import settings

client = AsyncOpenAI(api_key=settings.openai_api_key)
```

- **为什么用 `AsyncOpenAI` 而不是 `OpenAI`？** FastAPI 运行在单线程异步事件循环上，用同步客户端等模型吐字会卡住其他请求。
- **为什么放进 `lifespan`？** 连接池可跨请求复用，避免每次请求重复建连。

:::

---

## 第二步 先跑通一次最普通的对话

先排除网络、密钥和模型名的问题，建好 `modules/agent/` 并写一个最简单的 `POST /agent/chat`，挂到 `main.py` 里：

::: tabs schemas.py & router.py | service.py | 立刻验收第二步

```python
# modules/agent/schemas.py
class ChatRequest(BaseModel):
    message: str = Field(min_length=1)

class ChatReply(BaseModel):
    reply: str
```

```python
# modules/agent/router.py
@router.post("/chat")
async def chat(req: ChatRequest) -> ChatReply:
    reply = await service.chat_once(req.message)
    return ChatReply(reply=reply)
```

|||

```python
# modules/agent/service.py
async def chat_once(message: str) -> str:
    resp = await client.responses.create(
        model=settings.openai_model,
        instructions="你是计算机课程助教，优先引导学生思考。",
        input=message,
    )
    return resp.output_text
```

|||

1. 在 `main.py` 里执行 `app.include_router(agent_router)`；
2. 启动服务：`uv run dev`；
3. 打开 `http://127.0.0.1:3000/docs`，调用 `POST /agent/chat`，传入 `{"message": "用一句话解释什么是数据库事务"}`。

能正常收到一段教学回答，说明模型链路已打通，可以进入下一步。

:::

---

## 第三步 加上第一个工具，先用内存模拟课件检索

Function Calling 的本质是：**模型不会替你运行 Python 函数**，它只返回“想调哪个工具 + 参数 JSON”，真正校验和执行的是我们后端。下面两栏均写在同一个文件 `modules/agent/tools.py` 中：

::: cols 1.2fr 1fr

### 1. 注册表与执行入口（`tools.py`）

```python
TOOL_REGISTRY: dict[str, tuple[type[BaseModel], Callable]] = {}
TOOL_SCHEMAS: list[dict] = []

def register_tool(args_model: type[BaseModel]):
    def decorator(func: Callable):
        schema = args_model.model_json_schema()
        schema["additionalProperties"] = False
        TOOL_REGISTRY[func.__name__] = (args_model, func)
        TOOL_SCHEMAS.append({
            "type": "function", "name": func.__name__,
            "description": inspect.getdoc(func) or "",
            "parameters": schema, "strict": True,
        })
        return func
    return decorator

async def execute_tool(name: str, raw_args: str, ctx) -> str:
    args_model, func = TOOL_REGISTRY[name]
    return await func(ctx, args_model.model_validate_json(raw_args))
```

|||

### 2. 注册第一个只读工具（`tools.py`）

```python
# MVP 示例讲义（后续迭代替换成查数据库）
DEMO_NOTES = [
    "【第3章 事务】事务是不可分割的操作序列，满足 ACID 特性。",
    "【第3章 隔离级别】包括读未提交、读已提交、可重复读和串行化。",
]

class SearchArgs(BaseModel):
    keyword: str

@register_tool(SearchArgs)
async def search_course_materials(ctx, args: SearchArgs) -> str:
    """按关键词检索课程讲义。学生问具体课程概念时调用。"""
    hits = [n for n in DEMO_NOTES if args.keyword in n]
    return "\n".join(hits) if hits else "未找到匹配讲义"
```

:::

> **历史代码提示**：`DEMO_NOTES` 只在 MVP 阶段用于跑通循环。当前 `search_course_materials` 已完全改为通过 `course_bridge` 只读查询真实已发布课程与已解析资料，**不再有任何演示讲义回退**；知识库查不到时如实说明，查库失败安全降级，绝不编造教材原文、页码或出处。

---

## 第四步 写通多轮调用循环，让模型“查完再答”

在 `modules/agent/service.py` 新增 `run_agent_once()`，把“调用模型 → 执行工具 → 回传结果”串成循环：

::: cols 1.4fr 0.9fr

```python
# modules/agent/service.py
async def run_agent_once(user_text: str, ctx, max_turns: int = 5) -> str:
    pending_input: str | list[dict] = user_text
    response_id: str | None = None

    for _ in range(max_turns):
        resp = await client.responses.create(
            model=settings.openai_model,
            instructions=TEACHER_PROMPT,
            input=pending_input,
            previous_response_id=response_id,
            tools=TOOL_SCHEMAS,
            parallel_tool_calls=False,   # 初期关闭并行，先把日志跑稳
        )
        response_id = resp.id
        calls = [i for i in resp.output if i.type == "function_call"]
        if not calls:
            return resp.output_text      # 无工具调用，返回最终回答
        pending_input = [
            {
                "type": "function_call_output",
                "call_id": c.call_id,
                "output": await execute_tool(c.name, c.arguments, ctx),
            }
            for c in calls
        ]
    raise AgentTurnLimitError("工具调用轮数超限")
```

|||

### 循环机制与验收

- 收到 `function_call` 后执行本地工具，把 `function_call_output` 交回模型，循环直至给出最终回答或达轮数上限。
- **立刻验收第四步**：将 `/agent/chat` 改为调用 `run_agent_once()`，在 `/docs` 提问“第 3 章有哪些隔离级别？”，确认终端打印工具调用日志且回复引用了 `DEMO_NOTES`。

:::

---

## 第五步 升级为流式输出，设计两段流与事件协议

工具循环跑稳后，把一次性返回改成流式。浏览器不能直连 OpenAI（会暴露密钥、也调不到本地工具），因此由后端做中继，整条流分成两段：

```mermaid
flowchart LR
  O["OpenAI API"] -- "第 1 段：上游流<br/>AsyncOpenAI (stream=True)" --> B["FastAPI 后端<br/>service.py + router.py"]
  B -- "第 2 段：下游流<br/>StreamingResponse (SSE)" --> F["前端 / curl"]
```

后端不要把 OpenAI 内部事件直接透传给前端，而是翻译成项目自己稳定、简洁的 SSE 事件，这样以后换模型供应商前端一行都不用改：

| 上游 OpenAI 事件 | 后端动作 | 推给前端的 SSE 事件 |
| --- | --- | --- |
| `response.output_text.delta` | 取出 `event.delta` 立即转发 | `message.delta` (`{"text": "..."}`) |
| `response.output_item.done` | 若为 `function_call` 则暂存，随后执行 | `tool.started` / `tool.completed` |
| `response.completed` | 记下 `event.response.id`；若无待执行工具则结束 | `run.completed` (`{"run_id": "..."}`) |
| `response.failed` / `error` | 捕获异常并通知前端收尾 | `error` (`{"code": "...", "detail": "..."}`) |

---

## 第五步 实现流式循环、路由封装与终端验收

::: tabs 流式循环（service.py） | 流式路由（router.py） | 终端与前端验收

```python
# modules/agent/service.py
async def run_agent_stream(user_text: str, ctx, max_turns: int = 5):
    pending_input, response_id = user_text, ctx.last_response_id
    for _ in range(max_turns):
        stream = await client.responses.create(
            model=settings.openai_model, instructions=build_teacher_prompt(ctx), input=pending_input,
            previous_response_id=response_id, tools=TOOL_SCHEMAS, parallel_tool_calls=False, stream=True)
        pending_calls = []
        async for ev in stream:
            if ev.type == "response.output_text.delta":
                yield {"event": "message.delta", "data": {"text": ev.delta}}
            elif ev.type == "response.output_item.done" and ev.item.type == "function_call":
                pending_calls.append(ev.item)
            elif ev.type == "response.completed":
                response_id = ev.response.id
            elif ev.type in ("response.failed", "response.incomplete", "error"):
                # 当前实现：提取上游 error.message 脱敏后透传，不再吞成笼统文案
                raise AgentModelError(detail)
        if not pending_calls:
            yield {"event": "run.completed", "data": {"run_id": ctx.run_id}}; return
        pending_input = []
        for c in pending_calls:
            yield {"event": "tool.started", "data": {"tool": c.name}}
            out = await execute_tool(c.name, c.arguments, ctx)
            yield {"event": "tool.completed", "data": {"tool": c.name}}
            pending_input.append({"type": "function_call_output", "call_id": c.call_id, "output": out})
    raise AgentTurnLimitError("工具调用轮数超限")
```

|||

每条 SSE 帧由 `event:`、`data:` 和一个空行组成；响应头加上 `X-Accel-Buffering: no` 防止 Nginx 攒包：

```python
# modules/agent/router.py
def encode_sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"

@router.post("/runs")
async def create_run(req: RunRequest, request: Request, user: CurrentUser):
    async def event_stream():
        try:
            async for ev in service.run_agent_stream(req.message, ctx):
                if await request.is_disconnected():
                    return
                yield encode_sse(ev["event"], ev["data"])
        except ServiceError as exc:
            yield encode_sse("error", {"code": exc.code, "detail": exc.detail})

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
```

|||

**先用 `curl -N`（关闭缓冲）在终端直接验流**：

```bash
curl -N -X POST http://127.0.0.1:3000/agent/runs \
  -H "Content-Type: application/json" \
  -H "Authorization: Bearer <token>" \
  -d '{"message": "第3章有哪些隔离级别？"}'
```

**前端对接**（原生 `EventSource` 只支持 GET 且不能带 `Authorization` 头，改用 `@microsoft/fetch-event-source`）：

```typescript
await fetchEventSource("/agent/runs", {
  method: "POST",
  headers: { "Content-Type": "application/json", Authorization: `Bearer ${token}` },
  body: JSON.stringify({ session_id, message }),
  onmessage(ev) {
    const data = JSON.parse(ev.data);
    if (ev.event === "message.delta") answer += data.text;
    if (ev.event === "tool.started") status = "正在查阅课件...";
  },
});
```

:::

---

::: chapter 三、在最小版本上逐步完善成真正的教学助教
MVP 跑稳之后，按四轮迭代把“能跑”逐步升级成“有据、可控、安全、带语音”
:::

---

## 迭代一 接入真实课程检索与数据库持久化（已完成）

MVP 里用的是内存讲义和临时会话，第一轮完善把数据真正落到 `ta-backend` 的业务模块和数据库里：

::: cards 2

### 替换成真实课件检索
- 把 `search_course_materials` 改成调用 `courses.service` 的查询函数（不跨模块直接查 `courses` 的 ORM 表）。
- 前期直接用数据库章节文本 + 关键词检索把“回答标注出处”跑稳，不必一开始硬搭向量库；检索召回不够准时再引入 Embedding。

|||

### 把会话与学习记录落进自己库
- `previous_response_id` 只是 OpenAI 侧的对话延续指针（若开启 `store=False` 还需后端自己重放历史），**不能当成业务数据库**。
- `instructions` 不会被 `previous_response_id` 自动继承，每轮都要传入——正好用来动态注入当前章节大纲和教学引导要求。

:::

> **当前状态**：通过 `course_bridge.py` 只读桥接真实知识库，已发布课程与已确认节点全员可读、已绑定资料同步可读，草稿课程、未确认节点与未绑定私有资料仍隔离；无演示讲义回退；`agent_session` / `agent_message` / `agent_run` / `agent_mastery` / `agent_practice` 五表落库，空会话（未发首条消息）不创建。

---

## 迭代二 补齐教学工具与读写权限边界（已完成 + 学情闭环最小版）

工具宜少而稳，不把整库 CRUD 全扔给模型。当前只保留 5 个教学闭环真正用得上的只读工具（曾经加过的统计、进制换算、本地讲义检索、历史会话、联网搜索经真实运行统计几乎零调用或会误读项目内部文档，已精简）：

| 工具名 | 用途 | 读写属性 |
| --- | --- | --- |
| `search_course_materials` | 检索当前课程知识点与已解析资料（首选） | 只读 |
| `find_material_fragment` | 检索资料原文切片，返回页码 / 时间轴定位 | 只读 |
| `get_learning_path` | 查先修与后继，规划学习顺序 | 只读 |
| `get_learner_progress` | 查当前学生对知识点的掌握度 | 只读 |
| `calculate` | AST 白名单安全计算，验证公式与复杂度量级 | 只读 |

两条关键设计原则：
- **身份只从后端 `ctx` 拿**：路由通过 `Depends(get_current_user)` 拿到的 `user_id` 放进 `ctx` 交给工具，模型只填业务参数；`strict: True` 只保证 JSON 格式合法，不等于用户有权访问。
- **聊天历史 ≠ 掌握知识**：学生说“我懂了”不算掌握。当前由 `POST /agent/sessions/{id}/practice/evaluate` 用 **Structured Outputs** 只让模型输出判定（correct / partial / incorrect）、评语、具体错因与错因标签，掌握度等级与提示层级由 `mastery.py` 的确定性规则更新（答对最多升 1 级、有误最多降 1 级，答错上调提示层级、答对下调），下一轮对话自动把当前单元的掌握度、上次错因与建议提示层级注入提示词；不提供无约束的 `set_mastery(100)`。错因轨迹与自适应练习见迭代五。

---

## 迭代三 可靠性、安全与低成本测试（已完成）

随着调用量上来，给循环和工具补齐容错与观测能力：

::: cols 1.15fr 1fr

### 容错与可观测性

- **工具超时降级**：在迭代期把 MVP 的 `execute_tool()` 升级为带 `asyncio.timeout(10)` 与异常捕获的包装层。检索超时或报错时，把 `"工具暂时不可用，请基于已有信息引导学生"` 作为 `output` 喂回模型，避免把整条 SSE 流直接中断。
- **运行留痕**：每次 Run 记录 `run_id`、`user_id`、调用了哪些工具、耗时和 Token 用量，方便复盘排错。
- **低成本测试**：工具单测和 Agent Loop（无工具 / 多轮工具 / 超轮数 / 断线）用 Mock 响应跑，只留少量集成测试调真实 API。

|||

### 安全边界

::: badges
bad API Key 绝不进入前端
bad 不允许模型随意跑 Shell / Python
warn 检索出的课件视为数据，不能覆盖系统指令
warn 写工具必须校验资源归属与幂等
ok 设好最大轮数、单工具超时与断线取消
:::

:::

---

## 迭代四 接入语音与后续演进（接口与页面已实现，远端隧道待连通）

::: cols 1.15fr 1fr

### 语音放在智能体外围

Whisper（ASR）和 Fish Speech（TTS）属于输入输出适配，不要揉进 Agent Loop 核心代码：

```mermaid
flowchart LR
  M["学生录音"] --> W["Whisper ASR"]
  W --> A["Agent Loop"]
  A --> S["按句号/问号断句"]
  S --> F["Fish Speech TTS"]
```

文本流稳定后，在 `router` 外围加一层标点断句缓冲，攒出一句完整的话就异步送给 TTS，不要逐个 token 送。

> **什么时候考虑 OpenAI Agents SDK？** 前期自写几十行循环最透明、也最好嵌进 `ta-backend` 的权限与学习状态里；等未来真出现多 Agent 委派、统一审批或复杂 Guardrails 需求时，再评估引入框架。

|||

### 下一步

完成最小闭环后，可按 `L` 或点击 [返回文档地图](./) 查看上下游模块（资料与课程、语音服务、前端联调）的讲稿。

:::

---

## 迭代五 自适应练习与错因轨迹（已完成，对标前沿学习者模型）

参照 2026 年 AI Tutor 前沿（DeepTutor 的学习者记忆、IlliniClaw 的间隔练习闭环、知识点先修图错因追溯），把「粗粒度打分」升级为「可解释的诊断→练习→再诊断」：

| 能力 | 实现 | 为什么这样设计 |
| --- | --- | --- |
| 错因轨迹 | `agent_mastery` 增加 `error_tags` / `last_misconception` / `hint_level` / `last_answer_at`；评估 Structured Outputs 多输出错因与标签，后端按频次累加、确定性升降提示层级 | 模型只判「错在哪一类」，不给自己打满分；下一轮导师注入「上次错因 + 建议提示层级」，讲学生真正不会的点 |
| 难度校准出题 | `POST /agent/sessions/{id}/practice/generate` 由 `practice.calibrate_difficulty()` 按等级与未消化错因确定性算难度 1–3，模型只按给定难度与课程正文写题，落 `agent_practice` | 难度可解释、可回归；刚答错时降一级聚焦巩固，连续答对且提示层级降为 0 时出综合迁移题 |
| 诊断回溯 | 答错后 `practice.diagnose_remediation()` 沿 `KnowledgeNode.prerequisites` 找 `level < 3` 或近期出错的先修；先修都达标则建议先用确认题复核 | 区分「前置漏洞」与「偶然失误」，避免一错就盲目回退 |
| 诊断视图 | `GET /learner/diagnosis/{node_id}` 返回错因轨迹、提示层级、先修状态与待答校准题；自测页展示并要求提交后刷新学情 | 前端从「只跳转」变成真实可涨进度的闭环 |

::: chapter 六、当前实现与验收（2026-12-28）
把「做了什么」收拢成一句定位、一条边界和三分钟可演示的闭环
:::

---

## 一句话定位与模块边界

::: cards 3

### 它不是聊天外壳
模型只负责理解问题、生成讲解和**提出**工具调用请求；权限校验、工具执行、数据落库与循环控制始终由后端掌握。

|||

### 它在系统中的位置
向上承接前端提问与模型响应，向下只读真实课程知识库与大模型，对外输出统一的 SSE 事件和四张业务表，不碰课件解析、不碰语音算力。

|||

### 它交付的核心价值
有据（引用真实讲义且带出处）、可控（意图闸 / 副作用分级 / 超时降级 / 轮数上限）、可追溯（提示词快照、工具调用与 token 运行留痕）、有记忆（学情闭环）。

:::

| 本模块负责 | 其他模块负责 |
| --- | --- |
| 模型调用与会话内切换、提示词版本 `tutor.system.v7` | 课件上传、解析、知识树与人工审阅（`course` / `resource`） |
| 5 个工具的注册、strict 校验、执行与审计 | 语音 ASR / TTS 与音色管理（`speech`，外置解耦） |
| 意图闸、检索优先级、多轮工具循环、错误脱敏 | 前端页面与交互（`ta-webui`） |
| 自研 SSE 协议 `message.delta` / `tool.started` / `tool.completed` / `run.completed` / `error` | — |
| `agent_session` / `agent_message` / `agent_run` / `agent_mastery` 四表持久化 | — |

---

## 当前交付清单

- **18 个接口**：13 个 `/agent/*`（会话增删改查、消息非流式 / SSE 流式、模型 / 工具 / 提示词清单、运行统计、校准出题、作答评估）+ 5 个 `/learner/*`（课程进度、掌握维度、近期问答、单知识点错因诊断）；
- **5 个工具**：全部只读；严格参数校验、按用户与课程隔离；
- **5 张表**：会话、消息、运行审计、知识点掌握度与错因轨迹、校准练习题；运行记录包含提示词全文与 SHA-256 摘要；
- **自适应教学闭环**：确定性难度校准出题 → 作答评估 → 后端规则落库并沉淀错因轨迹 → 先修图诊断回溯 → 下一轮提示词注入掌握度与上次错因 → 调整讲解深度；
- **可靠性与治理**：限流、会话级进程内锁、SSE 有界队列与心跳、工具超时降级、日期清理脚本；
- **验证**：后端 121 项 pytest + 18 项子测试通过，前端 43 项测试 + typecheck 通过，ruff / lint / 编译检查通过。

---

## 三分钟验收演示主线

1. **真实数据与模型切换**：用真实账号登录，新建会话绑定课程「数据结构与算法」，右上角把模型从 `deepseek-flash` 切到 `deepseek-v4-pro` 再问同一个问题，说明上下文不丢（切模型只清空 `last_response_id`，历史消息与运行审计保持当时的模型）。
2. **有据讲解**：问「第 3 章有哪些隔离级别？」，观察 SSE 逐字输出、`tool.started` / `tool.completed` 只出现一次 `search_course_materials`，回答标注出处；打开管理页「智能体核心与工具编排」看 5 个工具、副作用边界、`tutor.system.v7` 与本次运行统计。
3. **意图闸**：问「你好」或「讲个笑话」，前端没有工具状态提示，运行审计 `tools=[]`，说明非课程问题不再过度检索。
4. **自适应教学闭环**：从聊天页或知识库页点「单元自测」进入 `/practice`，点「生成校准题」看难度与校准依据 → 故意答错并提交 → 页面展示判定、评语、具体错因、提示层级与「诊断回溯」（先修薄弱点或确认题建议）；随后带着该单元 `unit_id` 再发一条消息，运行审计的 `prompt_text` 中可见「# 学情」已注入「上次错因 + 建议提示层级」；打开顶栏「学情诊断」页，可见单元状态、掌握维度雷达与近期问答均来自真实数据。
5. **持久化与清理**：刷新页面可见历史会话；未发消息的空会话不保存；删除会话后消息、运行记录与校准练习题级联清理。

---

## 老师常见追问与回答要点

| 追问 | 回答要点 |
| --- | --- |
| 和直接调 DeepSeek API 有什么区别？ | 后端掌权：身份隔离、只读桥接、工具执行与审计、SSE 协议解耦、模型原地切换、错误脱敏与限流 |
| 为什么不上向量库？ | 课程是已审核的结构化知识树，关键词 + SQL LIKE 下推召回可控、可解释、零额外成本；后续召回不足再引入 Embedding |
| 模型乱调工具怎么办？ | 意图闸 + 检索优先级 + 输出截断 + 轮数上限 + 副作用分级；实测问候 0 工具、课程问题 1 次检索 |
| 怎么保证不串号、不泄密？ | `user_id` 只从 JWT 进入 `ctx`，工具不能指定；桥接层全员可读仅限已发布课程 + 已确认节点 + 已绑定资料，草稿与未绑定私有资料隔离；密钥与错误均脱敏 |
| 对标前沿做了哪些具体改进？ | 不是只加功能名：把掌握度扩展为错因轨迹（标签/具体错因/提示层级/最近作答）、难度由后端确定性校准、答错沿先修图回溯或先出确认题排除偶然失误，每步都有接口、落库与单测 |

---

## 已知边界

- 会话锁是进程内 `asyncio.Lock`，仅支持单 worker；多实例部署需换数据库锁或 Redis 分布式锁；
- 语音按钮与音色管理页面已接入，真实合成 / 转写依赖云端 GPU 容器的 SSH 隧道，不可达时安全降级并提示；
- 副作用分级机制（`read` 自动放行、`external` / `paid` 默认拒绝）保留在注册表中，当前已无 `external` 工具；若后续接入联网搜索或付费工具，需同时配置开关与审批策略。
