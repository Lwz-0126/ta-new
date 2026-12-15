"""Agent 接口：极薄路由，收参 -> 调 service -> 返回 Schema / SSE 流。

路由层只负责鉴权、收参和返回流，不写模型循环。业务错误由 service 抛 ServiceError，
非流式接口交给全局处理器统一转成 {code, detail}；流式接口已开始推流，只能在流内
捕获 ServiceError 并推一条 error 事件收尾。
"""

import json
import logging
from contextlib import aclosing
from typing import Annotated

from fastapi import APIRouter, Depends, Request
from fastapi.responses import StreamingResponse
from sqlmodel import Session as DbSession

from core.database import SessionDep, enging
from core.errors import ServiceError
from modules.agent import service
from modules.agent.prompts import PROMPT_INFOS
from modules.agent.schemas import (
    ChatMessage,
    MessageReply,
    PromptInfo,
    RunSummary,
    SendMessageRequest,
    Session,
    SessionCreate,
    ToolInfo,
)
from modules.agent.tools import TOOL_INFOS
from modules.auth.deps import get_current_user
from modules.auth.models import User

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/agent", tags=["agent"])

CurrentUser = Annotated[User, Depends(get_current_user)]


def encode_sse(event: str, data: dict) -> str:
    """把事件编码成 SSE 帧：event: / data: / 空行。"""
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.post("/sessions", response_model=Session)
def create_session(
    req: SessionCreate, session: SessionDep, user: CurrentUser
) -> Session:
    """新建一次教学会话，返回会话 id。"""
    return Session(id=service.create_session(session, user.id, req.course_id))


@router.get("/sessions/{session_id}/messages", response_model=list[ChatMessage])
def list_messages(
    session_id: str, session: SessionDep, user: CurrentUser
) -> list[ChatMessage]:
    """返回该会话的消息历史。"""
    return service.list_messages(session, session_id, user.id)


@router.get("/sessions/{session_id}/runs", response_model=list[RunSummary])
def list_runs(
    session_id: str, session: SessionDep, user: CurrentUser
) -> list[RunSummary]:
    """返回该会话的运行统计（模型调用、工具、耗时），供前端回挂到消息上。"""
    return service.list_runs(session, session_id, user.id)


@router.post("/sessions/{session_id}/messages", response_model=MessageReply)
async def send_message(
    session_id: str,
    req: SendMessageRequest,
    session: SessionDep,
    user: CurrentUser,
) -> MessageReply:
    """在会话中发送一条消息，运行工具循环后返回助教回复。"""
    return await service.send_message(
        session, session_id, req.text, user.id, req.unit_id
    )


@router.get("/tools", response_model=list[ToolInfo])
def list_tools(user: CurrentUser) -> list[ToolInfo]:
    """列出当前注册的本地工具及其元信息。"""
    return TOOL_INFOS


@router.get("/prompts", response_model=list[PromptInfo])
def list_prompts(user: CurrentUser) -> list[PromptInfo]:
    """列出当前提示词版本。"""
    return PROMPT_INFOS


@router.post("/sessions/{session_id}/messages/stream")
async def send_message_stream(
    session_id: str,
    req: SendMessageRequest,
    request: Request,
    user: CurrentUser,
) -> StreamingResponse:
    """多轮工具调用问答（SSE 流式）：逐字推送文本并实时通知工具状态，结果落进会话。"""
    if not req.text.strip():
        raise service.AgentEmptyMessage()

    # 先校验会话归属，尽量在返回 200 + SSE 之前把 400 错误抛给调用方。
    with DbSession(enging) as check_db:
        service.ensure_session(check_db, session_id, user.id)

    async def event_stream():
        if await request.is_disconnected():
            return
        # 流式响应可能持续十几秒，单独持有一个短生命周期 Session，避免依赖注入的
        # 会话在响应头返回后就被关闭（不同 FastAPI 版本的清理时机不完全一致）。
        with DbSession(enging) as db:
            try:
                async with aclosing(
                    service.stream_message(
                        db, session_id, req.text, user.id, req.unit_id
                    )
                ) as stream:
                    async for ev in stream:
                        if await request.is_disconnected():
                            return
                        yield encode_sse(ev["event"], ev["data"])
            except ServiceError as exc:
                yield encode_sse("error", {"code": exc.code, "detail": exc.detail})
            except Exception:
                logger.exception("流式问答异常：session=%s", session_id)
                yield encode_sse(
                    "error",
                    {
                        "code": service.AgentInternalError.code,
                        "detail": service.AgentInternalError.default_detail,
                    },
                )

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
