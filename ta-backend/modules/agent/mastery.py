"""学情闭环：掌握度查询、后端评估规则与落库。

设计原则（见 PPT-Helper/decks/agent.md 迭代二）：聊天历史 ≠ 掌握知识。
模型只通过 Structured Outputs 给出「判定 + 评语」，最终是否升级、升几级由本模块
的确定性规则决定，绝不接受模型直接写入 level=5 这类无约束指令。
"""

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


def get_mastery(db: Session, user_id: int, node_id: int) -> AgentMastery | None:
    """按 (用户, 知识点) 取掌握度记录；不跨用户。"""
    return db.exec(
        select(AgentMastery).where(
            AgentMastery.user_id == user_id,
            AgentMastery.node_id == node_id,
        )
    ).first()


def mastery_text(db: Session, user_id: int, node_id: int | None) -> str | None:
    """生成注入提示词的学情文本；没有评估记录时返回 None，不制造噪音。"""
    if node_id is None:
        return None
    row = get_mastery(db, user_id, node_id)
    if row is None or row.evaluations == 0:
        return None
    verdict = VERDICT_LABELS.get(row.last_verdict, "未评估")
    label = MASTERY_LABELS.get(row.level, "未评估")
    return (
        f"当前知识点掌握度：{row.level}/5（{label}）；"
        f"已完成 {row.evaluations} 次作答评估，上次结果：{verdict}。"
        "请据此调整提示层级：掌握度低时多给方向性提示与例子，高时直接推进或给拓展。"
    )


def apply_evaluation(
    db: Session, user_id: int, node_id: int, verdict: str
) -> AgentMastery:
    """按后端规则更新掌握度：答对最多升 1 级，有误最多降 1 级，部分正确保底 1 级。"""
    if verdict not in VERDICT_LABELS:
        raise ValueError(f"未知判定：{verdict}")

    row = get_mastery(db, user_id, node_id)
    if row is None:
        row = AgentMastery(user_id=user_id, node_id=node_id, level=0, evaluations=0)
    current = row.level
    if verdict == "correct":
        row.level = min(5, current + 1)
    elif verdict == "partial":
        row.level = max(current, 1)
    else:
        row.level = max(0, current - 1)
    row.evaluations += 1
    row.last_verdict = verdict
    row.updated_at = utcnow()
    db.add(row)
    db.commit()
    db.refresh(row)
    return row
