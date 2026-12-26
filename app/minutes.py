"""部门例会纪要的业务层。

流程：
1. 超级管理员「发布工作」（一条 minutes_task：标题 / 说明 / 截止日期）；
2. 各部门管理员在「部门例会 → 纪要」里用富文本编辑器上传本部门纪要
   （一个部门在一期工作里只有一条记录，可反复修改）；
3. 超级管理员「结束工作」后只能查看，不能再改。
"""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from . import accounts, config, richtext

ROOT = Path(__file__).resolve().parent.parent
# 正式模板（学生事务中心的会议纪要红头格式），随 assets 一起部署
TEMPLATE_DOCX = ROOT / "assets" / "templates" / "部门例会会议纪要模版.docx"


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- 工作（task）

def list_tasks(db, limit: int = 60) -> list[dict]:
    """全部工作，带提交进度。"""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT t.*,"
            " (SELECT COUNT(*) FROM minutes m WHERE m.task_id = t.id) AS n_submitted"
            " FROM minutes_task t ORDER BY t.id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_task(db, task_id: int):
    with db.connect() as conn:
        return conn.execute("SELECT * FROM minutes_task WHERE id=?",
                            (task_id,)).fetchone()


def open_tasks(db) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM minutes_task WHERE closed_at IS NULL"
            " ORDER BY id DESC").fetchall()
    return [dict(r) for r in rows]


def validate_task(title: str, note: str, due_at: str,
                  week_no) -> tuple[str, str, str, int]:
    title = (title or "").strip()
    note = (note or "").strip()
    due_at = (due_at or "").strip()
    if len(title) < config.MINUTES_TITLE_MIN:
        raise ValueError("标题不能为空")
    if len(title) > config.MINUTES_TITLE_MAX:
        raise ValueError(f"标题不能超过 {config.MINUTES_TITLE_MAX} 字")
    if len(note) > config.MINUTES_NOTE_MAX:
        raise ValueError(f"说明不能超过 {config.MINUTES_NOTE_MAX} 字")
    try:
        week = int(week_no)
    except (TypeError, ValueError):
        raise ValueError("请选择教学周") from None
    if not (config.MINUTES_WEEK_MIN <= week <= config.MINUTES_WEEK_MAX):
        raise ValueError(f"教学周应在 {config.MINUTES_WEEK_MIN}–"
                         f"{config.MINUTES_WEEK_MAX} 之间")
    if not due_at:
        raise ValueError("请选择截止日期")
    try:
        datetime.strptime(due_at, "%Y-%m-%d")
    except ValueError:
        raise ValueError("截止日期格式应为 YYYY-MM-DD") from None
    return title, note, due_at, week


def publish(db, actor_email: str, title: str, note: str, due_at: str,
            week_no) -> int:
    title, note, due_at, week = validate_task(title, note, due_at, week_no)
    actor = (actor_email or "").strip()
    if not actor:
        # published_by 是 NOT NULL；宁可给一句人话，也不要抛 IntegrityError
        raise ValueError("缺少发布人信息，请重新登录后再试")
    now = _now()
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO minutes_task(title, week_no, note, due_at, published_by,"
            " published_at) VALUES(?,?,?,?,?,?)",
            (title, week, note, due_at, actor, now))
        task_id = int(cur.lastrowid)
        accounts.audit(conn, actor, "minutes.publish", f"minutes_task:{task_id}",
                       f"第 {week} 周 {title}")
    return task_id


def close_task(db, actor_email: str, task_id: int) -> None:
    task = get_task(db, task_id)
    if not task:
        raise ValueError("工作不存在")
    if task["closed_at"]:
        raise ValueError("该工作已结束")
    with db.tx() as conn:
        conn.execute("UPDATE minutes_task SET closed_at=?, closed_by=? WHERE id=?",
                     (_now(), actor_email, task_id))
        accounts.audit(conn, actor_email, "minutes.close",
                       f"minutes_task:{task_id}", task["title"])


