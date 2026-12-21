"""用大模型把「资料正文」草拟成一棵知识树。

边界：
- 只产出草稿（调用方统一落成 review_status=draft），人必须逐条确认；
- 模型可能多给/乱给，这里做 JSON 提取、Pydantic 校验、数量截断；
- 任何模型错误都转成 GenerationFailed，由全局处理器转成 400。
"""

import json

from pydantic import BaseModel, Field, ValidationError

from core.config import settings
from core.errors import ServiceError
from core.llm import client

MAX_CHAPTERS = 8
MAX_UNITS_PER_CHAPTER = 8
MAX_INPUT_CHARS = 12000

INSTRUCTIONS = """你是一名课程设计助手。请根据给定的学习资料，整理出一棵"课程知识树"的草稿。
要求：
1. 只输出 JSON，不要任何解释、不要 Markdown 代码块。
2. 结构固定为：
{"chapters":[{"title":"章标题","summary":"一句话摘要","units":[{"title":"知识点标题","summary":"一句话摘要","content_md":"Markdown 正文"}]}]}
3. 章数为 2-4 章，每章 2-5 个知识点；知识点必须来自资料内容，不要编造资料里没有的概念。
4. content_md 用 Markdown 写 3-8 句讲解，不要重复标题。
5. 所有标题、摘要使用中文（与资料语言一致）；不要输出先修关系、难度、资料链接。
"""


class GenerationFailed(ServiceError):
    code = "GENERATION_FAILED"
    default_detail = "模型生成失败，请稍后重试"


class DraftUnit(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    summary: str = ""
    content_md: str = ""


class DraftChapter(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    summary: str = ""
    units: list[DraftUnit] = Field(default_factory=list)


class DraftTree(BaseModel):
    chapters: list[DraftChapter] = Field(default_factory=list)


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
    """把模型返回的文本解析成 DraftTree，并截断到合理规模。"""
    try:
        tree = DraftTree.model_validate(json.loads(_extract_json(text)))
    except (json.JSONDecodeError, ValidationError) as exc:
        raise GenerationFailed(f"模型返回的格式不对：{exc}") from exc

    tree.chapters = tree.chapters[:MAX_CHAPTERS]
    for chapter in tree.chapters:
        chapter.units = chapter.units[:MAX_UNITS_PER_CHAPTER]
    return tree


async def generate_tree(markdown: str, *, title: str) -> DraftTree:
    """调用模型生成知识树草稿。测试里可 monkeypatch 这个函数。"""
    content = markdown[:MAX_INPUT_CHARS]
    try:
        # 生成是「可失败、可重试」的辅助步骤：不自动重试，单次最多 90 秒，
        # 避免密钥无效/网络不通时卡住后台任务和前端请求。
        response = await client.with_options(max_retries=0, timeout=90.0).responses.create(
            model=settings.openai_model,
            instructions=INSTRUCTIONS,
            input=f"资料标题：{title}\n\n资料正文：\n{content}",
        )
    except Exception as exc:  # noqa: BLE001 - 模型/网络错误统一转业务错误
        raise GenerationFailed(f"调用模型失败：{exc}") from exc

    return parse_draft(response.output_text or "")
