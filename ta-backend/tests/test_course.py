"""课程模块的接口测试：知识树、先修 / 后继、审阅、knowledge.md、删除保护。"""

import time

from fastapi.testclient import TestClient


def create_course(client: TestClient, headers: dict[str, str], title: str = "测试课") -> str:
    response = client.post(
        "/courses",
        headers=headers,
        json={"title": title, "description": "用于测试", "status": "published"},
    )
    assert response.status_code == 200, response.text
    return response.json()["id"]


def create_node(client: TestClient, headers: dict[str, str], course_id: str, **payload) -> dict:
    response = client.post(f"/courses/{course_id}/nodes", headers=headers, json=payload)
    assert response.status_code == 200, response.text
    return response.json()


def test_tree_has_chapter_and_unit_kinds(client, auth):
    headers = auth()
    course_id = create_course(client, headers)

    chapter = create_node(client, headers, course_id, title="第 1 章 线性结构", summary="章摘要")
    create_node(
        client,
        headers,
        course_id,
        title="数组与链表",
        parent_id=chapter["id"],
        content_md="正文",
    )
    create_node(
        client,
        headers,
        course_id,
        title="栈与队列",
        parent_id=chapter["id"],
        content_md="正文",
    )

    detail = client.get(f"/courses/{course_id}", headers=headers).json()
    assert detail["status"] == "published"
    assert detail["tree"][0]["kind"] == "chapter"
    assert {child["kind"] for child in detail["tree"][0]["children"]} == {"unit"}

    listing = client.get("/courses", headers=headers).json()
    assert listing[0]["unit_count"] == 2


