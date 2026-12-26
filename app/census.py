"""人事清查：轮次、问卷提交、审核建号。

规则：
- 超级管理员发起一轮清查，轮次号自增；不清空任何历史数据
- 每轮每人**必须重新填写**问卷（不提供"更新上次内容"），一个学号一次有效提交，可撤回重填
- 学号与邮箱不变，所以提交总能对应到同一个人（已有账号则更新，没有则建号）
- 审核：仅超级管理员（主席团/root）可审；部门负责人（管理员）没有审批权
- 审批结果（通过/不通过）通过邮件通知申请人
- 通过时以**审核结果**为准：可改部门、任职、组别后再通过
- 未填问卷的人不阻断业务，只在登录时提示
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime

from . import accounts, config, mailer
from .service import ValidationError

GRADE_RE = re.compile(r"^\d{4}级$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- 轮次

def current_round(db) -> int:
    with db.connect() as conn:
        row = conn.execute("SELECT MAX(round_no) AS r FROM census").fetchone()
        return int(row["r"] or 0) if row else 0


def start_round(db, actor: str, ip: str = "") -> int:
    with db.tx() as conn:
        row = conn.execute("SELECT MAX(round_no) AS r FROM census").fetchone()
        nxt = int(row["r"] or 0) + 1
        conn.execute(
            "INSERT INTO census(round_no, started_at, started_by) VALUES(?,?,?)",
            (nxt, _now(), actor))
        accounts.audit(conn, actor, "census.start", f"round:{nxt}", "", ip)
    return nxt


def list_rounds(db, limit: int = 20):
    with db.connect() as conn:
        return conn.execute(
            "SELECT * FROM census ORDER BY round_no DESC LIMIT ?", (limit,)).fetchall()


# ---------------------------------------------------------------- 问卷校验

def validate_questionnaire(payload: dict, allow_presidium: bool = False) -> dict:
    def text(key: str, label: str, max_len: int, required: bool = True) -> str:
        value = (payload.get(key) or "").strip()
        if required and not value:
            raise ValidationError(f"{label}不能为空")
        if len(value) > max_len:
            raise ValidationError(f"{label}不能超过 {max_len} 字")
        return value

    sid = (payload.get("student_id") or "").strip()
    if not re.match(config.STUDENT_ID_PATTERN, sid):
        raise ValidationError("学号应为 7 位数字")

    gender = text("gender", "性别", 4)
    if gender not in config.GENDERS:
        raise ValidationError("请选择性别")

    grade = text("grade", "年级", 8)
    if not GRADE_RE.match(grade):
        raise ValidationError("年级格式应形如 2024级")

    college = text("college", "学院", 30)
    if college not in config.COLLEGES:
        raise ValidationError("请从列表选择学院")

    politics = text("politics", "政治面貌", 10)
    if politics not in config.POLITICS:
        raise ValidationError("请选择政治面貌")

    position = text("position", "任职", 20)
    dept_full = (payload.get("dept_full") or "").strip()
    if position == config.POSITION_PRESIDIUM and allow_presidium:
        dept = None
        dept_full = ""
    else:
        dept = next((d for d in config.DEPARTMENTS if d["full"] == dept_full), None)
        if not dept:
            raise ValidationError("请选择部门")

    allowed_positions = (config.POSITIONS_ADMIN if allow_presidium
                         else config.POSITIONS)
    if position not in allowed_positions:
        raise ValidationError("请选择任职")

    group_name = (payload.get("group_name") or "").strip()
    if position not in (config.POSITION_EXECUTIVE, config.POSITION_PRESIDIUM):
        if not group_name:
            raise ValidationError("非部门负责人需填写组别")
    if len(group_name) > 20:
        raise ValidationError("组别不能超过 20 字")

    phone = text("phone", "联系方式", 11)
    if not phone.isdigit() or len(phone) != 11:
        raise ValidationError("手机号应为 11 位数字")

    birthday = text("birthday", "生日", 10)
    if not DATE_RE.match(birthday):
        raise ValidationError("生日格式应为 YYYY-MM-DD")
    try:
        datetime.strptime(birthday, "%Y-%m-%d")
    except ValueError:
        raise ValidationError("生日不合法")

    return {
        "name": text("name", "姓名", config.NAME_MAX),
        "student_id": sid,
        "gender": gender,
        "grade": grade,
        "college": college,
        "major": text("major", "专业", 30),
        "politics": politics,
        "dept_code": dept["code"] if dept else "",
        "dept_full": dept["full"] if dept else "",
        "dept_short": dept["short"] if dept else "",
        "position": position,
        "group_name": group_name,
        "phone": phone,
        "birthday": birthday,
    }


# ---------------------------------------------------------------- 提交

def submit(db, payload: dict, email: str, ip: str = "",
           allow_open: bool = False) -> dict:
    """allow_open=True 用于开放注册：没有进行中的清查时，round_no 记为 0。"""
    clean = validate_questionnaire(payload)
    if allow_open:
        # 注册：邮箱 / 学号 / 账号必须 1:1，已存在只能登录
        expected = accounts.email_for_student(clean["student_id"])
        if accounts.normalize_email(email) != expected:
            raise ValidationError("邮箱与学号不一致，请使用本人学校邮箱")
        with db.connect() as conn:
            exists = (accounts.find_by_student_id(conn, clean["student_id"])
                      or accounts.find_by_email(conn, expected))
        if exists:
            raise ValidationError("该邮箱/学号已注册，请直接登录")
    round_no = current_round(db)
    if round_no <= 0:
        if not allow_open:
            raise ValidationError("当前没有进行中的人事清查")
        round_no = 0

    now = _now()
    with db.tx() as conn:
        # 同一轮同一学号只保留一条有效提交：旧的置为 withdrawn
        conn.execute(
            "UPDATE census_submission SET status='withdrawn'"
            " WHERE round_no=? AND student_id=? AND status IN ('pending','rejected')",
            (round_no, clean["student_id"]))
        cur = conn.execute(
            "INSERT INTO census_submission(round_no, student_id, email, payload,"
            " status, submitted_at) VALUES(?,?,?,?, 'pending', ?)",
            (round_no, clean["student_id"], accounts.normalize_email(email),
             json.dumps(clean, ensure_ascii=False), now))
        sub_id = int(cur.lastrowid)
        accounts.audit(conn, email, "census.submit", f"sub:{sub_id}",
                       f"round={round_no}", ip)
    return {"id": sub_id, "round_no": round_no, "clean": clean}


def withdraw(db, sub_id: int, student_id: str, ip: str = "") -> None:
    with db.tx() as conn:
        row = conn.execute("SELECT * FROM census_submission WHERE id=?",
                           (sub_id,)).fetchone()
        if not row or row["student_id"] != student_id:
            raise ValidationError("提交记录不存在")
        if row["status"] not in ("pending", "rejected"):
            raise ValidationError("该提交已审核，不能撤回")
        conn.execute("UPDATE census_submission SET status='withdrawn' WHERE id=?",
                     (sub_id,))
        accounts.audit(conn, student_id, "census.withdraw", f"sub:{sub_id}", "", ip)


def get_submission(db, sub_id: int):
    with db.connect() as conn:
        return conn.execute("SELECT * FROM census_submission WHERE id=?",
                            (sub_id,)).fetchone()


def pending_submissions(db, actor, limit: int = 300):
    if not accounts.has_permission(actor, "census.review"):
        return []
    with db.connect() as conn:
        return conn.execute(
            "SELECT * FROM census_submission WHERE status='pending'"
            " ORDER BY id ASC LIMIT ?", (limit,)).fetchall()


def _send_result_mail(row, payload: dict, *, approved: bool,
                      reason: str = "") -> None:
    """发送账号审批结果邮件。发信失败只记日志，不影响已完成的审批。"""
    try:
        mailer.send_account_result(
            row["email"], payload.get("name") or "",
            approved=approved, reason=reason)
    except Exception as exc:  # noqa: BLE001
        print("CENSUS NOTICE FAIL", repr(exc), flush=True)


def count_submissions(db, round_no: int) -> dict:
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT status, COUNT(*) AS n FROM census_submission WHERE round_no=?"
            " GROUP BY status", (round_no,)).fetchall()
    return {r["status"]: r["n"] for r in rows}


# ---------------------------------------------------------------- 审核

def review(db, sub_id: int, actor, action: str, *, edits: dict | None = None,
           note: str = "", ip: str = "") -> dict | None:
    """action: approve | reject。返回创建的账号 id（approve 时）。"""
    row = get_submission(db, sub_id)
    if not row:
        raise ValidationError("提交记录不存在")
    if row["status"] != "pending":
        raise ValidationError("该提交已处理")

    payload = json.loads(row["payload"])
    if not accounts.can_review_census(actor, payload.get("dept_code", "")):
        raise ValidationError("没有权限审核该部门的提交")

    if action == "reject":
        reason = (note or "").strip()
        if not reason:
            raise ValidationError("请填写不通过的原因")
        with db.tx() as conn:
            conn.execute(
                "UPDATE census_submission SET status='rejected', reviewed_at=?,"
                " reviewed_by=?, review_note=? WHERE id=?",
                (_now(), accounts.actor_tag(actor), reason, sub_id))
            accounts.audit(conn, accounts.actor_tag(actor), "census.reject", f"sub:{sub_id}",
                           reason, ip)
        _send_result_mail(row, payload, approved=False, reason=reason)
        return None

    if action != "approve":
        raise ValidationError("未知操作")

    # 审核人可在通过前修正部门/任职/组别
    if edits:
        merged = {**payload}
        for key in ("dept_full", "position", "group_name"):
            if key in edits and (edits[key] or "").strip():
                merged[key] = edits[key].strip()
        if merged.get("dept_full") != payload.get("dept_full"):
            dept = next((d for d in config.DEPARTMENTS
                         if d["full"] == merged["dept_full"]), None)
            if not dept:
                raise ValidationError("部门不合法")
            merged["dept_code"] = dept["code"]
            merged["dept_short"] = dept["short"]
        payload = merged

    account_id = _upsert_account(db, payload, actor, ip)
    with db.tx() as conn:
        conn.execute(
            "UPDATE census_submission SET status='approved', reviewed_at=?,"
            " reviewed_by=?, review_note=?, account_id=?, payload=? WHERE id=?",
            (_now(), accounts.actor_tag(actor), (note or "").strip(), account_id,
             json.dumps(payload, ensure_ascii=False), sub_id))
        accounts.audit(conn, accounts.actor_tag(actor), "census.approve", f"sub:{sub_id}",
                       f"account={account_id}", ip)
    _send_result_mail(row, payload, approved=True)
    return account_id


def _upsert_account(db, payload: dict, actor, ip: str) -> int:
    """按学号/邮箱匹配已有账号：有则更新，没有则建号。"""
    email = accounts.email_for_student(payload["student_id"])
    role = (config.ROLE_HEAD if payload["position"] == config.POSITION_EXECUTIVE
            else config.ROLE_MEMBER)

    with db.connect() as conn:
        existing = (accounts.find_by_student_id(conn, payload["student_id"])
                    or accounts.find_by_email(conn, email))

    fields = {
        "display_name": payload["name"],
        "gender": payload["gender"],
        "grade": payload["grade"],
        "college": payload["college"],
        "major": payload["major"],
        "politics": payload["politics"],
        "dept_code": payload["dept_code"],
        "dept_full": payload["dept_full"],
        "dept_short": payload["dept_short"],
        "position": payload["position"],
        "group_name": payload["group_name"],
        "phone": payload["phone"],
        "birthday": payload["birthday"],
    }

    if existing:
        # 不降级 presidium/root
        if existing["role"] not in (config.ROLE_PRESIDIUM, config.ROLE_ROOT):
            fields["role"] = role
        accounts.update_profile(db, existing["id"], **fields)
        return existing["id"]

    aid = accounts.create_account(
        db, email=email, display_name=payload["name"],
        student_id=payload["student_id"], role=role,
        **{k: v for k, v in fields.items() if k != "display_name"})
    accounts.audit_db(db, accounts.actor_tag(actor), "account.create", f"account:{aid}",
                      f"census round", ip)
    return aid


def needs_census(account, round_no: int) -> bool:
    """该账号本轮是否还没交问卷（用于登录提示，不阻断）。"""
    if not account or round_no <= 0:
        return False
    return int(account["census_round"] or 0) < round_no


def mark_census_done(db, account_id: int, round_no: int) -> None:
    accounts.update_profile(db, account_id, census_round=round_no)


def _account_payload(acc) -> dict:
    return {
        "name": acc["display_name"], "student_id": acc["student_id"],
        "gender": acc["gender"], "grade": acc["grade"],
        "college": acc["college"], "major": acc["major"],
        "politics": acc["politics"], "birthday": acc["birthday"],
        "dept_full": acc["dept_full"], "dept_code": acc["dept_code"],
        "dept_short": acc["dept_short"], "position": acc["position"],
        "group_name": acc["group_name"], "phone": acc["phone"],
    }


def approved_people(db) -> list[dict]:
    """所有通过过人事清查的人 + 未走清查的主席团账号（不含 admin）。

    按学号去重，取最近一次通过记录；账号已停用的显示为「离任」。
    """
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT s.* FROM census_submission s"
            " JOIN (SELECT student_id, MAX(id) AS mx FROM census_submission"
            "       WHERE status='approved' GROUP BY student_id) t ON s.id = t.mx"
            " ORDER BY s.reviewed_at DESC, s.id DESC").fetchall()
        out = []
        seen = set()
        for r in rows:
            try:
                payload = json.loads(r["payload"])
            except Exception:  # noqa: BLE001
                payload = {}
            acc = conn.execute(
                "SELECT * FROM admin WHERE student_id=?", (r["student_id"],)).fetchone()
            if acc and (acc["role"] == config.ROLE_ROOT or acc["username"] == "admin"):
                continue
            seen.add(r["student_id"])
            out.append({
                "payload": payload,
                "student_id": r["student_id"],
                "email": r["email"],
                "reviewed_at": r["reviewed_at"] or "",
                "round_no": r["round_no"],
                "account_id": acc["id"] if acc else None,
                "role": acc["role"] if acc else "",
                "active": bool(acc["active"]) if acc else None,
            })

        # 超级管理员可能是命令行直接建的，没有问卷记录，也要出现在名单里
        extra = conn.execute(
            "SELECT * FROM admin WHERE role=? AND active=1"
            " AND (username IS NULL OR username<>'admin')", (config.ROLE_PRESIDIUM,)
        ).fetchall()
        for acc in extra:
            if acc["student_id"] in seen:
                continue
            out.append({
                "payload": _account_payload(acc),
                "student_id": acc["student_id"],
                "email": acc["email"] or "",
                "reviewed_at": acc["last_login_at"] or "",
                "round_no": 0,
                "account_id": acc["id"],
                "role": acc["role"],
                "active": True,
            })
        return out


POSITION_RANK = {"主席团成员": -1, "部门负责人（执委）": 0, "组长": 1,
                 "副组长": 2, "志愿者": 3}
DEPT_ORDER = ["综合", "学习", "外联", "宣传", "权益", "活动"]


def _dept_short(payload: dict) -> str:
    short = payload.get("dept_short") or ""
    if short:
        return short
    for d in config.DEPARTMENTS:
        if d["full"] == payload.get("dept_full"):
            return d["short"]
    return ""


def export_rows(db) -> list[dict]:
    """在会人员，按 部门 → 任职 → 学号 排序。"""
    rows = [x for x in approved_people(db) if x["active"]]
    order = {name: i for i, name in enumerate(DEPT_ORDER)}

    def key(item):
        payload = item["payload"]
        if payload.get("position") == config.POSITION_PRESIDIUM:
            return (-1, -1, item["student_id"])
        return (order.get(_dept_short(payload), 99),
                POSITION_RANK.get(payload.get("position", ""), 9),
                item["student_id"])

    return sorted(rows, key=key)


def latest_approved(db, student_id: str):
    with db.connect() as conn:
        return conn.execute(
            "SELECT * FROM census_submission WHERE student_id=? AND status='approved'"
            " ORDER BY id DESC LIMIT 1", (student_id,)).fetchone()


def person_payload(db, account) -> dict:
    """优先用最近一次通过的问卷，其次用账号资料拼一份。"""
    row = latest_approved(db, account["student_id"])
    if row:
        try:
            return json.loads(row["payload"])
        except Exception:  # noqa: BLE001
            pass
    return {
        "name": account["display_name"], "student_id": account["student_id"],
        "gender": account["gender"], "grade": account["grade"],
        "college": account["college"], "major": account["major"],
        "politics": account["politics"], "birthday": account["birthday"],
        "dept_full": account["dept_full"], "dept_code": account["dept_code"],
        "dept_short": account["dept_short"], "position": account["position"],
        "group_name": account["group_name"], "phone": account["phone"],
    }


def update_person(db, account, payload: dict, actor, ip: str = "") -> dict:
    """超级管理员修改人员信息：同步账号资料与最近一次通过的问卷。"""
    status_value = payload.pop("status", "")
    merged = {**person_payload(db, account), **payload}
    merged["student_id"] = account["student_id"]
    clean = validate_questionnaire(merged, allow_presidium=True)

    extra = {}
    if clean["position"] == config.POSITION_PRESIDIUM \
            and account["role"] in (config.ROLE_MEMBER, config.ROLE_HEAD):
        extra["role"] = config.ROLE_PRESIDIUM

    accounts.update_profile(
        db, account["id"],
        display_name=clean["name"], gender=clean["gender"], grade=clean["grade"],
        college=clean["college"], major=clean["major"], politics=clean["politics"],
        birthday=clean["birthday"], dept_code=clean["dept_code"],
        dept_full=clean["dept_full"], dept_short=clean["dept_short"],
        position=clean["position"], group_name=clean["group_name"],
        phone=clean["phone"], **extra)

    if status_value in ("在会", "离任"):
        accounts.update_profile(db, account["id"],
                                active=1 if status_value == "在会" else 0)

    row = latest_approved(db, account["student_id"])
    if row:
        with db.tx() as conn:
            conn.execute("UPDATE census_submission SET payload=? WHERE id=?",
                         (json.dumps(clean, ensure_ascii=False), row["id"]))
    accounts.audit_db(db, accounts.actor_tag(actor), "census.people.update",
                      f"account:{account['id']}", "", ip)
    return clean
