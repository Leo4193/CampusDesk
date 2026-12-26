"""请假单（v1 的 application / item 表）：审批、出单与通知。

历史背景：请假单最初有一套独立的 `/admin` 后台，后来证明审批统一到
「证明审批」页面（web_certs.review_page），`/admin` 已下线。为了让
「请假单审批」和另外两类证明完全一致，这里把审批所需的领域逻辑集中成
纯函数：web_certs 只负责渲染，server.py 只负责游客侧的提交/查询/下载。

约定：
- 每个函数都显式接收 db，方便测试与复用；
- 状态不合法时抛 service.ValidationError，由 web 层转成 400；
- 邮件通知失败只打印日志，不影响审批结果。
"""

from __future__ import annotations

import hashlib
import os
import threading
from datetime import datetime
from pathlib import Path

from . import mailer
from .render import Layout, build_pdf, cn_date
from .seal import open_seal
from .service import ValidationError, create_application

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(os.environ.get("DATA_DIR", ROOT / "data"))
KEY = bytes.fromhex(os.environ.get(
    "APP_KEY", "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"))
BASE_IMAGE = Path(os.environ.get("BASE_IMAGE", ROOT / "assets" / "base.jpg"))

STATUS_LABEL = {"submitted": "待审批", "approved": "已通过", "partial": "部分通过",
                "rejected": "已驳回", "voided": "已作废"}
ITEM_LABEL = {"pending": "待审批", "approved": "已通过", "rejected": "未通过"}

_layout: Layout | None = None
_layout_lock = threading.Lock()


def pdf_dir() -> Path:
    d = DATA / "pdf"
    d.mkdir(parents=True, exist_ok=True)
    return d


def layout() -> Layout:
    global _layout
    with _layout_lock:
        if _layout is None:
            _layout = Layout(BASE_IMAGE)
        return _layout


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _log(conn, item_id: int, actor: str, action: str, reason: str | None,
         now: str, ip: str = "") -> None:
    conn.execute("INSERT INTO approval_log(item_id, admin, action, reason, at, ip)"
                 " VALUES(?,?,?,?,?,?)",
                 (item_id, actor, action, reason, now, ip or ""))


def recompute_status(conn, app_id: int) -> str:
    """由条目状态汇总申请状态：全通过=approved，全驳回=rejected，
    有未处理=submitted，其余（部分通过）=partial。"""
    rows = conn.execute("SELECT status FROM item WHERE application_id=?",
                        (app_id,)).fetchall()
    states = [r["status"] for r in rows]
    if not states:
        return "submitted"
    if all(s == "approved" for s in states):
        return "approved"
    if all(s == "rejected" for s in states):
        return "rejected"
    if any(s == "pending" for s in states):
        return "submitted"
    return "partial"


# ---------------------------------------------------------------- 查询

APP_COLUMNS = """
    a.id AS app_id, a.voucher, a.name, a.student_id, a.college, a.reason,
    a.status, a.submitted_at, a.is_retro, a.voided_at, a.void_reason,
    (SELECT COUNT(*) FROM item i WHERE i.application_id = a.id) AS n_items,
    (SELECT COUNT(*) FROM item i WHERE i.application_id = a.id
       AND i.status = 'pending') AS n_pending,
    (SELECT COUNT(*) FROM item i WHERE i.application_id = a.id
       AND i.status = 'approved') AS n_approved,
    (SELECT MIN(i.course_date) FROM item i WHERE i.application_id = a.id) AS first_date,
    (SELECT MAX(i.course_date) FROM item i WHERE i.application_id = a.id) AS last_date,
    (SELECT MAX(i.approved_at) FROM item i WHERE i.application_id = a.id) AS approved_at
"""


def _where(status_tab: str) -> str:
    return {
        "submitted": "a.status = 'submitted'",
        "done": "a.status IN ('approved','partial','rejected')",
        "voided": "a.status = 'voided'",
    }.get(status_tab, "1=1")


def list_apps(db, status_tab: str = "submitted") -> list[dict]:
    """审批列表：一条申请单一行（条目数、待审数、已通过数聚合在内）。"""
    limit = 300 if status_tab in ("done", "voided", "all") else 200
    with db.connect() as conn:
        rows = conn.execute(
            f"SELECT {APP_COLUMNS} FROM application a WHERE {_where(status_tab)}"
            f" ORDER BY a.id DESC LIMIT {limit}").fetchall()
    return [dict(r) for r in rows]


