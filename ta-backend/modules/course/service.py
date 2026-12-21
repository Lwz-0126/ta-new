"""课程模块的业务逻辑：课程、知识树、资料绑定、渐进式披露。

两个关键实现点：
1. 拼树时一次查出全量节点、在内存组装，避免逐层递归查库（N+1）；
2. 「后继」不单独存一列，而是从全量节点的 `prerequisites` 反查得到，改先修只改一处。

依赖方向：课程 -> 资源（单向）。资源模块只在删除前反向调用一次本模块的
`count_resource_usages`，那里用函数内 import，不会成环。
"""

from collections.abc import Iterable

from sqlalchemy import delete, or_
from sqlmodel import Session, select

from core.errors import ServiceError
from modules.course import generator, markdown
from modules.course.models import (
    Course,
    CourseResource,
    CourseStatus,
    KnowledgeNode,
    NodeResource,
    ReviewStatus,
)
from modules.course.schemas import (
    CourseCreate,
    CourseDetail,
    CourseSummary,
    CourseTreeNode,
    NodeCreate,
    NodeDetail,
    NodeSummary,
    NodeUpdate,
    ResourceRef,
    UnitDetail,
)
from modules.resource import service as resource_service
from modules.resource.models import ResourceType

# 防止脏数据把递归拖死（自引用成环时也能安全退出）。
MAX_TREE_DEPTH = 8


# ── 业务错误：各模块原地定义，全局处理器默认映射为 400 ──────────────────
class CourseNotFound(ServiceError):
    code = "COURSE_NOT_FOUND"
    default_detail = "课程不存在或无权访问"


class KnowledgeNodeNotFound(ServiceError):
    code = "KNOWLEDGE_NODE_NOT_FOUND"
    default_detail = "知识点不存在"


class InvalidParentNode(ServiceError):
    code = "INVALID_PARENT_NODE"
    default_detail = "父节点不属于这门课程"


class CourseNotReady(ServiceError):
    code = "COURSE_NOT_READY"
    default_detail = "还有知识未确认，确认完再发布"


class CourseNotEmpty(ServiceError):
    code = "COURSE_NOT_EMPTY"
    default_detail = "课程已有知识树，先清空再生成"


class ResourceNotReady(ServiceError):
    code = "RESOURCE_NOT_READY"
    default_detail = "资料还没有解析完成，稍后再试"


# ── 小工具 ────────────────────────────────────────────────────────────
def to_id(value: str | None) -> int | None:
    """接口里的 id 是字符串，数据库里是 int；空串一律当 None。"""
    return int(value) if value else None


def parse_id_list(value: str) -> list[int]:
    """把 `"3,4，5"` 解析成 `[3, 4, 5]`：兼容中英文逗号，忽略非法片段。"""
    ids: list[int] = []
    for piece in (value or "").replace("，", ",").split(","):
        piece = piece.strip()
        if piece.isdigit():
            ids.append(int(piece))
    return ids


def _children_map(nodes: Iterable[KnowledgeNode]) -> dict[int | None, list[KnowledgeNode]]:
    """按 parent_id 分组（复用 markdown._group，避免两份实现漂移）。"""
    return markdown._group(nodes)


# ── 课程 ──────────────────────────────────────────────────────────────
def create_course(session: Session, owner_id: int, data: CourseCreate) -> Course:
    course = Course(
        owner_id=owner_id,
        title=data.title.strip(),
        description=data.description,
        status=data.status.value,
    )
    session.add(course)
    session.commit()
    session.refresh(course)
    return course


def get_owned_course(session: Session, course_id: int, owner_id: int) -> Course:
    course = session.get(Course, course_id)
    if course is None or course.owner_id != owner_id:
        raise CourseNotFound()
    return course


def list_courses(
    session: Session,
    owner_id: int,
    q: str = "",
    offset: int = 0,
    limit: int | None = None,
) -> list[Course]:
    """列出我的课程（新到旧）；`q` 按标题/简介过滤，可传 offset/limit 分页。"""
    statement = select(Course).where(Course.owner_id == owner_id)
    keyword = q.strip()
    if keyword:
        statement = statement.where(
            or_(Course.title.contains(keyword), Course.description.contains(keyword))
        )
    statement = statement.order_by(Course.created_at.desc())
    if offset:
        statement = statement.offset(offset)
    if limit is not None:
        statement = statement.limit(limit)
    return list(session.exec(statement).all())


