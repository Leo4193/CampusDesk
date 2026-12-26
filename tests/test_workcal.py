"""工作日历领域测试：学期、周次、可见范围、工作条目、文件关联。"""

from __future__ import annotations

import tempfile
import unittest
from datetime import date
from pathlib import Path

from app import config, drive, workcal
from app.db import DB
from app.service import ValidationError


def actor(role, dept="office", account_id=1, name="张三", sid="9000001"):
    return {"id": account_id, "role": role, "dept_code": dept,
            "email": f"{sid}@example.edu.cn", "display_name": name,
            "student_id": sid}


class WorkcalTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.db = DB(self.root / "app.db")
        self.member = actor(config.ROLE_MEMBER, "office", 1, "张三")
        self.head = actor(config.ROLE_HEAD, "office", 2, "李四")
        self.chair = actor(config.ROLE_PRESIDIUM, "office", 3, "王五")
        self.sy, self.season = workcal.current_term(date(2026, 12, 1))
        self.term_id = workcal.ensure_term(self.db, self.chair, self.sy, self.season)

    def tearDown(self):
        self.tmp.cleanup()

    # -- 学期 --
    def test_current_term_by_month(self):
        self.assertEqual(workcal.current_term(date(2026, 12, 1)),
                         ("2026-2027", "autumn"))
        self.assertEqual(workcal.current_term(date(2027, 3, 1)),
                         ("2026-2027", "spring"))
        self.assertEqual(workcal.current_term(date(2027, 9, 1)),
                         ("2027-2028", "autumn"))

    def test_previous_term(self):
        self.assertEqual(workcal.previous_term("2026-2027", "autumn"),
                         ("2025-2026", "spring"))
        self.assertEqual(workcal.previous_term("2026-2027", "spring"),
                         ("2026-2027", "autumn"))

    def test_term_options_for_december(self):
        opts = workcal.term_options(date(2026, 12, 1))
        self.assertEqual([(o["school_year"], o["season"]) for o in opts],
                         [("2026-2027", "autumn"), ("2025-2026", "spring")])
        self.assertTrue(opts[0]["is_current"])
        self.assertEqual(opts[0]["label"], "2026-2027学年秋季学期")
        self.assertEqual(opts[1]["label"], "2025-2026学年春季学期")

    def test_set_term_requires_chair_and_monday(self):
        with self.assertRaises(ValidationError):
            workcal.set_term(self.db, self.member, self.sy, self.season,
                             date(2026, 8, 31))
        with self.assertRaises(ValidationError):
            workcal.set_term(self.db, self.chair, self.sy, self.season,
                             date(2026, 9, 1))          # 周二
        workcal.set_term(self.db, self.chair, self.sy, self.season, date(2026, 8, 31))
        row = workcal.get_term(self.db, self.sy, self.season)
        self.assertEqual(row["start_date"], "2026-08-31")

    # -- 周次 --
    def test_week_rows(self):
        term = workcal.get_term(self.db, self.sy, self.season)
        rows = workcal.week_rows(term)
        self.assertEqual(len(rows), 18)
        self.assertEqual(rows[0]["label"], "预备周 1")
        self.assertEqual(rows[1]["label"], "预备周 2")
        self.assertEqual(rows[2]["label"], "第 1 周")
        self.assertEqual(rows[-1]["label"], "第 16 周")
        # 未设置开学日时没有日期
        self.assertEqual(rows[0]["range_text"], "")
        # 开学日 = 第 1 教学周的周一；预备周日期由它往前推两周
        workcal.set_term(self.db, self.chair, self.sy, self.season, date(2026, 9, 14))
        rows = workcal.week_rows(workcal.get_term(self.db, self.sy, self.season))
        self.assertEqual(rows[2]["monday"], date(2026, 9, 14))       # 第 1 周
        self.assertEqual(rows[2]["sunday"], date(2026, 9, 20))
        self.assertEqual(rows[0]["monday"], date(2026, 8, 31))       # 预备周 1
        self.assertEqual(rows[1]["monday"], date(2026, 9, 7))        # 预备周 2
        self.assertEqual(rows[0]["monday"].weekday(), 0)

    def test_week_label(self):
        self.assertEqual(workcal.week_label(0), "预备周 1")
        self.assertEqual(workcal.week_label(1), "预备周 2")
        self.assertEqual(workcal.week_label(2), "第 1 周")
        self.assertEqual(workcal.week_label(17), "第 16 周")

    # -- 工作 --
    def test_create_requires_head(self):
        with self.assertRaises(ValidationError):
            workcal.create_item(self.db, self.member, self.term_id,
                                kind="daily", title="成员新建", weeks=[0],
                                host_dept="office")
        item = workcal.create_item(self.db, self.head, self.term_id,
                                   kind="daily", title="负责人新建", weeks=[0],
                                   host_dept="office")
        self.assertIsNotNone(workcal.get_item(self.db, item))

    def _mk(self, **kw):
        data = dict(kind="daily", title="例会", weeks=[2, 3, 4, 5])
        data.update(kw)
        return workcal.create_item(self.db, kw.pop("actor", self.member),
                                   self.term_id, **data)

    def test_create_and_validate(self):
        item = workcal.create_item(self.db, self.head, self.term_id,
                                   kind="event", title="迎新晚会", owner="综合",
                                   visibility="all", weeks=[2, 3, 4],
                                   note="筹备", host_dept="office")
        row = workcal.get_item(self.db, item)
        self.assertEqual(row["title"], "迎新晚会")
        self.assertEqual(row["kind"], "event")
        with self.assertRaises(ValidationError):
            workcal.create_item(self.db, self.head, self.term_id,
                                kind="daily", title="", weeks=[0, 1],
                                host_dept="office")
        # 日常工作可以任意多选周（非连续也合法）
        multi = workcal.create_item(self.db, self.head, self.term_id,
                                    kind="daily", title="隔周例会",
                                    weeks=[5, 2, 7], host_dept="office")
        self.assertEqual(workcal.item_weeks(workcal.get_item(self.db, multi)),
                         [2, 5, 7])
        # 综合活动必须连续
        with self.assertRaises(ValidationError):
            workcal.create_item(self.db, self.head, self.term_id,
                                kind="event", title="x", weeks=[2, 5],
                                host_dept="office")
        with self.assertRaises(ValidationError):
            workcal.create_item(self.db, self.head, self.term_id,
                                kind="daily", title="x", weeks=[0, 18],
                                host_dept="office")
        with self.assertRaises(ValidationError):
            workcal.create_item(self.db, self.head, self.term_id,
                                kind="unknown", title="x", weeks=[0, 1],
                                host_dept="office")

    def test_admin_only_needs_head(self):
        # 普通成员连新建都不允许，更不用说「仅管理员可见」
        with self.assertRaises(ValidationError):
            workcal.create_item(self.db, self.member, self.term_id,
                                kind="daily", title="内部", visibility="admin",
                                weeks=[0, 1], host_dept="office")
        item = workcal.create_item(self.db, self.head, self.term_id,
                                   kind="daily", title="内部", visibility="admin",
                                   weeks=[0, 1], host_dept="office")
        self.assertIsNotNone(workcal.get_item(self.db, item))

    def test_visibility_filter(self):
        workcal.create_item(self.db, self.head, self.term_id, kind="daily",
                            title="公开工作", visibility="all",
                            weeks=[0, 1], host_dept="office")
        workcal.create_item(self.db, self.head, self.term_id, kind="daily",
                            title="内部工作", visibility="admin",
                            weeks=[0, 1], host_dept="office")
        mine = workcal.list_items(self.db, self.term_id, self.member, "office")
        self.assertEqual([x["title"] for x in mine], ["公开工作"])
        boss = workcal.list_items(self.db, self.term_id, self.head, "office")
        self.assertEqual(sorted(x["title"] for x in boss), ["公开工作", "内部工作"])

    def test_sub_items(self):
        parent = workcal.create_item(self.db, self.head, self.term_id,
                                     kind="event", title="主工作",
                                     weeks=[2, 3, 4, 5, 6, 7, 8],
                                     host_dept="office")
        child = workcal.create_item(self.db, self.head, self.term_id,
                                    kind="daily", title="子工作",
                                    weeks=[3, 4], parent_id=parent)
        roots = workcal.list_items(self.db, self.term_id, self.member, "office")
        self.assertEqual(len(roots), 1)
        self.assertEqual([c["title"] for c in roots[0]["children"]], ["子工作"])
        with self.assertRaises(ValidationError):
            workcal.create_item(self.db, self.head, self.term_id,
                                kind="daily", title="孙工作", weeks=[3, 4],
                                parent_id=child)

    def test_edit_and_delete_permissions(self):
        mine = workcal.create_item(self.db, self.head, self.term_id,
                                   kind="daily", title="我的工作",
                                   weeks=[0, 1, 2], host_dept="office")
        others = workcal.create_item(self.db, self.head, self.term_id,
                                     kind="daily", title="别人的工作",
                                     weeks=[0, 1, 2], host_dept="office")
        workcal.update_item(self.db, self.head, mine, title="改名了",
                            weeks=[1, 2, 3])
        self.assertEqual(workcal.get_item(self.db, mine)["title"], "改名了")
        # 普通成员没有编辑权限
        with self.assertRaises(ValidationError):
            workcal.update_item(self.db, self.member, mine, title="篡改")
        # 删除：部门负责人也不行，只有主席团 / root
        with self.assertRaises(ValidationError):
            workcal.delete_item(self.db, self.head, mine)
        with self.assertRaises(ValidationError):
            workcal.delete_item(self.db, self.member, mine)
        self.assertEqual(workcal.delete_item(self.db, self.chair, mine), 1)
        self.assertIsNone(workcal.get_item(self.db, mine))

    def test_delete_cascades_children(self):
        parent = workcal.create_item(self.db, self.head, self.term_id,
                                     kind="event", title="主", weeks=[0, 1, 2, 3],
                                     host_dept="office")
        workcal.create_item(self.db, self.head, self.term_id, kind="daily",
                            title="子", weeks=[0, 1], parent_id=parent)
        self.assertEqual(workcal.delete_item(self.db, self.chair, parent), 2)
        self.assertEqual(workcal.list_items(self.db, self.term_id, self.member, "office"), [])

    # -- 跨学期共享 --
    def test_season_data_shared_across_years(self):
        """同一季节的数据跨学年共用：今年春季 = 明年春季，秋季独立。"""
        spring_2526 = workcal.ensure_term(self.db, self.chair, "2025-2026", "spring")
        spring_2627 = workcal.ensure_term(self.db, self.chair, "2026-2027", "spring")
        item = workcal.create_item(self.db, self.head, self.term_id,   # 秋季
                                   kind="daily", title="秋季工作",
                                   weeks=[2, 3], host_dept="office")
        workcal.create_item(self.db, self.head, spring_2526, kind="daily",
                            title="春季工作", weeks=[4], host_dept="office")
        autumn = workcal.list_items(self.db, self.term_id, self.head, "office")
        self.assertEqual([x["title"] for x in autumn], ["秋季工作"])
        # 两个不同学年的春季学期，看到的是同一套春季数据
        first = workcal.list_items(self.db, spring_2526, self.head, "office")
        second = workcal.list_items(self.db, spring_2627, self.head, "office")
        self.assertEqual([x["title"] for x in first], ["春季工作"])
        self.assertEqual([x["title"] for x in second], ["春季工作"])
        # 春季学期里看不到秋季的数据
        self.assertNotIn("秋季工作", [x["title"] for x in second])
        # 在另一个学年的春季里建子工作，挂到同一主工作下
        parent = first[0]["id"]
        workcal.create_item(self.db, self.head, spring_2627, kind="daily",
                            title="春季子工作", weeks=[4], parent_id=parent)
        roots = workcal.list_items(self.db, spring_2627, self.head, "office")
        self.assertEqual([c["title"] for c in roots[0]["children"]], ["春季子工作"])
        self.assertEqual(workcal.get_item(self.db, item)["term_id"], self.term_id)

    # -- 多部门 --
    def test_multi_department_visibility(self):
        item = workcal.create_item(self.db, self.head, self.term_id,
                                   kind="event", title="跨部门活动",
                                   weeks=[2, 3], host_dept="office",
                                   participants=["study", "media"])
        depts = {d["code"]: d["role"] for d in workcal.item_depts(self.db, item)}
        self.assertEqual(depts, {"office": "host", "study": "part",
                                 "media": "part"})
        study_head = actor(config.ROLE_HEAD, "study", 9, "学习负责人")
        other = actor(config.ROLE_HEAD, "public", 10, "外联负责人")
        self.assertEqual(len(workcal.list_items(self.db, self.term_id,
                                                self.head, "office")), 1)
        self.assertEqual(len(workcal.list_items(self.db, self.term_id,
                                                study_head, "study")), 1)
        self.assertEqual(workcal.list_items(self.db, self.term_id,
                                            other, "public"), [])

    def test_only_own_department_can_host(self):
        with self.assertRaises(ValidationError):
            workcal.create_item(self.db, self.head, self.term_id,
                                kind="daily", title="越权", weeks=[0],
                                host_dept="study")
        # 主席团可以替任意部门发布
        workcal.create_item(self.db, self.chair, self.term_id,
                            kind="daily", title="主席团发布", weeks=[0],
                            host_dept="study", participants=["office"])

    def test_child_inherits_departments(self):
        parent = workcal.create_item(self.db, self.head, self.term_id,
                                     kind="event", title="主活动",
                                     weeks=[1, 2, 3], host_dept="office",
                                     participants=["study"])
        child = workcal.create_item(self.db, self.head, self.term_id,
                                    kind="daily", title="子任务",
                                    weeks=[2], parent_id=parent)
        depts = {d["code"]: d["role"] for d in workcal.item_depts(self.db, child)}
        self.assertEqual(depts, {"office": "host", "study": "part"})

    # -- 通知 --
    def test_notices(self):
        with self.assertRaises(ValidationError):
            workcal.create_notice(self.db, self.head, self.term_id, "催一下")
        workcal.create_notice(self.db, self.chair, self.term_id, "全部部门注意")
        workcal.create_notice(self.db, self.chair, self.term_id,
                              "综合专属", dept_code="office")
        # 多选部门
        workcal.create_notice(self.db, self.chair, self.term_id,
                              "学习与宣传注意", dept_code=["study", "media"])
        office = workcal.list_notices(self.db, self.term_id, "office")
        study = workcal.list_notices(self.db, self.term_id, "study")
        media = workcal.list_notices(self.db, self.term_id, "media")
        public = workcal.list_notices(self.db, self.term_id, "public")
        self.assertEqual(len(office), 2)          # 全部 + 综合
        self.assertEqual(len(study), 2)           # 全部 + 学习/宣传
        self.assertEqual(len(media), 2)
        self.assertEqual(len(public), 1)          # 只有全部
        self.assertEqual(study[0]["dept_short"], "学习、宣传")
        # 全选等价于全部部门
        self.assertEqual(workcal.clean_notice_depts(
            [d["code"] for d in config.DEPARTMENTS]), "")
        with self.assertRaises(ValidationError):
            workcal.create_notice(self.db, self.chair, self.term_id, "",
                                  dept_code="office")
        with self.assertRaises(ValidationError):
            workcal.create_notice(self.db, self.chair, self.term_id, "x",
                                  dept_code="nowhere")

    # -- 桌面固定 --
    def test_pins(self):
        a = workcal.create_item(self.db, self.head, self.term_id,
                                kind="daily", title="A", weeks=[0],
                                host_dept="office")
        b = workcal.create_item(self.db, self.head, self.term_id,
                                kind="daily", title="B", weeks=[1],
                                host_dept="office")
        # 普通成员不能自选
        with self.assertRaises(ValidationError):
            workcal.set_pins(self.db, self.member, self.term_id, [a])
        picked = workcal.set_pins(self.db, self.chair, self.term_id, [b, a, b])
        self.assertEqual(picked, [b, a])
        self.assertEqual(workcal.pinned_ids(self.db, self.chair["id"]), [b, a])
        # 按自选顺序返回
        items = workcal.items_by_ids(self.db, self.chair, [b, a], "office")
        self.assertEqual([i["title"] for i in items], ["B", "A"])
        # 清空
        workcal.set_pins(self.db, self.chair, self.term_id, [])
        self.assertEqual(workcal.pinned_ids(self.db, self.chair["id"]), [])

    def test_pin_limit(self):
        ids = [workcal.create_item(self.db, self.head, self.term_id,
                                   kind="daily", title=f"W{i}", weeks=[0],
                                   host_dept="office")
               for i in range(config.HOME_PIN_MAX + 1)]
        with self.assertRaises(ValidationError):
            workcal.set_pins(self.db, self.chair, self.term_id, ids)
        ok = workcal.set_pins(self.db, self.chair, self.term_id,
                              ids[:config.HOME_PIN_MAX])
        self.assertEqual(len(ok), config.HOME_PIN_MAX)

    # -- 文件 --
    def test_attach_drive_file(self):
        src = self.root / "材料.txt"
        src.write_bytes(b"hello")
        file_id = drive.save_upload(self.db, self.member, "office", None,
                                    path=str(src), name="材料.txt", size=5)
        item = workcal.create_item(self.db, self.head, self.term_id,
                                   kind="daily", title="带文件", weeks=[0, 1],
                                   host_dept="office")
        workcal.attach_file(self.db, self.head, item, file_id)
        files = workcal.files_for(self.db, item)
        # 批量关联
        src2 = self.root / "材料2.txt"
        src2.write_bytes(b"hi")
        file2 = drive.save_upload(self.db, self.member, "office", None,
                                  path=str(src2), name="材料2.txt", size=2)
        self.assertEqual(workcal.attach_files(self.db, self.head, item,
                                              [file2, file2]), 1)
        self.assertEqual(len(workcal.files_for(self.db, item)), 2)
        self.assertEqual([f["name"] for f in files], ["材料.txt"])
        # 重复关联不新增
        workcal.attach_file(self.db, self.head, item, file_id)
        self.assertEqual(len(workcal.files_for(self.db, item)), 2)
        # 文件夹不能当文件
        folder = drive.create_folder(self.db, self.member, "office", None, "目录")
        with self.assertRaises(ValidationError):
            workcal.attach_file(self.db, self.head, item, folder)
        # 逐个移除
        for row in list(workcal.files_for(self.db, item)):
            workcal.detach_file(self.db, self.head, item, row["link_id"])
        self.assertEqual(workcal.files_for(self.db, item), [])


if __name__ == "__main__":
    unittest.main()
