"""课程模块的数据表模型。

四张表：
- `Course`：一门课（标题、简介、审阅状态机 draft -> verified -> published）；
- `KnowledgeNode`：章节 / 知识点，`parent_id` 自引用，MVP 用「章 -> 单元」两层；
- `NodeResource`：某个知识点引用了哪份资料、定位在哪一页 / 哪一段时间；
- `CourseResource`：课程级绑定的资料（用于「关联资料 N 份」统计）。

`review_status`、`difficulty`、`source_resource_id` 是「审阅流」的底座：
MVP 只在 `/knowledge.md` 和 `/docs` 里用，P1 的编辑器会正式消费它们。
"""

from datetime import UTC, datetime
from enum import StrEnum

from sqlmodel import Field, SQLModel


class ReviewStatus(StrEnum):
    """知识点的审阅状态：草稿 -> 人工确认。"""

    DRAFT = "draft"
    APPROVED = "approved"


class CourseStatus(StrEnum):
    """课程状态机，和前端 `CourseStatus` 一致。"""

    DRAFT = "draft"
    VERIFIED = "verified"
    PUBLISHED = "published"


class GenerationStatus(StrEnum):
    """后台生成知识树的状态：前端据此显示「生成中 / 失败」。"""

    IDLE = "idle"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class Course(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    owner_id: int = Field(foreign_key="user.id", index=True)
    title: str = Field(index=True)
    description: str = ""
    status: str = CourseStatus.DRAFT.value
    # 自动生成知识库（LLM 草稿）失败时记录原因，给前端提示与重试入口用
    generation_error: str | None = None
    # 生成状态：idle / running / done / failed（服务重启后 running 会被标记为 failed）
    generation_status: str = GenerationStatus.IDLE.value
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class KnowledgeNode(SQLModel, table=True):
    id: int | None = Field(default=None, primary_key=True)
    course_id: int = Field(foreign_key="course.id", index=True)
    parent_id: int | None = Field(default=None, foreign_key="knowledgenode.id", index=True)
    order_index: int = 0
    title: str
    # L1 / L2：一句话摘要
    summary: str = ""
    # L3：完整 Markdown 正文，按需加载
    content_md: str = ""
    # 先修关系：逗号分隔的节点 id，例如 "3,4"
    prerequisites: str = ""
    difficulty: int = Field(default=2, ge=1, le=5)
    # 资料溯源：这条知识主要来自哪份资料
    source_resource_id: int | None = Field(default=None, foreign_key="resource.id")
    review_status: str = ReviewStatus.DRAFT.value


class NodeResource(SQLModel, table=True):
    """知识点 -> 资料 的引用，带定位（"第 12–18 页" / "00:03:20–00:06:10"）。"""

    node_id: int = Field(foreign_key="knowledgenode.id", primary_key=True)
    resource_id: int = Field(foreign_key="resource.id", primary_key=True)
    locator: str = ""


class CourseResource(SQLModel, table=True):
    """课程 -> 资料 的多对多绑定。"""

    course_id: int = Field(foreign_key="course.id", primary_key=True)
    resource_id: int = Field(foreign_key="resource.id", primary_key=True)
