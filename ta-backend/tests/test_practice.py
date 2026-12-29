"""自适应练习测试：错因轨迹、确定性难度校准、校准出题与先修诊断回溯。"""

import asyncio
import json
from unittest.mock import patch

from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

from core.database import get_session
from main import app
from modules.agent import course_bridge, mastery, practice, prompts, service
from modules.agent.models import AgentPractice
from modules.agent.schemas import AgentContext
from modules.auth.models import User
from modules.course.models import Course, CourseStatus, KnowledgeNode, ReviewStatus


class _Response:
    def __init__(self, text: str) -> None:
        self.output_text = text


class _Responses:
    def __init__(self, texts: list[str]) -> None:
        self.texts = list(texts)
        self.last_payload: dict = {}

    async def create(self, **kwargs) -> _Response:
        self.last_payload = kwargs
        return _Response(self.texts.pop(0))


class _Client:
    def __init__(self, texts: list[str]) -> None:
        self.responses = _Responses(texts)


def _seed(engine, existing_uid: int | None = None) -> dict[str, int | str]:
    """在给定引擎里建用户、课程、先修/当前节点与会话；返回 id 集合。"""
    SQLModel.metadata.create_all(engine)
    with Session(engine) as db:
        if existing_uid is None:
            user = User(username="practice_user", password_hash="secret123")
            db.add(user)
        else:
            user = db.get(User, existing_uid)
            assert user is not None
        other = User(username="practice_other", password_hash="x")
        db.add(other)
        db.commit()
        db.refresh(user)
        db.refresh(other)
        course = Course(title="数据结构", owner_id=user.id, status=CourseStatus.PUBLISHED.value)
        draft = Course(title="草稿", owner_id=user.id, status=CourseStatus.DRAFT.value)
        db.add(course)
        db.add(draft)
        db.commit()
        db.refresh(course)
        db.refresh(draft)
        prereq = KnowledgeNode(
            course_id=course.id, title="线性表", review_status=ReviewStatus.APPROVED.value,
            content_md="线性表是元素的有限序列。",
        )
        db.add(prereq)
        db.commit()
        db.refresh(prereq)
        node = KnowledgeNode(
            course_id=course.id, title="数组", review_status=ReviewStatus.APPROVED.value,
            content_md="数组在内存中连续存储，支持按下标随机访问。",
            prerequisites=str(prereq.id),
        )
        hidden = KnowledgeNode(
            course_id=draft.id, title="未发布节点", review_status=ReviewStatus.APPROVED.value,
        )
        db.add(node)
        db.add(hidden)
        db.commit()
        db.refresh(node)
        db.refresh(hidden)
        sid = service.create_session(db, user.id, str(course.id), None)
        other_sid = service.create_session(db, other.id, str(course.id), None)
        return {
            "uid": user.id, "oid": other.id, "cid": course.id,
            "prereq": prereq.id, "node": node.id, "hidden": hidden.id,
            "sid": sid, "other_sid": other_sid,
        }


def _setup():
    engine = create_engine(
        "sqlite://",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )
    ids = _seed(engine)
    return engine, ids


def test_error_trail_and_calibration_rules() -> None:
    """错因标签累加、提示层级升降、提示词注入与难度确定性校准。"""
    engine, ids = _setup()
    try:
        with Session(engine) as db:
            uid, nid = ids["uid"], ids["node"]
            assert practice.calibrate_difficulty(None)[0] == 1

            row = mastery.apply_evaluation(
                db, uid, nid, "incorrect", "把数组和链表混淆", "概念混淆"
            )
            assert (row.level, row.hint_level, row.evaluations) == (0, 1, 1)
            assert mastery.parse_error_tags(row) == [{"tag": "概念混淆", "count": 1}]
            text = mastery.mastery_text(db, uid, nid) or ""
            assert "把数组和链表混淆" in text
            assert "提示层级 1" in text
            assert practice.calibrate_difficulty(row)[0] == 1

            row = mastery.apply_evaluation(
                db, uid, nid, "partial", "漏了随机访问", "步骤不完整"
            )
            assert (row.level, row.hint_level) == (1, 2)
            assert {item["tag"] for item in mastery.parse_error_tags(row)} == {
                "概念混淆", "步骤不完整"
            }

            row = mastery.apply_evaluation(db, uid, nid, "correct")
            assert (row.level, row.hint_level, row.last_misconception) == (2, 1, "")
            # 答对不抹除历史错因轨迹
            assert len(mastery.parse_error_tags(row)) == 2
            assert practice.calibrate_difficulty(row)[0] == 2

            row.level = 3
            row.last_verdict = "correct"
            row.error_tags = "[]"
            db.add(row)
            db.commit()
            assert practice.calibrate_difficulty(row)[0] == 3

            # 未消化错因会把难度降一级
            row.last_verdict = "incorrect"
            row.last_misconception = "边界条件没考虑"
            db.add(row)
            db.commit()
            level, reason = practice.calibrate_difficulty(row)
            assert level == 2
            assert "降一级" in reason
    finally:
        engine.dispose()


