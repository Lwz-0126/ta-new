"""资源模块的接口契约：只描述接口外形，不碰数据库。

两条硬约束：
1. 出参白名单：`storage_path` 这类内部字段不出现，前端拿不到磁盘信息；
2. `id` 一律是字符串：前端 `types/index.ts` 里 `id: string`，直接用 int 会被当成字符串拼进路由。
"""

from datetime import datetime
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict

from modules.resource.models import ParseStatus, ResourceType


def _as_id(value: object) -> object:
    """把数据库的 int 主键转成字符串 id；None 原样返回，交给 Optional 分支处理。"""
    return None if value is None else str(value)


IdStr = Annotated[str, BeforeValidator(_as_id)]

# 片段体裁：沿用前端 `Genre`，前端会按它上色。
Genre = Literal["讲解", "例题", "习题", "参考", "其他"]


class Fragment(BaseModel):
    """一段可引用的文字：locator 是页码（`第 12 页`）或时间轴（`00:03:20–00:06:10`）。"""

    id: str
    text: str
    locator: str | None = None
    genre: Genre = "讲解"


class FragmentUpdate(BaseModel):
    """人工修正片段：只传要改的字段；改文字后没传 genre 会重新猜一次体裁。"""

    locator: str | None = None
    text: str | None = None
    genre: Genre | None = None


class ResourceSummary(BaseModel):
    """列表与上传返回：刻意不含 fragments 和正文，避免一次拉几兆文本。"""

    model_config = ConfigDict(from_attributes=True)

    id: IdStr
    title: str
    # 原始文件名 / 后缀：前端「打开原件」用它决定是预览还是下载
    filename: str = ""
    file_ext: str = ""
    type: ResourceType
    status: ParseStatus
    size_bytes: int
    created_at: datetime


class ResourceDetail(ResourceSummary):
    """详情：在摘要基础上加解析片段和失败原因。"""

    fragments: list[Fragment] = []
    parse_error: str | None = None


class ResourceContent(BaseModel):
    """解析出的完整 Markdown，给 Agent / 调试用。"""

    model_config = ConfigDict(from_attributes=True)

    id: IdStr
    title: str
    status: ParseStatus
    parsed_markdown: str


class DeleteResult(BaseModel):
    deleted: bool = True
