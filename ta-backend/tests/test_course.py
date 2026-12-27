"""课程模块的接口测试：知识树、先修 / 后继、审阅、删除保护。"""

import time

from fastapi.testclient import TestClient

# 管理端 / 审阅端读取草稿内容要显式带上；默认不传只返回已发布、已确认内容。
ADMIN = {"include_drafts": "true"}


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

    detail = client.get(f"/courses/{course_id}", headers=headers, params=ADMIN).json()
    assert detail["status"] == "draft"
    assert detail["tree"][0]["kind"] == "chapter"
    assert {child["kind"] for child in detail["tree"][0]["children"]} == {"unit"}

    listing = client.get("/courses", headers=headers, params=ADMIN).json()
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
        f"/courses/{course_id}/units/{second['id']}", headers=headers, params=ADMIN
    ).json()
    assert second_detail["prerequisites"] == [first["id"]]

    first_detail = client.get(
        f"/courses/{course_id}/units/{first['id']}", headers=headers, params=ADMIN
    ).json()
    assert first_detail["successors"] == [second["id"]]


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

    outline = client.get(f"/courses/{course_id}/outline", headers=headers, params=ADMIN).json()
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
    unit = client.get(
        f"/courses/{course_id}/units/{node['id']}", headers=headers, params=ADMIN
    ).json()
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


def test_published_course_is_readable_by_other_users_but_not_editable(client, auth):
    alice = auth("alice")
    bob = auth("bob")
    course_id = create_course(client, alice, title="共享课程")
    chapter = create_node(client, alice, course_id, title="第 1 章")
    unit = create_node(client, alice, course_id, title="数组", parent_id=chapter["id"], content_md="正文")

    assert client.post(f"/courses/{course_id}/review-all", headers=alice).status_code == 200
    assert client.post(f"/courses/{course_id}/publish", headers=alice).status_code == 200

    listing = client.get("/courses", headers=bob).json()
    assert any(item["id"] == course_id for item in listing)

    detail = client.get(f"/courses/{course_id}", headers=bob)
    assert detail.status_code == 200
    assert detail.json()["title"] == "共享课程"

    outline = client.get(f"/courses/{course_id}/outline", headers=bob)
    assert outline.status_code == 200
    assert any(node["id"] == unit["id"] for node in outline.json()[0]["children"])

    unit_detail = client.get(f"/courses/{course_id}/units/{unit['id']}", headers=bob)
    assert unit_detail.status_code == 200
    assert unit_detail.json()["content_md"] == "正文"

    resources = client.get(f"/courses/{course_id}/resources", headers=bob)
    assert resources.status_code == 200
    assert resources.json() == []

    # 管理端视角也不能用来窥探别人课程里的草稿内容
    assert client.get(f"/courses/{course_id}", headers=bob, params=ADMIN).status_code == 200
    assert client.get("/courses", headers=bob, params=ADMIN).json() == []

    # 写操作仍严格限制所有者
    for method, path, kwargs in [
        ("patch", f"/courses/{course_id}", {"json": {"title": "篡改"}}),
        ("post", f"/courses/{course_id}/unpublish", {}),
        ("delete", f"/courses/{course_id}", {}),
    ]:
        response = getattr(client, method)(path, headers=bob, **kwargs)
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

    detail = client.get(f"/courses/{course_id}", headers=headers, params=ADMIN).json()
    chapter_node = next(node for node in detail["tree"] if node["id"] == chapter["id"])
    assert [child["id"] for child in chapter_node["children"]] == [second["id"]]

    # 别的节点的先修字符串里，被删节点的 id 也要摘掉
    unit = client.get(
        f"/courses/{course_id}/units/{second['id']}", headers=headers, params=ADMIN
    ).json()
    assert unit["prerequisites"] == []

    # 删章 = 级联删整棵子树
    assert client.delete(f"/courses/{course_id}/nodes/{chapter['id']}", headers=headers).status_code == 200
    detail = client.get(f"/courses/{course_id}", headers=headers, params=ADMIN).json()
    assert [node["id"] for node in detail["tree"]] == [chapter2["id"]]


