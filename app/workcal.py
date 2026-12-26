"""工作日历：学期设置、周次换算、工作条目（横向甘特图数据）。

约定：
- 一个学期 = 18 列：预备周 1、预备周 2，之后是教学周 1–16；
- `work_term.start_date` 是**第 1 教学周的周一**，即「开学日」；预备周日期由它反推；
- 主工作 `parent_id` 为空，子工作挂在主工作下（只允许一层），子工作继承主工作的部门；
- 一个工作可以涉及多个部门：`host_dept` 是主办部门（发布者），`work_dept` 记录
  主办 + 参与部门；只有涉及的部门能在自己的日历里看到；
- 日常工作用 `weeks`（JSON 数组）记录具体哪几周进行；综合活动用 start/end 连续周，
  `weeks` 同样展开成连续数组，两种类型共用一套渲染；
- 可见范围：`all` 全体可见；`admin` 仅部门负责人 / 主席团 / root 可见；
- 工作文件只能引用部门云盘里已存在的文件（先上传、再关联），支持多个。
"""

from __future__ import annotations

import json
from datetime import date, datetime, timedelta

from . import accounts, config
from .service import ValidationError

SPRING, AUTUMN = "spring", "autumn"
SEASON_TEXT = dict(config.WORK_SEASONS)
TOTAL_WEEKS = config.WORK_TOTAL_WEEKS
PRE_WEEKS = config.WORK_PRE_WEEKS
VIS_ALL, VIS_ADMIN = "all", "admin"
KINDS = {"daily": "日常工作", "event": "综合活动"}
HOST, PART = "host", "part"


# ---------------------------------------------------------------- 学期

def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _actor(actor) -> str:
    return (actor["display_name"] or "").strip() or actor["email"] or f"account:{actor['id']}"


def school_year_of(year: int, season: str) -> str:
    """2026 年秋季 → 2026-2027；2027 年春季 → 2026-2027。"""
    start = year if season == AUTUMN else year - 1
    return f"{start}-{start + 1}"


def current_term(today: date | None = None) -> tuple[str, str]:
    """按自然月判断当前学期：8 月及以后算秋季，1–7 月算春季。"""
    day = today or date.today()
    season = AUTUMN if day.month >= 8 else SPRING
    return school_year_of(day.year, season), season


def previous_term(school_year: str, season: str) -> tuple[str, str]:
    start = int(school_year.split("-")[0])
    if season == AUTUMN:
        return f"{start - 1}-{start}", SPRING
    return school_year, AUTUMN


def term_label(school_year: str, season: str) -> str:
    return f"{school_year}学年{SEASON_TEXT.get(season, season)}"


def term_short(school_year: str, season: str) -> str:
    """侧栏用：「2026-2027秋季学期」。"""
    return f"{school_year}{SEASON_TEXT.get(season, season)}"


def term_options(today: date | None = None) -> list[dict]:
    """当前学期 + 上一个学期（自动同步），当前学期排在最前。"""
    year, season = current_term(today)
    out = []
    for sy, sea in ((year, season), previous_term(year, season)):
        out.append({"school_year": sy, "season": sea,
                    "label": term_label(sy, sea),
                    "short": term_short(sy, sea),
                    "is_current": (sy, sea) == (year, season)})
    return out


def default_term_key(today: date | None = None) -> str:
    year, season = current_term(today)
    return f"{year}:{season}"


def parse_term_key(key: str) -> tuple[str, str]:
    raw = (key or "").strip()
    if ":" in raw:
        sy, sea = raw.split(":", 1)
    else:
        sy, sea = raw, ""
    sy = sy.strip()
    sea = sea.strip()
    if sea not in (SPRING, AUTUMN):
        raise ValidationError("学期不正确")
    if len(sy.split("-")) != 2 or not all(p.isdigit() for p in sy.split("-")):
        raise ValidationError("学年格式应为 2026-2027")
    return sy, sea


def get_term(db, school_year: str, season: str):
    with db.connect() as conn:
        return conn.execute(
            "SELECT * FROM work_term WHERE school_year=? AND season=?",
            (school_year, season)).fetchone()