def list_nodes(session: Session, course_id: int) -> list[KnowledgeNode]:
    statement = (
        select(KnowledgeNode)
        .where(KnowledgeNode.course_id == course_id)
        .order_by(KnowledgeNode.order_index, KnowledgeNode.id)
    )
    return list(session.exec(statement).all())


def count_units(nodes: list[KnowledgeNode]) -> int:
    """叶子节点数 = 知识单元数（前端显示「N 个知识单元」）。"""
    parents = {node.parent_id for node in nodes if node.parent_id is not None}
    return sum(1 for node in nodes if node.id not in parents)


def course_summary(session: Session, course: Course) -> CourseSummary:
    nodes = list_nodes(session, course.id or 0)
    return CourseSummary(
        id=str(course.id),
        title=course.title,
        description=course.description,
        status=CourseStatus(course.status),
        unit_count=count_units(nodes),
        # 真实进度来自 learner 模块；MVP 恒为 0，页面照样渲染。
        progress=0,
        generation_error=course.generation_error,
    )


def course_detail(session: Session, course: Course) -> CourseDetail:
    nodes = list_nodes(session, course.id or 0)
    return CourseDetail(
        id=str(course.id),
        title=course.title,
        description=course.description,
        status=CourseStatus(course.status),
        tree=build_tree(nodes),
        generation_error=course.generation_error,
    )


def build_tree(nodes: list[KnowledgeNode]) -> list[CourseTreeNode]:
    """一次查全量、内存递归组装。kind 由深度和是否有子节点推导，不用单独存列。"""
    grouped = _children_map(nodes)

    def walk(parent_id: int | None, depth: int) -> list[CourseTreeNode]:
        if depth >= MAX_TREE_DEPTH:
            return []
        result: list[CourseTreeNode] = []
        for node in grouped.get(parent_id, []):
            children = walk(node.id, depth + 1)
            # 没有子节点 = 知识单元；有子节点时按深度叫章或节。
            kind = "unit" if not children else ("chapter" if depth == 0 else "section")
            result.append(
                CourseTreeNode(
                    id=str(node.id),
                    title=node.title,
                    kind=kind,  # type: ignore[arg-type]
                    children=children,
                )
            )
        return result

    return walk(None, 0)


# ── 知识点 ────────────────────────────────────────────────────────────
def _node_summary(
    node: KnowledgeNode, children: list[NodeSummary] | None = None
) -> NodeSummary:
    return NodeSummary(
        id=str(node.id),
        parent_id=str(node.parent_id) if node.parent_id else None,
        order_index=node.order_index,
        title=node.title,
        summary=node.summary,
        difficulty=node.difficulty,
        review_status=ReviewStatus(node.review_status),
        source_resource_id=str(node.source_resource_id)
        if node.source_resource_id
        else None,
        children=children or [],
    )


def node_detail(node: KnowledgeNode) -> NodeDetail:
    return NodeDetail(
        **_node_summary(node).model_dump(),
        content_md=node.content_md,
        prerequisites=node.prerequisites,
    )


def get_node(session: Session, course_id: int, node_id: int) -> KnowledgeNode:
    node = session.get(KnowledgeNode, node_id)
    if node is None or node.course_id != course_id:
        raise KnowledgeNodeNotFound()
    return node


def create_node(
    session: Session, course_id: int, owner_id: int, data: NodeCreate
) -> KnowledgeNode:
    get_owned_course(session, course_id, owner_id)

    parent_id = to_id(data.parent_id)
    if parent_id is not None:
        parent = session.get(KnowledgeNode, parent_id)
        if parent is None or parent.course_id != course_id:
            raise InvalidParentNode()

    source_id = to_id(data.source_resource_id)
    if source_id is not None:
        resource_service.get_owned_resource(session, source_id, owner_id)

    node = KnowledgeNode(
        course_id=course_id,
        parent_id=parent_id,
        order_index=data.order_index,
        title=data.title.strip(),
        summary=data.summary,
        content_md=data.content_md,
        prerequisites=data.prerequisites.strip(),
        difficulty=data.difficulty,
        source_resource_id=source_id,
        review_status=ReviewStatus.DRAFT.value,
    )
    session.add(node)
    session.commit()
    session.refresh(node)
    return node


def set_review(
    session: Session,
    course_id: int,
    node_id: int,
    owner_id: int,
    review_status: ReviewStatus,
) -> KnowledgeNode:
    get_owned_course(session, course_id, owner_id)
    node = get_node(session, course_id, node_id)
    node.review_status = review_status.value
    session.add(node)
    session.commit()
    session.refresh(node)
    return node


