"""Agent 接口的请求 / 响应模型与一次运行的上下文。

文档：请求体 https://fastapi.tiangolo.com/zh/tutorial/body/
"""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, Field


class SessionCreate(BaseModel):
    """新建会话：course_id 可空，表示尚未绑定课程。"""

    course_id: str | None = None


class Session(BaseModel):
    id: str


class ChatMessage(BaseModel):
    """会话里的一条消息，与前端 types/index.ts 的 ChatMessage 对齐。"""

    id: str
    role: Literal["user", "assistant"]
    content: str
    created_at: str | None = None


class SendMessageRequest(BaseModel):
    text: str = Field(min_length=1)


class MessageReply(BaseModel):
    """发送消息的返回：助教回复 + 可选的教学动作标记（MVP 恒为空）。"""

    message: ChatMessage
    teaching_action: str | None = None


# ── 管理页：工具与提示词元信息 ─────────────────────────────────────────
ToolSideEffect = Literal["read", "external", "paid"]


class ToolInfo(BaseModel):
    name: str
    description: str
    side_effect: ToolSideEffect
    timeout_ms: int


class PromptInfo(BaseModel):
    version: str
    description: str


# ── SSE 流式接口（/agent/runs）沿用旧请求模型，下一步再对齐会话语义 ──────
class RunRequest(BaseModel):
    message: str = Field(min_length=1)


@dataclass
class AgentContext:
    """一次运行（run）的请求级上下文：由 router 创建，贯穿 service 与 tools。

    - user_id：从 get_current_user 拿到，工具做权限 / 归属校验时用；
    - run_id：本次运行的标识，SSE 收尾事件会回给前端；
    - last_response_id：上一轮 OpenAI response 的 id，会话多轮延续用；
      run_agent_once 结束时会把最新一轮的 response id 回写到这里。
    """

    user_id: int
    run_id: str
    last_response_id: str | None = None