def set_term(db, actor, school_year: str, season: str,
             start_date: date) -> None:
    if not accounts.has_permission(actor, "calendar.term"):
        raise ValidationError("只有主席团可以设置开学日")
    if start_date.weekday() != 0:
        raise ValidationError("开学日必须是周一")
    now = _now()
    with db.tx() as conn:
        conn.execute(
            "INSERT INTO work_term(school_year, season, start_date, updated_by, updated_at)"
            " VALUES(?,?,?,?,?)"
            " ON CONFLICT(school_year, season) DO UPDATE SET"
            " start_date=excluded.start_date, updated_by=excluded.updated_by,"
            " updated_at=excluded.updated_at",
            (school_year, season, start_date.isoformat(), _actor(actor), now))
        accounts.audit(conn, _actor(actor), "calendar.term.set",
                       f"term:{school_year}:{season}", start_date.isoformat())


def ensure_term(db, actor, school_year: str, season: str) -> int:
    row = get_term(db, school_year, season)
    if row:
        return int(row["id"])
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO work_term(school_year, season, start_date, updated_by, updated_at)"
            " VALUES(?,?,?,?,?)",
            (school_year, season, "", _actor(actor), _now()))
        return int(cur.lastrowid)


def parse_start(text: str) -> date:
    raw = (text or "").strip()
    if not raw:
        raise ValidationError("请选择开学日")
    try:
        return datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError("开学日格式应为 2026-08-31") from None


# ---------------------------------------------------------------- 周次

def week_rows(term) -> list[dict]:
    """18 列：预备周 1、2，教学周 1–16。

    开学日 = **第 1 教学周的第一天（周一）**；预备周排在它前面，
    日期按 `开学日 - 2 周` 反推，所以预备周 1 的周一 = 开学日 − 14 天。
    没设开学日时日期为空。
    """
    start = None
    if term and term["start_date"]:
        try:
            start = datetime.strptime(term["start_date"], "%Y-%m-%d").date()
        except ValueError:
            start = None
    # 第 1 教学周对应 index = PRE_WEEKS
    first_monday = (start - timedelta(weeks=PRE_WEEKS)) if start else None
    rows = []
    for i in range(TOTAL_WEEKS):
        if i < PRE_WEEKS:
            label = f"预备周 {i + 1}"
            short = f"预{i + 1}"
            teaching = None
        else:
            teaching = i - PRE_WEEKS + 1
            label = f"第 {teaching} 周"
            short = f"{teaching}"
        monday = first_monday + timedelta(weeks=i) if first_monday else None
        sunday = monday + timedelta(days=6) if monday else None
        rows.append({
            "index": i,
            "label": label,
            "short": short,
            "teaching": teaching,
            "monday": monday,
            "sunday": sunday,
            "monday_text": monday.strftime("%m-%d") if monday else "",
            "range_text": (f"{monday.strftime('%m/%d')}–{sunday.strftime('%m/%d')}"
                           if monday else ""),
        })
    return rows


def week_label(index: int) -> str:
    if index < PRE_WEEKS:
        return f"预备周 {index + 1}"
    return f"第 {index - PRE_WEEKS + 1} 周"


# ---------------------------------------------------------------- 可见性

def can_see_admin(actor) -> bool:
    return accounts.role_of(actor) in (config.ROLE_HEAD, config.ROLE_PRESIDIUM,
                                       config.ROLE_ROOT)


def visible_to(actor, item) -> bool:
    return item["visibility"] == VIS_ALL or can_see_admin(actor)


def can_edit(actor, item) -> bool:
    if not item:
        return False
    if accounts.has_permission(actor, "calendar.work.manage"):
        return True
    return (item["created_by"] or "") == _actor(actor)


# ---------------------------------------------------------------- 校验

def clean_title(raw: str) -> str:
    title = (raw or "").strip()
    if not title:
        raise ValidationError("请填写工作名称")
    if len(title) > config.WORK_TITLE_MAX:
        raise ValidationError(f"工作名称不能超过 {config.WORK_TITLE_MAX} 个字")
    return title


def clean_owner(raw: str) -> str:
    owner = (raw or "").strip()
    if len(owner) > config.WORK_OWNER_MAX:
        raise ValidationError(f"工作对象不能超过 {config.WORK_OWNER_MAX} 个字")
    return owner