def update_node(
    session: Session,
    course_id: int,
    node_id: int,
    owner_id: int,
    data: NodeUpdate,
) -> KnowledgeNode:
    """审阅时修正节点内容：只更新请求里给出的字段。"""
    get_owned_course(session, course_id, owner_id)
    node = get_node(session, course_id, node_id)

    if data.title is not None:
        node.title = data.title.strip()
    if data.summary is not None:
        node.summary = data.summary
    if data.content_md is not None:
        node.content_md = data.content_md
    if data.difficulty is not None:
        node.difficulty = data.difficulty
    if data.prerequisites is not None:
        node.prerequisites = data.prerequisites.strip()
    if data.order_index is not None:
        node.order_index = data.order_index
    if data.source_resource_id is not None:
        source_id = to_id(data.source_resource_id)
        if source_id is not None:
            resource_service.get_owned_resource(session, source_id, owner_id)
        node.source_resource_id = source_id

    session.add(node)
    session.commit()
    session.refresh(node)
    return node


def publish_course(session: Session, course_id: int, owner_id: int) -> Course:
    """发布课程：必须所有节点都已确认，否则拒绝并说明还差几条。"""
    course = get_owned_course(session, course_id, owner_id)
    nodes = list_nodes(session, course_id)
    pending = [node for node in nodes if node.review_status != ReviewStatus.APPROVED.value]
    if pending:
        raise CourseNotReady(f"还有 {len(pending)} 条知识未确认，确认完再发布")

    course.status = CourseStatus.PUBLISHED.value
    session.add(course)
    session.commit()
    session.refresh(course)
    return course


async def generate_from_resource(
    session: Session, course_id: int, owner_id: int, resource_id: str
) -> Course:
    """用一份已解析资料让模型草拟知识树（全部 draft，人工逐条确认后才可发布）。"""
    course = get_owned_course(session, course_id, owner_id)
    if list_nodes(session, course_id):
        raise CourseNotEmpty()

    rid = to_id(resource_id)
    resource = resource_service.get_owned_resource(session, rid or 0, owner_id)
    if resource.status != "ready" or not resource.parsed_markdown.strip():
        raise ResourceNotReady()

    draft = await generator.generate_tree(resource.parsed_markdown, title=resource.title)
    if not draft.chapters:
        raise generator.GenerationFailed("模型没有生成任何章节")

    for chapter_index, chapter_data in enumerate(draft.chapters):
        chapter = KnowledgeNode(
            course_id=course_id,
            parent_id=None,
            order_index=chapter_index,
            title=chapter_data.title.strip() or "未命名章节",
            summary=chapter_data.summary.strip(),
            difficulty=2,
            source_resource_id=resource.id,
            review_status=ReviewStatus.DRAFT.value,
        )
        session.add(chapter)
        session.flush()

        for unit_index, unit_data in enumerate(chapter_data.units):
            session.add(
                KnowledgeNode(
                    course_id=course_id,
                    parent_id=chapter.id,
                    order_index=unit_index,
                    title=unit_data.title.strip() or "未命名知识点",
                    summary=unit_data.summary.strip(),
                    content_md=unit_data.content_md,
                    difficulty=2,
                    source_resource_id=resource.id,
                    review_status=ReviewStatus.DRAFT.value,
                )
            )

    course.generation_error = None
    session.commit()
    session.refresh(course)
    return course


async def generate_course_from_resource(
    session: Session, owner_id: int, resource_id: str
) -> Course:
    """一步生成：为资料新建一门草稿课程并生成知识树；失败时不留空课程。"""
    rid = to_id(resource_id)
    resource = resource_service.get_owned_resource(session, rid or 0, owner_id)
    if resource.status != "ready" or not resource.parsed_markdown.strip():
        raise ResourceNotReady()

    course = create_course(
        session,
        owner_id,
        CourseCreate(
            title=(resource.title or resource.filename or "未命名课程")[:100],
            description="由资料自动生成的知识库草稿",
        ),
    )
    course_id = course.id or 0
    try:
        await generate_from_resource(session, course_id, owner_id, str(resource.id))
    except Exception:
        session.rollback()
        delete_course(session, course_id, owner_id)
        raise
    return get_owned_course(session, course_id, owner_id)


