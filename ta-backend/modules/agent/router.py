"""Agent 接口：极薄路由，收参 -> 调 service -> 返回 Schema / SSE 流。

路由层只负责鉴权、收参和返回流，不写模型循环。业务错误由 service 抛 ServiceError，
非流式接口交给全局处理器统一转成 {code, detail}；流式接口已开始推流，只能在流内
捕获 ServiceError 并推一条 error 事件收尾。
"""

import asyncio
import json
import logging
from contextlib import aclosing
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import StreamingResponse
from sqlmodel import Session as DbSession

from core.config import settings
from core.database import SessionDep, enging
from core.errors import ServiceError
from modules.agent import service
from modules.agent.prompts import PROMPT_INFOS
from modules.agent.schemas import (
    ChatMessage,
    MessageReply,
    ModelInfo,
    PracticeEvaluateRequest,
    PracticeEvaluateResult,
    PracticeGenerateRequest,
    PracticeQuestion,
    PromptInfo,
    RunSummary,
    SendMessageRequest,
    Session,
    SessionCreate,
    SessionInfo,
    SessionPatch,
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


def new_event_queue() -> asyncio.Queue:
    """创建有界 SSE 事件队列。

    队列满时 pump 侧的 put 会阻塞形成背压：慢客户端不会让事件无限堆积占满内存，
    而是让模型流的读取适当放缓。终止事件（done/error）仍会被 put，最终送达。
    """
    return asyncio.Queue(maxsize=settings.agent_sse_queue_maxsize)


@router.post("/sessions", response_model=Session)
def create_session(
    req: SessionCreate, session: SessionDep, user: CurrentUser
) -> Session:
    """新建一次教学会话，返回会话 id。"""
    return Session(
        id=service.create_session(session, user.id, req.course_id, req.model)
    )


@router.get("/sessions", response_model=list[SessionInfo])
def list_sessions(session: SessionDep, user: CurrentUser) -> list[SessionInfo]:
    """列出当前用户的会话，按最近更新排序。"""
    return service.list_sessions(session, user.id)


@router.patch("/sessions/{session_id}", response_model=SessionInfo)
def update_session(
    session_id: str, req: SessionPatch, session: SessionDep, user: CurrentUser
) -> SessionInfo:
    """更新会话标题和/或模型。"""
    return service.update_session(
        session, session_id, user.id, title=req.title, model=req.model
    )


@router.delete("/sessions/{session_id}")
def delete_session(
    session_id: str, session: SessionDep, user: CurrentUser
) -> dict[str, bool]:
    """删除会话及其消息、运行记录。"""
    service.delete_session(session, session_id, user.id)
    return {"deleted": True}


@router.get("/sessions/{session_id}/messages", response_model=list[ChatMessage])
def list_messages(
    session_id: str,
    session: SessionDep,
    user: CurrentUser,
    limit: int = Query(default=200, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
) -> list[ChatMessage]:
    """返回该会话最近一页消息历史，按时间正序。"""
    return service.list_messages(session, session_id, user.id, limit=limit, offset=offset)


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


@router.post(
    "/sessions/{session_id}/practice/evaluate", response_model=PracticeEvaluateResult
)
async def evaluate_practice(
    session_id: str,
    req: PracticeEvaluateRequest,
    session: SessionDep,
    user: CurrentUser,
) -> PracticeEvaluateResult:
    """评估学生作答，按后端规则更新掌握度与错因轨迹（模型无直接写分权）。"""
    return await service.evaluate_practice(
        session,
        session_id,
        user.id,
        req.node_id,
        req.question,
        req.answer,
        req.practice_id,
    )


@router.post(
    "/sessions/{session_id}/practice/generate", response_model=PracticeQuestion
)
async def generate_practice(
    session_id: str,
    req: PracticeGenerateRequest,
    session: SessionDep,
    user: CurrentUser,
) -> PracticeQuestion:
    """按当前掌握度与错因确定性校准难度，生成一道基于课程正文的练习题并落库。"""
    return await service.practice.generate_practice(
        session, session_id, user.id, req.node_id, req.difficulty
    )


@router.get("/models", response_model=list[ModelInfo])
def list_models(user: CurrentUser) -> list[ModelInfo]:
    """列出前端可切换的模型。"""
    return service.list_models()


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

        # 用队列把 service 的流与 HTTP 响应解耦：模型长时间没 token 时也能发心跳，
        # 避免 Nginx / 网关因为空闲而提前断开 SSE。
        events: asyncio.Queue[tuple[str, Any]] = new_event_queue()
        heartbeat_seconds = 15

        async def pump() -> None:
            try:
                # 流式响应可能持续十几秒，单独持有一个短生命周期 Session，避免依赖注入的
                # 会话在响应头返回后就被关闭（不同 FastAPI 版本的清理时机不完全一致）。
                with DbSession(enging) as db:
                    async with asyncio.timeout(settings.agent_run_timeout_seconds):
                        async with aclosing(
                            service.stream_message(
                                db, session_id, req.text, user.id, req.unit_id
                            )
                        ) as stream:
                            async for ev in stream:
                                await events.put(("event", ev))
            except Exception as exc:  # noqa: BLE001 - 流内必须把未预期异常转成 error 事件
                await events.put(("error", exc))
            finally:
                await events.put(("done", None))

        task = asyncio.create_task(pump())
        try:
            while True:
                if await request.is_disconnected():
                    return
                try:
                    kind, payload = await asyncio.wait_for(
                        events.get(), timeout=heartbeat_seconds
                    )
                except TimeoutError:
                    yield ": keep-alive\n\n"
                    continue

                if kind == "event":
                    yield encode_sse(payload["event"], payload["data"])
                elif kind == "error":
                    if isinstance(payload, ServiceError):
                        yield encode_sse(
                            "error",
                            {
                                "code": payload.code,
                                "status": payload.status_code,
                                "detail": payload.detail,
                            },
                        )
                    elif isinstance(payload, TimeoutError):
                        yield encode_sse(
                            "error",
                            {
                                "code": service.AgentModelTimeoutError.code,
                                "status": service.AgentModelTimeoutError.status_code,
                                "detail": service.AgentModelTimeoutError.default_detail,
                            },
                        )
                    else:
                        logger.exception("流式问答异常：session=%s", session_id)
                        yield encode_sse(
                            "error",
                            {
                                "code": service.AgentInternalError.code,
                                "status": service.AgentInternalError.status_code,
                                "detail": service.AgentInternalError.default_detail,
                            },
                        )
                    break
                elif kind == "done":
                    break
        finally:
            if not task.done():
                task.cancel()

    return StreamingResponse(
        event_stream(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