def clean_note(raw: str) -> str:
    note = (raw or "").strip()
    if len(note) > config.WORK_NOTE_MAX:
        raise ValidationError(f"说明不能超过 {config.WORK_NOTE_MAX} 个字")
    return note


def clean_visibility(raw: str, actor) -> str:
    vis = (raw or VIS_ALL).strip()
    if vis not in (VIS_ALL, VIS_ADMIN):
        raise ValidationError("可见范围不正确")
    if vis == VIS_ADMIN and not can_see_admin(actor):
        raise ValidationError("只有部门负责人及以上可以创建仅管理员可见的工作")
    return vis


def _as_int(value) -> int | None:
    text = str(value if value is not None else "").strip()
    if not text:
        return None
    try:
        return int(text)
    except ValueError:
        return None


def clean_weeks(weeks, kind: str, start_raw=None, end_raw=None) -> list[int]:
    """日常工作：任意多选周；综合活动：连续区间（也允许只一周）。"""
    picked: list[int] = []
    if isinstance(weeks, str):
        raw = weeks.strip()
        if raw:
            try:
                weeks = json.loads(raw)
            except ValueError:
                weeks = [x for x in raw.split(",") if x.strip()]
    if isinstance(weeks, (list, tuple, set)):
        for w in weeks:
            num = _as_int(w)
            if num is not None:
                picked.append(num)
    if not picked:
        start, end = _as_int(start_raw), _as_int(end_raw)
        if start is None or end is None:
            raise ValidationError("请选择工作周")
        if end < start:
            raise ValidationError("结束周不能早于开始周")
        picked = list(range(start, end + 1))
    if any(w < 0 or w >= TOTAL_WEEKS for w in picked):
        raise ValidationError("周次超出范围")
    picked = sorted(set(picked))
    if kind == "event" and len(picked) > 1:
        if picked[-1] - picked[0] + 1 != len(picked):
            raise ValidationError("综合活动需要连续周次")
    return picked


def clean_depts(raw, host_dept: str, actor) -> tuple[list[str], list[str]]:
    """返回 (全部涉及部门, 参与部门)。主办部门固定为发布者所在部门。"""
    host = (host_dept or "").strip()
    if host not in config.DEPARTMENT_BY_CODE:
        raise ValidationError("请选择主办部门")
    if not is_super(actor) and (actor["dept_code"] or "").strip() != host:
        raise ValidationError("只能在自己部门发布工作")
    picked: list[str] = []
    if isinstance(raw, str):
        raw = [x for x in raw.split(",") if x.strip()]
    for code in raw or []:
        code = str(code).strip()
        if code and code in config.DEPARTMENT_BY_CODE and code not in picked:
            picked.append(code)
    picked = [c for c in picked if c != host]
    return [host] + picked, picked


def is_super(actor) -> bool:
    return accounts.role_of(actor) in (config.ROLE_PRESIDIUM, config.ROLE_ROOT)


# ---------------------------------------------------------------- 工作条目

def get_item(db, item_id: int):
    with db.connect() as conn:
        return conn.execute("SELECT * FROM work_item WHERE id=?",
                            (item_id,)).fetchone()


def item_depts(db, item_id: int) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT dept_code, role FROM work_dept WHERE work_id=?"
            " ORDER BY CASE role WHEN 'host' THEN 0 ELSE 1 END, dept_code",
            (item_id,)).fetchall()
    return [{"code": r["dept_code"], "role": r["role"],
             "short": config.DEPARTMENT_BY_CODE.get(r["dept_code"], {}).get("short", r["dept_code"]),
             "full": config.DEPARTMENT_BY_CODE.get(r["dept_code"], {}).get("full", r["dept_code"])}
            for r in rows]


def item_weeks(row) -> list[int]:
    try:
        weeks = json.loads(row["weeks"] or "[]")
    except (ValueError, TypeError):
        weeks = []
    if not weeks:
        weeks = list(range(int(row["start_week"]), int(row["end_week"]) + 1))
    return [int(w) for w in weeks]


