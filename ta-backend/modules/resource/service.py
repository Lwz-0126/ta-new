"""资源模块的业务逻辑：校验、落盘、解析、切片、删除。

三条底线（讲稿第二章定的）：
1. 文件存磁盘、元数据存库，绝不把二进制塞进 SQLite；
2. 用户给的 `filename` 只做展示，落盘一律 `uuid4().hex + 后缀`，且接口不暴露 `storage_path`；
3. 解析出口统一为 Markdown，下游不关心原始格式。

依赖方向：课程模块 -> 资源模块（单向）。
本模块只在「删除前检查是否被课程引用」时反向调用一次课程模块，用函数内 import 完成，
这样既不会成环，也不违反「跨模块只走 service」的约定。
"""

import hashlib
import shutil
from pathlib import Path
from uuid import uuid4

from sqlalchemy import delete, or_
from sqlmodel import Session, select

from core.config import settings
from core.errors import ServiceError
from modules.resource import preview as preview_renderer
from modules.resource.models import ParseStatus, Resource, ResourceFragment, ResourceType
from modules.resource.parsers import PARSERS, VIDEO_EXTENSIONS, fragmentize, guess_genre
from modules.resource.schemas import (
    Fragment,
    FragmentUpdate,
    ResourceDetail,
    ResourceSummary,
)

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


class DuplicateResource(ServiceError):
    code = "DUPLICATE_RESOURCE"
    default_detail = "这份资料已经上传过"


class FragmentNotFound(ServiceError):
    code = "FRAGMENT_NOT_FOUND"
    default_detail = "片段不存在"


class ResourceBusy(ServiceError):
    code = "RESOURCE_BUSY"
    default_detail = "资料正在解析中，稍后再替换"


# ── 路径与校验 ────────────────────────────────────────────────────────
def storage_root() -> Path:
    """落盘根目录。相对路径按 ta-backend 根目录解析，避免「在哪个目录启动」影响结果。"""
    root = Path(settings.upload_dir)
    return root if root.is_absolute() else BACKEND_ROOT / root


def preview_root() -> Path:
    """页面预览缓存根目录（与上传文件分开，仍放在 storage/ 下，不提交）。"""
    return storage_root().parent / "previews"


def _preview_cache_dir(resource: Resource) -> Path:
    digest = resource.sha256 or resource.storage_path or "current"
    return preview_root() / str(resource.id or 0) / digest


def _clear_previews(resource_id: int | None) -> None:
    if resource_id is None:
        return
    shutil.rmtree(preview_root() / str(resource_id), ignore_errors=True)


def page_preview_path(resource: Resource, page: int) -> Path:
    """返回资料第 page 页的 PNG 路径（按需渲染并缓存）。"""
    source = storage_root() / resource.storage_path
    return preview_renderer.ensure_page_preview(
        source,
        ext=resource.file_ext,
        page=page,
        cache_dir=_preview_cache_dir(resource),
    )


def _resolve_ext(filename: str) -> str:
    ext = Path(filename).suffix.lower()
    if ext == LEGACY_PPT_EXT:
        raise UnsupportedFileType("暂不支持旧版 .ppt，请另存为 .pptx 后重新上传")
    if ext in VIDEO_EXTENSIONS or ext in PARSERS:
        return ext
    raise UnsupportedFileType(f"暂不支持的文件格式：{ext or '无后缀'}")


def _validate_upload(filename: str, data: bytes) -> tuple[str, str]:
    """校验后缀 / 空文件 / 大小；返回 (扩展名, 用于展示的原始文件名)。"""
    ext = _resolve_ext(filename)
    if not data:
        raise EmptyFile()
    if len(data) > settings.max_upload_mb * 1024 * 1024:
        raise FileTooLarge(f"文件超过 {settings.max_upload_mb}MB 上限")
    return ext, Path(filename).name


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _ensure_not_duplicate(
    session: Session, owner_id: int, digest: str, exclude_id: int | None = None
) -> None:
    """同一用户上传内容完全相同的文件时拦下，避免资料库重复。"""
    statement = select(Resource).where(
        Resource.owner_id == owner_id, Resource.sha256 == digest
    )
    if exclude_id is not None:
        statement = statement.where(Resource.id != exclude_id)
    existing = session.exec(statement).first()
    if existing is not None:
        raise DuplicateResource(f"这份资料已经上传过：{existing.title}")


