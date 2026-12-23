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


def _make_pdf(pages: list[str]) -> bytes:
    """拼一个最小的多页 PDF（只带 Helvetica 文字），给解析测试用。"""
    objects: dict[int, bytes] = {
        1: b"<< /Type /Catalog /Pages 2 0 R >>",
        3: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    }
    kids: list[bytes] = []
    next_id = 4
    for text in pages:
        page_id, content_id = next_id, next_id + 1
        next_id += 2
        kids.append(f"{page_id} 0 R".encode())
        content = f"BT /F1 12 Tf 20 100 Td ({text}) Tj ET".encode()
        objects[page_id] = (
            f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] "
            f"/Resources << /Font << /F1 3 0 R >> >> /Contents {content_id} 0 R >>"
        ).encode()
        objects[content_id] = (
            b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n" + content + b"\nendstream"
        )
    objects[2] = (
        b"<< /Type /Pages /Kids [" + b" ".join(kids) + b"] /Count " + str(len(pages)).encode() + b" >>"
    )

    buf = bytearray(b"%PDF-1.4\n")
    offsets: dict[int, int] = {}
    for num in sorted(objects):
        offsets[num] = len(buf)
        buf += f"{num} 0 obj\n".encode() + objects[num] + b"\nendobj\n"
    xref_at = len(buf)
    buf += f"xref\n0 {len(objects) + 1}\n".encode()
    buf += b"0000000000 65535 f \n"
    for num in sorted(objects):
        buf += f"{offsets[num]:010d} 00000 n \n".encode()
    buf += f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n".encode()
    return bytes(buf)


def test_pdf_prefers_layout_and_skips_duplicate_pages():
    from pathlib import Path

    from modules.resource.parsers import _extract_pdf_text, _parse_pdf

    class Page:
        def extract_text(self, extraction_mode=None):
            if extraction_mode == "layout":
                return "      21  17\n\n   \n  A 1, A 4  \n"
            return "21 17\nA 1, A 4"

    text = _extract_pdf_text(Page())
    lines = text.splitlines()
    assert lines[0].startswith("      21  17")
    assert lines[-1] == "  A 1, A 4"
    assert len(lines) == 2

    class EmptyLayout:
        def extract_text(self, extraction_mode=None):
            return "" if extraction_mode == "layout" else "21 17"

    assert _extract_pdf_text(EmptyLayout()) == "21 17"

    runtime = Path(__file__).resolve().parent / ".runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    path = runtime / "probe.pdf"
    path.write_bytes(_make_pdf(["21 17 37", "21 17 37"]))
    markdown = _parse_pdf(path)
    assert "## 第 1 页" in markdown
    assert "## 第 2 页" not in markdown


def test_reparse_resource(client, auth):
    headers = auth()
    body = upload(client, headers, "again.md", "## 第 1 页\n\n内容".encode("utf-8")).json()
    wait_ready(client, headers, body["id"])

    response = client.post(f"/resources/{body['id']}/reparse", headers=headers)
    assert response.status_code == 200

    detail = wait_ready(client, headers, body["id"])
    assert detail["status"] == "ready"
    assert len(detail["fragments"]) == 1


def test_duplicate_upload_is_rejected(client, auth):
    headers = auth()
    data = "## 第 1 页\n\n唯一内容".encode("utf-8")
    first = upload(client, headers, "a.md", data, "第一份").json()
    wait_ready(client, headers, first["id"])

    second = upload(client, headers, "b.md", data, "第二份")
    assert second.status_code == 400
    assert second.json()["code"] == "DUPLICATE_RESOURCE"
    assert "第一份" in second.json()["detail"]

    assert client.delete(f"/resources/{first['id']}", headers=headers).status_code == 200
    again = upload(client, headers, "b.md", data, "第二份")
    assert again.status_code == 200


def test_replace_resource_file_keeps_id_binding_and_reparses(client, auth):
    headers = auth()
    created = upload(
        client, headers, "old.md", "## 第 1 页\n\n旧内容".encode("utf-8"), "可替换"
    ).json()
    wait_ready(client, headers, created["id"])

    course = client.post(
        "/courses", headers=headers, json={"title": "绑定课"}
    ).json()
    bound = client.post(
        f"/courses/{course['id']}/resources/{created['id']}", headers=headers
    )
    assert bound.status_code == 200, bound.text

    replaced = client.put(
        f"/resources/{created['id']}/file",
        headers=headers,
        files={"file": ("new.md", "## 第 1 页\n\n新内容".encode("utf-8"), "text/markdown")},
    )
    assert replaced.status_code == 200, replaced.text
    assert replaced.json()["id"] == created["id"]

    detail = wait_ready(client, headers, created["id"])
    assert detail["status"] == "ready"
    assert "新内容" in detail["fragments"][0]["text"]
    assert "旧内容" not in detail["fragments"][0]["text"]

    refs = client.get(
        f"/courses/{course['id']}/resources",
        headers=headers,
        params={"include_drafts": "true"},
    ).json()
    assert [ref["resource_id"] for ref in refs] == [created["id"]]

    file_response = client.get(f"/resources/{created['id']}/file", headers=headers)
    assert file_response.status_code == 200
    assert "新内容" in file_response.content.decode("utf-8")