def term_season(db, term_id: int) -> str | None:
    """取某个学期记录的季节（spring / autumn）。"""
    if not term_id:
        return None
    with db.connect() as conn:
        row = conn.execute("SELECT season FROM work_term WHERE id=?",
                           (int(term_id),)).fetchone()
    return row["season"] if row else None


def list_items(db, term_id: int, actor, dept_code: str,
               season: str | None = None) -> list[dict]:
    """返回该部门日历里可见的主工作（子工作挂在 children 上）。

    数据按**季节**共享：每年的春季学期看到的是同一套「春季」数据，
    每年的秋季学期看到的是同一套「秋季」数据；学期本身只决定
    「周次 → 日期」的映射，切换学年不会增删任何工作内容。
    """
    season = season or term_season(db, term_id)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT w.*, t.season AS term_season FROM work_item w"
            " JOIN work_term t ON t.id = w.term_id ORDER BY w.id").fetchall()
        links = conn.execute(
            "SELECT work_id, dept_code, role FROM work_dept").fetchall()
    dept_of: dict[int, list[dict]] = {}
    for r in links:
        dept_of.setdefault(int(r["work_id"]), []).append(
            {"code": r["dept_code"], "role": r["role"]})
    items = []
    for r in rows:
        if season and r["term_season"] != season:
            continue
        depts = dept_of.get(int(r["id"]), [])
        codes = {d["code"] for d in depts}
        if dept_code and dept_code not in codes:
            continue
        if not visible_to(actor, r):
            continue
        it = dict(r)
        it["weeks"] = item_weeks(r)
        it["depts"] = [
            {"code": d["code"], "role": d["role"],
             "short": config.DEPARTMENT_BY_CODE.get(d["code"], {}).get("short", d["code"]),
             "full": config.DEPARTMENT_BY_CODE.get(d["code"], {}).get("full", d["code"])}
            for d in depts]
        it["host"] = next((d["code"] for d in depts if d["role"] == HOST),
                          dept_code)
        it["participants"] = [d["code"] for d in depts if d["role"] == PART]
        it["editable"] = can_edit(actor, it)
        it["files"] = files_for(db, int(it["id"]))
        items.append(it)
    by_parent: dict[int, list[dict]] = {}
    roots: list[dict] = []
    for it in items:
        if it["parent_id"]:
            by_parent.setdefault(int(it["parent_id"]), []).append(it)
        else:
            roots.append(it)
    for it in items:
        it["children"] = sorted(by_parent.get(int(it["id"]), []),
                                key=lambda x: (x["weeks"][0] if x["weeks"] else 0, x["id"]))
    return roots


def _sync_depts(conn, work_id: int, depts: list[str], host: str) -> None:
    conn.execute("DELETE FROM work_dept WHERE work_id=?", (work_id,))
    for code in depts:
        conn.execute("INSERT INTO work_dept(work_id, dept_code, role) VALUES(?,?,?)",
                     (work_id, code, HOST if code == host else PART))


def create_item(db, actor, term_id: int, *, kind: str, title: str,
                owner: str = "", visibility: str = VIS_ALL,
                weeks=None, start_week=None, end_week=None, note: str = "",
                parent_id: int | None = None, host_dept: str = "",
                participants=None) -> int:
    if not accounts.has_permission(actor, "calendar.work.create"):
        raise ValidationError("只有部门负责人及以上可以新建工作")
    if kind not in KINDS:
        raise ValidationError("工作类型不正确")
    title = clean_title(title)
    owner = clean_owner(owner)
    note = clean_note(note)
    visibility = clean_visibility(visibility, actor)
    picked = clean_weeks(weeks, kind, start_week, end_week)
    parent = None
    if parent_id:
        parent = get_item(db, int(parent_id))
        if not parent:
            raise ValidationError("主工作不存在")
        if parent["parent_id"]:
            raise ValidationError("子工作不能再挂子工作")
        if not visible_to(actor, parent):
            raise ValidationError("主工作不存在")
        host = parent["host_dept"]
        depts = [d["code"] for d in item_depts(db, int(parent_id))]
        parts: list[str] = []
    else:
        depts, parts = clean_depts(participants, host_dept, actor)
        host = depts[0]
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO work_item(term_id, parent_id, kind, title, owner,"
            " visibility, start_week, end_week, weeks, host_dept, note,"
            " created_by, created_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (term_id, parent_id, kind, title, owner, visibility,
             picked[0], picked[-1], json.dumps(picked), host, note,
             _actor(actor), _now()))
        item_id = int(cur.lastrowid)
        _sync_depts(conn, item_id, depts, host)
        accounts.audit(conn, _actor(actor), "calendar.work.add",
                       f"work:{item_id}",
                       f"{title} ({','.join(week_label(w) for w in picked[:3])}"
                       f"{'…' if len(picked) > 3 else ''})")
        return item_id


