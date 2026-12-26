"""账号、角色与权限。

设计要点：
- 账号沿用 `admin` 表（历史上只有管理员一个角色），v2 起它是全站账号表；
  `username` 保留兼容，登录标识改为学校邮箱。
- 角色四级：member < head < presidium < root，权限集中在 PERMISSIONS 表里判定，
  页面与接口只调 `has_permission`，不要在各处散写 `role == ...`。
- 卡号属于敏感字段：完整值只有本人与 presidium/root 可见。
"""

from __future__ import annotations

import hashlib
import re
import sqlite3
from datetime import datetime, timedelta

from . import config
from .auth import hash_password, verify_password

# ---------------------------------------------------------------- 邮箱 / 学号

EMAIL_RE = re.compile(r"^([0-9]{7})@example\.edu\.cn$", re.IGNORECASE)


def normalize_email(raw: str) -> str:
    return (raw or "").strip().lower()


def is_school_email(email: str) -> bool:
    return bool(EMAIL_RE.match(normalize_email(email)))


def student_id_from_email(email: str) -> str | None:
    m = EMAIL_RE.match(normalize_email(email))
    return m.group(1) if m else None


def email_for_student(student_id: str) -> str:
    return f"{student_id.strip()}@example.edu.cn"


# ---------------------------------------------------------------- 密码策略

_PASSWORD_CLASSES = [
    ("小写字母", re.compile(r"[a-z]")),
    ("大写字母", re.compile(r"[A-Z]")),
    ("数字", re.compile(r"[0-9]")),
    ("特殊符号", re.compile(r"[^A-Za-z0-9]")),
]


def password_issues(pw: str) -> list[str]:
    """返回不满足项的中文说明；空列表表示通过。"""
    pw = pw or ""
    issues: list[str] = []
    if len(pw) < config.PASSWORD_MIN_LEN:
        issues.append(f"至少 {config.PASSWORD_MIN_LEN} 位")
    hit = sum(1 for _, rx in _PASSWORD_CLASSES if rx.search(pw))
    if hit < config.PASSWORD_MIN_CLASSES:
        issues.append(
            f"大写字母、小写字母、数字、特殊符号至少包含 {config.PASSWORD_MIN_CLASSES} 类"
        )
    if pw and re.fullmatch(r"(.)\1+", pw):
        issues.append("不能是同一个字符重复")
    return issues


def password_is_strong(pw: str) -> bool:
    return not password_issues(pw)


def password_expired(row: sqlite3.Row | dict, now: datetime | None = None) -> bool:
    """满 60 天（或从未记录过修改时间）需要换密码；root 账号不受限制。"""
    role = row["role"] if isinstance(row, sqlite3.Row) else row.get("role")
    if role == config.ROLE_ROOT:
        return False
    now = now or datetime.now()
    changed = (row["password_changed_at"] if "password_changed_at" in row.keys()
               else None) if isinstance(row, sqlite3.Row) else row.get("password_changed_at")
    if not changed:
        return True
    try:
        at = datetime.fromisoformat(changed)
    except ValueError:
        return True
    return at + timedelta(days=config.PASSWORD_MAX_AGE_DAYS) <= now


# ---------------------------------------------------------------- 权限

