"""报销导出：活动决算表（xlsx）、报销材料汇编（A4 PDF）、打包 zip。

设计取舍：
- 决算表直接**以示例模板为底**填值（`assets/templates/决算明细表-模板.xlsx`），
  这样合并单元格、边框、公式都保持原样，Excel 打开会自动重算。
- 材料汇编：订单截图/支付记录每张单独放一页 A4（等比缩放、居中），
  顺序 = 单项顺序 → 订单 → 支付 → 发票。
- **发票 PDF 直接整页嵌入**（矢量页，不做光栅化）：用 pypdf 把发票页等比缩放到
  A4 空白页上再并入汇编，文字与线条保持可选中、可打印。
  只有发票文件损坏/加密导致无法解析时，才退回一页说明并把原件放进 zip。
"""

from __future__ import annotations

import io
import logging
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PIL import Image, ImageDraw

from . import config, expenses
from .pdfgen import PdfBuilder

# pypdf 遇到损坏/加密的发票会往 stderr 打警告；这里只保留错误级别
logging.getLogger("pypdf").setLevel(logging.ERROR)

ROOT = Path(__file__).resolve().parent.parent
# 决算表以示例模板为底填值（模板随 assets/ 一起发布）。
TEMPLATE = ROOT / "docs" / "templates" / "决算明细表-模板.xlsx"
TEMPLATE_DEPLOYED = ROOT / "assets" / "templates" / "决算明细表-模板.xlsx"


def _template_path() -> Path:
    return TEMPLATE if TEMPLATE.exists() else TEMPLATE_DEPLOYED

# 材料汇编统一用 A4 横版（297×210mm）：发票本来就横向，截图旋转后也横向
PAGE_W_MM, PAGE_H_MM, DPI = 297.0, 210.0, 300
MARGIN = 80          # 页边距（像素，300dpi 下约 6.8mm）
CAPTION_H = 70

A4_PT = (PAGE_W_MM / 25.4 * 72, PAGE_H_MM / 25.4 * 72)


def _stamp() -> str:
    return datetime.now().strftime("%Y%m%d%H%M")


@dataclass
class Unit:
    """汇编里的一页：要么是图片页，要么是直接嵌入的 PDF 页。"""
    kind: str                       # image | pdf
    image: Image.Image | None = None
    path: Path | None = None
    caption: str = ""


def _pdf_readable(path: Path) -> bool:
    try:
        from pypdf import PdfReader
    except Exception:  # noqa: BLE001
        return False
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:  # noqa: BLE001
                return False
        return len(reader.pages) > 0
    except Exception:  # noqa: BLE001
        return False


def _invoice_page(path: Path):
    """发票页**原封不动**地取出来：不改尺寸、不旋转、不缩放、不重绘。

    发票上的发票专用章必须保持原始朝向与原始版面，任何几何变换都会让
    票据失去法律效力。所以这里直接把原页交给 writer，连 `/Rotate` 都保留，
    阅读器打开时的显示效果与原件完全一致。
    """
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    if reader.is_encrypted:
        reader.decrypt("")
    return reader.pages[0]


def _blank_page() -> Image.Image:
    return Image.new("RGB", (round(PAGE_W_MM / 25.4 * DPI),
                             round(PAGE_H_MM / 25.4 * DPI)), "white")


def _draw_caption(draw: ImageDraw.ImageDraw, page: Image.Image, text: str) -> None:
    from PIL import ImageFont
    from .sheet import find_font
    try:
        font = ImageFont.truetype(find_font(), 34)
    except Exception:  # noqa: BLE001
        font = None
    if font:
        draw.text((MARGIN, page.height - CAPTION_H + 20), text,
                  font=font, fill=(90, 90, 90))


def _rotate_ccw(img: Image.Image) -> Image.Image:
    """逆时针旋转 90°（手机截图都是竖版，转完正好铺满 A4 横版）。"""
    return img.rotate(90, expand=True)


