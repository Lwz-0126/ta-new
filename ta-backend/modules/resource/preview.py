"""把资料的某一页渲染成图片，供知识点旁边做“来源原页”预览。

只读原始文件，不修改 resource 内容：
- PDF：用 pypdfium2 渲染指定页；
- PPTX：用本机 Microsoft PowerPoint（Windows COM）一次性导出全部幻灯片后缓存；
- 缓存按资源 + 内容哈希分目录，原件替换后由 service 清掉旧缓存。

PPTX 预览是环境增强能力：没有 PowerPoint 时 PDF 仍可用，PPTX 前端会显示“无法预览”。
"""

import logging
import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from core.errors import ServiceError

logger = logging.getLogger(__name__)

PDF_EXT = ".pdf"
PPTX_EXT = ".pptx"
PDF_RENDER_SCALE = 1.5
POWERPOINT_TIMEOUT_SECONDS = 180
PPTX_FAILURE_COOLDOWN_SECONDS = 60

_PDF_LOCK = threading.Lock()
_PPTX_LOCK = threading.Lock()
# 导出失败后在内存里冷处理一分钟，避免同一份坏文件被逐页反复拉起 PowerPoint。
_PPTX_FAILED_UNTIL: dict[str, float] = {}

_POWERPOINT_SCRIPT = r"""
param([string]$Source, [string]$OutDir)
$ErrorActionPreference = 'Stop'
$before = @(Get-Process POWERPNT -ErrorAction SilentlyContinue).Count
$ppt = $null
$pres = $null
try {
    $ppt = New-Object -ComObject PowerPoint.Application
    $pres = $ppt.Presentations.Open($Source, $true, $false, $false)
    New-Item -ItemType Directory -Force -Path $OutDir | Out-Null
    $w = [double]$pres.PageSetup.SlideWidth
    $h = [double]$pres.PageSetup.SlideHeight
    $outW = 1600
    $outH = [int][Math]::Round($outW * $h / $w)
    foreach ($slide in $pres.Slides) {
        $out = Join-Path $OutDir ("slide-{0:D4}.png" -f $slide.SlideIndex)
        $slide.Export($out, "PNG", $outW, $outH)
    }
} finally {
    if ($null -ne $pres) { $pres.Close() }
    if ($null -ne $ppt) {
        if ($before -eq 0) { $ppt.Quit() }
        [void][System.Runtime.InteropServices.Marshal]::ReleaseComObject($ppt)
    }
}
"""


class PagePreviewUnavailable(ServiceError):
    code = "PAGE_PREVIEW_UNAVAILABLE"
    default_detail = "这份资料暂时无法生成页面预览"


class PagePreviewNotFound(ServiceError):
    code = "PAGE_PREVIEW_NOT_FOUND"
    default_detail = "没有找到这一页"
    status_code = 404


def _target(cache_dir: Path, prefix: str, page: int) -> Path:
    return cache_dir / f"{prefix}-{page:04d}.png"


def ensure_page_preview(
    source: Path, *, ext: str, page: int, cache_dir: Path
) -> Path:
    """返回第 page 页的 PNG 缓存路径（page 从 1 开始）。"""
    if page < 1:
        raise PagePreviewNotFound()
    normalized = ext.lower()
    if normalized not in {PDF_EXT, PPTX_EXT}:
        raise PagePreviewUnavailable("只有 PDF / PPTX 支持来源原页预览")
    if not source.is_file():
        raise PagePreviewUnavailable("原始文件不存在")

    if normalized == PDF_EXT:
        return _ensure_pdf_page(source, page, cache_dir)
    return _ensure_pptx_page(source, page, cache_dir)