def update_item(db, actor, item_id: int, **fields) -> None:
    item = get_item(db, item_id)
    if not item:
        raise ValidationError("工作不存在")
    if not can_edit(actor, item):
        raise ValidationError("只能修改自己创建的工作")
    kind = fields.get("kind", item["kind"])
    if kind not in KINDS:
        raise ValidationError("工作类型不正确")
    weeks = fields.get("weeks")
    if weeks is None and "start_week" not in fields:
        weeks = item_weeks(item)
    picked = clean_weeks(weeks, kind, fields.get("start_week"),
                         fields.get("end_week"))
    data = {
        "title": clean_title(fields.get("title", item["title"])),
        "owner": clean_owner(fields.get("owner", item["owner"])),
        "note": clean_note(fields.get("note", item["note"])),
        "visibility": clean_visibility(fields.get("visibility", item["visibility"]), actor),
        "kind": kind,
    }
    with db.tx() as conn:
        conn.execute(
            "UPDATE work_item SET title=?, owner=?, note=?, visibility=?, kind=?,"
            " start_week=?, end_week=?, weeks=? WHERE id=?",
            (data["title"], data["owner"], data["note"], data["visibility"],
             data["kind"], picked[0], picked[-1], json.dumps(picked), item_id))
        accounts.audit(conn, _actor(actor), "calendar.work.edit",
                       f"work:{item_id}", data["title"])


def can_delete(actor) -> bool:
    """删除属于破坏性操作，只允许主席团 / root。"""
    return accounts.has_permission(actor, "calendar.work.delete")


def delete_item(db, actor, item_id: int) -> int:
    item = get_item(db, item_id)
    if not item:
        raise ValidationError("工作不存在")
    if not can_delete(actor):
        raise ValidationError("只有主席团（超级管理员）可以删除工作")
    ids = [int(item_id)]
    with db.connect() as conn:
        rows = conn.execute("SELECT id FROM work_item WHERE parent_id=?",
                            (item_id,)).fetchall()
    ids.extend(int(r["id"]) for r in rows)
    with db.tx() as conn:
        # 先删子项再删父项，避免 parent_id 外键约束
        for i in reversed(ids):
            conn.execute("DELETE FROM work_file WHERE work_id=?", (i,))
            conn.execute("DELETE FROM work_dept WHERE work_id=?", (i,))
            conn.execute("DELETE FROM work_item WHERE id=?", (i,))
        accounts.audit(conn, _actor(actor), "calendar.work.delete",
                       f"work:{item_id}", f"{item['title']} ({len(ids)} 项)")
    return len(ids)


# ---------------------------------------------------------------- 工作文件

def files_for(db, work_id: int) -> list[dict]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT f.id AS link_id, d.id, d.name, d.size, d.dept_code, d.kind"
            " FROM work_file f JOIN drive_item d ON d.id = f.drive_id"
            " WHERE f.work_id=? ORDER BY f.id", (work_id,)).fetchall()
    return [dict(r) for r in rows]


def attach_file(db, actor, work_id: int, drive_id: int) -> None:
    from . import drive

    item = get_item(db, work_id)
    if not item:
        raise ValidationError("工作不存在")
    if not can_edit(actor, item):
        raise ValidationError("只能给自己创建的工作添加文件")
    doc = drive.get_item(db, int(drive_id))
    if not doc or doc["kind"] != drive.FILE:
        raise ValidationError("请选择部门云盘中的文件")
    try:
        drive.require_dept(actor, doc["dept_code"])
    except ValidationError:
        raise ValidationError("只能选择本部门云盘的文件") from None
    with db.connect() as conn:
        dup = conn.execute("SELECT id FROM work_file WHERE work_id=? AND drive_id=?",
                           (work_id, int(drive_id))).fetchone()
    if dup:
        return
    with db.tx() as conn:
        conn.execute(
            "INSERT INTO work_file(work_id, drive_id, added_by, added_at)"
            " VALUES(?,?,?,?)", (work_id, int(drive_id), _actor(actor), _now()))
        accounts.audit(conn, _actor(actor), "calendar.work.file",
                       f"work:{work_id}", doc["name"])


