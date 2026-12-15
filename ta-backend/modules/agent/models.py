"""Agent 数据表：教学会话、消息历史与每次运行的留痕。

三张表都归属于 agent 模块，不跨模块直接引用其他业务的 ORM 表：

- AgentSession：一次教学会话，绑定学习者与课程（course_id 仅作标识，课程模块接入后
  再补课程名与大纲快照）；
- AgentMessage：会话里的消息，seq 自增保证读取顺序稳定；
- AgentRun：一次「用户发问 -> 模型循环 -> 回复」的运行记录，用于成本核算与排错。

文档：SQL 数据库 https://fastapi.tiangolo.com/zh/tutorial/sql-databases/
"""

from datetime import UTC, datetime
from enum import StrEnum

from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    """统一的时间戳来源，避免各文件各写一遍 datetime.now(UTC)。"""
    return datetime.now(UTC)


class RunStatus(StrEnum):
    """一次运行的生命周期状态。"""

    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    TURN_LIMIT = "turn_limit"
    CANCELLED = "cancelled"


class AgentSession(SQLModel, table=True):
    """一次教学会话。

    last_response_id 是模型侧的对话延续指针，不是业务数据；它失效时 service 会用
    AgentMessage 里的历史重新构造上下文，所以会话不会因为指针过期而丢上下文。
    """

    __tablename__ = "agent_session"

    id: str = Field(primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    course_id: str | None = Field(default=None, index=True)
    title: str = ""
    last_response_id: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    updated_at: datetime = Field(default_factory=utcnow)


class AgentMessage(SQLModel, table=True):
    """会话消息：对外仍只暴露 uuid 形式的 id，seq 仅用于稳定排序。"""

    __tablename__ = "agent_message"

    seq: int | None = Field(default=None, primary_key=True)
    id: str = Field(index=True, unique=True)
    session_id: str = Field(foreign_key="agent_session.id", index=True)
    # 助教消息关联的 run；用于把运行统计（模型调用、工具、耗时）回挂到消息上。
    run_id: str | None = Field(default=None, index=True)
    role: str = Field(index=True)
    content: str
    created_at: datetime = Field(default_factory=utcnow)


class AgentRun(SQLModel, table=True):
    """一次运行的审计记录：状态、工具调用、token 用量与耗时。"""

    __tablename__ = "agent_run"

    id: str = Field(primary_key=True)
    session_id: str = Field(foreign_key="agent_session.id", index=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    status: str = Field(default=RunStatus.RUNNING)
    prompt_version: str = ""
    model: str = ""
    model_calls: int = 0
    tools_json: str = "[]"
    input_tokens: int = 0
    output_tokens: int = 0
    total_tokens: int = 0
    duration_ms: int = 0
    error_code: str | None = None
    created_at: datetime = Field(default_factory=utcnow)
    finished_at: datetime | None = None
