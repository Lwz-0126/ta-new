"""学情诊断只读接口：由 Agent 模块基于真实掌握度与运行审计提供。

前端「学情诊断」页原本请求 /learner/progress 等接口，但后端一直没有 learner 模块，
导致页面显示 Not Found。这里用 Agent 已有的四张表 + 课程模块只读服务补齐这套契约：

- 课程进度：已发布课程全员可见，单元状态由 agent_mastery 掌握等级推导（不编造学习记录）；
- 掌握维度：按 agent_mastery 的 level 分布聚合，无评估记录时返回 null；
- 近期历程：直接读 agent_run / agent_message / agent_session 的真实运行留痕。

所有查询都按 JWT 里的 user_id 隔离，且只提供只读接口；掌握度只会由
POST /agent/sessions/{id}/practice/evaluate 经后端规则写入。
"""

import json
from datetime import UTC, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlmodel import Session, or_, select

from core.database import SessionDep
from modules.agent import practice
from modules.agent.models import AgentMastery, AgentMessage, AgentRun, AgentSession
from modules.agent.schemas import PracticeDiagnosis
from modules.auth.deps import get_current_user
from modules.auth.models import User
from modules.course import service as course_service
from modules.course.models import Course, CourseStatus, KnowledgeNode, ReviewStatus

router = APIRouter(prefix="/learner", tags=["learner"])
CurrentUser = Annotated[User, Depends(get_current_user)]

UnitStatus = Literal["not_started", "in_progress", "completed"]

# 掌握度 level 1..5 对应的能力层级；与 mastery.MASTERY_LABELS 语义一致。
MASTERY_DIMENSIONS = ("概念理解", "思路跟随", "独立作答", "熟练应用", "讲解输出")


class UnitProgress(BaseModel):
    unit_id: str
    title: str
    status: UnitStatus
    last_activity_at: str | None = None


class CourseProgress(BaseModel):
    course_id: str
    title: str
    percent: int
    completed_units: int
    total_units: int
    last_activity_at: str | None = None
    units: list[UnitProgress]


class MasteryScore(BaseModel):
    label: str
    score: int


class RecentActivity(BaseModel):
    title: str
    detail: str
    when: str


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _unit_status(level: int | None) -> UnitStatus:
    if level is None:
        return "not_started"
    if level >= 3:
        return "completed"
    return "in_progress"


def _flatten_units(nodes: list) -> list[tuple[str, str]]:
    """把课程大纲树展平成单元列表：优先取 L2 子节点，没有子节点就用 L1 节点。"""
    units: list[tuple[str, str]] = []
    for node in nodes:
        children = getattr(node, "children", None)
        if children:
            for child in children:
                units.append((str(child.id), child.title))
        else:
            units.append((str(node.id), node.title))
    return units


def _mastery_by_node(db: Session, user_id: int) -> dict[int, AgentMastery]:
    rows = db.exec(select(AgentMastery).where(AgentMastery.user_id == user_id)).all()
    return {row.node_id: row for row in rows}


def _approved_node_ids(db: Session, user_id: int, course_id: int | None = None) -> set[int]:
    """当前用户可读课程中已确认节点的 id；全局与单课程评估口径共用这一规则。

    可读课程 = 已发布课程 + 用户自己的草稿；节点只看 APPROVED，避免掌握度统计
    混入无权访问课程、未审核节点或已删除课程遗留的孤儿记录。
    """
    statement = select(Course).where(
        or_(
            Course.status == CourseStatus.PUBLISHED.value,
            Course.owner_id == user_id,
        )
    )
    if course_id is not None:
        course, _ = course_service.get_readable_course(
            db, course_id, user_id, include_drafts=True
        )
        statement = statement.where(Course.id == course.id)
    course_ids = [row.id for row in db.exec(statement).all()]
    if not course_ids:
        return set()
    return set(
        db.exec(
            select(KnowledgeNode.id).where(
                KnowledgeNode.course_id.in_(course_ids),
                KnowledgeNode.review_status == ReviewStatus.APPROVED.value,
            )
        ).all()
    )


def _session_activity(db: Session, user_id: int) -> dict[str, datetime]:
    """按课程 id 汇总该用户会话的最近更新时间（没有评估记录时也能反映真实活动）。"""
    rows = db.exec(select(AgentSession).where(AgentSession.user_id == user_id)).all()
    latest: dict[str, datetime] = {}
    for row in rows:
        if not row.course_id:
            continue
        current = latest.get(row.course_id)
        if current is None or row.updated_at > current:
            latest[row.course_id] = row.updated_at
    return latest


def _build_course_progress(
    db: Session,
    course,
    user_id: int,
    mastery_rows: dict[int, AgentMastery],
    session_activity: dict[str, datetime],
    include_drafts: bool = False,
) -> CourseProgress:
    outline = course_service.outline(db, course.id, user_id, include_drafts=include_drafts)
    units: list[UnitProgress] = []
    timestamps: list[datetime] = []

    for unit_id, title in _flatten_units(outline):
        row = mastery_rows.get(int(unit_id)) if unit_id.isdigit() else None
        units.append(
            UnitProgress(
                unit_id=unit_id,
                title=title,
                status=_unit_status(row.level if row else None),
                last_activity_at=_iso(row.updated_at if row else None),
            )
        )
        if row is not None:
            timestamps.append(row.updated_at)

    activity = session_activity.get(str(course.id))
    if activity is not None:
        timestamps.append(activity)

    total = len(units)
    completed = sum(1 for unit in units if unit.status == "completed")
    percent = round(completed * 100 / total) if total else 0
    last = max(timestamps) if timestamps else None
    return CourseProgress(
        course_id=str(course.id),
        title=course.title,
        percent=percent,
        completed_units=completed,
        total_units=total,
        last_activity_at=_iso(last),
        units=units,
    )


