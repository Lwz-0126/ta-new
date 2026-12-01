"""资源模块的业务逻辑：校验、落盘、解析、切片、删除。

三条底线（讲稿第二章定的）：
1. 文件存磁盘、元数据存库，绝不把二进制塞进 SQLite；
2. 用户给的 `filename` 只做展示，落盘一律 `uuid4().hex + 后缀`，且接口不暴露 `storage_path`；
3. 解析出口统一为 Markdown，下游不关心原始格式。

依赖方向：课程模块 -> 资源模块（单向）。
本模块只在「删除前检查是否被课程引用」时反向调用一次课程模块，用函数内 import 完成，
这样既不会成环，也不违反「跨模块只走 service」的约定。
"""

from pathlib import Path
from uuid import uuid4

from sqlmodel import Session, select

from core.config import settings
from core.errors import ServiceError
from modules.resource.models import ParseStatus, Resource, ResourceType
from modules.resource.parsers import PARSERS, VIDEO_EXTENSIONS, fragmentize, guess_genre
from modules.resource.schemas import Fragment, ResourceDetail, ResourceSummary

# service.py -> resource -> modules -> ta-backend
BACKEND_ROOT = Path(__file__).resolve().parents[2]
LEGACY_PPT_EXT = ".ppt"


# ── 业务错误：各模块原地定义，全局处理器默认映射为 400 ──────────────────
class UnsupportedFileType(ServiceError):
    code = "UNSUPPORTED_FILE_TYPE"
    default_detail = "暂不支持的文件格式"


class FileTooLarge(ServiceError):
    code = "FILE_TOO_LARGE"
    default_detail = "文件超过大小上限"


class EmptyFile(ServiceError):
    code = "EMPTY_FILE"
    default_detail = "文件是空的"


class ResourceNotFound(ServiceError):
    code = "RESOURCE_NOT_FOUND"
    default_detail = "资源不存在或无权访问"


class ResourceInUse(ServiceError):
    code = "RESOURCE_IN_USE"
    default_detail = "资源还被课程引用，先解除引用再删除"


# ── 路径与校验 ────────────────────────────────────────────────────────
def storage_root() -> Path:
    """落盘根目录。相对路径按 ta-backend 根目录解析，避免「在哪个目录启动」影响结果。"""
    root = Path(settings.upload_dir)
    return root if root.is_absolute() else BACKEND_ROOT / root


def _resolve_ext(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext == LEGACY_PPT_EXT:
        raise UnsupportedFileType("暂不支持旧版 .ppt，请另存为 .pptx 后重新上传")
    if ext in VIDEO_EXTENSIONS or ext in PARSERS:
        return ext
    raise UnsupportedFileType(f"暂不支持的文件格式：{ext or '无后缀'}")


# ── 上传 / 解析 ───────────────────────────────────────────────────────
def create_resource(
    session: Session,
    owner_id: int,
    filename: str,
    title: str,
    data: bytes,
) -> Resource:
    """校验 -> 落盘 -> 建记录 -> 解析。解析失败也保留记录和文件，方便排查与重试。"""
    ext = _resolve_ext(filename)
    if not data:
        raise EmptyFile()
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise FileTooLarge(f"文件超过 {settings.max_upload_mb}MB 上限")

    root = storage_root()
    root.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid4().hex}{ext}"
    (root / stored_name).write_bytes(data)

    safe_name = Path(filename).name
    resource = Resource(
        owner_id=owner_id,
        title=(title or "").strip() or safe_name,
        filename=safe_name,
        file_ext=ext,
        type=(ResourceType.VIDEO if ext in VIDEO_EXTENSIONS else ResourceType.PPT).value,
        size_bytes=len(data),
        storage_path=stored_name,
        status=ParseStatus.PARSING.value,
    )
    session.add(resource)
    session.commit()
    session.refresh(resource)

    if ext in VIDEO_EXTENSIONS:
        # 视频要等 speech 模块转写才有内容；MVP 只把文件收下，状态停在「已导入」。
        resource.status = ParseStatus.IMPORTED.value
        session.add(resource)
        session.commit()
        session.refresh(resource)
        return resource

    return parse_resource(session, resource)


def parse_resource(session: Session, resource: Resource) -> Resource:
    """同步解析。P0 会改成后台任务：上传先返回 `parsing`，解析完再更新状态。"""
    path = storage_root() / resource.storage_path
    try:
        markdown = PARSERS[resource.file_ext](path)
    except Exception as exc:  # 解析失败保留原文件，方便排查与重试
        resource.status = ParseStatus.FAILED.value
        resource.error_message = f"解析失败：{exc}"[:500]
    else:
        resource.status = ParseStatus.READY.value
        resource.parsed_markdown = markdown
        resource.error_message = None

    session.add(resource)
    session.commit()
    session.refresh(resource)
    return resource


# ── 查询 ──────────────────────────────────────────────────────────────
def get(session: Session, resource_id: int) -> Resource | None:
    """按 id 取资源，不做归属校验：只给本模块和课程模块内部使用。"""
    return session.get(Resource, resource_id)


def get_owned_resource(session: Session, resource_id: int, owner_id: int) -> Resource:
    resource = get(session, resource_id)
    if resource is None or resource.owner_id != owner_id:
        # 「不存在」和「不是你的」合并成同一个错误，避免泄露 id 是否有效。
        raise ResourceNotFound()
    return resource


def list_owned(session: Session, owner_id: int) -> list[Resource]:
    statement = (
        select(Resource)
        .where(Resource.owner_id == owner_id)
        .order_by(Resource.created_at.desc())
    )
    return list(session.exec(statement).all())


# ── 出参组装 ──────────────────────────────────────────────────────────
def build_summary(resource: Resource) -> ResourceSummary:
    return ResourceSummary.model_validate(resource)


def build_detail(resource: Resource) -> ResourceDetail:
    """把解析出的 Markdown 按定位标记切成片段。

    切片在读取时完成，所以 fragment id 由「资源 id + 序号」拼出来，同一份资料多次读取结果一致。
    P2 会把这层换成 `ResourceFragment` 表，让引用 id 真正稳定可存。
    """
    fragments = [
        Fragment(
            id=f"{resource.id}-{index}",
            text=text,
            locator=locator or None,
            genre=guess_genre(text),
        )
        for index, (locator, text) in enumerate(
            fragmentize(resource.parsed_markdown), start=1
        )
    ]
    return ResourceDetail(
        id=str(resource.id),
        title=resource.title,
        type=ResourceType(resource.type),
        status=ParseStatus(resource.status),
        size_bytes=resource.size_bytes,
        created_at=resource.created_at,
        fragments=fragments,
        parse_error=resource.error_message,
    )


# ── 删除 ──────────────────────────────────────────────────────────────
def delete_resource(session: Session, resource: Resource) -> None:
    """删库 + 删磁盘文件。有引用时调用方应先拦下（见 router）。"""
    (storage_root() / resource.storage_path).unlink(missing_ok=True)
    session.delete(resource)
    session.commit()


def count_usages(session: Session, resource_id: int) -> int:
    """有多少处（课程绑定 / 知识点引用）指向这份资料。

    函数内 import 课程模块：课程模块顶层已经 import 了本模块，这里再顶层 import 会成环。
    """
    from modules.course import service as course_service

    return course_service.count_resource_usages(session, resource_id)