def _image_page(img: Image.Image, caption: str = "", *,
                rotate_ccw: bool = True) -> Image.Image:
    """把截图放到 A4 横版页面上。

    竖版截图（手机截屏，高>宽）逆时针旋转 90° 后铺满横版；
    本来就是横版的图片（扫描件、电脑截图）保持原样，避免反而转歪。
    """
    page = _blank_page()
    draw = ImageDraw.Draw(page)
    if rotate_ccw and img.height > img.width:
        img = _rotate_ccw(img)
    max_w = page.width - MARGIN * 2
    max_h = page.height - MARGIN * 2 - (CAPTION_H if caption else 0)
    # 允许适度放大（最多 2 倍），让截图在 A4 上尽量铺满、便于核对
    scale = min(max_w / img.width, max_h / img.height, 2.0)
    if scale != 1.0:
        img = img.resize((max(1, int(img.width * scale)),
                          max(1, int(img.height * scale))), Image.LANCZOS)
    x = (page.width - img.width) // 2
    y = MARGIN + (max_h - img.height) // 2
    page.paste(img, (x, y))
    if caption:
        _draw_caption(draw, page, caption)
    return page


def _text_page(title: str, lines: list[str]) -> Image.Image:
    from PIL import ImageFont
    from .sheet import find_font

    page = _blank_page()
    draw = ImageDraw.Draw(page)
    try:
        font = ImageFont.truetype(find_font(), 42)
        small = ImageFont.truetype(find_font(), 30)
    except Exception:  # noqa: BLE001
        font = small = None
    y = MARGIN
    if font:
        draw.text((MARGIN, y), title, font=font, fill=(20, 20, 20))
        y += 80
        for line in lines:
            draw.text((MARGIN, y), line, font=small, fill=(60, 60, 60))
            y += 50
    return page


# ---------------------------------------------------------------- 材料汇编

def exportable_rows(rows) -> list:
    """导出只认「审批通过」。

    编辑中 / 已提交待审 / 被打回 / 已作废 一律不进决算表与材料汇编，
    避免把未批的金额算进决算。
    """
    return [r for r in rows if r["status"] == "approved"]


def _collect_units(rows) -> tuple[list[Unit], list[dict]]:
    units: list[Unit] = []
    extras: list[dict] = []
    seq = 0
    for row in rows:
        if row["status"] != "approved":
            continue
        seq += 1
        files = row.get("files") or []
        for kind, label in (("order", "订单截图"), ("payment", "支付记录")):
            group = [f for f in files if f["kind"] == kind]
            for n, f in enumerate(group, start=1):
                path = Path(f["path"])
                if not path.exists():
                    continue
                suffix = f" {n}/{len(group)}" if len(group) > 1 else ""
                units.append(Unit(kind="image",
                                  image=Image.open(path).convert("RGB"),
                                  caption=""))
        for f in [x for x in files if x["kind"] == "invoice"]:
            path = Path(f["path"])
            if path.exists() and _pdf_readable(path):
                units.append(Unit(kind="pdf", path=path,
                                  caption=""))
            else:
                units.append(Unit(kind="image", image=_text_page(
                    f"单项 {seq} · 发票",
                    [f"发票号码：{row['invoice_no']}",
                     f"发票代码：{row['invoice_code']}",
                     f"发票类型：{row['invoice_type']}",
                     f"金额：{expenses.amount_text(row['amount_cents'])} 元",
                     "",
                     f"原件：{f['name']}",
                     "（无法内嵌，原件已随压缩包放在 invoices/ 目录）"]),
                    caption=""))
                extras.append({"path": f["path"], "name": f["name"],
                               "expense": seq})
        # 行程单 / 说明文件：排在发票之后
        for f in [x for x in files if x["kind"] == "note"]:
            path = Path(f["path"])
            if not path.exists():
                continue
            if path.suffix.lower() == ".pdf" and _pdf_readable(path):
                units.append(Unit(kind="pdf", path=path, caption=""))
            else:
                try:
                    units.append(Unit(kind="image",
                                      image=_image_page(Image.open(path).convert("RGB")),
                                      caption=""))
                except Exception:  # noqa: BLE001
                    continue
    if not units:
        units.append(Unit(kind="image",
                          image=_text_page("报销材料", ["该活动没有可导出的报销材料。"]),
                          caption=""))
    return units, extras