def reopen_task(db, actor_email: str, task_id: int) -> None:
    task = get_task(db, task_id)
    if not task:
        raise ValueError("工作不存在")
    if not task["closed_at"]:
        raise ValueError("该工作还在进行中")
    with db.tx() as conn:
        conn.execute("UPDATE minutes_task SET closed_at=NULL, closed_by=NULL"
                     " WHERE id=?", (task_id,))
        accounts.audit(conn, actor_email, "minutes.reopen",
                       f"minutes_task:{task_id}", task["title"])


def update_task(db, actor_email: str, task_id: int, title: str, note: str,
                due_at: str, week_no) -> None:
    """修改已发布工作的标题/教学周/截止日期/说明（已提交的纪要不受影响）。"""
    task = get_task(db, task_id)
    if not task:
        raise ValueError("工作不存在")
    title, note, due_at, week = validate_task(title, note, due_at, week_no)
    with db.tx() as conn:
        conn.execute(
            "UPDATE minutes_task SET title=?, week_no=?, note=?, due_at=?"
            " WHERE id=?", (title, week, note, due_at, task_id))
        accounts.audit(conn, actor_email, "minutes.update_task",
                       f"minutes_task:{task_id}", title)


def delete_task(db, actor_email: str, task_id: int, confirm_title: str = "") -> dict:
    """删除一期工作及其全部部门纪要。必须原样输入标题才执行。"""
    task = get_task(db, task_id)
    if not task:
        raise ValueError("工作不存在")
    if (confirm_title or "").strip() != task["title"]:
        raise ValueError("标题不一致，未删除")
    with db.tx() as conn:
        n = conn.execute("SELECT COUNT(*) c FROM minutes WHERE task_id=?",
                         (task_id,)).fetchone()["c"]
        conn.execute("DELETE FROM minutes WHERE task_id=?", (task_id,))
        conn.execute("DELETE FROM minutes_task WHERE id=?", (task_id,))
        accounts.audit(conn, actor_email, "minutes.delete_task",
                       f"minutes_task:{task_id}",
                       f"{task['title']}（含 {n} 个部门提交）")
    return {"deleted": int(n)}


def due_state(task) -> str:
    """截止状态文案：已结束 / 已逾期 / 剩余天数。"""
    if task["closed_at"]:
        return "已结束"
    due = task["due_at"] or ""
    if not due:
        return "无截止日期"
    try:
        d = datetime.strptime(due, "%Y-%m-%d").date()
    except ValueError:
        return ""
    left = (d - date.today()).days
    if left < 0:
        return f"已逾期 {-left} 天"
    if left == 0:
        return "今天截止"
    return f"剩余 {left} 天"


# ---------------------------------------------------------------- 纪要（minutes）

def is_late(task, submission) -> bool:
    """首次提交晚于截止日期 → 补交。没有截止日期或未提交都不算。"""
    if not task or not submission:
        return False
    due = (task["due_at"] or "").strip()
    if not due:
        return False
    return (submission["submitted_at"] or "")[:10] > due


def is_overdue(task) -> bool:
    """今天已经超过截止日期（还没结束也可以继续交，只是会记成补交）。"""
    due = (task["due_at"] or "").strip() if task else ""
    if not due or task["closed_at"]:
        return False
    return due < date.today().isoformat()


def dept_status(db, task_id: int, task=None) -> list[dict]:
    """六个部门的提交状态（未提交的也在列表里）。"""
    task = task or get_task(db, task_id)
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM minutes WHERE task_id=?",
                            (task_id,)).fetchall()
    got = {r["dept_code"]: dict(r) for r in rows}
    out = []
    for d in config.DEPARTMENTS:
        item = got.get(d["code"])
        out.append({
            "code": d["code"], "full": d["full"], "short": d["short"],
            "submitted": item is not None,
            "late": is_late(task, item),
            "author_name": (item or {}).get("author_name") or "",
            "author_email": (item or {}).get("author_email") or "",
            "updated_at": (item or {}).get("updated_at") or "",
            "submitted_at": (item or {}).get("submitted_at") or "",
            "plain_len": (item or {}).get("plain_len") or 0,
            "html": (item or {}).get("content_html") or "",
            "file_path": (item or {}).get("file_path") or "",
            "file_name": (item or {}).get("file_name") or "",
            "file_size": (item or {}).get("file_size") or 0,
            "has_file": bool((item or {}).get("file_path")),
        })
    return out