def attach_files(db, actor, work_id: int, drive_ids) -> int:
    """批量关联云盘文件，返回新增数量。"""
    added = 0
    for raw in drive_ids or []:
        if not str(raw).strip().isdigit():
            continue
        before = len(files_for(db, work_id))
        attach_file(db, actor, work_id, int(raw))
        if len(files_for(db, work_id)) > before:
            added += 1
    return added


def detach_file(db, actor, work_id: int, link_id: int) -> None:
    item = get_item(db, work_id)
    if not item:
        raise ValidationError("工作不存在")
    if not can_edit(actor, item):
        raise ValidationError("只能给自己创建的工作移除文件")
    with db.tx() as conn:
        conn.execute("DELETE FROM work_file WHERE id=? AND work_id=?",
                     (int(link_id), work_id))


# ---------------------------------------------------------------- 通知

def _notice_targets(row) -> list[str]:
    raw = (row["dept_code"] or "").strip()
    if not raw:
        return []
    return [c for c in raw.split(",") if c in config.DEPARTMENT_BY_CODE]


def list_notices(db, term_id: int, dept_code: str) -> list[dict]:
    """列出当前学期里投送到该部门的通知（空 dept_code = 全部部门）。

    数据按季节共享：只要同季节的学期里有通知，各学年都能看到。
    """
    season = term_season(db, term_id)
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT n.*, t.season AS term_season FROM work_notice n"
            " JOIN work_term t ON t.id = n.term_id ORDER BY n.id DESC").fetchall()
    out = []
    for r in rows:
        if season and r["term_season"] != season:
            continue
        targets = _notice_targets(r)
        if targets and dept_code and dept_code not in targets:
            continue
        it = dict(r)
        it["targets"] = targets
        it["dept_short"] = ("全部部门" if not targets
                            else "、".join(config.DEPARTMENT_BY_CODE[c]["short"]
                                          for c in targets))
        out.append(it)
    return out


def clean_notice_depts(raw) -> str:
    """把「多选部门」规范化成逗号分隔的代码串；空 = 全部部门。"""
    if isinstance(raw, str):
        items = [x for x in raw.replace("，", ",").split(",") if x.strip()]
    elif isinstance(raw, (list, tuple, set)):
        items = list(raw)
    else:
        items = []
    picked: list[str] = []
    for code in items:
        code = str(code).strip()
        if not code:
            continue
        if code not in config.DEPARTMENT_BY_CODE:
            raise ValidationError("投送部门不正确")
        if code not in picked:
            picked.append(code)
    if len(picked) == len(config.DEPARTMENTS):
        return ""                     # 全选等价于「全部部门」
    return ",".join(picked)


def create_notice(db, actor, term_id: int, body: str, dept_code="") -> int:
    if not accounts.has_permission(actor, "calendar.notice"):
        raise ValidationError("只有主席团可以发布通知")
    text = (body or "").strip()
    if not text:
        raise ValidationError("请填写通知内容")
    if len(text) > config.WORK_NOTICE_MAX:
        raise ValidationError(f"通知不能超过 {config.WORK_NOTICE_MAX} 个字")
    code = clean_notice_depts(dept_code)
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO work_notice(term_id, dept_code, body, created_by, created_at)"
            " VALUES(?,?,?,?,?)",
            (term_id, code, text, _actor(actor), _now()))
        accounts.audit(conn, _actor(actor), "calendar.notice",
                       f"term:{term_id}", f"{code or 'all'}: {text[:40]}")
        return int(cur.lastrowid)


