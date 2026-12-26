"""Office 文件转 PDF 预览（LibreOffice headless，带磁盘缓存）。

支持 doc/docx/xls/xlsx/ppt/pptx（以及 odt/ods/odp/rtf）。转换结果按
`<文件 id>-<大小>-<mtime>.pdf` 缓存在 `DATA_DIR/preview/`，同一文件只转一次。

服务器没装 LibreOffice 时抛 `PreviewError`，页面提示下载；`deploy/install.sh`
会尝试安装 libreoffice-writer/calc/impress。
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

from . import uploads

OFFICE_EXTS = {
    ".doc", ".docx", ".wps",
    ".xls", ".xlsx", ".et",
    ".ppt", ".pptx", ".dps",
    ".odt", ".ods", ".odp", ".rtf",
}

TIMEOUT = 120
CACHE_DAYS = 7
_LOCK = threading.Lock()
_LAST_CLEAN = 0.0


class PreviewError(Exception):
    """预览转换失败（未安装 LibreOffice、文件损坏、超时等）。"""


def is_office(name: str) -> bool:
    return Path(name or "").suffix.lower() in OFFICE_EXTS


def soffice_bin() -> str | None:
    return (os.environ.get("SOFFICE_BIN")
            or shutil.which("soffice")
            or shutil.which("libreoffice"))


def _cache_dir() -> Path:
    path = uploads.files_dir().parent / "preview"
    path.mkdir(parents=True, exist_ok=True)
    return path


def cache_path(item) -> Path:
    src = Path(item["stored_path"] or "")
    stat = src.stat()
    return _cache_dir() / f"{int(item['id'])}-{stat.st_size}-{int(stat.st_mtime)}.pdf"


def pdf_for(item) -> bytes:
    """返回该文件的 PDF 预览字节；失败抛 PreviewError。"""
    src = Path(item["stored_path"] or "")
    if not src.exists():
        raise PreviewError("文件已不存在")
    cache = cache_path(item)
    if cache.exists():
        return cache.read_bytes()

    exe = soffice_bin()
    if not exe:
        raise PreviewError(
            "服务器未安装 LibreOffice，暂时无法预览 Office 文件，请下载后查看。")

    with _LOCK:
        if cache.exists():
            return cache.read_bytes()
        _convert(exe, src, cache)
    _maybe_cleanup(cache.parent)
    return cache.read_bytes()


def _convert(exe: str, src: Path, cache: Path) -> None:
    profile = _cache_dir() / "lo-profile"
    profile.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="campusdesk-preview-"))
    out = work / "out"
    out.mkdir()
    try:
        cmd = [
            exe, "--headless", "--norestore", "--nodefault", "--nolockcheck",
            "--convert-to", "pdf", "--outdir", str(out),
            f"-env:UserInstallation=file://{profile}", str(src),
        ]
        try:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            raise PreviewError("文件转换超时，请下载后查看。") from None
        except OSError:
            raise PreviewError("无法启动 LibreOffice，请下载后查看。") from None
        pdf = out / (src.stem + ".pdf")
        if proc.returncode != 0 or not pdf.exists():
            detail = (proc.stderr or b"").decode("utf-8", "ignore").strip()
            if detail:
                print("PREVIEW FAIL", detail[:500], flush=True)
            raise PreviewError("该文件无法转换为预览，请下载后查看。")
        tmp = cache.with_suffix(".part")
        shutil.copyfile(pdf, tmp)
        tmp.replace(cache)
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _maybe_cleanup(folder: Path) -> None:
    """每小时最多清理一次：删除 7 天前的预览缓存。"""
    global _LAST_CLEAN
    now = time.time()
    if now - _LAST_CLEAN < 3600:
        return
    _LAST_CLEAN = now
    cutoff = now - CACHE_DAYS * 86400
    try:
        for p in folder.glob("*.pdf"):
            if p.stat().st_mtime < cutoff:
                p.unlink(missing_ok=True)
    except OSError:
        pass
