"""Agent 循环与会话持久化：与大模型对话、调度工具、转发流，并把历史落进 SQLite。

模型负责理解问题、生成讲解和「提出」工具调用请求；真正的参数校验、工具执行和循环控制
由后端掌握。这里把「调用模型 -> 执行工具 -> 回传结果」串成循环，并把上游 OpenAI 流
翻译成项目自己的 SSE 事件，前端只认我们的事件协议，以后换模型供应商不用改前端。

持久化分三张表（见 models.py）：会话、消息、运行记录。previous_response_id 只是模型侧
的对话延续指针，失效时用消息历史重放；它不再是会话的唯一事实来源。
"""

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field

from openai import OpenAIError
from sqlmodel import Session, select

from core.config import settings
from core.errors import ServiceError
from core.llm import client
from modules.agent.models import (
    AgentMessage,
    AgentRun,
    AgentSession,
    RunStatus,
    utcnow,
)
from modules.agent.prompts import PROMPT_VERSION, build_teacher_prompt
from modules.agent.schemas import (
    AgentContext,
    ChatMessage,
    MessageReply,
    RunSummary,
    ToolRun,
)
from modules.agent.tools import TOOL_SCHEMAS, ToolResult, execute_tool

logger = logging.getLogger(__name__)

# 重放历史时的裁剪上限：单条消息最多保留多少字符、整体最多带多少字符。
_HISTORY_MESSAGE_CHARS = 4_000
_HISTORY_TOTAL_CHARS = 20_000


# ── 业务错误：各模块原地定义，全局处理器默认映射为 400 ──────────────────
class AgentTurnLimitError(ServiceError):
    code = "AGENT_TURN_LIMIT"
    default_detail = "工具调用轮数超限"


class AgentModelError(ServiceError):
    code = "AGENT_MODEL_ERROR"
    default_detail = "模型请求未正常完成"


class AgentSessionNotFound(ServiceError):
    code = "AGENT_SESSION_NOT_FOUND"
    default_detail = "会话不存在"


class AgentEmptyMessage(ServiceError):
    code = "AGENT_EMPTY_MESSAGE"
    default_detail = "消息不能为空"


class AgentInternalError(ServiceError):
    """流式响应已开始后才会用到：把未预期异常转成统一的 error 事件。"""

    code = "AGENT_INTERNAL_ERROR"
    default_detail = "服务器内部错误"


# ── 运行用量与并发锁 ──────────────────────────────────────────────────
@dataclass
class RunUsage:
    """累计一次运行内每轮模型调用的 token 用量。"""

    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0

    def add(self, usage: object | None) -> None:
        if usage is None:
            return
        if isinstance(usage, dict):
            input_tokens = usage.get("input_tokens", 0)
            output_tokens = usage.get("output_tokens", 0)
            total_tokens = usage.get("total_tokens", 0)
        else:
            input_tokens = getattr(usage, "input_tokens", 0)
            output_tokens = getattr(usage, "output_tokens", 0)
            total_tokens = getattr(usage, "total_tokens", 0)
        self.input_tokens += int(input_tokens or 0)
        self.output_tokens += int(output_tokens or 0)
        self.total_tokens += int(total_tokens or 0)


@dataclass
class RunStats:
    """一次运行的累计统计：token 用量、工具调用与模型调用次数。"""

    usage: RunUsage = field(default_factory=RunUsage)
    tools_used: list[dict] = field(default_factory=list)
    model_calls: int = 0


# 同一会话的请求串行执行，避免两条消息同时改写 last_response_id 与消息顺序。
# 这是进程内锁，开发期单 worker 足够；多 worker 部署时需要换成数据库锁或 Redis。
_session_locks: dict[str, asyncio.Lock] = {}


def _lock_for(session_id: str) -> asyncio.Lock:
    return _session_locks.setdefault(session_id, asyncio.Lock())


# ── 会话与消息 ────────────────────────────────────────────────────────
def create_session(db: Session, user_id: int, course_id: str | None) -> str:
    """新建会话，返回会话 id。"""
    session = AgentSession(
        id=uuid.uuid4().hex,
        user_id=user_id,
        course_id=(course_id or "").strip() or None,
    )
    db.add(session)
    db.commit()
    return session.id


def _get_session(db: Session, session_id: str, user_id: int) -> AgentSession:
    """按 id 取会话，并校验归属：不属于当前用户视同不存在，避免探测他人会话。"""
    session = db.exec(
        select(AgentSession).where(
            AgentSession.id == session_id, AgentSession.user_id == user_id
        )
    ).first()
    if session is None:
        raise AgentSessionNotFound()
    return session