def delete_notice(db, actor, notice_id: int) -> None:
    if not accounts.has_permission(actor, "calendar.notice"):
        raise ValidationError("只有主席团可以删除通知")
    with db.tx() as conn:
        conn.execute("DELETE FROM work_notice WHERE id=?", (int(notice_id),))


def weeks_text(weeks) -> str:
    """把 [0,1,2,5] 渲染成「预备周 1–第 1 周、第 4 周」。"""
    nums = sorted({int(w) for w in (weeks or [])})
    if not nums:
        return "—"
    runs: list[list[int]] = []
    for w in nums:
        if runs and w == runs[-1][1] + 1:
            runs[-1][1] = w
        else:
            runs.append([w, w])
    parts = []
    for a, b in runs:
        parts.append(week_label(a) if a == b else f"{week_label(a)}–{week_label(b)}")
    return "、".join(parts)


# ---------------------------------------------------------------- 主页固定工作

def pinned_ids(db, account_id: int) -> list[int]:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT work_id FROM work_pin WHERE account_id=? ORDER BY id",
            (int(account_id),)).fetchall()
    return [int(r["work_id"]) for r in rows]


def set_pins(db, actor, term_id: int, work_ids) -> list[int]:
    """主席团自选桌面上展示的工作（最多 HOME_PIN_MAX 条）。"""
    if not accounts.has_permission(actor, "calendar.pin"):
        raise ValidationError("只有主席团可以自选桌面工作")
    picked: list[int] = []
    for raw in work_ids or []:
        if not str(raw).strip().isdigit():
            continue
        wid = int(raw)
        if wid in picked:
            continue
        item = get_item(db, wid)
        if not item:
            continue
        if not visible_to(actor, item):
            continue
        picked.append(wid)
    if len(picked) > config.HOME_PIN_MAX:
        raise ValidationError(f"最多选择 {config.HOME_PIN_MAX} 项工作")
    with db.tx() as conn:
        conn.execute("DELETE FROM work_pin WHERE account_id=?",
                     (int(actor["id"]),))
        for wid in picked:
            conn.execute(
                "INSERT INTO work_pin(account_id, work_id, created_at) VALUES(?,?,?)",
                (int(actor["id"]), wid, _now()))
        accounts.audit(conn, _actor(actor), "calendar.pin",
                       f"account:{actor['id']}", f"{len(picked)} 项")
    return picked


def items_by_ids(db, actor, ids: list[int], dept_code: str) -> list[dict]:
    """按给定顺序取出可见的工作（用于桌面自选展示）。"""
    if not ids:
        return []
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM work_item WHERE id IN (%s)" % ",".join("?" * len(ids)),
            tuple(ids)).fetchall()
        links = conn.execute(
            "SELECT work_id, dept_code, role FROM work_dept").fetchall()
    dept_of: dict[int, list[dict]] = {}
    for r in links:
        dept_of.setdefault(int(r["work_id"]), []).append(
            {"code": r["dept_code"], "role": r["role"]})
    found = {}
    for r in rows:
        if not visible_to(actor, r):
            continue
        it = dict(r)
        it["weeks"] = item_weeks(r)
        depts = dept_of.get(int(it["id"]), [])
        it["depts"] = [
            {"code": d["code"], "role": d["role"],
             "short": config.DEPARTMENT_BY_CODE.get(d["code"], {}).get("short", d["code"]),
             "full": config.DEPARTMENT_BY_CODE.get(d["code"], {}).get("full", d["code"])}
            for d in depts]
        it["host"] = next((d["code"] for d in depts if d["role"] == HOST), dept_code)
        it["children"] = []
        it["files"] = files_for(db, int(it["id"]))
        found[int(it["id"])] = it
    return [found[i] for i in ids if i in found]


def all_items(db, actor, term_id: int, season: str | None = None) -> list[dict]:
    """主席团挑选用：把所有部门的主工作按标题排序返回（去重）。"""
    out: list[dict] = []
    seen: set[int] = set()
    for dept in config.DEPARTMENTS:
        for it in list_items(db, term_id, actor, dept["code"], season):
            if int(it["id"]) in seen:
                continue
            seen.add(int(it["id"]))
            out.append(it)
    out.sort(key=lambda x: (x["weeks"][0] if x["weeks"] else 0, x["title"]))
    return out
