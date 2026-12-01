"""课程模块的接口契约。

渐进式披露体现在出参分层上：
- `CourseSummary` / `CourseTreeNode` / `NodeSummary`：L1、L2，轻量，列表和树用；
- `NodeDetail` / `UnitDetail`：L3，带 `content_md`，点到具体节点时才加载。

`id` 一律是字符串，和前端 `types/index.ts` 对齐。
"""

from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field

from modules.course.models import CourseStatus, ReviewStatus
from modules.resource.models import ResourceType


def _as_id(value: object) -> object:
    return None if value is None else str(value)


IdStr = Annotated[str, BeforeValidator(_as_id)]

TreeNodeKind = Literal["course", "chapter", "section", "unit"]


# ── 课程 ──────────────────────────────────────────────────────────────
class CourseCreate(BaseModel):
    title: str = Field(min_length=1, max_length=100)
    description: str = ""
    status: CourseStatus = CourseStatus.DRAFT


class CoursePublic(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: IdStr
    title: str
    description: str
    status: CourseStatus


class CourseSummary(CoursePublic):
    unit_count: int = 0
    # 学习进度由 learner 模块计算；MVP 恒为 0，前端进度条照常渲染。
    progress: int = 0


class CourseTreeNode(BaseModel):
    id: IdStr
    title: str
    kind: TreeNodeKind
    children: list["CourseTreeNode"] = []


class CourseDetail(CoursePublic):
    tree: list[CourseTreeNode] = []


# ── 知识点 ────────────────────────────────────────────────────────────
class NodeCreate(BaseModel):
    parent_id: IdStr | None = None
    order_index: int = 0
    title: str = Field(min_length=1, max_length=120)
    summary: str = ""
    content_md: str = ""
    prerequisites: str = ""
    difficulty: int = Field(default=2, ge=1, le=5)
    source_resource_id: IdStr | None = None


class NodeReviewUpdate(BaseModel):
    review_status: ReviewStatus


class NodeSummary(BaseModel):
    """L1 / L2 轻量出参：不含 content_md。"""

    id: IdStr
    parent_id: IdStr | None = None
    order_index: int = 0
    title: str
    summary: str = ""
    difficulty: int = 2
    review_status: ReviewStatus = ReviewStatus.DRAFT
    source_resource_id: IdStr | None = None
    children: list["NodeSummary"] = []


class NodeDetail(NodeSummary):
    """L3 完整出参：点开单个节点时才加载正文与先修依赖。"""

    content_md: str = ""
    prerequisites: str = ""


# ── 单元详情 / 资料引用 ───────────────────────────────────────────────
class ResourceRef(BaseModel):
    resource_id: IdStr
    title: str
    type: ResourceType
    locator: str | None = None


class UnitDetail(BaseModel):
    id: IdStr
    title: str
    content_md: str = ""
    prerequisites: list[IdStr] = []
    successors: list[IdStr] = []
    resources: list[ResourceRef] = []


class BindResult(BaseModel):
    bound: bool = True