# ── 上传 / 解析 ───────────────────────────────────────────────────────
def create_resource(
    session: Session,
    owner_id: int,
    filename: str,
    title: str,
    data: bytes,
    parse_now: bool = True,
) -> Resource:
    """校验 -> 落盘 -> 建记录 -> 解析。

    `parse_now=False` 时只落盘建记录、状态停在 `parsing`，由后台任务调用
    `parse_resource_by_id` 解析（上传接口用这个模式，避免长请求超时）。
    解析失败也保留记录和文件，方便排查与重试。
    """
    ext, safe_name = _validate_upload(filename, data)
    digest = _sha256(data)
    _ensure_not_duplicate(session, owner_id, digest)

    root = storage_root()
    root.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid4().hex}{ext}"
    (root / stored_name).write_bytes(data)

    resource = Resource(
        owner_id=owner_id,
        title=(title or "").strip() or safe_name,
        filename=safe_name,
        file_ext=ext,
        type=(ResourceType.VIDEO if ext in VIDEO_EXTENSIONS else ResourceType.PPT).value,
        size_bytes=len(data),
        storage_path=stored_name,
        sha256=digest,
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

    if not parse_now:
        return resource

    return parse_resource(session, resource)


def replace_resource_file(
    session: Session, resource: Resource, filename: str, data: bytes
) -> Resource:
    """替换已上传文件：保留资料 id 与课程引用，清空旧解析结果并重新进入解析。"""
    if resource.status == ParseStatus.PARSING.value:
        raise ResourceBusy()

    ext, safe_name = _validate_upload(filename, data)
    digest = _sha256(data)
    _ensure_not_duplicate(session, resource.owner_id, digest, exclude_id=resource.id)

    root = storage_root()
    root.mkdir(parents=True, exist_ok=True)
    stored_name = f"{uuid4().hex}{ext}"
    (root / stored_name).write_bytes(data)

    old_path = resource.storage_path
    resource.filename = safe_name
    resource.file_ext = ext
    resource.type = (
        ResourceType.VIDEO if ext in VIDEO_EXTENSIONS else ResourceType.PPT
    ).value
    resource.size_bytes = len(data)
    resource.sha256 = digest
    resource.storage_path = stored_name
    resource.parsed_markdown = ""
    resource.error_message = None
    resource.status = (
        ParseStatus.IMPORTED if ext in VIDEO_EXTENSIONS else ParseStatus.PARSING
    ).value
    _replace_fragments(session, resource, "")
    session.add(resource)
    session.commit()
    session.refresh(resource)

    if old_path and old_path != stored_name:
        (root / old_path).unlink(missing_ok=True)
    _clear_previews(resource.id)
    return resource


def reparse_resource(session: Session, resource: Resource) -> Resource:
    """重新解析：清空旧的解析结果与片段，状态回到 `parsing`，由后台任务接着跑。

    用途：解析失败重试，或解析器升级后重跑（例如 PDF 改成 layout 模式）。
    """
    resource.status = ParseStatus.PARSING.value
    resource.error_message = None
    resource.parsed_markdown = ""
    _replace_fragments(session, resource, "")
    session.add(resource)
    session.commit()
    session.refresh(resource)
    return resource


def parse_resource_by_id(resource_id: int, bind=None) -> None:
    """后台任务入口：用独立 Session 解析，避免请求会话已经关闭。

    `bind` 由上传接口传入当前 Session 的 engine（测试里被替换成临时库；
    生产里就是全局 engine），不传则退回 core.database 的 engine。
    只处理仍在 `parsing` 的记录（视频会停在 `imported`，直接跳过）。
    """
    from core.database import enging

    target = bind if bind is not None else enging
    with Session(target) as session:
        resource = session.get(Resource, resource_id)
        if resource is None or resource.status != ParseStatus.PARSING.value:
            return
        parse_resource(session, resource)


def backfill_resource_hashes(session: Session) -> int:
    """给升级前上传的资料补算内容哈希，让「重复上传拦截」对旧资料也生效。"""
    rows = list(
        session.exec(select(Resource).where(Resource.sha256 == "")).all()
    )
    updated = 0
    for resource in rows:
        path = storage_root() / resource.storage_path
        try:
            resource.sha256 = _sha256(path.read_bytes())
        except OSError:
            continue
        session.add(resource)
        updated += 1
    if updated:
        session.commit()
    return updated


def recover_stale_resources(session: Session) -> int:
    """启动时把上次进程中断的「解析中」资料标为失败，前端可以点击重新解析。"""
    stale = list(
        session.exec(
            select(Resource).where(Resource.status == ParseStatus.PARSING.value)
        ).all()
    )
    for resource in stale:
        resource.status = ParseStatus.FAILED.value
        resource.error_message = "服务重启，解析中断，请点击重新解析"
        session.add(resource)
    if stale:
        session.commit()
    return len(stale)


def create_course_for_resource(session: Session, resource: Resource, owner_id: int) -> int | None:
    """为「自动生成知识库」建一门空的草稿课程；视频等不解析的资料返回 None。"""
    if resource.file_ext in VIDEO_EXTENSIONS:
        return None

    from modules.course import service as course_service
    from modules.course.models import GenerationStatus
    from modules.course.schemas import CourseCreate

    course = course_service.create_course(
        session,
        owner_id,
        CourseCreate(
            title=(resource.title or resource.filename or "未命名课程")[:100],
            description="由资料自动生成的知识库草稿",
        ),
    )
    # 立即可见「生成中」；若进程在后台任务期间重启，启动恢复会改成失败并给出原因。
    course.generation_status = GenerationStatus.RUNNING.value
    session.add(course)
    session.commit()
    session.refresh(course)
    return course.id


def _mark_generation_failed(bind, course_id: int, message: str) -> None:
    """后台生成失败时把原因写到课程上，前端能看到并手动重试。"""
    from modules.course.models import Course, GenerationStatus

    with Session(bind) as session:
        course = session.get(Course, course_id)
        if course is None:
            return
        course.generation_error = message[:500]
        course.generation_status = GenerationStatus.FAILED.value
        session.add(course)
        session.commit()


async def parse_and_generate(
    resource_id: int, course_id: int, owner_id: int, bind=None
) -> None:
    """后台任务：先解析资料，再生成知识树草稿（上传时勾选「同时生成」的入口）。"""
    from core.database import enging
    from modules.course import service as course_service

    target = bind if bind is not None else enging
    with Session(target) as session:
        resource = session.get(Resource, resource_id)
        if resource is None:
            _mark_generation_failed(target, course_id, "资料不存在，无法生成知识库")
            return
        if resource.status == ParseStatus.PARSING.value:
            parse_resource(session, resource)
        if resource.status != ParseStatus.READY.value or not resource.parsed_markdown.strip():
            _mark_generation_failed(target, course_id, "资料解析失败，无法生成知识库")
            return
        try:
            await course_service.generate_from_resource(
                session, course_id, owner_id, str(resource_id)
            )
        except Exception as exc:  # noqa: BLE001 - 后台任务不能把异常抛给接口
            session.rollback()
            _mark_generation_failed(target, course_id, f"生成失败：{exc}")


def _replace_fragments(session: Session, resource: Resource, markdown: str) -> None:
    """整批重写片段表：先删旧片段，再按 `## ` 切片插入。markdown 为空表示清空。"""
    if resource.id is None:
        return

    session.execute(delete(ResourceFragment).where(ResourceFragment.resource_id == resource.id))
    if not markdown:
        return

    for index, (locator, text) in enumerate(fragmentize(markdown), start=1):
        session.add(
            ResourceFragment(
                resource_id=resource.id,
                order_index=index,
                locator=locator,
                text=text,
                genre=guess_genre(text),
            )
        )


def _load_fragments(session: Session, resource: Resource) -> list[ResourceFragment]:
    statement = (
        select(ResourceFragment)
        .where(ResourceFragment.resource_id == resource.id)
        .order_by(ResourceFragment.order_index, ResourceFragment.id)
    )
    return list(session.exec(statement).all())


def update_fragment(
    session: Session,
    resource_id: int,
    fragment_id: int,
    owner_id: int,
    data: FragmentUpdate,
) -> ResourceFragment:
    """人工修正片段（定位 / 文字 / 体裁）；改文字后没指定体裁会重新按关键词猜。"""
    resource = get_owned_resource(session, resource_id, owner_id)
    fragment = session.get(ResourceFragment, fragment_id)
    if fragment is None or fragment.resource_id != resource.id:
        raise FragmentNotFound()

    if data.locator is not None:
        fragment.locator = data.locator.strip()
    if data.text is not None:
        fragment.text = data.text.strip()
        fragment.genre = data.genre or guess_genre(fragment.text)
    elif data.genre is not None:
        fragment.genre = data.genre

    session.add(fragment)
    session.commit()
    session.refresh(fragment)
    return fragment


def parse_resource(session: Session, resource: Resource) -> Resource:
    """解析一份资料并写入片段表。上传接口在后台任务里调用它，seed 脚本则同步调用。"""
    path = storage_root() / resource.storage_path
    try:
        markdown = PARSERS[resource.file_ext](path)
    except Exception as exc:  # 解析失败保留原文件，方便排查与重试
        resource.status = ParseStatus.FAILED.value
        resource.error_message = f"解析失败：{exc}"[:500]
        _replace_fragments(session, resource, "")  # 旧片段不可信，清掉
    else:
        resource.status = ParseStatus.READY.value
        resource.parsed_markdown = markdown
        resource.error_message = None
        _replace_fragments(session, resource, markdown)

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


def list_owned(
    session: Session,
    owner_id: int,
    q: str = "",
    offset: int = 0,
    limit: int | None = None,
) -> list[Resource]:
    """列出我的资料（新到旧）。`q` 按标题/文件名/解析正文做包含匹配；可传 offset/limit 分页。"""
    statement = select(Resource).where(Resource.owner_id == owner_id)
    keyword = q.strip()
    if keyword:
        statement = statement.where(
            or_(
                Resource.title.contains(keyword),
                Resource.filename.contains(keyword),
                Resource.parsed_markdown.contains(keyword),
            )
        )
    statement = statement.order_by(Resource.created_at.desc())
    if offset:
        statement = statement.offset(offset)
    if limit is not None:
        statement = statement.limit(limit)
    return list(session.exec(statement).all())


# ── 出参组装 ──────────────────────────────────────────────────────────
def build_summary(resource: Resource) -> ResourceSummary:
    return ResourceSummary.model_validate(resource)


def build_detail(session: Session, resource: Resource) -> ResourceDetail:
    """组装详情；片段优先取 `ResourceFragment` 表（稳定 id）。

    建表前解析过的存量资源没有片段行，读取时懒补一次并落库；补写失败（如只读库）
    就退化为当场切片，接口照样可用。
    """
    rows = _load_fragments(session, resource)
    if not rows and resource.parsed_markdown:
        try:
            _replace_fragments(session, resource, resource.parsed_markdown)
            session.commit()
            rows = _load_fragments(session, resource)
        except Exception:  # noqa: BLE001 - 补写失败不影响读取
            session.rollback()

    if rows:
        fragments = [
            Fragment(
                id=str(row.id),
                text=row.text,
                locator=row.locator or None,
                genre=row.genre,  # type: ignore[arg-type]
            )
            for row in rows
        ]
    else:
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
    """删库（含片段）+ 删磁盘文件。有引用时调用方应先拦下（见 router）。"""
    session.execute(delete(ResourceFragment).where(ResourceFragment.resource_id == resource.id))
    (storage_root() / resource.storage_path).unlink(missing_ok=True)
    _clear_previews(resource.id)
    session.delete(resource)
    session.commit()


def count_usages(session: Session, resource_id: int) -> int:
    """有多少处（课程绑定 / 知识点引用）指向这份资料。

    函数内 import 课程模块：课程模块顶层已经 import 了本模块，这里再顶层 import 会成环。
    """
    from modules.course import service as course_service

    return course_service.count_resource_usages(session, resource_id)
