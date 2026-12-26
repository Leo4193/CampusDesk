"""账号、角色与权限的单元测试。"""

from __future__ import annotations

import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

from app import config
from app.accounts import (
    can_approve_expense,
    can_review_census,
    can_view_card,
    create_account,
    find_by_email,
    has_permission,
    is_school_email,
    mask_card,
    password_expired,
    password_issues,
    student_id_from_email,
    set_password,
    visible_card,
)
from app.db import DB


class TestEmail(unittest.TestCase):
    def test_accepts_seven_digit_school(self):
        self.assertTrue(is_school_email("9000021@example.edu.cn"))
        self.assertEqual(student_id_from_email("9000021@example.edu.cn"), "9000021")

    def test_rejects_other_domains_and_lengths(self):
        for bad in ["9000021@qq.com", "299999@example.edu.cn",
                    "29999999@example.edu.cn", "abc@example.edu.cn", ""]:
            self.assertFalse(is_school_email(bad), bad)


class TestPasswordPolicy(unittest.TestCase):
    def test_short(self):
        issues = password_issues("Ab1!")
        self.assertTrue(any("10 位" in i for i in issues))

    def test_needs_three_classes(self):
        # 只有小写 + 数字 → 2 类
        self.assertTrue(password_issues("abcdefgh123"))

    def test_strong(self):
        self.assertEqual(password_issues("Abcdef1234!"), [])
        self.assertEqual(password_issues("abcdEFGH12"), [])   # 大小写+数字 = 3 类

    def test_repeated_char_rejected(self):
        self.assertTrue(password_issues("aaaaaaaaaaaa"))

    def test_expiry(self):
        now = datetime(2026, 1, 1, 12, 0, 0)
        fresh = {"password_changed_at": (now - timedelta(days=10)).strftime("%Y-%m-%d %H:%M:%S")}
        old = {"password_changed_at": (now - timedelta(days=61)).strftime("%Y-%m-%d %H:%M:%S")}
        self.assertFalse(password_expired(fresh, now))
        self.assertTrue(password_expired(old, now))
        self.assertTrue(password_expired({"password_changed_at": None}, now))


class TestPermissions(unittest.TestCase):
    def row(self, role, dept="office", account_id=1):
        return {"id": account_id, "role": role, "dept_code": dept, "card_no": "6228480402564890018"}

    def test_cert_approval_only_presidium_and_root(self):
        self.assertFalse(has_permission(self.row(config.ROLE_HEAD), "cert.approve"))
        self.assertFalse(has_permission(self.row(config.ROLE_MEMBER), "cert.approve"))
        self.assertTrue(has_permission(self.row(config.ROLE_PRESIDIUM), "cert.approve"))
        self.assertTrue(has_permission(self.row(config.ROLE_ROOT), "cert.approve"))

    def test_expense_two_stages(self):
        head = self.row(config.ROLE_HEAD, "study")
        chair = self.row(config.ROLE_PRESIDIUM)
        member = self.row(config.ROLE_MEMBER)
        self.assertTrue(can_approve_expense(head, "dept", "study"))
        self.assertFalse(can_approve_expense(head, "dept", "office"))   # 跨部门不行
        self.assertFalse(can_approve_expense(head, "chair", "study"))   # 主席团级不行
        self.assertTrue(can_approve_expense(chair, "chair", "study"))
        self.assertFalse(can_approve_expense(member, "dept", "study"))

    def test_unarchive_only_root(self):
        self.assertFalse(has_permission(self.row(config.ROLE_PRESIDIUM), "expense.unarchive"))
        self.assertTrue(has_permission(self.row(config.ROLE_ROOT), "expense.unarchive"))

    def test_census_review_scope(self):
        """v3.35：人事清查审批权收归超级管理员，管理员（部门负责人）不再能审。"""
        head = self.row(config.ROLE_HEAD, "study")
        self.assertFalse(has_permission(head, "census.review"))
        self.assertFalse(can_review_census(head, "study"))     # 本部门也不行
        self.assertFalse(can_review_census(head, "office"))
        self.assertFalse(has_permission(self.row(config.ROLE_MEMBER), "census.review"))
        chair = self.row(config.ROLE_PRESIDIUM, "office")
        self.assertTrue(has_permission(chair, "census.review"))
        self.assertTrue(can_review_census(chair, "study"))
        self.assertTrue(can_review_census(self.row(config.ROLE_ROOT, "office"), "study"))

    def test_unknown_permission_raises(self):
        with self.assertRaises(KeyError):
            has_permission(self.row(config.ROLE_ROOT), "nope")


