"""Agent 与 course/resource 模块的只读桥接层。

为什么需要这一层：
- Agent 的会话/上下文里 course_id、unit_id 是**字符串**（前端契约，demo 模式用
  `dsa`/`array-list` 这类非数字 id，真实课程用 `"12"` 这类纯数字 id）；
- course/resource 模块的主键是 **int**，且 service 都要求传 db session 并校验 owner。
- 工具函数只拿到 AgentContext（没有 request 级 session），所以这里统一提供独立
  session 的上下文管理器，并把 id 安全转换、归属校验收敛到一处。

设计原则：任何一步失败都返回 None / 空结果，由调用方转成“资料暂时不可用”的
可读文本，绝不把内部异常抛给模型或用户。可读范围与课程模块一致：已发布课程及
其中已确认节点全员可读，草稿、未确认节点和未绑定到已发布课程的私有资料仍隔离。
"""

from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import ColumnElement, or_
from sqlmodel import Session, select

from core.database import enging
from modules.course import service as course_service
from modules.course.models import (
    Course,
    CourseResource,
    CourseStatus,
    KnowledgeNode,
    NodeResource,
    ReviewStatus,
)
from modules.resource.models import Resource


def parse_real_id(value: str | None) -> int | None:
    """把对外字符串 id 转成真实库里的整数主键。

    纯数字字符串（如 "12"）→ int；demo id（"dsa"、"array-list"）或空值 → None。
    这样 demo 模式不会误查真实库，真实模式也不会因为字符串比较取不到数据。
    """
    if value is None:
        return None
    text = value.strip()
    if not text.isdigit():
        return None
    try:
        return int(text)
    except (ValueError, OverflowError):
        return None


def _like_pattern(keyword: str) -> str:
    """把关键词转成 LIKE 模式并转义通配符，防止用户输入的 % _ 变成通配匹配。"""
    escaped = keyword.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


@contextmanager
def read_session() -> Iterator[Session]:
    """给工具/提示词用的独立只读 session；用完即关，不参与请求事务。"""
    with Session(enging) as session:
        yield session


def readable_course(session: Session, course_id: int, user_id: int) -> Course | None:
    """取当前用户可读的已发布课程；草稿 / 不存在时返回 None。

    与 course.service.get_readable_course 的「已发布课程全员可读」保持一致；
    Agent 视角恒为只读学生视角（不传 include_drafts），草稿不进入模型上下文。
    """
    try:
        course, _ = course_service.get_readable_course(
            session, course_id, user_id, include_drafts=False
        )
    except Exception:  # noqa: BLE001 - 桥接层降级：查不到或异常都当无资料
        return None
    if course.status != CourseStatus.PUBLISHED.value:
        return None
    return course


def _readable_resource_condition(user_id: int) -> ColumnElement[bool]:
    """资料可读范围：本人资料 + 绑定到已发布课程/已确认节点的资料。

    课程模块已让已发布课程全员可读，对应的已绑定资料也必须能被学生检索，
    否则 Agent 只能讲知识点正文、无法引用讲义原文；未绑定的他人私有资料仍隔离。
    """
    published_course_resources = (
        select(CourseResource.resource_id)
        .join(Course, CourseResource.course_id == Course.id)
        .where(Course.status == CourseStatus.PUBLISHED.value)
    )
    approved_nodes = (
        select(KnowledgeNode.id, KnowledgeNode.source_resource_id)
        .join(Course, KnowledgeNode.course_id == Course.id)
        .where(
            Course.status == CourseStatus.PUBLISHED.value,
            KnowledgeNode.review_status == ReviewStatus.APPROVED.value,
        )
        .subquery()
    )
    published_node_resources = select(NodeResource.resource_id).where(
        NodeResource.node_id.in_(select(approved_nodes.c.id))
    )
    published_source_resources = select(approved_nodes.c.source_resource_id).where(
        approved_nodes.c.source_resource_id.is_not(None)
    )
    return or_(
        Resource.owner_id == user_id,
        Resource.id.in_(published_course_resources),
        Resource.id.in_(published_node_resources),
        Resource.id.in_(published_source_resources),
    )


