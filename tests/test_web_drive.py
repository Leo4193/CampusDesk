"""部门云盘 HTTP 端到端测试：可见范围、上传、文件夹、移动、删除、下载。"""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import zipfile
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PORT = 18121
KEY_HEX = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"
sys.path.insert(0, str(ROOT))

from tests.test_web_expenses import build_multipart  # noqa: E402

PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


class DriveFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = Path(tempfile.mkdtemp(prefix="campusdesk-drive-"))
        cls._sessions: dict = {}
        from app import config
        from app.accounts import create_account, mark_email_verified, set_password
        from app.db import DB

        db = DB(cls.data / "app.db")
        with db.tx() as conn:
            conn.execute("INSERT INTO census(round_no, started_at, started_by)"
                         " VALUES(1,'2026-11-01 00:00:00','admin')")
        cls.member_id = create_account(db, email="9000001@example.edu.cn",
                                       display_name="张三", role=config.ROLE_MEMBER,
                                       dept_code="office",
                                       dept_full="综合事务部")
        cls.head_id = create_account(db, email="9000002@example.edu.cn",
                                     display_name="李负责人", role=config.ROLE_HEAD,
                                     dept_code="office",
                                     dept_full="综合事务部")
        cls.head2_id = create_account(db, email="9000003@example.edu.cn",
                                      display_name="王负责人", role=config.ROLE_HEAD,
                                      dept_code="study",
                                      dept_full="学习发展部")
        cls.chair_id = create_account(db, email="9000019@example.edu.cn",
                                      display_name="陈主席",
                                      role=config.ROLE_PRESIDIUM, dept_code="office")
        for aid, pw in ((cls.member_id, "MemberPass123!"),
                        (cls.head_id, "HeadPass1234!"),
                        (cls.head2_id, "Head2Pass1234!"),
                        (cls.chair_id, "ChairPass123!")):
            mark_email_verified(db, aid, 1)
            set_password(db, aid, pw)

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
        except Exception:  # noqa: BLE001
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
        jar = dict(cookies or {})
        for k, v in resp.getheaders():
            if k.lower() == "set-cookie":
                name, val = v.split(";")[0].split("=", 1)
                jar[name] = val
        conn.close()
        return resp.status, data, dict(resp.getheaders()), jar

    @classmethod
    def login(cls, email, password):
        key = (email, password)
        if key in cls._sessions:
            return cls._sessions[key]
        body = f"email={email}&password={password}".encode()
        status, data, _h, jar = cls.raw(
            "POST", "/api/login", body,
            "application/x-www-form-urlencoded", {})
        assert status == 303, data[:200]
        cls._sessions[key] = {"acc": jar["acc"]}
        return cls._sessions[key]

    def db(self):
        from app.db import DB
        return DB(self.data / "app.db")

    def item_id(self, dept, name):
        with self.db().connect() as conn:
            row = conn.execute(
                "SELECT id FROM drive_item WHERE dept_code=? AND name=?"
                " ORDER BY id DESC LIMIT 1", (dept, name)).fetchone()
        return row["id"] if row else None

    def upload(self, cookies, name, data=b"hello", dept="office", path=None,
               parent=None):
        from urllib.parse import quote
        q = f"?dept={dept}"
        if path:
            q += "&path=" + quote(path)
        if parent:
            q += "&parent=" + str(parent)
        body, ctype = build_multipart({}, {"file": [(name, "application/octet-stream",
                                                     data)]})
        return self.raw("POST", "/api/drive/upload" + q, body, ctype, cookies)

    # ---------------------------------------------------------------- 可见范围
    def test_index_scope(self):
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        head2 = self.login("9000003@example.edu.cn", "Head2Pass1234!")
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")

        status, data, _h, _ = self.raw("GET", "/drive", cookies=member)
        page = data.decode()
        self.assertEqual(status, 200)
        self.assertIn("/drive/office", page)
        self.assertNotIn("/drive/study", page)          # 只能看到自己部门
        self.assertIn("部门云盘", page)

        status, data, _h, _ = self.raw("GET", "/drive", cookies=chair)
        page = data.decode()
        for code in ("office", "study", "media", "public", "rights", "activity"):
            self.assertIn(f"/drive/{code}", page)        # 超级管理员看到六个

        status, data, _h, _ = self.raw("GET", "/drive/study", cookies=member)
        self.assertEqual(status, 403)
        status, data, _h, _ = self.raw("GET", "/drive/study", cookies=head2)
        self.assertEqual(status, 200)
        status, _d, _h, _ = self.raw("GET", "/drive/study", cookies=chair)
        self.assertEqual(status, 200)

    # ---------------------------------------------------------------- 上传 / 文件夹
    def test_upload_folder_and_nested_path(self):
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        status, data, _h, _ = self.upload(member, "任意格式.xyz", b"raw-bytes")
        self.assertEqual(status, 200, data[:200])
        status, data, _h, _ = self.upload(member, "报告.pdf", PDF)
        self.assertEqual(status, 200, data[:200])
        status, data, _h, _ = self.upload(member, "跨部门.pdf", PDF, dept="study")
        self.assertEqual(status, 400, data[:200])       # 只能传本部门

        # 新建文件夹 + 重名
        body = json.dumps({"dept": "office", "parent": None, "name": "2026 交接"})
        status, data, _h, _ = self.raw("POST", "/api/drive/folder", body.encode(),
                                       "application/json", member)
        self.assertEqual(status, 200, data[:200])
        status, data, _h, _ = self.raw("POST", "/api/drive/folder", body.encode(),
                                       "application/json", member)
        self.assertEqual(status, 400)
        self.assertIn("同名", data.decode())

        # 按相对路径上传（整个文件夹上传时前端逐文件带 path）
        status, data, _h, _ = self.upload(member, "纪要.docx", b"docx-bytes",
                                          path="交接/2025")
        self.assertEqual(status, 200, data[:200])
        with self.db().connect() as conn:
            dirs = [r["name"] for r in conn.execute(
                "SELECT name FROM drive_item WHERE dept_code='office'"
                " AND kind='folder' ORDER BY id")]
        self.assertIn("交接", dirs)
        self.assertIn("2025", dirs)
        self.assertEqual(self.item_id("office", "纪要.docx") is not None, True)

        # 页面能看到文件与文件夹；「交接」里能看到「2025」和文件
        status, data, _h, _ = self.raw("GET", "/drive/office", cookies=member)
        page = data.decode()
        self.assertEqual(status, 200)
        self.assertIn("2026 交接", page)
        self.assertIn("报告.pdf", page)
        self.assertIn("任意格式.xyz", page)
        root_folder = self.item_id("office", "交接")
        self.assertIn(f"/drive/office?folder={root_folder}", page)
        status, data, _h, _ = self.raw(
            "GET", f"/drive/office?folder={root_folder}", cookies=member)
        inner = data.decode()
        self.assertIn("2025", inner)
        sub_folder = self.item_id("office", "2025")
        status, data, _h, _ = self.raw(
            "GET", f"/drive/office?folder={sub_folder}", cookies=member)
        self.assertIn("纪要.docx", data.decode())

    def test_name_with_quote_is_escaped(self):
        """文件名里有单引号时，onclick 里必须走 JSON 字符串，不能拼坏 JS。"""
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        status, data, _h, _ = self.upload(member, "张's.txt", b"quote")
        self.assertEqual(status, 200, data[:200])
        status, data, _h, _ = self.raw("GET", "/drive/office", cookies=member)
        page = data.decode()
        self.assertIn("&quot;", page)
        self.assertNotIn("'张's.txt'", page)

    # ---------------------------------------------------------------- 移动
    def test_move_into_folder(self):
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        body = json.dumps({"dept": "office", "parent": None, "name": "待归档"}).encode()
        self.raw("POST", "/api/drive/folder", body, "application/json", member)
        folder = self.item_id("office", "待归档")
        self.upload(member, "移动我.txt", b"move-me")
        item = self.item_id("office", "移动我.txt")
        body = json.dumps({"dept": "office", "id": item, "parent": folder})
        status, data, _h, _ = self.raw("POST", "/api/drive/move", body.encode(),
                                       "application/json", member)
        self.assertEqual(status, 200, data[:200])
        with self.db().connect() as conn:
            row = conn.execute("SELECT parent_id FROM drive_item WHERE id=?",
                               (item,)).fetchone()
        self.assertEqual(row["parent_id"], folder)

    def test_rename_open_to_all(self):
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        head2 = self.login("9000003@example.edu.cn", "Head2Pass1234!")
        self.upload(member, "改名前.txt", b"rename-me")
        item = self.item_id("office", "改名前.txt")
        body = json.dumps({"dept": "office", "id": item, "name": "改名后.txt"})
        status, data, _h, _ = self.raw("POST", "/api/drive/rename", body.encode(),
                                       "application/json", member)
        self.assertEqual(status, 200, data[:200])
        self.assertIsNotNone(self.item_id("office", "改名后.txt"))
        # 只传主名，服务端自动补回原扩展名
        body = json.dumps({"dept": "office", "id": item, "name": "只改主名"})
        status, data, _h, _ = self.raw("POST", "/api/drive/rename", body.encode(),
                                       "application/json", member)
        self.assertEqual(status, 200, data[:200])
        self.assertIsNotNone(self.item_id("office", "只改主名.txt"))
        status, data, _h, _ = self.raw("GET", "/drive/office", cookies=member)
        page = data.decode()
        self.assertIn("只改主名.txt", page)
        self.assertIn("重命名", page)          # 所有人都有按钮
        # 别的部门不能改
        body = json.dumps({"dept": "office", "id": item, "name": "越权.txt"})
        status, _d, _h, _ = self.raw("POST", "/api/drive/rename", body.encode(),
                                     "application/json", head2)
        self.assertEqual(status, 400)
        # 重名拒绝
        self.upload(member, "另一个.txt", b"x")
        body = json.dumps({"dept": "office", "id": item, "name": "另一个.txt"})
        status, _d, _h, _ = self.raw("POST", "/api/drive/rename", body.encode(),
                                     "application/json", member)
        self.assertEqual(status, 400)

    # ---------------------------------------------------------------- 删除
    def test_delete_permissions(self):
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        head = self.login("9000002@example.edu.cn", "HeadPass1234!")
        head2 = self.login("9000003@example.edu.cn", "Head2Pass1234!")
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")

        self.upload(member, "待删除.txt", b"bye")
        item = self.item_id("office", "待删除.txt")
        body = json.dumps({"dept": "office", "id": item}).encode()
        status, data, _h, _ = self.raw("POST", "/api/drive/delete", body,
                                       "application/json", member)
        self.assertEqual(status, 400)
        self.assertIn("管理员", data.decode())
        status, data, _h, _ = self.raw("POST", "/api/drive/delete", body,
                                       "application/json", head2)   # 别的部门
        self.assertEqual(status, 400)
        status, data, _h, _ = self.raw("POST", "/api/drive/delete", body,
                                       "application/json", head)
        self.assertEqual(status, 200, data[:200])
        self.assertIsNone(self.item_id("office", "待删除.txt"))

        # 超级管理员可删别的部门（递归）
        self.upload(head2, "学习文件.txt", b"x", dept="study")
        body = json.dumps({"dept": "study", "parent": None, "name": "学习旧档"}).encode()
        self.raw("POST", "/api/drive/folder", body, "application/json", chair)
        folder = self.item_id("study", "学习旧档")
        body = json.dumps({"dept": "study", "id": folder}).encode()
        status, data, _h, _ = self.raw("POST", "/api/drive/delete", body,
                                       "application/json", chair)
        self.assertEqual(status, 200, data[:200])

    # ---------------------------------------------------------------- 下载 / 批量
    def test_download_and_zip(self):
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        head2 = self.login("9000003@example.edu.cn", "Head2Pass1234!")
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")

        self.upload(member, "下载我.pdf", PDF)
        file_id = self.item_id("office", "下载我.pdf")
        status, data, headers, _ = self.raw("GET", f"/drive/file/{file_id}",
                                            cookies=member)
        self.assertEqual(status, 200)
        self.assertTrue(headers.get("Content-Disposition", "").startswith("inline"))
        self.assertEqual(headers.get("X-Content-Type-Options"), "nosniff")
        status, data, headers, _ = self.raw("GET", f"/drive/file/{file_id}?download=1",
                                            cookies=member)
        self.assertTrue(headers.get("Content-Disposition", "").startswith("attachment"))
        # 跨部门不能下载
        status, _d, _h, _ = self.raw("GET", f"/drive/file/{file_id}", cookies=head2)
        self.assertEqual(status, 403)
        # 跨部门也不能预览
        status, _d, _h, _ = self.raw("GET", f"/drive/preview/{file_id}",
                                     cookies=head2)
        self.assertEqual(status, 403)
        status, _d, _h, _ = self.raw("GET", "/drive/preview/999999", cookies=member)
        self.assertEqual(status, 404)

        # 批量下载：选一个文件 + 一个文件夹
        self.upload(member, "批量.txt", b"batch-content")
        txt_id = self.item_id("office", "批量.txt")
        body = json.dumps({"dept": "office", "parent": None, "name": "打包目录"}).encode()
        self.raw("POST", "/api/drive/folder", body, "application/json", member)
        folder = self.item_id("office", "打包目录")
        self.upload(member, "内层.txt", b"inner", path="打包目录")
        status, data, headers, _ = self.raw(
            "GET", f"/drive/zip?dept=office&ids={txt_id},{folder}", cookies=member)
        self.assertEqual(status, 200, data[:80])
        self.assertTrue(data.startswith(b"PK"))
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = sorted(zf.namelist())
        self.assertIn("批量.txt", names)
        self.assertIn("打包目录/内层.txt", names)
        # 跨部门不能打包
        status, _d, _h, _ = self.raw(
            "GET", f"/drive/zip?dept=study&ids={txt_id}", cookies=chair)
        self.assertEqual(status, 400)


if __name__ == "__main__":
    unittest.main()