def _assemble(units: list[Unit]) -> bytes:
    """图片页拼成基础 PDF；发票页用 pypdf 原样并入（矢量，不转图片）。"""
    image_units = [u for u in units if u.kind == "image"]
    if not any(u.kind == "pdf" for u in units):
        pdf = PdfBuilder(PAGE_W_MM, PAGE_H_MM)
        for u in image_units:
            pdf.add_image(_image_page(u.image, u.caption))
        return pdf.build()

    base = PdfBuilder(PAGE_W_MM, PAGE_H_MM)
    for u in image_units:
        base.add_image(_image_page(u.image, u.caption))
    base_bytes = base.build() if base.pages else None

    from pypdf import PdfReader, PdfWriter
    writer = PdfWriter()
    image_reader = PdfReader(io.BytesIO(base_bytes)) if base_bytes else None
    idx = 0
    for u in units:
        if u.kind == "image":
            writer.add_page(image_reader.pages[idx])
            idx += 1
        else:
            # 发票：原页直接并入，尺寸/方向/内容全部保持原样
            writer.add_page(_invoice_page(u.path))
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def materials_pdf(activity=None, rows=None) -> tuple[bytes, list[dict]]:
    """返回 (PDF 字节, 需要在 zip 里附带的发票原件列表)。

    只收录**审批通过**的报销项。
    """
    units, extras = _collect_units(exportable_rows(rows or []))
    return _assemble(units), extras


# ---------------------------------------------------------------- 决算表

def _write_decision_list(wb, activity, summary, dept) -> None:
    """重写「报销清单」sheet：所有金额/占比由系统计算。"""
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    if "报销清单" in wb.sheetnames:
        del wb["报销清单"]
    ws = wb.create_sheet("报销清单", 1)
    ws.column_dimensions["A"].width = 24
    ws.column_dimensions["B"].width = 18
    ws.column_dimensions["C"].width = 30

    blue = PatternFill("solid", fgColor="5B9BD5")
    white_bold = Font(bold=True, color="FFFFFF", size=12)
    center = Alignment(horizontal="center", vertical="center")
    left = Alignment(horizontal="left", vertical="center")
    money = '"¥"#,##0.00'
    pct = "0.0%"
    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)

    def style(row, col, value, *, fill=None, font=None, align=None,
              fmt=None, merge=None):
        c = ws.cell(row=row, column=col, value=value)
        if fill:
            c.fill = fill
        if font:
            c.font = font
        if align:
            c.alignment = align
        if fmt:
            c.number_format = fmt
        c.border = border
        if merge:
            ws.merge_cells(start_row=row, start_column=col,
                           end_row=row, end_column=merge)

    # 标题
    style(1, 1, "校园学生活动费用报销清单", fill=blue,
          font=Font(bold=True, color="FFFFFF", size=16), align=center, merge=3)
    ws.row_dimensions[1].height = 34

    for i, (label, value) in enumerate([
            ("活动名称", activity["name"]),
            ("主办单位", f"校园学生事务中心{dept.get('full', '')}"),
            ("活动时间", f"{activity['start_date']} 至 {activity['end_date']}")], start=2):
        style(i, 1, label, fill=blue, font=white_bold, align=center)
        style(i, 2, value, align=left, merge=3)
        ws.row_dimensions[i].height = 26

    # 主表头
    style(5, 1, "费用类型", fill=blue, font=white_bold, align=center)
    style(5, 2, "活动费用", fill=blue, font=white_bold, align=center)
    style(5, 3, "备注", fill=blue, font=white_bold, align=center)

    by_cat = summary["by_category"]
    cats = config.DECISION_CATEGORY_ORDER
    for idx, name in enumerate(cats):
        r = 6 + idx
        style(r, 1, name, align=center)
        style(r, 2, round(by_cat.get(name, 0) / 100, 2), align=center, fmt=money)
        style(r, 3, "", align=center)

    total_row = 6 + len(cats)
    style(total_row, 1, "总计", fill=blue, font=white_bold, align=center)
    style(total_row, 2, round(summary["total_cents"] / 100, 2),
          fill=blue, font=white_bold, align=center, fmt=money)
    style(total_row, 3, "", fill=blue)

    # 第二张：奖品占比
    r2 = total_row + 1
    style(r2, 1, "费用类型", fill=blue, font=white_bold, align=center)
    style(r2, 2, "活动费用", fill=blue, font=white_bold, align=center)
    style(r2, 3, "占比", fill=blue, font=white_bold, align=center)

    prize_cents = by_cat.get("奖品", 0)
    total_cents = summary["total_cents"]
    ratio = (prize_cents / total_cents) if total_cents else 0
    style(r2 + 1, 1, "奖品", align=center)
    style(r2 + 1, 2, round(prize_cents / 100, 2), align=center, fmt=money)
    style(r2 + 1, 3, ratio, align=center, fmt=pct)

    r3 = r2 + 2
    style(r3, 1, "总计", fill=blue, font=white_bold, align=center)
    style(r3, 2, "", fill=blue)
    style(r3, 3, "", fill=blue)

    for label, cents in [
            ("转卡总计", summary["card_total_cents"]),
            ("汇款总计", summary["remit_total_cents"]),
            ("总计", summary["total_cents"])]:
        r3 += 1
        style(r3, 1, label, fill=blue, font=white_bold, align=center)
        style(r3, 2, round(cents / 100, 2), align=center, fmt=money)
        style(r3, 3, "", align=center)