def search_nodes(
    session: Session, user_id: int, course_id: str | None, keyword: str, limit: int = 8
) -> list[tuple[str, str]]:
    """在已发布课程的已确认知识点里按关键词检索，返回 (标题, 正文) 列表。

    - course_id 为真实数字 id 时只查该课程，并校验课程已发布；为 demo id / 空时查全部已发布课程；
    - 检索范围是标题 + 正文 + 摘要，命中后截取关键词附近片段，避免撑爆上下文；
    - keyword 为空时返回空列表。
    """
    keyword = keyword.strip().lower()
    if not keyword:
        return []

    real_course = parse_real_id(course_id)
    if real_course is not None and readable_course(session, real_course, user_id) is None:
        return []  # 指定了草稿或不存在的课程：不返回内容

    # 把关键词过滤与 limit 下推到 SQL：只把命中行读进 Python 做片段截取，
    # 避免把全部知识点读进内存再逐条 lower() 比较。
    pattern = _like_pattern(keyword)
    statement = (
        select(KnowledgeNode, Course)
        .join(Course, KnowledgeNode.course_id == Course.id)
        .where(
            Course.status == CourseStatus.PUBLISHED.value,
            KnowledgeNode.review_status == ReviewStatus.APPROVED.value,
            or_(
                KnowledgeNode.title.like(pattern, escape="\\"),
                KnowledgeNode.summary.like(pattern, escape="\\"),
                KnowledgeNode.content_md.like(pattern, escape="\\"),
            ),
        )
    )
    if real_course is not None:
        statement = statement.where(KnowledgeNode.course_id == real_course)
    statement = statement.limit(limit)

    hits: list[tuple[str, str]] = []
    for node, course in session.exec(statement).all():
        title = node.title or ""
        body = node.content_md or ""
        summary = node.summary or ""
        snippet = _around(body or summary, keyword)
        hits.append((f"{course.title} / {title}", snippet))
    return hits


def search_resources(
    session: Session, user_id: int, keyword: str, limit: int = 5
) -> list[tuple[str, str, str]]:
    """在可读的已解析资料正文里检索，返回 (标题, 定位, 片段)。

    可读范围见 _readable_resource_condition；只查 status=ready 的资料，
    文件名由用户可控，只做展示，不参与路径拼接。
    """
    keyword = keyword.strip().lower()
    if not keyword:
        return []

    pattern = _like_pattern(keyword)
    statement = (
        select(Resource)
        .where(
            _readable_resource_condition(user_id),
            Resource.status == "ready",
            Resource.parsed_markdown.like(pattern, escape="\\"),
        )
        .limit(limit)
    )
    hits: list[tuple[str, str, str]] = []
    for resource in session.exec(statement).all():
        markdown = resource.parsed_markdown or ""
        locator, snippet = _first_matching_fragment(markdown, keyword)
        hits.append((resource.title or resource.filename, locator, snippet))
    return hits


def visible_node(session: Session, node_id: int) -> KnowledgeNode | None:
    """取已发布课程里已确认的知识点；草稿 / 未确认 / 不存在返回 None。

    学情评估与校准出题只允许针对学生可见的知识点，防止往任意 id 写入数据。
    """
    return session.exec(
        select(KnowledgeNode)
        .join(Course, KnowledgeNode.course_id == Course.id)
        .where(
            KnowledgeNode.id == node_id,
            Course.status == CourseStatus.PUBLISHED.value,
            KnowledgeNode.review_status == ReviewStatus.APPROVED.value,
        )
    ).first()


def visible_node_title(session: Session, node_id: int) -> str | None:
    """取已发布课程里已确认知识点的标题；草稿 / 未确认 / 不存在返回 None。"""
    node = visible_node(session, node_id)
    return node.title if node is not None else None


def visible_node_content(
    session: Session, node_id: int, limit: int = 1600
) -> str | None:
    """取可见知识点的正文摘要，作为校准出题的依据；正文为空时退回摘要。"""
    node = visible_node(session, node_id)
    if node is None:
        return None
    text = (node.content_md or node.summary or "").strip()
    return text[:limit] if text else None


def prerequisite_nodes(session: Session, node_id: int) -> list[tuple[int, str]]:
    """取该知识点的可见先修节点 (id, title)，供答错后诊断回溯。

    只返回已发布课程且已确认的节点，与课程模块的 unit_detail 可见范围一致。
    """
    node = visible_node(session, node_id)
    if node is None:
        return []
    ids = course_service.parse_id_list(node.prerequisites)
    if not ids:
        return []
    rows = session.exec(
        select(KnowledgeNode)
        .join(Course, KnowledgeNode.course_id == Course.id)
        .where(
            KnowledgeNode.id.in_(ids),  # type: ignore[attr-defined]
            Course.status == CourseStatus.PUBLISHED.value,
            KnowledgeNode.review_status == ReviewStatus.APPROVED.value,
        )
    ).all()
    return [(row.id, row.title) for row in rows if row.id is not None]


