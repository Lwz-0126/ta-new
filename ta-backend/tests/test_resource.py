"""资源模块的接口测试：上传、解析、切片、越权、超限、片段稳定。"""

import time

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


def wait_ready(
    client: TestClient, headers: dict[str, str], resource_id: str, timeout: float = 5.0
) -> dict:
    """上传后解析在后台进行：轮询详情直到不再是 parsing。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        detail = client.get(f"/resources/{resource_id}", headers=headers).json()
        if detail["status"] != "parsing":
            return detail
        time.sleep(0.05)
    raise AssertionError("解析超时")


def test_upload_markdown_becomes_ready_with_fragments(client, auth):
    headers = auth()
    content = "## 第 1 页\n\n数组随机访问是 O(1)，链表访问是 O(n)。".encode("utf-8")

    response = upload(client, headers, "complexity.md", content, "复杂度讲义")

    assert response.status_code == 200
    body = response.json()
    # 解析在后台进行：接口先返回 parsing（TestClient 可能已经跑完后台任务）
    assert body["status"] in {"parsing", "ready"}
    assert body["type"] == "ppt"
    assert body["title"] == "复杂度讲义"
    # 出参绝不泄露磁盘路径
    assert "storage_path" not in body

    detail = wait_ready(client, headers, body["id"])
    assert detail["status"] == "ready"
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
    assert body["status"] in {"parsing", "ready"}

    detail = wait_ready(client, headers, body["id"])
    assert detail["fragments"][0]["locator"] == "00:03:20–00:03:24"
    assert "叶子节点" in detail["fragments"][0]["text"]


def test_fragment_ids_are_stable_across_reads(client, auth):
    """片段表兜底：同一份资料读两次，片段 id 不变。"""
    headers = auth()
    body = upload(
        client, headers, "stable.md", "## 第 1 页\n\n第一段\n\n## 第 2 页\n\n第二段".encode("utf-8")
    ).json()

    first = wait_ready(client, headers, body["id"])["fragments"]
    second = client.get(f"/resources/{body['id']}", headers=headers).json()["fragments"]
    assert [f["id"] for f in first] == [f["id"] for f in second]
    assert len(first) == 2


def test_genre_heuristics_do_not_flag_plain_answers():
    from modules.resource.parsers import guess_genre

    assert guess_genre("答案是 O(log n)。") == "讲解"
    assert guess_genre("习题 3.2：证明中序遍历有序") == "习题"
    assert guess_genre("例：在 100 万条数据里查找") == "例题"


def test_pptx_extraction_orders_text_and_drops_page_numbers():
    from pathlib import Path

    from pptx import Presentation
    from pptx.util import Inches

    from modules.resource.parsers import _parse_pptx

    runtime = Path(__file__).resolve().parent / ".runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    path = runtime / "probe.pptx"

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(3), Inches(6), Inches(1)).text_frame.text = "下面的文字"
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(6), Inches(1)).text_frame.text = "上面的文字"
    slide.shapes.add_textbox(Inches(1), Inches(5), Inches(2), Inches(0.5)).text_frame.text = "1"
    prs.save(path)

    markdown = _parse_pptx(path)
    assert "## 第 1 页" in markdown
    assert markdown.index("上面的文字") < markdown.index("下面的文字")
    # 页码数字不能当正文
    assert markdown.split("\n\n", 1)[1].splitlines() == ["上面的文字", "下面的文字"]
