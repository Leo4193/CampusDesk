"""部门云盘领域测试：命名、权限、容量、移动、递归删除、打包。"""

from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

from app import config, drive
from app.db import DB
from app.service import ValidationError


def actor(role, dept="office", account_id=1, name="张三", sid="9000001"):
    return {"id": account_id, "role": role, "dept_code": dept,
            "email": f"{sid}@example.edu.cn", "display_name": name,
            "student_id": sid}


class TestDriveDomain(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = DB(self.root / "app.db")
        self.member = actor(config.ROLE_MEMBER, "office", 1)
        self.head = actor(config.ROLE_HEAD, "office", 2)
        self.other_head = actor(config.ROLE_HEAD, "study", 3)
        self.chair = actor(config.ROLE_PRESIDIUM, "office", 4)

    def tearDown(self):
        self.tmp.cleanup()

    def _file(self, name: str, data: bytes = b"hello") -> str:
        p = self.root / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return str(p)

    # -- 可见性 --
    def test_accessible_departments(self):
        self.assertEqual(len(drive.accessible_depts(self.member)), 1)
        self.assertEqual(drive.accessible_depts(self.member)[0]["code"], "office")
        self.assertEqual(len(drive.accessible_depts(self.chair)), 6)
        self.assertIsNotNone(drive.require_dept(self.member, "office"))
        with self.assertRaises(ValidationError):
            drive.require_dept(self.member, "study")
        with self.assertRaises(ValidationError):
            drive.require_dept(self.head, "study")
        self.assertIsNotNone(drive.require_dept(self.chair, "study"))

    # -- 文件夹 --
    def test_folder_create_nested_and_duplicate(self):
        fid = drive.create_folder(self.db, self.member, "office", None, "交接")
        sub = drive.create_folder(self.db, self.member, "office", fid, "2025")
        with self.assertRaises(ValidationError):
            drive.create_folder(self.db, self.member, "office", None, "交接")
        trail = drive.breadcrumb(self.db, "office", sub)
        self.assertEqual([x["name"] for x in trail], ["交接", "2025"])
        self.assertEqual([i["name"] for i in drive.list_items(self.db, "office", None)],
                         ["交接"])

    def test_folder_name_validation(self):
        for bad in ("", "  ", "../x", "a/b", "a\\b", "x" * 61):
            with self.assertRaises(ValidationError, msg=bad):
                drive.create_folder(self.db, self.member, "office", None, bad)

    # -- 上传 --
    def test_upload_any_format_and_unique_names(self):
        path = self._file("a.bin", b"x" * 10)
        first = drive.save_upload(self.db, self.member, "office", None,
                                  path=path, name="data.bin", size=10)
        second = drive.save_upload(self.db, self.member, "office", None,
                                   path=path, name="data.bin", size=10)
        names = [i["name"] for i in drive.list_items(self.db, "office", None)]
        self.assertEqual(names, ["data (2).bin", "data.bin"])
        self.assertNotEqual(first, second)

    def test_folder_path_creates_nested(self):
        parent = drive.ensure_folder_path(self.db, self.member, "office", None,
                                          ["交接", "2025", "文档"])
        trail = drive.breadcrumb(self.db, "office", parent)
        self.assertEqual([x["name"] for x in trail], ["交接", "2025", "文档"])
        # 再传一次复用同一批文件夹
        again = drive.ensure_folder_path(self.db, self.member, "office", None,
                                         ["交接", "2025", "文档"])
        self.assertEqual(parent, again)

    # -- 容量 --
    def test_quota_limit(self):
        with mock.patch.object(config, "DRIVE_QUOTA_BYTES", 1000):
            drive.save_upload(self.db, self.member, "office", None,
                              path=self._file("q1.bin"), name="q1.bin", size=600)
            with self.assertRaises(ValidationError) as ctx:
                drive.save_upload(self.db, self.member, "office", None,
                                  path=self._file("q2.bin"), name="q2.bin", size=600)
            self.assertIn("空间不足", str(ctx.exception))
            # 没超就可以
            drive.save_upload(self.db, self.member, "office", None,
                              path=self._file("q3.bin"), name="q3.bin", size=300)

    # -- 移动 --
    def test_move_and_cycle_guard(self):
        folder = drive.create_folder(self.db, self.member, "office", None, "A")
        child = drive.create_folder(self.db, self.member, "office", folder, "B")
        item = drive.save_upload(self.db, self.member, "office", None,
                                 path=self._file("m.txt"), name="m.txt", size=5)
        drive.move(self.db, self.member, "office", item, folder)
        self.assertEqual(drive.get_item(self.db, item)["parent_id"], folder)
        drive.move(self.db, self.member, "office", item, None)
        self.assertIsNone(drive.get_item(self.db, item)["parent_id"])
        with self.assertRaises(ValidationError):
            drive.move(self.db, self.member, "office", folder, child)
        with self.assertRaises(ValidationError):
            drive.move(self.db, self.member, "office", folder, folder)

    # -- 重命名 --
    def test_rename_file_and_folder(self):
        item = drive.save_upload(self.db, self.member, "office", None,
                                 path=self._file("old.txt"), name="old.txt", size=4)
        self.assertEqual(drive.rename(self.db, self.member, "office", item, "新名字.txt"),
                         "新名字.txt")
        self.assertEqual(drive.get_item(self.db, item)["name"], "新名字.txt")
        # 只传主名也可以，扩展名保持不变
        self.assertEqual(drive.rename(self.db, self.member, "office", item, "只改主名"),
                         "只改主名.txt")
        # 试图改扩展名也会被固定回 .txt
        changed = drive.rename(self.db, self.member, "office", item, "想改成.pdf")
        self.assertEqual(changed, "想改成.pdf.txt")
        # 同名是允许的（no-op）
        drive.rename(self.db, self.member, "office", item, "想改成.pdf.txt")
        # 同目录重名拒绝
        drive.save_upload(self.db, self.member, "office", None,
                          path=self._file("other.txt"), name="other.txt", size=4)
        with self.assertRaises(ValidationError):
            drive.rename(self.db, self.member, "office", item, "other.txt")
        # 文件夹也能改
        folder = drive.create_folder(self.db, self.member, "office", None, "旧文件夹")
        drive.rename(self.db, self.member, "office", folder, "新文件夹")
        self.assertEqual(drive.get_item(self.db, folder)["name"], "新文件夹")
        # 非法名称
        with self.assertRaises(ValidationError):
            drive.rename(self.db, self.member, "office", item, "a/b")
        # 别的部门拒绝
        with self.assertRaises(ValidationError):
            drive.rename(self.db, self.other_head, "office", item, "越权.txt")

    # -- 删除 --
    def test_delete_permissions_and_recursive(self):
        folder = drive.create_folder(self.db, self.head, "office", None, "旧交接")
        sub = drive.create_folder(self.db, self.head, "office", folder, "2024")
        f1 = drive.save_upload(self.db, self.head, "office", folder,
                               path=self._file("d1.txt"), name="d1.txt", size=1)
        f2 = drive.save_upload(self.db, self.head, "office", sub,
                               path=self._file("d2.txt"), name="d2.txt", size=1)
        with self.assertRaises(ValidationError):
            drive.delete(self.db, self.member, "office", f1)
        with self.assertRaises(ValidationError):
            drive.delete(self.db, self.other_head, "office", f1)
        count = drive.delete(self.db, self.head, "office", folder)
        self.assertEqual(count, 4)
        for item_id in (folder, sub, f1, f2):
            self.assertIsNone(drive.get_item(self.db, item_id))
        # 主席团可删任意部门
        study_folder = drive.create_folder(self.db, self.chair, "study", None, "B")
        drive.delete(self.db, self.chair, "study", study_folder)

    # -- 打包 --
    def test_zip_items(self):
        folder = drive.create_folder(self.db, self.member, "office", None, "交接")
        f1 = drive.save_upload(self.db, self.member, "office", None,
                               path=self._file("z1.txt", b"111"), name="z1.txt", size=3)
        f2 = drive.save_upload(self.db, self.member, "office", folder,
                               path=self._file("z2.txt", b"2222"), name="z2.txt", size=4)
        data, count, total = drive.zip_items(self.db, "office", [f1, folder])
        self.assertEqual(count, 2)
        self.assertEqual(total, 7)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
            self.assertEqual(names, ["z1.txt", "交接/z2.txt"])
            self.assertEqual(zf.read("交接/z2.txt"), b"2222")
        # 只选子项也只会出现子项
        data2, count2, _ = drive.zip_items(self.db, "office", [f2])
        self.assertEqual(count2, 1)
        # 不同部门的 id 会被忽略
        with self.assertRaises(ValidationError):
            drive.zip_items(self.db, "study", [f1])


if __name__ == "__main__":
    unittest.main()
