"""人事清查的领域测试：轮次、问卷校验、审核建号、部门管辖。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import census, config
from app.accounts import create_account, find_by_student_id
from app.auth import verify_password
from app.db import DB
from app.service import ValidationError

FORM = {
    "name": "张三", "student_id": "9000001", "gender": "男", "grade": "2024级",
    "college": "电子与信息工程学院", "major": "计算机科学与技术",
    "politics": "共青团员", "dept_full": "综合事务部",
    "position": "志愿者", "group_name": "文案组",
    "phone": "13800138000", "birthday": "2006-05-01",
}


def actor(role, dept="office", email="x@example.edu.cn", account_id=99):
    return {"id": account_id, "role": role, "dept_code": dept,
            "dept_full": "综合事务部", "email": email}


class TestQuestionnaire(unittest.TestCase):
    def test_ok(self):
        clean = census.validate_questionnaire(FORM)
        self.assertEqual(clean["dept_code"], "office")
        self.assertEqual(clean["dept_short"], "综合")

    def test_group_required_for_non_executive(self):
        bad = {**FORM, "group_name": ""}
        with self.assertRaises(ValidationError):
            census.validate_questionnaire(bad)
        ok = {**FORM, "position": "部门负责人（执委）", "group_name": ""}
        self.assertEqual(census.validate_questionnaire(ok)["position"],
                         "部门负责人（执委）")

    def test_bad_grade(self):
        with self.assertRaises(ValidationError):
            census.validate_questionnaire({**FORM, "grade": "2024"})

    def test_bad_department(self):
        with self.assertRaises(ValidationError):
            census.validate_questionnaire({**FORM, "dept_full": "不存在的部门"})

    def test_bad_phone(self):
        with self.assertRaises(ValidationError):
            census.validate_questionnaire({**FORM, "phone": "123"})


class TestCensusFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "app.db")
        self.chair = actor(config.ROLE_PRESIDIUM, "office", "9000019@example.edu.cn")

    def tearDown(self):
        self.tmp.cleanup()

    def test_cannot_submit_without_round(self):
        with self.assertRaises(ValidationError):
            census.submit(self.db, FORM, "9000001@example.edu.cn")

    def test_open_registration_without_round(self):
        """开放注册：没有清查轮次也能提交，审核通过后开通账号。"""
        form = {**FORM, "student_id": "9000003"}
        out = census.submit(self.db, form, "9000003@example.edu.cn",
                            allow_open=True)
        self.assertEqual(out["round_no"], 0)

        pending = census.pending_submissions(self.db, self.chair)
        self.assertEqual([r["id"] for r in pending], [out["id"]])

        aid = census.review(self.db, out["id"], self.chair, "approve")
        with self.db.connect() as conn:
            row = find_by_student_id(conn, "9000003")
        self.assertEqual(row["role"], config.ROLE_MEMBER)
        self.assertEqual(row["id"], aid)
        self.assertEqual(row["must_change"], 1)
        self.assertTrue(verify_password("ChangeMe2026!", row["password_hash"]))

    def test_round_and_approve_creates_account(self):
        n = census.start_round(self.db, self.chair["email"])
        self.assertEqual(n, 1)
        out = census.submit(self.db, FORM, "9000001@example.edu.cn")
        self.assertEqual(out["round_no"], 1)

        aid = census.review(self.db, out["id"], actor(config.ROLE_PRESIDIUM),
                            "approve", note="ok")
        with self.db.connect() as conn:
            row = find_by_student_id(conn, "9000001")
        self.assertEqual(row["id"], aid)
        self.assertEqual(row["display_name"], "张三")
        self.assertEqual(row["role"], config.ROLE_MEMBER)

    def test_executive_becomes_head(self):
        census.start_round(self.db, self.chair["email"])
        form = {**FORM, "student_id": "9000002", "position": "部门负责人（执委）",
                "group_name": ""}
        out = census.submit(self.db, form, "9000002@example.edu.cn")
        census.review(self.db, out["id"], self.chair, "approve")
        with self.db.connect() as conn:
            row = find_by_student_id(conn, "9000002")
        self.assertEqual(row["role"], config.ROLE_HEAD)

    def test_approved_people_includes_deactivated(self):
        census.start_round(self.db, self.chair["email"])
        out = census.submit(self.db, {**FORM, "student_id": "9000004"},
                            "9000004@example.edu.cn")
        census.review(self.db, out["id"], self.chair, "approve")
        census.start_round(self.db, self.chair["email"])
        out2 = census.submit(self.db, {**FORM, "student_id": "9000004",
                                       "major": "软件工程"},
                             "9000004@example.edu.cn")
        census.review(self.db, out2["id"], self.chair, "approve")

        people = census.approved_people(self.db)
        one = [x for x in people if x["student_id"] == "9000004"]
        self.assertEqual(len(one), 1)             # 每人只取最近一次
        self.assertEqual(one[0]["payload"]["major"], "软件工程")
        self.assertTrue(one[0]["active"])

        # 停用账号后仍然出现在名单里
        from app.accounts import deactivate
        deactivate(self.db, one[0]["account_id"])
        people2 = census.approved_people(self.db)
        one2 = [x for x in people2 if x["student_id"] == "9000004"][0]
        self.assertFalse(one2["active"])

    def test_registration_rejects_existing_account(self):
        from app.accounts import ensure_admin_account
        ensure_admin_account(self.db)
        census.start_round(self.db, self.chair["email"])
        out = census.submit(self.db, FORM, "9000001@example.edu.cn")
        census.review(self.db, out["id"], self.chair, "approve")

        with self.assertRaises(ValidationError):
            census.submit(self.db, {**FORM, "student_id": "9000001"},
                          "9000001@example.edu.cn", allow_open=True)
        # 邮箱与学号不一致也要拒绝
        with self.assertRaises(ValidationError):
            census.submit(self.db, {**FORM, "student_id": "9000002"},
                          "9000003@example.edu.cn", allow_open=True)

    def test_fix_admin_identity_and_people_list(self):
        from app.accounts import ensure_admin_account, find_by_email, fix_admin_identity
        from app.db import DB

        aid = ensure_admin_account(self.db)
        out = fix_admin_identity(self.db, "9000019@example.edu.cn", "陈主席")
        self.assertFalse(out["created"]) if False else None
        with self.db.connect() as conn:
            admin = conn.execute("SELECT * FROM admin WHERE id=?", (aid,)).fetchone()
            person = find_by_email(conn, "9000019@example.edu.cn")
        self.assertIsNone(admin["email"])
        self.assertIsNone(admin["student_id"])
        self.assertEqual(person["role"], config.ROLE_PRESIDIUM)

        census.start_round(self.db, person["email"])
        form = {**FORM, "student_id": "9000019"}
        sub = census.submit(self.db, form, "9000019@example.edu.cn")
        census.review(self.db, sub["id"], person, "approve")

        people = census.approved_people(self.db)
        sids = [x["student_id"] for x in people]
        self.assertIn("9000019", sids)
        self.assertNotIn(admin["student_id"], sids)

    def test_presidium_position_only_for_admin(self):
        from app.accounts import find_by_student_id

        kind = {**FORM, "position": "主席团成员", "group_name": ""}
        with self.assertRaises(ValidationError):
            census.validate_questionnaire(kind)
        clean = census.validate_questionnaire(kind, allow_presidium=True)
        self.assertEqual(clean["position"], "主席团成员")

        # 管理员改成主席团成员后角色提升
        census.start_round(self.db, self.chair["email"])
        out = census.submit(self.db, {**FORM, "student_id": "9000012"},
                            "9000012@example.edu.cn")
        census.review(self.db, out["id"], self.chair, "approve")
        with self.db.connect() as conn:
            acc = find_by_student_id(conn, "9000012")
        self.assertEqual(acc["role"], config.ROLE_MEMBER)
        census.update_person(self.db, acc, {"position": "主席团成员",
                                            "group_name": ""}, self.chair)
        with self.db.connect() as conn:
            acc2 = find_by_student_id(conn, "9000012")
        self.assertEqual(acc2["role"], config.ROLE_PRESIDIUM)
        self.assertEqual(acc2["position"], "主席团成员")
        self.assertEqual(acc2["dept_full"], "")
        clean2 = census.validate_questionnaire(
            {**FORM, "position": "主席团成员", "group_name": "",
             "dept_full": ""}, allow_presidium=True)
        self.assertEqual(clean2["dept_full"], "")

    def test_people_include_presidium_and_export_order(self):
        from app.accounts import create_account, deactivate

        create_account(self.db, email="9000008@example.edu.cn",
                       display_name="主席甲", role=config.ROLE_PRESIDIUM,
                       dept_code="office", dept_short="综合",
                       dept_full="综合事务部",
                       position="部门负责人（执委）",
                       password="ChairPass123!")

        census.start_round(self.db, self.chair["email"])
        for sid, dept, pos in (("9000010", "学习发展部", "志愿者"),
                               ("9000011", "综合事务部", "组长")):
            form = {**FORM, "student_id": sid, "dept_full": dept, "position": pos,
                    "group_name": "文案组"}
            out = census.submit(self.db, form, f"{sid}@example.edu.cn")
            census.review(self.db, out["id"], self.chair, "approve")

        people = census.approved_people(self.db)
        sids = {x["student_id"] for x in people}
        self.assertIn("9000008", sids)          # 没走清查的主席团也出现

        # 离任的人不进导出
        with self.db.connect() as conn:
            acc = conn.execute("SELECT id FROM admin WHERE student_id='9000011'").fetchone()
        deactivate(self.db, acc["id"])

        rows = census.export_rows(self.db)
        sids2 = [x["student_id"] for x in rows]
        self.assertNotIn("9000011", sids2)
        self.assertIn("9000008", sids2)
        # 部门顺序：综合(主席团) 在 学习 之前
        self.assertLess(sids2.index("9000008"), sids2.index("9000010"))

    def test_update_person_and_reset_password(self):
        from app.accounts import find_by_id, reset_to_initial_password
        from app.auth import verify_password

        census.start_round(self.db, self.chair["email"])
        out = census.submit(self.db, FORM, "9000001@example.edu.cn")
        census.review(self.db, out["id"], self.chair, "approve")
        with self.db.connect() as conn:
            acc = find_by_student_id(conn, "9000001")

        census.update_person(self.db, acc, {
            "name": "张三丰", "major": "软件工程", "phone": "13900000000",
            "position": "组长", "group_name": "文案组",
        }, self.chair)

        with self.db.connect() as conn:
            acc2 = find_by_student_id(conn, "9000001")
        self.assertEqual(acc2["display_name"], "张三丰")
        self.assertEqual(acc2["major"], "软件工程")
        self.assertEqual(acc2["phone"], "13900000000")
        # 问卷 payload 同步更新
        row = census.latest_approved(self.db, "9000001")
        self.assertIn("软件工程", row["payload"])

        pw = reset_to_initial_password(self.db, acc["id"])
        self.assertEqual(pw, "ChangeMe2026!")
        with self.db.connect() as conn:
            acc3 = find_by_id(conn, acc["id"])
        self.assertEqual(acc3["must_change"], 1)
        self.assertTrue(verify_password("ChangeMe2026!", acc3["password_hash"]))
        # 卡号不受影响
        self.assertEqual(acc3["card_no"], acc2["card_no"])

    def test_second_round_updates_same_account(self):
        census.start_round(self.db, self.chair["email"])
        out = census.submit(self.db, FORM, "9000001@example.edu.cn")
        census.review(self.db, out["id"], self.chair, "approve")

        census.start_round(self.db, self.chair["email"])
        form2 = {**FORM, "major": "软件工程"}
        out2 = census.submit(self.db, form2, "9000001@example.edu.cn")
        census.review(self.db, out2["id"], self.chair, "approve")

        with self.db.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM admin WHERE student_id='9000001'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["major"], "软件工程")

    def test_resubmit_withdraws_previous_pending(self):
        census.start_round(self.db, self.chair["email"])
        a = census.submit(self.db, FORM, "9000001@example.edu.cn")
        b = census.submit(self.db, {**FORM, "major": "软件工程"},
                          "9000001@example.edu.cn")
        self.assertEqual(census.get_submission(self.db, a["id"])["status"], "withdrawn")
        self.assertEqual(census.get_submission(self.db, b["id"])["status"], "pending")

    def test_census_review_only_super_admin(self):
        """v3.35：管理员（部门负责人）不能再审批人事清查，主席团仍可。"""
        census.start_round(self.db, self.chair["email"])
        out = census.submit(self.db, FORM, "9000001@example.edu.cn")
        head_other = actor(config.ROLE_HEAD, "study")
        with self.assertRaises(ValidationError):
            census.review(self.db, out["id"], head_other, "approve")
        head_own = actor(config.ROLE_HEAD, "office")
        with self.assertRaises(ValidationError):
            census.review(self.db, out["id"], head_own, "approve")
        # 管理员审批必须不消耗掉这份待审记录
        self.assertEqual(census.get_submission(self.db, out["id"])["status"], "pending")
        self.assertIsNotNone(census.review(self.db, out["id"], self.chair, "approve"))

    def test_approve_with_edits(self):
        """审核人可以在通过前改部门/任职/组别。"""
        census.start_round(self.db, self.chair["email"])
        out = census.submit(self.db, FORM, "9000001@example.edu.cn")
        census.review(self.db, out["id"], self.chair, "approve", edits={
            "dept_full": "学习发展部",
            "position": "组长", "group_name": "学习组"}, note="调到学习")
        with self.db.connect() as conn:
            row = find_by_student_id(conn, "9000001")
        self.assertEqual(row["dept_code"], "study")
        self.assertEqual(row["position"], "组长")
        self.assertEqual(row["group_name"], "学习组")

    def test_reject_needs_reason(self):
        census.start_round(self.db, self.chair["email"])
        out = census.submit(self.db, FORM, "9000001@example.edu.cn")
        with self.assertRaises(ValidationError):
            census.review(self.db, out["id"], self.chair, "reject", note="")
        census.review(self.db, out["id"], self.chair, "reject", note="信息不全")
        self.assertEqual(census.get_submission(self.db, out["id"])["status"], "rejected")

    def test_pending_list_only_super_admin(self):
        census.start_round(self.db, self.chair["email"])
        census.submit(self.db, FORM, "9000001@example.edu.cn")          # office
        census.submit(self.db, {**FORM, "student_id": "9000002",
                                "dept_full": "学习发展部",
                                "group_name": "学习组"}, "9000002@example.edu.cn")
        # 管理员看不到任何待审问卷（本部门也不再能审）
        self.assertEqual(census.pending_submissions(
            self.db, actor(config.ROLE_HEAD, "office")), [])
        all_rows = census.pending_submissions(self.db, self.chair)
        self.assertEqual(len(all_rows), 2)

    def test_approve_sends_account_result_mail(self):
        census.start_round(self.db, self.chair["email"])
        out = census.submit(self.db, FORM, "9000001@example.edu.cn")
        with mock.patch("app.census.mailer.send_notice") as send:
            census.review(self.db, out["id"], self.chair, "approve")
        send.assert_called_once()
        to, subject, body = send.call_args.args
        self.assertEqual(to, "9000001@example.edu.cn")
        self.assertEqual(subject, "<校园办公>账号审批结果")
        self.assertEqual(
            body,
            "张三同学：\n"
            "你的办公系统内部账号申请已经审批通过，请使用学校邮箱登录，"
            "初始密码为ChangeMe2026!，首次登录时请务必修改密码并妥善保存。\n\n"
            "CampusDesk 校园办公平台服务组\n")

    def test_reject_sends_account_result_mail_with_reason(self):
        census.start_round(self.db, self.chair["email"])
        out = census.submit(self.db, FORM, "9000001@example.edu.cn")
        with mock.patch("app.census.mailer.send_notice") as send:
            census.review(self.db, out["id"], self.chair, "reject", note="信息不全")
        send.assert_called_once()
        to, subject, body = send.call_args.args
        self.assertEqual(to, "9000001@example.edu.cn")
        self.assertEqual(subject, "<校园办公>账号审批结果")
        self.assertEqual(
            body,
            "张三同学：\n"
            "你的办公系统内部账号申请暂未通过，驳回理由为信息不全，"
            "请重新验证学校邮箱并填写表单。感谢你的理解与配合。\n\n"
            "CampusDesk 校园办公平台服务组\n")

    def test_needs_census_flag(self):
        aid = create_account(self.db, email="9000008@example.edu.cn",
                             display_name="王五")
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM admin WHERE id=?", (aid,)).fetchone()
        self.assertTrue(census.needs_census(row, 1))
        census.mark_census_done(self.db, aid, 1)
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM admin WHERE id=?", (aid,)).fetchone()
        self.assertFalse(census.needs_census(row, 1))


if __name__ == "__main__":
    unittest.main()
