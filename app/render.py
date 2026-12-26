"""请假单渲染：整张底图（不裁边）+ 黑色宋体文字 → A5 横开 PDF。

坐标是 PDF 点，原点左下角；随包的 base.jpg 是占位模板，可换成自有底图并校准坐标。
底图本身已经印好表格线、固定文案和「请假单编号：」，这里只填值。
"""

from __future__ import annotations

import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from .pdfgen import PdfBuilder

DPI = 300
PAGE_W_MM, PAGE_H_MM = 210.0, 148.0
IMG_W_MM = float(os.environ.get("IMG_W_MM", "210"))

# 表格边框对应的 PDF 坐标（点）；像素位置在运行时自动检测
PX0, PY0, PX1, PY1 = 32.28, 470.47, 564.60, 785.28
FALLBACK_FRAME = (137.0, 149.0, 2394.0, 1470.0)

CAL = float(os.environ.get("FONT_CAL", "1.0"))
Y_OFF = float(os.environ.get("FONT_Y_OFF", "0"))

FONT_CANDIDATES = [
    os.environ.get("APP_FONT", ""),
    str(Path(__file__).resolve().parent.parent / "assets" / "fonts" / "simsun.ttc"),
    "/opt/campusdesk/assets/fonts/simsun.ttc",
    r"C:\Windows\Fonts\simsun.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
    "/usr/share/fonts/truetype/noto/NotoSerifCJK-Regular.ttc",
]


def find_font() -> str:
    for p in FONT_CANDIDATES:
        if p and Path(p).exists():
            return p
    raise RuntimeError("找不到中文字体，请设置 APP_FONT 环境变量（推荐 simsun.ttc）")


def _ink_table() -> bytes:
    return bytes(1 if i < 110 else 0 for i in range(256))


def detect_frame(img: Image.Image) -> tuple[float, float, float, float] | None:
    """找表格外框：占据 60% 以上宽/高的深色直线。"""
    g = img.convert("L")
    w, h = g.size
    table = _ink_table()
    data = g.tobytes()
    rows = [y for y in range(h)
            if data[y * w:(y + 1) * w].translate(table).count(1) > 0.6 * w]
    tdata = g.transpose(Image.TRANSPOSE).tobytes()
    cols = [x for x in range(w)
            if tdata[x * h:(x + 1) * h].translate(table).count(1) > 0.6 * h]
    if not rows or not cols:
        return None
    return cols[0], rows[0], cols[-1] + 1.0, rows[-1] + 1.0


