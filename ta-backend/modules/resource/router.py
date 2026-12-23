"""资源模块的 HTTP 层：只做「收参数 -> 调 service -> 返回 Schema」。

路由保持极薄：不写 try/except，业务失败由 service 抛 ServiceError，全局处理器统一转成
`{code, detail}`（默认 400）。
"""

import mimetypes
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Form,
    Path,
    Query,
    UploadFile,
)
from fastapi.responses import FileResponse

from core.database import SessionDep
from modules.auth.deps import get_current_user
from modules.auth.models import User
from modules.resource import service
from modules.resource.models import ParseStatus
from modules.resource.parsers import VIDEO_EXTENSIONS
from modules.resource.schemas import (
    DeleteResult,
    Fragment,
    FragmentUpdate,
    ResourceContent,
    ResourceDetail,
    ResourceSummary,
)

router = APIRouter(prefix="/resources", tags=["resource"])
CurrentUser = Annotated[User, Depends(get_current_user)]


@router.get("")
def list_resources(
    session: SessionDep,
    user: CurrentUser,
    q: str = Query("", description="按标题/文件名/解析正文过滤"),
    offset: int = Query(0, ge=0),
    limit: int = Query(100, ge=1, le=500),
) -> list[ResourceSummary]:
    """当前用户的资料（新到旧），支持关键词过滤与分页。"""
    assert user.id is not None
    return [
        service.build_summary(item)
        for item in service.list_owned(session, user.id, q=q, offset=offset, limit=limit)
    ]


@router.post("")
async def upload_resource(
    background_tasks: BackgroundTasks,
    session: SessionDep,
    user: CurrentUser,
    file: UploadFile = File(...),
    title: str = Form(""),
    generate_kb: bool = Form(False),
) -> ResourceSummary:
    """上传资料：multipart 字段 `file` 必填，`title` 可选（不填用文件名）。

    解析在后台任务里进行：接口立刻返回 `parsing`（视频是 `imported`），
    前端轮询列表/详情看它变成 `ready` 或 `failed`。
    `generate_kb=true` 时，解析完成后自动新建一门草稿课程并生成知识树草稿。
    """
    assert user.id is not None
    data = await file.read()
    resource = service.create_resource(
        session,
        user.id,
        file.filename or "untitled",
        title,
        data,
        parse_now=False,
    )
    if resource.status == ParseStatus.PARSING.value and resource.id is not None:
        # 把当前 Session 的 engine 传进去：生产是全局 engine，测试是临时库
        bind = session.get_bind()
        course_id = (
            service.create_course_for_resource(session, resource, user.id)
            if generate_kb
            else None
        )
        if course_id is not None:
            background_tasks.add_task(
                service.parse_and_generate, resource.id, course_id, user.id, bind
            )
        else:
            background_tasks.add_task(service.parse_resource_by_id, resource.id, bind)
    return service.build_summary(resource)


@router.post("/{resource_id}/reparse")
def reparse_resource(
    resource_id: int,
    background_tasks: BackgroundTasks,
    session: SessionDep,
    user: CurrentUser,
) -> ResourceSummary:
    """重新解析：清掉旧结果后回到 `parsing`，后台重跑（失败重试 / 解析器升级后重跑）。"""
    assert user.id is not None
    resource = service.get_owned_resource(session, resource_id, user.id)
    if resource.file_ext in VIDEO_EXTENSIONS:
        raise service.UnsupportedFileType("视频没有可解析的文字，不能重新解析")
    resource = service.reparse_resource(session, resource)
    if resource.id is not None:
        background_tasks.add_task(
            service.parse_resource_by_id, resource.id, session.get_bind()
        )
    return service.build_summary(resource)


@router.get("/{resource_id}")
def read_resource(resource_id: int, session: SessionDep, user: CurrentUser) -> ResourceDetail:
    """资料详情：带解析片段（页码 / 时间轴）与失败原因。"""
    assert user.id is not None
    return service.build_detail(session, service.get_owned_resource(session, resource_id, user.id))


@router.put("/{resource_id}/file")
async def replace_resource_file(
    resource_id: int,
    background_tasks: BackgroundTasks,
    session: SessionDep,
    user: CurrentUser,
    file: UploadFile = File(...),
) -> ResourceSummary:
    """替换文件：保留资料 id 和课程引用，清空旧解析结果后重新解析。"""
    assert user.id is not None
    resource = service.get_owned_resource(session, resource_id, user.id)
    data = await file.read()
    resource = service.replace_resource_file(
        session, resource, file.filename or "untitled", data
    )
    if resource.status == ParseStatus.PARSING.value and resource.id is not None:
        background_tasks.add_task(
            service.parse_resource_by_id, resource.id, session.get_bind()
        )
    return service.build_summary(resource)


@router.patch("/{resource_id}/fragments/{fragment_id}")
def update_fragment(
    resource_id: int,
    fragment_id: int,
    body: FragmentUpdate,
    session: SessionDep,
    user: CurrentUser,
) -> Fragment:
    """人工修正某个片段（定位 / 文字 / 体裁）。"""
    assert user.id is not None
    row = service.update_fragment(session, resource_id, fragment_id, user.id, body)
    return Fragment(
        id=str(row.id),
        text=row.text,
        locator=row.locator or None,
        genre=row.genre,  # type: ignore[arg-type]
    )


@router.get("/{resource_id}/pages/{page}")
def read_page(
    resource_id: int,
    page: int = Path(ge=1),
    *,
    session: SessionDep,
    user: CurrentUser,
) -> FileResponse:
    """把原始 PDF / PPTX 的第 N 页渲染成 PNG，供知识点旁展示“来源原页”。"""
    assert user.id is not None
    resource = service.get_owned_resource(session, resource_id, user.id)
    path = service.page_preview_path(resource, page)
    return FileResponse(
        path,
        media_type="image/png",
        filename=f"{resource.title or resource.filename or 'page'}-第{page}页.png",
        content_disposition_type="inline",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.get("/{resource_id}/file")
def read_file(resource_id: int, session: SessionDep, user: CurrentUser) -> FileResponse:
    """下载 / 预览原始文件；前端凭登录态取 blob 后自己打开或下载。"""
    assert user.id is not None
    resource = service.get_owned_resource(session, resource_id, user.id)
    path = service.storage_root() / resource.storage_path
    if not path.is_file():
        raise service.ResourceNotFound("原始文件不存在")
    if resource.file_ext in {".md", ".txt", ".srt"}:
        media_type = "text/plain; charset=utf-8"
    elif resource.file_ext == ".vtt":
        media_type = "text/vtt; charset=utf-8"
    else:
        media_type = mimetypes.guess_type(resource.filename)[0] or "application/octet-stream"
    return FileResponse(
        path,
        media_type=media_type,
        filename=resource.filename or path.name,
        content_disposition_type="inline",
    )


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