class TestCardVisibility(unittest.TestCase):
    CARD = "6228480402564890018"

    def test_mask(self):
        self.assertEqual(mask_card(self.CARD), "**** **** **** 0018")
        self.assertEqual(mask_card(""), "")
        self.assertEqual(mask_card("1234"), "****")

    def test_only_owner_and_presidium_see_full(self):
        owner = {"id": 7, "role": config.ROLE_MEMBER, "dept_code": "office",
                 "card_no": self.CARD}
        other_member = {"id": 8, "role": config.ROLE_MEMBER, "dept_code": "office",
                        "card_no": ""}
        head = {"id": 9, "role": config.ROLE_HEAD, "dept_code": "office", "card_no": ""}
        chair = {"id": 10, "role": config.ROLE_PRESIDIUM, "dept_code": "office", "card_no": ""}
        self.assertTrue(can_view_card(owner, owner["id"]))
        self.assertFalse(can_view_card(other_member, owner["id"]))
        self.assertFalse(can_view_card(head, owner["id"]))       # 部门负责人也看不到
        self.assertTrue(can_view_card(chair, owner["id"]))
        self.assertEqual(visible_card(head, owner), "**** **** **** 0018")
        self.assertEqual(visible_card(owner, owner), self.CARD)


class TestAccountDB(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "app.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_authenticate_and_password(self):
        aid = create_account(self.db, email="9000021@example.edu.cn",
                             display_name="张三", role=config.ROLE_MEMBER,
                             password="InitPass123!")
        with self.db.connect() as conn:
            row = find_by_email(conn, "9000021@example.edu.cn")
        self.assertEqual(row["id"], aid)
        self.assertEqual(row["student_id"], "9000021")
        self.assertEqual(row["role"], config.ROLE_MEMBER)
        self.assertEqual(row["must_change"], 1)

        from app.accounts import authenticate
        ok, err = authenticate(self.db, "9000021@example.edu.cn", "InitPass123!")
        self.assertEqual(err, "")
        self.assertIsNotNone(ok)
        bad, err2 = authenticate(self.db, "9000021@example.edu.cn", "wrong")
        self.assertIsNone(bad)
        self.assertIn("不正确", err2)

        set_password(self.db, aid, "NewPass1234!")
        with self.db.connect() as conn:
            row = find_by_email(conn, "9000021@example.edu.cn")
        self.assertEqual(row["must_change"], 0)
        self.assertIsNotNone(row["password_changed_at"])

    def test_weak_password_rejected(self):
        aid = create_account(self.db, email="9000020@example.edu.cn", display_name="李四")
        with self.assertRaises(ValueError):
            set_password(self.db, aid, "short")

    def test_legacy_admin_becomes_root(self):
        with self.db.connect() as conn:
            conn.execute(
                "INSERT INTO admin(username, password_hash, email, active)"
                " VALUES('admin', 'x', '9000019@example.edu.cn', 1)")
        # 重新打开触发迁移
        db2 = DB(Path(self.tmp.name) / "app.db")
        with db2.connect() as conn:
            row = conn.execute("SELECT * FROM admin WHERE username='admin'").fetchone()
        self.assertEqual(row["role"], config.ROLE_ROOT)
        self.assertEqual(row["student_id"], "9000019")

    def test_new_tables_exist(self):
        with self.db.connect() as conn:
            names = {r[0] for r in conn.execute(
                "SELECT name FROM sqlite_master WHERE type='table'")}
        for t in ("census", "census_submission", "certificate", "activity",
                  "expense", "expense_file", "audit_log"):
            self.assertIn(t, names)


if __name__ == "__main__":
    unittest.main()
