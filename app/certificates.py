"""证明业务层：志愿服务证明、工作证明。

与请假单共用凭证号流水（`codes.VoucherCodec` + `counter('voucher')`），
区别只在内容字段与 PDF 版式：
- 志愿服务证明：A4 单页，中英文字段
- 工作证明：A4 双页（正面填值 + 背面说明），17 位编号 = 开具日期(8)+学号(7)+顺序号(2)
"""

from __future__ import annotations

import json
import os
import re
from datetime import date, datetime
from pathlib import Path

from . import cert_layouts, config
from .codes import VoucherCodec
from .db import DB
from .pdfgen import PdfBuilder
from .service import ValidationError

ROOT = Path(__file__).resolve().parent.parent
MONTHS_EN = ["Jan.", "Feb.", "Mar.", "Apr.", "May", "Jun.",
             "Jul.", "Aug.", "Sep.", "Oct.", "Nov.", "Dec."]
RATINGS = ["优秀", "良好", "中等", "及格"]
YM_RE = re.compile(r"^(\d{4})-(\d{1,2})$")
ID_RE = re.compile(config.STUDENT_ID_PATTERN)


# ---------------------------------------------------------------- 日期与文本

def parse_iso_date(raw: str) -> date:
    try:
        return datetime.strptime((raw or "").strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError("日期格式应为 YYYY-MM-DD")


def cn_date(d: date) -> str:
    return f"{d.year}年{d.month}月{d.day}日"


def en_date(d: date) -> str:
    return f"{MONTHS_EN[d.month - 1]} {d.day}, {d.year}"


def parse_ym(raw: str, field: str = "年月") -> tuple[int, int]:
    m = YM_RE.match((raw or "").strip())
    if not m:
        raise ValidationError(f"{field}格式应为 YYYY-MM")
    y, mo = int(m.group(1)), int(m.group(2))
    if not 1 <= mo <= 12 or not 2000 <= y <= 2100:
        raise ValidationError(f"{field}不合法")
    return y, mo


def ym_text(y: int, m: int) -> str:
    return f"{y}年{m}月"


def _clean(text: str, field: str, max_len: int, required: bool = True) -> str:
    text = (text or "").strip()
    if required and not text:
        raise ValidationError(f"{field}不能为空")
    if len(text) > max_len:
        raise ValidationError(f"{field}不能超过 {max_len} 字")
    return text


def _student_id(raw: str) -> str:
    sid = (raw or "").strip()
    if not ID_RE.match(sid):
        raise ValidationError("学号应为 7 位数字")
    return sid


# ---------------------------------------------------------------- 校验

def validate_volunteer(payload: dict, project=None) -> dict:
    """志愿服务证明：项目必须来自项目库（中英文以库为准）。"""
    if not project:
        raise ValidationError("请选择志愿服务项目")
    d = parse_iso_date(payload.get("service_date", ""))
    clean = {
        "name": _clean(payload.get("name"), "姓名", config.NAME_MAX),
        "student_id": _student_id(payload.get("student_id")),
        "service_date": d.isoformat(),
        "date_cn": cn_date(d),
        "date_en": en_date(d),
        "project_id": project["id"],
        "activity_name": project["name_cn"],
        "activity_name_en": project["name_en"],
        "name_en": _clean(payload.get("name_en"), "英文姓名", 60),
        "college": _clean(payload.get("college"), "学院", 30, required=False),
    }
    if not re.match(r"^[A-Za-z][A-Za-z .'\-]*$", clean["name_en"]):
        raise ValidationError("英文姓名只能包含英文字母、空格、点、连字符")
    # 英文正文里的「with Student ID ____」必须填学号，中英文保持一致
    clean["student_id_en"] = clean["student_id"]
    return clean


def _validate_positions(items: list[dict]) -> list[dict]:
    if not items:
        raise ValidationError("至少填写一段任职经历")
    if len(items) > config.POSITION_RECORD_MAX:
        raise ValidationError(f"任职经历最多 {config.POSITION_RECORD_MAX} 段")

    cleaned = []
    for idx, raw in enumerate(items, start=1):
        sy, sm = parse_ym(raw.get("start_ym"), f"第 {idx} 段起始年月")
        ey, em = parse_ym(raw.get("end_ym"), f"第 {idx} 段截止年月")
        if (ey, em) < (sy, sm):
            raise ValidationError(f"第 {idx} 段：截止月份不能早于起始月份")
        campus = (raw.get("campus") or "").strip()
        if campus not in config.CAMPUSES:
            raise ValidationError(f"第 {idx} 段：请选择校区")
        dept = (raw.get("dept_full") or "").strip()
        if dept not in config.DEPARTMENT_FULL:
            raise ValidationError(f"第 {idx} 段：请从列表选择任职部门")
        position = _clean(raw.get("position"), f"第 {idx} 段职位",
                          config.POSITION_TITLE_MAX)
        cleaned.append({
            "start": (sy, sm), "end": (ey, em),
            "start_ym": ym_text(sy, sm), "end_ym": ym_text(ey, em),
            "campus": campus, "dept_full": dept, "position": position,
        })

    cleaned.sort(key=lambda x: x["start"])
    for prev, cur in zip(cleaned, cleaned[1:]):
        if cur["start"] < prev["end"]:
            raise ValidationError(
                f"第 {cleaned.index(cur) + 1} 段的起始月份"
                f"（{ym_text(*cur['start'])}）早于上一段的截止月份"
                f"（{ym_text(*prev['end'])}）")
    for item in cleaned:
        item["line"] = (f"{item['start_ym']}至{item['end_ym']} 任"
                        f"{item['campus']}{item['dept_full']}{item['position']}")
    return cleaned


def validate_work(payload: dict) -> dict:
    positions = _validate_positions(payload.get("positions") or [])
    return {
        "name": _clean(payload.get("name"), "姓名", config.NAME_MAX),
        "student_id": _student_id(payload.get("student_id")),
        "positions": positions,
        "position_line": [p["line"] for p in positions],
        "start_ym": positions[0]["start_ym"],
        "end_ym": positions[-1]["end_ym"],
    }


VALIDATORS = {
    config.CERT_VOLUNTEER: validate_volunteer,
    config.CERT_WORK: validate_work,
}


# ---------------------------------------------------------------- 编号

def next_work_serial(conn, day: date, student_id: str) -> str:
    """开具日期(8) + 学号(7) + 顺序号(2)。同一人同一天从 01 递增。"""
    prefix = f"{day:%Y%m%d}{student_id}"
    row = conn.execute(
        "SELECT COUNT(*) AS n FROM certificate"
        " WHERE kind=? AND serial_no LIKE ?",
        (config.CERT_WORK, prefix + "%")).fetchone()
    seq = int(row["n"] or 0) + 1
    if seq > config.WORK_NO_DAILY_MAX:
        raise ValidationError("该学号当天的证明编号已用尽")
    return f"{prefix}{seq:02d}"


# ---------------------------------------------------------------- PDF

def pdf_dir() -> Path:
    base = Path(os.environ.get("DATA_DIR", ROOT / "data"))
    path = base / "pdf"
    path.mkdir(parents=True, exist_ok=True)
    return path


def render_images(kind: str, clean: dict, *, serial: str = "",
                  rating: str = "") -> list:
    """返回该证明的所有页面图像（工作证明含背面静态页）。"""
    if kind == config.CERT_VOLUNTEER:
        values = dict(clean)
        # 老数据可能没存 student_id_en，渲染时兜底用学号补上
        values.setdefault("student_id_en", clean.get("student_id", ""))
        values["student_id_en"] = values["student_id_en"] or clean.get("student_id", "")
        # 公章处的开具日期：按出单当天渲染
        values["issue_date_cn"] = cn_date(datetime.now().date())
        return [cert_layouts.render(cert_layouts.VOLUNTEER, values)]
    if kind == config.CERT_WORK:
        values = {
            "serial": serial,
            "name": clean["name"],
            "student_id": clean["student_id"],
            "start_ym": clean["start_ym"],
            "end_ym": clean["end_ym"],
            "rating": rating or clean.get("rating", ""),
            "issue_date": cn_date(datetime.now().date()),
            "position_line": clean["position_line"],
        }
        return [
            cert_layouts.render(cert_layouts.WORK_FRONT, values),
            cert_layouts.render_static(cert_layouts.WORK_BACK),
        ]
    raise ValidationError("未知的证明类型")


def build_pdf(kind: str, clean: dict, *, serial: str = "",
              rating: str = "") -> tuple[bytes, int]:
    pdf = PdfBuilder(210.0, 297.0)
    images = render_images(kind, clean, serial=serial, rating=rating)
    for img in images:
        pdf.add_image(img)
    return pdf.build(), len(images)


# ---------------------------------------------------------------- 落库

def create(db, codec: VoucherCodec, kind: str, payload: dict, *,
           applicant_id: int | None = None, email: str = "",
           ip: str = "", ua: str = "") -> dict:
    if kind not in VALIDATORS:
        raise ValidationError("未知的证明类型")
    project = None
    if kind == config.CERT_VOLUNTEER:
        from . import projects as project_mod
        pid = payload.get("project_id")
        project = project_mod.get_project(db, int(pid)) if str(pid).isdigit() else None
        if not project or not project["active"]:
            raise ValidationError("请选择有效的志愿服务项目")
        clean = validate_volunteer(payload, project)
    else:
        clean = validate_work(payload)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    today = date.today()
    with db.tx() as conn:
        seq = DB.next_counter(conn, "voucher")
        voucher = codec.make(seq)
        serial = next_work_serial(conn, today, clean["student_id"]) \
            if kind == config.CERT_WORK else ""
        cur = conn.execute(
            "INSERT INTO certificate(kind, voucher, serial_no, applicant_id, student_id,"
            " name, email, payload, status, ip, ua, submitted_at)"
            " VALUES(?,?,?,?,?,?,?,?, 'submitted', ?,?,?)",
            (kind, voucher, serial or None, applicant_id, clean["student_id"],
             clean["name"], email, json.dumps(clean, ensure_ascii=False),
             ip, ua[:200], now))
        cert_id = int(cur.lastrowid)

    return {"id": cert_id, "voucher": voucher, "serial": serial,
            "kind": kind, "status": "submitted", "clean": clean}


def get(db, cert_id: int):
    with db.connect() as conn:
        return conn.execute("SELECT * FROM certificate WHERE id=?", (cert_id,)).fetchone()


def get_by_voucher(db, voucher: str):
    with db.connect() as conn:
        return conn.execute("SELECT * FROM certificate WHERE voucher=?",
                            ((voucher or "").strip().upper(),)).fetchone()


def list_by_status(db, status: str, limit: int = 200):
    with db.connect() as conn:
        return conn.execute(
            "SELECT * FROM certificate WHERE status=? ORDER BY id DESC LIMIT ?",
            (status, limit)).fetchall()


def list_by_applicant(db, account_id: int, limit: int = 100):
    with db.connect() as conn:
        return conn.execute(
            "SELECT * FROM certificate WHERE applicant_id=? ORDER BY id DESC LIMIT ?",
            (account_id, limit)).fetchall()


def approve(db, codec: VoucherCodec, cert_id: int, reviewer: str, ip: str = "",
            rating: str = "") -> Path:
    """通过并出单：工作证明必须带绩效评级；渲染 PDF 落盘。"""
    row = get(db, cert_id)
    if not row:
        raise ValidationError("证明不存在")
    if row["status"] == "approved":
        path = Path(row["pdf_path"]) if row["pdf_path"] else None
        if path and path.exists():
            return path
    if row["status"] not in ("submitted", "rejected"):
        raise ValidationError("当前状态不能审批")

    if row["kind"] == config.CERT_WORK:
        rating = (rating or row["rating"] or "").strip()
        if rating not in RATINGS:
            raise ValidationError("请选择绩效评级（优秀/良好/中等/及格）")
    else:
        rating = ""

    clean = json.loads(row["payload"])
    pdf_bytes, pages = build_pdf(row["kind"], clean,
                                 serial=row["serial_no"] or "", rating=rating)
    path = pdf_dir() / f"cert-{cert_id}.pdf"
    path.write_bytes(pdf_bytes)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db.tx() as conn:
        conn.execute(
            "UPDATE certificate SET status='approved', issued_by=?, issued_at=?,"
            " pdf_path=?, rating=? WHERE id=?",
            (reviewer, now, str(path), rating or None, cert_id))
        conn.execute(
            "INSERT INTO audit_log(actor, action, target, detail, ip, at)"
            " VALUES(?,?,?,?,?,?)",
            (reviewer, "cert.approve", f"cert:{cert_id}",
             f"{row['kind']} rating={rating or '-'} pages={pages}"
             f" sha={_sha256(pdf_bytes)[:12]}", ip, now))
    return path


def approve_batch(db, codec: VoucherCodec, cert_ids: list[int], reviewer: str,
                  rating: str = "", ip: str = "") -> dict:
    """批量通过（用于工作证明统一评级）。返回 {ok: [...], failed: [(id, 原因)]}。"""
    ok, failed = [], []
    for cid in cert_ids:
        try:
            approve(db, codec, cid, reviewer, ip=ip, rating=rating)
            ok.append(cid)
        except Exception as exc:  # noqa: BLE001
            failed.append((cid, str(exc)))
    return {"ok": ok, "failed": failed}


def reject(db, cert_id: int, reviewer: str, reason: str, ip: str = "") -> None:
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("请填写驳回理由")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db.tx() as conn:
        conn.execute(
            "UPDATE certificate SET status='rejected', reject_reason=? WHERE id=?",
            (reason, cert_id))
        conn.execute(
            "INSERT INTO audit_log(actor, action, target, detail, ip, at)"
            " VALUES(?,?,?,?,?,?)",
            (reviewer, "cert.reject", f"cert:{cert_id}", reason, ip, now))


def _sha256(data: bytes) -> str:
    import hashlib
    return hashlib.sha256(data).hexdigest()


def void(db, cert_id: int, reviewer: str, reason: str, ip: str = "") -> None:
    """作废已开具的证明（PDF 保留，状态置为 voided）。"""
    reason = (reason or "").strip()
    if not reason:
        raise ValidationError("请填写作废原因")
    row = get(db, cert_id)
    if not row:
        raise ValidationError("证明不存在")
    if row["status"] == "voided":
        raise ValidationError("该证明已作废")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db.tx() as conn:
        conn.execute(
            "UPDATE certificate SET status='voided', voided_at=?, void_reason=?"
            " WHERE id=?", (now, reason, cert_id))
        conn.execute(
            "INSERT INTO audit_log(actor, action, target, detail, ip, at)"
            " VALUES(?,?,?,?,?,?)",
            (reviewer, "cert.void", f"cert:{cert_id}", reason, ip, now))


def reissue(db, codec: VoucherCodec, cert_id: int, reviewer: str,
            ip: str = "") -> dict:
    """按作废的证明重新开一张：复制内容，新凭证号（工作证明重新编号）。"""
    row = get(db, cert_id)
    if not row:
        raise ValidationError("证明不存在")
    if row["status"] != "voided":
        raise ValidationError("只有已作废的证明可以重开")
    payload = json.loads(row["payload"])
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    today = date.today()
    with db.tx() as conn:
        seq = DB.next_counter(conn, "voucher")
        voucher = codec.make(seq)
        serial = next_work_serial(conn, today, payload["student_id"]) \
            if row["kind"] == config.CERT_WORK else ""
        cur = conn.execute(
            "INSERT INTO certificate(kind, voucher, serial_no, applicant_id, student_id,"
            " name, email, payload, status, submitted_at, reissued_from)"
            " VALUES(?,?,?,?,?,?,?,?, 'submitted', ?, ?)",
            (row["kind"], voucher, serial or None, row["applicant_id"],
             payload["student_id"], payload["name"], row["email"],
             json.dumps(payload, ensure_ascii=False), now, cert_id))
        new_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO audit_log(actor, action, target, detail, ip, at)"
            " VALUES(?,?,?,?,?,?)",
            (reviewer, "cert.reissue", f"cert:{new_id}", f"from cert:{cert_id}", ip, now))
    return {"id": new_id, "voucher": voucher, "serial": serial}
