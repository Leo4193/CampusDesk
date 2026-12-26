"""部门云盘：每个部门一个根目录，支持多层文件夹、上传、拖动、删除。

约定：
- `parent_id` 为空表示部门根目录；文件夹可以嵌套，文件必须挂在文件夹（或根）下；
- 可见性：主席团 / root 能看全部 6 个部门，其他人只能看自己部门；
- 上传 / 新建文件夹 / 移动：能访问该部门云盘的人都可以；
- 删除：只有该部门负责人、主席团、root；
- 同一目录下不允许重名（上传/移动时自动加「 (2)」后缀）。
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from . import accounts, config
from .service import ValidationError

FOLDER = "folder"
FILE = "file"
NAME_MAX = config.DRIVE_NAME_MAX
_BAD_NAME = set('/\\:*?"<>|')


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _actor_email(actor) -> str:
    return actor["email"] or f"account:{actor['id']}"


def _actor_name(actor) -> str:
    return (actor["display_name"] or "").strip() or _actor_email(actor)


# ---------------------------------------------------------------- 权限

def is_super(actor) -> bool:
    return accounts.role_of(actor) in (config.ROLE_PRESIDIUM, config.ROLE_ROOT)


def own_dept_code(actor) -> str:
    return (actor["dept_code"] or "").strip() if actor else ""


def accessible_depts(actor) -> list[dict]:
    """能进入的部门：主席团/root 全部，其他人只有自己部门。"""
    if is_super(actor):
        return list(config.DEPARTMENTS)
    dept = config.DEPARTMENT_BY_CODE.get(own_dept_code(actor))
    return [dept] if dept else []


def require_dept(actor, code: str | None) -> dict:
    code = (code or "").strip()
    dept = config.DEPARTMENT_BY_CODE.get(code)
    if not dept:
        raise ValidationError("部门不存在")
    if is_super(actor):
        return dept
    if own_dept_code(actor) != code:
        raise ValidationError("只能访问本部门云盘")
    return dept


def can_delete(actor, dept_code: str) -> bool:
    """删除权限：本部门负责人 / 主席团 / root。"""
    if not accounts.has_permission(actor, "drive.delete"):
        return False
    return is_super(actor) or own_dept_code(actor) == dept_code


# ---------------------------------------------------------------- 名称

def clean_name(raw: str, *, forbid_sep: bool = False) -> str:
    text = (raw or "").strip()
    if forbid_sep and ("/" in text or "\\" in text):
        raise ValidationError("名称不能包含 / 或 \\")
    name = text.replace("\\", "/").split("/")[-1].strip()
    name = "".join(ch for ch in name if ch >= " " and ch not in _BAD_NAME).strip()
    if not name or name in (".", ".."):
        raise ValidationError("请输入名称")
    if len(name) > NAME_MAX:
        raise ValidationError(f"名称不能超过 {NAME_MAX} 个字符")
    return name


def _split_ext(name: str) -> tuple[str, str]:
    p = Path(name)
    return p.stem, p.suffix


def unique_name(db, dept: str, parent_id: int | None, name: str,
                exclude_id: int | None = None) -> str:
    """同目录重名时追加 (2)(3)…，保留扩展名。"""
    name = clean_name(name)
    stem, ext = _split_ext(name)
    candidate = name
    seq = 1
    while _name_exists(db, dept, parent_id, candidate, exclude_id):
        seq += 1
        candidate = f"{stem} ({seq}){ext}"
    return candidate


def _name_exists(db, dept: str, parent_id: int | None, name: str,
                 exclude_id: int | None = None) -> bool:
    sql = ("SELECT id FROM drive_item WHERE dept_code=?"
           " AND COALESCE(parent_id, 0)=COALESCE(?, 0) AND name=?")
    args: list = [dept, parent_id, name]
    if exclude_id is not None:
        sql += " AND id<>?"
        args.append(exclude_id)
    with db.connect() as conn:
        return conn.execute(sql, tuple(args)).fetchone() is not None


# ---------------------------------------------------------------- 读取

def get_item(db, item_id: int):
    with db.connect() as conn:
        return conn.execute("SELECT * FROM drive_item WHERE id=?",
                            (item_id,)).fetchone()


def get_item_in_dept(db, dept: str, item_id: int):
    row = get_item(db, item_id)
    if not row or row["dept_code"] != dept:
        return None
    return row


def list_items(db, dept: str, parent_id: int | None) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM drive_item WHERE dept_code=?"
            " AND COALESCE(parent_id, 0)=COALESCE(?, 0)"
            " ORDER BY CASE kind WHEN 'folder' THEN 0 ELSE 1 END, name COLLATE NOCASE, id",
            (dept, parent_id)).fetchall()
    return [dict(r) for r in rows]


def breadcrumb(db, dept: str, folder_id: int | None) -> list[dict]:
    """从根到当前文件夹的路径（不含部门根）。"""
    trail: list[dict] = []
    seen: set[int] = set()
    cur = folder_id
    while cur:
        if cur in seen:
            break
        seen.add(cur)
        row = get_item_in_dept(db, dept, cur)
        if not row or row["kind"] != FOLDER:
            break
        trail.append({"id": row["id"], "name": row["name"]})
        cur = row["parent_id"]
    trail.reverse()
    return trail


def _require_folder(db, dept: str, parent_id: int | None) -> None:
    if not parent_id:
        return
    row = get_item_in_dept(db, dept, int(parent_id))
    if not row:
        raise ValidationError("文件夹不存在")
    if row["kind"] != FOLDER:
        raise ValidationError("只能放进文件夹")


def stats(db, dept: str) -> dict:
    with db.connect() as conn:
        row = conn.execute(
            "SELECT"
            " SUM(CASE WHEN kind='folder' THEN 1 ELSE 0 END) AS folders,"
            " SUM(CASE WHEN kind='file' THEN 1 ELSE 0 END) AS files,"
            " COALESCE(SUM(CASE WHEN kind='file' THEN size ELSE 0 END), 0) AS bytes"
            " FROM drive_item WHERE dept_code=?", (dept,)).fetchone()
    return {"folders": int(row["folders"] or 0), "files": int(row["files"] or 0),
            "bytes": int(row["bytes"] or 0)}


def fmt_bytes(n) -> str:
    n = int(n or 0)
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{n / 1024:.1f} KB"
    if n < 1024 ** 3:
        return f"{n / (1024 * 1024):.1f} MB"
    return f"{n / (1024 ** 3):.2f} GB"


def quota(db, dept: str) -> dict:
    used = stats(db, dept)["bytes"]
    limit = int(config.DRIVE_QUOTA_BYTES)
    return {"used": used, "limit": limit, "remaining": max(0, limit - used)}


def check_quota(db, dept: str, incoming: int) -> None:
    """上传前检查部门云盘剩余容量。"""
    q = quota(db, dept)
    if int(incoming or 0) > q["remaining"]:
        raise ValidationError(
            f"部门云盘空间不足：已用 {fmt_bytes(q['used'])} / {fmt_bytes(q['limit'])}，"
            f"本次需要 {fmt_bytes(incoming)}。请先删除一些旧文件或分批上传。")


def all_stats(db) -> dict[str, dict]:
    out = {d["code"]: {"folders": 0, "files": 0, "bytes": 0}
           for d in config.DEPARTMENTS}
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT dept_code,"
            " SUM(CASE WHEN kind='folder' THEN 1 ELSE 0 END) AS folders,"
            " SUM(CASE WHEN kind='file' THEN 1 ELSE 0 END) AS files,"
            " COALESCE(SUM(CASE WHEN kind='file' THEN size ELSE 0 END), 0) AS bytes"
            " FROM drive_item GROUP BY dept_code").fetchall()
    for r in rows:
        if r["dept_code"] in out:
            out[r["dept_code"]] = {"folders": int(r["folders"] or 0),
                                   "files": int(r["files"] or 0),
                                   "bytes": int(r["bytes"] or 0)}
    return out


# ---------------------------------------------------------------- 写入

def _insert(db, actor, dept: str, parent_id: int | None, kind: str, name: str,
            *, size: int = 0, mime: str = "", stored_path: str = "") -> int:
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO drive_item(dept_code, parent_id, kind, name, size, mime,"
            " stored_path, created_by, created_at) VALUES(?,?,?,?,?,?,?,?,?)",
            (dept, parent_id, kind, name, int(size or 0), mime or None,
             stored_path or None, _actor_name(actor), _now()))
        item_id = int(cur.lastrowid)
        accounts.audit(conn, _actor_email(actor), f"drive.{kind}.add",
                       f"drive:{item_id}", f"{dept}/{name}")
        return item_id


def create_folder(db, actor, dept: str, parent_id: int | None, name: str) -> int:
    _require_folder(db, dept, parent_id)
    name = clean_name(name, forbid_sep=True)
    if _name_exists(db, dept, parent_id, name):
        raise ValidationError("当前目录已有同名文件或文件夹")
    return _insert(db, actor, dept, parent_id, FOLDER, name)


def save_upload(db, actor, dept: str, parent_id: int | None, *,
                path: str, name: str, size: int, mime: str = "") -> int:
    _require_folder(db, dept, parent_id)
    check_quota(db, dept, int(size or 0))
    name = unique_name(db, dept, parent_id, name)
    return _insert(db, actor, dept, parent_id, FILE, name, size=size,
                   mime=mime, stored_path=path)


def _descendants(db, dept: str, item_id: int) -> list[int]:
    out: list[int] = []
    frontier = [item_id]
    while frontier:
        cur = frontier.pop()
        out.append(cur)
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT id FROM drive_item WHERE dept_code=? AND parent_id=?",
                (dept, cur)).fetchall()
        frontier.extend(int(r["id"]) for r in rows)
    return out


def move(db, actor, dept: str, item_id: int, target_id: int | None) -> None:
    row = get_item_in_dept(db, dept, item_id)
    if not row:
        raise ValidationError("文件或文件夹不存在")
    _require_folder(db, dept, target_id)
    if target_id and int(target_id) == int(item_id):
        raise ValidationError("不能移动到自身")
    if target_id and int(target_id) in _descendants(db, dept, int(item_id)):
        raise ValidationError("不能移动到自己的子文件夹")
    if (row["parent_id"] or 0) == (int(target_id) if target_id else 0):
        return
    new_name = unique_name(db, dept, target_id, row["name"], exclude_id=item_id)
    with db.tx() as conn:
        conn.execute("UPDATE drive_item SET parent_id=?, name=? WHERE id=?",
                     (target_id, new_name, item_id))
        accounts.audit(conn, _actor_email(actor), "drive.move",
                       f"drive:{item_id}", f"{dept}/{row['name']} -> {target_id or 'root'}")
    return


def delete(db, actor, dept: str, item_id: int) -> int:
    if not can_delete(actor, dept):
        raise ValidationError("只有部门管理员或超级管理员可以删除")
    row = get_item_in_dept(db, dept, item_id)
    if not row:
        raise ValidationError("文件或文件夹不存在")
    ids = _descendants(db, dept, int(item_id))
    paths: list[str] = []
    with db.tx() as conn:
        rows = conn.execute(
            f"SELECT stored_path FROM drive_item WHERE id IN ({','.join('?' * len(ids))})",
            tuple(ids)).fetchall()
        paths = [r["stored_path"] for r in rows if r["stored_path"]]
        # 先删子项再删父项，避免自引用外键报错
        for i in reversed(ids):
            conn.execute("DELETE FROM drive_item WHERE id=?", (i,))
        accounts.audit(conn, _actor_email(actor), "drive.delete",
                       f"drive:{item_id}", f"{dept}/{row['name']} ({len(ids)} 项)")
    for p in paths:
        try:
            Path(p).unlink(missing_ok=True)
        except OSError:
            pass
    return len(ids)


# ---------------------------------------------------------------- 文件夹上传

def ensure_folder_path(db, actor, dept: str, parent_id: int | None,
                       segments: list[str]) -> int | None:
    """按「交接/2025」这样的相对路径逐级创建（或复用）文件夹，返回最深一层 id。"""
    cur = parent_id
    depth = 0
    for raw in segments:
        depth += 1
        if depth > 8:
            raise ValidationError("文件夹层级太深（最多 8 层）")
        name = clean_name(raw, forbid_sep=True)
        with db.connect() as conn:
            row = conn.execute(
                "SELECT id FROM drive_item WHERE dept_code=?"
                " AND COALESCE(parent_id, 0)=COALESCE(?, 0)"
                " AND kind='folder' AND name=?",
                (dept, cur, name)).fetchone()
        if row:
            cur = int(row["id"])
            continue
        cur = _insert(db, actor, dept, cur, FOLDER, name)
    return cur


# ---------------------------------------------------------------- 批量下载

MAX_ZIP_BYTES = 200 * 1024 * 1024


def _has_selected_ancestor(db, row, selected: set[int]) -> bool:
    cur = row["parent_id"]
    seen: set[int] = set()
    while cur and cur not in seen:
        if cur in selected:
            return True
        seen.add(cur)
        parent = get_item(db, cur)
        cur = parent["parent_id"] if parent else None
    return False


def zip_items(db, dept: str, ids: list[int]) -> tuple[bytes, int, int]:
    """把选中的文件 / 文件夹（递归）打成一个 zip。

    返回 (zip 字节, 文件数, 总字节数)。选中项的祖先也被选中时自动跳过子项。
    """
    import io
    import zipfile

    rows = []
    for item_id in ids:
        row = get_item_in_dept(db, dept, item_id)
        if row:
            rows.append(row)
    if not rows:
        raise ValidationError("请选择要下载的文件")
    selected = {int(r["id"]) for r in rows}
    roots = [r for r in rows if not _has_selected_ancestor(db, r, selected)]

    used: set[str] = set()
    count = 0
    total = 0

    def unique(entry: str) -> str:
        name = entry
        seq = 1
        while name in used:
            seq += 1
            stem, ext = _split_ext(entry)
            name = f"{stem} ({seq}){ext}"
        used.add(name)
        return name

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        def add(row, prefix: str) -> None:
            nonlocal count, total
            path = Path(row["stored_path"] or "")
            if row["kind"] == FILE:
                if not path.exists():
                    return
                size = path.stat().st_size
                if total + size > MAX_ZIP_BYTES:
                    raise ValidationError("选中的文件太大（超过 200 MB），请分批下载")
                zf.writestr(unique(prefix + row["name"]), path.read_bytes())
                count += 1
                total += size
                return
            base = prefix + row["name"] + "/"
            children = list_items(db, dept, row["id"])
            if not children:
                zf.writestr(base, b"")
                return
            for child in children:
                add(child, base)

        for root in roots:
            add(root, "")

    if count == 0 and not any(r["kind"] == FOLDER for r in roots):
        raise ValidationError("选中的文件已经不存在")
    return buf.getvalue(), count, total


def force_delete(db, dept: str, item_ids: list[int]) -> None:
    """内部使用：不校验权限，删除刚写入但上传失败的文件。"""
    ids = [int(i) for i in item_ids]
    if not ids:
        return
    paths: list[str] = []
    with db.tx() as conn:
        rows = conn.execute(
            f"SELECT stored_path FROM drive_item WHERE id IN ({','.join('?' * len(ids))})",
            tuple(ids)).fetchall()
        paths = [r["stored_path"] for r in rows if r["stored_path"]]
        for i in ids:
            conn.execute("DELETE FROM drive_item WHERE id=?", (i,))
    for p in paths:
        try:
            Path(p).unlink(missing_ok=True)
        except OSError:
            pass


def rename(db, actor, dept: str, item_id: int, name: str) -> str:
    """重命名文件/文件夹；所有能访问该部门云盘的人都可以改。"""
    require_dept(actor, dept)
    row = get_item_in_dept(db, dept, item_id)
    if not row:
        raise ValidationError("文件或文件夹不存在")
    base = clean_name(name, forbid_sep=True)
    if row["kind"] == FILE:
        # 文件格式固定：只允许改主文件名，扩展名沿用原名
        _stem, ext = _split_ext(row["name"])
        if ext and base.lower().endswith(ext.lower()):
            base = base[:-len(ext)].strip()
        if not base:
            raise ValidationError("请输入名称")
        name = base + ext
        if len(name) > NAME_MAX:
            raise ValidationError(f"名称不能超过 {NAME_MAX} 个字符")
    else:
        name = base
    if name == row["name"]:
        return name
    if _name_exists(db, dept, row["parent_id"], name, exclude_id=item_id):
        raise ValidationError("当前目录已有同名文件或文件夹")
    with db.tx() as conn:
        conn.execute("UPDATE drive_item SET name=? WHERE id=?", (name, item_id))
        accounts.audit(conn, _actor_email(actor), "drive.rename",
                       f"drive:{item_id}", f"{row['name']} -> {name}")
    return name