def _drop_unit_price_column(ws) -> None:
    """模板「报销总表」里没有单价列：把原「单价」列（E）去掉。

    做法：解除第 12 行起的合并 → E 右侧单元格整体左移一列（值+样式）→
    删掉末尾空列 → 重建表头合并 → 设列宽。整个过程只动内存里的工作簿，
    模板文件保持原样。
    """
    from copy import copy

    # 1) 先解除表格区（12 行及以下）与标题行的合并
    for rng in list(ws.merged_cells.ranges):
        if rng.min_row >= 12 or str(rng) == "A1:Q1":
            ws.unmerge_cells(str(rng))

    last = ws.max_column
    # 2) E 右侧左移一列
    for r in range(12, ws.max_row + 1):
        for c in range(5, last):
            src = ws.cell(row=r, column=c + 1)
            dst = ws.cell(row=r, column=c)
            dst.value = src.value
            if src.has_style:
                dst._style = copy(src._style)
        ws.cell(row=r, column=last).value = None
    # 3) 去掉末尾空列
    ws.delete_cols(last, 1)

    # 4) 重建表头合并（列位置已左移）
    for rng in ("A1:P1", "A12:A13", "B12:B13", "C12:C13", "D12:F12",
                "G12:I12", "J12:K12", "L12:L13", "M12:M13", "N12:N13",
                "O12:O13", "P12:P13"):
        ws.merge_cells(rng)

    # 5) 列宽（按新表头调整，发票号码/代码要宽，类别列不能截断）
    widths = {"A": 6, "B": 10, "C": 10, "D": 14, "E": 8, "F": 11,
              "G": 28, "H": 28, "I": 14, "J": 16, "K": 22, "L": 16,
              "M": 12, "N": 11, "O": 14, "P": 16}
    for col, width in widths.items():
        ws.column_dimensions[col].width = width


def _style_table_rows(ws, first: int, last: int, *, cols: int | None = None,
                      center_cols: tuple[int, ...] = ()) -> None:
    """给表格数据行统一加细边框 + 居中，字体沿用表头行。"""
    from openpyxl.styles import Alignment, Border, Side

    thin = Side(style="thin", color="D9D9D9")
    border = Border(left=thin, right=thin, top=thin, bottom=thin)
    n = cols or ws.max_column
    for r in range(first, last + 1):
        for c in range(1, n + 1):
            cell = ws.cell(row=r, column=c)
            cell.border = border
            if c in center_cols:
                cell.alignment = Alignment(horizontal="center", vertical="center")


