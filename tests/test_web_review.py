"""个人信息变更审批 与 首页「我的记录」的 HTTP 测试。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
PORT = 18089
KEY_HEX = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"


class ReviewFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = Path(tempfile.mkdtemp(prefix="campusdesk-rev-"))
        sys.path.insert(0, str(ROOT))
        from app import config
        from app.accounts import create_account, mark_email_verified, set_password
        from app.db import DB

        db = DB(cls.data / "app.db")
        cls.member = create_account(db, email="9000001@example.edu.cn",
                                    display_name="张三", role=config.ROLE_MEMBER,
                                    dept_code="office",
                                    dept_full="综合事务部",
                                    dept_short="综合")
        cls.head = create_account(db, email="9000002@example.edu.cn",
                                  display_name="李四", role=config.ROLE_HEAD,
                                  dept_code="office",
                                  dept_full="综合事务部")
        cls.head2 = create_account(db, email="9000003@example.edu.cn",
                                   display_name="王五", role=config.ROLE_HEAD,
                                   dept_code="study",
                                   dept_full="学习发展部")
        for aid, pw in ((cls.member, "MemberPass123!"),
                        (cls.head, "HeadPass1234!"),
                        (cls.head2, "Head2Pass1234!")):
            mark_email_verified(db, aid, 99)
            set_password(db, aid, pw)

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
                name, val = v.split(";")[0].split("=", 1)
                jar[name] = val
        conn.close()
        return resp.status, raw, jar, resp.getheader("Location")

    def login(self, email, password):
        status, raw, jar, loc = self.req("POST", "/api/login",
                                         {"email": email, "password": password})
        self.assertEqual(status, 303, raw[:200])
        return {"acc": jar["acc"]}

    def test_profile_request_review(self):
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        status, raw, _, loc = self.req("POST", "/api/profile/request", form={
            "dept_full": "学习发展部",
            "position": "组长", "group_name": "学习组", "reason": "转岗"},
            cookies=member)
        self.assertEqual(status, 303, raw[:200])

        # 别的部门负责人看不到、也审不了
        head2 = self.login("9000003@example.edu.cn", "Head2Pass1234!")
        status, raw, _, _ = self.req("GET", "/review/profiles", cookies=head2)
        self.assertEqual(status, 200)
        self.assertNotIn("张三", raw.decode())
        status, raw, _, _ = self.req("POST", "/api/profile-request/1/approve",
                                     payload={}, cookies=head2)
        self.assertEqual(status, 400, raw[:200])

        # 本部门负责人能审
        head = self.login("9000002@example.edu.cn", "HeadPass1234!")
        status, raw, _, _ = self.req("GET", "/review/profiles", cookies=head)
        self.assertEqual(status, 200)
        self.assertIn("张三", raw.decode())

        status, raw, _, _ = self.req("POST", "/api/profile-request/1/approve",
                                     payload={"note": "同意"}, cookies=head)
        self.assertEqual(status, 200, raw[:200])

        import sqlite3
        con = sqlite3.connect(self.data / "app.db")
        row = con.execute("SELECT dept_code, dept_full, position, group_name"
                          " FROM admin WHERE student_id='9000001'").fetchone()
        con.close()
        self.assertEqual(row[0], "study")
        self.assertEqual(row[2], "组长")
        self.assertEqual(row[3], "学习组")

    def test_reject_needs_reason(self):
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        self.req("POST", "/api/profile/request", form={"position": "副组长"},
                 cookies=member)
        # 成员可能已被上一个用例调到别的部门：按库里当前部门选对应的负责人
        import sqlite3
        con = sqlite3.connect(self.data / "app.db")
        dept = con.execute(
            "SELECT dept_code FROM admin WHERE student_id='9000001'").fetchone()[0]
        con.close()
        if dept == "study":
            head = self.login("9000003@example.edu.cn", "Head2Pass1234!")
        else:
            head = self.login("9000002@example.edu.cn", "HeadPass1234!")

        status, raw, _, _ = self.req("GET", "/review/profiles", cookies=head)
        self.assertEqual(status, 200)
        import re
        ids = re.findall(r"act\((\d+),", raw.decode())
        self.assertTrue(ids, raw.decode()[:300])
        rid = ids[-1]
        status, raw, _, _ = self.req("POST", f"/api/profile-request/{rid}/reject",
                                     payload={"note": ""}, cookies=head)
        self.assertEqual(status, 400)

    def test_home_shows_records(self):
        import sqlite3
        con = sqlite3.connect(self.data / "app.db")
        con.execute(
            "INSERT INTO certificate(kind, voucher, applicant_id, student_id,"
            " name, payload, status, submitted_at) VALUES('work','CDSK888888888',1,"
            "'9000001','张三','{}','submitted','2026-11-04 12:00:00')")
        con.commit()
        con.close()

        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        status, raw, _, _ = self.req("GET", "/my", cookies=member)
        self.assertEqual(status, 200)
        text = raw.decode()
        self.assertIn("我的凭证", text)
        self.assertIn("CDSK888888888", text)
        # 首页分组里也有「查看我的凭证」入口
        status, raw, _, _ = self.req("GET", "/home", cookies=member)
        self.assertIn("查看我的凭证", raw.decode())


if __name__ == "__main__":
    unittest.main()