def _relative_time(value: datetime) -> str:
    """把 UTC 时间格式化成页面能直接展示的中文相对时间。"""
    local = value.astimezone() if value.tzinfo else value.replace(tzinfo=UTC).astimezone()
    now = datetime.now().astimezone()
    clock = local.strftime("%H:%M")
    if local.date() == now.date():
        return f"今天 {clock}"
    if local.date() == (now - timedelta(days=1)).date():
        return f"昨天 {clock}"
    return f"{local.month}月{local.day}日 {clock}"


def _recent_activities(db: Session, user_id: int, limit: int = 8) -> list[RecentActivity]:
    runs = db.exec(
        select(AgentRun)
        .where(AgentRun.user_id == user_id, AgentRun.status == "completed")
        .order_by(AgentRun.created_at.desc())  # type: ignore[union-attr]
        .limit(limit)
    ).all()
    if not runs:
        return []

    session_ids = {run.session_id for run in runs}
    sessions = {
        row.id: row
        for row in db.exec(
            select(AgentSession).where(AgentSession.id.in_(session_ids))  # type: ignore[attr-defined]
        ).all()
    }
    messages = db.exec(
        select(AgentMessage)
        .where(AgentMessage.session_id.in_(session_ids))  # type: ignore[attr-defined]
        .order_by(AgentMessage.seq)  # type: ignore[union-attr]
    ).all()
    first_user: dict[str, str] = {}
    for msg in messages:
        if msg.role == "user" and msg.session_id not in first_user:
            first_user[msg.session_id] = " ".join(msg.content.split())

    items: list[RecentActivity] = []
    for run in runs:
        session = sessions.get(run.session_id)
        title = first_user.get(run.session_id) or (session.title if session else "")
        title = (title or "教学对话").strip()[:36]
        try:
            tool_count = len(json.loads(run.tools_json or "[]"))
        except (ValueError, TypeError):
            tool_count = 0
        seconds = run.duration_ms / 1000
        detail = f"工具 {tool_count} 次 · 模型调用 {run.model_calls} 次 · {seconds:.1f}s"
        items.append(
            RecentActivity(title=title, detail=detail, when=_relative_time(run.created_at))
        )
    return items


@router.get("/progress", response_model=list[CourseProgress])
def list_progress(db: SessionDep, user: CurrentUser) -> list[CourseProgress]:
    """当前用户可见的已发布课程进度（学生视角，与 /courses 一致）。"""
    assert user.id is not None
    courses = course_service.list_courses(db, user.id)
    mastery_rows = _mastery_by_node(db, user.id)
    session_activity = _session_activity(db, user.id)
    return [
        _build_course_progress(db, course, user.id, mastery_rows, session_activity)
        for course in courses
    ]


@router.get("/progress/{course_id}", response_model=CourseProgress)
def get_progress(course_id: str, db: SessionDep, user: CurrentUser) -> CourseProgress:
    """单门课程进度；草稿课程仅所有者可见。"""
    assert user.id is not None
    if not course_id.isdigit():
        raise course_service.CourseNotFound()
    course, readable_drafts = course_service.get_readable_course(
        db, int(course_id), user.id, include_drafts=True
    )
    mastery_rows = _mastery_by_node(db, user.id)
    session_activity = _session_activity(db, user.id)
    return _build_course_progress(
        db, course, user.id, mastery_rows, session_activity, include_drafts=readable_drafts
    )


@router.get("/mastery", response_model=list[MasteryScore] | None)
def get_mastery(
    db: SessionDep,
    user: CurrentUser,
    course_id: str | None = None,
) -> list[MasteryScore] | None:
    """按掌握等级分布给出能力维度；可按课程过滤，无评估记录时返回 null。

    两种口径共用 `_approved_node_ids`：全局口径统计当前用户可读课程（已发布 +
    自己草稿）中已确认节点上的掌握度；单课程口径再把范围收窄到该课程。
    不传 course_id 时不会把所有历史记录一股脑混算，也不会被无权课程的节点污染。
    """
    assert user.id is not None
    if course_id is not None and not course_id.isdigit():
        raise course_service.CourseNotFound()
    node_ids = _approved_node_ids(
        db, user.id, int(course_id) if course_id is not None else None
    )
    rows = [row for row in _mastery_by_node(db, user.id).values() if row.node_id in node_ids]
    if not rows:
        return None
    total = len(rows)
    return [
        MasteryScore(
            label=label,
            score=round(sum(1 for row in rows if row.level >= threshold) * 100 / total),
        )
        for label, threshold in zip(MASTERY_DIMENSIONS, range(1, 6), strict=True)
    ]


@router.get("/activity", response_model=list[RecentActivity])
def list_activity(db: SessionDep, user: CurrentUser) -> list[RecentActivity]:
    """最近的教学运行留痕：问题摘要 + 工具与模型调用统计。"""
    assert user.id is not None
    return _recent_activities(db, user.id)


@router.get("/diagnosis/{node_id}", response_model=PracticeDiagnosis)
def get_diagnosis(node_id: int, db: SessionDep, user: CurrentUser) -> PracticeDiagnosis:
    """单知识点的错因轨迹、提示层级、先修薄弱点与待答校准题。"""
    assert user.id is not None
    return practice.get_diagnosis(db, user.id, node_id)
