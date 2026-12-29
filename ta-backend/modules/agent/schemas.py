"""Agent 接口的请求 / 响应模型与一次运行的上下文。

文档：请求体 https://fastapi.tiangolo.com/zh/tutorial/body/
"""

from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, Field, model_validator


class ModelInfo(BaseModel):
    """前端可选择的模型元信息。"""

    id: str
    label: str
    is_default: bool = False


class SessionCreate(BaseModel):
    """新建会话：course_id 可空；model 可空，表示使用服务端默认模型。"""

    course_id: str | None = Field(default=None, max_length=64)
    model: str | None = Field(default=None, max_length=128)


class Session(BaseModel):
    id: str


class SessionInfo(BaseModel):
    """会话列表项：标题来自首条用户消息，可用于重命名与切换。"""

    id: str
    title: str
    course_id: str | None = None
    model: str
    created_at: str
    updated_at: str


class SessionPatch(BaseModel):
    """会话可更新字段：标题和模型至少给一个。"""

    title: str | None = Field(default=None, min_length=1, max_length=64)
    model: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def _require_a_field(self):
        """两个字段都不给时请求没有意义，直接 422，避免白白写一次 updated_at。"""
        if self.title is None and self.model is None:
            raise ValueError("title 和 model 至少提供一个")
        return self


class ChatMessage(BaseModel):
    """会话里的一条消息，与前端 types/index.ts 的 ChatMessage 对齐。"""

    id: str
    role: Literal["user", "assistant"]
    content: str
    created_at: str | None = None
    # 助教消息关联的运行 id；前端据此把 RunSummary 回挂到消息上展示统计。
    run_id: str | None = None


class SendMessageRequest(BaseModel):
    text: str = Field(min_length=1, max_length=8_000)
    # 当前学习单元（可选）：前端暂不传，课程模块接入后由页面带入，用于提示词注入。
    unit_id: str | None = Field(default=None, max_length=64)


class MessageReply(BaseModel):
    """发送消息的返回：助教回复 + 可选的教学动作标记（MVP 恒为空）。"""

    message: ChatMessage
    teaching_action: str | None = None


class PracticeEvaluateRequest(BaseModel):
    """学生提交一道练习作答，由后端评估并更新掌握度。"""

    node_id: int = Field(ge=1)
    question: str = Field(min_length=1, max_length=2_000)
    answer: str = Field(min_length=1, max_length=4_000)
    # 若作答的是后端校准生成的题，带上 practice_id 以回写该次练习的结果。
    practice_id: str | None = Field(default=None, max_length=64)


class PracticeEvaluation(BaseModel):
    """模型 Structured Outputs 的评估结果：只给判定、评语与错因，不掌握写分权。"""

    verdict: Literal["correct", "partial", "incorrect"]
    feedback: str = Field(min_length=1, max_length=1_000)
    misconception: str = ""
    error_tag: str = ""


class PracticePrerequisite(BaseModel):
    """诊断回溯定位到的薄弱先修知识点。"""

    node_id: int
    title: str
    level: int
    reason: str


class PracticeRemediation(BaseModel):
    """答错后的诊断回溯建议：沿先修图找漏洞，或先用确认题排除偶然失误。"""

    suggestion: str = ""
    confirmation_needed: bool = False
    weak_prerequisites: list[PracticePrerequisite] = Field(default_factory=list)


class PracticeEvaluateResult(BaseModel):
    """后端按确定性规则更新后的掌握度、错因轨迹与回溯建议。"""

    node_id: int
    verdict: Literal["correct", "partial", "incorrect"]
    feedback: str
    level: int
    level_label: str
    evaluations: int
    misconception: str = ""
    error_tags: list[dict[str, object]] = Field(default_factory=list)
    hint_level: int = 0
    remediation: PracticeRemediation = Field(default_factory=PracticeRemediation)


class PracticeGenerateRequest(BaseModel):
    """生成一道按当前掌握度与错因校准的题目；difficulty 留空由后端自动校准。"""

    node_id: int = Field(ge=1)
    difficulty: int | None = Field(default=None, ge=1, le=3)


class PracticeQuestion(BaseModel):
    """后端校准生成并落库的练习题。"""

    id: str
    node_id: int
    course_id: str | None = None
    question: str
    difficulty: int
    focus: str = ""
    calibration_reason: str = ""


class PracticeDiagnosis(BaseModel):
    """单个知识点的错因轨迹、先修薄弱点与待答校准题。"""

    node_id: int
    title: str
    level: int
    level_label: str
    evaluations: int
    last_verdict: str
    error_tags: list[dict[str, object]] = Field(default_factory=list)
    last_misconception: str = ""
    hint_level: int = 0
    last_answer_at: str | None = None
    prerequisites: list[PracticePrerequisite] = Field(default_factory=list)
    pending_question: PracticeQuestion | None = None


class ToolRun(BaseModel):
    """一次运行里单个工具调用的留痕。"""

    name: str
    ok: bool
    duration_ms: int
    # ok / warning：warning 表示用户输入错误降级，对话继续但审计可与真实故障区分。
    status: str = "ok"
    error: str | None = None
    truncated: bool = False


class RunSummary(BaseModel):
    """一次「用户发问 -> 模型循环 -> 回复」的运行统计，供前端在消息下展示。"""

    id: str
    status: str
    prompt_version: str
    prompt_hash: str
    model: str
    model_calls: int
    tools: list[ToolRun]
    input_tokens: int
    output_tokens: int
    total_tokens: int
    duration_ms: int
    error_code: str | None = None
    created_at: str


# ── 管理页：工具与提示词元信息 ─────────────────────────────────────────
ToolSideEffect = Literal["read", "external", "paid"]


class ToolInfo(BaseModel):
    name: str
    description: str
    side_effect: ToolSideEffect
    timeout_ms: int


class PromptInfo(BaseModel):
    version: str
    description: str


@dataclass
class AgentContext:
    """一次运行（run）的请求级上下文：由 service 创建，贯穿循环与 tools。

    - user_id：从 get_current_user 拿到，工具做权限 / 归属校验时用；
    - run_id：本次运行的标识，SSE 收尾事件与 AgentRun 记录共用；
    - session_id / course_id / unit_id：当前会话与学习位置，供提示词与工具注入；
    - last_response_id：上一轮模型 response 的 id，会话多轮延续用；失效时 service
      会退回用 history 重放上下文，所以它不是唯一的事实来源；
    - history：入库的历史消息（已裁剪），仅作为 response_id 失效时的兜底上下文；
    - model：本轮实际使用的模型，来自会话绑定，写入运行审计记录。
    - instructions：本轮下发给模型的系统提示词，在创建上下文时用真实课程数据算好；
      运行审计与每轮模型调用共用同一份，保证「记录的就是实际下发的」。
    """

    user_id: int
    run_id: str
    session_id: str = ""
    model: str = ""
    course_id: str | None = None
    unit_id: str | None = None
    last_response_id: str | None = None
    history: list[dict[str, str]] = field(default_factory=list)
    instructions: str = ""
