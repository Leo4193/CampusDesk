"""部门例会纪要的端到端测试。

覆盖：权限（只有主席团能发布、只有部门管理员能上传）、发布工作、
富文本保存与 XSS 清洗、结束/重新开启、未提交部门提示、字数校验。
"""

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
PORT = 18108
DOCX_MIME = ("application/vnd.openxmlformats-officedocument"
             ".wordprocessingml.document")


def _docx_part(name: str, data: bytes):
    return (name, DOCX_MIME, data)
KEY_HEX = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"

RICH_HTML = ("<h2>会议信息</h2><p>时间：2026 年 11 月 18 日 19:00；地点：<strong>主校区</strong>。</p>"
             "<ul><li>招新复盘</li><li>期末总结分工</li></ul>"
             "<p onclick=\"alert(1)\">带事件属性的段落</p>"
             "<script>alert('xss')</script>"
             "<img src=x onerror=\"alert(2)\">")


class MinutesFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = Path(tempfile.mkdtemp(prefix="campusdesk-minutes-"))
        cls._sessions: dict = {}
        sys.path.insert(0, str(ROOT))
        from app import config
        from app.accounts import create_account, mark_email_verified, set_password
        from app.db import DB

        cls.db_path = cls.data / "app.db"
        db = DB(cls.db_path)
        with db.tx() as conn:
            conn.execute("INSERT INTO census(round_no, started_at, started_by)"
                         " VALUES(1,'2026-11-01 00:00:00','admin')")
        cls.chair = create_account(db, email="9000019@example.edu.cn",
                                   display_name="陈主席",
                                   role=config.ROLE_PRESIDIUM)
        cls.head = create_account(db, email="9000002@example.edu.cn",
                                  display_name="李负责人", role=config.ROLE_HEAD,
                                  dept_code="office",
                                  dept_full="综合事务部")
        cls.head2 = create_account(db, email="9000003@example.edu.cn",
                                   display_name="王负责人", role=config.ROLE_HEAD,
                                   dept_code="study",
                                   dept_full="学习发展部")
        cls.nodept = create_account(db, email="9000004@example.edu.cn",
                                    display_name="无部门管理员",
                                    role=config.ROLE_HEAD)
        cls.member = create_account(db, email="9000001@example.edu.cn",
                                    display_name="张三", role=config.ROLE_MEMBER,
                                    dept_code="office",
                                    dept_full="综合事务部")
        for aid in (cls.chair, cls.head, cls.head2, cls.nodept, cls.member):
            mark_email_verified(db, aid, 1)
        set_password(db, cls.chair, "ChairPass123!")
        set_password(db, cls.head, "HeadPass1234!")
        set_password(db, cls.head2, "Head2Pass1234!")
        set_password(db, cls.nodept, "NoDeptPass123!")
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

    @classmethod
    def raw_req(cls, method, path, body=None, ctype=None, cookies=None):
        conn = HTTPConnection("127.0.0.1", PORT, timeout=25)
        headers = {}
        if ctype:
            headers["Content-Type"] = ctype
        if cookies:
            headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
        conn.request(method, path, body=body, headers=headers)
        resp = conn.getresponse()
        raw = resp.read()
        conn.close()
        return resp.status, raw, resp.getheader("Location")

    @classmethod
    def login(cls, email, password):
        """登录并缓存会话：登录接口有 15 分钟 10 次的频控，测试里只登一次。"""
        key = (email, password)
        if key in cls._sessions:
            return cls._sessions[key]
        status, raw, jar, loc = cls.req("POST", "/api/login",
                                        {"email": email, "password": password})
        assert status == 303, raw[:200]
        cls._sessions[key] = {"acc": jar["acc"]}
        return cls._sessions[key]

    def publish(self, title="2026 年 11 月第一次部门例会纪要",
                note="围绕招新复盘与期末总结", due_at="2026-11-20", week_no=8):
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        status, raw, _, _ = self.req("POST", "/api/minutes/task",
                                     payload={"title": title, "note": note,
                                              "due_at": due_at,
                                              "week_no": week_no}, cookies=chair)
        self.assertEqual(status, 200, raw[:300])
        return json.loads(raw)["id"], chair

    # ---------------------------------------------------------------- 权限
    def test_permissions(self):
        member = self.login("9000001@example.edu.cn", "MemberPass123!")
        for path in ("/minutes", "/review/minutes"):
            status, _raw, _jar, loc = self.req("GET", path, cookies=member)
            self.assertEqual(status, 303, path)
            self.assertEqual(loc, "/home", path)
        status, raw, _, _ = self.req("POST", "/api/minutes/task",
                                     payload={"title": "越权发布"}, cookies=member)
        self.assertEqual(status, 403, raw[:200])

        head = self.login("9000002@example.edu.cn", "HeadPass1234!")
        # 管理员能上传、不能发布；访问发布页会回到自己的页面
        status, _raw, _jar, loc = self.req("GET", "/review/minutes", cookies=head)
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/minutes")
        status, raw, _, _ = self.req("POST", "/api/minutes/task",
                                     payload={"title": "管理员发布"}, cookies=head)
        self.assertEqual(status, 403, raw[:200])

        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        # 主席团没有部门，也没有上传权限
        status, _raw, _jar, loc = self.req("GET", "/minutes", cookies=chair)
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/review/minutes")
        status, raw, _, _ = self.req("POST", "/api/minutes/1/save",
                                     payload={"html": "<p>x</p>"}, cookies=chair)
        self.assertEqual(status, 403, raw[:200])

    def test_publish_validation(self):
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        status, raw, _, _ = self.req("POST", "/api/minutes/task",
                                      payload={"title": "  "}, cookies=chair)
        self.assertEqual(status, 400, raw[:200])
        status, raw, _, _ = self.req("POST", "/api/minutes/task",
                                      payload={"title": "太长" * 60}, cookies=chair)
        self.assertEqual(status, 400, raw[:200])
        # 教学周必填且只能是 1–20；截止日期必填
        cases = [
            ({"title": "正常标题", "due_at": "2026-11-20"}, "教学周"),
            ({"title": "正常标题", "due_at": "2026-11-20", "week_no": 0}, "教学周"),
            ({"title": "正常标题", "due_at": "2026-11-20", "week_no": 21}, "教学周"),
            ({"title": "正常标题", "week_no": 8}, "截止日期"),
            ({"title": "正常标题", "week_no": 8, "due_at": "2026/11/20"}, "截止日期"),
        ]
        for payload, keyword in cases:
            status, raw, _, _ = self.req("POST", "/api/minutes/task",
                                         payload=payload, cookies=chair)
            self.assertEqual(status, 400, payload)
            self.assertIn(keyword, json.loads(raw)["error"], payload)

    # ---------------------------------------------------------------- 修改 / 删除
    def test_edit_and_delete_task(self):
        task_id, chair = self.publish(title="可编辑用例", week_no=11,
                                      due_at="2026-12-10")
        head = self.login("9000002@example.edu.cn", "HeadPass1234!")

        # 列表页有编辑/删除按钮与弹窗数据
        status, raw, _, _ = self.req("GET", "/review/minutes", cookies=chair)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn(f"editTask({task_id})", page)
        self.assertIn(f"delTask({task_id})", page)
        self.assertIn('id="taskModal"', page)
        self.assertIn("const TASKS = {", page)

        # 管理员不能改、不能删
        status, raw, _, _ = self.req("POST", f"/api/minutes/task/{task_id}/update",
                                     payload={"title": "越权改名", "week_no": 1,
                                              "due_at": "2026-12-01"}, cookies=head)
        self.assertEqual(status, 403, raw[:200])
        status, raw, _, _ = self.req("POST", f"/api/minutes/task/{task_id}/delete",
                                     payload={"confirm_title": "可编辑用例"},
                                     cookies=head)
        self.assertEqual(status, 403, raw[:200])

        # 主席团修改标题 / 教学周 / 截止 / 说明
        status, raw, _, _ = self.req("POST", f"/api/minutes/task/{task_id}/update",
                                     payload={"title": "改过的标题", "week_no": 12,
                                              "due_at": "2026-12-20",
                                              "note": "新的说明"}, cookies=chair)
        self.assertEqual(status, 200, raw[:300])
        status, raw, _, _ = self.req("GET", f"/review/minutes/{task_id}", cookies=chair)
        page = raw.decode()
        self.assertIn("改过的标题", page)
        self.assertIn("第 12 周", page)
        self.assertIn("新的说明", page)

        # 校验
        for payload, keyword in (
            ({"title": "", "week_no": 12, "due_at": "2026-12-20"}, "标题"),
            ({"title": "正常", "week_no": 21, "due_at": "2026-12-20"}, "教学周"),
            ({"title": "正常", "week_no": 12}, "截止日期"),
        ):
            status, raw, _, _ = self.req("POST", f"/api/minutes/task/{task_id}/update",
                                         payload=payload, cookies=chair)
            self.assertEqual(status, 400, payload)
            self.assertIn(keyword, json.loads(raw)["error"], payload)

        # 删除必须标题一致
        status, raw, _, _ = self.req("POST", f"/api/minutes/task/{task_id}/delete",
                                     payload={"confirm_title": "错的标题"}, cookies=chair)
        self.assertEqual(status, 400, raw[:200])
        self.assertIn("不一致", json.loads(raw)["error"])
        status, raw, _, _ = self.req("GET", f"/review/minutes/{task_id}", cookies=chair)
        self.assertEqual(status, 200)                     # 还在

        # 有部门提交过也要能删，并连纪要一起删掉
        status, raw, _, _ = self.req("POST", f"/api/minutes/{task_id}/save",
                                     payload={"html": "<p>删除前提交</p>"}, cookies=head)
        self.assertEqual(status, 200, raw[:200])
        status, raw, _, _ = self.req("POST", f"/api/minutes/task/{task_id}/delete",
                                     payload={"confirm_title": "改过的标题"},
                                     cookies=chair)
        self.assertEqual(status, 200, raw[:300])
        self.assertEqual(json.loads(raw)["deleted"], 1)
        status, raw, _, _ = self.req("GET", f"/review/minutes/{task_id}", cookies=chair)
        self.assertEqual(status, 404)

        conn = sqlite3.connect(self.db_path)
        try:
            actions = {r[0] for r in conn.execute(
                "SELECT action FROM audit_log WHERE action LIKE 'minutes.%'")}
        finally:
            conn.close()
        self.assertIn("minutes.update_task", actions)
        self.assertIn("minutes.delete_task", actions)

    # ---------------------------------------------------------------- 主流程
    def test_full_flow(self):
        task_id, chair = self.publish()
        head = self.login("9000002@example.edu.cn", "HeadPass1234!")
        head2 = self.login("9000003@example.edu.cn", "Head2Pass1234!")

        # 发布后有两条工作（前面用例可能已发布过），列表页显示进度与标题
        status, raw, _, _ = self.req("GET", "/review/minutes", cookies=chair)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("2026 年 11 月第一次部门例会纪要", page)
        self.assertIn(f"/review/minutes/{task_id}", page)
        self.assertIn("第 8 周", page)
        self.assertIn('id="pubForm"', page)
        # 2×2 表单：标题 / 教学周 / 截止日期 / 说明，且不带 placeholder 提示
        pub_form = page.split('id="pubForm"')[1].split("</form>")[0]
        self.assertEqual(pub_form.count('class="row"'), 2)
        self.assertIn('name="week_no"', pub_form)
        self.assertIn("<option value='20'>第 20 周</option>", pub_form)
        self.assertNotIn("placeholder=", page)

        status, raw, _, _ = self.req("GET", f"/review/minutes/{task_id}", cookies=chair)
        self.assertIn("提交情况（0/6）", raw.decode())

        # 部门管理员看到待办与撰写入口
        status, raw, _, _ = self.req("GET", "/minutes", cookies=head)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("撰写纪要", page)
        self.assertIn(f"/minutes/{task_id}", page)

        # 提交页：改成上传 Word（不再有富文本编辑器），并能下载模板
        status, raw, _, _ = self.req("GET", f"/minutes/{task_id}", cookies=head)
        self.assertEqual(status, 200, raw[:200])
        page = raw.decode()
        self.assertIn('id="minutesFile"', page)
        self.assertIn('accept=".docx,.doc"', page)
        self.assertIn("/minutes/template.docx", page)
        self.assertIn("下载模板", page)
        self.assertNotIn('id="editor"', page)
        self.assertNotIn("{{", page)

        # 保存富文本
        status, raw, _, _ = self.req("POST", f"/api/minutes/{task_id}/save",
                                     payload={"html": RICH_HTML}, cookies=head)
        self.assertEqual(status, 200, raw[:300])
        out = json.loads(raw)
        self.assertTrue(out["ok"])
        self.assertGreater(out["chars"], 10)

        # 保存后再打开：内容已回显，脚本/事件属性被清洗
        status, raw, _, _ = self.req("GET", f"/minutes/{task_id}", cookies=head)
        page = raw.decode()
        self.assertIn("招新复盘", page)
        self.assertIn("<strong>主校区</strong>", page)
        self.assertNotIn("<script>alert('xss')</script>", page)
        self.assertNotIn("onerror", page)
        self.assertNotIn("onclick=\"alert", page)
        self.assertIn("提交人：李负责人", page)

        # 另一个部门的管理员：看不到本部门内容，仍显示上传入口
        status, raw, _, _ = self.req("GET", f"/minutes/{task_id}", cookies=head2)
        page = raw.decode()
        self.assertNotIn("期末总结分工", page)
        self.assertIn('id="minutesFile"', page)

        # 主席团汇总页：只有提交情况，不再内嵌正文；点「查看」进部门详情
        status, raw, _, _ = self.req("GET", f"/review/minutes/{task_id}", cookies=chair)
        self.assertEqual(status, 200, raw[:200])
        page = raw.decode()
        self.assertIn("提交情况（1/6）", page)
        self.assertIn("李负责人", page)
        self.assertIn("未提交：学习", page)
        self.assertIn(f"/review/minutes/{task_id}/dept/office", page)
        self.assertIn(f"/review/minutes/{task_id}/export.zip", page)
        self.assertNotIn("期末总结分工", page)      # 正文不在汇总页（说明里没有这个词）
        self.assertNotIn("onerror", page)
        # 结束工作用红底半透明按钮，返回列表/返回都是白底黑字
        self.assertIn("btnlink small danger", page)
        self.assertIn("a.btnlink.light:visited", page)

        # 部门详情页：正文 + 提交人 + 返回汇总
        status, raw, _, _ = self.req(
            "GET", f"/review/minutes/{task_id}/dept/office", cookies=chair)
        self.assertEqual(status, 200, raw[:200])
        page = raw.decode()
        self.assertIn("招新复盘", page)
        self.assertIn("李负责人", page)
        self.assertIn("返回汇总", page)
        self.assertNotIn("onerror", page)

        # 没提交的部门也能打开详情页，只显示未提交
        status, raw, _, _ = self.req(
            "GET", f"/review/minutes/{task_id}/dept/study", cookies=chair)
        self.assertEqual(status, 200)
        self.assertIn("还没有提交", raw.decode())

        # 一键导出：压缩包，每个部门一个 Word，按「序号_第X周_部门」命名
        status, raw, _, _ = self.req(
            "GET", f"/review/minutes/{task_id}/export.zip", cookies=chair)
        self.assertEqual(status, 200, raw[:80])
        self.assertTrue(raw.startswith(b"PK"))
        import zipfile
        from io import BytesIO
        with zipfile.ZipFile(BytesIO(raw)) as zf:
            names = zf.namelist()
            self.assertEqual(len(names), 1, names)          # 只有综合提交了
            self.assertRegex(names[0], r"^1_第\d+周_综合\.docx$")
            with zipfile.ZipFile(BytesIO(zf.read(names[0]))) as inner:
                doc_xml = inner.read("word/document.xml").decode()
        self.assertIn("招新复盘", doc_xml)                   # 旧版文字纪要转成的 docx

        # 列表页进度同步
        status, raw, _, _ = self.req("GET", "/review/minutes", cookies=chair)
        self.assertIn("1/6", raw.decode())

        # 空内容被拒绝
        status, raw, _, _ = self.req("POST", f"/api/minutes/{task_id}/save",
                                     payload={"html": "<p> </p>"}, cookies=head)
        self.assertEqual(status, 400, raw[:200])
        self.assertIn("不能为空", json.loads(raw)["error"])

        # 关闭 → 只读、不能再保存
        status, raw, _, _ = self.req("POST",
                                     f"/api/minutes/task/{task_id}/close",
                                     payload={}, cookies=chair)
        self.assertEqual(status, 200, raw[:300])
        status, raw, _, _ = self.req("GET", f"/minutes/{task_id}", cookies=head)
        page = raw.decode()
        self.assertIn("只能查看", page)
        self.assertNotIn('id="editor"', page)
        status, raw, _, _ = self.req("POST", f"/api/minutes/{task_id}/save",
                                     payload={"html": "<p>再改一次</p>"}, cookies=head)
        self.assertEqual(status, 400, raw[:200])
        self.assertIn("已结束", json.loads(raw)["error"])

        # 结束后汇总页仍在，部门详情也还能看
        status, raw, _, _ = self.req("GET", f"/review/minutes/{task_id}", cookies=chair)
        self.assertEqual(status, 200)
        status, raw, _, _ = self.req(
            "GET", f"/review/minutes/{task_id}/dept/office", cookies=chair)
        self.assertIn("招新复盘", raw.decode())

        # 重新开启 → 可以继续修改
        status, raw, _, _ = self.req("POST",
                                     f"/api/minutes/task/{task_id}/reopen",
                                     payload={}, cookies=chair)
        self.assertEqual(status, 200, raw[:300])
        status, raw, _, _ = self.req("POST", f"/api/minutes/{task_id}/save",
                                     payload={"html": "<p>补充一条：期末排班</p>"},
                                     cookies=head)
        self.assertEqual(status, 200, raw[:300])
        status, raw, _, _ = self.req(
            "GET", f"/review/minutes/{task_id}/dept/office", cookies=chair)
        self.assertIn("补充一条：期末排班", raw.decode())

    # ---------------------------------------------------------------- 补交
    def test_word_upload_and_zip(self):
        """部门上传 Word 纪要：模板下载、上传/替换、下载、主席团打包改名。"""
        import zipfile
        from io import BytesIO
        from tests.test_web_expenses import build_multipart
        from app import minutes as minutes_mod

        task_id, chair = self.publish(title="Word 上传用例", due_at="2026-12-31",
                                      week_no=9)
        head = self.login("9000002@example.edu.cn", "HeadPass1234!")
        head2 = self.login("9000003@example.edu.cn", "Head2Pass1234!")
        member = self.login("9000001@example.edu.cn", "MemberPass123!")

        # 模板可下载，是学生事务中心的正式会议纪要模板（assets 里的 docx）
        status, raw, _ = self.raw_req("GET", "/minutes/template.docx", cookies=head)
        self.assertEqual(status, 200, raw[:80])
        self.assertTrue(raw.startswith(b"PK"))
        import re as _re
        with zipfile.ZipFile(BytesIO(raw)) as zf:
            template_xml = zf.read("word/document.xml").decode()
        plain = _re.sub(r"<[^>]+>", "", template_xml)
        self.assertIn("校园学生事务中心部门例会", plain)
        self.assertIn("会议纪要", plain)
        self.assertIn("送：校学生工作部", plain.replace(" ", "").replace("\n", ""))

        # 普通成员不能上传
        docx1 = minutes_mod.template_docx()
        body, ctype = build_multipart({}, {"file": [_docx_part("综合纪要.docx", docx1)]})
        status, raw, _ = self.raw_req("POST", f"/api/minutes/{task_id}/save",
                                      body=body, ctype=ctype, cookies=member)
        self.assertEqual(status, 403, raw[:120])

        # 部门负责人上传
        status, raw, _ = self.raw_req("POST", f"/api/minutes/{task_id}/save",
                                      body=body, ctype=ctype, cookies=head)
        self.assertEqual(status, 200, raw[:300])
        out = json.loads(raw)
        self.assertTrue(out["ok"])
        self.assertEqual(out["name"], "综合纪要.docx")

        # 汇总页/部门详情页显示文件名；本部门可下载
        status, raw, _, _ = self.req("GET", f"/review/minutes/{task_id}", cookies=chair)
        page = raw.decode()
        self.assertIn("综合纪要.docx", page)
        self.assertIn("提交情况（1/6）", page)
        status, raw, _, _ = self.req(
            "GET", f"/review/minutes/{task_id}/dept/office", cookies=chair)
        self.assertIn("综合纪要.docx", raw.decode())
        self.assertIn(f"/review/minutes/{task_id}/dept/office/file", raw.decode())
        status, raw, _ = self.raw_req("GET", f"/minutes/{task_id}/file", cookies=head)
        self.assertEqual(status, 200, raw[:80])
        self.assertTrue(raw.startswith(b"PK"))

        # 其他部门下载不到综合的文件
        status, raw, _ = self.raw_req("GET", f"/minutes/{task_id}/file", cookies=head2)
        self.assertEqual(status, 404, raw[:80])

        # 重新上传会替换（导出里仍然只有一个综合文件）
        docx2 = minutes_mod.template_docx()
        body2, ctype2 = build_multipart({}, {"file": [_docx_part("综合纪要-v2.docx", docx2)]})
        status, raw, _ = self.raw_req("POST", f"/api/minutes/{task_id}/save",
                                      body=body2, ctype=ctype2, cookies=head)
        self.assertEqual(status, 200, raw[:200])
        status, raw, _ = self.raw_req(
            "GET", f"/review/minutes/{task_id}/export.zip", cookies=chair)
        self.assertEqual(status, 200, raw[:80])
        with zipfile.ZipFile(BytesIO(raw)) as zf:
            names = zf.namelist()
            self.assertEqual(len(names), 1, names)
            self.assertEqual(names[0], "1_第9周_综合.docx")

        # 上传非 Word 文件被拒
        body3, ctype3 = build_multipart(
            {}, {"file": [("note.txt", "text/plain", b"hello")]})
        status, raw, _ = self.raw_req("POST", f"/api/minutes/{task_id}/save",
                                      body=body3, ctype=ctype3, cookies=head)
        self.assertEqual(status, 400, raw[:200])

        # 结束工作后不能再传
        status, raw, _, _ = self.req("POST", f"/api/minutes/task/{task_id}/close",
                                      payload={}, cookies=chair)
        self.assertEqual(status, 200, raw[:200])
        status, raw, _ = self.raw_req("POST", f"/api/minutes/{task_id}/save",
                                      body=body2, ctype=ctype2, cookies=head)
        self.assertEqual(status, 400, raw[:200])

    def test_late_submission_marked(self):
        """截止日期已过：没结束就还能交，但提交结果标记「补交」。"""
        task_id, chair = self.publish(title="补交用例", due_at="2020-01-01", week_no=3)
        head = self.login("9000002@example.edu.cn", "HeadPass1234!")

        status, raw, _, _ = self.req("GET", "/minutes", cookies=head)
        self.assertEqual(status, 200)
        self.assertIn("已过截止", raw.decode())

        status, raw, _, _ = self.req("POST", f"/api/minutes/{task_id}/save",
                                     payload={"html": "<p>迟到的纪要</p>"}, cookies=head)
        self.assertEqual(status, 200, raw[:200])

        status, raw, _, _ = self.req("GET", "/minutes", cookies=head)
        self.assertIn("补交", raw.decode())
        status, raw, _, _ = self.req("GET", f"/review/minutes/{task_id}", cookies=chair)
        page = raw.decode()
        self.assertIn("补交", page)
        status, raw, _, _ = self.req(
            "GET", f"/review/minutes/{task_id}/dept/office", cookies=chair)
        self.assertIn("补交", raw.decode())

        # 未结束前仍可改；结束后不能再改
        status, raw, _, _ = self.req("POST", f"/api/minutes/{task_id}/save",
                                     payload={"html": "<p>补交后再改一次</p>"}, cookies=head)
        self.assertEqual(status, 200, raw[:200])
        status, raw, _, _ = self.req("POST",
                                     f"/api/minutes/task/{task_id}/close",
                                     payload={}, cookies=chair)
        self.assertEqual(status, 200, raw[:200])
        status, raw, _, _ = self.req("POST", f"/api/minutes/{task_id}/save",
                                     payload={"html": "<p>结束后</p>"}, cookies=head)
        self.assertEqual(status, 400, raw[:200])
        self.assertIn("已结束", json.loads(raw)["error"])

    # ---------------------------------------------------------------- 幽灵管理员
    def test_root_publish_without_email(self):
        """系统最高管理员没有邮箱，也要能发布：
        曾经 published_by NOT NULL 直接 500（IntegrityError）。"""
        from app.accounts import ensure_admin_account, set_password
        from app.db import DB

        db = DB(self.db_path)
        aid = ensure_admin_account(db)
        set_password(db, aid, "AdminPass123!")
        root = self.login("admin", "AdminPass123!")

        status, raw, _, _ = self.req("GET", "/review/minutes", cookies=root)
        self.assertEqual(status, 200, raw[:200])

        status, raw, _, _ = self.req("POST", "/api/minutes/task",
                                     payload={"title": "系统管理员发布用例",
                                              "week_no": 10, "due_at": "2026-12-01",
                                              "note": ""}, cookies=root)
        self.assertEqual(status, 200, raw[:300])
        task_id = json.loads(raw)["id"]

        status, raw, _, _ = self.req("GET", f"/review/minutes/{task_id}", cookies=root)
        page = raw.decode()
        self.assertIn("系统最高管理员", page)      # 发布人显示名
        self.assertNotIn("None", page.split("发布人")[1][:40])

    # ---------------------------------------------------------------- 无部门
    def test_head_without_department(self):
        task_id, _chair = self.publish(title="无部门管理员用例")
        nodept = self.login("9000004@example.edu.cn", "NoDeptPass123!")
        status, raw, _, _ = self.req("GET", "/minutes", cookies=nodept)
        self.assertEqual(status, 200)
        self.assertIn("没有部门", raw.decode())
        status, raw, _, _ = self.req("POST", f"/api/minutes/{task_id}/save",
                                     payload={"html": "<p>x</p>"}, cookies=nodept)
        self.assertEqual(status, 400, raw[:200])
        self.assertIn("没有部门", json.loads(raw)["error"])

    # ---------------------------------------------------------------- 空列表
    def test_not_found_task(self):
        chair = self.login("9000019@example.edu.cn", "ChairPass123!")
        for path in ("/review/minutes/9999", "/review/minutes/abc"):
            status, raw, _, _ = self.req("GET", path, cookies=chair)
            self.assertEqual(status, 404, path)
            self.assertIn("不存在", raw.decode())
        head = self.login("9000002@example.edu.cn", "HeadPass1234!")
        status, raw, _, _ = self.req("GET", "/minutes/9999", cookies=head)
        self.assertEqual(status, 404)
        status, raw, _, _ = self.req("POST", "/api/minutes/9999/save",
                                     payload={"html": "<p>x</p>"}, cookies=head)
        self.assertEqual(status, 400)
        self.assertIn("不存在", json.loads(raw)["error"])

    # ---------------------------------------------------------------- 审计
    def test_audit_trail(self):
        task_id, chair = self.publish(title="审计用例")
        head = self.login("9000002@example.edu.cn", "HeadPass1234!")
        status, raw, _, _ = self.req("POST", f"/api/minutes/{task_id}/save",
                                     payload={"html": "<p>审计用纪要</p>"}, cookies=head)
        self.assertEqual(status, 200, raw[:200])
        status, raw, _, _ = self.req("POST", f"/api/minutes/task/{task_id}/close",
                                     payload={}, cookies=chair)
        self.assertEqual(status, 200, raw[:200])
        status, raw, _, _ = self.req("POST", f"/api/minutes/task/{task_id}/reopen",
                                     payload={}, cookies=chair)
        self.assertEqual(status, 200, raw[:200])
        conn = sqlite3.connect(self.db_path)
        try:
            rows = conn.execute(
                "SELECT action, target FROM audit_log WHERE action LIKE 'minutes.%'"
                " ORDER BY id").fetchall()
        finally:
            conn.close()
        actions = {r[0] for r in rows}
        self.assertIn("minutes.publish", actions)
        self.assertIn("minutes.save", actions)
        self.assertIn("minutes.close", actions)
        self.assertIn("minutes.reopen", actions)


if __name__ == "__main__":
    unittest.main()
