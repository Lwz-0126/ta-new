"""Agent 数据表：教学会话、消息历史、运行留痕、知识点掌握度与校准练习。

五张表都归属于 agent 模块，不跨模块直接引用其他业务的 ORM 表：

- AgentSession：一次教学会话，绑定学习者与课程（course_id 仅作标识，课程模块接入后
  再补课程名与大纲快照）；
- AgentMessage：会话里的消息，seq 自增保证读取顺序稳定；
- AgentRun：一次「用户发问 -> 模型循环 -> 回复」的运行记录，用于成本核算与排错；
- AgentMastery：学生对知识点的掌握度与错因轨迹，只由后端依据作答评估更新，模型无权直接写；
- AgentPractice：按掌握度与错因校准生成的练习题及作答结果，支撑诊断→练习→再诊断闭环。

文档：SQL 数据库 https://fastapi.tiangolo.com/zh/tutorial/sql-databases/
"""

from datetime import UTC, datetime
from enum import StrEnum

from sqlalchemy import UniqueConstraint, inspect, text
from sqlalchemy.engine import Engine
from sqlmodel import Field, SQLModel


def utcnow() -> datetime:
    """统一的时间戳来源，避免各文件各写一遍 datetime.now(UTC)。"""
    return datetime.now(UTC)


def ensure_run_columns(engine: Engine) -> None:
    """为已有 agent_run 表补列；create_all 只建新表，不会改已有表结构。"""
    inspector = inspect(engine)
    if "agent_run" not in inspector.get_table_names():
        return
    existing = {column["name"] for column in inspector.get_columns("agent_run")}
    statements: list[str] = []
    if "prompt_text" not in existing:
        statements.append("ALTER TABLE agent_run ADD COLUMN prompt_text TEXT NOT NULL DEFAULT ''")
    if "prompt_hash" not in existing:
        statements.append("ALTER TABLE agent_run ADD COLUMN prompt_hash TEXT NOT NULL DEFAULT ''")
    if not statements:
        return
    with engine.begin() as conn:
        for statement in statements:
            conn.execute(text(statement))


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
    # 会话绑定的模型；空字符串表示使用服务端默认模型（兼容旧会话）。
    model: str = ""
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
    # 当轮实际下发给模型的完整 instructions 与摘要，便于回放历史运行效果。
    prompt_text: str = ""
    prompt_hash: str = ""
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


class AgentMastery(SQLModel, table=True):
    """学生对某个知识点的掌握度与错因轨迹：聊天历史 ≠ 掌握知识，只由后端评估写入。

    level 语义：0 未评估 / 1 听过概念 / 2 能跟思路 / 3 能独立作答 / 4 熟练应用 / 5 能讲给别人。
    error_tags 存 JSON 数组（按频次降序的错因标签），last_misconception 存最近一次具体错因，
    hint_level 0-3 决定下一轮导师的提示层级（0 直接推进，3 给完整推导）。
    """

    __tablename__ = "agent_mastery"
    __table_args__ = (UniqueConstraint("user_id", "node_id"),)

    id: int | None = Field(default=None, primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    node_id: int = Field(index=True)
    level: int = Field(default=0, ge=0, le=5)
    evaluations: int = Field(default=0, ge=0)
    last_verdict: str = ""
    error_tags: str = "[]"
    last_misconception: str = ""
    hint_level: int = Field(default=0, ge=0, le=3)
    last_answer_at: datetime | None = None
    updated_at: datetime = Field(default_factory=utcnow)


class AgentPractice(SQLModel, table=True):
    """一次按掌握度与错因校准生成的练习题；作答后关联评估结果。"""

    __tablename__ = "agent_practice"

    id: str = Field(primary_key=True)
    user_id: int = Field(foreign_key="user.id", index=True)
    session_id: str = Field(foreign_key="agent_session.id", index=True)
    node_id: int = Field(index=True)
    course_id: str | None = Field(default=None, index=True)
    question: str
    # 1 基础概念 / 2 思路应用 / 3 综合迁移；由后端确定性规则决定，模型不写分。
    difficulty: int = Field(default=1, ge=1, le=3)
    focus: str = ""
    calibration_reason: str = ""
    status: str = Field(default="pending", index=True)
    answer: str = ""
    verdict: str = ""
    misconception: str = ""
    created_at: datetime = Field(default_factory=utcnow)
    answered_at: datetime | None = None
