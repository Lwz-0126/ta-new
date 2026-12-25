"""课程模块的 HTTP 层：收参数 -> 调 service -> 返回 Schema。

接口分两类：
- UI 接口（前端 `ta-webui/src/api/course.ts` 已经在调）：列表 / 详情 / 单元；
- 写与导出接口（讲稿补的）：建课、录节点、审阅、绑定资料、L1 大纲、knowledge.md。

不写 try/except：业务失败由 service 抛 ServiceError，全局处理器统一转 `{code, detail}`。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Query
from fastapi.responses import PlainTextResponse

from core.database import SessionDep
from modules.auth.deps import get_current_user
from modules.auth.models import User
from modules.course import service
from modules.course.schemas import (
    BindResult,
    CourseCreate,
    CourseDetail,
    CoursePublic,
    CourseSummary,
    CourseUpdate,
    DeleteResult,
    NodeCreate,
    NodeDetail,
    NodeGenerateRequest,
    NodeReviewUpdate,
    NodeSummary,
    NodeUpdate,
    ResourceRef,
    ReviewAllResult,
    UnitDetail,
)

router = APIRouter(prefix="/courses", tags=["course"])
CurrentUser = Annotated[User, Depends(get_current_user)]


@router.get("")
def list_courses(
    session: SessionDep,
    user: CurrentUser,
    q: str = Query("", description="按标题/简介过滤"),
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
    include_drafts: bool = Query(
        False, description="管理端为 true 时包含草稿/未发布课程；默认只返回已发布课程"
    ),
) -> list[CourseSummary]:
    """当前用户的课程列表（含单元数与进度），支持关键词过滤与分页。"""
    assert user.id is not None
    return [
        service.course_summary(session, course, include_drafts=include_drafts)
        for course in service.list_courses(
            session,
            user.id,
            q=q,
            offset=offset,
            limit=limit,
            include_drafts=include_drafts,
        )
    ]


@router.post("")
def create_course(body: CourseCreate, session: SessionDep, user: CurrentUser) -> CoursePublic:
    """建课。无论传什么 status 一律建成草稿，必须人工审阅后才可发布。"""
    assert user.id is not None
    return CoursePublic.model_validate(service.create_course(session, user.id, body))


@router.get("/{course_id}")
def read_course(
    course_id: int,
    session: SessionDep,
    user: CurrentUser,
    include_drafts: bool = Query(False, description="管理端为 true 时显示未确认内容"),
) -> CourseDetail:
    """课程详情：标题、简介、状态和整棵知识树（章 -> 单元）。"""
    assert user.id is not None
    course = service.get_owned_course(session, course_id, user.id)
    return service.course_detail(session, course, include_drafts=include_drafts)


@router.patch("/{course_id}")
def update_course(
    course_id: int,
    body: CourseUpdate,
    session: SessionDep,
    user: CurrentUser,
) -> CoursePublic:
    """修改课程标题 / 简介；已发布的课程要先撤回发布。"""
    assert user.id is not None
    course = service.update_course(session, course_id, user.id, body)
    return CoursePublic.model_validate(course)


@router.post("/{course_id}/unpublish")
def unpublish_course(course_id: int, session: SessionDep, user: CurrentUser) -> CoursePublic:
    """撤回发布：课程回到草稿，之后可以继续修改。"""
    assert user.id is not None
    return CoursePublic.model_validate(service.unpublish_course(session, course_id, user.id))


@router.get("/{course_id}/outline")
def read_outline(
    course_id: int,
    session: SessionDep,
    user: CurrentUser,
    include_drafts: bool = Query(False),
) -> list[NodeSummary]:
    """L1/L2 大纲树，不含正文：给 Agent 定位用，也不怕一门课几百个知识点。"""
    assert user.id is not None
    return service.outline(session, course_id, user.id, include_drafts=include_drafts)


@router.get("/{course_id}/knowledge.md", response_class=PlainTextResponse)
def export_knowledge_md(
    course_id: int,
    session: SessionDep,
    user: CurrentUser,
    include_drafts: bool = Query(False),
) -> PlainTextResponse:
    """渐进式披露的审阅视图：总览表 + 章节 + `<details>` 折叠正文。"""
    assert user.id is not None
    content = service.knowledge_markdown(
        session, course_id, user.id, include_drafts=include_drafts
    )
    return PlainTextResponse(content, media_type="text/markdown; charset=utf-8")


@router.get("/{course_id}/units/{unit_id}")
def read_unit(
    course_id: int,
    unit_id: int,
    session: SessionDep,
    user: CurrentUser,
    include_drafts: bool = Query(False),
) -> UnitDetail:
    """单元详情：正文 + 先修 / 后继 + 引用资料（含页码或时间轴）。"""
    assert user.id is not None
    return service.unit_detail(
        session, course_id, unit_id, user.id, include_drafts=include_drafts
    )


@router.post("/{course_id}/nodes")
def add_node(
    course_id: int, body: NodeCreate, session: SessionDep, user: CurrentUser
) -> NodeDetail:
    """新增章或知识点。`parent_id` 为空就是顶层章节。"""
    assert user.id is not None
    node = service.create_node(session, course_id, user.id, body)
    return service.node_detail(node)


@router.patch("/{course_id}/nodes/{node_id}/review")
def review_node(
    course_id: int,
    node_id: int,
    body: NodeReviewUpdate,
    session: SessionDep,
    user: CurrentUser,
) -> NodeDetail:
    """把知识点标成 approved（或撤回 draft）。这是「告别 AI Slop」的人工闸门。"""
    assert user.id is not None
    node = service.set_review(session, course_id, node_id, user.id, body.review_status)
    return service.node_detail(node)


@router.post("/{course_id}/review-all")
def review_all_nodes(
    course_id: int, session: SessionDep, user: CurrentUser
) -> ReviewAllResult:
    """一键确认全部叶子知识点（章节分组不参与人工确认）。"""
    assert user.id is not None
    return ReviewAllResult(
        approved=service.approve_all_nodes(session, course_id, user.id)
    )


@router.get("/{course_id}/resources")
def read_course_resources(
    course_id: int,
    session: SessionDep,
    user: CurrentUser,
    include_drafts: bool = Query(False),
) -> list[ResourceRef]:
    """课程级绑定的资料列表（不带定位）。"""
    assert user.id is not None
    return service.course_resources(
        session, course_id, user.id, include_drafts=include_drafts
    )


@router.post("/{course_id}/resources/{resource_id}")
def bind_course_resource(
    course_id: int, resource_id: int, session: SessionDep, user: CurrentUser
) -> BindResult:
    """把一份资料绑定到课程（课程级）。"""
    assert user.id is not None
    service.bind_course_resource(session, course_id, resource_id, user.id)
    return BindResult()


@router.post("/{course_id}/nodes/{node_id}/resources/{resource_id}")
def bind_node_resource(
    course_id: int,
    node_id: int,
    resource_id: int,
    session: SessionDep,
    user: CurrentUser,
    locator: str = Query("", description='定位，如 "第 12–18 页" 或 "00:03:20–00:06:10"'),
) -> BindResult:
    """把资料引用到具体知识点，并记录定位（页码 / 时间轴）。"""
    assert user.id is not None
    service.bind_node_resource(session, course_id, node_id, resource_id, user.id, locator)
    return BindResult()


@router.patch("/{course_id}/nodes/{node_id}")
def update_node(
    course_id: int,
    node_id: int,
    body: NodeUpdate,
    session: SessionDep,
    user: CurrentUser,
) -> NodeDetail:
    """审阅时修正节点内容：只更新请求里给出的字段。"""
    assert user.id is not None
    node = service.update_node(session, course_id, node_id, user.id, body)
    return service.node_detail(node)


@router.post("/{course_id}/generate")
async def generate_course_nodes(
    course_id: int,
    body: NodeGenerateRequest,
    session: SessionDep,
    user: CurrentUser,
) -> CourseDetail:
    """用一份已解析资料让模型草拟知识树（全部 draft，需逐条确认）。

    需要课程当前没有任何节点（避免重复生成覆盖人工编辑）；模型调用可能需要几十秒。
    """
    assert user.id is not None
    course = await service.generate_from_resource(session, course_id, user.id, body.resource_id)
    return service.course_detail(session, course, include_drafts=True)


@router.post("/{course_id}/publish")
def publish_course(
    course_id: int, session: SessionDep, user: CurrentUser
) -> CoursePublic:
    """发布课程：所有知识点都已确认才允许，否则返回 COURSE_NOT_READY。"""
    assert user.id is not None
    return CoursePublic.model_validate(service.publish_course(session, course_id, user.id))


@router.delete("/{course_id}/nodes/{node_id}/resources/{resource_id}")
def unbind_node_resource(
    course_id: int,
    node_id: int,
    resource_id: int,
    session: SessionDep,
    user: CurrentUser,
) -> DeleteResult:
    """解除知识点对某份资料的引用（幂等）。"""
    assert user.id is not None
    service.unbind_node_resource(session, course_id, node_id, resource_id, user.id)
    return DeleteResult()


@router.delete("/{course_id}/resources/{resource_id}")
def unbind_course_resource(
    course_id: int, resource_id: int, session: SessionDep, user: CurrentUser
) -> DeleteResult:
    """解除课程级资料绑定（幂等）。"""
    assert user.id is not None
    service.unbind_course_resource(session, course_id, resource_id, user.id)
    return DeleteResult()


@router.delete("/{course_id}/nodes/{node_id}")
def delete_node(
    course_id: int, node_id: int, session: SessionDep, user: CurrentUser
) -> DeleteResult:
    """删除知识点及其整棵子树，并清理引用、别人的先修字符串。"""
    assert user.id is not None
    service.delete_node(session, course_id, node_id, user.id)
    return DeleteResult()


@router.delete("/{course_id}")
def delete_course(course_id: int, session: SessionDep, user: CurrentUser) -> DeleteResult:
    """删除整门课（节点、引用、课程绑定一起清掉）。"""
    assert user.id is not None
    service.delete_course(session, course_id, user.id)
    return DeleteResult()


@router.post("/from-resource/{resource_id}")
async def generate_course_from_resource(
    resource_id: int, session: SessionDep, user: CurrentUser
) -> CourseDetail:
    """一步生成：新建一门草稿课程，并让模型按资料草拟知识树（全部待确认）。

    失败时不留空课程；模型调用可能几十秒。
    """
    assert user.id is not None
    course = await service.generate_course_from_resource(session, user.id, str(resource_id))
    return service.course_detail(session, course, include_drafts=True)
