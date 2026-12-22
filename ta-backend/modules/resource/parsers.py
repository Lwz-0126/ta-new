"""按扩展名分发的格式解析器。

设计要点：
- 新增一种格式 = 写一个函数 + 在 `PARSERS` 登记一行，下游（切片、接口、前端）完全不用改；
- 所有解析器的出口统一是「带定位标记的 Markdown」：
  PPT / PDF 用 `## 第 N 页`，字幕用 `## 00:03:20–00:06:10`；
- 切片（`fragmentize`）只认 `## ` 这种二级标题，所以不同来源的文本能用同一套逻辑变成片段。
"""

import math
import re
from collections.abc import Callable
from pathlib import Path

from lxml import etree
from pptx import Presentation
from pptx.enum.shapes import PP_PLACEHOLDER
from pptx.oxml.ns import qn
from pypdf import PdfReader

ParserFn = Callable[[Path], str]

# 视频转写归 speech 模块，这里只登记扩展名，让上传接口认得它们。
VIDEO_EXTENSIONS: frozenset[str] = frozenset(
    {".mp4", ".mov", ".m4v", ".webm", ".mkv", ".avi"}
)

SECTION_PREFIX = "## "


def _read_text(path: Path) -> str:
    """读文本文件：先按 UTF-8，出现替换符就认为其实是 GBK 系编码；顺手去掉 BOM。"""
    raw = path.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    if "\ufffd" in text:
        text = raw.decode("gb18030", errors="replace")
    return text.lstrip("\ufeff")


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


def _strip_pdf_chrome(pages: list[tuple[int, list[str]]]) -> list[tuple[int, str]]:
    """去掉跨页重复的页眉 / 页脚与纯页码行，返回 (真实页号, 正文)。

    只在「每页开头/结尾各两行」里找候选：同一行出现在大多数页面的页首/页尾就当作
    页眉页脚；短数字等于当前页号就当作页码。这样正文里重复出现的句子不会被误删。
    """
    if not pages:
        return []

    edge_counts: dict[str, int] = {}
    for _, lines in pages:
        edges = {
            line.strip() for line in lines[:2] + lines[-2:] if line.strip()
        }
        for line in edges:
            edge_counts[line] = edge_counts.get(line, 0) + 1

    threshold = max(3, math.ceil(len(pages) * 0.6))
    repeated = {
        line
        for line, count in edge_counts.items()
        if count >= threshold and len(line) <= 80
    }

    cleaned: list[tuple[int, str]] = []
    for index, lines in pages:
        kept: list[str] = []
        for position, line in enumerate(lines):
            stripped = line.strip()
            if not stripped:
                continue
            at_edge = position < 2 or position >= len(lines) - 2
            if at_edge and stripped in repeated:
                continue
            if at_edge and (
                stripped == str(index)
                or re.fullmatch(r"第\s*\d+\s*页", stripped)
            ):
                continue
            kept.append(line.rstrip())
        if kept:
            cleaned.append((index, "\n".join(kept)))
    return cleaned


def _parse_pdf(path: Path) -> str:
    """按页抽文字。

    - layout 模式保留行列（算法课件里的数组/标注不会再挤成一行）；
    - 去掉跨页重复的页眉/页脚与页码，内容相同的页只保留第一次出现；
    - 页码仍用真实页号，跳过的页不会让页码错位。
    """
    raw_pages: list[tuple[int, list[str]]] = []
    for index, page in enumerate(PdfReader(path).pages, start=1):
        text = _extract_pdf_text(page)
        if text:
            raw_pages.append((index, text.splitlines()))

    pages: list[str] = []
    seen: set[str] = set()
    for index, text in _strip_pdf_chrome(raw_pages):
        if not text or text in seen:
            continue
        seen.add(text)
        pages.append(f"{SECTION_PREFIX}第 {index} 页\n\n{text}")
    return "\n\n".join(pages)


_PAGE_NUMBER_PATTERNS = (
    re.compile(r"^第\s*\d+\s*页$"),
)