def list_export_rows(db, status_tab: str = "submitted") -> list[dict]:
    """导出用：一条请假条目一行（请假单归档表格的口径）。"""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT i.slip_no, i.course_date, i.period_start, i.period_end,"
            " i.course_code, i.course_name, i.teacher, i.status, i.reject_reason,"
            " i.approved_by, i.approved_at,"
            " a.voucher, a.name, a.student_id, a.reason, a.submitted_at,"
            " a.status AS app_status, a.voided_at"
            " FROM item i JOIN application a ON a.id = i.application_id"
            f" WHERE {_where(status_tab)}"
            " ORDER BY i.id DESC LIMIT 600").fetchall()
    return [dict(r) for r in rows]


def detail(db, app_id: int) -> dict | None:
    """申请详情：条目 + 审批记录 + 查询/下载记录。"""
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM application WHERE id=?", (app_id,)).fetchone()
        if not row:
            return None
        items = [dict(r) for r in conn.execute(
            "SELECT * FROM item WHERE application_id=? ORDER BY seq", (app_id,))]
        for it in items:
            it["status_label"] = ITEM_LABEL.get(it["status"], it["status"])
        views = conn.execute(
            "SELECT COUNT(*) c FROM query_log WHERE application_id=? AND action='view'",
            (app_id,)).fetchone()["c"]
        alogs = conn.execute(
            "SELECT l.* FROM approval_log l JOIN item i ON i.id = l.item_id"
            " WHERE i.application_id=? ORDER BY l.id DESC LIMIT 50", (app_id,)).fetchall()
        qlogs = conn.execute(
            "SELECT * FROM query_log WHERE application_id=? ORDER BY id DESC LIMIT 50",
            (app_id,)).fetchall()
    logs = [{"at": r["at"], "kind": "审批",
             "detail": f"{r['admin']} {r['action']} {r['reason'] or ''}".strip()}
            for r in alogs]
    logs += [{"at": r["at"], "kind": r["action"],
              "detail": f"{r['result'] or ''} {r['ip'] or ''}".strip()}
             for r in qlogs]
    logs.sort(key=lambda x: x["at"], reverse=True)
    app = dict(row)
    app["items"] = items
    app["views"] = views
    app["logs"] = logs
    app["n_items"] = len(items)
    app["n_pending"] = sum(1 for i in items if i["status"] == "pending")
    app["n_approved"] = sum(1 for i in items if i["status"] == "approved")
    app["status_label"] = STATUS_LABEL.get(app["status"], app["status"])
    app["item_labels"] = ITEM_LABEL
    return app


# ---------------------------------------------------------------- 审批动作

def _load_item(conn, item_id: int):
    item = conn.execute("SELECT * FROM item WHERE id=?", (item_id,)).fetchone()
    if not item:
        raise ValidationError("条目不存在")
    if item["status"] != "pending":
        raise ValidationError("该条目已处理")
    return item


def approve_item(db, item_id: int, actor: str, ip: str = "") -> dict:
    now = _now()
    with db.tx() as conn:
        item = _load_item(conn, item_id)
        conn.execute("UPDATE item SET status='approved', approved_by=?, approved_at=?,"
                     " reject_reason=NULL WHERE id=?", (actor, now, item_id))
        _log(conn, item_id, actor, "通过", None, now, ip)
        app_id = item["application_id"]
        conn.execute("UPDATE application SET status=? WHERE id=?",
                     (recompute_status(conn, app_id), app_id))
    notify_applicant(db, app_id)
    return {"app_id": app_id}


def reject_item(db, item_id: int, actor: str, reason: str, ip: str = "") -> dict:
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("请填写驳回理由")
    now = _now()
    with db.tx() as conn:
        item = _load_item(conn, item_id)
        conn.execute("UPDATE item SET status='rejected', reject_reason=?, approved_by=?,"
                     " approved_at=? WHERE id=?", (reason, actor, now, item_id))
        _log(conn, item_id, actor, "驳回", reason, now, ip)
        app_id = item["application_id"]
        conn.execute("UPDATE application SET status=? WHERE id=?",
                     (recompute_status(conn, app_id), app_id))
    notify_applicant(db, app_id)
    return {"app_id": app_id}


def _load_app(conn, app_id: int):
    app = conn.execute("SELECT * FROM application WHERE id=?", (app_id,)).fetchone()
    if not app:
        raise ValidationError("申请不存在")
    return app