def set_prerequisites(
    session: Session, course_id: int, node_id: int, ids: list[int]
) -> KnowledgeNode:
    """供 seed（以及后续编辑器）写先修关系：内部统一存成 "3,4"。"""
    node = get_node(session, course_id, node_id)
    node.prerequisites = ",".join(str(item) for item in ids)
    session.add(node)
    session.commit()
    session.refresh(node)
    return node


def outline(session: Session, course_id: int, owner_id: int) -> list[NodeSummary]:
    """L1/L2 大纲树：只有 id、标题、摘要、难度、审阅状态。"""
    get_owned_course(session, course_id, owner_id)
    grouped = _children_map(list_nodes(session, course_id))

    def walk(parent_id: int | None) -> list[NodeSummary]:
        return [
            _node_summary(node, walk(node.id)) for node in grouped.get(parent_id, [])
        ]

    return walk(None)


# ── 单元详情（含先修 / 后继 / 引用资料） ───────────────────────────────
def _resource_ref(resource, locator: str) -> ResourceRef:
    return ResourceRef(
        resource_id=str(resource.id),
        title=resource.title,
        type=ResourceType(resource.type),
        locator=locator or None,
    )


def node_resources(session: Session, node: KnowledgeNode) -> list[ResourceRef]:
    """某个知识点引用的资料：先取显式绑定（带定位），再补 `source_resource_id`。"""
    refs: list[ResourceRef] = []
    seen: set[int] = set()

    links = session.exec(
        select(NodeResource).where(NodeResource.node_id == node.id)
    ).all()
    for link in links:
        resource = resource_service.get(session, link.resource_id)
        if resource is None or resource.id in seen:
            continue
        seen.add(resource.id)  # type: ignore[arg-type]
        refs.append(_resource_ref(resource, link.locator))

    if node.source_resource_id and node.source_resource_id not in seen:
        resource = resource_service.get(session, node.source_resource_id)
        if resource is not None:
            refs.append(_resource_ref(resource, ""))

    return refs


def unit_detail(
    session: Session, course_id: int, node_id: int, owner_id: int
) -> UnitDetail:
    get_owned_course(session, course_id, owner_id)
    node = get_node(session, course_id, node_id)
    nodes = list_nodes(session, course_id)

    prerequisites = parse_id_list(node.prerequisites)
    # 后继由全量节点反查：谁的先修里有我，谁就是我的后继。
    successors = [
        str(other.id)
        for other in nodes
        if node.id in parse_id_list(other.prerequisites)
    ]

    return UnitDetail(
        id=str(node.id),
        title=node.title,
        content_md=node.content_md,
        prerequisites=[str(item) for item in prerequisites],
        successors=successors,
        resources=node_resources(session, node),
    )


# ── 资料绑定 ──────────────────────────────────────────────────────────
def bind_course_resource(
    session: Session, course_id: int, resource_id: int, owner_id: int
) -> None:
    get_owned_course(session, course_id, owner_id)
    resource_service.get_owned_resource(session, resource_id, owner_id)
    if session.get(CourseResource, (course_id, resource_id)) is None:
        session.add(CourseResource(course_id=course_id, resource_id=resource_id))
        session.commit()


def bind_node_resource(
    session: Session,
    course_id: int,
    node_id: int,
    resource_id: int,
    owner_id: int,
    locator: str = "",
) -> None:
    get_owned_course(session, course_id, owner_id)
    node = get_node(session, course_id, node_id)
    resource_service.get_owned_resource(session, resource_id, owner_id)

    link = session.get(NodeResource, (node.id, resource_id))
    if link is None:
        session.add(
            NodeResource(node_id=node.id, resource_id=resource_id, locator=locator.strip())
        )
    else:
        link.locator = locator.strip()
        session.add(link)
    session.commit()


def _subtree_ids(nodes: list[KnowledgeNode], root_id: int) -> set[int]:
    """root_id 以及它全部后代节点的 id。"""
    wanted = {root_id}
    changed = True
    while changed:
        changed = False
        for node in nodes:
            if node.id is not None and node.parent_id in wanted and node.id not in wanted:
                wanted.add(node.id)
                changed = True
    return wanted


def _prune_prerequisites(
    session: Session, nodes: list[KnowledgeNode], removed: set[int]
) -> None:
    """把被删除节点的 id 从其它节点的先修字符串里摘掉，避免留下悬空 id。"""
    for node in nodes:
        if node.id in removed or not node.prerequisites:
            continue
        current = parse_id_list(node.prerequisites)
        kept = [item for item in current if item not in removed]
        if len(kept) == len(current):
            continue
        node.prerequisites = ",".join(str(item) for item in kept)
        session.add(node)


