"""证明业务层测试：校验、编号、PDF 生成与审批。"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path

from app import certificates as certs
from app import config, projects
from app.codes import VoucherCodec
from app.db import DB
from app.service import ValidationError

KEY = bytes.fromhex("00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff")

PROJECT = {"id": 1, "name_cn": "测试活动样例", "name_en": "Test Activity Sample",
           "active": 1}

VOLUNTEER = {
    "name": "张三",
    "student_id": "9000000",
    "service_date": "2026-01-01",
    "project_id": 1,
    "name_en": "Zhang San",
}

WORK = {
    "name": "张三",
    "student_id": "9000000",
    "positions": [
        {"start_ym": "2023-09", "end_ym": "2024-02", "campus": "主校区",
         "dept_full": "综合事务部", "position": "志愿者"},
        {"start_ym": "2024-03", "end_ym": "2024-08", "campus": "主校区",
         "dept_full": "综合事务部", "position": "文案组组长"},
    ],
}


class TestValidation(unittest.TestCase):
    def test_volunteer_ok(self):
        clean = certs.validate_volunteer(VOLUNTEER, PROJECT)
        self.assertEqual(clean["date_cn"], "2026年1月1日")
        self.assertEqual(clean["date_en"], "Jan. 1, 2026")
        self.assertEqual(clean["activity_name"], "测试活动样例")
        self.assertEqual(clean["activity_name_en"], "Test Activity Sample")

    def test_volunteer_requires_project(self):
        with self.assertRaises(ValidationError):
            certs.validate_volunteer(VOLUNTEER, None)

    def test_volunteer_bad_student_id(self):
        with self.assertRaises(ValidationError):
            certs.validate_volunteer({**VOLUNTEER, "student_id": "123"}, PROJECT)

    def test_volunteer_bad_date(self):
        with self.assertRaises(ValidationError):
            certs.validate_volunteer({**VOLUNTEER, "service_date": "2026/01/01"},
                                     PROJECT)

    def test_volunteer_english_name_must_be_latin(self):
        with self.assertRaises(ValidationError):
            certs.validate_volunteer({**VOLUNTEER, "name_en": "张三"}, PROJECT)

    def test_work_ok(self):
        clean = certs.validate_work(WORK)
        self.assertEqual(clean["start_ym"], "2023年9月")
        self.assertEqual(clean["end_ym"], "2024年8月")
        self.assertEqual(clean["position_line"][0],
                         "2023年9月至2024年2月 任主校区综合事务部志愿者")

    def test_work_rating_not_collected_from_applicant(self):
        """绩效评级由审核人填，申请人表单里即使带了也不生效。"""
        clean = certs.validate_work({**WORK, "rating": "优秀"})
        self.assertNotIn("rating", clean)

    def test_work_overlap_rejected(self):
        bad = {**WORK, "positions": [
            {"start_ym": "2023-09", "end_ym": "2024-06", "campus": "主校区",
             "dept_full": "综合事务部", "position": "志愿者"},
            {"start_ym": "2024-03", "end_ym": "2024-08", "campus": "主校区",
             "dept_full": "综合事务部", "position": "组长"},
        ]}
        with self.assertRaises(ValidationError):
            certs.validate_work(bad)

    def test_work_end_before_start(self):
        bad = {**WORK, "positions": [
            {"start_ym": "2024-09", "end_ym": "2024-02", "campus": "主校区",
             "dept_full": "综合事务部", "position": "志愿者"},
        ]}
        with self.assertRaises(ValidationError):
            certs.validate_work(bad)

    def test_work_too_many_positions(self):
        pos = {"start_ym": "2023-09", "end_ym": "2023-10", "campus": "主校区",
               "dept_full": "综合事务部", "position": "志愿者"}
        bad = {**WORK, "positions": [pos] * (config.POSITION_RECORD_MAX + 1)}
        with self.assertRaises(ValidationError):
            certs.validate_work(bad)


class TestStorage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old_data = os.environ.get("DATA_DIR")
        os.environ["DATA_DIR"] = self.tmp.name
        self.db = DB(Path(self.tmp.name) / "app.db")
        self.codec = VoucherCodec(KEY)
        with self.db.tx() as conn:
            conn.execute(
                "INSERT INTO service_project(id, name_cn, name_en, active,"
                " created_at) VALUES(1,?,?,1,'2026-11-01 00:00:00')",
                (PROJECT["name_cn"], PROJECT["name_en"]))

    def tearDown(self):
        if self.old_data is None:
            os.environ.pop("DATA_DIR", None)
        else:
            os.environ["DATA_DIR"] = self.old_data
        self.tmp.cleanup()

    def test_work_serial_increments(self):
        a = certs.create(self.db, self.codec, config.CERT_WORK, WORK)
        b = certs.create(self.db, self.codec, config.CERT_WORK, WORK)
        today = date.today().strftime("%Y%m%d")
        self.assertEqual(a["serial"], f"{today}9000000" + "01")
        self.assertEqual(b["serial"], f"{today}9000000" + "02")
        self.assertNotEqual(a["voucher"], b["voucher"])

    def test_volunteer_uses_project_names(self):
        a = certs.create(self.db, self.codec, config.CERT_VOLUNTEER, VOLUNTEER)
        row = certs.get(self.db, a["id"])
        payload = json.loads(row["payload"])
        self.assertEqual(payload["activity_name"], "测试活动样例")
        self.assertEqual(payload["activity_name_en"], "Test Activity Sample")
        self.assertEqual(payload["project_id"], 1)

    def test_volunteer_rejects_unknown_project(self):
        with self.assertRaises(ValidationError):
            certs.create(self.db, self.codec, config.CERT_VOLUNTEER,
                         {**VOLUNTEER, "project_id": 999})

    def test_voucher_is_valid(self):
        a = certs.create(self.db, self.codec, config.CERT_VOLUNTEER, VOLUNTEER)
        self.assertIsNotNone(self.codec.check(a["voucher"]))

    def test_build_pdf_pages(self):
        vol, pages = certs.build_pdf(config.CERT_VOLUNTEER,
                                     certs.validate_volunteer(VOLUNTEER, PROJECT))
        self.assertEqual(pages, 1)
        self.assertTrue(vol.startswith(b"%PDF-"))
        work, pages2 = certs.build_pdf(config.CERT_WORK, certs.validate_work(WORK),
                                       serial="20261104200000001", rating="优秀")
        self.assertEqual(pages2, 2)
        self.assertTrue(work.startswith(b"%PDF-"))
        self.assertGreater(len(work), 100_000)

    def test_approve_volunteer_writes_pdf_and_audit(self):
        a = certs.create(self.db, self.codec, config.CERT_VOLUNTEER, VOLUNTEER)
        path = certs.approve(self.db, self.codec, a["id"], "9000019@example.edu.cn")
        self.assertTrue(Path(path).exists())
        row = certs.get(self.db, a["id"])
        self.assertEqual(row["status"], "approved")
        self.assertEqual(row["issued_by"], "9000019@example.edu.cn")
        with self.db.connect() as conn:
            log = conn.execute(
                "SELECT * FROM audit_log WHERE action='cert.approve'").fetchone()
        self.assertIsNotNone(log)
        self.assertIn("pages=1", log["detail"])

    def test_work_approve_requires_rating(self):
        a = certs.create(self.db, self.codec, config.CERT_WORK, WORK)
        with self.assertRaises(ValidationError):
            certs.approve(self.db, self.codec, a["id"], "x")
        path = certs.approve(self.db, self.codec, a["id"], "x", rating="良好")
        self.assertTrue(Path(path).exists())
        self.assertEqual(certs.get(self.db, a["id"])["rating"], "良好")

    def test_batch_approve(self):
        ids = [certs.create(self.db, self.codec, config.CERT_WORK, WORK)["id"]
               for _ in range(2)]
        out = certs.approve_batch(self.db, self.codec, ids, "x", rating="优秀")
        self.assertEqual(len(out["ok"]), 2)
        self.assertEqual(out["failed"], [])

    def test_reject_requires_reason(self):
        a = certs.create(self.db, self.codec, config.CERT_VOLUNTEER, VOLUNTEER)
        with self.assertRaises(ValidationError):
            certs.reject(self.db, a["id"], "x", "")
        certs.reject(self.db, a["id"], "x", "材料不完整")
        self.assertEqual(certs.get(self.db, a["id"])["status"], "rejected")


class TestProjects(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.db = DB(Path(self.tmp.name) / "app.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_crud_and_reuse(self):
        pid = projects.create_project(self.db, "admin@example.edu.cn",
                                      "迎新志愿", "Orientation Volunteering")
        row = projects.get_project(self.db, pid)
        self.assertEqual(row["name_en"], "Orientation Volunteering")

        projects.update_project(self.db, "admin@example.edu.cn", pid,
                                "迎新志愿服务", "Orientation Service")
        self.assertEqual(projects.get_project(self.db, pid)["name_cn"], "迎新志愿服务")

        projects.deactivate(self.db, "admin@example.edu.cn", pid)
        self.assertEqual(projects.get_project(self.db, pid)["active"], 0)
        self.assertEqual(len(projects.list_projects(self.db)), 0)

    def test_year_recorded_and_displayed(self):
        pid = projects.create_project(self.db, "a@example.edu.cn", "迎新", "Orientation", 2026)
        row = projects.get_project(self.db, pid)
        self.assertEqual(row["year"], 2026)
        # 同名不同年份允许；同名同年份拒绝
        projects.create_project(self.db, "a@example.edu.cn", "迎新", "Orientation", 2027)
        with self.assertRaises(ValueError):
            projects.create_project(self.db, "a@example.edu.cn", "迎新", "Orientation", 2026)

    def test_duplicate_rejected(self):
        projects.create_project(self.db, "a", "同名", "Same")
        with self.assertRaises(ValueError):
            projects.create_project(self.db, "a", "同名", "Same2")

    def test_english_required(self):
        with self.assertRaises(ValueError):
            projects.create_project(self.db, "a", "只有中文", "")


if __name__ == "__main__":
    unittest.main()
