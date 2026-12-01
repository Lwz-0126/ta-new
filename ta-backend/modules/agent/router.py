"""Agent 接口：极薄路由，收参 -> 调 service -> 返回 Schema / SSE 流。

路由层只负责鉴权、收参和返回流，不写模型循环。业务错误由 service 抛 ServiceError，
非流式接口交给全局处理器统一转成 {code, detail}；流式接口已开始推流，只能在流内
捕获 ServiceError 并推一条 error 事件收尾。
"""

import json
from typing import Annotated
from uuid import uuid4

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse

from core.errors import ServiceError
from modules.agent import service
from modules.agent.prompts import PROMPT_INFOS
from modules.agent.schemas import (
    AgentContext,
    ChatMessage,
    MessageReply,
    PromptInfo,
    RunRequest,
    SendMessageRequest,
    Session,
    SessionCreate,
    ToolInfo,
)
from modules.agent.tools import TOOL_INFOS
from modules.auth.deps import get_current_user
from modules.auth.models import User

router = APIRouter(prefix="/agent", tags=["agent"])

CurrentUser = Annotated[User, Depends(get_current_user)]


def encode_sse(event: str, data: dict) -> str:
    """把事件编码成 SSE 帧：event: / data: / 空行。"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


def _new_context(user: User) -> AgentContext:
    return AgentContext(user_id=user.id, run_id=uuid4().hex)


@router.post("/sessions", response_model=Session)
def create_session(req: SessionCreate, user: CurrentUser) -> Session:
    """新建一次教学会话，返回会话 id。"""
    return Session(id=service.create_session(user.id, req.course_id))


@router.get("/sessions/{session_id}/messages", response_model=list[ChatMessage])
def list_messages(session_id: str, user: CurrentUser) -> list[ChatMessage]:
    """返回该会话的消息历史。"""
    return service.list_messages(session_id, user.id)


@router.post("/sessions/{session_id}/messages", response_model=MessageReply)
async def send_message(
    session_id: str, req: SendMessageRequest, user: CurrentUser
) -> MessageReply:
    """在会话中发送一条消息，运行工具循环后返回助教回复。"""
    return await service.send_message(session_id, req.text, user.id)


@router.get("/tools", response_model=list[ToolInfo])
def list_tools(user: CurrentUser) -> list[ToolInfo]:
    """列出当前注册的本地工具及其元信息。"""
    return TOOL_INFOS


@router.get("/prompts", response_model=list[PromptInfo])
def list_prompts(user: CurrentUser) -> list[PromptInfo]:
    """列出当前提示词版本。"""
    return PROMPT_INFOS


@router.post("/runs")
async def create_run(
    req: RunRequest, request: Request, user: CurrentUser
) -> StreamingResponse:
    """多轮工具调用问答（SSE 流式），逐字推送文本并实时通知工具执行状态。"""

    async def event_stream():
        ctx = _new_context(user)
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