def ensure_session(db: Session, session_id: str, user_id: int) -> None:
    """流式接口在开始推流前先校验会话，尽量把错误挡在响应头之前。"""
    _get_session(db, session_id, user_id)


def list_messages(db: Session, session_id: str, user_id: int) -> list[ChatMessage]:
    _get_session(db, session_id, user_id)
    rows = db.exec(
        select(AgentMessage)
        .where(AgentMessage.session_id == session_id)
        .order_by(AgentMessage.seq)
    ).all()
    return [_to_chat_message(row) for row in rows]


def list_runs(db: Session, session_id: str, user_id: int) -> list[RunSummary]:
    """返回该会话的运行统计，按创建时间正序；供前端把统计回挂到助教消息上。"""
    _get_session(db, session_id, user_id)
    rows = db.exec(
        select(AgentRun)
        .where(AgentRun.session_id == session_id)
        .order_by(AgentRun.created_at)
    ).all()
    return [_row_to_summary(row) for row in rows]


def _to_chat_message(row: AgentMessage) -> ChatMessage:
    return ChatMessage(
        id=row.id,
        role=row.role,
        content=row.content,
        created_at=row.created_at.isoformat() if row.created_at else None,
        run_id=row.run_id,
    )


def _recent_history(db: Session, session_id: str, limit: int) -> list[dict[str, str]]:
    """取最近若干条消息，按字符预算裁剪后按时间正序返回，供 response_id 失效时重放。"""
    rows = db.exec(
        select(AgentMessage)
        .where(AgentMessage.session_id == session_id)
        .order_by(AgentMessage.seq.desc())
        .limit(limit)
    ).all()

    history: list[dict[str, str]] = []
    budget = _HISTORY_TOTAL_CHARS
    for row in rows:  # 从新到旧，预算用完即停
        if budget <= 0:
            break
        content = row.content[:_HISTORY_MESSAGE_CHARS]
        if len(content) > budget:
            content = content[-budget:]
        history.append({"role": row.role, "content": content})
        budget -= len(content)
    history.reverse()
    return history


def _append_message(
    db: Session, state: AgentSession, role: str, content: str, *, run_id: str | None = None
) -> AgentMessage:
    row = AgentMessage(
        id=uuid.uuid4().hex,
        session_id=state.id,
        role=role,
        content=content,
        run_id=run_id,
    )
    db.add(row)
    if role == "user" and not state.title:
        state.title = " ".join(content.split())[:30]
    state.updated_at = utcnow()
    db.add(state)
    db.commit()
    db.refresh(row)
    return row


def _start_run(db: Session, ctx: AgentContext) -> AgentRun:
    run = AgentRun(
        id=ctx.run_id,
        session_id=ctx.session_id,
        user_id=ctx.user_id,
        status=RunStatus.RUNNING,
        prompt_version=PROMPT_VERSION,
        model=settings.openai_model,
    )
    db.add(run)
    db.commit()
    return run


def _finish_run(
    db: Session,
    run: AgentRun,
    *,
    status: RunStatus,
    stats: RunStats,
    error_code: str | None,
    started: float,
) -> None:
    """收尾运行记录；这里失败只记日志，不能覆盖原始业务异常。"""
    try:
        run.status = str(status)
        run.tools_json = json.dumps(stats.tools_used, ensure_ascii=False)
        run.model_calls = stats.model_calls
        run.input_tokens = stats.usage.input_tokens
        run.output_tokens = stats.usage.output_tokens
        run.total_tokens = stats.usage.total_tokens
        run.duration_ms = int((time.perf_counter() - started) * 1000)
        run.error_code = error_code
        run.finished_at = utcnow()
        db.add(run)
        db.commit()
    except Exception:
        logger.exception("写入运行记录失败：%s", run.id)
        db.rollback()


def _tool_record(result: ToolResult) -> dict:
    return {
        "name": result.name,
        "ok": result.ok,
        "duration_ms": result.duration_ms,
        "error": result.error,
    }


def _tool_runs(tools_used: list[dict]) -> list[ToolRun]:
    """把工具调用留痕转成展示模型，兼容历史记录里可能的缺字段。"""
    runs: list[ToolRun] = []
    for item in tools_used:
        if not isinstance(item, dict) or "name" not in item:
            continue
        runs.append(
            ToolRun(
                name=str(item["name"]),
                ok=bool(item.get("ok")),
                duration_ms=int(item.get("duration_ms") or 0),
                error=item.get("error"),
            )
        )
    return runs


