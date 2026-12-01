"""资源模块的 HTTP 层：只做「收参数 -> 调 service -> 返回 Schema」。

路由保持极薄：不写 try/except，业务失败由 service 抛 ServiceError，全局处理器统一转成
`{code, detail}`（默认 400）。
"""

from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, UploadFile

from core.database import SessionDep
from modules.auth.deps import get_current_user
from modules.auth.models import User
from modules.resource import service
from modules.resource.schemas import (
    DeleteResult,
    ResourceContent,
    ResourceDetail,
    ResourceSummary,
)

router = APIRouter(prefix="/resources", tags=["resource"])
CurrentUser = Annotated[User, Depends(get_current_user)]


@router.get("")
def list_resources(session: SessionDep, user: CurrentUser) -> list[ResourceSummary]:
    """当前用户上传过的全部资料（新到旧）。"""
    assert user.id is not None
    return [service.build_summary(item) for item in service.list_owned(session, user.id)]


@router.post("")
async def upload_resource(
    session: SessionDep,
    user: CurrentUser,
    file: UploadFile = File(...),
    title: str = Form(""),
) -> ResourceSummary:
    """上传资料：multipart 字段 `file` 必填，`title` 可选（不填用文件名）。

    MVP 是同步解析：请求返回时状态已经是 `ready` 或 `failed`。
    """
    assert user.id is not None
    data = await file.read()
    resource = service.create_resource(
        session,
        user.id,
        file.filename or "untitled",
        title,
        data,
    )
    return service.build_summary(resource)


@router.get("/{resource_id}")
def read_resource(resource_id: int, session: SessionDep, user: CurrentUser) -> ResourceDetail:
    """资料详情：带解析片段（页码 / 时间轴）与失败原因。"""
    assert user.id is not None
    return service.build_detail(service.get_owned_resource(session, resource_id, user.id))


@router.get("/{resource_id}/content")
def read_content(resource_id: int, session: SessionDep, user: CurrentUser) -> ResourceContent:
    """解析出的完整 Markdown，给 Agent 和调试用。"""
    assert user.id is not None
    return ResourceContent.model_validate(
        service.get_owned_resource(session, resource_id, user.id)
    )


@router.delete("/{resource_id}")
def delete_resource(resource_id: int, session: SessionDep, user: CurrentUser) -> DeleteResult:
    """删除资料（同时删磁盘文件）。仍被课程/知识点引用时拒绝，避免留下悬空引用。"""
    assert user.id is not None
    resource = service.get_owned_resource(session, resource_id, user.id)
    usages = service.count_usages(session, resource_id)
    if usages:
        raise service.ResourceInUse(f"这份资料还被 {usages} 处引用，先解除引用再删除")
    service.delete_resource(session, resource)
    return DeleteResult()