def _looks_like_page_number(text: str, page_index: int) -> bool:
    """页码 / 页脚数字不是正文：文本框只等于当前页号（含补零）或「第 N 页」就丢掉。

    不再把所有纯数字文本都当页码：课件里的数组元素（如一个文本框写「21」）要保留。
    """
    compact = text.strip()
    if compact == str(page_index):
        return True
    if compact.isdigit() and compact.lstrip("0") == str(page_index):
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


def _is_chrome_placeholder(shape: object) -> bool:
    """页眉 / 页脚 / 日期 / 页码占位符不算正文。"""
    try:
        if not getattr(shape, "is_placeholder", False):
            return False
        kind = shape.placeholder_format.type
    except Exception:  # noqa: BLE001
        return False
    return kind in {
        PP_PLACEHOLDER.HEADER,
        PP_PLACEHOLDER.FOOTER,
        PP_PLACEHOLDER.SLIDE_NUMBER,
        PP_PLACEHOLDER.DATE,
    }


def _chart_text(chart: object) -> str:
    """把图表里的标题、分类、系列数值转成可读文字。"""
    lines: list[str] = []
    try:
        if getattr(chart, "has_title", False):
            title = chart.chart_title.text_frame.text.strip()
            if title:
                lines.append(f"图表：{title}")
        plots = list(chart.plots)
        categories: list[str] = []
        if plots:
            try:
                categories = [str(item) for item in plots[0].categories]
            except Exception:  # noqa: BLE001
                categories = []
        for series in chart.series:
            name = (series.name or "").strip() or "未命名系列"
            pairs: list[str] = []
            for index, value in enumerate(series.values):
                label = categories[index] if index < len(categories) else str(index + 1)
                pairs.append(f"{label}={value}")
            if pairs:
                lines.append(f"系列 {name}：{'，'.join(pairs)}")
    except Exception:  # noqa: BLE001 - 图表结构千奇百怪，取不到就不影响文字提取
        return ""
    return "\n".join(lines)


def _smartart_lines(slide: object) -> list[str]:
    """SmartArt 的文字通常在独立的 diagramData 部件里，python-pptx 不直接暴露。

    从 slide 的关系里找到 diagramData 部件，按段落提取 `<a:t>` 文本。
    """
    lines: list[str] = []
    try:
        relationships = slide.part.rels.values()  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return lines
    for rel in relationships:
        if not getattr(rel, "reltype", "").endswith("/diagramData"):
            continue
        try:
            root = etree.fromstring(rel.target_part.blob)
        except Exception:  # noqa: BLE001
            continue
        found: list[str] = []
        for paragraph in root.iter(qn("a:p")):
            text = "".join(
                node.text or "" for node in paragraph.iter(qn("a:t"))
            ).strip()
            if text:
                found.append(text)
        if not found:
            text = "".join(
                node.text or "" for node in root.iter(qn("a:t")) if node.text
            ).strip()
            if text:
                found.append(text)
        lines.extend(found)
    # 同一页可能有多个图，去重保序
    return list(dict.fromkeys(lines))


def _slide_notes(slide: object) -> str:
    """讲稿备注：有备注页时把文字取出来（重点提示常写在这里）。"""
    try:
        if not getattr(slide, "has_notes_slide", False):
            return ""
        frame = slide.notes_slide.notes_text_frame  # type: ignore[attr-defined]
        return frame.text.strip() if frame is not None else ""
    except Exception:  # noqa: BLE001
        return ""


def _shape_text(shape: object) -> str:
    """提取一个形状里的文字：表格按行拼成 `a | b`，组合形状递归，图表转文字。"""
    if getattr(shape, "has_chart", False):
        return _chart_text(shape.chart)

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
    """按页抽文字：按位置排序、跳过页码/页眉页脚、支持表格 / 组合形状 / 图表 / SmartArt / 备注。"""
    slides: list[str] = []
    for index, slide in enumerate(Presentation(str(path)).slides, start=1):
        lines: list[str] = []
        for shape in sorted(slide.shapes, key=_shape_position):
            if _is_chrome_placeholder(shape):
                continue
            text = _shape_text(shape).strip()
            if not text or _looks_like_page_number(text, index):
                continue
            lines.append(text)

        lines.extend(_smartart_lines(slide))
        notes = _slide_notes(slide)
        if notes:
            lines.append(f"讲稿备注：\n{notes}")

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