def _grow_rows(ws, need_last: int, first: int = 14) -> None:
    """模板只预置了 9 行（14–22 行）。数据超过预置行数时，
    以**最后一行模板行**为样板整行复制（值、字体、边框、填充、数字格式、
    行高、对齐全部沿用），再按需继续追加，保证第 10 项起与上面格式完全一致。
    """
    from copy import copy

    last = ws.max_row
    if last < first:
        last = first
    if need_last <= last:
        return
    proto_row = last
    proto = [ws.cell(row=proto_row, column=c) for c in range(1, ws.max_column + 1)]
    proto_height = ws.row_dimensions[proto_row].height
    for r in range(last + 1, need_last + 1):
        for c, src in enumerate(proto, start=1):
            dst = ws.cell(row=r, column=c)
            dst.value = None
            if src.has_style:
                dst._style = copy(src._style)
            if src.number_format:
                dst.number_format = src.number_format
        if proto_height:
            ws.row_dimensions[r].height = proto_height
    # 表格区外的合并（标题、表头）保持不动；新增行不需要合并


def decision_xlsx(activity, rows, staff: dict[str, dict]) -> bytes:
    from openpyxl import load_workbook

    wb = load_workbook(_template_path())
    dept = config.DEPARTMENT_BY_CODE.get(activity["dept_code"], {})
    active = exportable_rows(rows)

    ws = wb["报销总表"]
    _drop_unit_price_column(ws)
    _grow_rows(ws, 13 + len(active))
    ws["K2"] = activity["name"]
    for cell in ("K3", "K4", "K5"):
        ws[cell] = None
    for i, row in enumerate(active, start=1):
        r = 13 + i
        cat = config.EXPENSE_CATEGORY_BY_KEY.get(row["category"], {})
        person = staff.get(row["student_id"], {})
        qty = row["quantity"] or 1
        remit = row["remit_method"] or ("汇款" if cat.get("group") == "remit" else "转卡")
        public = row["public_transfer"] or ("是" if cat.get("group") == "remit" else "否")
        ws.cell(row=r, column=1, value=i)                        # 序号
        ws.cell(row=r, column=2, value=row["applicant_name"])     # 经办人
        ws.cell(row=r, column=3, value=row["student_id"])         # 学号
        ws.cell(row=r, column=4, value=row["item_name"] or row["summary"])  # 内容
        ws.cell(row=r, column=5, value=qty)                       # 数量
        ws.cell(row=r, column=6, value=round(row["amount_cents"] / 100, 2))  # 金额
        ws.cell(row=r, column=7, value=row["invoice_no"])         # 发票号码
        ws.cell(row=r, column=8, value=row["invoice_code"])       # 发票代码
        ws.cell(row=r, column=9, value=row["invoice_type"])       # 发票类型
        ws.cell(row=r, column=10, value=cat.get("name", ""))      # 项目
        ws.cell(row=r, column=11, value=row["summary"])           # 用途摘要
        ws.cell(row=r, column=12, value=cat.get("name", ""))      # 报销类别
        ws.cell(row=r, column=13, value=remit)                    # 金额类别
        ws.cell(row=r, column=14, value=("对公" if public == "是" else "个人"))
        ws.cell(row=r, column=15, value=public)                   # 是否对公转账
        ws.cell(row=r, column=16, value=person.get("note", ""))   # 备注

    if active:
        _style_table_rows(ws, 14, 13 + len(active), cols=16,
                          center_cols=(1, 3, 5, 9, 13, 15))
    summary = expenses.activity_summary_from_rows(active)
    _write_decision_list(wb, activity, summary, dept)

    ws3 = wb["支付信息表"]
    people = summary["by_person"]
    for i, person in enumerate(people, start=1):
        r = 5 + i
        info = staff.get(person["student_id"], {})
        ws3.cell(row=r, column=1, value=i)
        ws3.cell(row=r, column=2, value=person["name"])
        ws3.cell(row=r, column=3, value=person["student_id"])
        ws3.cell(row=r, column=4, value=round(person["amount_cents"] / 100, 2))
        ws3.cell(row=r, column=5, value=info.get("card_no", ""))
        ws3.cell(row=r, column=6, value=info.get("phone", ""))
        ws3.cell(row=r, column=7, value="")
    if people:
        _style_table_rows(ws3, 6, 5 + len(people), cols=7,
                          center_cols=(1, 3, 4, 5, 6))

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ---------------------------------------------------------------- 打包

