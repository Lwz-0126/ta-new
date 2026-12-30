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


def test_learner_mastery_scoped_by_course(client, auth) -> None:
    """按课程查看多维评估时，另一门课的掌握度不会混入分数。"""
    headers = auth("mastery_scope")

    with _test_session() as db:
        course_a = Course(title="数据结构", owner_id=1, status=CourseStatus.PUBLISHED.value)
        course_b = Course(title="操作系统", owner_id=1, status=CourseStatus.PUBLISHED.value)
        draft = Course(title="私有草稿", owner_id=1, status=CourseStatus.DRAFT.value)
        db.add_all([course_a, course_b, draft])
        db.commit()

        node_a = KnowledgeNode(
            course_id=course_a.id, title="数组", order_index=0,
            review_status=ReviewStatus.APPROVED.value,
        )
        node_b = KnowledgeNode(
            course_id=course_b.id, title="进程", order_index=0,
            review_status=ReviewStatus.APPROVED.value,
        )
        node_draft = KnowledgeNode(
            course_id=draft.id, title="未发布", order_index=0,
            review_status=ReviewStatus.APPROVED.value,
        )
        db.add_all([node_a, node_b, node_draft])
        db.commit()

        # 当前用户 id=1：数据结构 level=1，操作系统 level=5
        db.add_all([
            AgentMastery(user_id=1, node_id=node_a.id, level=1, evaluations=1),
            AgentMastery(user_id=1, node_id=node_b.id, level=5, evaluations=4),
        ])
        db.commit()
        ids = (course_a.id, course_b.id, draft.id)

    all_scores = [item["score"] for item in client.get("/learner/mastery", headers=headers).json()]
    assert all_scores == [100, 50, 50, 50, 50]

    a_scores = [
        item["score"]
        for item in client.get(f"/learner/mastery?course_id={ids[0]}", headers=headers).json()
    ]
    assert a_scores == [100, 0, 0, 0, 0]

    b_scores = [
        item["score"]
        for item in client.get(f"/learner/mastery?course_id={ids[1]}", headers=headers).json()
    ]
    assert b_scores == [100, 100, 100, 100, 100]

    # 草稿课程：所有者可看（无评估记录返回 null），其他用户 400
    assert client.get(f"/learner/mastery?course_id={ids[2]}", headers=headers).json() is None
    other_headers = auth("mastery_other")
    assert client.get(f"/learner/mastery?course_id={ids[2]}", headers=other_headers).status_code == 400
    assert client.get("/learner/mastery?course_id=abc", headers=headers).status_code == 400


def test_learner_mastery_all_scope_uses_same_visibility_as_course_scope(client, auth) -> None:
    """全部课程口径与单课程口径共用可见性 + 已确认节点过滤，不混入脏记录。"""
    headers = auth("mastery_all_scope")

    with _test_session() as db:
        published = Course(title="已发布", owner_id=1, status=CourseStatus.PUBLISHED.value)
        own_draft = Course(title="我的草稿", owner_id=1, status=CourseStatus.DRAFT.value)
        other_draft = Course(title="他人草稿", owner_id=999, status=CourseStatus.DRAFT.value)
        db.add_all([published, own_draft, other_draft])
        db.commit()

        node_ok = KnowledgeNode(
            course_id=published.id, title="已确认单元", order_index=0,
            review_status=ReviewStatus.APPROVED.value,
        )
        node_unapproved = KnowledgeNode(
            course_id=published.id, title="待审单元", order_index=1,
            review_status=ReviewStatus.DRAFT.value,
        )
        node_own_draft = KnowledgeNode(
            course_id=own_draft.id, title="草稿课程单元", order_index=0,
            review_status=ReviewStatus.APPROVED.value,
        )
        node_other_draft = KnowledgeNode(
            course_id=other_draft.id, title="他人课程单元", order_index=0,
            review_status=ReviewStatus.APPROVED.value,
        )
        db.add_all([node_ok, node_unapproved, node_own_draft, node_other_draft])
        db.commit()

        db.add_all([
            AgentMastery(user_id=1, node_id=node_ok.id, level=5, evaluations=4),
            AgentMastery(user_id=1, node_id=node_own_draft.id, level=1, evaluations=1),
            # 以下三条都不应计入任何评估口径
            AgentMastery(user_id=1, node_id=node_unapproved.id, level=1, evaluations=1),
            AgentMastery(user_id=1, node_id=node_other_draft.id, level=1, evaluations=1),
            AgentMastery(user_id=1, node_id=999999, level=1, evaluations=1),
        ])
        db.commit()
        published_id, own_draft_id = published.id, own_draft.id

    all_scores = [item["score"] for item in client.get("/learner/mastery", headers=headers).json()]
    assert all_scores == [100, 50, 50, 50, 50]

    published_scores = [
        item["score"]
        for item in client.get(f"/learner/mastery?course_id={published_id}", headers=headers).json()
    ]
    assert published_scores == [100, 100, 100, 100, 100]

    draft_scores = [
        item["score"]
        for item in client.get(f"/learner/mastery?course_id={own_draft_id}", headers=headers).json()
    ]
    assert draft_scores == [100, 0, 0, 0, 0]