def test_generate_practice_persists_and_isolates() -> None:
    """出题按确定性难度落库，会话归属不匹配直接拒绝。"""
    engine, ids = _setup()
    try:
        fake = _Client([
            json.dumps({
                "question": "数组为什么支持 O(1) 随机访问？",
                "focus": "连续存储与下标寻址",
                "teaching_intent": "检验基础概念",
            }, ensure_ascii=False)
        ])
        with (
            patch.object(course_bridge, "enging", engine),
            patch.object(service, "client", fake),
            Session(engine) as db,
        ):
            question = asyncio.run(
                practice.generate_practice(db, ids["sid"], ids["uid"], ids["node"])
            )
            assert question.difficulty == 1
            assert question.question == "数组为什么支持 O(1) 随机访问？"
            assert "尚无作答记录" in question.calibration_reason
            assert "数组在内存中连续存储" in fake.responses.last_payload["input"]

            row = db.exec(select(AgentPractice).where(AgentPractice.id == question.id)).first()
            assert row is not None and row.status == "pending"
            assert row.user_id == ids["uid"]

            try:
                asyncio.run(
                    practice.generate_practice(db, ids["sid"], ids["oid"], ids["node"])
                )
                raise AssertionError("跨用户会话应被拒绝")
            except service.AgentSessionNotFound:
                pass
    finally:
        engine.dispose()


def test_evaluate_remediation_and_practice_answer() -> None:
    """答错后回溯薄弱先修；先修达标时改为确认题建议，并回写练习状态。"""
    engine, ids = _setup()
    try:
        with patch.object(course_bridge, "enging", engine), Session(engine) as db:
            sid, uid, nid, prereq = ids["sid"], ids["uid"], ids["node"], ids["prereq"]
            mastery.apply_evaluation(db, uid, prereq, "incorrect", "序列边界不清", "概念混淆")
            fake = _Client([
                json.dumps({
                    "question": "数组如何存储？",
                    "focus": "连续存储",
                    "teaching_intent": "基础概念",
                }, ensure_ascii=False),
                json.dumps({
                    "verdict": "incorrect",
                    "feedback": "数组是连续存储，不是链式存储。",
                    "misconception": "把数组的连续存储误认为链式存储",
                    "error_tag": "概念混淆",
                }, ensure_ascii=False),
            ])
            with patch.object(service, "client", fake):
                generated = asyncio.run(practice.generate_practice(db, sid, uid, nid))
                result = asyncio.run(
                    service.evaluate_practice(
                        db, sid, uid, nid,
                        "数组如何存储？", "链表那样用指针串联", generated.id,
                    )
                )
            assert result.verdict == "incorrect"
            assert result.level == 0
            assert result.hint_level == 1
            assert result.error_tags == [{"tag": "概念混淆", "count": 1}]
            assert not result.remediation.confirmation_needed
            assert [item.title for item in result.remediation.weak_prerequisites] == ["线性表"]

            practice_row = db.exec(
                select(AgentPractice).where(AgentPractice.id == generated.id)
            ).first()
            assert practice_row is not None
            assert practice_row.status == "answered"
            assert practice_row.verdict == "incorrect"
            assert practice_row.answered_at is not None

            # 把先修补到达标后，再次答错只建议确认题，不盲目回溯
            mastery.apply_evaluation(db, uid, prereq, "correct")
            mastery.apply_evaluation(db, uid, prereq, "correct")
            mastery.apply_evaluation(db, uid, prereq, "correct")
            rem = practice.diagnose_remediation(db, uid, nid, "incorrect")
            assert rem.confirmation_needed
            assert rem.weak_prerequisites == []

            diag = practice.get_diagnosis(db, uid, nid)
            assert diag.level == 0
            assert diag.last_misconception == "把数组的连续存储误认为链式存储"
            assert diag.prerequisites[0].title == "线性表"
            assert diag.pending_question is None
            ctx = AgentContext(user_id=uid, run_id="r", course_id=str(ids["cid"]), unit_id=str(nid))
            assert "上次错因" in (prompts.build_teacher_prompt(ctx, db) or "")
    finally:
        engine.dispose()


def test_diagnosis_and_generate_endpoints(client, auth) -> None:
    """HTTP 契约：鉴权、诊断只读视图与出题接口都按真实数据工作。"""
    assert client.get("/learner/diagnosis/1").status_code == 401
    headers = auth("practice_api")
    engine = _test_engine()
    ids = _seed(engine, existing_uid=1)
    fake = _Client([
        json.dumps({
            "question": "连续存储为什么能 O(1) 访问？",
            "focus": "下标寻址",
            "teaching_intent": "针对漏点出题",
        }, ensure_ascii=False)
    ])
    with patch.object(course_bridge, "enging", engine), patch.object(service, "client", fake):
        with _test_session() as db:
            row = mastery.apply_evaluation(
                db, ids["uid"], ids["node"], "partial", "漏了下标寻址", "步骤不完整"
            )
            assert row.level == 1

        diag = client.get(f"/learner/diagnosis/{ids['node']}", headers=headers)
        assert diag.status_code == 200
        body = diag.json()
        assert body["title"] == "数组"
        assert body["level"] == 1
        assert body["hint_level"] == 1
        assert body["last_misconception"] == "漏了下标寻址"
        assert body["error_tags"][0]["tag"] == "步骤不完整"
        assert [item["title"] for item in body["prerequisites"]] == ["线性表"]

        # 草稿课程节点不可诊断
        assert client.get(f"/learner/diagnosis/{ids['hidden']}", headers=headers).status_code == 404

        resp = client.post(
            f"/agent/sessions/{ids['sid']}/practice/generate",
            json={"node_id": ids["node"]},
            headers=headers,
        )
    assert resp.status_code == 200
    assert resp.json()["difficulty"] == 1
    assert resp.json()["question"] == "连续存储为什么能 O(1) 访问？"


def _test_session():
    return next(app.dependency_overrides[get_session]())


def _test_engine():
    with _test_session() as session:
        return session.get_bind()