def submissions(db, task_id: int) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM minutes WHERE task_id=? ORDER BY dept_code", (task_id,)).fetchall()
    return [dict(r) for r in rows]


def get_submission(db, task_id: int, dept_code: str):
    with db.connect() as conn:
        return conn.execute(
            "SELECT * FROM minutes WHERE task_id=? AND dept_code=?",
            (task_id, dept_code)).fetchone()


def dept_history(db, dept_code: str, limit: int = 50) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT m.*, t.title, t.week_no, t.due_at, t.closed_at FROM minutes m"
            " JOIN minutes_task t ON t.id = m.task_id"
            " WHERE m.dept_code=? ORDER BY t.id DESC LIMIT ?",
            (dept_code, limit)).fetchall()
    return [dict(r) for r in rows]


def save(db, account, task_id: int, html: str) -> dict:
    """（旧版）保存富文本纪要。v3.21 起前台改为上传 Word，这里只保留兼容。"""
    task = get_task(db, task_id)
    if not task:
        raise ValueError("工作不存在，可能已被删除")
    if task["closed_at"]:
        raise ValueError("该工作已结束，不能再修改")
    dept_code = (account["dept_code"] or "").strip()
    dept = config.DEPARTMENT_BY_CODE.get(dept_code)
    if not dept:
        raise ValueError("当前账号没有部门，无法上传部门纪要")

    raw = html or ""
    if len(raw) > config.MINUTES_HTML_MAX:
        raise ValueError(f"纪要内容过长（{len(raw)} 字符），请精简后再保存")
    clean = richtext.sanitize(raw, max_len=config.MINUTES_HTML_MAX)
    text = richtext.plain_text(clean)
    if not text:
        raise ValueError("纪要内容不能为空")
    if len(text) > config.MINUTES_TEXT_MAX:
        raise ValueError(f"纪要正文不能超过 {config.MINUTES_TEXT_MAX} 字")

    now = _now()
    # 系统最高管理员没有邮箱，author_email 又是 NOT NULL，这里兜一个稳定标识
    email = account["email"] or f"account:{account['id']}"
    actor = account["display_name"] or email
    with db.tx() as conn:
        row = conn.execute("SELECT id FROM minutes WHERE task_id=? AND dept_code=?",
                           (task_id, dept_code)).fetchone()
        if row:
            minutes_id = int(row["id"])
            conn.execute(
                "UPDATE minutes SET content_html=?, plain_len=?, author_email=?,"
                " author_name=?, updated_at=? WHERE id=?",
                (clean, len(text), email, actor, now, minutes_id))
            accounts.audit(conn, email, "minutes.update",
                           f"minutes:{minutes_id}", f"task:{task_id}")
        else:
            cur = conn.execute(
                "INSERT INTO minutes(task_id, dept_code, dept_full, content_html,"
                " plain_len, author_email, author_name, submitted_at, updated_at)"
                " VALUES(?,?,?,?,?,?,?,?,?)",
                (task_id, dept_code, dept["full"], clean, len(text),
                 email, actor, now, now))
            minutes_id = int(cur.lastrowid)
            accounts.audit(conn, email, "minutes.save",
                           f"minutes:{minutes_id}", f"task:{task_id}")
    return {"id": minutes_id, "chars": len(text)}