def test_fragment_can_be_edited_and_file_is_owner_only(client, auth):
    headers = auth()
    created = upload(
        client, headers, "edit.md", "## 第 1 页\n\n原始文字".encode("utf-8"), "可编辑"
    ).json()
    detail = wait_ready(client, headers, created["id"])
    fragment = detail["fragments"][0]

    updated = client.patch(
        f"/resources/{created['id']}/fragments/{fragment['id']}",
        headers=headers,
        json={"text": "习题 3.2：手工改过的文字", "locator": "第 9 页"},
    )
    assert updated.status_code == 200, updated.text
    body = updated.json()
    assert body["text"] == "习题 3.2：手工改过的文字"
    assert body["locator"] == "第 9 页"
    assert body["genre"] == "习题"

    after = client.get(f"/resources/{created['id']}", headers=headers).json()
    assert after["fragments"][0]["text"] == "习题 3.2：手工改过的文字"

    missing = client.patch(
        f"/resources/{created['id']}/fragments/999999",
        headers=headers,
        json={"text": "x"},
    )
    assert missing.status_code == 400
    assert missing.json()["code"] == "FRAGMENT_NOT_FOUND"

    bob = auth("bob")
    denied = client.patch(
        f"/resources/{created['id']}/fragments/{fragment['id']}",
        headers=bob,
        json={"text": "x"},
    )
    assert denied.status_code == 400
    assert denied.json()["code"] == "RESOURCE_NOT_FOUND"
    assert client.get(f"/resources/{created['id']}/file", headers=bob).status_code == 400


def test_recover_stale_resources_marks_failed():
    from sqlmodel import Session, SQLModel, create_engine, select

    from modules.resource.models import Resource
    from modules.resource.service import recover_stale_resources

    engine = create_engine("sqlite://")
    SQLModel.metadata.create_all(engine)
    with Session(engine) as session:
        session.add(Resource(owner_id=1, title="解析中", status="parsing"))
        session.add(Resource(owner_id=1, title="完成", status="ready"))
        session.commit()

        assert recover_stale_resources(session) == 1

        parsing = session.exec(
            select(Resource).where(Resource.title == "解析中")
        ).one()
        ready = session.exec(select(Resource).where(Resource.title == "完成")).one()
        assert parsing.status == "failed"
        assert "重启" in (parsing.error_message or "")
        assert ready.status == "ready"
    engine.dispose()


def test_pdf_strips_repeated_header_and_page_numbers():
    from modules.resource.parsers import _strip_pdf_chrome

    cleaned = _strip_pdf_chrome(
        [
            (1, ["课程名", "正文一", "1"]),
            (2, ["课程名", "正文二", "2"]),
            (3, ["课程名", "正文三", "3"]),
        ]
    )
    assert [index for index, _ in cleaned] == [1, 2, 3]
    assert all("课程名" not in text for _, text in cleaned)
    assert [text for _, text in cleaned] == ["正文一", "正文二", "正文三"]


def test_pptx_extracts_chart_values_and_speaker_notes():
    from pathlib import Path

    from pptx import Presentation
    from pptx.chart.data import CategoryChartData
    from pptx.enum.chart import XL_CHART_TYPE
    from pptx.util import Inches

    from modules.resource.parsers import _parse_pptx

    runtime = Path(__file__).resolve().parent / ".runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    path = runtime / "chart.pptx"

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(4), Inches(0.5)).text_frame.text = (
        "标题文本"
    )
    chart_data = CategoryChartData()
    chart_data.categories = ["Q1", "Q2"]
    chart_data.add_series("销售额", (10, 20))
    slide.shapes.add_chart(
        XL_CHART_TYPE.COLUMN_CLUSTERED,
        Inches(1),
        Inches(2),
        Inches(4),
        Inches(3),
        chart_data,
    )
    slide.notes_slide.notes_text_frame.text = "这是讲稿备注"
    prs.save(path)

    markdown = _parse_pptx(path)
    assert "标题文本" in markdown
    assert "销售额" in markdown
    assert "Q1=10" in markdown
    assert "讲稿备注" in markdown
    assert "这是讲稿备注" in markdown


def test_pptx_keeps_numeric_content_not_page_number():
    from pathlib import Path

    from pptx import Presentation
    from pptx.util import Inches

    from modules.resource.parsers import _parse_pptx

    runtime = Path(__file__).resolve().parent / ".runtime"
    runtime.mkdir(parents=True, exist_ok=True)
    path = runtime / "numbers.pptx"

    prs = Presentation()
    slide = prs.slides.add_slide(prs.slide_layouts[6])
    slide.shapes.add_textbox(Inches(1), Inches(1), Inches(2), Inches(0.5)).text_frame.text = "21"
    slide.shapes.add_textbox(Inches(1), Inches(5), Inches(2), Inches(0.5)).text_frame.text = "1"
    prs.save(path)

    markdown = _parse_pptx(path)
    assert "21" in markdown
    assert markdown.split("\n\n", 1)[1].splitlines() == ["21"]


