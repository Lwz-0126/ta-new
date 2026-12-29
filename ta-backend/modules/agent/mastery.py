"""学情闭环：掌握度、错因轨迹、后端评估规则与落库。

设计原则（见 PPT-Helper/decks/agent.md 迭代二）：聊天历史 ≠ 掌握知识。
模型只通过 Structured Outputs 给出「判定 + 评语 + 错因」，最终是否升级、升几级、
提示层级如何调整，全部由本模块的确定性规则决定，绝不接受模型直接写掌握等级。

错因轨迹对应前沿学习者记忆的最小版：除了 level 0-5，还记录高频错因标签、
最近一次具体错因、难度自适应用的提示层级与最近作答时间；下一轮提示词会注入
「上次错因 + 建议提示层级」，让导师针对学生的真实漏洞讲，而不是泛泛重讲。
"""

import json

from sqlmodel import Session, select

from modules.agent.models import AgentMastery, utcnow

MASTERY_LABELS = {
    0: "未评估",
    1: "听过概念",
    2: "能跟思路",
    3: "能独立作答",
    4: "熟练应用",
    5: "能讲给别人",
}

VERDICT_LABELS = {
    "correct": "正确",
    "partial": "部分正确",
    "incorrect": "有误",
}

# 错因标签枚举：Structured Outputs 的 strict schema 用，避免模型自由造标签。
ERROR_TAGS = (
    "概念混淆",
    "边界条件遗漏",
    "复杂度误判",
    "步骤不完整",
    "计算错误",
    "答非所问",
    "无",
)

HINT_LEVEL_LABELS = {
    0: "可直接推进或给结论",
    1: "只点方向，先用问题引导",
    2: "给关键公式或伪代码",
    3: "给完整推导、反例与分步拆解",
}

_MAX_ERROR_TAGS = 5


def get_mastery(db: Session, user_id: int, node_id: int) -> AgentMastery | None:
    """按 (用户, 知识点) 取掌握度记录；不跨用户。"""
    return db.exec(
        select(AgentMastery).where(
            AgentMastery.user_id == user_id,
            AgentMastery.node_id == node_id,
        )
    ).first()


def _load_tags(raw: str | None) -> list[dict[str, object]]:
    """把 error_tags JSON 列解析成 [{tag, count}, ...]；坏数据降级为空列表。"""
    if not raw:
        return []
    try:
        data = json.loads(raw)
    except (ValueError, TypeError):
        return []
    if not isinstance(data, list):
        return []
    return [item for item in data if isinstance(item, dict) and "tag" in item]


def parse_error_tags(row: AgentMastery | None) -> list[dict[str, object]]:
    """对外暴露的错因标签列表。"""
    return _load_tags(row.error_tags if row is not None else None)


def _bump_error_tags(raw: str, tag: str) -> str:
    """按频次累加错因标签，保留前 _MAX_ERROR_TAGS 个；答对不抹除历史轨迹。"""
    tags = _load_tags(raw)
    counts = {str(item["tag"]): int(item.get("count", 0)) for item in tags}
    counts[tag] = counts.get(tag, 0) + 1
    ordered = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))[:_MAX_ERROR_TAGS]
    return json.dumps(
        [{"tag": name, "count": count} for name, count in ordered], ensure_ascii=False
    )


def mastery_text(db: Session, user_id: int, node_id: int | None) -> str | None:
    """生成注入提示词的学情文本；没有评估记录时返回 None，不制造噪音。"""
    if node_id is None:
        return None
    row = get_mastery(db, user_id, node_id)
    if row is None or row.evaluations == 0:
        return None
    verdict = VERDICT_LABELS.get(row.last_verdict, "未评估")
    label = MASTERY_LABELS.get(row.level, "未评估")
    parts = [
        f"当前知识点掌握度：{row.level}/5（{label}）；已完成 {row.evaluations} 次作答评估，上次结果：{verdict}。"
    ]
    if row.last_misconception:
        parts.append(f"上次错因：{row.last_misconception}。")
    tags = parse_error_tags(row)
    if tags:
        summary = "、".join(f"{item['tag']}×{item['count']}" for item in tags)
        parts.append(f"历史高频错因：{summary}。")
    hint = HINT_LEVEL_LABELS.get(row.hint_level, HINT_LEVEL_LABELS[0])
    parts.append(
        f"建议本次从提示层级 {row.hint_level} 开始（{hint}）；"
        "针对上面的具体错因讲，不要重复学生已经掌握的部分，掌握度高时直接推进或给拓展。"
    )
    return "".join(parts)


def apply_evaluation(
    db: Session,
    user_id: int,
    node_id: int,
    verdict: str,
    misconception: str = "",
    error_tag: str = "",
) -> AgentMastery:
    """按后端规则更新掌握度与错因轨迹。

    - 答对最多升 1 级，有误最多降 1 级，部分正确保底 1 级；
    - 答错/部分正确时提示层级上调（更细致），答对时下调（更放手）；
    - 错因标签与具体错因写入轨迹，答对只清空「上次错因」但保留历史标签。
    """
    if verdict not in VERDICT_LABELS:
        raise ValueError(f"未知判定：{verdict}")

    row = get_mastery(db, user_id, node_id)
    if row is None:
        row = AgentMastery(user_id=user_id, node_id=node_id, level=0, evaluations=0)
    current = row.level
    if verdict == "correct":
        row.level = min(5, current + 1)
        row.hint_level = max(0, row.hint_level - 1)
        row.last_misconception = ""
    elif verdict == "partial":
        row.level = max(current, 1)
        row.hint_level = min(3, max(1, row.hint_level + 1))
        row.last_misconception = misconception.strip()[:300]
        if error_tag and error_tag != "无":
            row.error_tags = _bump_error_tags(row.error_tags, error_tag)
    else:
        row.level = max(0, current - 1)
        row.hint_level = min(3, row.hint_level + 1)
        row.last_misconception = misconception.strip()[:300]
        if error_tag and error_tag != "无":
            row.error_tags = _bump_error_tags(row.error_tags, error_tag)

    row.evaluations += 1
    row.last_verdict = verdict
    row.last_answer_at = utcnow()
    row.updated_at = utcnow()
    db.add(row)
    db.commit()
    db.refresh(row)
    return row
