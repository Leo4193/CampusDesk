"""导出测试：决算表 xlsx、材料汇编 PDF、zip 打包。"""

from __future__ import annotations

import io
import os
import tempfile
import unittest
import zipfile
from pathlib import Path

from PIL import Image, ImageDraw

from app import config, exports, expenses
from app.db import DB

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01"
       b"\x08\x06\x00\x00\x00\x1f\x15\xc4\x89\x00\x00\x00\nIDATx\x9cc\x00"
       b"\x01\x00\x00\x05\x00\x01\r\n-\xb4\x00\x00\x00\x00IEND\xaeB`\x82")
PDF = b"%PDF-1.4\n1 0 obj<<>>endobj\ntrailer<<>>\n%%EOF\n"


def actor(role="head", dept="office", account_id=1, name="李四", sid="9000002"):
    return {"id": account_id, "role": role, "dept_code": dept,
            "email": f"{sid}@example.edu.cn", "display_name": name,
            "student_id": sid}


class TestPeopleXlsx(unittest.TestCase):
    def test_template_filled_with_active_people(self):
        from openpyxl import load_workbook
        import io
        from app import exports

        rows = [
            {"payload": {"name": "张三", "gender": "男", "grade": "2024级",
                         "college": "电子与信息工程学院", "major": "软件工程",
                         "dept_full": "综合事务部",
                         "dept_short": "综合", "position": "组长",
                         "group_name": "文案组", "birthday": "2004-01-01",
                         "phone": "13800000000"},
             "student_id": "9000001", "active": True},
            {"payload": {"name": "李四", "gender": "女", "grade": "2023级",
                         "college": "经济与管理学院", "major": "会计学",
                         "dept_full": "学习发展部",
                         "dept_short": "学习", "position": "志愿者",
                         "group_name": "策划组", "birthday": "2003-02-02",
                         "phone": "13900000000"},
             "student_id": "9000002", "active": True},
        ]
        data = exports.people_xlsx(rows)
        wb = load_workbook(io.BytesIO(data))
        self.assertIn("总表", wb.sheetnames)
        ws = wb["总表"]
        self.assertEqual(ws.cell(row=1, column=2).value, "姓名")
        self.assertEqual(ws.cell(row=2, column=2).value, "张三")
        self.assertEqual(ws.cell(row=2, column=3).value, "9000001")
        self.assertEqual(ws.cell(row=3, column=2).value, "李四")
        # 部门 sheet 也填了
        self.assertEqual(wb["综合"].cell(row=2, column=2).value, "张三")
        self.assertEqual(wb["学习"].cell(row=2, column=2).value, "李四")