def save_file(db, account, task_id: int, *, path: str, name: str, size: int) -> dict:
    """保存部门上传的 Word 纪要（一个部门一期一份，重新上传即替换）。"""
    task = get_task(db, task_id)
    if not task:
        raise ValueError("工作不存在，可能已被删除")
    if task["closed_at"]:
        raise ValueError("该工作已结束，不能再修改")
    dept_code = (account["dept_code"] or "").strip()
    dept = config.DEPARTMENT_BY_CODE.get(dept_code)
    if not dept:
        raise ValueError("当前账号没有部门，无法上传部门纪要")

    now = _now()
    email = account["email"] or f"account:{account['id']}"
    actor = account["display_name"] or email
    old_path = ""
    with db.tx() as conn:
        row = conn.execute("SELECT id, file_path FROM minutes"
                           " WHERE task_id=? AND dept_code=?",
                           (task_id, dept_code)).fetchone()
        if row:
            minutes_id = int(row["id"])
            old_path = row["file_path"] or ""
            conn.execute(
                "UPDATE minutes SET content_html='', plain_len=0, file_path=?,"
                " file_name=?, file_size=?, author_email=?, author_name=?,"
                " updated_at=? WHERE id=?",
                (path, name, int(size or 0), email, actor, now, minutes_id))
            accounts.audit(conn, email, "minutes.update_file",
                           f"minutes:{minutes_id}", f"task:{task_id} {name}")
        else:
            cur = conn.execute(
                "INSERT INTO minutes(task_id, dept_code, dept_full, content_html,"
                " plain_len, file_path, file_name, file_size, author_email,"
                " author_name, submitted_at, updated_at)"
                " VALUES(?,?,?,'',0,?,?,?,?,?,?,?)",
                (task_id, dept_code, dept["full"], path, name, int(size or 0),
                 email, actor, now, now))
            minutes_id = int(cur.lastrowid)
            accounts.audit(conn, email, "minutes.save_file",
                           f"minutes:{minutes_id}", f"task:{task_id} {name}")
    if old_path and old_path != path:
        try:
            from pathlib import Path
            Path(old_path).unlink(missing_ok=True)
        except OSError:
            pass
    return {"id": minutes_id, "name": name}


def submission_path(submission) -> str:
    """有 Word 文件就返回文件路径，旧版文字纪要返回空串。"""
    return (submission["file_path"] or "") if submission else ""


def _legacy_docx(task, dept: dict, submission) -> bytes:
    """把旧版文字纪要转成一份 Word（导出时补齐历史数据用）。"""
    from . import docxgen

    doc = docxgen.Docx()
    doc.heading(f"{dept['short']} · 第 {task['week_no'] or '—'} 周", size=26)
    blocks = richtext.to_blocks(submission["content_html"] or "")
    submitted_at = submission["submitted_at"] if "submitted_at" in submission.keys() else ""
    if submitted_at and is_late(task, submission):
        doc.paragraph(f"补交（{submitted_at[:16]}）", size=18)
    if blocks:
        doc.blocks(blocks, size=21)
    else:
        doc.paragraph("（内容为空）", size=21)
    return doc.build()


def template_docx() -> bytes:
    """部门纪要模板：优先用 assets 里的正式模板，文件缺失时现场生成一份兜底。"""
    if TEMPLATE_DOCX.exists():
        return TEMPLATE_DOCX.read_bytes()

    from . import docxgen

    doc = docxgen.Docx()
    doc.heading("部门例会纪要", size=34, align="center", after=200)
    doc.paragraph("部门：________________　　教学周：第 ____ 周　　"
                  "会议日期：______年____月____日", size=21, after=160)
    for title in ("一、本周工作总结", "二、存在的问题", "三、下周工作计划", "四、其他事项"):
        doc.heading(title, size=24, before=140, after=60)
        doc.paragraph("（在此填写）", size=21, after=120)
    doc.paragraph("提示：直接在本文件里填写后保存为 .docx，再回到系统「例会纪要」页面上传即可。",
                  size=18)
    return doc.build()


