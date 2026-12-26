"""人事清查的 HTTP 端到端测试：发起 → 游客填问卷 → 审核建号。"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
PORT = 18086
KEY_HEX = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"

FORM = {
    "name": "赵六", "student_id": "9000003", "gender": "女", "grade": "2025级",
    "college": "计算机科学与技术学院（软件学院）", "major": "软件工程",
    "politics": "共青团员", "dept_full": "学习发展部",
    "position": "组长", "group_name": "学习组",
    "phone": "13900139000", "birthday": "2007-03-02",
}


class CensusFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = Path(tempfile.mkdtemp(prefix="campusdesk-census-"))
        sys.path.insert(0, str(ROOT))
        from app import config
        from app.accounts import create_account, mark_email_verified, set_password
        from app.db import DB

        cls.db_path = cls.data / "app.db"
        db = DB(cls.db_path)
        cls.chair_id = create_account(db, email="9000019@example.edu.cn",
                                      display_name="主席", role=config.ROLE_PRESIDIUM)
        mark_email_verified(db, cls.chair_id, 99)
        set_password(db, cls.chair_id, "ChairPass123!")

        env = dict(os.environ)
        env.update({"DATA_DIR": str(cls.data), "PORT": str(PORT),
                    "MAIL_MODE": "dev", "APP_KEY": KEY_HEX,
                    "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"})
        cls.proc = subprocess.Popen([sys.executable, "-m", "app.server"],
                                    cwd=str(ROOT), env=env,
                                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        for _ in range(80):
            try:
                if cls.req("GET", "/health")[0] == 200:
                    break
            except OSError:
                time.sleep(0.2)
        else:
            cls.proc.kill()
            raise RuntimeError("server did not start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except Exception:
            cls.proc.kill()

    @classmethod
    def req(cls, method, path, form=None, payload=None, cookies=None):
        conn = HTTPConnection("127.0.0.1", PORT, timeout=25)
        headers = {}
        body = None
        if form is not None:
            body = urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
        elif payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        if cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        jar = {}
        for k, v in resp.getheaders():
            if k.lower() == "set-cookie":
                pair = v.split(";")[0]
                name, val = pair.split("=", 1)
                jar[name] = val
        conn.close()
        return resp.status, raw, jar, resp.getheader("Location")

    def login_chair(self):
        status, raw, jar, loc = self.req("POST", "/api/login", {
            "email": "9000019@example.edu.cn", "password": "ChairPass123!"})
        self.assertEqual(status, 303, raw[:200])
        return {"acc": jar["acc"]}

    def mail_code(self) -> str:
        log = self.data / "dev_mail.log"
        for _ in range(40):
            if log.exists() and log.read_text(encoding="utf-8").strip():
                break
            time.sleep(0.1)
        for line in reversed(log.read_text(encoding="utf-8").strip().splitlines()):
            parts = line.split("\t")
            if len(parts) >= 4 and parts[3] != "notice" and parts[2].isdigit():
                return parts[2]
        raise AssertionError("dev_mail.log 中没有验证码")

    def test_full_census_flow(self):
        chair = self.login_chair()

        # 发起清查
        status, raw, _, loc = self.req("POST", "/api/census/start", form={},
                                       cookies=chair)
        self.assertEqual(status, 303, raw[:200])
        self.assertEqual(loc, "/census/admin")

        # 游客验证邮箱
        email = "9000003@example.edu.cn"
        status, raw, _, _ = self.req("POST", "/api/code", payload={"email": email})
        self.assertEqual(status, 200, raw[:200])
        code = self.mail_code()
        status, raw, jar, _ = self.req("POST", "/api/verify",
                                       payload={"email": email, "code": code})
        self.assertEqual(status, 200, raw[:200])

        # 未验证时不能提交
        status, raw, _, _ = self.req("POST", "/api/census/submit", payload=FORM)
        self.assertEqual(status, 401)

        # 提交问卷
        status, raw, _, _ = self.req("POST", "/api/census/submit",
                                     payload={**FORM, "email": email}, cookies=jar)
        self.assertEqual(status, 200, raw[:300])
        sub_id = json.loads(raw)["id"]

        # 管理页能看到
        status, raw, _, _ = self.req("GET", "/census/admin", cookies=chair)
        self.assertEqual(status, 200)
        self.assertIn("赵六", raw.decode())

        # 通过 → 建号
        status, raw, _, _ = self.req("POST", f"/api/census/{sub_id}/approve",
                                     payload={"note": "ok"}, cookies=chair)
        self.assertEqual(status, 200, raw[:300])

        con = sqlite3.connect(self.db_path)
        row = con.execute(
            "SELECT role, dept_code, position FROM admin WHERE student_id='9000003'"
        ).fetchone()
        con.close()
        self.assertIsNotNone(row)
        self.assertEqual(row[0], "member")
        self.assertEqual(row[1], "study")
        self.assertEqual(row[2], "组长")

    def test_register_page_hides_presidium_position(self):
        status, raw, _, _ = self.req("GET", "/register")
        self.assertEqual(status, 200)
        self.assertNotIn("主席团成员", raw.decode())

    def test_register_page_available_without_round(self):
        status, raw, _, _ = self.req("GET", "/register")
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("新成员注册", page)
        self.assertIn("ChangeMe2026!", page)
        self.assertIn("人事清查", page)

    def test_people_edit_page_and_sidebar_scroll(self):
        # 主席登录
        status, raw, jar, _ = self.req("POST", "/api/login",
                                       form={"email": "9000019@example.edu.cn",
                                             "password": "ChairPass123!"})
        self.assertEqual(status, 303)
        sess = {"acc": jar["acc"]}

        # 建一个通过清查的人
        from app.accounts import create_account
        from app.db import DB
        from app import config

        db = DB(self.db_path)
        aid = create_account(db, email="9000009@example.edu.cn",
                             display_name="测试员", role=config.ROLE_MEMBER,
                             password="MemberPass123!")
        status, raw, _, _ = self.req("GET", f"/census/people/{aid}/edit",
                                     cookies=sess)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("修改人员信息", page)
        self.assertNotIn("card_no", page)          # 不含银行卡号字段
        self.assertNotIn('name="password"', page)  # 不含密码字段
        self.assertIn("重置密码", page)
        self.assertIn("主席团成员", page)

        # 保存修改
        status, raw, _, _ = self.req("POST", f"/api/census/people/{aid}",
                                     payload={"name": "测试员甲", "gender": "女",
                                              "grade": "2023级",
                                              "college": "电子与信息工程学院",
                                              "major": "软件工程", "politics": "共青团员",
                                              "birthday": "2003-05-01",
                                              "dept_full": "综合事务部",
                                              "position": "志愿者", "group_name": "文案组",
                                              "phone": "13900000000"},
                                     cookies=sess)
        self.assertEqual(status, 200, raw[:200])
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM admin WHERE id=?", (aid,)).fetchone()
        self.assertEqual(row["display_name"], "测试员甲")

        # 重置密码
        status, raw, _, _ = self.req("POST", f"/api/census/people/{aid}/reset_password",
                                     payload={}, cookies=sess)
        self.assertEqual(status, 200, raw[:200])
        self.assertIn(b"ChangeMe2026!", raw)

        # 侧边栏：可滚动区域 + 底部按钮
        status, raw, _, _ = self.req("GET", "/home", cookies=sess)
        html = raw.decode()
        self.assertIn("side-scroll", html)
        self.assertLess(html.index("side-scroll"), html.index("编辑个人信息"))

    def test_census_page_shows_round(self):
        status, raw, _, _ = self.req("GET", "/census")
        self.assertEqual(status, 200)
        self.assertIn("人事清查", raw.decode())

    def test_register_submitted_then_exists_after_approval(self):
        """注册验证邮箱 → 提交问卷 → 已提交；审批通过 → 你已拥有内部账号。"""
        email = "9000013@example.edu.cn"
        form = {**FORM, "student_id": "9000013", "name": "注册甲"}

        status, raw, _, _ = self.req("POST", "/api/code", payload={"email": email})
        self.assertEqual(status, 200, raw[:200])
        code = self.mail_code()
        status, raw, jar, _ = self.req("POST", "/api/verify", payload={
            "email": email, "code": code, "next": "register"})
        self.assertEqual(status, 200, raw[:200])
        self.assertEqual(json.loads(raw).get("redirect"), "/register/submitted")
        vs = {"vs": jar["vs"]}

        # 邮箱已验证但还没有提交：继续显示注册表单（而不是验证码表单）
        status, raw, _, _ = self.req("GET", "/register/submitted", cookies=vs)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("填写注册信息", page)
        self.assertIn(email, page)
        self.assertNotIn("第一步：验证本人在校邮箱", page)

        # 提交问卷 → 已提交界面
        status, raw, _, _ = self.req("POST", "/api/census/submit",
                                     payload={**form, "email": email}, cookies=vs)
        self.assertEqual(status, 200, raw[:300])
        sub_id = json.loads(raw)["id"]

        status, raw, _, _ = self.req("GET", "/register/submitted", cookies=vs)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("<h2>已提交</h2>", page)
        self.assertIn("待审批", page)
        self.assertIn("注册甲", page)
        self.assertIn("邮件", page)
        self.assertNotIn("填写注册信息", page)

        # 审核通过 → 再次验证邮箱后应显示「你已拥有内部账号」并引导登录
        chair = self.login_chair()
        status, raw, _, _ = self.req("POST", f"/api/census/{sub_id}/approve",
                                     payload={"note": "ok"}, cookies=chair)
        self.assertEqual(status, 200, raw[:200])
        log = (self.data / "dev_mail.log").read_text(encoding="utf-8")
        last = log.strip().splitlines()[-1]
        self.assertIn("\tnotice\t", last)
        self.assertIn("<校园办公>账号审批结果", last)
        self.assertIn("你的办公系统内部账号申请已经审批通过", last)
        self.assertIn("ChangeMe2026!", last)

        status, raw, _, _ = self.req("GET", "/register/submitted", cookies=vs)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("你已拥有内部账号", page)
        self.assertIn('href="/login"', page)
        self.assertNotIn("<h2>已提交</h2>", page)

    def test_register_rejected_can_refill(self):
        """审批不通过：显示驳回理由，可修改后重新填写并再次提交。"""
        email = "9000014@example.edu.cn"
        form = {**FORM, "student_id": "9000014", "name": "注册乙"}
        status, raw, _, _ = self.req("POST", "/api/code", payload={"email": email})
        self.assertEqual(status, 200, raw[:200])
        code = self.mail_code()
        status, raw, jar, _ = self.req("POST", "/api/verify", payload={
            "email": email, "code": code, "next": "register"})
        self.assertEqual(status, 200, raw[:200])
        vs = {"vs": jar["vs"]}
        status, raw, _, _ = self.req("POST", "/api/census/submit",
                                     payload={**form, "email": email}, cookies=vs)
        self.assertEqual(status, 200, raw[:300])
        sub_id = json.loads(raw)["id"]

        chair = self.login_chair()
        status, raw, _, _ = self.req("POST", f"/api/census/{sub_id}/reject",
                                     payload={"note": "专业填写有误"}, cookies=chair)
        self.assertEqual(status, 200, raw[:200])
        log = (self.data / "dev_mail.log").read_text(encoding="utf-8")
        last = log.strip().splitlines()[-1]
        self.assertIn("\tnotice\t", last)
        self.assertIn("驳回理由为专业填写有误", last)
        self.assertIn("请重新验证学校邮箱并填写表单", last)

        # 驳回后：再次验证邮箱 → 回到可重填的表单（带出上次内容与理由）
        status, raw, _, _ = self.req("GET", "/register", cookies=vs)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("驳回理由为专业填写有误", page)
        self.assertIn("填写注册信息", page)
        self.assertIn('value="注册乙"', page)

        # 修改后重新提交 → 已提交
        status, raw, _, _ = self.req("POST", "/api/census/submit",
                                     payload={**form, "major": "计算机科学与技术",
                                              "email": email}, cookies=vs)
        self.assertEqual(status, 200, raw[:300])
        new_id = json.loads(raw)["id"]
        self.assertNotEqual(new_id, sub_id)
        status, raw, _, _ = self.req("GET", "/register", cookies=vs)
        self.assertIn("<h2>已提交</h2>", raw.decode())

    def test_head_cannot_review_census_http(self):
        """管理员（部门负责人）页面看不到「人事清查管理」，接口也审不了。"""
        from app import config
        from app.accounts import create_account, mark_email_verified, set_password
        from app.db import DB

        db = DB(self.db_path)
        aid = create_account(db, email="9000016@example.edu.cn",
                             display_name="部门负责人",
                             role=config.ROLE_HEAD,
                             password="HeadPass1234!")
        set_password(db, aid, "HeadPass1234!")
        mark_email_verified(db, aid, 99)
        status, raw, jar, loc = self.req("POST", "/api/login", form={
            "email": "9000016@example.edu.cn", "password": "HeadPass1234!"})
        self.assertEqual(status, 303, raw[:200])
        sess = {"acc": jar["acc"]}

        status, raw, _, _ = self.req("GET", "/home", cookies=sess)
        self.assertEqual(status, 200)
        self.assertNotIn("人事清查管理", raw.decode())

        status, raw, _, loc = self.req("GET", "/census/admin", cookies=sess)
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/login")

        from app import census as census_mod
        out = census_mod.submit(db, {**FORM, "student_id": "9000015"},
                                "9000015@example.edu.cn", allow_open=True)
        status, raw, _, _ = self.req("POST", f"/api/census/{out['id']}/approve",
                                     payload={"note": "ok"}, cookies=sess)
        self.assertEqual(status, 403, raw[:200])
        self.assertEqual(
            census_mod.get_submission(db, out["id"])["status"], "pending")


if __name__ == "__main__":
    unittest.main()