def approve_app(db, app_id: int, actor: str, ip: str = "") -> dict:
    """整单通过：把所有待审条目一次通过（原「全部通过」）。"""
    now = _now()
    with db.tx() as conn:
        app = _load_app(conn, app_id)
        if app["status"] == "voided":
            raise ValidationError("该申请已作废")
        rows = conn.execute("SELECT id FROM item WHERE application_id=?"
                            " AND status='pending'", (app_id,)).fetchall()
        if not rows:
            raise ValidationError("没有待审批的条目")
        for r in rows:
            conn.execute("UPDATE item SET status='approved', approved_by=?,"
                         " approved_at=?, reject_reason=NULL WHERE id=?",
                         (actor, now, r["id"]))
            _log(conn, r["id"], actor, "通过", None, now, ip)
        conn.execute("UPDATE application SET status=? WHERE id=?",
                     (recompute_status(conn, app_id), app_id))
    notify_applicant(db, app_id)
    return {"count": len(rows)}


def reject_app(db, app_id: int, actor: str, reason: str, ip: str = "") -> dict:
    """整单驳回：所有待审条目记同一条理由。"""
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("请填写驳回理由")
    now = _now()
    with db.tx() as conn:
        app = _load_app(conn, app_id)
        if app["status"] == "voided":
            raise ValidationError("该申请已作废")
        rows = conn.execute("SELECT id FROM item WHERE application_id=?"
                            " AND status='pending'", (app_id,)).fetchall()
        if not rows:
            raise ValidationError("没有待审批的条目")
        for r in rows:
            conn.execute("UPDATE item SET status='rejected', reject_reason=?,"
                         " approved_by=?, approved_at=? WHERE id=?",
                         (reason, actor, now, r["id"]))
            _log(conn, r["id"], actor, "驳回", reason, now, ip)
        conn.execute("UPDATE application SET status=? WHERE id=?",
                     (recompute_status(conn, app_id), app_id))
    notify_applicant(db, app_id)
    return {"count": len(rows)}


def void_app(db, app_id: int, actor: str, reason: str, ip: str = "") -> dict:
    """作废整张请假单：作废后不再提供下载，条目状态保持不变。"""
    reason = (reason or "").strip() or "管理员作废"
    now = _now()
    with db.tx() as conn:
        app = _load_app(conn, app_id)
        if app["status"] == "voided":
            raise ValidationError("该申请已作废")
        conn.execute("UPDATE application SET status='voided', voided_at=?,"
                     " void_reason=? WHERE id=?", (now, reason, app_id))
    notify_applicant(db, app_id)
    return {"app_id": app_id}


def reissue_app(db, codec, app_id: int, actor: str, ip: str = "") -> dict:
    """按作废的请假单重开一张：内容照抄，重新分配凭证号与请假单编号。"""
    with db.connect() as conn:
        app = _load_app(conn, app_id)
        if app["status"] != "voided":
            raise ValidationError("只有已作废的请假单可以重开")
        items = [dict(r) for r in conn.execute(
            "SELECT * FROM item WHERE application_id=? ORDER BY seq", (app_id,))]
    if not items:
        raise ValidationError("该申请没有条目，无法重开")
    payload = [{"course_date": i["course_date"], "period_start": i["period_start"],
                "period_end": i["period_end"], "course_code": i["course_code"],
                "course_name": i["course_name"], "teacher": i["teacher"]}
               for i in items]
    new_app = create_application(
        db, codec, name=app["name"], student_id=app["student_id"],
        college=app["college"], reason=app["reason"],
        email_hmac=app["email_hmac"] or "", email_enc=app["email_enc"],
        items=payload, ip=ip, ua="reissue")
    return new_app


# ---------------------------------------------------------------- 出单

