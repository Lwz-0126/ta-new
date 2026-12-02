"""课程模块的接口测试：知识树、先修 / 后继、审阅、knowledge.md、删除保护。"""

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
