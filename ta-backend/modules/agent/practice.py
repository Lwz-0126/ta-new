"""自适应练习：确定性难度校准、题目生成与先修诊断回溯。

对应前沿方向的「难度校准出题 + 诊断→练习→再诊断」闭环：
- 难度不交给模型拍脑袋：由掌握度等级、上次判定和未消化错因确定性算出；
- 模型只负责按给定难度与课程正文写出题目和聚焦错因，并以 Structured Outputs 落库；
- 答错后沿先修依赖图找薄弱前置节点；若先修都达标，则先用确认题排除偶然失误，
  避免「一错就盲目回退」。
"""

import asyncio
import json
import logging
import re
import uuid

from openai import OpenAIError
from pydantic import BaseModel, Field, ValidationError
from sqlmodel import Session, select

from core.config import settings
from modules.agent import course_bridge, mastery
from modules.agent.models import AgentMastery, AgentPractice, AgentSession, utcnow
from modules.agent.schemas import (
    PracticeDiagnosis,
    PracticePrerequisite,
    PracticeQuestion,
    PracticeRemediation,
)

logger = logging.getLogger(__name__)

DIFFICULTY_LABELS = {
    1: "基础概念（回忆、辨析与关键特征）",
    2: "思路应用（举例、步骤推导与场景判断）",
    3: "综合迁移（对比、边界条件与综合解题）",
}

_PRACTICE_GEN_SCHEMA = {
    "type": "object",
    "properties": {
        "question": {"type": "string"},
        "focus": {"type": "string"},
        "teaching_intent": {"type": "string"},
    },
    "required": ["question", "focus", "teaching_intent"],
    "additionalProperties": False,
}

_PRACTICE_GEN_INSTRUCTIONS = """你是计算机课程助教，负责按指定难度出一道自测题。
要求：
1. 题目必须严格基于给定的知识点正文，不编造正文里没有的定义、术语或例题；
2. 只出一道题，不附答案、解析或提示；
3. 难度严格匹配「目标难度」描述，聚焦「本次重点」（如有上次错因则针对它）；
4. 用中文，不超过 200 字，题面清晰可作答；
5. focus 用一句话说明这道题要检验什么；teaching_intent 用一句话说明为什么出这个难度。
只输出符合给定 JSON Schema 的对象，不要输出其他文字或 Markdown。"""


class GeneratedQuestion(BaseModel):
    """模型 Structured Outputs 的出题结果；难度由后端覆盖，模型无权决定。"""

    question: str = Field(min_length=1, max_length=1_000)
    focus: str = ""
    teaching_intent: str = ""


def calibrate_difficulty(row: AgentMastery | None) -> tuple[int, str]:
    """按掌握度与错因确定性计算难度 1-3，并给出可解释的校准理由。"""
    if row is None or row.evaluations == 0:
        return 1, "尚无作答记录，从基础概念题摸底"
    level = row.level
    base = 1 if level <= 1 else (2 if level == 2 else 3)
    unresolved = row.last_verdict != "correct" and bool(
        row.last_misconception or mastery.parse_error_tags(row)
    )
    if unresolved:
        verdict = mastery.VERDICT_LABELS.get(row.last_verdict, "未通过")
        return (
            max(1, base - 1),
            f"上次判定「{verdict}」且存在未消化错因，降一级聚焦巩固",
        )
    if row.last_verdict == "correct" and row.hint_level == 0 and level >= 4:
        return 3, "连续答对且提示层级已降至 0，出综合迁移题"
    label = mastery.MASTERY_LABELS.get(level, "未评估")
    return base, f"按当前掌握度 {level}/5（{label}）匹配难度 {base}"


def _parse_generated(raw: str) -> GeneratedQuestion:
    text = (raw or "").strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.MULTILINE).strip()
    try:
        return GeneratedQuestion.model_validate(json.loads(text))
    except (ValueError, ValidationError) as exc:
        from modules.agent import service

        logger.warning("校准出题输出无法解析：%s", service._redact(str(exc)))
        raise service.AgentModelError("出题返回格式不正确，请重试") from exc