def test_unit_detail_links_prerequisites_and_successors(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    chapter = create_node(client, headers, course_id, title="第 1 章")

    first = create_node(client, headers, course_id, title="数组", parent_id=chapter["id"])
    second = create_node(
        client,
        headers,
        course_id,
        title="链表",
        parent_id=chapter["id"],
        prerequisites=first["id"],
    )

    second_detail = client.get(
        f"/courses/{course_id}/units/{second['id']}", headers=headers
    ).json()
    assert second_detail["prerequisites"] == [first["id"]]

    first_detail = client.get(
        f"/courses/{course_id}/units/{first['id']}", headers=headers
    ).json()
    assert first_detail["successors"] == [second["id"]]


def test_knowledge_markdown_shows_review_progress(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    chapter = create_node(client, headers, course_id, title="第 1 章 线性结构", summary="章摘要")
    first = create_node(
        client,
        headers,
        course_id,
        title="数组与链表",
        parent_id=chapter["id"],
        summary="连续内存与指针跳转的取舍",
        content_md="数组随机访问是 O(1)。",
    )
    create_node(client, headers, course_id, title="栈与队列", parent_id=chapter["id"])

    markdown = client.get(f"/courses/{course_id}/knowledge.md", headers=headers)
    assert markdown.status_code == 200
    assert "text/markdown" in markdown.headers["content-type"]
    assert "<details>" in markdown.text
    # 章节也参与审阅统计：1 章 + 2 单元 = 3 个节点
    assert "0/3" in markdown.text

    client.patch(
        f"/courses/{course_id}/nodes/{first['id']}/review",
        headers=headers,
        json={"review_status": "approved"},
    )

    updated = client.get(f"/courses/{course_id}/knowledge.md", headers=headers)
    assert "1/3" in updated.text
    assert "[approved]" in updated.text


def test_outline_is_lightweight_and_nested(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    chapter = create_node(client, headers, course_id, title="第 1 章")
    create_node(
        client,
        headers,
        course_id,
        title="数组",
        parent_id=chapter["id"],
        content_md="这段正文不应该出现在大纲里",
    )

    outline = client.get(f"/courses/{course_id}/outline", headers=headers).json()
    assert outline[0]["title"] == "第 1 章"
    assert outline[0]["children"][0]["title"] == "数组"
    assert "content_md" not in outline[0]["children"][0]


def test_referenced_resource_cannot_be_deleted(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    node = create_node(client, headers, course_id, title="数组与链表")

    resource = client.post(
        "/resources",
        headers=headers,
        files={"file": ("note.md", "## 第 1 页\n\n内容".encode("utf-8"), "text/markdown")},
        data={"title": "讲义"},
    ).json()

    client.post(
        f"/courses/{course_id}/nodes/{node['id']}/resources/{resource['id']}",
        headers=headers,
        params={"locator": "第 3–11 页"},
    )
    unit = client.get(f"/courses/{course_id}/units/{node['id']}", headers=headers).json()
    assert unit["resources"][0]["locator"] == "第 3–11 页"

    response = client.delete(f"/resources/{resource['id']}", headers=headers)

    assert response.status_code == 400
    assert response.json()["code"] == "RESOURCE_IN_USE"


def test_other_user_cannot_read_course(client, auth):
    alice = auth("alice")
    bob = auth("bob")
    course_id = create_course(client, alice)

    response = client.get(f"/courses/{course_id}", headers=bob)

    assert response.status_code == 400
    assert response.json()["code"] == "COURSE_NOT_FOUND"


def test_delete_node_removes_subtree_and_prunes_prerequisites(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    chapter = create_node(client, headers, course_id, title="第 1 章")
    first = create_node(client, headers, course_id, title="数组", parent_id=chapter["id"])
    second = create_node(
        client, headers, course_id, title="链表", parent_id=chapter["id"], prerequisites=first["id"]
    )
    chapter2 = create_node(client, headers, course_id, title="第 2 章")
    create_node(client, headers, course_id, title="树", parent_id=chapter2["id"], prerequisites=first["id"])

    response = client.delete(f"/courses/{course_id}/nodes/{first['id']}", headers=headers)
    assert response.status_code == 200
    assert response.json()["deleted"] is True

    detail = client.get(f"/courses/{course_id}", headers=headers).json()
    chapter_node = next(node for node in detail["tree"] if node["id"] == chapter["id"])
    assert [child["id"] for child in chapter_node["children"]] == [second["id"]]

    # 别的节点的先修字符串里，被删节点的 id 也要摘掉
    unit = client.get(f"/courses/{course_id}/units/{second['id']}", headers=headers).json()
    assert unit["prerequisites"] == []

    # 删章 = 级联删整棵子树
    assert client.delete(f"/courses/{course_id}/nodes/{chapter['id']}", headers=headers).status_code == 200
    detail = client.get(f"/courses/{course_id}", headers=headers).json()
    assert [node["id"] for node in detail["tree"]] == [chapter2["id"]]


def test_delete_course_cascades(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    chapter = create_node(client, headers, course_id, title="第 1 章")
    create_node(client, headers, course_id, title="数组", parent_id=chapter["id"])

    assert client.delete(f"/courses/{course_id}", headers=headers).status_code == 200
    assert client.get(f"/courses/{course_id}", headers=headers).status_code == 400
    assert course_id not in [c["id"] for c in client.get("/courses", headers=headers).json()]


def test_unbind_resource_then_delete(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    node = create_node(client, headers, course_id, title="数组")
    resource = client.post(
        "/resources",
        headers=headers,
        files={"file": ("note.md", "## 第 1 页\n\n内容".encode("utf-8"), "text/markdown")},
        data={"title": "讲义"},
    ).json()
    client.post(
        f"/courses/{course_id}/nodes/{node['id']}/resources/{resource['id']}",
        headers=headers,
        params={"locator": "第 3 页"},
    )

    blocked = client.delete(f"/resources/{resource['id']}", headers=headers)
    assert blocked.status_code == 400
    assert blocked.json()["code"] == "RESOURCE_IN_USE"

    assert (
        client.delete(
            f"/courses/{course_id}/nodes/{node['id']}/resources/{resource['id']}",
            headers=headers,
        ).status_code
        == 200
    )
    assert client.delete(f"/resources/{resource['id']}", headers=headers).status_code == 200


def test_update_node(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    node = create_node(client, headers, course_id, title="旧标题", content_md="旧正文", difficulty=2)

    response = client.patch(
        f"/courses/{course_id}/nodes/{node['id']}",
        headers=headers,
        json={"title": "新标题", "content_md": "新的正文", "difficulty": 4},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["title"] == "新标题"
    assert body["content_md"] == "新的正文"
    assert body["difficulty"] == 4

    unit = client.get(f"/courses/{course_id}/units/{node['id']}", headers=headers).json()
    assert unit["title"] == "新标题"


def test_publish_requires_all_approved(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    node = create_node(client, headers, course_id, title="数组")

    blocked = client.post(f"/courses/{course_id}/publish", headers=headers)
    assert blocked.status_code == 400
    assert blocked.json()["code"] == "COURSE_NOT_READY"

    client.patch(
        f"/courses/{course_id}/nodes/{node['id']}/review",
        headers=headers,
        json={"review_status": "approved"},
    )
    published = client.post(f"/courses/{course_id}/publish", headers=headers)
    assert published.status_code == 200
    assert published.json()["status"] == "published"


def test_other_user_cannot_delete_course(client, auth):
    alice = auth("alice")
    bob = auth("bob")
    course_id = create_course(client, alice)

    response = client.delete(f"/courses/{course_id}", headers=bob)
    assert response.status_code == 400
    assert response.json()["code"] == "COURSE_NOT_FOUND"


def test_parse_draft_tolerates_code_fence():
    from modules.course import generator

    text = "```json\n" + '{"chapters":[{"title":"第 1 章","summary":"","units":[]}]}' + "\n```"
    tree = generator.parse_draft(text)
    assert tree.chapters[0].title == "第 1 章"


def test_generate_draft_from_resource(client, auth, monkeypatch):
    from modules.course import generator

    async def fake_generate(markdown, *, title):
        return generator.parse_draft(
            '{"chapters":[{"title":"第 1 章","summary":"章摘要","units":['
            '{"title":"数组","summary":"单元摘要","content_md":"正文"},'
            '{"title":"链表","summary":"","content_md":"正文2"}]}]}'
        )

    monkeypatch.setattr(generator, "generate_tree", fake_generate)

    headers = auth()
    course_id = create_course(client, headers)
    resource = client.post(
        "/resources",
        headers=headers,
        files={"file": ("note.md", "## 第 1 页\n\n内容".encode("utf-8"), "text/markdown")},
    ).json()

    for _ in range(50):
        detail = client.get(f"/resources/{resource['id']}", headers=headers).json()
        if detail["status"] != "parsing":
            break
        time.sleep(0.05)

    response = client.post(
        f"/courses/{course_id}/generate",
        headers=headers,
        json={"resource_id": resource["id"]},
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert len(body["tree"]) == 1
    assert body["tree"][0]["kind"] == "chapter"
    assert [child["title"] for child in body["tree"][0]["children"]] == ["数组", "链表"]

    outline = client.get(f"/courses/{course_id}/outline", headers=headers).json()
    assert outline[0]["review_status"] == "draft"
    assert all(child["review_status"] == "draft" for child in outline[0]["children"])

    # 课程已有节点时再次生成会被拒绝
    again = client.post(
        f"/courses/{course_id}/generate",
        headers=headers,
        json={"resource_id": resource["id"]},
    )
    assert again.status_code == 400
    assert again.json()["code"] == "COURSE_NOT_EMPTY"


def test_course_resource_bind_list_unbind(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    resource = client.post(
        "/resources",
        headers=headers,
        files={"file": ("note.md", "## 第 1 页\n\n内容".encode("utf-8"), "text/markdown")},
    ).json()

    assert client.post(f"/courses/{course_id}/resources/{resource['id']}", headers=headers).status_code == 200
    refs = client.get(f"/courses/{course_id}/resources", headers=headers).json()
    assert [ref["resource_id"] for ref in refs] == [resource["id"]]

    assert client.delete(f"/courses/{course_id}/resources/{resource['id']}", headers=headers).status_code == 200
    assert client.get(f"/courses/{course_id}/resources", headers=headers).json() == []
    assert client.delete(f"/resources/{resource['id']}", headers=headers).status_code == 200


def test_upload_with_auto_generate_creates_course(client, auth, monkeypatch):
    from modules.course import generator

    async def fake_generate(markdown, *, title):
        return generator.parse_draft(
            '{"chapters":[{"title":"自动章","summary":"","units":[{"title":"自动点","summary":"","content_md":"正文"}]}]}'
        )

    monkeypatch.setattr(generator, "generate_tree", fake_generate)

    headers = auth()
    response = client.post(
        "/resources",
        headers=headers,
        files={"file": ("auto.md", "## 第 1 页\n\n内容".encode("utf-8"), "text/markdown")},
        data={"title": "自动课件", "generate_kb": "true"},
    )
    assert response.status_code == 200, response.text

    courses = client.get("/courses", headers=headers).json()
    created = next(course for course in courses if course["title"] == "自动课件")
    detail = client.get(f"/courses/{created['id']}", headers=headers).json()
    assert detail["tree"][0]["title"] == "自动章"
    assert detail["tree"][0]["children"][0]["title"] == "自动点"


def test_generate_course_from_resource_endpoint(client, auth, monkeypatch):
    from modules.course import generator

    async def fake_generate(markdown, *, title):
        return generator.parse_draft('{"chapters":[{"title":"章A","summary":"","units":[]}]}')

    monkeypatch.setattr(generator, "generate_tree", fake_generate)

    headers = auth()
    resource = client.post(
        "/resources",
        headers=headers,
        files={"file": ("note.md", "## 第 1 页\n\n内容".encode("utf-8"), "text/markdown")},
    ).json()
    for _ in range(50):
        detail = client.get(f"/resources/{resource['id']}", headers=headers).json()
        if detail["status"] != "parsing":
            break
        time.sleep(0.05)

    response = client.post(f"/courses/from-resource/{resource['id']}", headers=headers)
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["tree"][0]["title"] == "章A"
    assert body["status"] == "draft"


def test_generate_course_cleans_up_on_failure(client, auth, monkeypatch):
    from modules.course import generator

    async def boom(markdown, *, title):
        raise generator.GenerationFailed("模型挂了")

    monkeypatch.setattr(generator, "generate_tree", boom)

    headers = auth()
    resource = client.post(
        "/resources",
        headers=headers,
        files={"file": ("note.md", "## 第 1 页\n\n内容".encode("utf-8"), "text/markdown")},
    ).json()
    for _ in range(50):
        detail = client.get(f"/resources/{resource['id']}", headers=headers).json()
        if detail["status"] != "parsing":
            break
        time.sleep(0.05)

    before = len(client.get("/courses", headers=headers).json())
    response = client.post(f"/courses/from-resource/{resource['id']}", headers=headers)
    assert response.status_code == 400
    assert response.json()["code"] == "GENERATION_FAILED"
    assert len(client.get("/courses", headers=headers).json()) == before


def test_upload_auto_generate_records_failure(client, auth, monkeypatch):
    from modules.course import generator

    async def boom(markdown, *, title):
        raise generator.GenerationFailed("模型挂了")

    monkeypatch.setattr(generator, "generate_tree", boom)

    headers = auth()
    response = client.post(
        "/resources",
        headers=headers,
        files={"file": ("fail.md", "## 第 1 页\n\n内容".encode("utf-8"), "text/markdown")},
        data={"title": "失败课件", "generate_kb": "true"},
    )
    assert response.status_code == 200, response.text

    courses = client.get("/courses", headers=headers).json()
    created = next(course for course in courses if course["title"] == "失败课件")
    assert created["generation_error"]
    assert "模型挂了" in created["generation_error"]
    assert created["unit_count"] == 0
