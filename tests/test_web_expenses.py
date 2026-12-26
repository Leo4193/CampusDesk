"""报销的 HTTP 端到端测试：建活动（上传策划案）→ 加单项（上传三类附件）
→ 提交 → 部门审批 → 主席审批 → 下载附件 → 归档。"""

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

ROOT = Path(__file__).resolve().parent.parent
PORT = 18087
KEY_HEX = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
       b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00"
       b"\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82")
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def build_multipart(fields: dict, files: dict) -> tuple[bytes, str]:
    boundary = "----campusdeskTestBoundary"
    out = bytearray()
    for k, v in fields.items():
        out += f"--{boundary}\r\n".encode()
        out += f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode()
        out += str(v).encode() + b"\r\n"
    for field, items in files.items():
        for name, ctype, data in items:
            out += f"--{boundary}\r\n".encode()
            out += (f'Content-Disposition: form-data; name="{field}"; '
                    f'filename="{name}"\r\n').encode()
            out += f"Content-Type: {ctype}\r\n\r\n".encode()
            out += data + b"\r\n"
    out += f"--{boundary}--\r\n".encode()
    return bytes(out), f"multipart/form-data; boundary={boundary}"


class ExpenseFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = Path(tempfile.mkdtemp(prefix="campusdesk-exp-"))
        cls._sessions: dict = {}
        sys.path.insert(0, str(ROOT))
        from app import config
        from app.accounts import create_account, mark_email_verified, set_password
        from app.db import DB

        db = DB(cls.data / "app.db")
        cls.member_id = create_account(db, email="9000001@example.edu.cn",
                                       display_name="张三", role=config.ROLE_MEMBER)
        cls.head_id = create_account(db, email="9000002@example.edu.cn",
                                     display_name="李四", role=config.ROLE_HEAD,
                                     dept_code="office", dept_full="综合事务部")
        cls.chair_id = create_account(db, email="9000019@example.edu.cn",
                                      display_name="主席", role=config.ROLE_PRESIDIUM,
                                      dept_code="office")
        cls.other_head_id = create_account(
            db, email="9000003@example.edu.cn", display_name="学习负责人",
            role=config.ROLE_HEAD, dept_code="study", dept_full="学习建设与学业发展项目组")
        for aid, pw in ((cls.member_id, "MemberPass123!"),
                        (cls.head_id, "HeadPass1234!"),
                        (cls.chair_id, "ChairPass123!"),
                        (cls.other_head_id, "Head2Pass1234!")):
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
                if cls.raw("GET", "/health")[0] == 200:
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
    def raw(cls, method, path, body=None, ctype=None, cookies=None):
        conn = HTTPConnection("127.0.0.1", PORT, timeout=30)
        headers = {}
        if ctype:
            headers["Content-Type"] = ctype
        if cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        # 手工维护 cookie jar：把已有 cookie 与响应中的合并
        jar = dict(cookies or {})
        for k, v in resp.getheaders():
            if k.lower() == "set-cookie":
                pair = v.split(";")[0]
                name, val = pair.split("=", 1)
                jar[name] = val
        conn.close()
        return resp.status, data, resp.getheader("Location"), jar

    def login(self, email, password):
        # 登录接口有 15 分钟 10 次的频控：同一个测试类里复用会话
        key = (email, password)
        if key in self._sessions:
            return self._sessions[key]
        body = f"email={email}&password={password}".encode()
        status, data, loc, jar = self.raw(
            "POST", "/api/login", body,
            "application/x-www-form-urlencoded", {})
        self.assertEqual(status, 303, data[:200])
        self._sessions[key] = {"acc": jar["acc"]}
        return self._sessions[key]

    def post_json(self, path, payload, cookies):
        status, data, loc, jar = self.raw(
            "POST", path, json.dumps(payload).encode(), "application/json", cookies)
        return status, data

    def test_full_expense_flow(self):
        from app.db import DB

        db = DB(self.data / "app.db")
        head = self.login("9000002@example.edu.cn", "HeadPass1234!")
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")

        # 1) 建活动（带策划案）
        body, ctype = build_multipart(
            {"name": "25秋同期声音乐会", "dept_code": "office",
             "start_date": "2026-11-01", "end_date": "2026-11-01"},
            {"plan": [("策划案.doc", "application/msword", b"PK\x03\x04fake-docx")]})
        status, data, loc, _ = self.raw("POST", "/api/activity", body, ctype, head)
        self.assertEqual(status, 303, data[:300])
        code = loc.rsplit("/", 1)[-1]
        self.assertEqual(len(code), 11)

        # 1.1) 附件齐全才能导出决算材料：先 400，补人员清单/活动通知后 200
        status, data, _, _ = self.raw("GET", f"/expenses/{code}/export", None, None, chair)
        self.assertEqual(status, 400, data[:200])
        self.assertIn("人员清单", data.decode())
        for kind, fname in (("roster", "人员清单.xlsx"), ("notice", "活动通知.pdf")):
            body, ctype = build_multipart(
                {"kind": kind},
                {"file": [(fname, "application/octet-stream",
                           b"PK\x03\x04" + kind.encode())]})
            status, data, _, _ = self.raw(
                "POST", f"/api/activity/{code}/files", body, ctype, chair)
            self.assertEqual(status, 200, data[:300])
        # 附件补齐后仍不能导出：还没有审批通过的报销项
        status, data, _, _ = self.raw("GET", f"/expenses/{code}/export", None, None, chair)
        self.assertEqual(status, 400, data[:200])
        self.assertIn("审批通过", data.decode())

        # 普通成员不能上传活动附件
        body, ctype = build_multipart({"kind": "roster"},
                                      {"file": [("x.pdf", "application/pdf", PDF)]})
        status, data, _, _ = self.raw(
            "POST", f"/api/activity/{code}/files", body, ctype, member)
        self.assertEqual(status, 403, data[:200])

        # 1.4) 详情页金额与筛选
        # 活动列表：详情/修改/归档 三个按钮，修改走弹窗
        status, data, _, _ = self.raw("GET", "/expenses", None, None, chair)
        page = data.decode()
        self.assertIn("修改", page)
        self.assertIn("openEditActivity", page)
        self.assertIn("editActivity", page)
        self.assertIn("PLAN_DATA", page)          # 策划案列表数据
        self.assertIn("FILES_DATA", page)         # 三类附件数据（修改弹窗用）
        self.assertIn('name="plan"', page)        # 可上传/追加策划案
        self.assertIn('name="roster"', page)      # 修改弹窗也能传人员清单
        self.assertIn('name="notice"', page)      # 以及活动通知
        self.assertIn('id="editRosterList"', page)
        self.assertIn('id="editNoticeList"', page)
        self.assertIn("toastWrap", page)          # 悬浮消息容器
        self.assertIn("askConfirm", page)         # 自定义确认弹窗
        self.assertNotIn("confirm(", page)        # 不用浏览器原生确认框

        status, data = self.post_json(
            f"/api/activity/{code}/update",
            {"name": "改名活动", "dept_code": "office",
             "start_date": "2026-11-02", "end_date": "2026-11-03"}, chair)
        self.assertEqual(status, 200, data)
        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, chair)
        self.assertIn("改名活动", data.decode())

        # 负责人没有修改活动的权限
        status, data = self.post_json(
            f"/api/activity/{code}/update",
            {"name": "负责人改名", "dept_code": "office",
             "start_date": "2026-11-01", "end_date": "2026-11-01"}, head)
        self.assertEqual(status, 403, data)

        # 主席团可以通过 multipart 追加策划案
        body, ctype = build_multipart(
            {"name": "25秋同期声音乐会", "dept_code": "office",
             "start_date": "2026-11-01", "end_date": "2026-11-01",
             "remove_plans_csv": ""},
            {"plan": [("追加策划.docx", "application/msword", b"PK\x03\x04more")]})
        status, data, _, _ = self.raw(
            "POST", f"/api/activity/{code}/update", body, ctype, chair)
        self.assertEqual(status, 200, data[:300])
        self.assertIn(b'"ok": true', data)

        # 改回原名，避免影响后续归档确认
        status, data = self.post_json(
            f"/api/activity/{code}/update",
            {"name": "25秋同期声音乐会", "dept_code": "office",
             "start_date": "2026-11-01", "end_date": "2026-11-01"}, chair)
        self.assertEqual(status, 200, data)

        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, chair)
        html = data.decode()
        self.assertIn("返回活动列表", html)
        self.assertIn("已申报金额", html)
        self.assertIn("审批通过金额", html)
        self.assertIn('id="filterStatus"', html)
        self.assertIn('id="filterCat"', html)
        # 活动附件：入口按钮 + 弹窗 + 数据；审批弹窗改成左右两窗格
        self.assertIn("查看活动附件", html)
        self.assertIn('id="actFiles"', html)
        self.assertIn("const ACT_FILES", html)
        self.assertIn("人员清单", html)
        self.assertIn("活动通知", html)
        self.assertIn("ap-grid", html)
        self.assertIn('id="apPv"', html)
        self.assertNotIn("查看活动策划案", html)
        # 活动附件下载链接可用
        afile_id = None
        with db.connect() as _c:
            afile_id = _c.execute(
                "SELECT id FROM activity_file WHERE kind='roster'").fetchone()["id"]
        status, data, _, _ = self.raw("GET", f"/files/afile/{afile_id}",
                                      None, None, chair)
        self.assertEqual(status, 200)
        self.assertTrue(data.startswith(b"PK"))

        # 删除人员清单 → 详情页出现新的缺项提示文案；再补回去
        with db.connect() as _c:
            roster_id = _c.execute(
                "SELECT id FROM activity_file WHERE kind='roster'").fetchone()["id"]
        status, data, _, _ = self.raw(
            "POST", f"/api/activity/{code}/file/{roster_id}/delete",
            b"{}", "application/json", chair)
        self.assertEqual(status, 200, data[:200])
        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, chair)
        page = data.decode()
        self.assertIn("提示：活动附件缺项（缺少人员清单）", page)
        self.assertIn("请在结项前补齐", page)
        body, ctype = build_multipart(
            {"kind": "roster"},
            {"file": [("人员清单.xlsx", "application/vnd.ms-excel", b"PK\x03\x04r")]})
        status, data, _, _ = self.raw(
            "POST", f"/api/activity/{code}/files", body, ctype, chair)
        self.assertEqual(status, 200, data[:200])

        # 1.5) 归档按钮只在列表页，详情页不放
        status, data, _, _ = self.raw("GET", "/expenses", None, None, chair)
        self.assertEqual(status, 200)
        self.assertIn(">归档<", data.decode())
        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, chair)
        self.assertEqual(status, 200)
        self.assertNotIn(">归档<", data.decode())

        # 2) 成员加单项（三类附件）
        body, ctype = build_multipart(
            {"category": "traffic", "summary": "打车去会场", "item_name": "出租车费",
             "amount": "123.45", "quantity": "1",
             "invoice_no": "12345678", "invoice_code": "031002100311",
             "invoice_type": "电子发票", "remit_method": "转卡",
             "public_transfer": "否"},
            {"order": [("order.png", "image/png", PNG)],
             "payment": [("pay.png", "image/png", PNG)],
             "invoice": [("invoice.pdf", "application/pdf", PDF),
                         ("invoice2.pdf", "application/pdf", PDF)]})
        status, data, loc, _ = self.raw(
            "POST", f"/api/expense?activity={code}", body, ctype, member)
        self.assertEqual(status, 303, data[:300])

        # 3) 详情页能看到
        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, head)
        self.assertEqual(status, 200)
        self.assertIn("打车去会场", data.decode())

        # 3.1) 报销项表单：只填总额，不再有单价
        status, data, _, _ = self.raw("GET", f"/expenses/{code}/item/new", None, None, member)
        self.assertEqual(status, 200, data[:200])
        form = data.decode()
        self.assertIn('name="amount"', form)
        self.assertIn("金额（元）", form)
        self.assertIn("购买数量", form)
        self.assertNotIn('name="unit_price"', form)
        self.assertNotIn("单价（元）", form)
        self.assertIn("id=\"amountPreview\"", form)

        # 4) 取 item id 并提交
        from app.db import DB
        db = DB(self.data / "app.db")
        with db.connect() as conn:
            eid = conn.execute(
                "SELECT id FROM expense WHERE activity_id="
                "(SELECT id FROM activity WHERE code=?) ORDER BY id LIMIT 1",
                (code,)).fetchone()["id"]
            file_id = conn.execute(
                "SELECT id FROM expense_file WHERE expense_id=? AND kind='order'",
                (eid,)).fetchone()["id"]

        status, data = self.post_json(f"/api/expense/{eid}/submit", {}, member)
        self.assertEqual(status, 200, data[:200])

        # 5) 两级审批
        status, data = self.post_json(f"/api/expense/{eid}/approve/dept", {}, head)
        self.assertEqual(status, 200, data[:200])
        # 只有部门级通过、主席团还没批时，仍然不能导出
        status, data, _, _ = self.raw("GET", f"/expenses/{code}/export", None, None, chair)
        self.assertEqual(status, 400, data[:200])
        status, data = self.post_json(f"/api/expense/{eid}/approve/chair", {}, chair)
        self.assertEqual(status, 200, data[:200])

        # 5.1) 审批通过后可以导出决算材料（只含已通过的条目）
        status, data, _, _ = self.raw("GET", f"/expenses/{code}/export", None, None, chair)
        self.assertEqual(status, 200, data[:100])
        self.assertTrue(data.startswith(b"PK"))

        # 6) 成员能下载自己的附件；无关成员不能
        status, data, _, _ = self.raw("GET", f"/files/{file_id}", None, None, member)
        self.assertEqual(status, 200)
        self.assertEqual(data, PNG)

        # 7) 归档：名称不符被拒，名称正确通过
        status, data = self.post_json(f"/api/activity/{code}/archive",
                                      {"confirm_name": "错的"}, chair)
        self.assertEqual(status, 4000 - 3600 if False else 400)
        status, data = self.post_json(f"/api/activity/{code}/archive",
                                      {"confirm_name": "25秋同期声音乐会"}, chair)
        self.assertEqual(status, 200, data[:200])

        # 8) 归档后不能再加单项
        body, ctype = build_multipart(
            {"category": "traffic", "summary": "x", "item_name": "x",
             "amount": "10", "quantity": "1",
             "invoice_no": "1", "invoice_code": "2", "invoice_type": "电子发票",
             "remit_method": "转卡", "public_transfer": "否"}, {})
        status, data, _, _ = self.raw(
            "POST", f"/api/expense?activity={code}", body, ctype, member)
        self.assertEqual(status, 400)

    def test_admin_without_email_can_create_activity(self):
        """admin 不绑邮箱/学号：建活动要能用 account:<id> 落库，不能 500。"""
        from app.accounts import ensure_admin_account
        from app.db import DB

        db = DB(self.data / "app.db")
        ensure_admin_account(db, "AdminPass123!")
        body = f"email=admin&password=AdminPass123!".encode()
        status, data, _h, jar = self.raw(
            "POST", "/api/login", body, "application/x-www-form-urlencoded", {})
        self.assertEqual(status, 303, data[:200])
        admin = {"acc": jar["acc"]}

        body, ctype = build_multipart(
            {"name": "管理员建的活动", "dept_code": "activity",
             "start_date": "2026-10-14", "end_date": "2026-12-11"}, {})
        status, data, loc, _ = self.raw("POST", "/api/activity", body, ctype, admin)
        self.assertEqual(status, 303, data[:300])

        with db.connect() as conn:
            row = conn.execute(
                "SELECT created_by FROM activity WHERE name='管理员建的活动'"
            ).fetchone()
        self.assertTrue(row["created_by"])          # 非空
        self.assertTrue(row["created_by"].startswith("account:"))

        # 管理员没有学号，不能提交报销项（要有可读提示，而不是 500）
        code = loc.rsplit("/", 1)[-1]
        body, ctype = build_multipart(
            {"category": "other", "summary": "测试", "item_name": "测试",
             "amount": "10", "quantity": "1", "invoice_no": "1",
             "invoice_code": "2", "invoice_type": "电子发票",
             "remit_method": "转卡", "public_transfer": "否"}, {})
        status, data, _loc, _ = self.raw(
            "POST", f"/api/expense?activity={code}", body, ctype, admin)
        self.assertEqual(status, 400, data[:200])
        self.assertIn("学号", data.decode())

    def test_delete_and_export_rules(self):
        """删除按钮：可编辑/审批中(超管)/已作废(超管)才出现，且永远排最后；
        导出只在已通过后出现（与删除互斥）；提交审核是黑底主按钮。"""
        from app.db import DB

        db = DB(self.data / "app.db")
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        body, ctype = build_multipart(
            {"name": "删除与导出规则活动", "dept_code": "office",
             "start_date": "2026-12-20", "end_date": "2026-12-20"},
            {"plan": [("方案.pdf", "application/pdf", PDF)]})
        status, data, loc, _ = self.raw("POST", "/api/activity", body, ctype, chair)
        self.assertEqual(status, 303, data[:200])
        code = loc.rsplit("/", 1)[-1]

        def add_item(summary):
            body, ctype = build_multipart(
                {"category": "print", "summary": summary, "item_name": summary,
                 "amount": "20.00", "quantity": "1",
                 "invoice_no": "12345678", "invoice_code": "031002100311",
                 "invoice_type": "电子发票", "remit_method": "转卡",
                 "public_transfer": "否"},
                {"order": [("o.png", "image/png", PNG)],
                 "payment": [("p.png", "image/png", PNG)],
                 "invoice": [("i.pdf", "application/pdf", PDF)]})
            st, data, _loc, _ = self.raw(
                "POST", f"/api/expense?activity={code}", body, ctype, member)
            self.assertEqual(st, 303, data[:200])
            with db.connect() as conn:
                return conn.execute(
                    "SELECT id FROM expense WHERE activity_id="
                    "(SELECT id FROM activity WHERE code=?)"
                    " ORDER BY id DESC LIMIT 1", (code,)).fetchone()["id"]

        # 编辑中：申请人看到「提交审核（黑底）+ 删除（最后）」，没有导出
        e1 = add_item("编辑中待删")
        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, member)
        page = data.decode()
        self.assertIn("class='small primary' onclick=\"submitIt(%d)\"" % e1, page)
        self.assertIn(f"deleteIt({e1})", page)
        self.assertNotIn(f"/item/{e1}/export", page)
        self.assertLess(page.index(f"submitIt({e1})"), page.index(f"deleteIt({e1})"))

        # 审批中：申请人没有删除；主席团有「去审批」+「删除（最后）」
        status, data, _, _ = self.raw(
            "POST", f"/api/expense/{e1}/submit", b"{}", "application/json", member)
        self.assertEqual(status, 200, data[:200])
        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, member)
        page = data.decode()
        self.assertNotIn(f"deleteIt({e1})", page)
        self.assertNotIn(f"/item/{e1}/export", page)
        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, chair)
        page = data.decode()
        self.assertIn(f"openApprove({e1})", page)
        self.assertIn(f"deleteIt({e1})", page)
        self.assertNotIn(f"/item/{e1}/export", page)
        self.assertLess(page.index(f"openApprove({e1})"), page.index(f"deleteIt({e1})"))

        # 审批通过：出现「导出」，没有「删除」；删除接口被拒
        status, data = self.post_json(f"/api/expense/{e1}/approve/dept", {}, chair)
        self.assertEqual(status, 200, data[:200])
        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, chair)
        page = data.decode()
        self.assertIn(f"/item/{e1}/export", page)
        self.assertNotIn(f"deleteIt({e1})", page)
        status, data = self.post_json(f"/api/expense/{e1}/delete", {}, chair)
        self.assertEqual(status, 400, data[:200])
        self.assertIn("作废", data.decode())
        status, data, _, _ = self.raw(
            "GET", f"/expenses/{code}/item/{e1}/export", None, None, chair)
        self.assertEqual(status, 200, data[:80])
        self.assertTrue(data.startswith(b"PK"))

        # 编辑中的报销项不能导出（接口层也挡住）
        e2 = add_item("未通过不能导出")
        status, data, _, _ = self.raw(
            "GET", f"/expenses/{code}/item/{e2}/export", None, None, chair)
        self.assertEqual(status, 400, data[:120])
        self.assertIn("审批通过", data.decode())

        # 申请人可以删除自己的编辑中报销项
        status, data = self.post_json(f"/api/expense/{e2}/delete", {}, member)
        self.assertEqual(status, 200, data[:200])
        with db.connect() as conn:
            self.assertIsNone(conn.execute(
                "SELECT id FROM expense WHERE id=?", (e2,)).fetchone())

        # 作废后：申请人不能删，主席团可以
        e3 = add_item("作废后删除")
        status, data = self.post_json(f"/api/expense/{e3}/submit", {}, member)
        self.assertEqual(status, 200, data[:200])
        status, data = self.post_json(f"/api/expense/{e3}/approve/dept", {}, chair)
        self.assertEqual(status, 200, data[:200])
        status, data = self.post_json(
            f"/api/expense/{e3}/void", {"reason": "测试作废"}, chair)
        self.assertEqual(status, 200, data[:200])
        status, data = self.post_json(f"/api/expense/{e3}/delete", {}, member)
        self.assertEqual(status, 400, data[:200])
        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, chair)
        self.assertIn(f"deleteIt({e3})", data.decode())
        status, data = self.post_json(f"/api/expense/{e3}/delete", {}, chair)
        self.assertEqual(status, 200, data[:200])

    def test_view_detail_permission_and_preview_nav(self):
        """已通过的报销项可「查看详情」，但只有申请人/本部门负责人/主席团能看。"""
        from app.db import DB

        db = DB(self.data / "app.db")
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        body, ctype = build_multipart(
            {"name": "查看详情权限活动", "dept_code": "office",
             "start_date": "2026-12-05", "end_date": "2026-12-05"},
            {"plan": [("方案.pdf", "application/pdf", PDF)]})
        status, data, loc, _ = self.raw("POST", "/api/activity", body, ctype, chair)
        self.assertEqual(status, 303, data[:200])
        code = loc.rsplit("/", 1)[-1]

        body, ctype = build_multipart(
            {"category": "print", "summary": "查看详情权限测试", "item_name": "权限测试物料",
             "amount": "66.00", "quantity": "2",
             "invoice_no": "12345678", "invoice_code": "031002100311",
             "invoice_type": "电子发票", "remit_method": "转卡",
             "public_transfer": "否"},
            {"order": [("o1.png", "image/png", PNG), ("o2.png", "image/png", PNG)],
             "payment": [("p.png", "image/png", PNG)],
             "invoice": [("i.pdf", "application/pdf", PDF)]})
        status, data, loc, _ = self.raw(
            "POST", f"/api/expense?activity={code}", body, ctype, member)
        self.assertEqual(status, 303, data[:200])
        with db.connect() as conn:
            eid = conn.execute(
                "SELECT id FROM expense WHERE activity_id="
                "(SELECT id FROM activity WHERE code=?)", (code,)).fetchone()["id"]
        status, data, _, _ = self.raw(
            "POST", f"/api/expense/{eid}/submit", b"{}", "application/json", member)
        self.assertEqual(status, 200, data[:200])
        status, data = self.post_json(f"/api/expense/{eid}/approve/dept", {}, chair)
        self.assertEqual(status, 200, data[:200])

        # 申请人：有「查看详情」，且预览带上一项/下一项
        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, member)
        page = data.decode()
        self.assertIn("查看详情", page)
        self.assertIn(f"openView({eid})", page)
        self.assertIn("const PREVIEW", page)
        self.assertIn("pvPrev", page)
        self.assertIn("pvNext", page)
        self.assertIn("查看上一项", page)
        self.assertIn("查看下一项", page)

        # 主席团：也能看
        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, chair)
        self.assertIn(f"openView({eid})", data.decode())

        # 其他部门负责人：看不到「查看详情」，也不给预览数据、附件按钮变灰
        other = self.login("9000003@example.edu.cn", "Head2Pass1234!")
        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, other)
        other_page = data.decode()
        self.assertNotIn(f"openView({eid})", other_page)
        self.assertNotIn('"item_name": "权限测试物料"', other_page)   # 详情数据不下发
        with db.connect() as conn:
            fid = conn.execute(
                "SELECT id FROM expense_file WHERE expense_id=? AND kind='order'",
                (eid,)).fetchone()["id"]
        self.assertNotIn(f"previewFile({fid})", other_page)
        # 附件接口也拦住
        status, data, _, _ = self.raw("GET", f"/files/{fid}", None, None, other)
        self.assertEqual(status, 403, data[:120])
        status, data, _, _ = self.raw("GET", f"/files/{fid}", None, None, member)
        self.assertEqual(status, 200)
        status, data, _, _ = self.raw("GET", f"/files/{fid}", None, None, chair)
        self.assertEqual(status, 200)

    def test_member_cannot_create_activity(self):
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        status, data, _, _ = self.raw("GET", "/expenses/new", None, None, member)
        self.assertEqual(status, 303)

    def test_reject_reason_only_on_edit_page(self):
        """打回原因不进详情页表格（只显示「已打回」），编辑页能看到；改完可再提交。"""
        from app.db import DB

        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        body, ctype = build_multipart(
            {"name": "打回流程活动", "dept_code": "office",
             "start_date": "2026-12-01", "end_date": "2026-12-01"},
            {"plan": [("方案.pdf", "application/pdf", PDF)]})
        status, data, loc, _ = self.raw("POST", "/api/activity", body, ctype, chair)
        self.assertEqual(status, 303, data[:200])
        code = loc.rsplit("/", 1)[-1]

        body, ctype = build_multipart(
            {"category": "traffic", "summary": "打车", "item_name": "出租车费",
             "amount": "88.00", "quantity": "1",
             "invoice_no": "12345678", "invoice_code": "031002100311",
             "invoice_type": "电子发票", "remit_method": "转卡",
             "public_transfer": "否"},
            {"order": [("o.png", "image/png", PNG)],
             "payment": [("p.png", "image/png", PNG)],
             "invoice": [("i.pdf", "application/pdf", PDF)]})
        status, data, loc, _ = self.raw(
            "POST", f"/api/expense?activity={code}", body, ctype, member)
        self.assertEqual(status, 303, data[:200])
        db = DB(self.data / "app.db")
        with db.connect() as conn:
            eid = conn.execute(
                "SELECT id FROM expense WHERE activity_id="
                "(SELECT id FROM activity WHERE code=?)", (code,)).fetchone()["id"]

        status, data, _, _ = self.raw(
            "POST", f"/api/expense/{eid}/submit", b"{}", "application/json", member)
        self.assertEqual(status, 200, data[:200])
        status, data = self.post_json(
            f"/api/expense/{eid}/reject/chair", {"reason": "发票抬头不对"}, chair)
        self.assertEqual(status, 200, data[:200])

        # 详情页：只有「已打回」，看不到原因
        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, chair)
        page = data.decode()
        self.assertIn("已打回", page)
        self.assertNotIn("发票抬头不对", page)

        # 编辑页：能看到打回原因
        status, data, _, _ = self.raw(
            "GET", f"/expenses/{code}/item/{eid}", None, None, member)
        self.assertEqual(status, 200, data[:200])
        edit = data.decode()
        self.assertIn("发票抬头不对", edit)
        self.assertIn("打回原因", edit)

        # 其他部门的负责人不能编辑（页面 403、接口 400），也没有「编辑」按钮
        other = self.login("9000003@example.edu.cn", "Head2Pass1234!")
        status, data, _, _ = self.raw(
            "GET", f"/expenses/{code}/item/{eid}", None, None, other)
        self.assertEqual(status, 403, data[:200])
        self.assertIn("只能由申请人本人", data.decode())
        status, data = self.post_json(
            f"/api/expense/{eid}/submit", {}, other)
        self.assertEqual(status, 400, data[:200])
        status, data, _, _ = self.raw("GET", f"/expenses/{code}", None, None, other)
        listed = data.decode()
        self.assertNotIn(f"submitIt({eid})", listed)
        self.assertNotIn(f"/expenses/{code}/item/{eid}'", listed)

        # 改完再提交 → 回到审批中；两级审批后通过
        body, ctype = build_multipart(
            {"category": "traffic", "summary": "打车（改）", "item_name": "出租车费",
             "amount": "88.00", "quantity": "1",
             "invoice_no": "12345678", "invoice_code": "031002100311",
             "invoice_type": "电子发票", "remit_method": "转卡",
             "public_transfer": "否",
             "remove_files": ""}, {})
        status, data, loc, _ = self.raw(
            "POST", f"/api/expense/{eid}", body, ctype, member)
        self.assertEqual(status, 303, data[:200])
        status, data, _, _ = self.raw(
            "POST", f"/api/expense/{eid}/submit", b"{}", "application/json", member)
        self.assertEqual(status, 200, data[:200])
        status, data = self.post_json(f"/api/expense/{eid}/approve/dept", {}, chair)
        self.assertEqual(status, 200, data[:200])
        # 主席团审批部门级时会自动完成两级
        with db.connect() as conn:
            row = conn.execute("SELECT status FROM expense WHERE id=?",
                               (eid,)).fetchone()
        self.assertEqual(row["status"], "approved")


if __name__ == "__main__":
    unittest.main()