PERMISSIONS: dict[str, set[str]] = {
    # 证明
    "cert.approve": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    # 人事清查
    "census.start": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "census.close": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    # v3.35：收回管理员的人事清查审批权，仅超级管理员（主席团 / root）可审批
    "census.review": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "census.people": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    # 账号
    "member.list": {config.ROLE_HEAD, config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "member.role.head": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "member.role.presidium": {config.ROLE_ROOT},
    "member.deactivate": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "account.email.change": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "profile.sensitive.direct": {config.ROLE_ROOT},
    "profile.sensitive.review": {config.ROLE_HEAD, config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    # 报销
    "expense.activity.create": {config.ROLE_HEAD, config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "expense.activity.edit": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "expense.create": {config.ROLE_MEMBER, config.ROLE_HEAD,
                       config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "expense.view.all": {config.ROLE_HEAD, config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "expense.edit.any": {config.ROLE_HEAD, config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "expense.approve.dept": {config.ROLE_HEAD, config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "expense.approve.chair": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "expense.reorder": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "expense.export": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "expense.archive": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "expense.unarchive": {config.ROLE_ROOT},
    # 部门例会纪要：超级管理员发布工作，部门管理员上传本部门纪要
    "minutes.publish": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "minutes.upload": {config.ROLE_HEAD},
    # 部门云盘：所有人可看/传自己部门；删除只有部门负责人与主席团/root
    "drive.view": {config.ROLE_MEMBER, config.ROLE_HEAD,
                   config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "drive.delete": {config.ROLE_HEAD, config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    # 工作日历：主席团设置学期开学日；全体可看/建工作；删除限负责人以上
    "calendar.term": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    # 新建工作：部门负责人及以上
    "calendar.work.create": {config.ROLE_HEAD, config.ROLE_PRESIDIUM,
                             config.ROLE_ROOT},
    # 删除工作：仅主席团 / root（内容要能跨届传承，普通成员不能删）
    "calendar.work.delete": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    "calendar.work.manage": {config.ROLE_HEAD, config.ROLE_PRESIDIUM,
                             config.ROLE_ROOT},
    "calendar.notice": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
    # 主页工作日历自选展示（主席团 / root）
    "calendar.pin": {config.ROLE_PRESIDIUM, config.ROLE_ROOT},
}


def role_of(account: sqlite3.Row | dict | None) -> str:
    if not account:
        return config.ROLE_MEMBER
    return account["role"] if account["role"] in config.ROLE_RANK else config.ROLE_MEMBER


def has_permission(account: sqlite3.Row | dict | None, action: str) -> bool:
    allowed = PERMISSIONS.get(action)
    if allowed is None:
        raise KeyError(f"未定义的权限：{action}")
    if not account:
        return False
    return role_of(account) in allowed


def is_presidium_or_above(account: sqlite3.Row | dict | None) -> bool:
    return config.ROLE_RANK[role_of(account)] >= config.ROLE_RANK[config.ROLE_PRESIDIUM]


def can_review_census(actor: sqlite3.Row | dict, target_dept_code: str = "") -> bool:
    """人事清查审批仅超级管理员（主席团 / root）可操作。

    v3.35 起收回部门负责人（管理员）的人事清查审批权限；保留
    ``target_dept_code`` 参数只为兼容旧调用，不再用于部门范围判断。
    """
    return has_permission(actor, "census.review")


def can_approve_expense(actor: sqlite3.Row | dict, stage: str,
                        dept_code: str | None) -> bool:
    """stage: dept | chair。部门级默认限本部门，主席团/root 可越过。"""
    role = role_of(actor)
    if stage == "chair":
        return role in (config.ROLE_PRESIDIUM, config.ROLE_ROOT)
    if role in (config.ROLE_PRESIDIUM, config.ROLE_ROOT):
        return True
    if role == config.ROLE_HEAD:
        return dept_code is None or actor["dept_code"] == dept_code
    return False


# ---------------------------------------------------------------- 敏感字段

def mask_card(card_no: str | None) -> str:
    """脱敏展示：只留末 4 位。"""
    digits = re.sub(r"\D", "", card_no or "")
    if not digits:
        return ""
    if len(digits) <= 4:
        return "*" * len(digits)
    return "**** **** **** " + digits[-4:]


def can_view_card(actor: sqlite3.Row | dict | None, target_id: int | None) -> bool:
    """完整卡号只有本人与 presidium/root 可见。"""
    if not actor:
        return False
    if target_id is not None and actor["id"] == target_id:
        return True
    return is_presidium_or_above(actor)


def visible_card(actor, target) -> str:
    if not target["card_no"]:
        return ""
    return target["card_no"] if can_view_card(actor, target["id"]) else mask_card(target["card_no"])


# ---------------------------------------------------------------- 账号读写

def _row(conn: sqlite3.Connection, sql: str, args: tuple) -> sqlite3.Row | None:
    return conn.execute(sql, args).fetchone()


def find_by_email(conn: sqlite3.Connection, email: str) -> sqlite3.Row | None:
    return _row(conn, "SELECT * FROM admin WHERE lower(email)=?", (normalize_email(email),))


def find_by_student_id(conn: sqlite3.Connection, student_id: str) -> sqlite3.Row | None:
    return _row(conn, "SELECT * FROM admin WHERE student_id=?", (student_id.strip(),))


def find_by_id(conn: sqlite3.Connection, account_id: int) -> sqlite3.Row | None:
    return _row(conn, "SELECT * FROM admin WHERE id=?", (account_id,))


def create_account(
    db,
    *,
    email: str,
    display_name: str,
    student_id: str | None = None,
    role: str = config.ROLE_MEMBER,
    password: str | None = None,
    **profile,
) -> int:
    """创建账号。password 为空时用 ADMIN_INITIAL_PASSWORD 并强制改密。"""
    import os

    email = normalize_email(email)
    sid = student_id or student_id_from_email(email)
    if not sid:
        raise ValueError("邮箱必须是 7 位学号 + @example.edu.cn")
    if not is_school_email(email):
        raise ValueError("只接受 @example.edu.cn 邮箱")
    if role not in config.ROLE_RANK:
        raise ValueError("未知角色")

    initial = password or os.environ.get("ADMIN_INITIAL_PASSWORD", "ChangeMe2026!")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    cols = {
        "username": sid,
        "email": email,
        "student_id": sid,
        "display_name": display_name,
        "password_hash": hash_password(initial),
        "role": role,
        "must_change": 1,
        "password_changed_at": now,
        "created_at": now,
        "active": 1,
    }
    cols.update({k: v for k, v in profile.items() if v is not None})
    names = ", ".join(cols)
    marks = ", ".join("?" * len(cols))
    with db.tx() as conn:
        cur = conn.execute(f"INSERT INTO admin({names}) VALUES({marks})", tuple(cols.values()))
        return int(cur.lastrowid)


def set_password(db, account_id: int, new_password: str) -> None:
    issues = password_issues(new_password)
    if issues:
        raise ValueError("；".join(issues))
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db.tx() as conn:
        conn.execute(
            "UPDATE admin SET password_hash=?, must_change=0, password_changed_at=?"
            " WHERE id=?", (hash_password(new_password), now, account_id))


def authenticate(db, email: str, password: str) -> tuple[sqlite3.Row | None, str]:
    """返回 (账号行, 错误说明)；成功时错误说明为空。"""
    with db.connect() as conn:
        row = find_by_email(conn, email)
    if not row or not row["active"]:
        return None, "邮箱或密码不正确"
    if not verify_password(password, row["password_hash"]):
        return None, "邮箱或密码不正确"
    return row, ""


def authenticate_admin(db, password: str):
    """按用户名 admin 登录最高权限账号（不依赖邮箱）。"""
    with db.connect() as conn:
        row = conn.execute(
            "SELECT * FROM admin WHERE username='admin' AND active=1"
        ).fetchone()
    if not row or row["role"] != config.ROLE_ROOT:
        return None, "admin 账号未初始化，请在服务器执行 python -m app.admin_cli bootstrap"
    if not verify_password(password, row["password_hash"]):
        return None, "账号或密码不正确"
    return row, ""


def ensure_admin_account(db, password: str | None = None) -> int:
    """创建/重置系统管理员 admin（用户名登录，不绑邮箱）。"""
    import os

    initial = password or os.environ.get("ADMIN_INITIAL_PASSWORD", "ChangeMe2026!")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db.connect() as conn:
        row = conn.execute("SELECT * FROM admin WHERE username='admin'").fetchone()
    if row:
        with db.tx() as conn:
            conn.execute(
                "UPDATE admin SET role=?, email=NULL, student_id=NULL,"
                " display_name='系统最高管理员', password_hash=?, must_change=0,"
                " active=1, password_changed_at=? WHERE id=?",
                (config.ROLE_ROOT, hash_password(initial), now, row["id"]))
        return int(row["id"])
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO admin(username, email, student_id, display_name, role,"
            " password_hash, must_change, active, created_at, password_changed_at)"
            " VALUES('admin', NULL, NULL, '系统最高管理员', ?, ?, 0, 1, ?, ?)",
            (config.ROLE_ROOT, hash_password(initial), now, now))
        return int(cur.lastrowid)


def actor_tag(actor) -> str:
    """写库/审计用的操作者标识。

    系统管理员 admin 不绑邮箱（`email` 为 NULL），但 `created_by`、
    `reviewed_by` 等列都是 NOT NULL，直接写 None 会抛 IntegrityError。
    统一用「邮箱优先、否则 account:<id>」的标识，避免空值。
    """
    if not actor:
        return ""
    email = actor["email"] if "email" in actor.keys() else None
    if email:
        return email
    return f"account:{actor['id']}"


def ghost_ids(db) -> set[int]:
    """幽灵账号（admin / root）：拥有全部功能，但不出现在任何统计表里。"""
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT id FROM admin WHERE role=? OR username='admin'",
            (config.ROLE_ROOT,)).fetchall()
    return {int(r["id"]) for r in rows}


def touch_login(db, account_id: int) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db.tx() as conn:
        conn.execute("UPDATE admin SET last_login_at=? WHERE id=?", (now, account_id))


def mark_email_verified(db, account_id: int, round_no: int) -> None:
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db.tx() as conn:
        conn.execute(
            "UPDATE admin SET email_verified_at=?, verified_round=? WHERE id=?",
            (now, round_no, account_id))


def set_role(db, account_id: int, role: str) -> None:
    if role not in config.ROLE_RANK:
        raise ValueError("未知角色")
    with db.tx() as conn:
        conn.execute("UPDATE admin SET role=? WHERE id=?", (role, account_id))


def deactivate(db, account_id: int) -> None:
    with db.tx() as conn:
        conn.execute("UPDATE admin SET active=0 WHERE id=?", (account_id,))


def reset_to_initial_password(db, account_id: int) -> str:
    """把口令重置为初始口令，并要求下次登录修改。返回初始口令。"""
    import os

    initial = os.environ.get("ADMIN_INITIAL_PASSWORD", "ChangeMe2026!")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with db.tx() as conn:
        conn.execute(
            "UPDATE admin SET password_hash=?, must_change=1, password_changed_at=?"
            " WHERE id=?", (hash_password(initial), now, account_id))
    return initial


def update_profile(db, account_id: int, **fields) -> None:
    allowed = {
        "display_name", "gender", "grade", "college", "major", "politics",
        "dept_code", "dept_full", "dept_short", "position", "group_name",
        "phone", "birthday", "card_no", "email", "student_id",
        "verified_round", "census_round", "must_change", "active", "role",
    }
    data = {k: v for k, v in fields.items() if k in allowed}
    if not data:
        return
    sets = ", ".join(f"{k}=?" for k in data)
    with db.tx() as conn:
        conn.execute(f"UPDATE admin SET {sets} WHERE id=?", (*data.values(), account_id))


# ---------------------------------------------------------------- 个人信息变更申请

PROFILE_SENSITIVE = ("dept_full", "position", "group_name")


def create_profile_request(db, account_id: int, fields: dict, reason: str,
                           ip: str = "") -> int:
    """提交部门/任职/组别的变更申请。字段值先原样存，审核时校验。"""
    clean = {k: (v or "").strip() for k, v in fields.items()
             if k in PROFILE_SENSITIVE and (v or "").strip()}
    if not clean:
        raise ValueError("没有需要变更的内容")
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    import json as _json
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO profile_request(account_id, fields, reason, status, created_at)"
            " VALUES(?,?,?,'pending',?)",
            (account_id, _json.dumps(clean, ensure_ascii=False), (reason or "").strip(), now))
        rid = int(cur.lastrowid)
        audit(conn, "", "profile.request", f"request:{rid}",
              _json.dumps(clean, ensure_ascii=False), ip)
    return rid


def list_profile_requests(db, actor, limit: int = 200):
    import json as _json
    with db.connect() as conn:
        rows = conn.execute(
            "SELECT r.*, a.student_id, a.display_name, a.dept_code AS target_dept"
            " FROM profile_request r JOIN admin a ON a.id=r.account_id"
            " WHERE r.status='pending' ORDER BY r.id ASC LIMIT ?", (limit,)).fetchall()
    if is_presidium_or_above(actor):
        return rows
    if role_of(actor) == config.ROLE_HEAD:
        return [r for r in rows if r["target_dept"] == actor["dept_code"]]
    return []


def review_profile_request(db, request_id: int, actor, action: str,
                           note: str = "", ip: str = "") -> int | None:
    """通过则把字段写到账号上；返回被改的账号 id。"""
    import json as _json
    with db.connect() as conn:
        row = conn.execute(
            "SELECT r.*, a.dept_code AS target_dept FROM profile_request r"
            " JOIN admin a ON a.id=r.account_id WHERE r.id=?", (request_id,)).fetchone()
    if not row:
        raise ValueError("申请不存在")
    if row["status"] != "pending":
        raise ValueError("该申请已处理")

    role = role_of(actor)
    if role not in (config.ROLE_HEAD, config.ROLE_PRESIDIUM, config.ROLE_ROOT):
        raise ValueError("没有审批权限")
    if role == config.ROLE_HEAD and row["target_dept"] != actor["dept_code"]:
        raise ValueError("只能审批本部门成员的申请")

    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    if action == "reject":
        reason = (note or "").strip()
        if not reason:
            raise ValueError("请填写不通过的原因")
        with db.tx() as conn:
            conn.execute(
                "UPDATE profile_request SET status='rejected', reviewed_at=?,"
                " reviewed_by=?, review_note=? WHERE id=?",
                (now, actor_tag(actor), reason, request_id))
            audit(conn, actor_tag(actor), "profile.reject", f"request:{request_id}",
                  reason, ip)
        return None

    fields = _json.loads(row["fields"])
    updates = {}
    if "dept_full" in fields:
        dept = next((d for d in config.DEPARTMENTS if d["full"] == fields["dept_full"]), None)
        if not dept:
            raise ValueError("部门不合法")
        updates.update({"dept_full": dept["full"], "dept_code": dept["code"],
                        "dept_short": dept["short"]})
    for key in ("position", "group_name"):
        if key in fields:
            updates[key] = fields[key]
    if updates.get("position") and updates["position"] not in config.POSITIONS:
        raise ValueError("任职不合法")

    with db.tx() as conn:
        sets = ", ".join(f"{k}=?" for k in updates)
        conn.execute(f"UPDATE admin SET {sets} WHERE id=?",
                     (*updates.values(), row["account_id"]))
        conn.execute(
            "UPDATE profile_request SET status='approved', reviewed_at=?,"
            " reviewed_by=?, review_note=? WHERE id=?",
            (now, actor_tag(actor), (note or "").strip(), request_id))
        audit(conn, actor_tag(actor), "profile.approve", f"request:{request_id}",
              _json.dumps(updates, ensure_ascii=False), ip)
    return row["account_id"]


def pending_profile_count(db, actor) -> int:
    try:
        return len(list_profile_requests(db, actor))
    except Exception:  # noqa: BLE001
        return 0


# ---------------------------------------------------------------- 审计

def audit(conn: sqlite3.Connection, actor: str | None, action: str,
          target: str = "", detail: str = "", ip: str = "") -> None:
    conn.execute(
        "INSERT INTO audit_log(actor, action, target, detail, ip, at)"
        " VALUES(?,?,?,?,?,?)",
        (actor or "", action, target, detail, ip,
         datetime.now().strftime("%Y-%m-%d %H:%M:%S")))


def audit_db(db, actor: str | None, action: str, target: str = "",
             detail: str = "", ip: str = "") -> None:
    with db.tx() as conn:
        audit(conn, actor, action, target, detail, ip)


# ---------------------------------------------------------------- 其它

def email_hmac(key: bytes, email: str) -> str:
    """与 v1 一致的邮箱索引（用于查询与去重）。"""
    import hmac as _hmac
    return _hmac.new(key, normalize_email(email).encode(), hashlib.sha256).hexdigest()


def fix_admin_identity(db, email: str, name: str = "") -> dict:
    """把 admin 的身份与真实账号解绑：admin 不绑邮箱/学号，真实邮箱归还给本人。"""
    email = normalize_email(email)
    with db.connect() as conn:
        admin = conn.execute("SELECT * FROM admin WHERE username='admin'").fetchone()
        person = (find_by_email(conn, email)
                  or (find_by_student_id(conn, student_id_from_email(email))))
    out = {"admin_id": None, "person_id": None, "created": False}
    if admin:
        with db.tx() as conn:
            conn.execute(
                "UPDATE admin SET email=NULL, student_id=NULL,"
                " display_name='系统最高管理员', role=?, must_change=0, active=1"
                " WHERE id=?", (config.ROLE_ROOT, admin["id"]))
        out["admin_id"] = admin["id"]
    if person and (not admin or person["id"] != admin["id"]):
        with db.tx() as conn:
            conn.execute(
                "UPDATE admin SET role=?, active=1, email=? WHERE id=?",
                (config.ROLE_PRESIDIUM, email, person["id"]))
        out["person_id"] = person["id"]
    else:
        out["person_id"] = create_account(
            db, email=email, display_name=name or student_id_from_email(email),
            role=config.ROLE_PRESIDIUM)
        out["created"] = True
    return out