def _run_summary(
    run: AgentRun,
    *,
    status: RunStatus,
    stats: RunStats,
    error_code: str | None,
    started: float,
) -> RunSummary:
    """把一次运行整理成前端可展示的摘要。"""
    return RunSummary(
        id=run.id,
        status=str(status),
        model=run.model,
        model_calls=stats.model_calls,
        tools=_tool_runs(stats.tools_used),
        input_tokens=stats.usage.input_tokens,
        output_tokens=stats.usage.output_tokens,
        total_tokens=stats.usage.total_tokens,
        duration_ms=int((time.perf_counter() - started) * 1000),
        error_code=error_code,
        created_at=run.created_at.isoformat() if run.created_at else utcnow().isoformat(),
    )


def _row_to_summary(row: AgentRun) -> RunSummary:
    """从数据库里的运行记录还原摘要。"""
    try:
        tools = json.loads(row.tools_json or "[]")
    except json.JSONDecodeError:
        tools = []
    return RunSummary(
        id=row.id,
        status=row.status,
        model=row.model,
        model_calls=row.model_calls,
        tools=_tool_runs(tools),
        input_tokens=row.input_tokens,
        output_tokens=row.output_tokens,
        total_tokens=row.total_tokens,
        duration_ms=row.duration_ms,
        error_code=row.error_code,
        created_at=row.created_at.isoformat() if row.created_at else "",
    )


def _new_context(
    state: AgentSession,
    user_id: int,
    *,
    unit_id: str | None,
    history: list[dict[str, str]],
) -> AgentContext:
    return AgentContext(
        user_id=user_id,
        run_id=uuid.uuid4().hex,
        session_id=state.id,
        course_id=state.course_id,
        unit_id=(unit_id or "").strip() or None,
        last_response_id=state.last_response_id,
        history=history,
    )


# ── 对外：非流式问答 ──────────────────────────────────────────────────
async def send_message(
    db: Session,
    session_id: str,
    text: str,
    user_id: int,
    unit_id: str | None = None,
) -> MessageReply:
    """在会话中追加用户消息，跑工具循环，再追加并返回助教回复。"""
    if not text.strip():
        raise AgentEmptyMessage()

    async with _lock_for(session_id):
        state = _get_session(db, session_id, user_id)
        history = _recent_history(db, state.id, settings.agent_history_messages)
        ctx = _new_context(state, user_id, unit_id=unit_id, history=history)
        started = time.perf_counter()
        run = _start_run(db, ctx)
        stats = RunStats()
        status = RunStatus.FAILED
        error_code: str | None = None

        try:
            _append_message(db, state, "user", text)
            reply_text = await run_agent_once(text, ctx, stats=stats)
            reply_row = _append_message(
                db, state, "assistant", reply_text, run_id=ctx.run_id
            )
            state.last_response_id = ctx.last_response_id
            state.updated_at = utcnow()
            db.add(state)
            db.commit()
            status = RunStatus.COMPLETED
            return MessageReply(
                message=_to_chat_message(reply_row), teaching_action=None
            )
        except AgentTurnLimitError as exc:
            status, error_code = RunStatus.TURN_LIMIT, exc.code
            raise
        except ServiceError as exc:
            status, error_code = RunStatus.FAILED, exc.code
            raise
        except Exception as exc:
            status, error_code = RunStatus.FAILED, AgentModelError.code
            raise AgentModelError() from exc
        finally:
            _finish_run(
                db,
                run,
                status=status,
                stats=stats,
                error_code=error_code,
                started=started,
            )