def detect_footer(img: Image.Image, frame_bottom: float) -> dict | None:
    """找表格下方已印好的「请假单编号：」，返回右端、基线与字号（像素）。"""
    g = img.convert("L")
    w, h = g.size
    px = g.load()
    y0 = y1 = None
    for y in range(int(frame_bottom) + 2, h):
        cnt = 0
        for x in range(0, w // 2):
            if px[x, y] < 110:
                cnt += 1
        if cnt > 5:
            if y0 is None:
                y0 = y
            y1 = y
    if y0 is None or y1 is None or y1 - y0 < 8:
        return None

    xs = []
    for x in range(0, w // 2):
        for y in range(y0, y1 + 1):
            if px[x, y] < 110:
                xs.append(x)
                break
    if not xs:
        return None
    return {
        "x1": max(xs),
        "baseline": y1,
        "em": (y1 - y0 + 1) / 0.82,
    }


class Layout:
    def __init__(self, base_image: str | Path):
        self.base = Image.open(base_image).convert("RGB")
        self.w, self.h = self.base.size
        self.page_w = round(PAGE_W_MM / 25.4 * DPI)
        self.page_h = round(PAGE_H_MM / 25.4 * DPI)

        self.ix0, self.iy0, self.ix1, self.iy1 = detect_frame(self.base) or FALLBACK_FRAME
        self.k = (IMG_W_MM / 25.4 * DPI) / self.w
        self.draw_w = round(self.w * self.k)
        self.draw_h = round(self.h * self.k)
        self.off_x = (self.page_w - self.draw_w) / 2
        self.off_y = (self.page_h - self.draw_h) / 2

        self.fx = (self.ix1 - self.ix0) / (PX1 - PX0)
        self.fy = (self.iy1 - self.iy0) / (PY1 - PY0)
        self.font_path = find_font()
        self.footer = detect_footer(self.base, self.iy1)
        self._bg: Image.Image | None = None

    def background(self) -> Image.Image:
        if self._bg is None:
            img = self.base.resize((self.draw_w, self.draw_h), Image.LANCZOS)
            canvas = Image.new("RGB", (self.page_w, self.page_h), "white")
            canvas.paste(img, (round(self.off_x), round(self.off_y)))
            self._bg = canvas
        return self._bg.copy()

    def to_canvas(self, x: float, y: float) -> tuple[float, float]:
        img_x = self.ix0 + (x - PX0) * self.fx
        img_y = self.iy0 + (PY1 - y) * self.fy
        return self.off_x + img_x * self.k, self.off_y + img_y * self.k

    def put(self, draw: ImageDraw.ImageDraw, text: str, x: float, y: float,
            size: float, bold: bool = False, align: str = "ls",
            shrink: float = 1.0) -> None:
        px = max(6, round(size * self.fy * self.k * CAL * shrink))
        font = ImageFont.truetype(self.font_path, px)
        cx, cy = self.to_canvas(x, y)
        draw.text((cx, cy + Y_OFF), text, font=font, fill=(0, 0, 0), anchor=align,
                  stroke_width=1 if bold else 0, stroke_fill=(0, 0, 0))

    def put_after_footer(self, draw: ImageDraw.ImageDraw, text: str) -> None:
        """在底图已印好的「请假单编号：」后面接上编号。"""
        if not self.footer:
            return
        em = self.footer["em"]
        x = self.footer["x1"] + em * 0.35
        cx = self.off_x + x * self.k
        cy = self.off_y + (self.footer["baseline"] + em * 0.08) * self.k
        px = max(6, round(em * self.k * CAL))
        font = ImageFont.truetype(self.font_path, px)
        draw.text((cx, cy), text, font=font, fill=(0, 0, 0), anchor="ls")


def _fit_name(name: str) -> tuple[float, str]:
    n = len(name)
    if n <= 3:
        return 1.0, "ls"
    if n == 4:
        return 0.88, "rs"
    if n == 5:
        return 0.78, "rs"
    return 0.70, "rs"


def _fit_college(name: str) -> float:
    n = len(name)
    if n <= 11:
        return 1.0
    return max(0.72, 11 / n)


def display_college(name: str) -> str:
    """表单上「兹有 ___ 学院学生」已含「学院」二字，名单里的后缀要去掉。"""
    return name[:-2] if name.endswith("学院") else name


def display_teacher(name: str) -> str:
    name = name.strip()
    return name if name.endswith("老师") else name + "老师"


def render_page(layout: Layout, rec: dict) -> Image.Image:
    img = layout.background()
    d = ImageDraw.Draw(img)
    put = layout.put

    reason = rec["reason"]
    lines = [reason[i:i + 13] for i in range(0, len(reason), 13)] or [""]

    # 存根
    for i, line in enumerate(lines[:2]):
        put(d, line, 37.9, 647.7 - i * 16.1, 12, True)
    put(d, f"{rec['name']}（{rec['student_id']}）", 79.9, 585.8, 10.5, True)
    put(d, rec["course_name"], 37.9, 554.6, 10.5, True)
    put(d, f"({rec['course_code']})", 37.9, 539.0, 10.5, True)
    put(d, rec["issuer"], 166.2, 522.3, 9, align="rs")
    put(d, rec["issue_date_cn"], 166.2, 506.7, 9, align="rs")

    # 正文
    put(d, display_teacher(rec["teacher"]), 239.7, 678.3, 10.5)
    college = display_college(rec["college"])
    put(d, college, 255.4, 660.5, 10.5, shrink=_fit_college(college))
    scale, anchor = _fit_name(rec["name"])
    put(d, rec["name"], 458.0 if anchor == "rs" else 428.6, 660.5, 10.5, True,
        align=anchor, shrink=scale)
    put(d, " " + rec["student_id"], 507.6, 660.5, 10.5, True)
    put(d, reason, 244.8, 642.5, 10.5, True, shrink=1.0 if len(reason) <= 30 else 0.9)
    put(d, rec["course_date_cn"], 260.7, 624.6, 10.5, True)
    put(d, f"{rec['course_code']}  {rec['course_name']}", 208.1, 606.6, 10.5, True)
    put(d, rec["issue_date_cn"], 559.4, 516.9, 10.5, align="rs")

    # 编号：底图已印「请假单编号：」，只补后面的数字
    layout.put_after_footer(d, rec["slip_no"])
    return img


def build_pdf(layout: Layout, app: dict, items: list[dict]) -> tuple[bytes, int]:
    pdf = PdfBuilder(PAGE_W_MM, PAGE_H_MM)
    for item in items:
        rec = {**app, **item}
        rec["course_date_cn"] = cn_date(item["course_date"])
        pdf.add_image(render_page(layout, rec))
    return pdf.build(), len(items)


def cn_date(iso: str) -> str:
    y, m, d = iso.split("-")
    return f"{int(y)}年{int(m)}月{int(d)}日"