def unit_detail_text(
    session: Session, user_id: int, course_id: str | None, unit_id: str | None
) -> str | None:
    """取当前学习单元的正文（含先修/后继），供提示词注入；无数据返回 None。

    内部复用 course.service.unit_detail，确保与课程模块同一套校验与结构。
    """
    real_course = parse_real_id(course_id)
    real_unit = parse_real_id(unit_id)
    if real_course is None or real_unit is None:
        return None
    if readable_course(session, real_course, user_id) is None:
        return None
    try:
        detail = course_service.unit_detail(session, real_course, real_unit, user_id)
    except Exception:  # noqa: BLE001 - 桥接层降级：任何查询失败都当无资料
        return None
    parts = [f"当前学习单元：{detail.title}"]
    if detail.content_md:
        parts.append(detail.content_md)
    if detail.prerequisites:
        parts.append("先修知识点 id：" + "、".join(detail.prerequisites))
    if detail.successors:
        parts.append("后继知识点 id：" + "、".join(detail.successors))
    return "\n".join(parts)


def agent_outline_text(session: Session, user_id: int, course_id: str | None) -> str | None:
    """取给 Agent 的精简课程大纲，复用 course.service.agent_outline。"""
    real_course = parse_real_id(course_id)
    if real_course is None:
        return None
    if readable_course(session, real_course, user_id) is None:
        return None
    try:
        return course_service.agent_outline(session, real_course, user_id)
    except Exception:  # noqa: BLE001 - 桥接层降级：任何查询失败都当无资料
        return None


def learning_path_text(
    session: Session, user_id: int, course_id: str | None, unit_id: str | None
) -> str | None:
    """取某知识点的先修/后继路径（带标题），供模型规划学习顺序。

    复用 course.service.unit_detail 的先修/后继结果，再把 id 解析成标题，
    让模型能直接说出「先学数组与链表，再学二叉搜索树」而不是一串数字。
    """
    real_course = parse_real_id(course_id)
    real_unit = parse_real_id(unit_id)
    if real_course is None or real_unit is None:
        return None
    if readable_course(session, real_course, user_id) is None:
        return None
    try:
        detail = course_service.unit_detail(session, real_course, real_unit, user_id)
        titles = {
            str(node.id): node.title
            for node in session.exec(
                select(KnowledgeNode).where(
                    KnowledgeNode.course_id == real_course,
                    KnowledgeNode.review_status == ReviewStatus.APPROVED.value,
                )
            ).all()
            if node.id is not None
        }
    except Exception:  # noqa: BLE001 - 桥接层降级
        return None

    def fmt(ids: list[str]) -> str:
        return "、".join(titles.get(item, item) for item in ids) or "无"

    return (
        f"知识点：{detail.title}\n"
        f"先修：{fmt(detail.prerequisites)}\n"
        f"后继：{fmt(detail.successors)}"
    )


def resource_fragments(
    session: Session, user_id: int, keyword: str, limit: int = 8
) -> list[tuple[str, str, str]]:
    """按关键词检索已解析资料的切片，返回 (标题, 定位, 片段)。

    与 search_resources 的差别：这里逐 `## ` 切片返回，每个片段带独立定位，
    便于模型精确引用「第几页 / 哪段时间轴」。
    """
    keyword = keyword.strip().lower()
    if not keyword:
        return []

    from modules.resource.parsers import fragmentize

    # SQL 先按正文命中预筛并 limit，避免把所有资料的正文都读进内存再逐条过滤。
    statement = (
        select(Resource)
        .where(
            _readable_resource_condition(user_id),
            Resource.status == "ready",
            Resource.parsed_markdown.like(_like_pattern(keyword), escape="\\"),
        )
        .limit(limit * 2)  # 多取一些：个别资料可能整篇命中但切片不命中，留出余量
    )
    results: list[tuple[str, str, str]] = []
    for resource in session.exec(statement).all():
        markdown = resource.parsed_markdown or ""
        for locator, body in fragmentize(markdown):
            if keyword in body.lower():
                results.append(
                    (resource.title or resource.filename, locator, body[:400].strip())
                )
                break  # 每份资料只返回最相关的一个切片
        if len(results) >= limit:
            break
    return results[:limit]


# ── 片段截取 ──────────────────────────────────────────────────────────
def _around(text: str, keyword: str, radius: int = 140) -> str:
    """截取关键词附近文本，避免把整篇讲义塞进模型上下文。"""
    index = text.lower().find(keyword)
    if index < 0:
        return text[: radius * 2].strip()
    start = max(0, index - radius)
    return text[start : start + radius * 2].strip()


def _first_matching_fragment(markdown: str, keyword: str) -> tuple[str, str]:
    """按 `## ` 切分资料，返回第一个命中关键词的 (定位, 片段)。"""
    from modules.resource.parsers import fragmentize

    locator = ""
    for frag_locator, body in fragmentize(markdown):
        if keyword in body.lower():
            return frag_locator, body[:400].strip()
    return locator, markdown[:400].strip()
