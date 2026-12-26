"""工作日历 HTTP 测试：页面渲染、开学日、新建/编辑/删除、子工作、文件关联。"""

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
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
PORT = 18131
KEY_HEX = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"
sys.path.insert(0, str(ROOT))

from tests.test_web_expenses import build_multipart  # noqa: E402


class CalendarFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = Path(tempfile.mkdtemp(prefix="campusdesk-cal-"))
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

    def post(self, cookies, path, payload):
        return self.raw("POST", path, json.dumps(payload).encode(),
                        "application/json", cookies)

    def term_key(self):
        from app import workcal
        sy, season = workcal.current_term()
        return f"{sy}:{season}"

    # ---------------------------------------------------------------- 页面
    def test_page_and_sidebar(self):
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        head2 = self.login("9000003@example.edu.cn", "Head2Pass1234!")

        status, data, _h, _ = self.raw("GET", "/drive/office", cookies=member)
        page = data.decode()
        self.assertEqual(status, 200)
        self.assertIn("工作日历", page)
        self.assertIn("/drive/office/calendar", page)

        status, data, _h, _ = self.raw("GET", "/drive/office/calendar",
                                       cookies=member)
        page = data.decode()
        self.assertEqual(status, 200, page[:200])
        self.assertIn("预备周", page)
        self.assertIn("16", page)
        self.assertIn("当前学期：", page)
        self.assertIn("id=\"calData\"", page)
        for token in ("__DATA__", "__BARS__", "__ROW__"):
            self.assertNotIn(token, page)
        # 跨部门拒绝
        status, _d, _h, _ = self.raw("GET", "/drive/office/calendar", cookies=head2)
        self.assertEqual(status, 403)
        # 未登录跳登录
        status, _d, headers, _ = self.raw("GET", "/drive/office/calendar")
        self.assertEqual(status, 303)
        self.assertIn("/login", headers.get("Location", ""))

        # 主席团能看到「设置开学日」，普通成员看不到按钮（display:none）
        status, data, _h, _ = self.raw("GET", "/drive/office/calendar", cookies=chair)
        self.assertIn("设置开学日", data.decode())

    # ---------------------------------------------------------------- 学期
    def test_set_term_and_weeks(self):
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        member = self.login("9000001@example.edu.cn", "MemberPass123!")

        # 非周一拒绝
        status, data, _h, _ = self.post(chair, "/api/calendar/term",
                                        {"term": self.term_key(),
                                         "start_date": "2026-09-01"})
        self.assertEqual(status, 400)
        self.assertIn("周一", data.decode())
        # 普通成员拒绝
        status, data, _h, _ = self.post(member, "/api/calendar/term",
                                        {"term": self.term_key(),
                                         "start_date": "2026-08-31"})
        self.assertEqual(status, 400)
        # 主席团成功
        status, data, _h, _ = self.post(chair, "/api/calendar/term",
                                        {"term": self.term_key(),
                                         "start_date": "2026-09-14"})
        self.assertEqual(status, 200, data[:200])
        status, data, _h, _ = self.raw("GET", "/drive/office/calendar",
                                       cookies=member)
        page = data.decode()
        # 开学日 = 第 1 教学周周一（09-14）；预备周日期往前推两周
        self.assertIn("预备周 1", page)
        self.assertIn("08/31–09/06", page)      # 预备周 1
        self.assertIn("09/07–09/13", page)      # 预备周 2
        self.assertIn("09/14–09/20", page)      # 第 1 周

    # ---------------------------------------------------------------- 工作
    def test_work_crud_and_visibility(self):
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        head = self.login("9000002@example.edu.cn", "HeadPass1234!")
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")

        # 普通成员不能新建
        status, data, _h, _ = self.post(member, "/api/calendar/work", {
            "term": self.term_key(), "kind": "daily", "title": "成员越权",
            "visibility": "all", "weeks": [0], "host_dept": "office"})
        self.assertEqual(status, 400)

        status, data, _h, _ = self.post(head, "/api/calendar/work", {
            "term": self.term_key(), "kind": "daily", "title": "每周例会",
            "owner": "综合", "visibility": "all", "weeks": [2, 3, 4, 5, 6],
            "host_dept": "office", "note": "周一下午"})
        self.assertEqual(status, 200, data[:200])
        work_id = json.loads(data)["id"]

        status, data, _h, _ = self.raw("GET", "/drive/office/calendar",
                                       cookies=member)
        self.assertIn("每周例会", data.decode())

        # 普通成员不能建仅管理员可见
        status, data, _h, _ = self.post(member, "/api/calendar/work", {
            "term": self.term_key(), "kind": "daily", "title": "内部",
            "visibility": "admin", "weeks": [0, 1], "host_dept": "office"})
        self.assertEqual(status, 400)
        # 负责人可以
        status, data, _h, _ = self.post(head, "/api/calendar/work", {
            "term": self.term_key(), "kind": "event", "title": "内部活动",
            "visibility": "admin", "weeks": [0, 1, 2, 3], "host_dept": "office"})
        self.assertEqual(status, 200, data[:200])
        admin_id = json.loads(data)["id"]

        # 普通成员看不到 admin 条目
        status, data, _h, _ = self.raw("GET", "/drive/office/calendar",
                                       cookies=member)
        self.assertNotIn("内部活动", data.decode())
        status, data, _h, _ = self.raw("GET", "/drive/office/calendar",
                                       cookies=head)
        self.assertIn("内部活动", data.decode())

        # 编辑：创建人可以
        status, data, _h, _ = self.post(head, "/api/calendar/work/update", {
            "id": work_id, "title": "每周例会（改）", "kind": "daily",
            "visibility": "all", "weeks": [3, 4, 5, 6, 7]})
        self.assertEqual(status, 200, data[:200])
        # 改别人的不行
        status, data, _h, _ = self.post(member, "/api/calendar/work/update", {
            "id": admin_id, "title": "篡改", "kind": "event",
            "visibility": "admin", "weeks": [0, 1, 2, 3], "host_dept": "office"})
        self.assertEqual(status, 400)

        # 子工作
        status, data, _h, _ = self.post(head, "/api/calendar/work", {
            "term": self.term_key(), "kind": "daily", "title": "子任务",
            "visibility": "all", "weeks": [3, 4], "parent": work_id})
        self.assertEqual(status, 200, data[:200])
        child_id = json.loads(data)["id"]
        status, data, _h, _ = self.raw("GET", "/drive/office/calendar",
                                       cookies=member)
        self.assertIn("子任务", data.decode())
        # 孙工作拒绝
        status, data, _h, _ = self.post(head, "/api/calendar/work", {
            "term": self.term_key(), "kind": "daily", "title": "孙任务",
            "visibility": "all", "weeks": [3, 4], "parent": child_id})
        self.assertEqual(status, 400)

        # 负责人不能删除
        status, data, _h, _ = self.post(head, "/api/calendar/work/delete",
                                        {"id": work_id})
        self.assertEqual(status, 400)
        self.assertIn("主席团", data.decode())
        # 主席团删除会带走子工作
        status, data, _h, _ = self.post(chair, "/api/calendar/work/delete",
                                        {"id": work_id})
        self.assertEqual(status, 200, data[:200])
        self.assertEqual(json.loads(data)["deleted"], 2)
        status, data, _h, _ = self.raw("GET", "/drive/office/calendar",
                                       cookies=member)
        page = data.decode()
        self.assertNotIn("子任务", page)
        self.assertNotIn("每周例会（改）", page)

    def test_season_shared_across_years(self):
        """今年春季 = 明年春季；秋季独立，不混在一起。"""
        head = self.login("9000002@example.edu.cn", "HeadPass1234!")
        # 春季数据
        status, data, _h, _ = self.post(head, "/api/calendar/work", {
            "term": "2025-2026:spring", "kind": "daily", "title": "春季专属",
            "visibility": "all", "weeks": [1, 2], "host_dept": "office"})
        self.assertEqual(status, 200, data[:200])
        # 秋季数据
        status, data, _h, _ = self.post(head, "/api/calendar/work", {
            "term": self.term_key(), "kind": "daily", "title": "秋季专属",
            "visibility": "all", "weeks": [1, 2], "host_dept": "office"})
        self.assertEqual(status, 200, data[:200])

        def page_of(key):
            status, data, _h, _ = self.raw(
                "GET", f"/drive/office/calendar?term={key}", cookies=head)
            self.assertEqual(status, 200)
            return data.decode()

        # 两个不同学年的春季学期看到同一套春季数据
        for key in ("2025-2026:spring", "2026-2027:spring"):
            page = page_of(key)
            self.assertIn("春季专属", page)
            self.assertNotIn("秋季专属", page)
        # 秋季只看到秋季数据
        page = page_of(self.term_key())
        self.assertIn("秋季专属", page)
        self.assertNotIn("春季专属", page)

    # ---------------------------------------------------------------- 多部门 / 通知
    def test_multi_dept_and_notice(self):
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        head2 = self.login("9000003@example.edu.cn", "Head2Pass1234!")

        head = self.login("9000002@example.edu.cn", "HeadPass1234!")
        # 综合主办 + 学习参与
        status, data, _h, _ = self.post(head, "/api/calendar/work", {
            "term": self.term_key(), "kind": "daily", "title": "联合招新",
            "visibility": "all", "weeks": [2, 4, 6], "host_dept": "office",
            "participants": ["study"]})
        self.assertEqual(status, 200, data[:200])
        # 参与部门也能看到
        status, data, _h, _ = self.raw("GET", "/drive/study/calendar",
                                       cookies=head2)
        self.assertIn("联合招新", data.decode())
        # 无关部门看不到
        status, data, _h, _ = self.raw("GET", "/drive/public/calendar",
                                       cookies=chair)
        self.assertNotIn("联合招新", data.decode())
        # 日常工作多选周：页面上出现多个独立色带
        status, data, _h, _ = self.raw("GET", "/drive/office/calendar",
                                       cookies=member)
        page = data.decode()
        self.assertGreaterEqual(page.count("联合招新"), 3)

        # 通知：普通成员不能发
        status, data, _h, _ = self.post(member, "/api/calendar/notice",
                                        {"term": self.term_key(),
                                         "body": "催一下"})
        self.assertEqual(status, 400)
        status, data, _h, _ = self.post(chair, "/api/calendar/notice",
                                        {"term": self.term_key(),
                                         "body": "请本周完成节目征集",
                                         "depts": ["office", "study"]})
        self.assertEqual(status, 200, data[:200])
        status, data, _h, _ = self.raw("GET", "/drive/office/calendar",
                                       cookies=member)
        self.assertIn("请本周完成节目征集", data.decode())
        # 多选里的学习也能看到
        status, data, _h, _ = self.raw("GET", "/drive/study/calendar",
                                       cookies=head2)
        self.assertIn("请本周完成节目征集", data.decode())
        # 未投送的部门看不到
        status, data, _h, _ = self.raw("GET", "/drive/public/calendar",
                                       cookies=chair)
        self.assertNotIn("请本周完成节目征集", data.decode())

    # ---------------------------------------------------------------- 桌面自选
    def test_pin_desktop_works(self):
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        head = self.login("9000002@example.edu.cn", "HeadPass1234!")

        status, data, _h, _ = self.post(head, "/api/calendar/work", {
            "term": self.term_key(), "kind": "daily", "title": "桌面工作A",
            "visibility": "all", "weeks": [1, 2], "host_dept": "office"})
        self.assertEqual(status, 200, data[:200])
        a = json.loads(data)["id"]

        # 主席团默认桌面为空（不自动放综合的工作）
        status, data, _h, _ = self.raw("GET", "/home", cookies=chair)
        page = data.decode()
        self.assertIn("已选 0/10 项", page)
        self.assertIn("还没有选择要展示的工作", page)
        self.assertIn("选择工作", page)

        # 普通成员不能自选
        status, data, _h, _ = self.post(head, "/api/calendar/pin", {"ids": [a]})
        self.assertEqual(status, 400)

        # 主席团自选后出现在桌面
        status, data, _h, _ = self.post(chair, "/api/calendar/pin", {"ids": [a]})
        self.assertEqual(status, 200, data[:200])
        status, data, _h, _ = self.raw("GET", "/home", cookies=chair)
        page = data.decode()
        self.assertIn("已选 1/10 项", page)
        # 桌面容器里出现该项（hc-bar 带标题）
        self.assertIn("title='桌面工作A'", page)

        # 清空
        status, data, _h, _ = self.post(chair, "/api/calendar/pin", {"ids": []})
        self.assertEqual(status, 200, data[:200])
        status, data, _h, _ = self.raw("GET", "/home", cookies=chair)
        page = data.decode()
        self.assertIn("已选 0/10 项", page)
        self.assertNotIn("title='桌面工作A'", page)

    # ---------------------------------------------------------------- 文件
    def test_attach_drive_file(self):
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        head2 = self.login("9000003@example.edu.cn", "Head2Pass1234!")

        body, ctype = build_multipart({}, {"file": [
            ("策划案.pdf", "application/pdf", b"%PDF-1.4 test")]})
        status, data, _h, _ = self.raw(
            "POST", "/api/drive/upload?dept=office", body, ctype, member)
        self.assertEqual(status, 200, data[:200])
        drive_id = json.loads(data)["ids"][0]

        head = self.login("9000002@example.edu.cn", "HeadPass1234!")
        status, data, _h, _ = self.post(head, "/api/calendar/work", {
            "term": self.term_key(), "kind": "event", "title": "带文件的工作",
            "visibility": "all", "weeks": [0, 1, 2], "host_dept": "office"})
        work_id = json.loads(data)["id"]

        status, data, _h, _ = self.post(head, "/api/calendar/work/file",
                                        {"id": work_id, "drive_id": drive_id})
        self.assertEqual(status, 200, data[:200])
        status, data, _h, _ = self.raw("GET", "/drive/office/calendar",
                                       cookies=member)
        self.assertIn("策划案.pdf", data.decode())

        # 别的部门不能把该文件挂到自己部门的工作上
        status, data, _h, _ = self.post(head2, "/api/calendar/work", {
            "term": self.term_key(), "kind": "daily", "title": "学习工作",
            "visibility": "all", "weeks": [0, 1], "host_dept": "study"})
        study_work = json.loads(data)["id"]
        status, data, _h, _ = self.post(head2, "/api/calendar/work/file",
                                        {"id": study_work, "drive_id": drive_id})
        self.assertEqual(status, 400)

        # 文件列表接口只返回本部门文件
        status, data, _h, _ = self.raw(
            "GET", "/api/calendar/files?dept=office", cookies=member)
        names = [f["name"] for f in json.loads(data)["files"]]
        self.assertIn("策划案.pdf", names)
        status, data, _h, _ = self.raw(
            "GET", "/api/calendar/files?dept=study", cookies=member)
        self.assertEqual(status, 400)

        # 移除关联
        link = None
        status, data, _h, _ = self.raw("GET", "/drive/office/calendar",
                                       cookies=member)
        from app import workcal
        from app.db import DB
        with DB(self.data / "app.db").connect() as conn:
            row = conn.execute("SELECT id FROM work_file WHERE work_id=?",
                               (work_id,)).fetchone()
            link = row["id"]
        status, data, _h, _ = self.post(head, "/api/calendar/work/unfile",
                                        {"id": work_id, "link": link})
        self.assertEqual(status, 200, data[:200])


if __name__ == "__main__":
    unittest.main()