def delete_node(session: Session, course_id: int, node_id: int, owner_id: int) -> None:
    """删除一个节点及其整棵子树，同时清理资料引用和别人的先修字符串。"""
    get_owned_course(session, course_id, owner_id)
    get_node(session, course_id, node_id)

    nodes = list_nodes(session, course_id)
    removed = _subtree_ids(nodes, node_id)

    session.execute(delete(NodeResource).where(NodeResource.node_id.in_(list(removed))))
    _prune_prerequisites(session, nodes, removed)

    # 批量 DELETE 一次删整棵子树：模型没有定义 relationship，逐条 session.delete
    # 无法保证「先删子节点再删父节点」，在开启外键时会违反自引用约束。
    session.execute(delete(KnowledgeNode).where(KnowledgeNode.id.in_(list(removed))))
    session.commit()


def delete_course(session: Session, course_id: int, owner_id: int) -> None:
    """删除整门课：节点 + 知识点引用 + 课程绑定。"""
    course = get_owned_course(session, course_id, owner_id)
    nodes = list_nodes(session, course_id)

    ids = [node.id for node in nodes if node.id is not None]
    if ids:
        session.execute(delete(NodeResource).where(NodeResource.node_id.in_(ids)))
    session.execute(delete(CourseResource).where(CourseResource.course_id == course_id))
    # 先删节点、再删课程：外键开启时顺序必须是这个。
    session.execute(delete(KnowledgeNode).where(KnowledgeNode.course_id == course_id))
    session.delete(course)
    session.commit()


def unbind_course_resource(
    session: Session, course_id: int, resource_id: int, owner_id: int
) -> None:
    """解除课程级绑定（没有绑定也当成功，接口幂等）。"""
    get_owned_course(session, course_id, owner_id)
    link = session.get(CourseResource, (course_id, resource_id))
    if link is not None:
        session.delete(link)
        session.commit()


def unbind_node_resource(
    session: Session,
    course_id: int,
    node_id: int,
    resource_id: int,
    owner_id: int,
) -> None:
    """解除知识点对某份资料的引用（没有也当成功）。"""
    get_owned_course(session, course_id, owner_id)
    get_node(session, course_id, node_id)
    link = session.get(NodeResource, (node_id, resource_id))
    if link is not None:
        session.delete(link)
        session.commit()


def count_resource_usages(session: Session, resource_id: int) -> int:
    """有多少处（课程绑定 / 知识点引用）指向这份资料。资源模块删除前会调它。"""
    node_links = session.exec(
        select(NodeResource).where(NodeResource.resource_id == resource_id)
    ).all()
    course_links = session.exec(
        select(CourseResource).where(CourseResource.resource_id == resource_id)
    ).all()
    source_nodes = session.exec(
        select(KnowledgeNode).where(KnowledgeNode.source_resource_id == resource_id)
    ).all()
    return len(node_links) + len(course_links) + len(source_nodes)


def course_resources(session: Session, course_id: int, owner_id: int) -> list[ResourceRef]:
    """课程级绑定的资料列表（不带定位）。"""
    get_owned_course(session, course_id, owner_id)
    links = session.exec(
        select(CourseResource).where(CourseResource.course_id == course_id)
    ).all()
    refs: list[ResourceRef] = []
    for link in links:
        resource = resource_service.get(session, link.resource_id)
        if resource is not None:
            refs.append(_resource_ref(resource, ""))
    return refs


# ── 两种文本视图 ──────────────────────────────────────────────────────
def knowledge_markdown(session: Session, course_id: int, owner_id: int) -> str:
    """给人审阅的渐进式披露 Markdown。"""
    course = get_owned_course(session, course_id, owner_id)
    nodes = list_nodes(session, course_id)
    refs_by_node = {
        node.id: node_resources(session, node) for node in nodes if node.id is not None
    }
    resource_count = len(
        {ref.resource_id for refs in refs_by_node.values() for ref in refs}
    )
    return markdown.render_review_markdown(course, nodes, refs_by_node, resource_count)


def agent_outline(session: Session, course_id: int, owner_id: int) -> str:
    """给 Agent 的精简大纲：只给编号、标题、摘要，省 Token。"""
    course = get_owned_course(session, course_id, owner_id)
    return markdown.render_outline_for_agent(course, list_nodes(session, course_id))
