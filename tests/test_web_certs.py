"""证明的 HTTP 端到端测试：登录用户申请工作证明 → 主席团审批 → 下载 PDF；
游客申请志愿服务证明（邮箱验证码）。"""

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
PORT = 18085
KEY_HEX = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"


class CertFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = Path(tempfile.mkdtemp(prefix="campusdesk-cert-"))
        sys.path.insert(0, str(ROOT))
        from app import config
        from app.accounts import create_account, mark_email_verified, set_password
        from app.db import DB

        cls.db_path = cls.data / "app.db"
        db = DB(cls.db_path)
        with db.tx() as conn:
            conn.execute("INSERT INTO census(round_no, started_at, started_by)"
                         " VALUES(1,'2026-11-01 00:00:00','admin')")
            conn.execute(
                "INSERT INTO service_project(id, name_cn, name_en, active, created_at)"
                " VALUES(1,'测试活动','Test Activity',1,'2026-11-01 00:00:00')")
        cls.member_id = create_account(db, email="9000001@example.edu.cn",
                                       display_name="张三", role=config.ROLE_MEMBER)
        cls.chair_id = create_account(db, email="9000019@example.edu.cn",
                                      display_name="主席", role=config.ROLE_PRESIDIUM)
        for aid in (cls.member_id, cls.chair_id):
            mark_email_verified(db, aid, 1)
        set_password(db, cls.member_id, "MemberPass123!")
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

    def login(self, email, password):
        status, raw, jar, loc = self.req("POST", "/api/login",
                                         {"email": email, "password": password})
        self.assertEqual(status, 303, raw[:200])
        self.assertIn("acc", jar)
        return {"acc": jar["acc"]}

    def test_all_tab_state_matches_actual_status(self):
        """「全部」标签页里，已通过的记录必须显示「已通过」，不能显示「已作废」。"""
        from app import certificates, config
        from app.db import DB

        db = DB(self.data / "app.db")
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        # 直接造一条「已通过」的志愿证明（渲染/列表只关心状态）
        with db.connect() as conn:
            exists = conn.execute(
                "SELECT * FROM certificate WHERE status='approved' LIMIT 1").fetchone()
        if not exists:
            clean = certificates.validate_volunteer(
                {"name": "张斯绮", "student_id": "9000018",
                 "service_date": "2026-11-03", "name_en": "Zhang Siqi"},
                {"id": 1, "name_cn": "测试活动", "name_en": "Test Activity"})
            certificates.create(db, certificates.VoucherCodec(b"0" * 32),
                                config.CERT_VOLUNTEER, clean, email="x@example.edu.cn")
            with db.tx() as conn:
                conn.execute("UPDATE certificate SET status='approved'"
                             " WHERE kind=? AND status='submitted'",
                             (config.CERT_VOLUNTEER,))
        with db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM certificate WHERE status='approved' LIMIT 1").fetchone()
        self.assertIsNotNone(row, "需要先有一条已通过的证明")
        voucher = row["voucher"]

        for status_tab in ("all", "done"):
            status, data, _h, _ = self.req(
                "GET", f"/review/certs?type=volunteer&status={status_tab}",
                cookies=chair)
            self.assertEqual(status, 200)
            page = data.decode()
            self.assertIn(voucher, page)
            # 该行附近不应出现「已作废」
            idx = page.find(voucher)
            chunk = page[idx:idx + 900]
            self.assertIn("已通过", chunk)
            self.assertNotIn("已作废", chunk)

    def test_cert_table_state_by_status_not_tab(self):
        """直接测渲染函数：同一行在「全部」标签下也要按真实状态显示。"""
        from app import web_certs

        approved = {"id": 1, "voucher": "CDSKA0000001", "name": "张三",
                    "student_id": "9000001", "status": "approved", "payload": "{}",
                    "rating": None, "reject_reason": None, "void_reason": None,
                    "submitted_at": "2026-12-14 10:00:00"}
        voided = dict(approved, id=2, voucher="CDSKA0000002", status="voided",
                      void_reason="重复开具")
        for tab in ("all", "done", "voided"):
            html = web_certs._cert_table([approved, voided],
                                         "volunteer", tab)
            # 已通过那行必须写「已通过」，且整表里作废原因只属于作废行
            self.assertIn("已通过", html, tab)
            self.assertIn("已作废", html, tab)
            self.assertIn("重复开具", html, tab)
            self.assertNotIn("已作废（None）", html, tab)

    def test_work_certificate_end_to_end(self):
        session = self.login("9000001@example.edu.cn", "MemberPass123!")
        # 工作证明是带侧边栏的独立页面
        status, raw, _, _ = self.req("GET", "/cert/work/apply", cookies=session)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("任职经历", page)
        self.assertIn('id="workForm"', page)
        # 任职经历 6 列固定列宽：校区/部门下拉不截断
        self.assertIn('class="work-table"', page)
        self.assertIn("<colgroup>", page)
        self.assertIn('width:28%"', page)          # 部门列
        self.assertIn("max-width:1000px", page)

        payload = {
            "name": "张三", "student_id": "9000001",
            "positions": [
                {"start_ym": "2023-09", "end_ym": "2024-02", "campus": "主校区",
                 "dept_full": "综合事务部", "position": "志愿者"},
                {"start_ym": "2024-03", "end_ym": "2024-08", "campus": "主校区",
                 "dept_full": "综合事务部", "position": "文案组组长"},
            ],
        }
        status, raw, _, _ = self.req("POST", "/api/cert/work", payload=payload,
                                     cookies=session)
        self.assertEqual(status, 200, raw[:300])
        out = json.loads(raw)
        self.assertTrue(out["ok"])
        self.assertEqual(len(out["serial"]), 17)
        voucher = out["voucher"]

        # 未审批时不能下载
        status, _, _, _ = self.req("GET", f"/cert/pdf/{voucher}")
        self.assertEqual(status, 404)

        # 普通成员不能审批
        status, _, _, _ = self.req("POST", f"/api/cert/{out['id']}/approve",
                                   payload={}, cookies=session)
        self.assertEqual(status, 403)

        # 主席审批
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        status, raw, _, _ = self.req("GET", "/review/certs?type=work", cookies=chair)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn(voucher, page)
        self.assertIn("绩效评级", page)      # 工作证明要选评级
        self.assertIn("批量通过", page)

        # 工作证明审批必须带绩效评级
        status, raw, _, _ = self.req("POST", f"/api/cert/{out['id']}/approve",
                                     payload={}, cookies=chair)
        self.assertEqual(status, 400, raw[:200])
        status, raw, _, _ = self.req("POST", f"/api/cert/{out['id']}/approve",
                                     payload={"rating": "优秀"}, cookies=chair)
        self.assertEqual(status, 200, raw[:300])

        # 审批后可下载，且是两页 PDF
        status, raw, _, _ = self.req("GET", f"/cert/pdf/{voucher}")
        self.assertEqual(status, 200)
        self.assertTrue(raw.startswith(b"%PDF-"))
        self.assertEqual(raw.count(b"/Type /Page "), 2)

        # 已审核 / 已作废 分类 + 导出 xlsx
        status, raw, _, _ = self.req("GET", "/review/certs?type=work&status=done",
                                     cookies=chair)
        self.assertEqual(status, 200)
        self.assertIn(voucher, raw.decode())
        status, raw, _, _ = self.req(
            "GET", "/review/certs/export.xlsx?type=work&status=done", cookies=chair)
        self.assertEqual(status, 200)
        self.assertTrue(raw.startswith(b"PK"))

        # 作废
        status, raw, _, _ = self.req("POST", f"/api/cert/{out['id']}/void",
                                     payload={"reason": "信息有误"}, cookies=chair)
        self.assertEqual(status, 200, raw[:200])
        status, raw, _, _ = self.req("GET", "/review/certs?type=work&status=voided",
                                     cookies=chair)
        self.assertEqual(status, 200)
        self.assertIn(voucher, raw.decode())
        self.assertIn("重开", raw.decode())

        # 重开：生成新的待审记录
        status, raw, _, _ = self.req("POST", f"/api/cert/{out['id']}/reissue",
                                     payload={}, cookies=chair)
        self.assertEqual(status, 200, raw[:200])
        new_voucher = json.loads(raw)["voucher"]
        self.assertNotEqual(new_voucher, voucher)
        status, raw, _, _ = self.req("GET", "/review/certs?type=work&status=submitted",
                                     cookies=chair)
        self.assertEqual(status, 200)
        self.assertIn(new_voucher, raw.decode())

    def test_guest_volunteer_certificate(self):
        email = "9000002@example.edu.cn"
        status, raw, _, _ = self.req("POST", "/api/code", payload={"email": email})
        self.assertEqual(status, 200, raw[:200])

        log = self.data / "dev_mail.log"
        for _ in range(40):
            if log.exists() and log.read_text(encoding="utf-8").strip():
                break
            time.sleep(0.1)
        code = log.read_text(encoding="utf-8").strip().splitlines()[-1].split("\t")[2]

        status, raw, jar, _ = self.req("POST", "/api/verify",
                                       payload={"email": email, "code": code})
        self.assertEqual(status, 200, raw[:200])
        self.assertIn("vs", jar)

        # 查询结果页：两类凭证都没有时，左右两栏都要有「去申请」入口
        status, raw, _, _ = self.req("GET", "/query/results", cookies=jar)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("去申请请假单", page)
        self.assertIn("去申请志愿服务证明", page)
        self.assertIn("/cert/volunteer/apply", page)

        # 没有 vs 会话时应被拒绝（带了邮箱但没验证）
        status, raw, _, _ = self.req("POST", "/api/cert/volunteer", payload={
            "email": email, "name": "李四", "student_id": "9000002",
            "service_date": "2026-01-01", "project_id": 1,
            "name_en": "Li Si"})
        self.assertEqual(status, 401)

        status, raw, _, _ = self.req("POST", "/api/cert/volunteer", cookies=jar, payload={
            "email": email, "name": "李四", "student_id": "9000002",
            "service_date": "2026-01-01", "project_id": 1,
            "name_en": "Li Si"})
        self.assertEqual(status, 200, raw[:300])
        out = json.loads(raw)
        self.assertTrue(out["ok"])

        status, raw, _, _ = self.req("GET", f"/cert/result?voucher={out['voucher']}")
        self.assertEqual(status, 200)
        self.assertIn("待审批", raw.decode())

    def test_guest_volunteer_page_has_valid_js(self):
        """游客开证明页的内联脚本不能带 f-string 式的双花括号：
        2026-11-09 线上「发送验证码」点了没反应，就是 {{ }} 被原样输出。"""
        status, raw, _, _ = self.req("GET", "/cert/volunteer/apply")
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("发送验证码", page)
        self.assertNotIn("{{", page)
        self.assertIn("onclick = async (e) => {", page)
        self.assertIn("'/api/code'", page)
        # 表单页同样不能出现双花括号
        status, raw, _, _ = self.req("POST", "/api/code",
                                     payload={"email": "9000006@example.edu.cn"})
        self.assertEqual(status, 200, raw[:200])
        log = self.data / "dev_mail.log"
        for _ in range(40):
            if log.exists() and "9000006" in log.read_text(encoding="utf-8"):
                break
            time.sleep(0.1)
        line = [l for l in log.read_text(encoding="utf-8").strip().splitlines()
                if "9000006" in l][-1]
        code = line.split("\t")[2]
        status, raw, jar, _ = self.req("POST", "/api/verify",
                                       payload={"email": "9000006@example.edu.cn",
                                                "code": code})
        self.assertEqual(status, 200, raw[:200])
        status, raw, _, _ = self.req("GET", "/cert/volunteer/form", cookies=jar)
        self.assertEqual(status, 200)
        self.assertNotIn("{{", raw.decode())


if __name__ == "__main__":
    unittest.main()
