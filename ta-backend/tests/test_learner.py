"""学情诊断只读接口测试：课程进度、掌握维度与近期历程都来自真实数据。"""

from datetime import UTC, datetime

from core.database import get_session
from main import app
from modules.agent.models import AgentMastery, AgentMessage, AgentRun, AgentSession
from modules.course.models import Course, CourseStatus, KnowledgeNode, ReviewStatus


def _test_session():
    """取 conftest 覆盖后的请求级 Session（不要直接用全局 enging 的内存库）。"""
    return next(app.dependency_overrides[get_session]())


def test_learner_progress_requires_auth(client) -> None:
    assert client.get("/learner/progress").status_code == 401
    assert client.get("/learner/mastery").status_code == 401
    assert client.get("/learner/activity").status_code == 401


def test_learner_progress_uses_real_mastery_and_hides_drafts(client, auth) -> None:
    owner = auth("learner_owner")
    student = auth("learner_student")

    with _test_session() as db:
        published = Course(title="已发布课程", owner_id=1, status=CourseStatus.PUBLISHED.value)
        draft = Course(title="草稿课程", owner_id=1, status=CourseStatus.DRAFT.value)
        db.add(published)
        db.add(draft)
        db.commit()
        db.refresh(published)
        db.refresh(draft)
        published_id, draft_id = published.id, draft.id

        chapter = KnowledgeNode(
            course_id=published_id, title="第 1 章", order_index=0,
            review_status=ReviewStatus.APPROVED.value,
        )
        db.add(chapter)
        db.commit()
        db.refresh(chapter)
        unit_a = KnowledgeNode(
            course_id=published_id, parent_id=chapter.id, title="数组", order_index=0,
            review_status=ReviewStatus.APPROVED.value,
        )
        unit_b = KnowledgeNode(
            course_id=published_id, parent_id=chapter.id, title="链表", order_index=1,
            review_status=ReviewStatus.APPROVED.value,
        )
        db.add(unit_a)
        db.add(unit_b)
        db.commit()
        db.refresh(unit_a)
        db.refresh(unit_b)
        unit_a_id, unit_b_id = unit_a.id, unit_b.id

        # 学生 id=2：数组 level=4（completed），链表 level=1（in_progress）
        db.add(
            AgentMastery(user_id=2, node_id=unit_a_id, level=4, evaluations=3, last_verdict="correct")
        )
        db.add(
            AgentMastery(user_id=2, node_id=unit_b_id, level=1, evaluations=1, last_verdict="partial")
        )
        # 主人 id=1 的掌握度不能串到学生身上
        db.add(
            AgentMastery(user_id=1, node_id=unit_b_id, level=5, evaluations=5, last_verdict="correct")
        )
        db.commit()

    response = client.get("/learner/progress", headers=student)
    assert response.status_code == 200
    items = response.json()
    assert len(items) == 1
    assert items[0]["title"] == "已发布课程"
    assert items[0]["total_units"] == 2
    assert items[0]["completed_units"] == 1
    assert items[0]["percent"] == 50
    assert [(u["title"], u["status"]) for u in items[0]["units"]] == [
        ("数组", "completed"),
        ("链表", "in_progress"),
    ]

    single = client.get(f"/learner/progress/{published_id}", headers=student)
    assert single.status_code == 200
    assert single.json()["course_id"] == str(published_id)

    # 草稿课程仅所有者可见
    assert client.get(f"/learner/progress/{draft_id}", headers=student).status_code == 400
    assert client.get(f"/learner/progress/{draft_id}", headers=owner).status_code == 200
    assert client.get("/learner/progress/abc", headers=student).status_code == 400

    mastery = client.get("/learner/mastery", headers=student)
    assert mastery.status_code == 200
    scores = mastery.json()
    assert [item["label"] for item in scores] == ["概念理解", "思路跟随", "独立作答", "熟练应用", "讲解输出"]
    assert [item["score"] for item in scores] == [100, 50, 50, 50, 0]


def test_learner_mastery_empty_and_activity_from_real_runs(client, auth) -> None:
    headers = auth("learner_activity")
    assert client.get("/learner/mastery", headers=headers).json() is None
    assert client.get("/learner/activity", headers=headers).json() == []

    with _test_session() as db:
        session = AgentSession(id="sess-1", user_id=1, course_id="1", title="会话")
        db.add(session)
        db.commit()
        db.add(
            AgentMessage(
                id="msg-1", session_id="sess-1", role="user",
                content="数组和链表有什么区别？\n请举例", created_at=datetime.now(UTC),
            )
        )
        db.add(
            AgentRun(
                id="run-1", session_id="sess-1", user_id=1, status="completed",
                model_calls=2, tools_json='["search_course_materials"]',
                duration_ms=1350, created_at=datetime.now(UTC),
            )
        )
        db.commit()

    activity = client.get("/learner/activity", headers=headers).json()
    assert len(activity) == 1
    assert activity[0]["title"] == "数组和链表有什么区别？ 请举例"
    assert "工具 1 次" in activity[0]["detail"]
    assert "模型调用 2 次" in activity[0]["detail"]
    assert "1.4s" in activity[0]["detail"]
    assert activity[0]["when"].startswith("今天 ")
