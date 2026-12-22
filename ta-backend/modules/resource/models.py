"""资源模块的数据表模型。

只有一张表：`Resource`（一份资料）。
文件本体存磁盘（`settings.upload_dir`），这里只存相对路径、大小、解析状态和解析出的正文：
绝不把几十 MB 的 PDF / PPTX 塞进 SQLite。

对应前端 `ta-webui/src/types/index.ts` 的 `ResourceSummary` / `ResourceDetail`。
"""

from datetime import UTC, datetime
from enum import StrEnum

from sqlmodel import Field, SQLModel


class ResourceType(StrEnum):
    """资料类型。MVP 只区分「课件」和「视频」，和前端 `ResourceType` 一致。"""

    PPT = "ppt"
    VIDEO = "video"


class ParseStatus(StrEnum):
    """解析状态。词表沿用前端 `ResourceStatus`，不要另造一套。"""

    IMPORTED = "imported"  # 已落盘，未解析（视频等）
    PARSING = "parsing"  # 解析中（P0 改异步后才会真正出现）
    READY = "ready"  # 解析完成，parsed_markdown 可用
    FAILED = "failed"  # 解析失败，原因在 error_message


class Resource(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    owner_id: int = Field(foreign_key="user.id", index=True)
    # 展示名：用户可自定义，默认取原始文件名。
    title: str = ""
    # 原始文件名：只做展示，绝不拿来拼磁盘路径。
    filename: str = ""
    file_ext: str = Field(default="", index=True)
    type: str = ResourceType.PPT.value
    size_bytes: int = 0
    # 相对 upload_dir 的内部文件名（uuid 重命名），接口出参永远不含这个字段。
    storage_path: str = ""
    # 文件内容哈希：同一用户重复上传同一份文件时拦下来（旧数据可能为空串）
    sha256: str = Field(default="", index=True)
    status: str = ParseStatus.IMPORTED.value
    parsed_markdown: str = ""
    error_message: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class ResourceFragment(SQLModel, table=True):
    """解析后的稳定片段。

    解析成功时整批重写（先删后插），接口里的片段 id 直接用这里的自增主键：
    只要没有重新解析，同一个片段的 id 就不会变，知识点/引用可以放心存。
    """

    id: int | None = Field(default=None, primary_key=True)
    resource_id: int = Field(foreign_key="resource.id", index=True)
    order_index: int = 0
    locator: str = ""
    text: str = ""
    genre: str = "讲解"
