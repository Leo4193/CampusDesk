"""报销：活动、单项、两级审批、排序、归档。

金额一律用「分」存整数，避免浮点误差；表单里允许 "1,234.50" 这类写法。
状态机：
    editing ──提交──> submitted ──部门通过──> submitted(dept_at) ──主席通过──> approved
       ↑                  │                        │
       └────── 打回 ───────┴────────────────────────┘（rejected）
    approved ──作废──> voided
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime

from . import accounts, config
from .service import ValidationError

AMOUNT_MAX = 100_000_000          # 1,000,000.00 元
SUMMARY_MAX = 100
INVOICE_NO_MAX = 40
INVOICE_TYPE_MAX = 20


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _today() -> date:
    return date.today()


# ---------------------------------------------------------------- 金额 / 日期

def parse_amount(raw) -> int:
    text = str(raw if raw is not None else "").strip().replace(",", "").replace("￥", "")
    if not text:
        raise ValidationError("请填写金额")
    if not re.match(r"^\d+(\.\d{1,2})?$", text):
        raise ValidationError("金额格式应为 1234.56")
    cents = int(round(float(text) * 100))
    if cents <= 0:
        raise ValidationError("金额必须大于 0")
    if cents > AMOUNT_MAX:
        raise ValidationError("金额过大")
    return cents


def amount_text(cents: int) -> str:
    return f"{cents / 100:.2f}"


def parse_date(raw: str, field: str) -> date:
    try:
        return datetime.strptime((raw or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError(f"{field}格式应为 YYYY-MM-DD")


# ---------------------------------------------------------------- 活动

def activity_code(db) -> str:
    """活动编号 11 位 = 创建日期(YYYYMMDD, 8 位) + 顺序码(3 位)。"""
    today = _today()
    prefix = today.strftime("%Y%m%d")
    with db.connect() as conn:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM activity WHERE code LIKE ?",
            (prefix + "%",)).fetchone()
    seq = int(row["n"] or 0) + 1
    if seq > config.ACTIVITY_CODE_SEQ_MAX:
        raise ValidationError("今天的活动编号已用尽")
    return f"{prefix}{seq:03d}"


def create_activity(db, actor, *, name: str, dept_code: str, start: str, end: str,
                    plan_path: str | None = None, plan_name: str | None = None,
                    roster_path: str | None = None, roster_name: str | None = None,
                    notice_path: str | None = None, notice_name: str | None = None,
                    ip: str = "") -> dict:
    """新建活动。三项材料都可以先空着，导出决算/归档前再补齐。"""
    name = (name or "").strip()
    if not name or len(name) > 40:
        raise ValidationError("活动名称必填且不超过 40 字")
    if dept_code not in config.DEPARTMENT_BY_CODE:
        raise ValidationError("请选择主办部门")
    d1, d2 = parse_date(start, "开始日期"), parse_date(end, "结束日期")
    if d2 < d1:
        raise ValidationError("结束日期不能早于开始日期")

    code = activity_code(db)
    now = _now()
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO activity(code, name, dept_code, start_date, end_date,"
            " plan_path, plan_name, status, created_by, created_at)"
            " VALUES(?,?,?,?,?,?,?, 'draft', ?, ?)",
            (code, name, dept_code, d1.isoformat(), d2.isoformat(),
             plan_path or None, plan_name or None, accounts.actor_tag(actor), now))
        aid = int(cur.lastrowid)
        for kind, path, fname in (("plan", plan_path, plan_name),
                                  ("roster", roster_path, roster_name),
                                  ("notice", notice_path, notice_name)):
            if path:
                _insert_file(conn, aid, kind, path, fname or "附件", None,
                             accounts.actor_tag(actor), now)
        accounts.audit(conn, accounts.actor_tag(actor), "activity.create",
                       f"activity:{aid}", f"{code} {name}", ip)
    return {"id": aid, "code": code}


# ---------------------------------------------------------------- 活动附件
# 策划案可多份；人员清单 / 活动通知各一份，重传即替换（旧文件同时删掉）

def _insert_file(conn, activity_id: int, kind: str, path: str, name: str,
                 size, actor_email: str, now: str) -> int:
    cur = conn.execute(
        "INSERT INTO activity_file(activity_id, kind, path, name, size,"
        " created_at, created_by) VALUES(?,?,?,?,?,?,?)",
        (activity_id, kind, path, name, size, now, actor_email))
    if kind == "plan":
        _sync_primary_plan(conn, activity_id)
    return int(cur.lastrowid)


def list_files(db, activity_id: int, kind: str | None = None) -> list:
    sql = "SELECT * FROM activity_file WHERE activity_id=?"
    args: list = [activity_id]
    if kind:
        sql += " AND kind=?"
        args.append(kind)
    sql += " ORDER BY kind, id"
    with db.connect() as conn:
        return [dict(r) for r in conn.execute(sql, tuple(args)).fetchall()]


def list_files_map(db) -> dict[int, list]:
    """一次查出所有活动的附件，按 activity_id 分组（列表页弹窗用）。"""
    with db.connect() as conn:
        rows = conn.execute("SELECT * FROM activity_file"
                            " ORDER BY kind, id").fetchall()
    out: dict[int, list] = {}
    for r in rows:
        out.setdefault(r["activity_id"], []).append(dict(r))
    return out


def list_plans(db, activity_id: int) -> list:
    return list_files(db, activity_id, "plan")


def missing_activity_files(db, activity_id: int) -> list[str]:
    """还缺哪几类附件（按 策划案/人员清单/活动通知 的顺序返回中文名）。"""
    has = {f["kind"] for f in list_files(db, activity_id)}
    return [label for kind, label in config.ACTIVITY_FILE_KINDS if kind not in has]


def _sync_primary_plan(conn, activity_id: int) -> None:
    row = conn.execute(
        "SELECT path, name FROM activity_file WHERE activity_id=? AND kind='plan'"
        " ORDER BY id LIMIT 1", (activity_id,)).fetchone()
    conn.execute("UPDATE activity SET plan_path=?, plan_name=? WHERE id=?",
                 (row["path"] if row else None, row["name"] if row else None,
                  activity_id))


def _archived(activity) -> bool:
    return activity["status"] == "archived"


def add_activity_file(db, actor, activity_id: int, kind: str, *, path: str,
                      name: str, size=None, ip: str = "") -> int:
    if kind not in config.ACTIVITY_FILE_LABEL:
        raise ValidationError("未知的附件类型")
    activity = get_activity(db, activity_id)
    if not activity:
        raise ValidationError("活动不存在")
    if _archived(activity):
        raise ValidationError("活动已归档，不能再修改附件")
    now = _now()
    with db.tx() as conn:
        if kind != "plan":
            for old in conn.execute(
                    "SELECT id, path FROM activity_file WHERE activity_id=?"
                    " AND kind=?", (activity_id, kind)).fetchall():
                conn.execute("DELETE FROM activity_file WHERE id=?", (old["id"],))
                try:
                    from pathlib import Path as _P
                    _P(old["path"]).unlink(missing_ok=True)
                except OSError:
                    pass
        fid = _insert_file(conn, activity_id, kind, path, name, size,
                           accounts.actor_tag(actor), now)
        accounts.audit(conn, accounts.actor_tag(actor), f"activity.file.{kind}",
                       f"activity:{activity_id}", name, ip)
    return fid


def remove_activity_file(db, actor, activity_id: int, file_id: int,
                         ip: str = "") -> None:
    activity = get_activity(db, activity_id)
    if not activity:
        raise ValidationError("活动不存在")
    if _archived(activity):
        raise ValidationError("活动已归档，不能再修改附件")
    with db.tx() as conn:
        row = conn.execute(
            "SELECT * FROM activity_file WHERE id=? AND activity_id=?",
            (file_id, activity_id)).fetchone()
        if not row:
            raise ValidationError("附件不存在")
        conn.execute("DELETE FROM activity_file WHERE id=?", (file_id,))
        if row["kind"] == "plan":
            _sync_primary_plan(conn, activity_id)
        accounts.audit(conn, accounts.actor_tag(actor), f"activity.file.{row['kind']}.remove",
                       f"activity:{activity_id}", row["name"], ip)
    try:
        from pathlib import Path as _P
        _P(row["path"]).unlink(missing_ok=True)
    except OSError:
        pass


def add_plan(db, actor, activity_id: int, *, path: str, name: str,
             ip: str = "") -> int:
    return add_activity_file(db, actor, activity_id, "plan", path=path, name=name, ip=ip)


def remove_plan(db, actor, activity_id: int, plan_id: int, ip: str = "") -> None:
    remove_activity_file(db, actor, activity_id, plan_id, ip)


def update_activity(db, actor, activity_id: int, *, name: str, dept_code: str,
                    start: str, end: str, ip: str = "") -> dict:
    """修改活动基本信息（名称/主办部门/起止日期）；已归档的不允许改。"""
    activity = get_activity(db, activity_id)
    if not activity:
        raise ValidationError("活动不存在")
    if activity["status"] == "archived":
        raise ValidationError("活动已归档，不能再修改")

    name = (name or "").strip()
    if not name or len(name) > 40:
        raise ValidationError("活动名称必填且不超过 40 字")
    if dept_code not in config.DEPARTMENT_BY_CODE:
        raise ValidationError("请选择主办部门")
    d1, d2 = parse_date(start, "开始日期"), parse_date(end, "结束日期")
    if d2 < d1:
        raise ValidationError("结束日期不能早于开始日期")

    with db.tx() as conn:
        conn.execute(
            "UPDATE activity SET name=?, dept_code=?, start_date=?, end_date=?"
            " WHERE id=?",
            (name, dept_code, d1.isoformat(), d2.isoformat(), activity_id))
        accounts.audit(conn, accounts.actor_tag(actor), "activity.update",
                       f"activity:{activity_id}", f"{activity['code']} {name}", ip)
    return {"id": activity_id, "code": activity["code"], "name": name}


def get_activity(db, activity_id: int):
    with db.connect() as conn:
        return conn.execute("SELECT * FROM activity WHERE id=?",
                            (activity_id,)).fetchone()


def get_activity_by_code(db, code: str):
    with db.connect() as conn:
        return conn.execute("SELECT * FROM activity WHERE code=?",
                            ((code or "").strip(),)).fetchone()


def list_activities(db, limit: int = 200):
    with db.connect() as conn:
        return conn.execute(
            "SELECT a.*,"
            " (SELECT COUNT(*) FROM expense e WHERE e.activity_id=a.id) AS n_expense,"
            " (SELECT COALESCE(SUM(e.amount_cents),0) FROM expense e"
            "   WHERE e.activity_id=a.id AND e.status<>'voided') AS total_cents"
            " FROM activity a ORDER BY a.id DESC LIMIT ?", (limit,)).fetchall()


# ---------------------------------------------------------------- 单项

def _edit_guard(activity, actor) -> None:
    if activity["status"] == "archived" and not accounts.has_permission(
            actor, "expense.unarchive"):
        raise ValidationError("活动已归档，不能再修改")


def _can_touch(actor, row, activity=None) -> bool:
    """只能由 申请人本人 / 该活动主办部门的负责人 / 主席团（含 root）编辑。

    其他部门的管理员不能代改（以前靠 expense.edit.any，跨部门也能改）。
    """
    if row["applicant_id"] == actor["id"]:
        return True
    if activity is None:
        return accounts.has_permission(actor, "expense.edit.any")
    return accounts.can_approve_expense(actor, "dept", activity["dept_code"])


def get_expense(db, expense_id: int):
    with db.connect() as conn:
        return conn.execute("SELECT * FROM expense WHERE id=?",
                            (expense_id,)).fetchone()


def list_expenses(db, activity_id: int, actor):
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM expense WHERE activity_id=? ORDER BY sort_key, id",
            (activity_id,)).fetchall()
        files = conn.execute(
            "SELECT * FROM expense_file WHERE expense_id IN"
            " (SELECT id FROM expense WHERE activity_id=?)", (activity_id,)).fetchall()
    if not accounts.has_permission(actor, "expense.view.all"):
        rows = [r for r in rows if r["applicant_id"] == actor["id"]]
    by_expense: dict[int, list] = {}
    for f in files:
        by_expense.setdefault(f["expense_id"], []).append(f)
    out = []
    for r in rows:
        d = dict(r)
        d["files"] = by_expense.get(r["id"], [])
        out.append(d)
    return out


def _clean_fields(payload: dict) -> dict:
    category = (payload.get("category") or "").strip()
    if category not in config.EXPENSE_CATEGORY_BY_KEY:
        raise ValidationError("请选择报销类别")
    summary = (payload.get("summary") or "").strip()
    if not summary or len(summary) > SUMMARY_MAX:
        raise ValidationError(f"用途说明必填且不超过 {SUMMARY_MAX} 字")
    item_name = (payload.get("item_name") or "").strip()
    if not item_name or len(item_name) > SUMMARY_MAX:
        raise ValidationError("购买内容必填")

    quantity = payload.get("quantity")
    amount_raw = payload.get("amount")
    try:
        qty = int(str(quantity).strip()) if quantity not in (None, "") else 1
    except ValueError:
        raise ValidationError("数量必须是整数") from None
    if qty < 1 or qty > 999:
        raise ValidationError("数量应在 1~999 之间")

    if amount_raw not in (None, ""):
        # v3.19：表单直接填总额，不再填单价（也不再做乘法）
        amount = parse_amount(amount_raw)
        unit_cents = amount          # 单价列停用，留总额兜底老代码
    else:
        # 兼容旧表单/旧脚本：只给单价与数量时按 单价×数量 算总额
        unit_price = payload.get("unit_price")
        if unit_price in (None, ""):
            raise ValidationError("请填写金额")
        unit_cents = parse_amount(unit_price)
        amount = unit_cents * qty
    if amount > AMOUNT_MAX:
        raise ValidationError("金额过大")

    invoice_no = (payload.get("invoice_no") or "").strip()
    invoice_code = (payload.get("invoice_code") or "").strip()
    invoice_type = (payload.get("invoice_type") or "").strip()
    if not invoice_no or len(invoice_no) > INVOICE_NO_MAX:
        raise ValidationError("发票号码必填")
    if len(invoice_code) > INVOICE_NO_MAX:
        raise ValidationError("发票代码过长")
    if invoice_type not in config.INVOICE_TYPES:
        raise ValidationError("请选择发票类型")

    remit_method = (payload.get("remit_method") or "").strip()
    if remit_method not in config.REMIT_METHODS:
        raise ValidationError("请选择汇款方式")
    public_transfer = (payload.get("public_transfer") or "").strip()
    if public_transfer not in config.YES_NO:
        raise ValidationError("请选择是否对公转账")

    return {"category": category, "amount_cents": amount, "summary": summary,
            "item_name": item_name, "unit_price_cents": unit_cents, "quantity": qty,
            "invoice_no": invoice_no, "invoice_code": invoice_code,
            "invoice_type": invoice_type, "remit_method": remit_method,
            "public_transfer": public_transfer}


def add_expense(db, actor, activity_id: int, payload: dict, ip: str = "") -> int:
    activity = get_activity(db, activity_id)
    if not activity:
        raise ValidationError("活动不存在")
    _edit_guard(activity, actor)
    if not (actor["student_id"] or "").strip():
        raise ValidationError(
            "系统管理员账号不绑定学号，不能提交报销项（报销需要收款人学号）。"
            "请用对应部门的账号提交，管理员负责审批与导出。")
    clean = _clean_fields(payload)
    now = _now()
    with db.tx() as conn:
        row = conn.execute(
            "SELECT COALESCE(MAX(sort_key),0) AS k FROM expense WHERE activity_id=?",
            (activity_id,)).fetchone()
        sort_key = int(row["k"] or 0) + 10
        cur = conn.execute(
            "INSERT INTO expense(activity_id, category, amount_cents, summary,"
            " item_name, unit_price_cents, quantity, remit_method, public_transfer,"
            " invoice_no, invoice_code, invoice_type, applicant_id, applicant_name,"
            " student_id, status, sort_key, created_at, updated_at)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'editing', ?, ?, ?)",
            (activity_id, clean["category"], clean["amount_cents"], clean["summary"],
             clean["item_name"], clean["unit_price_cents"], clean["quantity"],
             clean["remit_method"], clean["public_transfer"],
             clean["invoice_no"], clean["invoice_code"], clean["invoice_type"],
             actor["id"], actor["display_name"] or actor["student_id"],
             actor["student_id"], sort_key, now, now))
        eid = int(cur.lastrowid)
        accounts.audit(conn, accounts.actor_tag(actor), "expense.create", f"expense:{eid}",
                       amount_text(clean["amount_cents"]), ip)
    return eid


def update_expense(db, actor, expense_id: int, payload: dict, ip: str = "") -> None:
    row = get_expense(db, expense_id)
    if not row:
        raise ValidationError("报销项不存在")
    activity = get_activity(db, row["activity_id"])
    _edit_guard(activity, actor)
    if not _can_touch(actor, row, activity):
        raise ValidationError("只能修改自己的报销项（或由本部门负责人、主席团代改）")
    if row["status"] not in ("editing", "rejected"):
        raise ValidationError("审批中或已通过的报销项不能修改")
    clean = _clean_fields(payload)
    with db.tx() as conn:
        conn.execute(
            "UPDATE expense SET category=?, amount_cents=?, summary=?, item_name=?,"
            " unit_price_cents=?, quantity=?, remit_method=?, public_transfer=?,"
            " invoice_no=?, invoice_code=?, invoice_type=?, status='editing',"
            " reject_reason=NULL, updated_at=? WHERE id=?",
            (clean["category"], clean["amount_cents"], clean["summary"],
             clean["item_name"], clean["unit_price_cents"], clean["quantity"],
             clean["remit_method"], clean["public_transfer"],
             clean["invoice_no"], clean["invoice_code"], clean["invoice_type"],
             _now(), expense_id))
        accounts.audit(conn, accounts.actor_tag(actor), "expense.update", f"expense:{expense_id}",
                       amount_text(clean["amount_cents"]), ip)


def _is_super(actor) -> bool:
    """主席团 / root 视为超级管理员（可删除审批中与已作废的报销项）。"""
    return accounts.role_of(actor) in (config.ROLE_PRESIDIUM, config.ROLE_ROOT)


def can_delete(actor, row, activity=None) -> bool:
    """谁能删除这条报销项。

    - 申请人 / 该活动主办部门负责人：只在「可编辑」状态（编辑中、已打回）可删；
    - 主席团 / root：编辑中、已打回、审批中、已作废都可删；
    - 已通过（approved）任何人都不能删，必须先作废；
    - 其他部门的人不能删。
    """
    status = row["status"]
    if status == "approved":
        return False
    if _is_super(actor):
        return status in ("editing", "rejected", "submitted", "voided")
    if not _can_touch(actor, row, activity):
        return False
    return status in ("editing", "rejected")


def _delete_row(db, actor, row, action: str, ip: str) -> None:
    from pathlib import Path

    expense_id = int(row["id"])
    files = files_of(db, expense_id)
    with db.tx() as conn:
        conn.execute("DELETE FROM expense_file WHERE expense_id=?", (expense_id,))
        conn.execute("DELETE FROM expense WHERE id=?", (expense_id,))
        accounts.audit(conn, accounts.actor_tag(actor), action, f"expense:{expense_id}",
                       f"status={row['status']}", ip)
    for f in files:
        try:
            Path(f["path"]).unlink(missing_ok=True)
        except OSError:
            pass


def delete_expense(db, actor, expense_id: int, ip: str = "") -> None:
    row = get_expense(db, expense_id)
    if not row:
        raise ValidationError("报销项不存在")
    activity = get_activity(db, row["activity_id"])
    _edit_guard(activity, actor)
    if row["status"] == "approved":
        raise ValidationError("审批通过的报销项不能删除，请先作废")
    if not can_delete(actor, row, activity):
        raise ValidationError("没有权限删除这条报销项")
    _delete_row(db, actor, row, "expense.delete", ip)


def add_file(db, expense_id: int, *, kind: str, path: str, name: str,
             mime: str, size: int, sha256: str) -> int:
    if kind not in ("order", "payment", "invoice", "note"):
        raise ValidationError("未知附件类型")
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO expense_file(expense_id, kind, path, name, mime, size,"
            " sha256, uploaded_at) VALUES(?,?,?,?,?,?,?,?)",
            (expense_id, kind, path, name, mime, size, sha256, _now()))
        return int(cur.lastrowid)


def files_of(db, expense_id: int) -> list:
    with db.connect() as conn:
        return conn.execute("SELECT * FROM expense_file WHERE expense_id=? ORDER BY id",
                            (expense_id,)).fetchall()


def submit_expense(db, actor, expense_id: int, ip: str = "") -> None:
    row = get_expense(db, expense_id)
    if not row:
        raise ValidationError("报销项不存在")
    activity = get_activity(db, row["activity_id"])
    _edit_guard(activity, actor)
    if not _can_touch(actor, row, activity):
        raise ValidationError("只能提交自己的报销项")
    if row["status"] not in ("editing", "rejected"):
        raise ValidationError("该报销项已提交")
    files = files_of(db, expense_id)
    kinds = {f["kind"] for f in files}
    if "order" not in kinds:
        raise ValidationError("请至少上传 1 张订单截图")
    if "payment" not in kinds:
        raise ValidationError("请至少上传 1 张支付记录")
    invoices = [f for f in files if f["kind"] == "invoice"]
    if not invoices:
        raise ValidationError("请至少上传 1 个发票 PDF")

    with db.tx() as conn:
        conn.execute(
            "UPDATE expense SET status='submitted', submitted_at=?, reject_reason=NULL,"
            " reject_stage=NULL, dept_at=NULL, dept_by=NULL, chair_at=NULL,"
            " chair_by=NULL, updated_at=? WHERE id=?",
            (_now(), _now(), expense_id))
        accounts.audit(conn, accounts.actor_tag(actor), "expense.submit", f"expense:{expense_id}",
                       "", ip)


# ---------------------------------------------------------------- 审批

def approve(db, actor, expense_id: int, stage: str, ip: str = "") -> None:
    row = get_expense(db, expense_id)
    if not row:
        raise ValidationError("报销项不存在")
    activity = get_activity(db, row["activity_id"])
    if activity["status"] == "archived":
        raise ValidationError("活动已归档")
    if row["status"] != "submitted":
        raise ValidationError("只有已提交的报销项才能审批")
    if not accounts.can_approve_expense(actor, stage, activity["dept_code"]):
        raise ValidationError("没有该级别的审批权限")

    now = _now()
    # 超级管理员（主席团/root）一次审批即完成两级
    auto_chair = accounts.role_of(actor) in (config.ROLE_PRESIDIUM, config.ROLE_ROOT)
    with db.tx() as conn:
        if stage == "dept":
            if row["dept_at"]:
                raise ValidationError("部门级已经审批过")
            conn.execute("UPDATE expense SET dept_at=?, dept_by=? WHERE id=?",
                         (now, accounts.actor_tag(actor), expense_id))
            accounts.audit(conn, accounts.actor_tag(actor), "expense.approve.dept",
                           f"expense:{expense_id}", "", ip)
            if auto_chair:
                conn.execute(
                    "UPDATE expense SET chair_at=?, chair_by=?, status='approved'"
                    " WHERE id=?", (now, accounts.actor_tag(actor), expense_id))
                accounts.audit(conn, accounts.actor_tag(actor), "expense.approve.chair",
                               f"expense:{expense_id}", "auto", ip)
        elif stage == "chair":
            if not row["dept_at"]:
                raise ValidationError("需先通过部门级审批")
            conn.execute(
                "UPDATE expense SET chair_at=?, chair_by=?, status='approved'"
                " WHERE id=?", (now, accounts.actor_tag(actor), expense_id))
            accounts.audit(conn, accounts.actor_tag(actor), "expense.approve.chair",
                           f"expense:{expense_id}", "", ip)
        else:
            raise ValidationError("未知审批级别")


def reject(db, actor, expense_id: int, stage: str, reason: str, ip: str = "") -> None:
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("请填写打回理由")
    row = get_expense(db, expense_id)
    if not row:
        raise ValidationError("报销项不存在")
    activity = get_activity(db, row["activity_id"])
    if row["status"] != "submitted":
        raise ValidationError("只有已提交的报销项才能打回")
    if not accounts.can_approve_expense(actor, stage, activity["dept_code"]):
        raise ValidationError("没有该级别的审批权限")
    with db.tx() as conn:
        conn.execute(
            "UPDATE expense SET status='rejected', reject_reason=?, reject_stage=?,"
            " updated_at=? WHERE id=?", (reason, stage, _now(), expense_id))
        accounts.audit(conn, accounts.actor_tag(actor), f"expense.reject.{stage}",
                       f"expense:{expense_id}", reason, ip)


def void(db, actor, expense_id: int, reason: str, ip: str = "") -> None:
    row = get_expense(db, expense_id)
    if not row:
        raise ValidationError("报销项不存在")
    activity = get_activity(db, row["activity_id"])
    if row["status"] != "approved":
        raise ValidationError("只有已通过的报销项才能作废")
    if not _can_touch(actor, row, activity):
        raise ValidationError("没有权限")
    with db.tx() as conn:
        conn.execute(
            "UPDATE expense SET status='voided', voided_at=?, voided_by=?,"
            " reject_reason=? WHERE id=?", (_now(), accounts.actor_tag(actor), reason or "",
                                            expense_id))
        accounts.audit(conn, accounts.actor_tag(actor), "expense.void", f"expense:{expense_id}",
                       reason or "", ip)


# ---------------------------------------------------------------- 排序 / 归档

def reorder(db, actor, activity_id: int, ordered_ids: list[int], ip: str = "") -> None:
    if not accounts.has_permission(actor, "expense.reorder"):
        raise ValidationError("只有主席团可以调整顺序")
    activity = get_activity(db, activity_id)
    if not activity:
        raise ValidationError("活动不存在")
    with db.tx() as conn:
        for idx, eid in enumerate(ordered_ids):
            conn.execute(
                "UPDATE expense SET sort_key=? WHERE id=? AND activity_id=?",
                ((idx + 1) * 10, eid, activity_id))
        accounts.audit(conn, accounts.actor_tag(actor), "expense.reorder",
                       f"activity:{activity_id}", str(len(ordered_ids)), ip)


def archive(db, actor, activity_id: int, confirm_name: str, ip: str = "") -> None:
    activity = get_activity(db, activity_id)
    if not activity:
        raise ValidationError("活动不存在")
    if activity["status"] == "archived":
        raise ValidationError("活动已归档")
    if (confirm_name or "").strip() != activity["name"]:
        raise ValidationError("请输入完整的活动名称以确认归档")
    if not accounts.has_permission(actor, "expense.archive"):
        raise ValidationError("只有主席团可以归档")
    missing = missing_activity_files(db, activity_id)
    if missing:
        raise ValidationError("归档前请先上传：" + "、".join(missing))
    with db.tx() as conn:
        conn.execute(
            "UPDATE activity SET status='archived', archived_at=?, archived_by=?"
            " WHERE id=?", (_now(), accounts.actor_tag(actor), activity_id))
        accounts.audit(conn, accounts.actor_tag(actor), "activity.archive",
                       f"activity:{activity_id}", activity["code"], ip)


def unarchive(db, actor, activity_id: int, reason: str, ip: str = "") -> None:
    activity = get_activity(db, activity_id)
    if not activity:
        raise ValidationError("活动不存在")
    if activity["status"] != "archived":
        raise ValidationError("活动未归档")
    if not accounts.has_permission(actor, "expense.unarchive"):
        raise ValidationError("只有系统管理员可以撤销归档")
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("请填写撤销归档的原因")
    with db.tx() as conn:
        conn.execute(
            "UPDATE activity SET status='draft', archived_at=NULL, archived_by=NULL"
            " WHERE id=?", (activity_id,))
        accounts.audit(conn, accounts.actor_tag(actor), "activity.unarchive",
                       f"activity:{activity_id}", reason, ip)


# ---------------------------------------------------------------- 汇总

def activity_summary(db, activity_id: int) -> dict:
    """按类别汇总 + 转卡/汇款分组 + 按人汇总（对应决算表表2/表3）。"""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT * FROM expense WHERE activity_id=? AND status IN"
            " ('submitted','approved')", (activity_id,)).fetchall()
    return activity_summary_from_rows(rows)


def activity_summary_from_rows(rows) -> dict:
    by_category = {name: 0 for name in config.DECISION_CATEGORY_ORDER}
    by_person: dict[str, dict] = {}
    total = 0
    card_total = 0
    remit_total = 0
    for r in rows:
        cat = config.EXPENSE_CATEGORY_BY_KEY.get(r["category"])
        if not cat:
            continue
        by_category[cat["name"]] += r["amount_cents"]
        total += r["amount_cents"]
        if cat["group"] == "card":
            card_total += r["amount_cents"]
        else:
            remit_total += r["amount_cents"]
        person = by_person.setdefault(r["student_id"], {
            "student_id": r["student_id"], "name": r["applicant_name"],
            "amount_cents": 0, "items": 0})
        person["amount_cents"] += r["amount_cents"]
        person["items"] += 1
    return {
        "by_category": by_category,
        "by_person": list(by_person.values()),
        "total_cents": total,
        "card_total_cents": card_total,
        "remit_total_cents": remit_total,
        "count": len(rows),
    }


def refill(db, actor, expense_id: int, ip: str = "") -> int:
    """按已作废的报销项复制一份新的（保留原数据），供修改后重新提交。"""
    row = get_expense(db, expense_id)
    if not row:
        raise ValidationError("报销项不存在")
    if row["status"] != "voided":
        raise ValidationError("只有已作废的报销项可以重新填报")
    from datetime import datetime as _dt, timedelta
    try:
        voided = _dt.strptime(row["voided_at"] or "", "%Y-%m-%d %H:%M:%S")
    except ValueError:
        voided = _dt.now()
    if _dt.now() - voided > timedelta(hours=24):
        raise ValidationError("作废已超过 24 小时，只能删除该报销项")
    activity = get_activity(db, row["activity_id"])
    if not activity:
        raise ValidationError("活动不存在")
    if not _can_touch(actor, row, activity):
        raise ValidationError("只能重新填报自己的报销项")
    now = _now()
    with db.tx() as conn:
        sort_key = conn.execute(
            "SELECT COALESCE(MAX(sort_key), 0) + 1 FROM expense WHERE activity_id=?",
            (row["activity_id"],)).fetchone()[0]
        cur = conn.execute(
            "INSERT INTO expense(activity_id, category, amount_cents, summary,"
            " item_name, unit_price_cents, quantity, remit_method, public_transfer,"
            " invoice_no, invoice_code, invoice_type, applicant_id, applicant_name,"
            " student_id, status, sort_key, created_at, updated_at, refilled_from)"
            " VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?, 'editing', ?, ?, ?, ?)",
            (row["activity_id"], row["category"], row["amount_cents"], row["summary"],
             row["item_name"], row["unit_price_cents"], row["quantity"],
             row["remit_method"], row["public_transfer"], row["invoice_no"],
             row["invoice_code"], row["invoice_type"], actor["id"],
             actor["display_name"] or actor["student_id"], actor["student_id"],
             sort_key, now, now, expense_id))
        new_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO expense_file(expense_id, kind, name, path, mime, sha256, size)"
            " SELECT ?, kind, name, path, mime, sha256, size FROM expense_file"
            " WHERE expense_id=?", (new_id, expense_id))
        accounts.audit(conn, accounts.actor_tag(actor), "expense.refill",
                       f"expense:{new_id}", f"from expense:{expense_id}", ip)
    return new_id


def can_refill(row) -> bool:
    """作废 24 小时内可以重新填报。"""
    from datetime import datetime as _dt, timedelta

    try:
        voided = _dt.strptime(row["voided_at"] or "", "%Y-%m-%d %H:%M:%S")
    except (ValueError, KeyError):
        return True
    return _dt.now() - voided <= timedelta(hours=24)


def delete_voided(db, actor, expense_id: int, ip: str = "") -> None:
    """（兼容旧接口）删除已作废的报销项，规则同 delete_expense。"""
    delete_expense(db, actor, expense_id, ip)


STATUS_ORDER = {"editing": 0, "submitted": 1, "approved": 2, "voided": 3}


def sort_items(db, actor, activity_id: int, ip: str = "") -> None:
    """一键排序：状态 → 类别拼音首字母 → 提交时间。"""
    try:
        from pypinyin import Style, pinyin
    except Exception:  # noqa: BLE001
        pinyin = None

    activity = get_activity(db, activity_id)
    if not activity:
        raise ValidationError("活动不存在")
    if activity["status"] == "archived":
        raise ValidationError("活动已归档")
    with db.connect() as conn:
        rows = [dict(r) for r in conn.execute(
            "SELECT id, category, status, created_at FROM expense"
            " WHERE activity_id=?", (activity_id,)).fetchall()]

    cat_name = {c["key"]: c["name"] for c in config.EXPENSE_CATEGORIES}

    def initial(key: str) -> str:
        name = cat_name.get(key, key)
        if pinyin is None:
            return name
        letters = pinyin(name, style=Style.FIRST_LETTER, errors="ignore")
        return "".join(x[0] for x in letters if x) or name

    rows.sort(key=lambda r: (STATUS_ORDER.get(r["status"], 9), initial(r["category"]),
                             r["created_at"] or ""))
    with db.tx() as conn:
        for i, r in enumerate(rows, start=1):
            conn.execute("UPDATE expense SET sort_key=? WHERE id=?", (i, r["id"]))
        accounts.audit(conn, accounts.actor_tag(actor), "expense.sort",
                       f"activity:{activity_id}", f"{len(rows)} 条", ip)


def remove_files(db, expense_id: int, file_ids: list[int], ip: str = "") -> int:
    """删除指定附件记录（同时尽力删磁盘文件）。"""
    from pathlib import Path as _Path

    if not file_ids:
        return 0
    removed = 0
    paths = []
    with db.tx() as conn:
        for fid in file_ids:
            row = conn.execute(
                "SELECT * FROM expense_file WHERE id=? AND expense_id=?",
                (fid, expense_id)).fetchone()
            if not row:
                continue
            paths.append(row["path"])
            conn.execute("DELETE FROM expense_file WHERE id=?", (fid,))
            removed += 1
    for raw in paths:
        try:
            _Path(raw).unlink(missing_ok=True)
        except OSError:
            pass
    return removed