def single_expense_zip(activity, row) -> tuple[bytes, str]:
    """导出单个报销项的材料（用于抽查/补交）。"""
    stamp = _stamp()
    code = activity["code"]
    pdf_bytes, extras = materials_pdf(activity, [row])
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{code}_单项{row['id']}_报销材料_{stamp}.pdf", pdf_bytes)
        for extra in extras:
            p = Path(extra["path"])
            if p.exists():
                zf.writestr(f"invoices/{extra['name']}", p.read_bytes())
    return buf.getvalue(), f"{code}_单项{row['id']}_{stamp}.zip"


def export_zip(activity, rows, staff: dict[str, dict], files=None) -> tuple[bytes, str]:
    """决算材料 zip：材料 PDF + 决算表 xlsx + 三类活动附件（策划案/人员清单/活动通知）。

    files 为 expenses.list_files() 的结果；传 None 时退回只用 activity.plan_path
    （兼容老调用与早期数据）。
    """
    stamp = _stamp()
    code = activity["code"]
    pdf_bytes, extras = materials_pdf(activity, rows)
    xlsx_bytes = decision_xlsx(activity, rows, staff)

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{code}_报销材料_{stamp}.pdf", pdf_bytes)
        zf.writestr(f"{code}_活动决算表_{stamp}.xlsx", xlsx_bytes)
        if files:
            for kind, label in config.ACTIVITY_FILE_KINDS:
                group = [f for f in files if f["kind"] == kind]
                for idx, item in enumerate(group, start=1):
                    p = Path(item["path"])
                    if not p.exists():
                        continue
                    suffix = "" if len(group) == 1 else f"（{idx}）"
                    zf.writestr(f"{code}_{label}{suffix}_{stamp}{p.suffix}",
                                p.read_bytes())
        else:
            plan = Path(activity["plan_path"]) if activity["plan_path"] else None
            if plan and plan.exists():
                zf.writestr(f"{code}_策划案_{stamp}{plan.suffix}", plan.read_bytes())
        for extra in extras:
            p = Path(extra["path"])
            if p.exists():
                zf.writestr(f"invoices/单项{extra['expense']}_{extra['name']}",
                            p.read_bytes())
    return buf.getvalue(), f"{code}_报销材料_{stamp}.zip"


PEOPLE_TEMPLATE = ROOT / "assets" / "templates" / "人事清查模板.xlsx"


def people_xlsx(rows: list[dict]) -> bytes:
    """按《人事清查模板》导出在会人员：总表 + 各部门 sheet。"""
    from openpyxl import load_workbook

    wb = load_workbook(PEOPLE_TEMPLATE)
    headers = ["序号", "姓名", "学号", "性别", "年级", "学院", "专业",
               "部门", "任职", "分组", "生日", "手机号"]

    def values(item: dict, index: int) -> list:
        p = item["payload"]
        return [index, p.get("name", ""), item["student_id"],
                p.get("gender", ""), p.get("grade", ""), p.get("college", ""),
                p.get("major", ""), p.get("dept_full", ""),
                p.get("position", ""), p.get("group_name", "") or "—",
                p.get("birthday", ""), p.get("phone", "")]

    def fill(ws, items: list[dict]) -> None:
        for i, item in enumerate(items, start=1):
            for col, value in enumerate(values(item, i), start=1):
                ws.cell(row=i + 1, column=col, value=value)

    # 总表：只填前 12 列，其余问卷字段留空
    total = wb["总表"] if "总表" in wb.sheetnames else wb.worksheets[0]
    fill(total, rows)

    by_dept: dict[str, list[dict]] = {}
    for item in rows:
        short = census_dept_short(item["payload"])
        by_dept.setdefault(short, []).append(item)

    for ws in wb.worksheets:
        if ws.title == "总表":
            continue
        fill(ws, by_dept.pop(ws.title, []))

    # 模板里没有的部门：追加 sheet
    for short, items in by_dept.items():
        if not short:
            continue
        ws = wb.create_sheet(short[:31])
        for col, name in enumerate(headers, start=1):
            ws.cell(row=1, column=col, value=name)
        fill(ws, items)

    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def census_dept_short(payload: dict) -> str:
    short = payload.get("dept_short") or ""
    if short:
        return short
    for d in config.DEPARTMENTS:
        if d["full"] == payload.get("dept_full"):
            return d["short"]
    return ""