class TestExports(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.old = os.environ.get("DATA_DIR")
        os.environ["DATA_DIR"] = self.tmp.name
        self.root = Path(self.tmp.name)
        self.db = DB(self.root / "app.db")
        self.head = actor()
        self.act_created = expenses.create_activity(
            self.db, self.head, name="25秋同期声音乐会", dept_code="office",
            start="2026-11-01", end="2026-11-01",
            plan_path=str(self._write("plan.pdf", PDF)), plan_name="策划案.pdf")
        self.act = expenses.get_activity(self.db, self.act_created["id"])

    def tearDown(self):
        if self.old is None:
            os.environ.pop("DATA_DIR", None)
        else:
            os.environ["DATA_DIR"] = self.old
        self.tmp.cleanup()

    def _write(self, name: str, data: bytes) -> Path:
        p = self.root / name
        p.write_bytes(data)
        return p

    def _approve(self, eid):
        """提交 + 两级审批通过（主席团一次走完两级）。"""
        chair = actor(role="presidium", account_id=9, name="主席", sid="9000019")
        expenses.submit_expense(self.db, self.head, eid)
        expenses.approve(self.db, chair, eid, "dept")

    def _add_approved(self, category: str, amount: str, summary: str):
        eid = self._add(category, amount, summary)
        self._approve(eid)
        return eid

    def _add(self, category: str, amount: str, summary: str):
        eid = expenses.add_expense(self.db, self.head, self.act["id"], {
            "category": category, "summary": summary, "item_name": summary,
            "unit_price": amount, "quantity": 1,
            "invoice_no": "12345678", "invoice_code": "031002100311",
            "invoice_type": "电子发票", "remit_method": "转卡",
            "public_transfer": "否"})
        for kind, name, data, mime in (
                ("order", "order.png", PNG, "image/png"),
                ("payment", "pay.png", PNG, "image/png"),
                ("invoice", "inv.pdf", PDF, "application/pdf")):
            expenses.add_file(self.db, eid, kind=kind,
                              path=str(self._write(f"{kind}-{eid}.bin", data)),
                              name=name, mime=mime, size=len(data), sha256="x")
        return eid

    def test_zip_structure_and_xlsx_values(self):
        self._add_approved("traffic", "123.45", "打车去会场")
        self._add_approved("print", "50", "打印物料")
        rows = expenses.list_expenses(self.db, self.act["id"], self.head)
        data, name = exports.export_zip(self.act, rows, {
            "9000002": {"card_no": "6228480402564890018", "phone": "13800138000"}})
        self.assertTrue(name.endswith(".zip"))

        zf = zipfile.ZipFile(io.BytesIO(data))
        names = zf.namelist()
        self.assertTrue(any(n.endswith("_报销材料_" + name.split("_")[-1].replace(".zip", "") + ".pdf") or
                            "_报销材料_" in n for n in names))
        self.assertTrue(any("_活动决算表_" in n for n in names))
        self.assertTrue(any("_策划案_" in n for n in names))

        pdf_name = next(n for n in names if "_报销材料_" in n)
        self.assertTrue(zf.read(pdf_name).startswith(b"%PDF-"))

        xlsx_name = next(n for n in names if "_活动决算表_" in n)
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(zf.read(xlsx_name)))
        self.assertEqual(wb.sheetnames, ["报销总表", "报销清单", "支付信息表"])
        ws = wb["报销总表"]
        self.assertEqual(ws["K2"].value, "25秋同期声音乐会")
        self.assertEqual(ws.cell(row=14, column=2).value, "李四")
        self.assertEqual(ws.cell(row=14, column=4).value, "打车去会场")     # 购买内容
        self.assertEqual(ws.cell(row=14, column=5).value, 1)               # 数量
        self.assertEqual(ws.cell(row=14, column=6).value, 123.45)          # 金额（直接填总额）
        self.assertEqual(ws.cell(row=14, column=7).value, "12345678")      # 发票号码
        self.assertEqual(ws.cell(row=14, column=13).value, "转卡")          # 金额类别
        self.assertEqual(ws.cell(row=14, column=15).value, "否")            # 是否对公
        self.assertEqual(ws.cell(row=15, column=12).value, "文件资料印刷费")
        # 表头：单价列已去掉，只剩 数量 / 金额
        self.assertEqual(ws.cell(row=12, column=4).value, "发票基础信息")
        self.assertEqual(ws.cell(row=13, column=4).value, "内容")
        self.assertEqual(ws.cell(row=13, column=5).value, "数量")
        self.assertEqual(ws.cell(row=13, column=6).value, "金额")
        self.assertEqual(ws.cell(row=13, column=7).value, "发票号码")
        self.assertNotIn("单价", [c.value for c in ws[13]])

        summary = wb["报销清单"]
        # 新表：6 服装 / 7 工作简餐 / 8 会场 / 9 奖品 / 10 交通 / 11 其他 /
        #       12 印刷 / 13 舞台 / 14 住宿 / 15 总计
        self.assertEqual(summary["B10"].value, 123.45)    # 交通费
        self.assertEqual(summary["B12"].value, 50)        # 文件资料印刷费
        self.assertEqual(summary["B9"].value, 0)          # 奖品
        self.assertEqual(summary["B15"].value, 173.45)    # 总计
        # 第二张：行 17 奖品占比（0%），19 转卡 / 20 汇款 / 21 总计
        self.assertEqual(summary["B17"].value, 0)
        self.assertEqual(summary["C17"].value, 0)
        self.assertEqual(summary["B19"].value, 123.45)
        self.assertEqual(summary["B20"].value, 50)
        self.assertEqual(summary["B21"].value, 173.45)

        pay = wb["支付信息表"]
        self.assertEqual(pay.cell(row=6, column=3).value, "9000002")
        self.assertEqual(pay.cell(row=6, column=4).value, 173.45)
        self.assertEqual(pay.cell(row=6, column=5).value, "6228480402564890018")

    def test_only_approved_rows_exported(self):
        """只有审批通过的条目进决算表 / 材料汇编；其他状态一律排除。"""
        ok = self._add_approved("traffic", "100", "已通过")
        editing = self._add("traffic", "10", "编辑中")
        submitted = self._add("traffic", "20", "待审")
        rejected = self._add("traffic", "40", "打回")
        voided = self._add("traffic", "80", "作废")
        chair = actor(role="presidium", account_id=9, name="主席", sid="9000019")
        expenses.submit_expense(self.db, self.head, submitted)
        expenses.submit_expense(self.db, self.head, rejected)
        expenses.reject(self.db, chair, rejected, "dept", "发票不合格")
        self._approve(voided)
        expenses.void(self.db, chair, voided, "重开")

        rows = expenses.list_expenses(self.db, self.act["id"], self.head)
        self.assertEqual(len(rows), 5)
        keep = exports.exportable_rows(rows)
        self.assertEqual([r["id"] for r in keep], [ok])

        data, _ = exports.export_zip(self.act, rows, {})
        zf = zipfile.ZipFile(io.BytesIO(data))
        xlsx_name = next(n for n in zf.namelist() if "_活动决算表_" in n)
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(zf.read(xlsx_name)))
        ws = wb["报销总表"]
        self.assertEqual(ws.cell(row=14, column=6).value, 100)
        self.assertIsNone(ws.cell(row=15, column=6).value)      # 只有一行
        summary = wb["报销清单"]
        self.assertEqual(summary["B15"].value, 100)             # 总计只含已通过

    def test_many_rows_keep_format(self):
        """超过模板预置的 9 行时，新增行要与上面格式一致（边框/居中）。"""
        for i in range(12):
            self._add_approved("traffic", str(10 + i), f"第{i + 1}项")
        rows = expenses.list_expenses(self.db, self.act["id"], self.head)
        data, _ = exports.export_zip(self.act, rows, {})
        zf = zipfile.ZipFile(io.BytesIO(data))
        xlsx_name = next(n for n in zf.namelist() if "_活动决算表_" in n)
        from openpyxl import load_workbook
        wb = load_workbook(io.BytesIO(zf.read(xlsx_name)))
        ws = wb["报销总表"]
        self.assertEqual(ws.cell(row=14 + 11, column=1).value, 12)
        for r in (14, 22, 23, 25):
            cell = ws.cell(row=r, column=1)
            self.assertEqual(cell.border.left.style, "thin", r)
            self.assertEqual(cell.border.bottom.style, "thin", r)
            self.assertEqual(ws.cell(row=r, column=6).border.right.style, "thin", r)

    def _vector_invoice_pdf(self, text: str = "INVOICE-1234") -> bytes:
        """手写一个带文字（矢量）的合法 PDF，用来验证发票是整页嵌入而不是图片。"""
        stream = f"BT /F1 24 Tf 72 700 Td ({text}) Tj ET".encode()
        objs = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        ]
        out = bytearray(b"%PDF-1.4\n")
        offsets = []
        for i, body in enumerate(objs, 1):
            offsets.append(len(out))
            out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {len(objs) + 1}\n".encode()
        out += b"0000000000 65535 f \n"
        for off in offsets:
            out += f"{off:010d} 00000 n \n".encode()
        out += (f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\n"
                f"startxref\n{xref}\n%%EOF\n").encode()
        return bytes(out)

    def test_materials_pdf_embeds_invoice_as_vector_page(self):
        eid = self._add_approved("traffic", "10", "一笔")
        invoice_path = self._write(f"invoice-real-{eid}.pdf", self._vector_invoice_pdf())
        with self.db.tx() as conn:
            conn.execute(
                "UPDATE expense_file SET path=? WHERE expense_id=? AND kind='invoice'",
                (str(invoice_path), eid))

        rows = expenses.list_expenses(self.db, self.act["id"], self.head)
        pdf_bytes, extras = exports.materials_pdf(self.act, rows)
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertEqual(len(extras), 0)        # 发票已内嵌，不需要附原件

        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertEqual(len(reader.pages), 3)          # 订单 + 支付 + 发票
        # 关键断言：发票页的文字仍可提取 → 是矢量页，没有被转成图片
        self.assertIn("INVOICE-1234", reader.pages[2].extract_text() or "")

    def test_landscape_invoice_rotated_without_touching_content(self):
        """横版发票只旋转页面，文字仍可提取、四角内容不被裁掉。"""
        from pypdf import PdfReader

        w, h = 842.0, 595.0
        marks = [(30, h - 40, "TOP-LEFT"), (w - 160, h - 40, "TOP-RIGHT"),
                 (30, 30, "BOTTOM-LEFT"), (w - 200, 30, "BOTTOM-RIGHT")]
        stream = b"".join(
            b"BT /F1 18 Tf %d %d Td (%s) Tj ET\n" % (x, y, t.encode())
            for x, y, t in marks)
        stream += b"0 0 1 RG 3 w 20 20 m %d 20 l %d %d l 20 %d l S\n" % (
            w - 20, w - 20, h - 20, h - 20)
        objs = [
            b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            (f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 {int(w)} {int(h)}]"
             " /Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>").encode(),
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        ]
        out = bytearray(b"%PDF-1.4\n")
        offs = []
        for i, body in enumerate(objs, 1):
            offs.append(len(out))
            out += f"{i} 0 obj\n".encode() + body + b"\nendobj\n"
        xref = len(out)
        out += f"xref\n0 {len(objs) + 1}\n".encode() + b"0000000000 65535 f \n"
        for o in offs:
            out += f"{o:010d} 00000 n \n".encode()
        out += (f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\n"
                f"startxref\n{xref}\n%%EOF\n").encode()

        path = self._write("landscape-invoice.pdf", bytes(out))
        page = exports._invoice_page(path)
        # 1) 内容没有被改写：四角文字全部可提取
        text = page.extract_text() or ""
        for label in ("TOP-LEFT", "TOP-RIGHT", "BOTTOM-LEFT", "BOTTOM-RIGHT"):
            self.assertIn(label, text)
        # 2) 尺寸与原件完全一致（不做任何缩放）
        self.assertAlmostEqual(float(page.mediabox.width), w, places=1)
        self.assertAlmostEqual(float(page.mediabox.height), h, places=1)

    def test_pages_are_a4_landscape(self):
        """汇编统一 A4 横版：图片页逆时针转 90°，发票页保持横向不旋转。"""
        from pypdf import PdfReader

        eid = self._add_approved("traffic", "10", "一笔")
        # 用一张竖版截图替换订单图，检查它被逆时针转了 90°
        shot = Image.new("RGB", (300, 600), "white")
        d = ImageDraw.Draw(shot)
        d.rectangle([5, 5, 295, 595], outline="black", width=3)
        d.text((20, 20), "TOP", fill="black")
        shot_path = self._write("shot.png", b"")
        shot.save(shot_path)
        with self.db.tx() as conn:
            conn.execute("UPDATE expense_file SET path=? WHERE expense_id=?"
                         " AND kind='order'", (str(shot_path), eid))

        rows = expenses.list_expenses(self.db, self.act["id"], self.head)
        pdf_bytes, _ = exports.materials_pdf(self.act, rows)
        reader = PdfReader(io.BytesIO(pdf_bytes))
        # 图片页是 A4 横版；发票页保持原件尺寸
        self.assertAlmostEqual(float(reader.pages[0].mediabox.width),
                               exports.A4_PT[0], places=1)
        self.assertAlmostEqual(float(reader.pages[0].mediabox.height),
                               exports.A4_PT[1], places=1)

        # 图片页：竖图转成横向后内容宽>高
        page = exports._image_page(Image.open(shot_path).convert("RGB"))
        self.assertGreater(page.width, page.height)
        self.assertEqual((page.width, page.height),
                         (round(exports.PAGE_W_MM / 25.4 * exports.DPI),
                          round(exports.PAGE_H_MM / 25.4 * exports.DPI)))

    def test_portrait_invoice_not_rotated(self):
        """竖版发票原样放置：尺寸、方向、内容都不变。"""
        page = exports._invoice_page(self._write(
            "portrait.pdf", self._vector_invoice_pdf("PORTRAIT-777")))
        self.assertIn("PORTRAIT-777", page.extract_text() or "")
        self.assertAlmostEqual(float(page.mediabox.width), 595, places=1)
        self.assertAlmostEqual(float(page.mediabox.height), 842, places=1)

    def test_broken_invoice_falls_back_with_original(self):
        eid = self._add_approved("traffic", "10", "一笔")
        with self.db.tx() as conn:
            conn.execute("UPDATE expense_file SET path=? WHERE expense_id=? AND kind='invoice'",
                         (str(self._write("broken.pdf", b"not a pdf at all")), eid))
        rows = expenses.list_expenses(self.db, self.act["id"], self.head)
        pdf_bytes, extras = exports.materials_pdf(self.act, rows)
        self.assertTrue(pdf_bytes.startswith(b"%PDF-"))
        self.assertEqual(len(extras), 1)        # 解析不了：退回占位页 + 附原件
        data, _ = exports.export_zip(self.act, rows, {})
        zf = zipfile.ZipFile(io.BytesIO(data))
        self.assertTrue(any(n.startswith("invoices/") for n in zf.namelist()))


class TestDeployTemplates(unittest.TestCase):
    """install.sh 只同步 app/ 与 assets/，导出用到的模板必须随 assets/ 一起走。"""

    def test_decision_template_ships_in_assets(self):
        from openpyxl import load_workbook

        path = exports.TEMPLATE_DEPLOYED
        self.assertTrue(path.exists(), f"缺少随包模板：{path}")
        wb = load_workbook(path)
        self.assertIn("报销总表", wb.sheetnames)

    def test_people_template_ships_in_assets(self):
        path = exports.PEOPLE_TEMPLATE
        self.assertTrue(path.exists(), f"缺少随包模板：{path}")


if __name__ == "__main__":
    unittest.main()