def _ensure_pdf_page(source: Path, page: int, cache_dir: Path) -> Path:
    target = _target(cache_dir, "page", page)
    if target.is_file():
        return target
    with _PDF_LOCK:
        if target.is_file():
            return target
        try:
            import pypdfium2 as pdfium
        except ImportError as exc:  # 依赖没装时返回可读业务错误，而不是 500
            raise PagePreviewUnavailable("缺少 PDF 页面渲染组件，请重新安装后端依赖") from exc
        cache_dir.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
        try:
            document = pdfium.PdfDocument(str(source))
            try:
                if page > len(document):
                    raise PagePreviewNotFound()
                image = document[page - 1].render(scale=PDF_RENDER_SCALE).to_pil()
                image.save(temp, format="PNG")
            finally:
                document.close()
            os.replace(temp, target)
        except PagePreviewNotFound:
            raise
        except Exception as exc:
            logger.warning("PDF preview render failed: resource page=%s: %s", page, exc)
            raise PagePreviewUnavailable("PDF 页面渲染失败") from exc
        finally:
            temp.unlink(missing_ok=True)
    return target


def _ensure_pptx_page(source: Path, page: int, cache_dir: Path) -> Path:
    target = _target(cache_dir, "slide", page)
    if target.is_file():
        return target

    # 先用 python-pptx 判断页数，避免为非法页启动 PowerPoint。
    try:
        from pptx import Presentation

        slide_count = len(Presentation(str(source)).slides)
    except Exception as exc:
        logger.warning("PPTX open failed for preview: %s", exc)
        raise PagePreviewUnavailable("PPTX 文件无法读取，暂时无法生成页面预览") from exc
    if page > slide_count:
        raise PagePreviewNotFound()

    with _PPTX_LOCK:
        if target.is_file():
            return target
        cache_key = str(cache_dir.resolve())
        if time.monotonic() < _PPTX_FAILED_UNTIL.get(cache_key, 0.0):
            raise PagePreviewUnavailable(
                "这份 PPTX 最近导出失败；PPTX 页面预览需要 Windows 和 Microsoft PowerPoint，且原文件需能正常打开"
            )
        cache_dir.mkdir(parents=True, exist_ok=True)
        try:
            _run_powerpoint_export(source, cache_dir)
        except PagePreviewUnavailable:
            _PPTX_FAILED_UNTIL[cache_key] = time.monotonic() + PPTX_FAILURE_COOLDOWN_SECONDS
            raise
        if not target.is_file():
            _PPTX_FAILED_UNTIL[cache_key] = time.monotonic() + PPTX_FAILURE_COOLDOWN_SECONDS
            raise PagePreviewUnavailable(
                "幻灯片导出失败；PPTX 页面预览需要 Windows 和 Microsoft PowerPoint"
            )
        _PPTX_FAILED_UNTIL.pop(cache_key, None)
    return target


def _run_powerpoint_export(source: Path, out_dir: Path) -> None:
    """调用本机 PowerPoint 把全部幻灯片导出为 slide-0001.png...。"""
    if os.name != "nt":
        raise PagePreviewUnavailable(
            "PPTX 页面预览需要 Windows 和 Microsoft PowerPoint；请下载原件查看"
        )
    powershell = shutil.which("powershell.exe") or shutil.which("powershell")
    if not powershell:
        raise PagePreviewUnavailable("未找到 PowerShell，无法启动 PowerPoint 导出")

    script_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w", suffix=".ps1", delete=False, encoding="ascii"
        ) as handle:
            handle.write(_POWERPOINT_SCRIPT)
            script_path = Path(handle.name)
        completed = subprocess.run(
            [
                powershell,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(script_path),
                "-Source",
                str(source),
                "-OutDir",
                str(out_dir),
            ],
            capture_output=True,
            text=True,
            timeout=POWERPOINT_TIMEOUT_SECONDS,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        logger.warning("PowerPoint preview export timed out for %s", source)
        raise PagePreviewUnavailable("PPTX 页面导出超时，请稍后重试") from exc
    except OSError as exc:
        logger.warning("PowerPoint preview export failed to start: %s", exc)
        raise PagePreviewUnavailable("无法启动 PowerPoint 页面导出") from exc
    finally:
        if script_path is not None:
            script_path.unlink(missing_ok=True)

    if completed.returncode != 0:
        logger.warning(
            "PowerPoint preview export failed (%s): %s",
            completed.returncode,
            (completed.stderr or "").strip()[-800:],
        )
        for partial in out_dir.glob("slide-*.png"):
            partial.unlink(missing_ok=True)
        raise PagePreviewUnavailable(
            "PPTX 页面预览需要 Windows 和 Microsoft PowerPoint；请下载原件查看"
        )
