"""两类新证明的版式定义（A4 竖版，坐标是页面比例）。

坐标来源：`tools/probe_cert_layout.py` 对底图逐行实测（文字段与空白位），
再用 `tools/render_cert_sample.py` 输出样张肉眼校准。

约定：
- x, y ∈ [0,1]，原点左上；y 是**基线**位置
- align: ls=左基线 / ms=中基线 / rs=右基线
- 所有字段都做自动缩字：超宽时按可用宽度压缩，最小 0.6 倍
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from . import config
from .sheet import Sheet, measure_text

ASSETS = Path(__file__).resolve().parent.parent / "assets" / "certificates"


@dataclass
class Field:
    key: str
    x: float
    y: float
    size: float = 12.0
    bold: bool = False
    align: str = "ls"
    max_width: float = 0.30          # 可用宽度（页宽比例），用于自动缩字
    prefix: str = ""
    suffix: str = ""
    serif: bool = False              # 英文部分用 Times 风格字体


@dataclass
class CertLayout:
    name: str
    base: Path
    width_mm: float = 210.0
    height_mm: float = 297.0
    fields: list[Field] = field(default_factory=list)
    list_field: Field | None = None
    list_step: float = 0.0           # 多行字段的行距（页高比例）
    list_max: int = config.POSITION_RECORD_MAX

    def sheet(self) -> Sheet:
        return Sheet(self.base, self.width_mm, self.height_mm)


# ---------------------------------------------------------------- 志愿服务证明

VOLUNTEER = CertLayout(
    name=config.CERT_VOLUNTEER,
    base=ASSETS / "volunteer.png",
    fields=[
        Field("name", 0.2985, 0.3585, 13.0, bold=True, align="ms", max_width=0.13),
        Field("student_id", 0.5490, 0.3585, 13.0, bold=True, align="ms", max_width=0.12),
        Field("date_cn", 0.6680, 0.3585, 13.0, bold=True, max_width=0.28),
        Field("activity_name", 0.500, 0.4330, 13.0, bold=True, align="ms",
              max_width=0.62),
        Field("name_en", 0.360, 0.5810, 12.5, max_width=0.20, serif=True),
        Field("student_id_en", 0.730, 0.5810, 12.5, max_width=0.15, serif=True),
        Field("activity_name_en", 0.500, 0.6550, 12.5, bold=True, align="ms",
              max_width=0.62, serif=True),
        Field("date_en", 0.155, 0.6910, 12.5, max_width=0.16, serif=True),
        # 公章处的开具日期（样例：2026年1月1日，位于右下印章下缘）
        Field("issue_date_cn", 0.713, 0.8285, 13.0, max_width=0.17),
    ],
)

# ---------------------------------------------------------------- 工作证明（正面）

WORK_FRONT = CertLayout(
    name=config.CERT_WORK,
    base=ASSETS / "work-front.png",
    fields=[
        Field("serial", 0.258, 0.1730, 11.0, max_width=0.34),
        Field("name", 0.3110, 0.3410, 12.0, bold=True, align="ms", max_width=0.13),
        Field("student_id", 0.5775, 0.3410, 12.0, bold=True, align="ms", max_width=0.14),
        Field("start_ym", 0.682, 0.3410, 12.0, bold=True, max_width=0.28),
        Field("end_ym", 0.2380, 0.3710, 12.0, bold=True, align="ms", max_width=0.16),
        Field("rating", 0.298, 0.4900, 12.0, bold=True, max_width=0.20),
        # 落款只保留日期（样例位置：印章下方偏右），不再写「校园学生事务中心」
        Field("issue_date", 0.872, 0.8780, 13.0, align="rs", max_width=0.17),
    ],
    list_field=Field("position_line", 0.125, 0.5485, 12.0, max_width=0.77),
    list_step=0.0295,
    list_max=config.POSITION_RECORD_MAX,
)

WORK_BACK = CertLayout(name=config.CERT_WORK + "-back",
                       base=ASSETS / "work-back.png")

LAYOUTS = {
    config.CERT_VOLUNTEER: VOLUNTEER,
    config.CERT_WORK: WORK_FRONT,
}


def render(layout: CertLayout, values: dict) -> "object":
    """按字段表把 values 画到底图上，返回 PIL.Image。"""
    sheet = layout.sheet()
    img = sheet.canvas()
    from PIL import ImageDraw

    draw = ImageDraw.Draw(img)
    for f in layout.fields:
        text = values.get(f.key)
        if not text:
            continue
        text = f"{f.prefix}{text}{f.suffix}"
        shrink = 1.0
        if f.max_width:
            width = measure_text(sheet, text, f.size, serif=f.serif)
            if width > f.max_width:
                shrink = max(0.6, f.max_width / width)
        sheet.put(draw, text, f.x, f.y, f.size, bold=f.bold, align=f.align,
                  shrink=shrink, serif=f.serif)

    if layout.list_field:
        lines = values.get(layout.list_field.key) or []
        for i, line in enumerate(lines[:layout.list_max]):
            shrink = 1.0
            width = measure_text(sheet, line, layout.list_field.size)
            if width > layout.list_field.max_width:
                shrink = max(0.6, layout.list_field.max_width / width)
            sheet.put(draw, line, layout.list_field.x,
                      layout.list_field.y + i * layout.list_step,
                      layout.list_field.size, bold=layout.list_field.bold,
                      align="ls", shrink=shrink)
    return img


def render_static(layout: CertLayout):
    return layout.sheet().canvas()