def test_delete_course_cascades(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    chapter = create_node(client, headers, course_id, title="第 1 章")
    create_node(client, headers, course_id, title="数组", parent_id=chapter["id"])

    assert client.delete(f"/courses/{course_id}", headers=headers).status_code == 200
    assert client.get(f"/courses/{course_id}", headers=headers).status_code == 400
    assert course_id not in [
        c["id"] for c in client.get("/courses", headers=headers, params=ADMIN).json()
    ]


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
    other = create_node(client, headers, course_id, title="先修节点")
    resource = client.post(
        "/resources",
        headers=headers,
        files={"file": ("source.md", "## 第 1 页\n\n来源".encode("utf-8"), "text/markdown")},
        data={"title": "来源资料"},
    ).json()

    response = client.patch(
        f"/courses/{course_id}/nodes/{node['id']}",
        headers=headers,
        json={
            "title": "新标题",
            "content_md": "新的正文",
            "difficulty": 4,
            "order_index": 5,
            "prerequisites": other["id"],
            "source_resource_id": resource["id"],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["title"] == "新标题"
    assert body["content_md"] == "新的正文"
    assert body["difficulty"] == 4
    assert body["order_index"] == 5
    assert body["prerequisites"] == other["id"]
    assert body["source_resource_id"] == resource["id"]

    unit = client.get(
        f"/courses/{course_id}/units/{node['id']}", headers=headers, params=ADMIN
    ).json()
    assert unit["title"] == "新标题"
    assert unit["prerequisites"] == [other["id"]]
    assert any(ref["resource_id"] == resource["id"] for ref in unit["resources"])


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


def test_publish_only_requires_leaf_units_and_auto_approves_chapters(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    chapter = create_node(client, headers, course_id, title="第 1 章")
    unit = create_node(
        client, headers, course_id, title="数组", parent_id=chapter["id"]
    )

    # 章节仍是待确认，但只确认叶子知识点就可以发布
    client.patch(
        f"/courses/{course_id}/nodes/{unit['id']}/review",
        headers=headers,
        json={"review_status": "approved"},
    )
    published = client.post(f"/courses/{course_id}/publish", headers=headers)
    assert published.status_code == 200, published.text

    outline = client.get(
        f"/courses/{course_id}/outline", headers=headers, params=ADMIN
    ).json()
    assert outline[0]["review_status"] == "approved"
    assert outline[0]["children"][0]["review_status"] == "approved"


def test_review_all_approves_leaf_nodes_and_allows_publish(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    chapter_a = create_node(client, headers, course_id, title="第 1 章")
    create_node(client, headers, course_id, title="知识点 A", parent_id=chapter_a["id"])
    create_node(client, headers, course_id, title="知识点 B", parent_id=chapter_a["id"])
    chapter_b = create_node(client, headers, course_id, title="第 2 章")
    create_node(client, headers, course_id, title="知识点 C", parent_id=chapter_b["id"])

    response = client.post(f"/courses/{course_id}/review-all", headers=headers)
    assert response.status_code == 200, response.text
    assert response.json()["approved"] == 3

    outline = client.get(
        f"/courses/{course_id}/outline", headers=headers, params=ADMIN
    ).json()
    leaves = outline[0]["children"] + outline[1]["children"]
    assert all(item["review_status"] == "approved" for item in leaves)

    published = client.post(f"/courses/{course_id}/publish", headers=headers)
    assert published.status_code == 200, published.text

    # 发布后课程锁定，批量审阅也必须先撤回发布
    locked = client.post(f"/courses/{course_id}/review-all", headers=headers)
    assert locked.status_code == 400
    assert locked.json()["code"] == "COURSE_PUBLISHED"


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


def test_parse_draft_cleans_prerequisites_and_clamps_difficulty():
    from modules.course import generator

    text = """
    {
      "chapters": [
        {
          "title": "第 1 章",
          "summary": "",
          "difficulty": 9,
          "units": [
            {"key": "u1", "title": "A", "summary": "", "content_md": "", "difficulty": 0, "prerequisites": ["u2", "u1", "missing"], "locator": ""},
            {"key": "u2", "title": "B", "summary": "", "content_md": "", "difficulty": 7, "prerequisites": ["u1", "u2"], "locator": ""}
          ]
        },
        {
          "title": "第 2 章",
          "summary": "",
          "difficulty": -2,
          "units": [
            {"key": "u1", "title": "C", "summary": "", "content_md": "", "difficulty": 3, "prerequisites": ["u2"], "locator": ""}
          ]
        }
      ]
    }
    """
    tree = generator.parse_draft(text)
    assert tree.chapters[0].difficulty == 5
    assert tree.chapters[1].difficulty == 1
    first, second = tree.chapters[0].units
    assert first.difficulty == 1
    assert second.difficulty == 5
    # 先修只能引用更早出现、真实存在的 key
    assert first.prerequisites == []
    assert second.prerequisites == ["u1"]
    # 重复 key 自动改名，但不会丢失已有引用
    third = tree.chapters[1].units[0]
    assert third.key == "u2-1"
    assert third.prerequisites == ["u2"]
    assert third.difficulty == 3

    # 模型偶尔会把这些字段写成字符串 / null，不能因此让整次生成失败
    loose = generator.parse_draft(
        '{"chapters":[{"title":"章","difficulty":"4","units":['
        '{"key":"u1","title":"A","difficulty":"高","prerequisites":"u0,u2","locator":null}]}]}'
    )
    assert loose.chapters[0].difficulty == 4
    assert loose.chapters[0].units[0].difficulty == 2
    assert loose.chapters[0].units[0].prerequisites == []
    assert loose.chapters[0].units[0].locator == ""


def test_generated_course_applies_ai_fields(client, auth, monkeypatch):
    from modules.course import generator

    async def fake_generate(markdown, *, title):
        return generator.parse_draft(
            """
            {"chapters":[{"title":"第 1 章","summary":"章摘要","difficulty":2,"units":[
              {"key":"u1","title":"数组","summary":"","content_md":"正文","difficulty":1,"prerequisites":[],"locator":"第 1 页"},
              {"key":"u2","title":"链表","summary":"","content_md":"正文2","difficulty":4,"prerequisites":["u1"],"locator":"第 1 页"}
            ]}]}
            """
        )

    monkeypatch.setattr(generator, "generate_tree", fake_generate)

    headers = auth()
    course_id = create_course(client, headers)
    resource = client.post(
        "/resources",
        headers=headers,
        files={"file": ("gen.md", "## 第 1 页\n\n内容".encode("utf-8"), "text/markdown")},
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

    outline = client.get(
        f"/courses/{course_id}/outline", headers=headers, params=ADMIN
    ).json()
    chapter = outline[0]
    assert chapter["difficulty"] == 2
    by_title = {node["title"]: node for node in chapter["children"]}
    assert by_title["数组"]["difficulty"] == 1
    assert by_title["链表"]["difficulty"] == 4

    lian = client.get(
        f"/courses/{course_id}/units/{by_title['链表']['id']}",
        headers=headers,
        params=ADMIN,
    ).json()
    assert lian["prerequisites"] == [by_title["数组"]["id"]]
    assert any(ref["locator"] == "第 1 页" for ref in lian["resources"])

    shuzu = client.get(
        f"/courses/{course_id}/units/{by_title['数组']['id']}",
        headers=headers,
        params=ADMIN,
    ).json()
    assert shuzu["successors"] == [by_title["链表"]["id"]]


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

    outline = client.get(f"/courses/{course_id}/outline", headers=headers, params=ADMIN).json()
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
    refs = client.get(
        f"/courses/{course_id}/resources", headers=headers, params=ADMIN
    ).json()
    assert [ref["resource_id"] for ref in refs] == [resource["id"]]

    assert client.delete(f"/courses/{course_id}/resources/{resource['id']}", headers=headers).status_code == 200
    assert client.get(
        f"/courses/{course_id}/resources", headers=headers, params=ADMIN
    ).json() == []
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

    courses = client.get("/courses", headers=headers, params=ADMIN).json()
    created = next(course for course in courses if course["title"] == "自动课件")
    detail = client.get(f"/courses/{created['id']}", headers=headers, params=ADMIN).json()
    assert detail["tree"][0]["title"] == "自动章"
    assert detail["tree"][0]["children"][0]["title"] == "自动点"
    assert created["generation_status"] == "done"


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
    assert body["generation_status"] == "done"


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

    before = len(client.get("/courses", headers=headers, params=ADMIN).json())
    response = client.post(f"/courses/from-resource/{resource['id']}", headers=headers)
    assert response.status_code == 400
    assert response.json()["code"] == "GENERATION_FAILED"
    assert len(client.get("/courses", headers=headers, params=ADMIN).json()) == before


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

    courses = client.get("/courses", headers=headers, params=ADMIN).json()
    created = next(course for course in courses if course["title"] == "失败课件")
    assert created["generation_error"]
    assert "模型挂了" in created["generation_error"]
    assert created["unit_count"] == 0
    assert created["generation_status"] == "failed"


def test_create_course_ignores_status_and_is_draft(client, auth):
    headers = auth()
    created = client.post(
        "/courses",
        headers=headers,
        json={"title": "不能绕过审核", "description": "", "status": "published"},
    )
    assert created.status_code == 200
    body = created.json()
    assert body["status"] == "draft"
    course_id = body["id"]

    # 默认（学生 / Agent 视角）看不到草稿课程
    assert client.get("/courses", headers=headers).json() == []
    hidden = client.get(f"/courses/{course_id}", headers=headers)
    assert hidden.status_code == 400
    assert hidden.json()["code"] == "COURSE_NOT_FOUND"

    # 管理端显式 include_drafts 才看得到
    admin_list = client.get("/courses", headers=headers, params=ADMIN).json()
    assert [course["id"] for course in admin_list] == [course_id]
    assert client.get(f"/courses/{course_id}", headers=headers, params=ADMIN).status_code == 200


def test_public_reads_require_published_course_and_approved_nodes(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    chapter = create_node(client, headers, course_id, title="第 1 章")
    unit = create_node(
        client, headers, course_id, title="数组", parent_id=chapter["id"], content_md="正文"
    )

    for suffix in ("", "/outline", f"/units/{unit['id']}", "/resources"):
        response = client.get(f"/courses/{course_id}{suffix}", headers=headers)
        assert response.status_code == 400, suffix
        assert response.json()["code"] == "COURSE_NOT_FOUND"

    for node in (chapter, unit):
        assert (
            client.patch(
                f"/courses/{course_id}/nodes/{node['id']}/review",
                headers=headers,
                json={"review_status": "approved"},
            ).status_code
            == 200
        )
    assert client.post(f"/courses/{course_id}/publish", headers=headers).status_code == 200

    assert [c["id"] for c in client.get("/courses", headers=headers).json()] == [course_id]
    assert client.get(f"/courses/{course_id}", headers=headers).status_code == 200
    public_outline = client.get(f"/courses/{course_id}/outline", headers=headers)
    assert public_outline.status_code == 200
    assert public_outline.json()[0]["review_status"] == "approved"
    assert (
        client.get(
            f"/courses/{course_id}/units/{unit['id']}", headers=headers
        ).status_code
        == 200
    )
    assert client.get(f"/courses/{course_id}/resources", headers=headers).status_code == 200


def test_published_course_must_be_unpublished_before_modifying(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    chapter = create_node(client, headers, course_id, title="第 1 章")
    unit = create_node(client, headers, course_id, title="数组", parent_id=chapter["id"])
    for node in (chapter, unit):
        client.patch(
            f"/courses/{course_id}/nodes/{node['id']}/review",
            headers=headers,
            json={"review_status": "approved"},
        )
    assert client.post(f"/courses/{course_id}/publish", headers=headers).status_code == 200

    resource = client.post(
        "/resources",
        headers=headers,
        files={"file": ("note.md", "## 第 1 页\n\n内容".encode("utf-8"), "text/markdown")},
        data={"title": "讲义"},
    ).json()

    blocked_calls = [
        client.patch(
            f"/courses/{course_id}/nodes/{unit['id']}",
            headers=headers,
            json={"title": "改标题"},
        ),
        client.post(
            f"/courses/{course_id}/nodes", headers=headers, json={"title": "新节点"}
        ),
        client.patch(
            f"/courses/{course_id}/nodes/{unit['id']}/review",
            headers=headers,
            json={"review_status": "draft"},
        ),
        client.delete(f"/courses/{course_id}/nodes/{unit['id']}", headers=headers),
        client.patch(
            f"/courses/{course_id}", headers=headers, json={"title": "改课程"}
        ),
        client.post(
            f"/courses/{course_id}/resources/{resource['id']}", headers=headers
        ),
        client.post(
            f"/courses/{course_id}/nodes/{unit['id']}/resources/{resource['id']}",
            headers=headers,
        ),
    ]
    for response in blocked_calls:
        assert response.status_code == 400, response.text
        assert response.json()["code"] == "COURSE_PUBLISHED"

    # 撤回发布后可以改；改过的已确认节点自动退回待确认
    unpublish = client.post(f"/courses/{course_id}/unpublish", headers=headers)
    assert unpublish.status_code == 200
    assert unpublish.json()["status"] == "draft"

    updated = client.patch(
        f"/courses/{course_id}/nodes/{unit['id']}",
        headers=headers,
        json={"title": "改标题"},
    )
    assert updated.status_code == 200
    assert updated.json()["review_status"] == "draft"
    assert client.post(f"/courses/{course_id}/publish", headers=headers).status_code == 400

    # 重新确认后才能再发布
    client.patch(
        f"/courses/{course_id}/nodes/{unit['id']}/review",
        headers=headers,
        json={"review_status": "approved"},
    )
    assert client.post(f"/courses/{course_id}/publish", headers=headers).status_code == 200


def test_publish_empty_course_is_rejected(client, auth):
    headers = auth()
    course_id = create_course(client, headers)
    response = client.post(f"/courses/{course_id}/publish", headers=headers)
    assert response.status_code == 400
    assert response.json()["code"] == "COURSE_NOT_READY"


def test_course_title_and_description_can_be_edited(client, auth):
    headers = auth()
    course_id = create_course(client, headers, title="旧标题")
    updated = client.patch(
        f"/courses/{course_id}",
        headers=headers,
        json={"title": "新标题", "description": "新简介"},
    )
    assert updated.status_code == 200
    assert updated.json()["title"] == "新标题"
    assert updated.json()["description"] == "新简介"

    bob = auth("bob")
    denied = client.patch(
        f"/courses/{course_id}", headers=bob, json={"title": "抢走"}
    )
    assert denied.status_code == 400
    assert denied.json()["code"] == "COURSE_NOT_FOUND"


def test_course_search_and_pagination(client, auth):
    headers = auth()
    create_course(client, headers, title="Alpha 课程")
    create_course(client, headers, title="Beta 课程")
    create_course(client, headers, title="Alpha 进阶")

    page1 = client.get(
        "/courses",
        headers=headers,
        params={"include_drafts": "true", "q": "Alpha", "limit": 1},
    ).json()
    page2 = client.get(
        "/courses",
        headers=headers,
        params={"include_drafts": "true", "q": "Alpha", "limit": 1, "offset": 1},
    ).json()
    assert len(page1) == 1
    assert len(page2) == 1
    assert page1[0]["id"] != page2[0]["id"]
    assert {page1[0]["title"], page2[0]["title"]} == {"Alpha 课程", "Alpha 进阶"}

    # 搜索只匹配标题/简介；默认（学生视角）仍然看不到草稿
    assert client.get("/courses", headers=headers, params={"q": "Alpha"}).json() == []
    assert client.get("/courses", headers=headers, params={"q": "Beta", "include_drafts": "true"}).json()[0]["title"] == "Beta 课程"


def test_recover_stale_generations_marks_failed():
    from sqlmodel import Session, SQLModel, create_engine, select

    from modules.course.models import Course
    from modules.course.service import recover_stale_generations

    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Course(owner_id=1, title="生成中", generation_status="running"))
        session.add(Course(owner_id=1, title="已完成", generation_status="done"))
        session.commit()

        assert recover_stale_generations(session) == 1

        running = session.exec(
            select(Course).where(Course.title == "生成中")
        ).one()
        done = session.exec(select(Course).where(Course.title == "已完成")).one()
        assert running.generation_status == "failed"
        assert "重启" in (running.generation_error or "")
        assert done.generation_status == "done"
    engine.dispose()