# ── 对外：流式问答 ────────────────────────────────────────────────────
async def stream_message(
    db: Session,
    session_id: str,
    text: str,
    user_id: int,
    unit_id: str | None = None,
) -> AsyncIterator[dict]:
    """在会话中追加用户消息，流式运行工具循环，逐字转发并把助教回复落库。

    与 send_message 的区别：不一次性返回，而是把上游流翻译成事件字典逐条 yield。
    收到 run.completed 前先落库助教回复，保证前端收尾时后端已持久化；若中途抛错，
    则不写助教回复，只留用户消息，前端按 error 事件收尾。
    """
    if not text.strip():
        raise AgentEmptyMessage()

    async with _lock_for(session_id):
        state = _get_session(db, session_id, user_id)
        history = _recent_history(db, state.id, settings.agent_history_messages)
        ctx = _new_context(state, user_id, unit_id=unit_id, history=history)
        started = time.perf_counter()
        run = _start_run(db, ctx)
        stats = RunStats()
        parts: list[str] = []
        status = RunStatus.FAILED
        error_code: str | None = None
        completed = False

        try:
            _append_message(db, state, "user", text)
            async for ev in run_agent_stream(text, ctx, stats=stats):
                event = ev["event"]
                if event == "message.delta":
                    parts.append(ev["data"]["text"])
                elif event == "run.completed":
                    reply_text = "".join(parts)
                    if not reply_text.strip():
                        raise AgentModelError("模型未返回有效内容")
                    _append_message(
                        db, state, "assistant", reply_text, run_id=ctx.run_id
                    )
                    state.last_response_id = ctx.last_response_id
                    state.updated_at = utcnow()
                    db.add(state)
                    db.commit()
                    completed = True
                    status = RunStatus.COMPLETED
                    # 收尾事件带上运行摘要，前端无需再发请求即可展示统计。
                    ev = {
                        "event": "run.completed",
                        "data": _run_summary(
                            run,
                            status=status,
                            stats=stats,
                            error_code=None,
                            started=started,
                        ).model_dump(),
                    }
                yield ev
        except (GeneratorExit, asyncio.CancelledError):
            # 前端断线：保留用户消息，不写半截回复；已完成的那一轮保持 completed。
            if not completed:
                status, error_code = RunStatus.CANCELLED, "CLIENT_DISCONNECT"
            raise
        except AgentTurnLimitError as exc:
            status, error_code = RunStatus.TURN_LIMIT, exc.code
            raise
        except ServiceError as exc:
            status, error_code = RunStatus.FAILED, exc.code
            raise
        except Exception as exc:
            status, error_code = RunStatus.FAILED, AgentModelError.code
            raise AgentModelError() from exc
        finally:
            _finish_run(
                db,
                run,
                status=status,
                stats=stats,
                error_code=error_code,
                started=started,
            )


# ── 模型调用与工具循环 ────────────────────────────────────────────────
def _replay_input(ctx: AgentContext, user_text: str) -> list[dict[str, str]]:
    return [*ctx.history, {"role": "user", "content": user_text}]


def _full_history_mode() -> bool:
    """是否每轮重放完整对话，而不是依赖 previous_response_id。

    OpenAI 默认用 previous_response_id 延续响应；DeepSeek 虽然兼容 Responses API，
    但不支持跨响应把 function_call_output 关联回上一轮的 call_id，因此工具循环必须
    把 function_call 与 function_call_output 一起放回 input 重放。
    """
    return settings.openai_tool_history == "full"


def _function_call_item(call) -> dict:
    """把模型返回的 function_call 还原成 Responses API 的输入项。"""
    return {
        "type": "function_call",
        "call_id": call.call_id,
        "name": call.name,
        "arguments": call.arguments,
    }


def _should_replay(exc: OpenAIError) -> bool:
    """判断是否属于「上一轮 response_id 已失效」，可以退回历史消息重放。"""
    status_code = getattr(exc, "status_code", None)
    message = str(exc).lower()
    return (
        status_code == 404
        or "previous_response_id" in message
        or "previous response" in message
    )


async def _create_response(
    *,
    ctx: AgentContext,
    user_text: str,
    turn: int,
    pending_input: str | list[dict],
    previous_response_id: str | None,
    stream: bool,
):
    """统一封装模型调用：previous_response_id 失效时，首轮用历史消息重放一次。"""
    full_history = _full_history_mode()
    payload = {
        "model": settings.openai_model,
        "instructions": build_teacher_prompt(ctx),
        "input": pending_input,
        "previous_response_id": None if full_history else previous_response_id,
        "tools": TOOL_SCHEMAS,
        "parallel_tool_calls": False,
        # previous_response_id 依赖模型侧保留响应；full 模式每轮自带完整上下文，无需 store。
        "store": not full_history,
        "stream": stream,
    }
    try:
        return await client.responses.create(**payload)
    except OpenAIError as exc:
        if turn == 0 and previous_response_id and _should_replay(exc):
            logger.warning("上一轮 response_id 已失效，改用历史消息重放：%s", exc)
            payload["previous_response_id"] = None
            payload["input"] = _replay_input(ctx, user_text)
            return await client.responses.create(**payload)
        raise