def ensure_pdf(db, app_id: int) -> tuple[Path | None, int]:
    """生成/复用整张请假单 PDF，返回（路径, 页数）。已通过条目变化时重生成。"""
    path = pdf_dir() / f"{app_id}.pdf"
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM application WHERE id=?", (app_id,)).fetchone()
        items = [dict(r) for r in conn.execute(
            "SELECT * FROM item WHERE application_id=? AND status='approved' ORDER BY seq",
            (app_id,))]
        latest = conn.execute(
            "SELECT MAX(approved_at) m FROM item WHERE application_id=?"
            " AND status='approved'", (app_id,)).fetchone()["m"]
    if not row or not items or row["status"] == "voided":
        return None, 0

    stale = not path.exists()
    if not stale and latest:
        try:
            stale = datetime.fromisoformat(latest) > datetime.fromtimestamp(
                path.stat().st_mtime)
        except ValueError:
            stale = True
    if stale:
        rec = dict(row)
        rec["issuer"] = items[0].get("approved_by") or "校园学生事务中心"
        rec["issue_date_cn"] = cn_date(row["submitted_at"][:10])
        pdf, pages = build_pdf(layout(), rec, items)
        path.write_bytes(pdf)
        with db.tx() as conn:
            conn.execute(
                "INSERT INTO document(application_id, pdf_path, pdf_sha256, page_count,"
                " created_at) VALUES(?,?,?,?,?)",
                (app_id, str(path), hashlib.sha256(pdf).hexdigest(), pages, _now()))
    else:
        pages = len(items)
    return path, pages


def ensure_item_pdf(db, item_id: int) -> Path | None:
    """单张请假单 PDF（详情里逐条下载）。"""
    path = pdf_dir() / f"item-{item_id}.pdf"
    with db.connect() as conn:
        item = conn.execute("SELECT * FROM item WHERE id=?", (item_id,)).fetchone()
        if not item:
            return None
        app = conn.execute("SELECT * FROM application WHERE id=?",
                           (item["application_id"],)).fetchone()
    if not app or app["status"] == "voided" or item["status"] != "approved":
        return None
    stale = not path.exists()
    if not stale and item["approved_at"]:
        try:
            stale = (datetime.fromisoformat(item["approved_at"])
                     > datetime.fromtimestamp(path.stat().st_mtime))
        except ValueError:
            stale = True
    if stale:
        rec = dict(app)
        rec["issuer"] = item["approved_by"] or "校园学生事务中心"
        rec["issue_date_cn"] = cn_date(app["submitted_at"][:10])
        pdf, _ = build_pdf(layout(), rec, [dict(item)])
        path.write_bytes(pdf)
    return path


def log_query(db, app_id, result: str, ip: str, action: str = "query",
              ua: str = "") -> None:
    with db.tx() as conn:
        conn.execute(
            "INSERT INTO query_log(application_id, action, ip, ua, result, at)"
            " VALUES(?,?,?,?,?,?)",
            (app_id, action, ip, (ua or "")[:200], result, _now()))


# ---------------------------------------------------------------- 通知

def notify_applicant(db, app_id: int) -> None:
    """审批结果邮件通知；未勾选通知或没有加密邮箱时静默跳过。"""
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM application WHERE id=?", (app_id,)).fetchone()
        if not row or not row["email_enc"]:
            return
        last = row["notified_at"]
        if last:
            try:
                delta = (datetime.now() - datetime.strptime(
                    last, "%Y-%m-%d %H:%M:%S")).total_seconds()
                if delta < 3600:
                    return
            except ValueError:
                pass
        items = conn.execute("SELECT * FROM item WHERE application_id=? ORDER BY seq",
                             (app_id,)).fetchall()
    try:
        email = open_seal(KEY, row["email_enc"])
    except Exception as exc:  # noqa: BLE001
        print("NOTICE DECRYPT FAIL", repr(exc), flush=True)
        return

    status_label = STATUS_LABEL.get(row["status"], row["status"])
    lines = []
    for it in items:
        label = ITEM_LABEL.get(it["status"], it["status"])
        if it["status"] == "rejected" and it["reject_reason"]:
            label += f"（{it['reject_reason']}）"
        lines.append(f"- {it['course_date']} 第{it['period_start']}-{it['period_end']}节 "
                     f"{it['course_name']}：{label}")

    base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
    body = (f"{row['name']} 同学：\n\n"
            f"你提交的事假证明申请（凭证号 {row['voucher']}）状态已更新：{status_label}\n\n"
            + "\n".join(lines) + "\n\n")
    if base:
        body += f"查询与下载：{base}/query\n（用学校邮箱接收验证码后查看）\n\n"
    body += "CampusDesk 校园办公平台\n"

    try:
        mailer.send_notice(email, f"事假证明申请结果（{row['voucher']}）", body)
    except Exception as exc:  # noqa: BLE001
        print("NOTICE FAIL", repr(exc), flush=True)
        return
    with db.tx() as conn:
        conn.execute("UPDATE application SET notified_at=? WHERE id=?", (_now(), app_id))
