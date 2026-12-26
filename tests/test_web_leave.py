"""请假单审批并入「证明审批」后的回归测试。

覆盖：/admin 独立后台下线（跳转）、请假单与另两类证明同一套列表列、
整单通过/驳回、作废、重开、详情接口、PDF 下载、导出 xlsx，
以及游客侧的申请页/查询页保持原样。
"""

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
PORT = 18106
KEY_HEX = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"


class LeaveReview(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = Path(tempfile.mkdtemp(prefix="campusdesk-leave-"))
        sys.path.insert(0, str(ROOT))
        from app import config
        from app.accounts import create_account, mark_email_verified, set_password
        from app.db import DB

        db = DB(cls.data / "app.db")
        with db.tx() as conn:
            conn.execute("INSERT INTO census(round_no, started_at, started_by)"
                         " VALUES(1,'2026-11-01 00:00:00','admin')")
            # 两张待审请假单：一张整单审批用，一张逐条审批用
            for idx, (voucher, name, sid, reason) in enumerate([
                    ("CDSKLEAVE001", "张三", "9000001", "病假"),
                    ("CDSKLEAVE002", "李四", "9000002", "事假")]):
                cur = conn.execute(
                    "INSERT INTO application(voucher, voucher_seq, name, student_id,"
                    " college, reason, status, submitted_at)"
                    " VALUES(?,?,?,?,?,?,'submitted',?)",
                    (voucher, idx + 1, name, sid, "电子与信息工程学院", reason,
                     "2026-11-08 10:00:00"))
                app_id = int(cur.lastrowid)
                conn.execute(
                    "INSERT INTO item(application_id, seq, course_date, period_start,"
                    " period_end, course_code, course_name, teacher, slip_no)"
                    " VALUES(?,1,'2026-11-10',3,4,'102001','高等数学','王老师',?)",
                    (app_id, f"2026111000{idx + 1}"))
        cls.app1, cls.app2 = 1, 2

        cls.chair = create_account(db, email="9000019@example.edu.cn",
                                   display_name="陈主席", role=config.ROLE_PRESIDIUM,
                                   dept_code="office",
                                   dept_full="综合事务部")
        cls.member = create_account(db, email="9000001@example.edu.cn",
                                    display_name="张三", role=config.ROLE_MEMBER,
                                    dept_code="office",
                                    dept_full="综合事务部")
        for aid in (cls.chair, cls.member):
            mark_email_verified(db, aid, 1)
        set_password(db, cls.chair, "ChairPass123!")
        set_password(db, cls.member, "MemberPass123!")

        env = dict(os.environ)
        env.update({"DATA_DIR": str(cls.data), "PORT": str(PORT),
                    "MAIL_MODE": "dev", "APP_KEY": KEY_HEX,
                    "PYTHONPATH": str(ROOT), "PYTHONIOENCODING": "utf-8"})
        cls.proc = subprocess.Popen([sys.executable, "-m", "app.server"],
                                    cwd=str(ROOT), env=env,
                                    stdout=subprocess.DEVNULL,
                                    stderr=subprocess.DEVNULL)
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
        except Exception:  # noqa: BLE001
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

    def login(self, email, password):
        status, raw, jar, loc = self.req("POST", "/api/login",
                                         {"email": email, "password": password})
        self.assertEqual(status, 303, raw[:200])
        return {"acc": jar["acc"]}

    # -- 游客侧：保持不变 -------------------------------------------------
    def test_guest_apply_page_unchanged(self):
        status, raw, _, _ = self.req("GET", "/apply")
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("验证学校邮箱", page)
        self.assertIn("填写申请单", page)
        self.assertIn("/api/submit", page)
        status, raw, _, _ = self.req("GET", "/query")
        self.assertEqual(status, 200)
        self.assertIn("查询", raw.decode())

    # -- /admin 下线 ------------------------------------------------------
    def test_admin_site_removed(self):
        for old in ("/admin", "/admin/login", "/admin/stats",
                    "/admin/export.xlsx", "/admin/profile", "/admin/app/1"):
            status, _raw, _jar, loc = self.req("GET", old)
            self.assertEqual(status, 303, old)
            self.assertEqual(loc, "/review/certs?type=leave", old)
        # 后台的写接口不再存在
        status, raw, _, _ = self.req("POST", "/admin/item/1/approve")
        self.assertEqual(status, 404, raw[:200])
        status, raw, _, _ = self.req("POST", "/admin/panic")
        self.assertEqual(status, 404, raw[:200])

    # -- 权限 ------------------------------------------------------------
    def test_member_cannot_review(self):
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        status, _raw, _jar, loc = self.req("GET", "/review/certs?type=leave",
                                           cookies=member)
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/login")
        status, raw, _, _ = self.req("POST", f"/api/review/leave/app/{self.app1}/approve",
                                     payload={}, cookies=member)
        self.assertEqual(status, 403, raw[:200])
        status, raw, _, _ = self.req("GET", f"/api/review/leave/app/{self.app1}",
                                     cookies=member)
        self.assertEqual(status, 403, raw[:200])

    # -- 整单审批 → 作废 → 重开 -------------------------------------------
    def test_leave_lifecycle(self):
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")

        status, raw, _, _ = self.req("GET", "/review/certs?type=leave",
                                     cookies=chair)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("CDSKLEAVE001", page)
        for th in ("<th>凭证号</th>", "<th>姓名</th>", "<th>学号</th>",
                   "<th>请假时间</th>", "<th>状态</th>", "<th>操作</th>"):
            self.assertIn(th, page, th)
        self.assertIn("批量通过", page)
        self.assertIn("查看详情", page)
        self.assertNotIn("/admin/", page)

        # 详情接口：条目、日志、被查看次数
        status, raw, _, _ = self.req("GET", f"/api/review/leave/app/{self.app1}",
                                     cookies=chair)
        self.assertEqual(status, 200, raw[:300])
        detail = json.loads(raw)
        self.assertTrue(detail["ok"])
        self.assertEqual(detail["app"]["voucher"], "CDSKLEAVE001")
        self.assertEqual(detail["app"]["n_items"], 1)
        self.assertEqual(detail["app"]["n_pending"], 1)
        self.assertEqual(detail["items"][0]["course_name"], "高等数学")
        self.assertIn("status_label", detail["items"][0])

        # 整单驳回：必须填理由
        status, raw, _, _ = self.req("POST",
                                     f"/api/review/leave/app/{self.app2}/reject",
                                     payload={}, cookies=chair)
        self.assertEqual(status, 400, raw[:200])

        # 整单通过
        status, raw, _, _ = self.req("POST",
                                     f"/api/review/leave/app/{self.app1}/approve",
                                     payload={}, cookies=chair)
        self.assertEqual(status, 200, raw[:300])
        self.assertEqual(json.loads(raw)["count"], 1)

        # 已审核：可下载、可作废
        status, raw, _, _ = self.req("GET", "/review/certs?type=leave&status=done",
                                     cookies=chair)
        self.assertEqual(status, 200)
        done = raw.decode()
        self.assertIn("CDSKLEAVE001", done)
        self.assertIn(f"/review/leave/app/{self.app1}/pdf", done)

        status, raw, _, _ = self.req("GET", f"/review/leave/app/{self.app1}/pdf",
                                     cookies=chair)
        self.assertEqual(status, 200, raw[:100])
        self.assertTrue(raw.startswith(b"%PDF-"))

        # 作废后进入已作废，并提供重开
        status, raw, _, _ = self.req("POST",
                                     f"/api/review/leave/app/{self.app1}/void",
                                     payload={"reason": "信息有误"}, cookies=chair)
        self.assertEqual(status, 200, raw[:300])
        status, raw, _, _ = self.req("GET",
                                     "/review/certs?type=leave&status=voided",
                                     cookies=chair)
        self.assertEqual(status, 200)
        voided = raw.decode()
        self.assertIn("CDSKLEAVE001", voided)
        self.assertIn("重开", voided)
        self.assertIn("已作废", voided)

        # 作废后不能再下载
        status, _raw, _jar, _loc = self.req("GET",
                                            f"/review/leave/app/{self.app1}/pdf",
                                            cookies=chair)
        self.assertEqual(status, 404)

        # 重开：复制内容生成新的待审申请
        status, raw, _, _ = self.req("POST",
                                     f"/api/review/leave/app/{self.app1}/reissue",
                                     payload={}, cookies=chair)
        self.assertEqual(status, 200, raw[:300])
        new_voucher = json.loads(raw)["voucher"]
        self.assertNotEqual(new_voucher, "CDSKLEAVE001")
        status, raw, _, _ = self.req("GET", "/review/certs?type=leave",
                                     cookies=chair)
        self.assertIn(new_voucher, raw.decode())

    # -- 逐条审批 + 导出 --------------------------------------------------
    def test_leave_item_actions_and_export(self):
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        with __import__("sqlite3").connect(self.data / "app.db") as conn:
            item_id = conn.execute(
                "SELECT id FROM item WHERE application_id=?",
                (self.app2,)).fetchone()[0]

        # 驳回：理由为空要报错；带理由后条目变未通过，整单变为已驳回
        status, raw, _, _ = self.req("POST",
                                     f"/api/review/leave/item/{item_id}/reject",
                                     payload={}, cookies=chair)
        self.assertEqual(status, 400, raw[:200])
        status, raw, _, _ = self.req("POST",
                                     f"/api/review/leave/item/{item_id}/reject",
                                     payload={"reason": "课程信息不符"}, cookies=chair)
        self.assertEqual(status, 200, raw[:300])

        # 再操作同一条目应提示已处理
        status, raw, _, _ = self.req("POST",
                                     f"/api/review/leave/item/{item_id}/approve",
                                     payload={}, cookies=chair)
        self.assertEqual(status, 400, raw[:200])
        self.assertIn("已处理", json.loads(raw)["error"])

        # 导出 xlsx（含驳回记录）
        status, raw, _, _ = self.req(
            "GET", "/review/certs/export.xlsx?type=leave&status=done", cookies=chair)
        self.assertEqual(status, 200, raw[:80])
        self.assertTrue(raw.startswith(b"PK"))
        status, raw, _, _ = self.req(
            "GET", "/review/certs/export.xlsx?type=leave&status=voided", cookies=chair)
        self.assertEqual(status, 200, raw[:80])
        self.assertTrue(raw.startswith(b"PK"))

    # -- 筛选 ------------------------------------------------------------
    def test_leave_filter(self):
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        status, raw, _, _ = self.req(
            "GET", "/review/certs?type=leave&status=all&q=CDSKLEAVE001", cookies=chair)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("CDSKLEAVE001", page)
        self.assertNotIn("CDSKLEAVE002", page)
        status, raw, _, _ = self.req(
            "GET", "/review/certs?type=leave&from=2030-01-01", cookies=chair)
        self.assertEqual(status, 200)
        self.assertIn("没有记录", raw.decode())


if __name__ == "__main__":
    unittest.main()