def _to_question(row: AgentPractice) -> PracticeQuestion:
    return PracticeQuestion(
        id=row.id,
        node_id=row.node_id,
        course_id=row.course_id,
        question=row.question,
        difficulty=row.difficulty,
        focus=row.focus,
        calibration_reason=row.calibration_reason,
    )


async def generate_practice(
    db: Session,
    session_id: str,
    user_id: int,
    node_id: int,
    difficulty: int | None = None,
) -> PracticeQuestion:
    """生成一道按当前学情校准的题目并落库；难度由后端确定性决定。"""
    from modules.agent import service

    session_row = db.exec(
        select(AgentSession).where(
            AgentSession.id == session_id, AgentSession.user_id == user_id
        )
    ).first()
    if session_row is None:
        raise service.AgentSessionNotFound()

    with course_bridge.read_session() as check:
        title = course_bridge.visible_node_title(check, node_id)
        body = course_bridge.visible_node_content(check, node_id)
    if title is None:
        raise service.AgentPracticeNodeNotFound()

    row = mastery.get_mastery(db, user_id, node_id)
    auto_difficulty, reason = calibrate_difficulty(row)
    if difficulty is not None:
        target, reason = difficulty, f"教师指定难度 {difficulty}（自动校准为 {auto_difficulty}）"
    else:
        target = auto_difficulty
    tags = mastery.parse_error_tags(row)
    focus = (row.last_misconception if row else "") or (
        "、".join(str(item["tag"]) for item in tags[:2]) if tags else title
    )

    instructions = (
        _PRACTICE_GEN_INSTRUCTIONS
        + f"\n目标难度：{target} · {DIFFICULTY_LABELS[target]}"
        + f"\n本次重点：{focus}"
    )
    payload = {
        "model": service._resolve_model(None),
        "instructions": instructions,
        "input": f"知识点：{title}\n课程正文：\n{body or '（暂无正文，仅依据标题出一道基础辨析题）'}",
        "text": {
            "format": {
                "type": "json_schema",
                "name": "practice_generation",
                "strict": True,
                "schema": _PRACTICE_GEN_SCHEMA,
            }
        },
        "store": False,
        "stream": False,
    }
    try:
        async with asyncio.timeout(settings.agent_evaluate_timeout_seconds):
            resp = await service.client.responses.create(**payload)
    except TimeoutError as exc:
        raise service.AgentModelTimeoutError() from exc
    except OpenAIError as exc:
        raise service._model_error_for(exc) from exc

    generated = _parse_generated(getattr(resp, "output_text", "") or "")
    practice = AgentPractice(
        id=uuid.uuid4().hex,
        user_id=user_id,
        session_id=session_id,
        node_id=node_id,
        course_id=session_row.course_id,
        question=generated.question.strip()[:1_000],
        difficulty=target,
        focus=generated.focus.strip()[:300] or focus,
        calibration_reason=reason + (f"；{generated.teaching_intent.strip()[:150]}" if generated.teaching_intent else ""),
        status="pending",
        created_at=utcnow(),
    )
    db.add(practice)
    db.commit()
    db.refresh(practice)
    return _to_question(practice)


def record_practice_answer(
    db: Session,
    practice_id: str,
    session_id: str,
    user_id: int,
    node_id: int,
    answer: str,
    verdict: str,
    misconception: str,
) -> AgentPractice | None:
    """把作答与评估结果回写到该次校准练习；归属不匹配时返回 None。"""
    row = db.exec(
        select(AgentPractice).where(
            AgentPractice.id == practice_id,
            AgentPractice.user_id == user_id,
            AgentPractice.session_id == session_id,
            AgentPractice.node_id == node_id,
        )
    ).first()
    if row is None:
        return None
    row.answer = answer
    row.verdict = verdict
    row.misconception = misconception
    row.status = "answered"
    row.answered_at = utcnow()
    db.add(row)
    db.commit()
    db.refresh(row)
    return row