async def run_agent_once(
    user_text: str,
    ctx: AgentContext,
    *,
    max_turns: int | None = None,
    stats: RunStats | None = None,
) -> str:
    """多轮工具调用（非流式）：调用模型 -> 执行工具 -> 回传结果，直到给出最终回答。"""
    max_turns = max_turns or settings.agent_max_turns
    stats = stats if stats is not None else RunStats()

    full_history = _full_history_mode()
    pending_input: str | list[dict] = (
        _replay_input(ctx, user_text) if full_history else user_text
    )
    response_id: str | None = None if full_history else ctx.last_response_id

    for turn in range(max_turns):
        try:
            resp = await _create_response(
                ctx=ctx,
                user_text=user_text,
                turn=turn,
                pending_input=pending_input,
                previous_response_id=response_id,
                stream=False,
            )
        except OpenAIError as exc:
            logger.warning("模型调用失败：%s", exc)
            raise AgentModelError() from exc

        stats.model_calls += 1
        response_id = resp.id
        stats.usage.add(resp.usage)
        calls = [item for item in resp.output if item.type == "function_call"]
        if not calls:
            reply_text = (resp.output_text or "").strip()
            if not reply_text:
                raise AgentModelError("模型未返回有效内容")
            # full 模式下不依赖模型侧响应指针，避免下一轮误用失效 id。
            ctx.last_response_id = None if full_history else response_id
            return reply_text

        next_input: list[dict] = list(pending_input) if full_history else []
        for call in calls:
            result = await execute_tool(call.name, call.arguments, ctx)
            stats.tools_used.append(_tool_record(result))
            if full_history:
                next_input.append(_function_call_item(call))
            next_input.append(
                {
                    "type": "function_call_output",
                    "call_id": call.call_id,
                    "output": result.content,
                }
            )
        pending_input = next_input

    raise AgentTurnLimitError()


async def run_agent_stream(
    user_text: str,
    ctx: AgentContext,
    *,
    max_turns: int | None = None,
    stats: RunStats | None = None,
) -> AsyncIterator[dict]:
    """多轮工具调用（流式）：把上游 OpenAI 流翻译成项目自己的 SSE 事件字典。

    每个事件形如 {"event": ..., "data": ...}，由 router 编码成 SSE 帧推给前端。
    工具失败不会中断整条流：失败文本会作为 function_call_output 交回模型继续回答。
    """
    max_turns = max_turns or settings.agent_max_turns
    stats = stats if stats is not None else RunStats()

    full_history = _full_history_mode()
    pending_input: str | list[dict] = (
        _replay_input(ctx, user_text) if full_history else user_text
    )
    response_id: str | None = None if full_history else ctx.last_response_id
    produced_text = False

    for turn in range(max_turns):
        try:
            stream = await _create_response(
                ctx=ctx,
                user_text=user_text,
                turn=turn,
                pending_input=pending_input,
                previous_response_id=response_id,
                stream=True,
            )
        except OpenAIError as exc:
            logger.warning("模型调用失败：%s", exc)
            raise AgentModelError() from exc

        stats.model_calls += 1

        pending_calls = []
        try:
            async for ev in stream:
                if ev.type == "response.output_text.delta":
                    if ev.delta:
                        produced_text = True
                        yield {"event": "message.delta", "data": {"text": ev.delta}}
                elif (
                    ev.type == "response.output_item.done"
                    and ev.item.type == "function_call"
                ):
                    pending_calls.append(ev.item)
                elif ev.type == "response.completed":
                    response_id = ev.response.id
                    # full 模式下不依赖模型侧响应指针，避免下一轮误用失效 id。
                    ctx.last_response_id = None if full_history else response_id
                    stats.usage.add(ev.response.usage)
                elif ev.type in ("response.failed", "response.incomplete", "error"):
                    raise AgentModelError()
        except OpenAIError as exc:
            logger.warning("流式模型调用失败：%s", exc)
            raise AgentModelError() from exc

        if not pending_calls:
            if not produced_text:
                raise AgentModelError("模型未返回有效内容")
            yield {"event": "run.completed", "data": {"run_id": ctx.run_id}}
            return

        next_input: list[dict] = list(pending_input) if full_history else []
        for call in pending_calls:
            yield {"event": "tool.started", "data": {"tool": call.name}}
            result = await execute_tool(call.name, call.arguments, ctx)
            stats.tools_used.append(_tool_record(result))
            yield {
                "event": "tool.completed",
                "data": {
                    "tool": call.name,
                    "ok": result.ok,
                    "duration_ms": result.duration_ms,
                },
            }
            if full_history:
                next_input.append(_function_call_item(call))
            next_input.append(
                {
                    "type": "function_call_output",
                    "call_id": call.call_id,
                    "output": result.content,
                }
            )
        pending_input = next_input

    raise AgentTurnLimitError()
