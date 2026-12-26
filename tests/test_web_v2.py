"""v2 账号流程的端到端测试：登录 → 验证码 → 设密码 → 首页 → 个人信息。"""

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
PORT = 18083
KEY_HEX = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"


class WebV2Flow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="campusdesk-v2-")
        cls.data = Path(cls.tmp)
        # 先建库与账号（server 进程会复用同一个库文件）
        sys.path.insert(0, str(ROOT))
        from app import config
        from app.accounts import create_account
        from app.db import DB

        cls.db_path = cls.data / "app.db"
        db = DB(cls.db_path)
        with db.tx() as conn:
            conn.execute(
                "INSERT INTO census(round_no, started_at, started_by) VALUES(1, '2026-11-01 00:00:00', 'admin')")
        create_account(db, email="9000021@example.edu.cn", display_name="张三",
                       role=config.ROLE_MEMBER, password="InitPass123!")
        create_account(db, email="9000020@example.edu.cn", display_name="李四",
                       role=config.ROLE_PRESIDIUM, password="InitPass123!")

        env = dict(os.environ)
        env.update({
            "DATA_DIR": str(cls.data),
            "PORT": str(PORT),
            "MAIL_MODE": "dev",
            "APP_KEY": KEY_HEX,
            "PYTHONPATH": str(ROOT),
            "PYTHONIOENCODING": "utf-8",
        })
        cls.proc = subprocess.Popen(
            [sys.executable, "-m", "app.server"], cwd=str(ROOT), env=env,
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
    def req(cls, method, path, form=None, cookies=None):
        conn = HTTPConnection("127.0.0.1", PORT, timeout=20)
        headers = {}
        body = None
        if form is not None:
            body = urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded"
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

    def mail_code(self) -> str:
        log = self.data / "dev_mail.log"
        for _ in range(40):
            if log.exists() and log.read_text(encoding="utf-8").strip():
                break
            time.sleep(0.1)
        line = log.read_text(encoding="utf-8").strip().splitlines()[-1]
        return line.split("\t")[2], line.split("\t")[-1]

    def test_admin_login_by_username(self):
        from app.accounts import ensure_admin_account, set_password
        from app.db import DB

        db = DB(self.db_path)
        aid = ensure_admin_account(db)
        set_password(db, aid, "AdminPass123!")

        status, raw, jar, loc = self.req(
            "POST", "/api/login", {"email": "admin", "password": "AdminPass123!"})
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/home")
        self.assertIn("acc", jar)

        status, _, _, _ = self.req(
            "POST", "/api/login", {"email": "admin", "password": "wrong-pass"})
        self.assertEqual(status, 401)

    def test_admin_login_needs_no_password_change(self):
        from app.accounts import ensure_admin_account
        from app.db import DB

        db = DB(self.db_path)
        ensure_admin_account(db)          # must_change=0
        status, raw, jar, loc = self.req(
            "POST", "/api/login", {"email": "admin", "password": "ChangeMe2026!"})
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/home")
        self.assertIn("acc", jar)

    def test_root_profile_minimal(self):
        from app.accounts import ensure_admin_account, set_password
        from app.db import DB

        db = DB(self.db_path)
        aid = ensure_admin_account(db)
        set_password(db, aid, "AdminPass123!")
        status, raw, jar, _ = self.req(
            "POST", "/api/login", {"email": "admin", "password": "AdminPass123!"})
        status, raw, _, _ = self.req("GET", "/profile", cookies={"acc": jar["acc"]})
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("系统最高管理员", page)
        self.assertNotIn("银行卡号", page)

    def test_apply_page_for_admin_without_email(self):
        """admin 不绑邮箱；/apply 不能因 email=NULL 崩溃（曾导致 502）。"""
        from app.accounts import ensure_admin_account, set_password
        from app.db import DB

        db = DB(self.db_path)
        aid = ensure_admin_account(db)
        set_password(db, aid, "AdminPass123!")
        status, raw, jar, loc = self.req(
            "POST", "/api/login", {"email": "admin", "password": "AdminPass123!"})
        self.assertEqual(status, 303)
        status, raw, _, _ = self.req("GET", "/apply", cookies={"acc": jar["acc"]})
        self.assertEqual(status, 200)
        self.assertIn("填写申请单", raw.decode())

    def test_census_people_permission(self):
        from app import accounts
        from app.config import ROLE_HEAD, ROLE_MEMBER, ROLE_PRESIDIUM

        self.assertTrue(accounts.has_permission({"role": ROLE_PRESIDIUM},
                                                "census.people"))
        self.assertFalse(accounts.has_permission({"role": ROLE_HEAD},
                                                 "census.people"))
        self.assertFalse(accounts.has_permission({"role": ROLE_MEMBER},
                                                 "census.people"))
        from app.config import ROLE_ROOT
        self.assertTrue(accounts.has_permission({"role": ROLE_ROOT},
                                                "census.people"))

    def test_full_flow(self):
        # 1) 登录页
        status, body, _, _ = self.req("GET", "/login")
        self.assertEqual(status, 200)
        self.assertIn("登录", body.decode())

        # 2) 错误口令
        status, body, _, _ = self.req("POST", "/api/login",
                                      {"email": "9000021@example.edu.cn",
                                       "password": "wrong-pass"})
        self.assertEqual(status, 401)

        # 3) 正确口令 → 因为 must_change，要求验证码
        status, body, jar, _ = self.req("POST", "/api/login",
                                        {"email": "9000021@example.edu.cn",
                                         "password": "InitPass123!"})
        self.assertEqual(status, 200)
        self.assertIn("lgn", jar)
        code, purpose = self.mail_code()
        self.assertEqual(purpose, "login")

        # 4) 验证码 → 设置密码页
        status, body, jar2, _ = self.req("POST", "/api/login/code",
                                         {"code": code}, jar)
        self.assertEqual(status, 200)
        self.assertIn("lgn2", jar2)

        # 5) 设置密码 → 跳首页，拿到会话
        status, body, jar3, loc = self.req(
            "POST", "/api/login/password",
            {"password": "NewPass1234!", "confirm": "NewPass1234!"}, jar2)
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/home")
        self.assertIn("acc", jar3)

        session = {"acc": jar3["acc"]}

        # 6) 首页
        status, body, _, _ = self.req("GET", "/home", cookies=session)
        self.assertEqual(status, 200)
        text = body.decode()
        self.assertIn("你好", text)
        self.assertIn("个人信息", text)

        # 7) 个人信息页
        status, body, _, _ = self.req("GET", "/profile", cookies=session)
        self.assertEqual(status, 200)
        self.assertIn("9000021", body.decode())

        # 8) 保存电话
        status, body, _, loc = self.req(
            "POST", "/api/profile/save", {"phone": "13800138000"}, session)
        self.assertEqual(status, 303)
        con = sqlite3.connect(self.db_path)
        phone = con.execute("SELECT phone FROM admin WHERE student_id='9000021'").fetchone()[0]
        con.close()
        self.assertEqual(phone, "13800138000")

        # 9) 卡号脱敏：本人可见完整，写入后被保存为纯数字
        status, _, _, _ = self.req(
            "POST", "/api/profile/save", {"card_no": "6228 4804 0256 4890 018"}, session)
        self.assertEqual(status, 303)
        con = sqlite3.connect(self.db_path)
        card = con.execute("SELECT card_no FROM admin WHERE student_id='9000021'").fetchone()[0]
        con.close()
        self.assertEqual(card, "6228480402564890018")

        # 10) 修改密码：旧密码错误应被拒绝
        status, body, _, _ = self.req("POST", "/api/profile/password",
                                      {"old": "bad", "new": "Another123!",
                                       "confirm": "Another123!"}, session)
        self.assertEqual(status, 400)

        # 11) 弱密码被拒绝
        status, body, _, _ = self.req("POST", "/api/profile/password",
                                      {"old": "NewPass1234!", "new": "short",
                                       "confirm": "short"}, session)
        self.assertEqual(status, 400)

        # 12) 已登录访问 /login 会跳首页
        status, _, _, loc = self.req("GET", "/login", cookies=session)
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/home")

        # 13) 退出后受保护页面跳登录
        status, _, _, loc = self.req("GET", "/logout", cookies=session)
        self.assertEqual(status, 303)
        status, _, _, loc = self.req("GET", "/home")
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/login")

    def test_daily_login_needs_only_password(self):
        """验证过邮箱且已改密后，日常登录不再要验证码。"""
        from app.accounts import authenticate, mark_email_verified, set_password, touch_login
        from app.db import DB
        db = DB(self.db_path)
        with db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM admin WHERE student_id='9000020'").fetchone()
        mark_email_verified(db, row["id"], 1)
        set_password(db, row["id"], "ChairPass123!")
        status, body, jar, loc = self.req(
            "POST", "/api/login",
            {"email": "9000020@example.edu.cn", "password": "ChairPass123!"})
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/home")
        self.assertIn("acc", jar)


    def test_panic_invalidates_old_sessions(self):
        """deploy/panic.sh 改写 meta.admin_epoch 后，冻结前签发的会话全部失效。"""
        from app.accounts import mark_email_verified, set_password
        from app.db import DB
        db = DB(self.db_path)
        with db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM admin WHERE student_id='9000020'").fetchone()
        mark_email_verified(db, row["id"], 1)
        set_password(db, row["id"], "ChairPass123!")
        status, _body, jar, loc = self.req(
            "POST", "/api/login",
            {"email": "9000020@example.edu.cn", "password": "ChairPass123!"})
        self.assertEqual(status, 303)
        session = {"acc": jar["acc"]}
        status, _body, _, _ = self.req("GET", "/home", cookies=session)
        self.assertEqual(status, 200)

        with db.tx() as conn:
            conn.execute("INSERT INTO meta(key, value) VALUES('admin_epoch', ?)"
                         " ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                         (str(int(time.time())),))

        status, _body, _, loc = self.req("GET", "/home", cookies=session)
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/login")

        # 冻结后重新登录拿到的是新版本号，可以正常使用
        status, _body, jar, loc = self.req(
            "POST", "/api/login",
            {"email": "9000020@example.edu.cn", "password": "ChairPass123!"})
        self.assertEqual(status, 303)
        status, _body, _, _ = self.req("GET", "/home", cookies={"acc": jar["acc"]})
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
