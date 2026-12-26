"""报销领域测试：金额、活动、单项、审批、归档、汇总。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from app import config, expenses
from app.accounts import create_account
from app.db import DB
from app.service import ValidationError


def actor(role, dept="office", email=None, account_id=1, name="张三", sid="9000001"):
    return {"id": account_id, "role": role, "dept_code": dept,
            "email": email or f"{sid}@example.edu.cn", "display_name": name,
            "student_id": sid}


EXPENSE = {
    "category": "traffic", "summary": "打车去会场",
    "item_name": "出租车费", "unit_price": "123.45", "quantity": 1,
    "invoice_no": "12345678", "invoice_code": "031002100311",
    "invoice_type": "电子发票", "remit_method": "转卡", "public_transfer": "否",
}


class TestAmount(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(expenses.parse_amount("123.45"), 12345)
        self.assertEqual(expenses.parse_amount("1,234.5"), 123450)
        self.assertEqual(expenses.parse_amount("100"), 10000)

    def test_invalid(self):
        for bad in ("", "0", "-1", "abc", "1.234"):
            with self.assertRaises(ValidationError, msg=bad):
                expenses.parse_amount(bad)

    def test_text(self):
        self.assertEqual(expenses.amount_text(12345), "123.45")


class TestExpenseFlow(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "app.db")
        self.member = actor(config.ROLE_MEMBER, "office", account_id=1)
        self.head = actor(config.ROLE_HEAD, "office", account_id=2,
                          email="head@example.edu.cn", sid="9000002")
        self.chair = actor(config.ROLE_PRESIDIUM, "office", account_id=3,
                           email="chair@example.edu.cn", sid="9000003")
        self.root = actor(config.ROLE_ROOT, "office", account_id=4,
                          email="admin@example.edu.cn", sid="9000019")

    def tearDown(self):
        self.tmp.cleanup()

    def make_activity(self):
        return expenses.create_activity(
            self.db, self.head, name="25秋同期声音乐会", dept_code="office",
            start="2026-11-01", end="2026-11-01",
            plan_path="/tmp/plan.pdf", plan_name="策划案.pdf")

    def test_code_format_and_unique(self):
        a = self.make_activity()
        b = self.make_activity()
        self.assertRegex(a["code"], r"^\d{8}\d{3}$")
        self.assertEqual(len(a["code"]), 11)
        self.assertNotEqual(a["code"], b["code"])

    def test_activity_optional_files_and_valid_dates(self):
        # 三项材料都可以先空着建活动（导出决算/归档前才要求齐全）
        out = expenses.create_activity(self.db, self.head, name="空附件活动",
                                       dept_code="office", start="2026-11-01",
                                       end="2026-11-02")
        self.assertEqual(expenses.missing_activity_files(self.db, out["id"]),
                         ["策划案", "人员清单", "活动通知"])
        with self.assertRaises(ValidationError):
            expenses.create_activity(self.db, self.head, name="x", dept_code="office",
                                     start="2026-11-03", end="2026-11-02",
                                     plan_path="/tmp/p.pdf", plan_name="p.pdf")

    def test_add_submit_approve_flow(self):
        act = self.make_activity()
        eid = expenses.add_expense(self.db, self.member, act["id"], EXPENSE)

        # 未传附件不能提交
        with self.assertRaises(ValidationError):
            expenses.submit_expense(self.db, self.member, eid)

        for kind in ("order", "payment"):
            expenses.add_file(self.db, eid, kind=kind, path=f"/tmp/{kind}.jpg",
                              name=f"{kind}.jpg", mime="image/jpeg", size=100,
                              sha256="x")
        expenses.add_file(self.db, eid, kind="invoice", path="/tmp/inv.pdf",
                          name="inv.pdf", mime="application/pdf", size=200,
                          sha256="y")
        expenses.submit_expense(self.db, self.member, eid)

        # 主席级不能跳过部门级
        with self.assertRaises(ValidationError):
            expenses.approve(self.db, self.chair, eid, "chair")
        # 普通成员不能审批
        with self.assertRaises(ValidationError):
            expenses.approve(self.db, self.member, eid, "dept")
        # 部门级
        expenses.approve(self.db, self.head, eid, "dept")
        # 部门级不能重复
        with self.assertRaises(ValidationError):
            expenses.approve(self.db, self.head, eid, "dept")
        # 主席级
        expenses.approve(self.db, self.chair, eid, "chair")
        row = expenses.get_expense(self.db, eid)
        self.assertEqual(row["status"], "approved")

    def test_cross_department_head_cannot_approve(self):
        act = self.make_activity()
        eid = expenses.add_expense(self.db, self.member, act["id"], EXPENSE)
        for kind in ("order", "payment"):
            expenses.add_file(self.db, eid, kind=kind, path="/tmp/x.jpg",
                              name="x.jpg", mime="image/jpeg", size=1, sha256="z")
        expenses.add_file(self.db, eid, kind="invoice", path="/tmp/i.pdf",
                          name="i.pdf", mime="application/pdf", size=1, sha256="w")
        expenses.submit_expense(self.db, self.member, eid)
        other_head = actor(config.ROLE_HEAD, "study", account_id=9,
                           email="h2@example.edu.cn", sid="9000008")
        with self.assertRaises(ValidationError):
            expenses.approve(self.db, other_head, eid, "dept")

    def test_reject_then_edit(self):
        act = self.make_activity()
        eid = expenses.add_expense(self.db, self.member, act["id"], EXPENSE)
        for kind in ("order", "payment"):
            expenses.add_file(self.db, eid, kind=kind, path="/tmp/x.jpg",
                              name="x.jpg", mime="image/jpeg", size=1, sha256="z")
        expenses.add_file(self.db, eid, kind="invoice", path="/tmp/i.pdf",
                          name="i.pdf", mime="application/pdf", size=1, sha256="w")
        expenses.submit_expense(self.db, self.member, eid)
        expenses.reject(self.db, self.head, eid, "dept", "发票信息不对")
        row = expenses.get_expense(self.db, eid)
        self.assertEqual(row["status"], "rejected")
        self.assertEqual(row["reject_reason"], "发票信息不对")
        # 被打回后可改，改完回到 editing（打回原因清掉）
        expenses.update_expense(self.db, self.member, eid, {**EXPENSE, "unit_price": "100"})
        row = expenses.get_expense(self.db, eid)
        self.assertEqual(row["status"], "editing")
        self.assertEqual(row["amount_cents"], 10000)
        self.assertFalse(row["reject_reason"])

        # 改完可以再次提交（重新走两级审批）
        expenses.submit_expense(self.db, self.member, eid)
        self.assertEqual(expenses.get_expense(self.db, eid)["status"], "submitted")
        expenses.approve(self.db, self.head, eid, "dept")
        expenses.approve(self.db, self.chair, eid, "chair")
        self.assertEqual(expenses.get_expense(self.db, eid)["status"], "approved")

        # 直接被驳回、不改内容也能再提交
        eid2 = expenses.add_expense(self.db, self.member, act["id"], EXPENSE)
        for kind in ("order", "payment"):
            expenses.add_file(self.db, eid2, kind=kind, path="/tmp/y.jpg",
                              name="y.jpg", mime="image/jpeg", size=1, sha256="z")
        expenses.add_file(self.db, eid2, kind="invoice", path="/tmp/j.pdf",
                          name="j.pdf", mime="application/pdf", size=1, sha256="w")
        expenses.submit_expense(self.db, self.member, eid2)
        expenses.reject(self.db, self.chair, eid2, "chair", "金额与支付不一致")
        self.assertEqual(expenses.get_expense(self.db, eid2)["status"], "rejected")
        expenses.submit_expense(self.db, self.member, eid2)
        self.assertEqual(expenses.get_expense(self.db, eid2)["status"], "submitted")

    def test_visibility(self):
        act = self.make_activity()
        eid = expenses.add_expense(self.db, self.member, act["id"], EXPENSE)
        self.assertEqual(len(expenses.list_expenses(self.db, act["id"], self.member)), 1)
        other = actor(config.ROLE_MEMBER, "office", account_id=7,
                      email="o@example.edu.cn", sid="9000007")
        self.assertEqual(len(expenses.list_expenses(self.db, act["id"], other)), 0)
        self.assertEqual(len(expenses.list_expenses(self.db, act["id"], self.head)), 1)

    def test_presidium_single_approval_completes_both_stages(self):
        act = self.make_activity()
        eid = expenses.add_expense(self.db, self.member, act["id"], EXPENSE)
        with self.db.tx() as conn:
            conn.execute("UPDATE expense SET status='submitted' WHERE id=?", (eid,))
        # 超级管理员一次审批即通过两级
        expenses.approve(self.db, self.chair, eid, "dept")
        row = expenses.get_expense(self.db, eid)
        self.assertEqual(row["status"], "approved")
        self.assertTrue(row["dept_at"])
        self.assertTrue(row["chair_at"])

    def test_activity_plans_add_remove(self):
        act = self.make_activity()
        plans = expenses.list_plans(self.db, act["id"])
        self.assertEqual(len(plans), 1)          # 创建时那份
        pid = expenses.add_plan(self.db, self.head, act["id"],
                                path="/tmp/plan2.pdf", name="追加.pdf")
        self.assertEqual(len(expenses.list_plans(self.db, act["id"])), 2)
        expenses.remove_plan(self.db, self.head, act["id"], pid)
        self.assertEqual(len(expenses.list_plans(self.db, act["id"])), 1)
        # 删掉主策划案后 plan_path 同步到剩下的
        first = expenses.list_plans(self.db, act["id"])[0]["id"]
        expenses.remove_plan(self.db, self.head, act["id"], first)
        row = expenses.get_activity(self.db, act["id"])
        self.assertIsNone(row["plan_path"])

    def test_roster_and_notice_are_single_and_replace(self):
        act = self.make_activity()
        a = expenses.add_activity_file(self.db, self.head, act["id"], "roster",
                                       path="/tmp/r1.pdf", name="人员清单1.pdf")
        b = expenses.add_activity_file(self.db, self.head, act["id"], "roster",
                                       path="/tmp/r2.pdf", name="人员清单2.pdf")
        self.assertTrue(a and b)
        rosters = expenses.list_files(self.db, act["id"], "roster")
        self.assertEqual(len(rosters), 1)          # 重传即替换
        self.assertEqual(rosters[0]["name"], "人员清单2.pdf")
        expenses.add_activity_file(self.db, self.head, act["id"], "notice",
                                   path="/tmp/n.pdf", name="通知.pdf")
        self.assertEqual(expenses.missing_activity_files(self.db, act["id"]), [])

    def test_admin_is_ghost_but_can_approve(self):
        from app.accounts import (can_approve_expense, ensure_admin_account,
                                  ghost_ids, has_permission)

        aid = ensure_admin_account(self.db)
        self.assertIn(aid, ghost_ids(self.db))
        with self.db.connect() as conn:
            admin = dict(conn.execute("SELECT * FROM admin WHERE id=?",
                                      (aid,)).fetchone())
        self.assertEqual(admin["role"], config.ROLE_ROOT)
        self.assertTrue(can_approve_expense(admin, "dept", "office"))
        self.assertTrue(can_approve_expense(admin, "chair", "office"))
        self.assertTrue(has_permission(admin, "expense.export"))
        self.assertTrue(has_permission(admin, "census.people"))

    def test_update_activity(self):
        act = self.make_activity()
        expenses.update_activity(self.db, self.head, act["id"],
                                 name="改名后的活动", dept_code="study",
                                 start="2026-11-02", end="2026-11-03")
        row = expenses.get_activity(self.db, act["id"])
        self.assertEqual(row["name"], "改名后的活动")
        self.assertEqual(row["dept_code"], "study")
        self.assertEqual(row["start_date"], "2026-11-02")

        with self.db.tx() as conn:
            conn.execute("UPDATE activity SET status='archived' WHERE id=?",
                         (act["id"],))
        with self.assertRaises(ValidationError):
            expenses.update_activity(self.db, self.head, act["id"],
                                     name="再改", dept_code="study",
                                     start="2026-11-02", end="2026-11-03")

    def test_archive_and_unarchive(self):
        act = self.make_activity()
        with self.assertRaises(ValidationError):
            expenses.archive(self.db, self.head, act["id"], "25秋同期声音乐会")
        with self.assertRaises(ValidationError):
            expenses.archive(self.db, self.chair, act["id"], "错的活动名")
        # 归档要求三项附件齐全
        with self.assertRaises(ValidationError) as ctx:
            expenses.archive(self.db, self.chair, act["id"], "25秋同期声音乐会")
        self.assertIn("人员清单", str(ctx.exception))
        expenses.add_activity_file(self.db, self.chair, act["id"], "roster",
                                   path="/tmp/r.pdf", name="人员清单.pdf")
        expenses.add_activity_file(self.db, self.chair, act["id"], "notice",
                                   path="/tmp/n.pdf", name="活动通知.pdf")
        expenses.archive(self.db, self.chair, act["id"], "25秋同期声音乐会")
        self.assertEqual(expenses.get_activity(self.db, act["id"])["status"], "archived")

        # 归档后不能再加报销项、也不能改附件
        with self.assertRaises(ValidationError):
            expenses.add_expense(self.db, self.member, act["id"], EXPENSE)
        with self.assertRaises(ValidationError):
            expenses.add_activity_file(self.db, self.chair, act["id"], "plan",
                                       path="/tmp/x.pdf", name="x.pdf")

        with self.assertRaises(ValidationError):
            expenses.unarchive(self.db, self.chair, act["id"], "改一下")
        expenses.unarchive(self.db, self.root, act["id"], "金额填错")
        self.assertEqual(expenses.get_activity(self.db, act["id"])["status"], "draft")

    def test_amount_is_total_not_unit_price(self):
        """v3.19：表单填的是总金额，不再按 单价×数量 计算。"""
        act = self.make_activity()
        eid = expenses.add_expense(self.db, self.member, act["id"], {
            **EXPENSE, "quantity": 3, "amount": "45.00", "unit_price": "999"})
        row = expenses.get_expense(self.db, eid)
        self.assertEqual(row["amount_cents"], 4500)
        self.assertEqual(row["quantity"], 3)

        # 只给单价（老脚本/老表单）仍按 单价×数量 兜底
        eid2 = expenses.add_expense(self.db, self.member, act["id"], {
            **EXPENSE, "quantity": 2, "unit_price": "12.50"})
        self.assertEqual(expenses.get_expense(self.db, eid2)["amount_cents"], 2500)

        # 金额与单价都不给 → 报错
        with self.assertRaises(ValidationError):
            expenses.add_expense(self.db, self.member, act["id"], {
                **EXPENSE, "quantity": 1, "unit_price": ""})
        # 数量越界
        with self.assertRaises(ValidationError):
            expenses.add_expense(self.db, self.member, act["id"], {
                **EXPENSE, "quantity": 0, "amount": "10"})

    def test_cross_dept_head_cannot_edit(self):
        """只能申请人 / 主办部门负责人 / 主席团改，其他部门负责人不行。"""
        act = self.make_activity()                     # 综合的活动
        eid = expenses.add_expense(self.db, self.member, act["id"], EXPENSE)
        other_head = actor(config.ROLE_HEAD, "study", account_id=9,
                           email="study@example.edu.cn", sid="9000008")
        with self.assertRaises(ValidationError):
            expenses.update_expense(self.db, other_head, eid, EXPENSE)
        with self.assertRaises(ValidationError):
            expenses.submit_expense(self.db, other_head, eid)
        with self.assertRaises(ValidationError):
            expenses.delete_expense(self.db, other_head, eid)

        # 本人、主办部门负责人、主席团都可以
        expenses.update_expense(self.db, self.member, eid, EXPENSE)
        expenses.update_expense(self.db, self.head, eid, {**EXPENSE, "summary": "代改"})
        expenses.update_expense(self.db, self.chair, eid, {**EXPENSE, "summary": "主席团改"})
        self.assertFalse(expenses._can_touch(other_head,
                                             expenses.get_expense(self.db, eid),
                                             expenses.get_activity(self.db, act["id"])))
        self.assertTrue(expenses._can_touch(self.head,
                                            expenses.get_expense(self.db, eid),
                                            expenses.get_activity(self.db, act["id"])))

    def test_delete_permissions_by_status(self):
        """删除权限：申请人/管理员只能删可编辑状态；超管可删审批中与作废；
        已通过一律不能删（必须先作废）；其他人不能删。"""
        act = self.make_activity()
        activity = expenses.get_activity(self.db, act["id"])
        other_head = actor(config.ROLE_HEAD, "study", account_id=9,
                           email="study@example.edu.cn", sid="9000008")

        def add_with_files():
            eid = expenses.add_expense(self.db, self.member, act["id"], EXPENSE)
            for kind in ("order", "payment"):
                expenses.add_file(self.db, eid, kind=kind, path=f"/tmp/{kind}.jpg",
                                  name=f"{kind}.jpg", mime="image/jpeg", size=1,
                                  sha256="x")
            expenses.add_file(self.db, eid, kind="invoice", path="/tmp/i.pdf",
                              name="i.pdf", mime="application/pdf", size=1,
                              sha256="y")
            return eid

        # 编辑中：申请人、本部门负责人可删；其他部门不行
        e1 = add_with_files()
        row = expenses.get_expense(self.db, e1)
        self.assertTrue(expenses.can_delete(self.member, row, activity))
        self.assertTrue(expenses.can_delete(self.head, row, activity))
        self.assertFalse(expenses.can_delete(other_head, row, activity))
        with self.assertRaises(ValidationError):
            expenses.delete_expense(self.db, other_head, e1)
        expenses.delete_expense(self.db, self.member, e1)
        self.assertIsNone(expenses.get_expense(self.db, e1))

        # 编辑中：本部门负责人可代删
        e2 = add_with_files()
        expenses.delete_expense(self.db, self.head, e2)
        self.assertIsNone(expenses.get_expense(self.db, e2))

        # 审批中：申请人/部门负责人不能删，主席团可以
        e3 = add_with_files()
        expenses.submit_expense(self.db, self.member, e3)
        row = expenses.get_expense(self.db, e3)
        self.assertFalse(expenses.can_delete(self.member, row, activity))
        self.assertFalse(expenses.can_delete(self.head, row, activity))
        self.assertTrue(expenses.can_delete(self.chair, row, activity))
        for who in (self.member, self.head):
            with self.assertRaises(ValidationError):
                expenses.delete_expense(self.db, who, e3)
        expenses.delete_expense(self.db, self.chair, e3)
        self.assertIsNone(expenses.get_expense(self.db, e3))

        # 已通过：谁都不能删，提示先作废
        e4 = add_with_files()
        expenses.submit_expense(self.db, self.member, e4)
        expenses.approve(self.db, self.head, e4, "dept")
        expenses.approve(self.db, self.chair, e4, "chair")
        row = expenses.get_expense(self.db, e4)
        self.assertFalse(expenses.can_delete(self.chair, row, activity))
        for who in (self.member, self.head, self.chair):
            with self.assertRaises(ValidationError) as ctx:
                expenses.delete_expense(self.db, who, e4)
            self.assertIn("作废", str(ctx.exception))
        self.assertIsNotNone(expenses.get_expense(self.db, e4))

        # 作废后：申请人不能删，主席团可以
        expenses.void(self.db, self.chair, e4, "测试作废")
        row = expenses.get_expense(self.db, e4)
        self.assertFalse(expenses.can_delete(self.member, row, activity))
        self.assertTrue(expenses.can_delete(self.chair, row, activity))
        with self.assertRaises(ValidationError):
            expenses.delete_expense(self.db, self.member, e4)
        expenses.delete_expense(self.db, self.chair, e4)
        self.assertIsNone(expenses.get_expense(self.db, e4))

    def test_reorder_only_presidium(self):
        act = self.make_activity()
        a = expenses.add_expense(self.db, self.member, act["id"], EXPENSE)
        b = expenses.add_expense(self.db, self.member, act["id"],
                                 {**EXPENSE, "summary": "另一笔"})
        with self.assertRaises(ValidationError):
            expenses.reorder(self.db, self.head, act["id"], [b, a])
        expenses.reorder(self.db, self.chair, act["id"], [b, a])
        rows = expenses.list_expenses(self.db, act["id"], self.chair)
        self.assertEqual([r["id"] for r in rows], [b, a])

    def test_summary_groups(self):
        act = self.make_activity()
        e1 = expenses.add_expense(self.db, self.member, act["id"], EXPENSE)   # traffic→card
        e2 = expenses.add_expense(self.db, self.member, act["id"],
                                  {**EXPENSE, "category": "print", "unit_price": "50", "item_name": "打印物料"})  # remit
        for eid in (e1, e2):
            for kind in ("order", "payment"):
                expenses.add_file(self.db, eid, kind=kind, path="/tmp/x.jpg",
                                  name="x.jpg", mime="image/jpeg", size=1, sha256="z")
            expenses.add_file(self.db, eid, kind="invoice", path="/tmp/i.pdf",
                              name="i.pdf", mime="application/pdf", size=1, sha256="w")
            expenses.submit_expense(self.db, self.member, eid)
        s = expenses.activity_summary(self.db, act["id"])
        self.assertEqual(s["total_cents"], 12345 + 5000)
        self.assertEqual(s["card_total_cents"], 12345)
        self.assertEqual(s["remit_total_cents"], 5000)
        self.assertEqual(s["by_category"]["交通费"], 12345)
        self.assertEqual(s["by_person"][0]["amount_cents"], 17345)


if __name__ == "__main__":
    unittest.main()
