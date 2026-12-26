"""业务层：提交申请、编号分配、出单。"""

from __future__ import annotations

import hashlib
import hmac
import re
from datetime import date, datetime

from . import config
from .codes import VoucherCodec, is_retro, slip_no
from .db import DB


class ValidationError(ValueError):
    pass


def _clean(s: str, field: str, max_len: int) -> str:
    s = (s or "").strip()
    if not s:
        raise ValidationError(f"{field}不能为空")
    if len(s) > max_len:
        raise ValidationError(f"{field}不能超过 {max_len} 字")
    return s


def _parse_date(s: str) -> date:
    try:
        return datetime.strptime(s.strip(), "%Y-%m-%d").date()
    except ValueError:
        raise ValidationError("课程日期格式应为 YYYY-MM-DD")


def validate_items(items: list[dict], today: date) -> list[dict]:
    if not items:
        raise ValidationError("至少填写一个请假条目")
    if len(items) > config.ITEMS_MAX:
        raise ValidationError(f"单次最多 {config.ITEMS_MAX} 个条目")

    cleaned = []
    for idx, raw in enumerate(items, start=1):
        d = _parse_date(raw.get("course_date", ""))
        try:
            start = int(raw.get("period_start"))
            end = int(raw.get("period_end"))
        except (TypeError, ValueError):
            raise ValidationError(f"第 {idx} 条：节次必须为整数")
        if not (config.PERIOD_MIN <= start <= end <= config.PERIOD_MAX):
            raise ValidationError(f"第 {idx} 条：节次范围不合法")
        cleaned.append({
            "course_date": d,
            "period_start": start,
            "period_end": end,
            "course_code": _clean(raw.get("course_code"), f"第 {idx} 条课号", 20),
            "course_name": _clean(raw.get("course_name"), f"第 {idx} 条课程名称", 40),
            "teacher": _clean(raw.get("teacher"), f"第 {idx} 条任课教师", 20),
        })

    # 同一天内节次区间不得重叠
    by_date: dict[date, list[dict]] = {}
    for it in cleaned:
        by_date.setdefault(it["course_date"], []).append(it)
    for d, group in by_date.items():
        group.sort(key=lambda x: (x["period_start"], x["period_end"]))
        for a, b in zip(group, group[1:]):
            if b["period_start"] <= a["period_end"]:
                raise ValidationError(
                    f"{d:%Y-%m-%d} 的第 {a['period_start']}-{a['period_end']} 节"
                    f"与第 {b['period_start']}-{b['period_end']} 节重叠"
                )
    return cleaned


def create_application(
    db: DB,
    codec: VoucherCodec,
    *,
    name: str,
    student_id: str,
    college: str,
    reason: str,
    email: str = "",
    email_hmac: str | None = None,
    email_enc: str | None = None,
    items: list[dict],
    ip: str = "",
    ua: str = "",
    today: date | None = None,
) -> dict:
    today = today or date.today()
    name = _clean(name, "姓名", config.NAME_MAX)
    student_id = (student_id or "").strip()
    if not re.match(config.STUDENT_ID_PATTERN, student_id):
        raise ValidationError("学号应为 7 位数字")
    if college not in config.COLLEGES:
        raise ValidationError("请从列表中选择学院")
    reason = _clean(reason, "申请事由", config.REASON_MAX)
    if email_hmac is None:
        if not email.lower().endswith("@example.edu.cn"):
            raise ValidationError("请使用 @example.edu.cn 邮箱")
        email_hmac = hmac.new(codec.key, email.lower().encode(), hashlib.sha256).hexdigest()
    cleaned = validate_items(items, today)
    retro = any(is_retro(it["course_date"].isoformat(), today) for it in cleaned)

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    with db.tx() as conn:
        vseq = DB.next_counter(conn, "voucher")
        voucher = codec.make(vseq)
        day_key = f"slip:{today:%Y%m%d}"
        cur = conn.execute(
            """INSERT INTO application
               (voucher, voucher_seq, name, student_id, college, reason, email_hmac,
                email_enc, is_retro, status, ip, ua, submitted_at)
               VALUES (?,?,?,?,?,?,?,?,?, 'submitted', ?,?,?)""",
            (voucher, vseq, name, student_id, college, reason, email_hmac,
             email_enc, 1 if retro else 0, ip, ua, now),
        )
        app_id = cur.lastrowid
        out_items = []
        for i, it in enumerate(cleaned, start=1):
            seq = DB.next_counter(conn, day_key)
            no = slip_no(today, seq)
            conn.execute(
                """INSERT INTO item
                   (application_id, seq, course_date, period_start, period_end,
                    course_code, course_name, teacher, slip_no, is_retro)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (app_id, i, it["course_date"].isoformat(), it["period_start"],
                 it["period_end"], it["course_code"], it["course_name"],
                 it["teacher"], no,
                 1 if is_retro(it["course_date"].isoformat(), today) else 0),
            )
            out_items.append({"seq": i, "slip_no": no, **it})

    return {
        "id": app_id,
        "voucher": voucher,
        "submitted_at": now,
        "is_retro": retro,
        "items": [
            {**it, "course_date": it["course_date"].isoformat()} for it in out_items
        ],
    }


def load_application(db: DB, app_id: int) -> dict | None:
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM application WHERE id = ?", (app_id,)).fetchone()
        if not row:
            return None
        items = conn.execute(
            "SELECT * FROM item WHERE application_id = ? ORDER BY seq", (app_id,)
        ).fetchall()
    app = dict(row)
    app["items"] = [dict(i) for i in items]
    return app


def approved_items(app: dict) -> list[dict]:
    return [i for i in app["items"] if i["status"] == "approved"]