def test_markdown_with_utf8_bom_keeps_heading(client, auth):
    headers = auth()
    created = upload(
        client,
        headers,
        "bom.md",
        b"\xef\xbb\xbf## Page 1\n\nBOM content",
        "带 BOM 的讲义",
    ).json()
    detail = wait_ready(client, headers, created["id"])
    assert detail["fragments"][0]["locator"] == "Page 1"
    assert detail["fragments"][0]["text"] == "BOM content"


def test_resource_search_and_pagination(client, auth):
    headers = auth()
    titles = ["Alpha 讲义", "Beta 讲义", "Alpha 习题"]
    for index, title in enumerate(titles):
        upload(
            client,
            headers,
            f"search-{index}.md",
            f"## 第 1 页\n\n内容 {index}".encode("utf-8"),
            title,
        )

    page1 = client.get(
        "/resources", headers=headers, params={"q": "Alpha", "limit": 1}
    ).json()
    page2 = client.get(
        "/resources", headers=headers, params={"q": "Alpha", "limit": 1, "offset": 1}
    ).json()
    assert len(page1) == 1
    assert len(page2) == 1
    assert {page1[0]["title"], page2[0]["title"]} == {"Alpha 讲义", "Alpha 习题"}

    everything = client.get("/resources", headers=headers).json()
    assert len(everything) == 3
    assert client.get(
        "/resources", headers=headers, params={"q": "Beta"}
    ).json()[0]["title"] == "Beta 讲义"


def test_pdf_page_preview_renders_and_checks_owner(client, auth):
    headers = auth()
    body = upload(
        client, headers, "preview.pdf", _make_pdf(["第一页", "第二页"]), "PDF 预览"
    ).json()
    wait_ready(client, headers, body["id"])

    response = client.get(f"/resources/{body['id']}/pages/1", headers=headers)
    assert response.status_code == 200, response.text
    assert response.headers["content-type"] == "image/png"
    assert response.content.startswith(b"\x89PNG")

    # 页码越界 -> 404；换一个用户看不到这份资料，更拿不到预览
    assert client.get(f"/resources/{body['id']}/pages/99", headers=headers).status_code == 404
    other = auth("other-user")
    denied = client.get(f"/resources/{body['id']}/pages/1", headers=other)
    assert denied.status_code == 400
    assert denied.json()["code"] == "RESOURCE_NOT_FOUND"


def test_pptx_page_preview_uses_page_exporter(client, auth, monkeypatch):
    from io import BytesIO

    from PIL import Image
    from pptx import Presentation

    from modules.resource import preview as preview_module

    prs = Presentation()
    prs.slides.add_slide(prs.slide_layouts[6])
    buffer = BytesIO()
    prs.save(buffer)

    def fake_export(source, out_dir):
        out_dir.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (4, 4), "white").save(out_dir / "slide-0001.png")

    monkeypatch.setattr(preview_module, "_run_powerpoint_export", fake_export)

    headers = auth()
    body = upload(client, headers, "preview.pptx", buffer.getvalue(), "PPTX 预览").json()
    wait_ready(client, headers, body["id"])

    response = client.get(f"/resources/{body['id']}/pages/1", headers=headers)
    assert response.status_code == 200, response.text
    assert response.content.startswith(b"\x89PNG")
    # 只有 1 页，请求第 2 页应该 404 而不是启动导出
    assert client.get(f"/resources/{body['id']}/pages/2", headers=headers).status_code == 404


def test_page_preview_rejects_unsupported_file_type(client, auth):
    headers = auth()
    body = upload(client, headers, "note.md", b"## x\n\ntext", "不可预览").json()
    wait_ready(client, headers, body["id"])

    response = client.get(f"/resources/{body['id']}/pages/1", headers=headers)
    assert response.status_code == 400
    assert response.json()["code"] == "PAGE_PREVIEW_UNAVAILABLE"


def test_smartart_text_is_extracted_from_diagram_data():
    from modules.resource.parsers import _smartart_lines

    xml = (
        '<dgm:dataModel xmlns:dgm="http://schemas.openxmlformats.org/drawingml/2006/diagram" '
        'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main">'
        "<dgm:ptLst><dgm:pt><dgm:t><a:p><a:r><a:t>根节点</a:t></a:r></a:p></dgm:t>"
        "</dgm:pt></dgm:ptLst></dgm:dataModel>"
    ).encode("utf-8")

    class TargetPart:
        blob = xml

    class Rel:
        reltype = (
            "http://schemas.openxmlformats.org/officeDocument/2006/"
            "relationships/diagramData"
        )
        target_part = TargetPart()

    class Rels:
        def values(self):
            return [Rel()]

    class Part:
        rels = Rels()

    class Slide:
        part = Part()

    assert _smartart_lines(Slide()) == ["根节点"]
