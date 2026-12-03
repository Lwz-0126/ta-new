"""Agent 循环与内存会话：与大模型对话、调度工具、转发流，并按会话保存消息历史。

模型负责理解问题、生成讲解和「提出」工具调用请求；真正的参数校验、工具执行和循环控制
由后端掌握。这里把「调用模型 -> 执行工具 -> 回传结果」串成循环，并把上游 OpenAI 流
翻译成项目自己的 SSE 事件，前端只认我们的事件协议，以后换模型供应商不用改前端。

会话 MVP 用模块级字典在内存里存消息历史与上一轮 response id（前端本已自持一份消息列表），
进程重启即清空；对话历史真正入库属于后续迭代，见 agent.md「迭代一」。
"""

import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime

from core.config import settings
from core.errors import ServiceError
from core.llm import client
from modules.agent.prompts import build_teacher_prompt
from modules.agent.schemas import AgentContext, ChatMessage, MessageReply
from modules.agent.tools import TOOL_SCHEMAS, execute_tool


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


# ── 内存会话存储（MVP）────────────────────────────────────────────────
@dataclass
class SessionState:
    user_id: int
    course_id: str | None
    messages: list[ChatMessage] = field(default_factory=list)
    last_response_id: str | None = None


_sessions: dict[str, SessionState] = {}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def create_session(user_id: int, course_id: str | None) -> str:
    """新建会话，返回会话 id。"""
    session_id = uuid.uuid4().hex
    _sessions[session_id] = SessionState(user_id=user_id, course_id=course_id)
    return session_id


def _get_state(session_id: str, user_id: int) -> SessionState:
    """按 id 取会话，并校验归属：不属于当前用户视同不存在，避免探测他人会话。"""
    state = _sessions.get(session_id)
    if state is None or state.user_id != user_id:
        raise AgentSessionNotFound()
    return state


def list_messages(session_id: str, user_id: int) -> list[ChatMessage]:
    return _get_state(session_id, user_id).messages


async def send_message(session_id: str, text: str, user_id: int) -> MessageReply:
    """在会话中追加用户消息，跑工具循环，再追加并返回助教回复。"""
    state = _get_state(session_id, user_id)
    state.messages.append(
        ChatMessage(
            id=uuid.uuid4().hex, role="user", content=text, created_at=_now_iso()
        )
    )

    ctx = AgentContext(
        user_id=user_id,
        run_id=uuid.uuid4().hex,
        last_response_id=state.last_response_id,
    )
    reply_text = await run_agent_once(text, ctx)
    state.last_response_id = ctx.last_response_id

    reply = ChatMessage(
        id=uuid.uuid4().hex, role="assistant", content=reply_text, created_at=_now_iso()
    )
    state.messages.append(reply)
    return MessageReply(message=reply, teaching_action=None)


async def stream_message(
    session_id: str, text: str, user_id: int
) -> AsyncIterator[dict]:
    """在会话中追加用户消息，流式运行工具循环，逐字转发并把助教回复落进会话。

    与 send_message 的区别：不一次性返回，而是把上游流翻译成事件字典逐条 yield。
    收到 run.completed 前先落库助教回复，保证前端收尾时后端已持久化；若中途抛错，
    则不写助教回复，只留用户消息，前端按 error 事件收尾。
    """
    state = _get_state(session_id, user_id)
    state.messages.append(
        ChatMessage(
            id=uuid.uuid4().hex, role="user", content=text, created_at=_now_iso()
        )
    )

    ctx = AgentContext(
        user_id=user_id,
        run_id=uuid.uuid4().hex,
        last_response_id=state.last_response_id,
    )
    parts: list[str] = []
    async for ev in run_agent_stream(text, ctx):
        if ev["event"] == "message.delta":
            parts.append(ev["data"]["text"])
        elif ev["event"] == "run.completed":
            state.last_response_id = ctx.last_response_id
            state.messages.append(
                ChatMessage(
                    id=uuid.uuid4().hex,
                    role="assistant",
                    content="".join(parts),
                    created_at=_now_iso(),
                )
            )
        yield ev


async def run_agent_once(user_text: str, ctx: AgentContext, max_turns: int = 5) -> str:
    """多轮工具调用（非流式）：调用模型 -> 执行工具 -> 回传结果，直到给出最终回答。"""
    pending_input: str | list[dict] = user_text
    response_id: str | None = ctx.last_response_id

    for _ in range(max_turns):
        resp = await client.responses.create(
            model=settings.openai_model,
            instructions=build_teacher_prompt(ctx),
            input=pending_input,
            previous_response_id=response_id,
            tools=TOOL_SCHEMAS,
            parallel_tool_calls=False,  # 初期关闭并行，先把日志跑稳
        )
        response_id = resp.id
        calls = [i for i in resp.output if i.type == "function_call"]
        if not calls:
            ctx.last_response_id = response_id  # 回写，会话下一轮延续用
            return resp.output_text  # 无工具调用，返回最终回答
        pending_input = [
            {
                "type": "function_call_output",
                "call_id": c.call_id,
                "output": await execute_tool(c.name, c.arguments, ctx),
            }
            for c in calls
        ]
    raise AgentTurnLimitError()


async def run_agent_stream(
    user_text: str, ctx: AgentContext, max_turns: int = 5
) -> AsyncIterator[dict]:
    """多轮工具调用（流式）：把上游 OpenAI 流翻译成项目自己的 SSE 事件字典。

    每个事件形如 {"event": ..., "data": ...}，由 router 编码成 SSE 帧推给前端。
    """
    pending_input: str | list[dict] = user_text
    response_id: str | None = ctx.last_response_id

    for _ in range(max_turns):
        stream = await client.responses.create(
            model=settings.openai_model,
            instructions=build_teacher_prompt(ctx),
            input=pending_input,
            previous_response_id=response_id,
            tools=TOOL_SCHEMAS,
            parallel_tool_calls=False,
            stream=True,
        )
        pending_calls = []
        async for ev in stream:
            if ev.type == "response.output_text.delta":
                yield {"event": "message.delta", "data": {"text": ev.delta}}
            elif (
                ev.type == "response.output_item.done"
                and ev.item.type == "function_call"
            ):
                pending_calls.append(ev.item)
            elif ev.type == "response.completed":
                response_id = ev.response.id
                ctx.last_response_id = response_id  # 回写，供会话下一轮延续
            elif ev.type in ("response.failed", "response.incomplete", "error"):
                raise AgentModelError()
        if not pending_calls:
            yield {"event": "run.completed", "data": {"run_id": ctx.run_id}}
            return
        pending_input = []
        for c in pending_calls:
            yield {"event": "tool.started", "data": {"tool": c.name}}
            out = await execute_tool(c.name, c.arguments, ctx)
            yield {"event": "tool.completed", "data": {"tool": c.name}}
            pending_input.append(
                {"type": "function_call_output", "call_id": c.call_id, "output": out}
            )
    raise AgentTurnLimitError()
