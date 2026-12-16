"""按扩展名分发的格式解析器。

设计要点：
- 新增一种格式 = 写一个函数 + 在 `PARSERS` 登记一行，下游（切片、接口、前端）完全不用改；
- 所有解析器的出口统一是「带定位标记的 Markdown」：
  PPT / PDF 用 `## 第 N 页`，字幕用 `## 00:03:20–00:06:10`；
- 切片（`fragmentize`）只认 `## ` 这种二级标题，所以不同来源的文本能用同一套逻辑变成片段。
"""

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


def _parse_pdf(path: Path) -> str:
    pages: list[str] = []
    for index, page in enumerate(PdfReader(path).pages, start=1):
        text = (page.extract_text() or "").strip()
        if text:
            pages.append(f"{SECTION_PREFIX}第 {index} 页\n\n{text}")
    return "\n\n".join(pages)


def _parse_pptx(path: Path) -> str:
    slides: list[str] = []
    for index, slide in enumerate(Presentation(str(path)).slides, start=1):
        lines: list[str] = []
        for shape in slide.shapes:
            if not getattr(shape, "has_text_frame", False):
                continue
            frame = getattr(shape, "text_frame", None)
            text = (frame.text if frame is not None else "").strip()
            if text:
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
    """按关键词猜体裁。MVP 用启发式即可，P2 接上 LLM 后再换成真正的分类。"""
    if any(word in text for word in ("习题", "练习", "作业", "答案")):
        return "习题"
    if any(word in text for word in ("例题", "例：", "例:", "求解", "证明")):
        return "例题"
    return "讲解"