def submission_download(db, task_id: int, dept_code: str) -> tuple[bytes, str]:
    """取某部门这一期的 Word（旧版文字纪要现场转 docx）。"""
    from pathlib import Path

    task = get_task(db, task_id)
    if not task:
        raise ValueError("工作不存在")
    sub = get_submission(db, task_id, dept_code)
    if not sub:
        raise ValueError("该部门还没有提交纪要")
    dept = config.DEPARTMENT_BY_CODE.get(dept_code, {"short": dept_code})
    if sub["file_path"]:
        p = Path(sub["file_path"])
        if not p.exists():
            raise ValueError("文件不见了，请让该部门重新上传")
        return p.read_bytes(), sub["file_name"] or p.name
    if sub["content_html"]:
        name = f"{dept['short']}_第{task['week_no'] or 0}周_例会纪要.docx"
        return _legacy_docx(task, dept, sub), name
    raise ValueError("该部门还没有提交纪要")


def export_zip(db, task_id: int) -> tuple[bytes, str]:
    """把各部门上传的 Word 按期打包：1_第X周_综合.docx（按部门顺序 1-6）。

    旧版文字纪要会自动转成同名的 .docx，保证历史数据也能导出。
    """
    import io
    import zipfile
    from pathlib import Path

    task = get_task(db, task_id)
    if not task:
        raise ValueError("工作不存在")
    week = task["week_no"] or 0
    buf = io.BytesIO()
    count = 0
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for idx, d in enumerate(config.DEPARTMENTS, start=1):
            sub = get_submission(db, task_id, d["code"])
            if not sub:
                continue
            base = f"{idx}_第{week}周_{d['short']}"
            path = sub["file_path"] or ""
            if path and Path(path).exists():
                suffix = Path(sub["file_name"] or path).suffix or ".docx"
                zf.writestr(base + suffix, Path(path).read_bytes())
            elif sub["content_html"]:
                zf.writestr(base + ".docx", _legacy_docx(task, d, sub))
            else:
                continue
            count += 1
    if not count:
        raise ValueError("还没有部门提交纪要，暂时不能导出")
    name = f"{task['title']}-第{week}周-例会纪要.zip"
    return buf.getvalue(), name


# ---------------------------------------------------------------- 导出 Word

def export_docx(db, task_id: int) -> tuple[bytes, str]:
    """把六个部门的纪要按部门顺序导成一个 A4 竖开 Word：
    标题 + 1 列 × 6 行的表格，每行一个部门（部门名 + 正文），从上到下依次排列。

    题头只保留标题：截止日期、说明、导出时间等信息不进文件。"""
    from . import docxgen

    task = get_task(db, task_id)
    if not task:
        raise ValueError("工作不存在")
    depts = dept_status(db, task_id, task)

    doc = docxgen.Docx()
    doc.heading(f"{task['title']}（第 {task['week_no']} 周）", size=28)

    cells = []
    for d in depts:
        title = f"{d['short']} · {d['full']}"
        if not d["submitted"]:
            cells.append({"title": title, "blocks": [
                {"kind": "p", "runs": [{"text": "（未提交）", "bold": False,
                                        "italic": True, "underline": False,
                                        "strike": False, "mono": False}],
                 "ordered": False, "index": 0}]})
            continue
        blocks = richtext.to_blocks(d["html"])
        if d["late"]:
            blocks.insert(0, {"kind": "p", "runs": [
                {"text": f"补交（{d['submitted_at'][:16]}）", "bold": False,
                 "italic": True, "underline": False, "strike": False,
                 "mono": False}], "ordered": False, "index": 0})
        cells.append({"title": title, "blocks": blocks})

    doc.table([[cell] for cell in cells], widths=[docxgen.USABLE_W], size=20)
    name = f"{task['title']}-第{task['week_no']}周-例会纪要.docx"
    return doc.build(), name
