"""资源模块的接口测试：上传、解析、切片、越权、超限。"""

from fastapi.testclient import TestClient


def upload(
    client: TestClient,
    headers: dict[str, str],
    filename: str,
    content: bytes,
    title: str = "",
):
    return client.post(
        "/resources",
        headers=headers,
        files={"file": (filename, content, "application/octet-stream")},
        data={"title": title},
    )


def test_upload_markdown_becomes_ready_with_fragments(client, auth):
    headers = auth()
    content = "## 第 1 页\n\n数组随机访问是 O(1)，链表访问是 O(n)。".encode("utf-8")

    response = upload(client, headers, "complexity.md", content, "复杂度讲义")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["type"] == "ppt"
    assert body["title"] == "复杂度讲义"
    # 出参绝不泄露磁盘路径
    assert "storage_path" not in body

    detail = client.get(f"/resources/{body['id']}", headers=headers).json()
    assert len(detail["fragments"]) == 1
    assert detail["fragments"][0]["locator"] == "第 1 页"
    assert "O(1)" in detail["fragments"][0]["text"]


def test_upload_rejects_unsupported_extension(client, auth):
    response = upload(client, auth(), "virus.exe", b"MZ")

    assert response.status_code == 400
    assert response.json()["code"] == "UNSUPPORTED_FILE_TYPE"


def test_upload_rejects_too_large_file(client, auth, monkeypatch):
    from core.config import settings

    monkeypatch.setattr(settings, "max_upload_mb", 0)

    response = upload(client, auth(), "big.md", b"# a")

    assert response.status_code == 400
    assert response.json()["code"] == "FILE_TOO_LARGE"


def test_other_user_cannot_read_resource(client, auth):
    alice = auth("alice")
    bob = auth("bob")

    resource_id = upload(
        client, alice, "note.md", "## 第 1 页\n\n内容".encode("utf-8")
    ).json()["id"]

    response = client.get(f"/resources/{resource_id}", headers=bob)

    assert response.status_code == 400
    assert response.json()["code"] == "RESOURCE_NOT_FOUND"


def test_subtitle_fragments_carry_timeline_locator(client, auth):
    headers = auth()
    srt = (
        "1\n00:03:20,000 --> 00:03:24,500\n删除有两种情况：叶子节点，直接删掉。\n\n"
        "2\n00:03:24,500 --> 00:03:29,000\n只有一个孩子时，让这个孩子顶替。\n"
    ).encode("utf-8")

    body = upload(client, headers, "bst-demo.srt", srt).json()
    assert body["status"] == "ready"

    detail = client.get(f"/resources/{body['id']}", headers=headers).json()
    assert detail["fragments"][0]["locator"] == "00:03:20–00:03:24"
    assert "叶子节点" in detail["fragments"][0]["text"]
