"""端到端 HTTP 测试：发码 → 验证 → 提交 → 审批 → 查询 → 下载 PDF。"""

from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

KEY_HEX = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"
PORT = 18081


class HttpFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = ROOT / f".tmp-test-{os.getpid()}"
        if cls.data.exists():
            import shutil
            shutil.rmtree(cls.data, ignore_errors=True)
        cls.data.mkdir(parents=True, exist_ok=True)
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
        for _ in range(60):
            try:
                if cls.req("GET", "/health")[0] == 200:
                    break
            except OSError:
                time.sleep(0.2)
        else:
            raise RuntimeError("server did not start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except Exception:
            cls.proc.kill()
        import shutil
        shutil.rmtree(cls.data, ignore_errors=True)

    # -- helper -------------------------------------------------------
    @classmethod
    def req(cls, method, path, payload=None, cookies=None):
        conn = HTTPConnection("127.0.0.1", PORT, timeout=20)
        headers = {"Content-Type": "application/json"}
        if cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        body = json.dumps(payload).encode() if payload is not None else None
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        new_cookies = {}
        for k, v in resp.getheaders():
            if k.lower() == "set-cookie":
                pair = v.split(";")[0]
                name, val = pair.split("=", 1)
                new_cookies[name] = val
        conn.close()
        return resp.status, raw, new_cookies

    def post(self, path, payload, cookies=None):
        status, raw, ck = self.req("POST", path, payload, cookies)
        return status, json.loads(raw or b"{}"), ck

    # -- tests --------------------------------------------------------
    def test_favicon(self):
        status, body, _ = self.req("GET", "/favicon.ico")
        self.assertEqual(status, 200)
        self.assertTrue(body.startswith(b"\x00\x00\x01\x00"))
        status, page, _ = self.req("GET", "/")
        self.assertIn(b'rel="icon"', page)
        self.assertIn(b"/favicon.ico", page)

    def test_flow(self):
        email = "9000017@example.edu.cn"
        status, body, _ = self.post("/api/code", {"email": email})
        self.assertEqual(status, 200, body)

        log = self.data / "dev_mail.log"
        for _ in range(20):
            if log.exists():
                break
            time.sleep(0.1)
        # 日志格式：时间 \t 收件人 \t 验证码 \t 用途
        line = log.read_text(encoding="utf-8").strip().splitlines()[-1]
        code = line.split("\t")[2]

        status, body, cookies = self.post("/api/verify", {"email": email, "code": code})
        self.assertEqual(status, 200, body)
        self.assertIn("vs", cookies)

        # 未验证会话直接提交应当被拒绝
        bad = dict(cookies)
        status, body, _ = self.post("/api/submit", {
            "name": "张三", "student_id": "9000017",
            "college": "电子与信息工程学院", "reason": "彩排",
            "items": [{"course_date": time.strftime("%Y-%m-%d"),
                       "period_start": 1, "period_end": 2,
                       "course_code": "1", "course_name": "课", "teacher": "王五"}],
        }, {"vs": "forged"})
        self.assertEqual(status, 401)

        payload = {
            "name": "张三", "student_id": "9000017",
            "college": "电子与信息工程学院", "reason": "参加校运会彩排",
            "items": [
                {"course_date": time.strftime("%Y-%m-%d"), "period_start": 1,
                 "period_end": 2, "course_code": "192002",
                 "course_name": "高等数学（上）", "teacher": "王五"},
                {"course_date": time.strftime("%Y-%m-%d"), "period_start": 5,
                 "period_end": 6, "course_code": "192003",
                 "course_name": "大学物理", "teacher": "赵六"},
            ],
        }
        status, body, _ = self.post("/api/submit", payload, cookies)
        self.assertEqual(status, 200, body)
        voucher = body["voucher"]
        self.assertRegex(voucher, r"^CDSK\d{9}$")
        self.assertEqual(len(body["items"]), 2)

        # 节次重叠应被拒绝
        overlap = dict(payload)
        overlap["items"] = [
            {"course_date": time.strftime("%Y-%m-%d"), "period_start": 1, "period_end": 4,
             "course_code": "1", "course_name": "A", "teacher": "T"},
            {"course_date": time.strftime("%Y-%m-%d"), "period_start": 3, "period_end": 5,
             "course_code": "2", "course_name": "B", "teacher": "T"},
        ]
        status, body2, _ = self.post("/api/submit", overlap, cookies)
        self.assertEqual(status, 400)

        # 审批：模拟管理员通过两条
        dbp = self.data / "app.db"
        con = sqlite3.connect(dbp)
        con.execute("UPDATE item SET status='approved', approved_by='李老师'")
        con.execute("UPDATE application SET status='approved'")
        con.commit()
        con.close()

        # 查询：凭证号 + 学号（申请页面的查询入口）
        status, body, _ = self.post("/api/query",
                                    {"voucher": voucher, "student_id": "9000017"})
        self.assertEqual(status, 200, body)
        self.assertIn("下载请假单 PDF", body["html"])

        token = re.search(r"/pdf/([A-Za-z0-9_\-]+)", body["html"]).group(1)
        status, raw, _ = self.req("GET", f"/pdf/{token}")
        self.assertEqual(status, 200)
        self.assertTrue(raw.startswith(b"%PDF-"))
        self.assertGreater(len(raw), 50_000)

        # 链接 30 分钟内有效，可重复下载（每次下载都写 query_log）
        status, raw2, _ = self.req("GET", f"/pdf/{token}")
        self.assertEqual(status, 200)
        self.assertTrue(raw2.startswith(b"%PDF-"))

    def test_wrong_query(self):
        status, body, _ = self.post(
            "/api/query", {"voucher": "CDSK000000000", "student_id": "9000017"})
        self.assertEqual(status, 404, body)


if __name__ == "__main__":
    unittest.main()
