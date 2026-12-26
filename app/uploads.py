"""文件上传：multipart/form-data 解析 + 附件落盘。

标准库的 `http.server` 不会解析 multipart，这里自己实现最小可用版本：
- 只接受 `multipart/form-data`
- 总大小与单文件大小都有上限
- 文件名只取 basename，扩展名走白名单
- 落盘名随机，原文件名存库（避免路径穿越与重名覆盖）
"""

from __future__ import annotations

import hashlib
import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path

from . import config
from .service import ValidationError

MAX_TOTAL = 30 * 1024 * 1024          # 单次请求上限
MAX_FILE = 20 * 1024 * 1024           # 单个文件上限
BOUNDARY_RE = re.compile(r'boundary="?([^";]+)"?', re.I)
NAME_RE = re.compile(r'name="([^"]*)"')
FILENAME_RE = re.compile(r'filename="([^"]*)"')


@dataclass
class FilePart:
    field: str
    filename: str
    content_type: str
    data: bytes

    @property
    def size(self) -> int:
        return len(self.data)


def is_multipart(h) -> bool:
    return (h.headers.get("Content-Type") or "").lower().startswith("multipart/form-data")


def read_form(h, max_total: int = MAX_TOTAL) -> tuple[dict, list[FilePart]]:
    """返回 (普通字段, 文件列表)。"""
    ctype = h.headers.get("Content-Type") or ""
    m = BOUNDARY_RE.search(ctype)
    if not m:
        raise ValidationError("上传格式不正确")
    boundary = ("--" + m.group(1)).encode()

    try:
        length = int(h.headers.get("Content-Length") or 0)
    except ValueError:
        raise ValidationError("Content-Length 不合法")
    if length <= 0:
        raise ValidationError("请求为空")
    if length > max_total:
        raise ValidationError(f"上传内容超过 {max_total // (1024 * 1024)}MB")

    raw = h.rfile.read(length)
    fields: dict[str, str] = {}
    files: list[FilePart] = []

    for chunk in raw.split(boundary):
        if not chunk or chunk.startswith(b"--"):
            continue
        chunk = chunk.lstrip(b"\r\n")
        if chunk.endswith(b"--\r\n"):
            chunk = chunk[:-4]
        elif chunk.endswith(b"\r\n"):
            chunk = chunk[:-2]
        if b"\r\n\r\n" not in chunk:
            continue
        head_raw, body = chunk.split(b"\r\n\r\n", 1)
        headers = {}
        for line in head_raw.decode("utf-8", "ignore").split("\r\n"):
            if ":" in line:
                k, v = line.split(":", 1)
                headers[k.strip().lower()] = v.strip()
        disposition = headers.get("content-disposition", "")
        name_m = NAME_RE.search(disposition)
        if not name_m:
            continue
        field = name_m.group(1)
        file_m = FILENAME_RE.search(disposition)
        if file_m and file_m.group(1):
            if len(body) > MAX_FILE:
                raise ValidationError(f"单个文件不能超过 {MAX_FILE // (1024 * 1024)}MB")
            files.append(FilePart(
                field=field,
                filename=safe_name(file_m.group(1)),
                content_type=headers.get("content-type", ""),
                data=body))
        else:
            fields[field] = body.decode("utf-8", "ignore").strip()
    return fields, files


def safe_name(raw: str) -> str:
    name = (raw or "").replace("\\", "/").split("/")[-1].strip()
    name = re.sub(r"[\x00-\x1f<>:\"|?*]", "_", name)
    return name[:80] or "file"


def files_dir() -> Path:
    base = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
    path = base / "files"
    path.mkdir(parents=True, exist_ok=True)
    return path


def save_file(part: FilePart, *, subdir: str,
              allowed_exts: set[str] | None = None) -> dict:
    """落盘保存。`allowed_exts` 为 None 表示不限格式（部门云盘用）。"""
    ext = Path(part.filename).suffix.lower()
    if allowed_exts is not None and ext not in allowed_exts:
        raise ValidationError(
            f"不支持的附件类型 {ext or '（无扩展名）'}，允许：{', '.join(sorted(allowed_exts))}")
    if part.size == 0:
        raise ValidationError(f"文件 {part.filename} 是空的")
    target_dir = files_dir() / subdir
    target_dir.mkdir(parents=True, exist_ok=True)
    stored = f"{secrets.token_hex(8)}{ext}"
    path = target_dir / stored
    path.write_bytes(part.data)
    return {
        "path": str(path),
        "name": part.filename,
        "size": part.size,
        "sha256": hashlib.sha256(part.data).hexdigest(),
        "mime": part.content_type or guess_mime(ext),
    }


def guess_mime(ext: str) -> str:
    return {
        ".pdf": "application/pdf",
        ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
        ".webp": "image/webp",
        ".doc": "application/msword",
        ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    }.get(ext, "application/octet-stream")


def pick(files: list[FilePart], field: str) -> list[FilePart]:
    return [f for f in files if f.field == field]


def require_count(files: list[FilePart], field: str, minimum: int, maximum: int,
                  label: str) -> list[FilePart]:
    got = pick(files, field)
    if len(got) < minimum:
        raise ValidationError(f"{label}至少上传 {minimum} 个")
    if len(got) > maximum:
        raise ValidationError(f"{label}最多上传 {maximum} 个")
    return got
