"""按扩展名分发的格式解析器。

设计要点：
- 新增一种格式 = 写一个函数 + 在 `PARSERS` 登记一行，下游（切片、接口、前端）完全不用改；
- 所有解析器的出口统一是「带定位标记的 Markdown」：
  PPT / PDF 用 `## 第 N 页`，字幕用 `## 00:03:20–00:06:10`；
- 切片（`fragmentize`）只认 `## ` 这种二级标题，所以不同来源的文本能用同一套逻辑变成片段。
"""

import re
from collections.abc import Callable
from pathlib import Path

from pptx import Presentation
from pypdf import PdfReader

ParserFn = Callable[[Path], str]

# 视频转写归 speech 模块，这里只登记扩展名，让上传接口认得它们。
VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
)

SECTION_PREFIX = "## "


def _read_text(path: Path) -> str:
    """读文本文件：先按 UTF-8，出现替换符就认为其实是 GBK 系编码。"""
    raw = path.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    if "\ufffd" in text:
        text = raw.decode("gb18030", errors="replace")
    return text


def _parse_text(path: Path) -> str:
    return _read_text(path).strip()


def _extract_pdf_text(page: object) -> str:
    """优先用 layout 模式取文本（保留行列对齐），失败/为空再退回普通模式。

    layout 模式会把行首缩进保留成空格，所以这里只去掉行尾空白与空行。
    """
    text = ""
    try:
        text = page.extract_text(extraction_mode="layout") or ""  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - 老版本 pypdf 没有 layout 模式
        text = ""
    if not text.strip():
        text = page.extract_text() or ""  # type: ignore[attr-defined]
    lines = [line.rstrip() for line in text.splitlines()]
    return "\n".join(line for line in lines if line.strip())


def _parse_pdf(path: Path) -> str:
    """按页抽文字。

    - layout 模式保留行列（算法课件里的数组/标注不会再挤成一行）；
    - 完全相同的页只保留第一次出现（动画帧/重复页）；
    - 页码仍用真实页号，跳过的页不会让页码错位。
    """
    pages: list[str] = []
    seen: set[str] = set()
    for index, page in enumerate(PdfReader(path).pages, start=1):
        text = _extract_pdf_text(page)
        if not text or text in seen:
            continue
        seen.add(text)
        pages.append(f"{SECTION_PREFIX}第 {index} 页\n\n{text}")
    return "\n\n".join(pages)


_PAGE_NUMBER_PATTERNS = (
    re.compile(r"^[-—–]?\s*\d+\s*[-—–]?$"),
    re.compile(r"^第\s*\d+\s*页$"),
)


def _looks_like_page_number(text: str, page_index: int) -> bool:
    """页码/页脚数字不是正文：文本框里只有数字（或「第 N 页」）就丢掉。"""
    compact = text.strip()
    if compact == str(page_index):
        return True
    return any(pattern.match(compact) for pattern in _PAGE_NUMBER_PATTERNS)


def _shape_position(shape: object) -> tuple[int, int]:
    """按「从上到下、从左到右」的阅读顺序排形状；取不到位置就排最后。"""
    top = getattr(shape, "top", None)
    left = getattr(shape, "left", None)
    return (
        top if isinstance(top, int) else 10**12,
        left if isinstance(left, int) else 10**12,
    )


def _shape_text(shape: object) -> str:
    """提取一个形状里的文字：表格按行拼成 `a | b`，组合形状递归。"""
    if getattr(shape, "has_table", False):
        rows: list[str] = []
        for row in shape.table.rows:  # type: ignore[attr-defined]
            cells = [cell.text.strip() for cell in row.cells]
            if any(cells):
                rows.append(" | ".join(cells))
        return "\n".join(rows)

    children = getattr(shape, "shapes", None)
    if children is not None:  # 组合形状：先把子形状按位置排好再拼
        texts = [
            _shape_text(child).strip()
            for child in sorted(children, key=_shape_position)
        ]
        return "\n".join(text for text in texts if text)

    if not getattr(shape, "has_text_frame", False):
        return ""
    frame = getattr(shape, "text_frame", None)
    if frame is None:
        return ""
    paragraphs = [paragraph.text.strip() for paragraph in frame.paragraphs]
    return "\n".join(text for text in paragraphs if text)


def _parse_pptx(path: Path) -> str:
    """按页抽文字：按位置排序、跳过页码、支持表格与组合形状。"""
    slides: list[str] = []
    for index, slide in enumerate(Presentation(str(path)).slides, start=1):
        lines: list[str] = []
        for shape in sorted(slide.shapes, key=_shape_position):
            text = _shape_text(shape).strip()
            if not text or _looks_like_page_number(text, index):
                continue
            lines.append(text)
        if lines:
            slides.append(f"{SECTION_PREFIX}第 {index} 页\n\n" + "\n".join(lines))
    return "\n\n".join(slides)


def _parse_subtitle(path: Path) -> str:
    """把 .srt / .vtt 转成带时间轴的 Markdown。

    不用 Whisper 也能拿到「某句话在视频第几分钟」，这是 MVP 里最划算的一条路。
    """
    blocks: list[str] = []
    normalized = _read_text(path).replace("\r\n", "\n")
    for block in normalized.split("\n\n"):
        lines = [line.strip() for line in block.strip().splitlines() if line.strip()]
        # 去掉序号行和 WEBVTT 头
        lines = [line for line in lines if not line.isdigit() and line.upper() != "WEBVTT"]
        if len(lines) < 2 or "-->" not in lines[0]:
            continue
        start, _, end = lines[0].partition("-->")
        # 统一成 00:00:01 这种 8 位，顺带兼容逗号小数点两种写法
        start = start.strip().replace(",", ".")[:8]
        end = end.strip().replace(",", ".")[:8]
        blocks.append(f"{SECTION_PREFIX}{start}–{end}\n\n" + " ".join(lines[1:]))
    return "\n\n".join(blocks)


PARSERS: dict[str, ParserFn] = {
    ".md": _parse_text,
    ".txt": _parse_text,
    ".pdf": _parse_pdf,
    ".pptx": _parse_pptx,
    ".srt": _parse_subtitle,
    ".vtt": _parse_subtitle,
}


def fragmentize(markdown: str) -> list[tuple[str, str]]:
    """把带 `## ` 标记的 Markdown 切成 (locator, text) 片段。

    返回顺序与原文一致，id 由调用方按序号生成，所以同一份资料多次读取结果稳定。
    """
    if not markdown.strip():
        return []

    fragments: list[tuple[str, str]] = []
    locator = ""
    buffer: list[str] = []

    for line in markdown.splitlines():
        if line.startswith(SECTION_PREFIX):
            body = "\n".join(buffer).strip()
            if body:
                fragments.append((locator, body))
            locator = line[len(SECTION_PREFIX) :].strip()
            buffer = []
        else:
            buffer.append(line)

    body = "\n".join(buffer).strip()
    if body:
        fragments.append((locator, body))
    return fragments


def guess_genre(text: str) -> str:
    """按关键词猜体裁。MVP 用启发式即可，P2 接上 LLM 后再换成真正的分类。

    「答案」不再单独算习题 —— 讲解里常出现「答案是 O(log n)」，误判太多；
    只有明确出现「习题 / 练习 / 作业」才归为习题。
    """
    if any(word in text for word in ("习题", "练习", "作业")):
        return "习题"
    if any(word in text for word in ("例题", "例：", "例:", "求解", "证明")):
        return "例题"
    return "讲解"
