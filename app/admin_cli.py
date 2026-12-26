"""管理员账号命令行工具。

用法：
  python3 -m app.admin_cli add <用户名> [--name 显示名] [--email 邮箱]
  python3 -m app.admin_cli list
  python3 -m app.admin_cli passwd <用户名>
  python3 -m app.admin_cli email <用户名> <邮箱>
  python3 -m app.admin_cli totp on|off <用户名>

注意：totp 子命令只负责写入/清除 admin.totp_secret，
当前登录流程（web_v2 的账号登录）只校验口令 + 邮箱验证码，
并未调用 verify_totp，所以 TOTP 目前不起第二因素作用。
"""

from __future__ import annotations

import argparse
import getpass
import os
from pathlib import Path

from .accounts import ensure_admin_account, fix_admin_identity
from .auth import hash_password
from .db import DB

DATA = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
INITIAL_PASSWORD = os.environ.get("ADMIN_INITIAL_PASSWORD", "ChangeMe2026!")


def main() -> int:
    ap = argparse.ArgumentParser()
    sub = ap.add_subparsers(dest="cmd", required=True)
    add = sub.add_parser("add")
    add.add_argument("username")
    add.add_argument("--name", default="")
    add.add_argument("--email", default="", help="管理员邮箱，用于登录验证码")
    add.add_argument("--no-totp", action="store_true",
                     help="不启用动态验证码，只凭口令登录")
    add.add_argument("--role", default="member",
                     choices=["member", "head", "presidium", "root"],
                     help="账号角色（主席团成员只能通过这里分配）")
    sub.add_parser("bootstrap", help="创建/重置系统管理员 admin（用户名登录，不绑邮箱）")
    fix = sub.add_parser("fix-admin", help="解绑 admin 与真实邮箱，把账号还给本人")
    fix.add_argument("--email", default="9000019@example.edu.cn")
    fix.add_argument("--name", default="")
    sub.add_parser("list")
    pw = sub.add_parser("passwd")
    pw.add_argument("username")
    totp = sub.add_parser("totp", help="on=重新生成密钥，off=关闭动态码")
    totp.add_argument("mode", choices=["on", "off"])
    totp.add_argument("username")
    mail = sub.add_parser("email", help="设置或修改管理员登录邮箱")
    mail.add_argument("username")
    mail.add_argument("email")
    un = sub.add_parser("unarchive", help="撤销活动归档（仅系统管理员，服务器上执行）")
    un.add_argument("code", help="11 位活动编号，如 20261105001")
    un.add_argument("--reason", required=True, help="撤销原因（会写入审计日志）")
    un.add_argument("--by", default="", help="操作人邮箱（默认取 root 账号）")
    args = ap.parse_args()

    db = DB(DATA / "app.db")

    if args.cmd == "bootstrap":
        aid = ensure_admin_account(db)
        print("系统管理员已就绪：")
        print(f"  登录名：admin（在邮箱一栏直接输入 admin）")
        print(f"  初始口令：{INITIAL_PASSWORD}")
        print("  首次登录须修改口令；不绑定邮箱，不发验证码")
        print(f"  账号 id={aid}")
        return 0

    if args.cmd == "fix-admin":
        out = fix_admin_identity(db, args.email, args.name)
        print("已解绑 admin 与真实身份：")
        print(f"  admin 账号 id={out['admin_id']}（不绑邮箱/学号）")
        print(f"  真实账号 id={out['person_id']}，邮箱 {args.email}"
              f"{'（新建）' if out['created'] else '（已存在）'}")
        return 0

    if args.cmd == "add":
        display = args.name or args.username
        email = (args.email or "").strip()
        if "@" not in email:
            print("必须用 --email 指定登录邮箱（登录时需要接收验证码）")
            return 1
        role = args.role
        dept_code = dept_full = dept_short = ""
        if role == "presidium":
            from . import config as cfg
            pres = next(d for d in cfg.DEPARTMENTS if d["code"] == "office")
            dept_code, dept_full, dept_short = pres["code"], pres["full"], pres["short"]
        with db.tx() as conn:
            conn.execute(
                "INSERT INTO admin(username, password_hash, display_name, email,"
                " must_change, role, dept_code, dept_full, dept_short, position)"
                " VALUES(?,?,?,?,1,?,?,?,?,?)",
                (args.username, hash_password(INITIAL_PASSWORD), display, email,
                 role, dept_code, dept_full, dept_short,
                 "部门负责人（执委）" if role == "presidium" else ""))
        print(f"\n账号已创建：{args.username}（{display}）")
        print(f"登录邮箱：{email}")
        print(f"角色：{role}")
        print(f"初始口令：{INITIAL_PASSWORD}")
        print("首次登录：口令 → 邮箱验证码 → 强制修改口令。")
        return 0

    if args.cmd == "list":
        with db.connect() as conn:
            rows = conn.execute(
                "SELECT username, display_name, active, last_login_at FROM admin").fetchall()
        for r in rows:
            print(f"{r['username']:12s} {r['display_name'] or '':8s} "
                  f"active={r['active']} last={r['last_login_at'] or '-'}")
        return 0

    if args.cmd == "passwd":
        password = getpass.getpass("新口令：")
        if len(password) < 12:
            print("口令太短")
            return 1
        with db.tx() as conn:
            cur = conn.execute("UPDATE admin SET password_hash=? WHERE username=?",
                               (hash_password(password), args.username))
        print("已更新" if cur.rowcount else "用户不存在")
        return 0

    if args.cmd == "email":
        email = args.email.strip()
        if "@" not in email:
            print("邮箱格式不对")
            return 1
        with db.tx() as conn:
            cur = conn.execute("UPDATE admin SET email=? WHERE username=?",
                               (email, args.username))
        print(f"已设置 {args.username} 的登录邮箱为 {email}" if cur.rowcount else "用户不存在")
        return 0

    if args.cmd == "totp":
        if args.mode == "off":
            with db.tx() as conn:
                cur = conn.execute("UPDATE admin SET totp_secret=NULL WHERE username=?",
                                   (args.username,))
            print("已关闭动态验证码" if cur.rowcount else "用户不存在")
            return 0
        secret = new_totp_secret()
        with db.tx() as conn:
            cur = conn.execute("UPDATE admin SET totp_secret=? WHERE username=?",
                               (secret, args.username))
        if not cur.rowcount:
            print("用户不存在")
            return 1
        print("新的动态验证码密钥（旧的立即失效）：")
        print("  " + secret)
        print("  " + otpauth_uri(args.username, secret))
        return 0

    if args.cmd == "unarchive":
        from . import config, expenses
        from .service import ValidationError

        activity = expenses.get_activity_by_code(db, args.code.strip())
        if not activity:
            print(f"找不到活动 {args.code}")
            return 1
        actor_email = (args.by or "").strip()
        if not actor_email:
            with db.connect() as conn:
                root = conn.execute(
                    "SELECT email FROM admin WHERE role=? AND active=1 ORDER BY id LIMIT 1",
                    (config.ROLE_ROOT,)).fetchone()
            actor_email = root["email"] if root else "cli@local"
        actor = {"id": 0, "email": actor_email, "display_name": "CLI",
                 "student_id": "", "role": config.ROLE_ROOT, "dept_code": ""}
        try:
            expenses.unarchive(db, actor, activity["id"], args.reason)
        except ValidationError as exc:
            print(f"失败：{exc}")
            return 1
        print(f"已撤销归档：{activity['code']} {activity['name']}")
        print(f"操作人：{actor_email}  原因：{args.reason}")
        return 0

    return 1


if __name__ == "__main__":
    raise SystemExit(main())