def diagnose_remediation(
    db: Session, user_id: int, node_id: int, verdict: str
) -> PracticeRemediation:
    """答错/部分正确后沿先修图回溯；先修都达标则建议确认题排除偶然失误。"""
    if verdict == "correct":
        return PracticeRemediation()

    with course_bridge.read_session() as check:
        prereqs = course_bridge.prerequisite_nodes(check, node_id)
    weak: list[PracticePrerequisite] = []
    for prereq_id, title in prereqs:
        row = mastery.get_mastery(db, user_id, prereq_id)
        level = row.level if row else 0
        reason = ""
        if row is None or row.evaluations == 0:
            reason = "尚未评估"
        elif level < 3:
            reason = f"掌握度 {level}/5（{mastery.MASTERY_LABELS.get(level, '未评估')}）"
        elif row.last_verdict in ("incorrect", "partial"):
            reason = "近期作答有错因记录"
        if reason:
            weak.append(
                PracticePrerequisite(node_id=prereq_id, title=title, level=level, reason=reason)
            )

    if weak:
        names = "、".join(item.title for item in weak[:3])
        return PracticeRemediation(
            suggestion=f"建议先回溯补强前置知识点：{names}，再重新尝试本题。",
            confirmation_needed=False,
            weak_prerequisites=weak,
        )
    return PracticeRemediation(
        suggestion="先修知识点均已达标，这次更可能是偶然失误；建议先用一道更基础的确认题复核，再决定是否回溯。",
        confirmation_needed=True,
        weak_prerequisites=[],
    )


def get_diagnosis(db: Session, user_id: int, node_id: int) -> PracticeDiagnosis:
    """组装单知识点的错因轨迹、先修状态与待答校准题，供页面展示。"""
    with course_bridge.read_session() as check:
        title = course_bridge.visible_node_title(check, node_id)
        prereqs = course_bridge.prerequisite_nodes(check, node_id)
    if title is None:
        from modules.agent import service

        raise service.AgentPracticeNodeNotFound()

    row = mastery.get_mastery(db, user_id, node_id)
    levels = {
        prereq_id: mastery.get_mastery(db, user_id, prereq_id)
        for prereq_id, _ in prereqs
    }
    prereq_items: list[PracticePrerequisite] = []
    for prereq_id, prereq_title in prereqs:
        p_row = levels[prereq_id]
        level = p_row.level if p_row else 0
        if p_row is None or p_row.evaluations == 0:
            reason = "尚未评估"
        elif level < 3:
            reason = f"掌握度 {level}/5"
        elif p_row.last_verdict in ("incorrect", "partial"):
            reason = "近期作答有错因记录"
        else:
            reason = "已达标"
        prereq_items.append(
            PracticePrerequisite(node_id=prereq_id, title=prereq_title, level=level, reason=reason)
        )

    pending = db.exec(
        select(AgentPractice)
        .where(
            AgentPractice.user_id == user_id,
            AgentPractice.node_id == node_id,
            AgentPractice.status == "pending",
        )
        .order_by(AgentPractice.created_at.desc())  # type: ignore[union-attr]
        .limit(1)
    ).first()

    return PracticeDiagnosis(
        node_id=node_id,
        title=title,
        level=row.level if row else 0,
        level_label=mastery.MASTERY_LABELS.get(row.level if row else 0, "未评估"),
        evaluations=row.evaluations if row else 0,
        last_verdict=row.last_verdict if row else "",
        error_tags=mastery.parse_error_tags(row),
        last_misconception=row.last_misconception if row else "",
        hint_level=row.hint_level if row else 0,
        last_answer_at=row.last_answer_at.isoformat() if row and row.last_answer_at else None,
        prerequisites=prereq_items,
        pending_question=_to_question(pending) if pending else None,
    )
