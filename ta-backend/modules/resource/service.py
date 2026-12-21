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

from sqlalchemy import delete, or_
from sqlmodel import Session, select

from core.config import settings
from core.errors import ServiceError
from modules.resource.models import ParseStatus, Resource, ResourceFragment, ResourceType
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
    parse_now: bool = True,
) -> Resource:
    """校验 -> 落盘 -> 建记录 -> 解析。

    `parse_now=False` 时只落盘建记录、状态停在 `parsing`，由后台任务调用
    `parse_resource_by_id` 解析（上传接口用这个模式，避免长请求超时）。
    解析失败也保留记录和文件，方便排查与重试。
    """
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

    if not parse_now:
        return resource

    return parse_resource(session, resource)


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


def create_course_for_resource(session: Session, resource: Resource, owner_id: int) -> int | None:
    """为「自动生成知识库」建一门空的草稿课程；视频等不解析的资料返回 None。"""
    if resource.file_ext in VIDEO_EXTENSIONS:
        return None

    from modules.course import service as course_service
    from modules.course.schemas import CourseCreate

    course = course_service.create_course(
        session,
        owner_id,
        CourseCreate(
            title=(resource.title or resource.filename or "未命名课程")[:100],
            description="由资料自动生成的知识库草稿",
        ),
    )
    return course.id


def _mark_generation_failed(bind, course_id: int, message: str) -> None:
    """后台生成失败时把原因写到课程上，前端能看到并手动重试。"""
    from modules.course.models import Course

    with Session(bind) as session:
        course = session.get(Course, course_id)
        if course is None:
            return
        course.generation_error = message[:500]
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
    session.delete(resource)
    session.commit()


def count_usages(session: Session, resource_id: int) -> int:
    """有多少处（课程绑定 / 知识点引用）指向这份资料。

    函数内 import 课程模块：课程模块顶层已经 import 了本模块，这里再顶层 import 会成环。
    """
    from modules.course import service as course_service

    return course_service.count_resource_usages(session, resource_id)
