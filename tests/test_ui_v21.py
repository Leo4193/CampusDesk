"""11-05 界面改版的回归测试：首页分组、侧边栏、志愿证明下拉、拼音接口。"""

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
PORT = 18102
KEY_HEX = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"


class UiV21(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.data = Path(tempfile.mkdtemp(prefix="campusdesk-ui-"))
        sys.path.insert(0, str(ROOT))
        from app import config
        from app.accounts import create_account, mark_email_verified, set_password
        from app.db import DB

        db = DB(cls.data / "app.db")
        with db.tx() as conn:
            conn.execute("INSERT INTO census(round_no, started_at, started_by)"
                         " VALUES(1,'2026-11-01 00:00:00','admin')")
            conn.execute(
                "INSERT INTO service_project(id, name_cn, name_en, active, created_at)"
                " VALUES(1,'迎新志愿','Orientation Volunteering',1,'2026-11-01 00:00:00')")
            cur = conn.execute(
                "INSERT INTO application(voucher, voucher_seq, name, student_id, college,"
                " reason, status, submitted_at) VALUES(?,?,?,?,?,?,'submitted',?)",
                ("CDSKTEST0001", 1, "李四", "9000001", "电子与信息工程学院",
                 "病假", "2026-11-05 10:00:00"))
            app_id = int(cur.lastrowid)
            cur = conn.execute(
                "INSERT INTO item(application_id, seq, course_date, period_start,"
                " period_end, course_code, course_name, teacher, slip_no)"
                " VALUES(?,1,'2026-11-06',1,2,'102001','高等数学','王老师','20261106001')",
                (app_id,))
            cls.leave_item = int(cur.lastrowid)
        cls.chair = create_account(db, email="9000019@example.edu.cn",
                                   display_name="陈主席", role=config.ROLE_PRESIDIUM,
                                   dept_code="office",
                                   dept_full="综合事务部")
        mark_email_verified(db, cls.chair, 1)
        set_password(db, cls.chair, "ChairPass123!")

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

        status, raw, jar, _ = cls.req(
            "POST", "/api/login",
            form={"email": "9000019@example.edu.cn", "password": "ChairPass123!"})
        cls.sess = {"acc": jar["acc"]}

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        try:
            cls.proc.wait(timeout=5)
        except Exception:
            cls.proc.kill()

    @classmethod
    def req(cls, method, path, form=None, cookies=None, payload=None):
        conn = HTTPConnection("127.0.0.1", PORT, timeout=20)
        headers = {}
        body = None
        if payload is not None:
            body = json.dumps(payload).encode()
            headers["Content-Type"] = "application/json"
        elif form is not None:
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
                name, val = v.split(";")[0].split("=", 1)
                jar[name] = val
        conn.close()
        return resp.status, raw, jar, resp.getheader("Location")

    def test_home_groups_and_greeting(self):
        status, raw, _, _ = self.req("GET", "/home", cookies=self.sess)
        self.assertEqual(status, 200)
        page = raw.decode()
        for text in ("你好，陈主席", "9000019", "部门：主席团",
                     "权限：超级管理员",
                     # 六个一级模块
                     "证明", "报销", "例会", "云盘", "人事管理", "志愿服务",
                     # 二级入口（主席团全量可见）
                     "证明审批", "查看我的凭证", "申请工作证明", "工作日历",
                     "人事清查管理", "服务项目库"):
            self.assertIn(text, page, text)
        # 右侧工作日历容器 + 侧栏展开按钮
        self.assertIn("工作日历", page)
        self.assertIn("整学期 18 周", page)
        self.assertIn("sideToggle", page)
        # 主席团：桌面工作自选（默认空，提供「选择工作」入口）
        self.assertIn("选择工作", page)
        self.assertIn("已选 0/10 项", page)
        self.assertIn("pinModal", page)

    def test_sidebar_and_logout(self):
        status, raw, _, _ = self.req("GET", "/home", cookies=self.sess)
        page = raw.decode()
        self.assertIn("class=\"side\"", page)
        self.assertIn("个人信息", page)          # 侧边栏底部
        self.assertIn("logout", page)            # 右上退出
        self.assertIn("首页", page)

    def test_my_page(self):
        status, raw, _, _ = self.req("GET", "/my", cookies=self.sess)
        self.assertEqual(status, 200)
        self.assertIn("我的凭证", raw.decode())

    def test_volunteer_form_has_project_dropdown(self):
        # 游客：先验证邮箱，不直接给表单
        status, raw, _, _ = self.req("GET", "/cert/volunteer/apply")
        self.assertEqual(status, 200)
        guest_page = raw.decode()
        self.assertIn("验证学校邮箱", guest_page)
        self.assertNotIn('name="project_id"', guest_page)

        # 没验证就去填报页 → 退回验证页
        status, _, _, loc = self.req("GET", "/cert/volunteer/form")
        self.assertEqual(status, 303)
        self.assertEqual(loc, "/cert/volunteer/apply")

        # 登录后：独立页面（带侧边栏），不再内嵌在工作台
        status, raw, _, _ = self.req("GET", "/home", cookies=self.sess)
        self.assertNotIn('name="project_id"', raw.decode())
        status, raw, _, _ = self.req("GET", "/cert/volunteer/apply", cookies=self.sess)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn('name="project_id"', page)
        self.assertIn("迎新志愿", page)
        self.assertIn("姓名（英文）", page)
        self.assertIn("姓名（中文）", page)
        self.assertIn("class=\"side\"", page)
        status, raw, _, _ = self.req("GET", "/cert/work/apply", cookies=self.sess)
        self.assertEqual(status, 200)
        self.assertIn('id="workForm"', raw.decode())

    def test_pinyin_api(self):
        status, raw, _, _ = self.req("GET", "/api/pinyin?name=%E5%BC%A0%E6%80%9D%E8%BF%9C")
        self.assertEqual(status, 200)
        data = json.loads(raw)
        self.assertTrue(data["ok"])
        self.assertEqual(data["name_en"], "Zhang Siyuan")

    def test_review_page_has_rating_and_batch(self):
        # 统一审批页：顶部三类切换
        status, raw, _, _ = self.req("GET", "/review/certs", cookies=self.sess)
        self.assertEqual(status, 200)
        page = raw.decode()
        for text in ("请假单审批", "志愿服务证明审批", "工作证明审批"):
            self.assertIn(text, page, text)

        status, raw, _, _ = self.req("GET", "/review/certs?type=work", cookies=self.sess)
        self.assertEqual(status, 200)
        work_page = raw.decode()
        self.assertIn("批量通过", work_page)
        self.assertIn("绩效评级", work_page)

        status, raw, _, _ = self.req("GET", "/review/certs?type=volunteer", cookies=self.sess)
        self.assertEqual(status, 200)
        vol = raw.decode()
        # 志愿证明不设绩效评级列，改为显示「申请活动」
        self.assertNotIn("<th>绩效评级</th>", vol)
        self.assertIn("<th>申请活动</th>", vol)
        # 右侧当日统计
        self.assertIn("当日申请", vol)
        self.assertIn("当日通过", vol)

        # 工作证明：查看详情 + 审批弹窗数据
        status, raw, _, _ = self.req("GET", "/review/certs?type=work", cookies=self.sess)
        self.assertIn("certDetail(", raw.decode())

    def test_leave_approval_tab(self):
        status, raw, _, _ = self.req("GET", "/review/certs?type=leave", cookies=self.sess)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("CDSKTEST0001", page)
        # 请假单与另两类证明同一套列：凭证号/姓名/学号/请假时间/状态/操作
        for th in ("<th>凭证号</th>", "<th>姓名</th>", "<th>学号</th>",
                   "<th>请假时间</th>", "<th>状态</th>", "<th>操作</th>"):
            self.assertIn(th, page, th)
        self.assertIn("leaveDetail(", page)
        # 旧的独立后台详情页/审批接口必须消失（/census/admin 等无关）
        self.assertNotIn("/admin/app/", page)
        self.assertNotIn("leaveAct(", page)

        # 课程明细在详情接口里
        status, raw, _, _ = self.req("GET", "/api/review/leave/app/1", cookies=self.sess)
        self.assertEqual(status, 200, raw[:200])
        detail = json.loads(raw)
        self.assertTrue(detail["ok"])
        self.assertIn("高等数学", json.dumps(detail, ensure_ascii=False))
        self.assertEqual(detail["app"]["n_items"], 1)

        # 单条通过：整单状态随之变为已通过
        status, raw, _, _ = self.req(
            "POST", f"/api/review/leave/item/{self.leave_item}/approve",
            payload={}, cookies=self.sess)
        self.assertEqual(status, 200, raw[:200])
        self.assertTrue(json.loads(raw)["ok"])

        # 通过后不在待审列表，出现在已审核（可下载 + 作废）
        status, raw, _, _ = self.req("GET", "/review/certs?type=leave", cookies=self.sess)
        self.assertNotIn("CDSKTEST0001", raw.decode())
        status, raw, _, _ = self.req("GET", "/review/certs?type=leave&status=done",
                                     cookies=self.sess)
        done = raw.decode()
        self.assertIn("CDSKTEST0001", done)
        self.assertIn("/review/leave/app/1/pdf", done)
        self.assertIn("作废", done)

        # 已通过的请假单邮件通知 + 整单 PDF 可下载
        status, raw, _, _ = self.req("GET", "/review/leave/app/1/pdf", cookies=self.sess)
        self.assertEqual(status, 200, raw[:100])
        self.assertTrue(raw.startswith(b"%PDF-"))

    def test_presidium_profile_has_no_edit_form(self):
        status, raw, _, _ = self.req("GET", "/profile", cookies=self.sess)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("主席团成员", page)
        self.assertNotIn("/api/profile/request", page)
        # 基本信息改成下拉
        for name in ("gender", "grade", "college", "politics"):
            self.assertIn(f"<select name='{name}'", page, name)
        # 主席团提交变更申请会被拒绝
        status, _, _, _ = self.req("POST", "/api/profile/request",
                                   payload={"dept_full": "学习发展部"},
                                   cookies=self.sess)
        self.assertEqual(status, 403)

    def test_expenses_inline_create_and_stats(self):
        status, raw, _, _ = self.req("GET", "/expenses", cookies=self.sess)
        self.assertEqual(status, 200)
        page = raw.decode()
        # 添加活动改成悬浮窗口，而不是页内展开的表单
        self.assertIn('id="newActivity"', page)
        self.assertIn("openNewActivity()", page)
        self.assertIn('id="newActivityForm"', page)
        self.assertNotIn('id="new-activity"', page)
        # 三项材料：策划案 / 人员清单 / 活动通知，创建时非必填
        self.assertIn('name="plan"', page)
        self.assertIn('name="roster"', page)
        self.assertIn('name="notice"', page)
        status, raw, _, _ = self.req("GET", "/volunteer-stats", cookies=self.sess)
        self.assertEqual(status, 200)
        self.assertIn("通过率", raw.decode())

    def test_census_view_after_submit(self):
        status, raw, _, _ = self.req("GET", "/census", cookies=self.sess)
        self.assertEqual(status, 200)
        self.assertIn("轮", raw.decode())

    def test_no_register_promo(self):
        status, raw, _, _ = self.req("GET", "/")
        self.assertNotIn("新成员注册", raw.decode())
        status, raw, _, _ = self.req("GET", "/login")
        page = raw.decode()
        self.assertNotIn("用人事清查问卷注册", page)
        self.assertIn('href="/register"', page)   # 登录页保留注册入口
        self.assertNotIn("admin", page.lower())   # 不在页面暴露系统管理员标识

    def test_site_title_font_and_modal_header(self):
        status, raw, _, _ = self.req("GET", "/")
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("综合办公系统", page)
        self.assertIn("FZXBS", page)                 # 顶栏用方正小标宋
        self.assertIn("body.modal-open header", page)  # 弹窗时隐藏顶栏
        # 登录页容器加宽
        status, raw, _, _ = self.req("GET", "/login")
        self.assertIn("max-width:580px", raw.decode())

    def test_logged_in_apply_back_to_workbench(self):
        status, raw, _, _ = self.req("GET", "/apply", cookies=self.sess)
        self.assertEqual(status, 200)
        self.assertIn("返回工作台", raw.decode())

    def test_expense_upload_form_has_add_file(self):
        from app import expenses as exp_mod
        # 直接建一个活动，避免依赖种子数据
        from app.db import DB
        from pathlib import Path as _P
        db = DB(self.data / "app.db")
        with db.connect() as conn:
            chair = conn.execute("SELECT * FROM admin LIMIT 1").fetchone()
        actor = {"id": chair["id"], "email": chair["email"],
                 "display_name": chair["display_name"],
                 "student_id": chair["student_id"], "role": chair["role"],
                 "dept_code": chair["dept_code"]}
        plan = self.data / "plan.doc"
        plan.write_bytes(b"fake")
        act = exp_mod.create_activity(db, actor, name="文件上传测试", dept_code="office",
                                      start="2026-11-05", end="2026-11-05",
                                      plan_path=str(plan), plan_name="plan.doc")
        status, raw, _, _ = self.req("GET", f"/expenses/{act['code']}/item/new",
                                     cookies=self.sess)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("添加其它文件", page)
        self.assertIn('name="remove_files"', page)
        self.assertIn('name="order"', page)

    def test_logged_in_apply_has_sidebar_without_email_auth(self):
        status, raw, _, _ = self.req("GET", "/apply", cookies=self.sess)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn('class="side"', page)
        self.assertNotIn('id="authCard"', page)
        self.assertIn("填写申请单", page)
        # 游客仍然要先验证邮箱
        status, raw, _, _ = self.req("GET", "/apply")
        self.assertIn('id="authCard"', raw.decode())

    def test_approval_export_and_status_tabs(self):
        status, raw, _, _ = self.req("GET", "/review/certs?type=leave&status=done",
                                     cookies=self.sess)
        self.assertEqual(status, 200)
        page = raw.decode()
        self.assertIn("已审核", page)
        self.assertIn("导出 excel 表格", page)
        status, raw, _, _ = self.req(
            "GET", "/review/certs/export.xlsx?type=leave&status=submitted"
                   "&from=2026-01-01&to=2026-12-31", cookies=self.sess)
        self.assertEqual(status, 200)
        self.assertTrue(raw.startswith(b"PK"))
        # 时间范围筛选页面
        status, raw, _, _ = self.req(
            "GET", "/review/certs?type=leave&status=done&from=2026-01-01&to=2026-12-31",
            cookies=self.sess)
        self.assertEqual(status, 200)
        self.assertIn("按时间筛选", raw.decode())

    def test_profile_container_not_full_width(self):
        status, raw, _, _ = self.req("GET", "/profile", cookies=self.sess)
        self.assertIn("max-width:760px", raw.decode())

    def test_activity_list_has_detail_and_archive(self):
        status, raw, _, _ = self.req("GET", "/expenses", cookies=self.sess)
        self.assertEqual(status, 200)
        self.assertIn("添加活动", raw.decode())


if __name__ == "__main__":
    unittest.main()
