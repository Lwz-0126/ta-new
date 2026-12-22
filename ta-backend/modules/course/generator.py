"""用大模型把「资料正文」草拟成一棵知识树。

边界：
- 只产出草稿（调用方统一落成 review_status=draft），人必须逐条确认；
- 模型可能多给/乱给，这里做 JSON 提取、Pydantic 校验、数量截断与引用清理；
- 难度、先修关系、资料定位由模型给出；先修只接受引用更早出现的知识点，避免成环；
- 任何模型错误都转成 GenerationFailed，由全局处理器转成 400。
"""

import json

from pydantic import BaseModel, Field, ValidationError, field_validator

from core.config import settings
from core.errors import ServiceError
from core.llm import client

MAX_CHAPTERS = 8
MAX_UNITS_PER_CHAPTER = 8
MAX_INPUT_CHARS = 12000
MIN_DIFFICULTY = 1
MAX_DIFFICULTY = 5

INSTRUCTIONS = """你是一名严谨的课程设计助手。请根据给定的学习资料，设计一棵可以直接交给老师审阅的课程知识树草稿。
只输出 JSON，不要任何解释、不要 Markdown 代码块。
结构固定为：
{
  "chapters": [
    {
      "title": "章标题",
      "summary": "一句话摘要",
      "difficulty": 2,
      "units": [
        {
          "key": "u1",
          "title": "知识点标题",
          "summary": "一句话摘要",
          "content_md": "Markdown 正文",
          "difficulty": 3,
          "prerequisites": ["u1"],
          "locator": "第 3–11 页"
        }
      ]
    }
  ]
}
要求：
1. 章数 2-5 章，每章 2-6 个知识点；资料内容不足时宁可少生成，不要凑数或把一个概念拆成多条重复知识点；知识点必须来自资料，不要编造资料中没有的概念。
2. 每个知识点 key 全局唯一，按出现顺序使用 u1、u2、u3…；prerequisites 只能引用排在你前面、已经出现过的 key，不能引用自己或后面的 key；没有先修就给 []。
3. difficulty 为 1-5 的整数（1 最简单，5 最难），根据概念抽象程度和前置知识判断；章的 difficulty 取本章平均难度。不要全部填同一个数。
4. locator 必须从资料里的定位标记摘取，如 "第 3–11 页"、"00:03:20–00:06:10"；写覆盖该知识点的最小可靠范围；找不到可靠定位就填 ""，绝不能编造页码或时间。
5. content_md 用 Markdown 写 4-10 句清晰讲解，包含核心结论、原因或步骤，必要时补充一个小例子或易错点；不要重复标题，不要写“本知识点…”。
6. 标题、摘要使用中文（与资料语言一致）；summary 一句话说清学完能做什么。
7. 优先整理核心概念、方法、区别、步骤、例子；不要按页码机械照抄。
"""


class GenerationFailed(ServiceError):
    code = "GENERATION_FAILED"
    default_detail = "模型生成失败，请稍后重试"


class DraftUnit(BaseModel):
    key: str = ""
    title: str = Field(min_length=1, max_length=120)
    summary: str = ""
    content_md: str = ""
    difficulty: int = 2
    prerequisites: list[str] = Field(default_factory=list)
    locator: str = ""

    @field_validator("key", "locator", mode="before")
    @classmethod
    def _coerce_text(cls, value: object) -> str:
        return value.strip() if isinstance(value, str) else ""

    @field_validator("difficulty", mode="before")
    @classmethod
    def _coerce_difficulty(cls, value: object) -> int:
        try:
            return int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 2

    @field_validator("prerequisites", mode="before")
    @classmethod
    def _coerce_prerequisites(cls, value: object) -> list[str]:
        if isinstance(value, str):
            pieces = value.replace("，", ",").split(",")
            return [piece.strip() for piece in pieces if piece.strip()]
        if isinstance(value, list):
            return [str(item).strip() for item in value if str(item).strip()]
        return []


class DraftChapter(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    summary: str = ""
    difficulty: int = 2
    units: list[DraftUnit] = Field(default_factory=list)

    @field_validator("difficulty", mode="before")
    @classmethod
    def _coerce_difficulty(cls, value: object) -> int:
        try:
            return int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 2


class DraftTree(BaseModel):
    chapters: list[DraftChapter] = Field(default_factory=list)


def _clamp_difficulty(value: int) -> int:
    return max(MIN_DIFFICULTY, min(MAX_DIFFICULTY, value))


def _extract_json(text: str) -> str:
    """容忍模型输出 ```json 代码块或前后废话，尽量抠出 JSON 对象。"""
    text = text.strip()
    if text.startswith("```"):
        lines = text.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        text = "\n".join(lines).strip()

    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        text = text[start : end + 1]
    return text


def parse_draft(text: str) -> DraftTree:
    """把模型返回的文本解析成 DraftTree，并清理 key / 先修 / 难度。

    - 缺失或重复的 key 自动补成 c{章}u{知识点}，避免引用错位；
    - 先修只保留引用「更早出现」的 key，未知、后续或自己的引用一律丢弃；
    - difficulty 超出 1-5 时截断，不因一个字段让整次生成失败。
    """
    try:
        tree = DraftTree.model_validate(json.loads(_extract_json(text)))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise GenerationFailed(f"模型返回的格式不对：{exc}") from exc

    tree.chapters = tree.chapters[:MAX_CHAPTERS]
    seen_keys: set[str] = set()
    for chapter_index, chapter in enumerate(tree.chapters, start=1):
        chapter.difficulty = _clamp_difficulty(chapter.difficulty)
        chapter.units = chapter.units[:MAX_UNITS_PER_CHAPTER]
        for unit_index, unit in enumerate(chapter.units, start=1):
            token = unit.key.strip()
            if not token or token in seen_keys:
                candidate = f"u{chapter_index}-{unit_index}"
                suffix = 2
                while candidate in seen_keys:
                    candidate = f"u{chapter_index}-{unit_index}-{suffix}"
                    suffix += 1
                token = candidate
            unit.key = token
            unit.difficulty = _clamp_difficulty(unit.difficulty)
            unit.prerequisites = list(
                dict.fromkeys(
                    ref.strip()
                    for ref in unit.prerequisites
                    if isinstance(ref, str) and ref.strip() in seen_keys
                )
            )
            seen_keys.add(token)
    return tree


async def generate_tree(markdown: str, *, title: str) -> DraftTree:
    """调用模型生成知识树草稿。测试里可 monkeypatch 这个函数。"""
    content = markdown[:MAX_INPUT_CHARS]
    model = settings.generation_model.strip() or settings.openai_model
    try:
        # 生成是「可失败、可重试」的辅助步骤：不自动重试；超时由配置控制，
        # 避免密钥无效/网络不通时无限卡住后台任务和前端请求。
        response = await client.with_options(
            max_retries=0, timeout=float(settings.generation_timeout_seconds)
        ).responses.create(
            model=model,
            instructions=INSTRUCTIONS,
            input=f"资料标题：{title}\n\n资料正文：\n{content}",
        )
    except Exception as exc:  # noqa: BLE001 - 模型/网络错误统一转业务错误
        raise GenerationFailed(f"调用模型失败：{exc}") from exc

    return parse_draft(response.output_text or "")
