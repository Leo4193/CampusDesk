"""造一套本地/测试用的演示数据：4 个账号 + 1 轮清查 + 1 个报销活动。

用途：新库是空的，而账号只能通过「人事清查审核」或命令行创建，
      手工点一遍要先用验证码设密码、再改角色，很麻烦。这个脚本一次搞定。

用法：
    python tools/seed_demo.py                 # 写入 ./data（本地开发库）
    python tools/seed_demo.py --data-dir X    # 指定数据目录

注意：
    **只用于本地/测试环境**。脚本会把口令设成固定值且跳过首次改密，
    千万不要对生产库执行（生产库在服务器 /opt/campusdesk/data）。
"""

from __future__ import annotations

import argparse
import os
import sys
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))


from app import accounts, census, config, expenses  # noqa: E402
from app.db import DB  # noqa: E402

DEMO_ACCOUNTS = [
    {
        "email": "9000019@example.edu.cn", "name": "陈主席", "role": config.ROLE_PRESIDIUM,
        "dept": "office", "position": "部门负责人（执委）", "group": "",
        "password": "ChairPass123!",
    },
    {
        "email": "9000002@example.edu.cn", "name": "李负责人", "role": config.ROLE_HEAD,
        "dept": "office", "position": "部门负责人（执委）", "group": "",
        "password": "HeadPass1234!",
    },
    {
        "email": "9000003@example.edu.cn", "name": "王负责人", "role": config.ROLE_HEAD,
        "dept": "study", "position": "部门负责人（执委）", "group": "",
        "password": "Head2Pass1234!",
    },
    {
        "email": "9000001@example.edu.cn", "name": "张三", "role": config.ROLE_MEMBER,
        "dept": "office", "position": "组长", "group": "文案组",
        "password": "MemberPass123!",
    },
]


def ensure_plan_doc(path: Path) -> None:
    """策划案只收 Word；这里塞一个最小的 .doc 占位文件即可（系统不解析内容）。"""
    if path.exists():
        return
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"CDSK demo plan" + b"\x00" * 512)


def seed(data: Path) -> int:
    """在 data 目录里造演示数据（幂等）。返回 0 表示成功。"""
    data = Path(data).resolve()
    data.mkdir(parents=True, exist_ok=True)
    if str(data).startswith("/opt/campusdesk"):
        print("拒绝执行：这看起来是生产目录 /opt/campusdesk/data", file=sys.stderr)
        return 2

    db = DB(data / "app.db")
    print(f"数据目录：{data}")

    # 1) 一轮清查（账号归属的轮次）
    round_no = census.current_round(db)
    if round_no == 0:
        round_no = census.start_round(db, "seed@local")
        print(f"已发起第 {round_no} 轮人事清查")
    else:
        print(f"沿用已有清查轮次：第 {round_no} 轮")

    # 2) 账号
    created = []
    for spec in DEMO_ACCOUNTS:
        with db.connect() as conn:
            existing = accounts.find_by_email(conn, spec["email"])
        if existing:
            accounts.set_role(db, existing["id"], spec["role"])
            accounts.set_password(db, existing["id"], spec["password"])
            accounts.mark_email_verified(db, existing["id"], round_no)
            accounts.update_profile(db, existing["id"], census_round=round_no)
            created.append((spec, "已存在，已重置口令/角色"))
            continue
        dept = config.DEPARTMENT_BY_CODE[spec["dept"]]
        aid = accounts.create_account(
            db, email=spec["email"], display_name=spec["name"], role=spec["role"],
            password=spec["password"],
            dept_code=dept["code"], dept_full=dept["full"], dept_short=dept["short"],
            position=spec["position"], group_name=spec["group"],
            gender="男", grade="2024级", college=config.COLLEGES[0],
            major="演示专业", politics="共青团员", phone="13800138000",
            birthday="2006-01-01", card_no="6228480402564890018")
        accounts.set_password(db, aid, spec["password"])
        accounts.mark_email_verified(db, aid, round_no)
        accounts.update_profile(db, aid, census_round=round_no)
        created.append((spec, "已创建"))

    # 2.5) 志愿服务项目库（志愿者证明下拉用）
    from app import projects as project_mod
    with db.connect() as conn:
        has_project = conn.execute(
            "SELECT COUNT(*) AS n FROM service_project").fetchone()["n"]
    if not has_project:
        project_mod.create_project(db, "seed@local", "25秋迎新志愿服务",
                                   "2025 Autumn Orientation Volunteering")
        project_mod.create_project(db, "seed@local", "校园开放日志愿讲解",
                                   "Campus Open Day Volunteer Guide")
        print("已创建 2 个志愿服务项目")

    # 3) 一个报销活动（含策划案）
    plan = data / "seed-plan.doc"
    ensure_plan_doc(plan)
    with db.connect() as conn:
        has_activity = conn.execute("SELECT COUNT(*) AS n FROM activity").fetchone()["n"]
    if not has_activity:
        chair = next((accounts.find_by_email(db.connect(), spec["email"])
                      for spec in DEMO_ACCOUNTS if spec["role"] == config.ROLE_PRESIDIUM))
        actor = {"id": chair["id"], "email": chair["email"],
                 "display_name": chair["display_name"], "student_id": chair["student_id"],
                 "role": chair["role"], "dept_code": chair["dept_code"]}
        out = expenses.create_activity(
            db, actor, name="25秋同期声音乐会", dept_code="office",
            start=date.today().isoformat(), end=date.today().isoformat(),
            plan_path=str(plan), plan_name="策划案.doc")
        print(f"已创建活动：{out['code']} 25秋同期声音乐会")
    else:
        print("已有活动，跳过创建")

    # 4) 输出凭据
    print("\n可用账号（本地测试）：")
    print(f"  {'邮箱':32s} {'角色':10s} {'口令'}")
    for spec, note in created:
        print(f"  {spec['email']:32s} {config.ROLE_LABEL[spec['role']]:10s} {spec['password']}"
              f"   {note}")

    print("\n下一步：")
    print("  1) python tools/local_test.py     # 一键：造数据 + 起服务 + 打开浏览器")
    print("     或 python tools/dev.py         # 只起服务 http://127.0.0.1:8080")
    print("  2) 打开 /login 用上面任一账号登录")
    print("  3) 验证码不会真的发邮件，在 <数据目录>/dev_mail.log 里看")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data-dir", default=os.environ.get("DATA_DIR", str(ROOT / "data")))
    args = ap.parse_args()
    return seed(Path(args.data_dir))


if __name__ == "__main__":
    raise SystemExit(main())
