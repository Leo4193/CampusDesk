"""A4（或任意幅面）整页叠字渲染。

与 `render.py`（请假单：以表格外框为参照的 PDF 点坐标）不同，
新证明的底图是整页扫描件，没有可检测的表格框，因此这里用**页面比例坐标**：
    x, y ∈ [0, 1]，原点左上，y 为文字基线位置
这样换扫描分辨率、换渲染 DPI 都不用改坐标表。
"""

from __future__ import annotations

import os
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

from . import config

SUPPORTED_FONT_SUFFIX = (".ttc", ".ttf", ".otf")

FONT_CANDIDATES = [
    os.environ.get("APP_FONT", ""),
    str(Path(__file__).resolve().parent.parent / "assets" / "fonts" / "simsun.ttc"),
    "/opt/campusdesk/assets/fonts/simsun.ttc",
    r"C:\Windows\Fonts\simsun.ttc",
    "/usr/share/fonts/opentype/noto/NotoSerifCJK-Regular.ttc",
    "/System/Library/Fonts/Supplemental/Songti.ttc",
    "/System/Library/Fonts/Hiragino Sans GB.ttc",
    "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
]


def find_font() -> str:
    for p in FONT_CANDIDATES:
        if p and Path(p).exists():
            return p
    raise RuntimeError("找不到中文字体，请设置 APP_FONT（推荐 simsun.ttc）")


# 英文（西文）字体：证明上的英文部分要求 Times New Roman 风格
SERIF_CANDIDATES = [
    os.environ.get("APP_FONT_EN", ""),
    str(Path(__file__).resolve().parent.parent / "assets" / "fonts" / "times.ttf"),
    r"C:\Windows\Fonts\times.ttf",
    "/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf",
    "/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf",
]


def find_serif_font() -> str | None:
    """找不到就用中文字体兜底（SimSun 本身也带西文字形）。"""
    for p in SERIF_CANDIDATES:
        if p and Path(p).exists():
            return p
    return None


class Sheet:
    """一张整页底图 + 叠字。坐标全部用页面比例。"""

    def __init__(self, base_image: str | Path, width_mm: float, height_mm: float,
                 dpi: int = 300, font_path: str | None = None):
        self.base = Image.open(base_image).convert("RGB")
        self.width_mm = width_mm
        self.height_mm = height_mm
        self.dpi = dpi
        self.w = round(width_mm / 25.4 * dpi)
        self.h = round(height_mm / 25.4 * dpi)
        self.font_path = font_path or find_font()
        self.serif_path = find_serif_font()
        self._scaled: Image.Image | None = None

    # -- 画布 ---------------------------------------------------------
    def canvas(self) -> Image.Image:
        if self._scaled is None:
            self._scaled = self.base.resize((self.w, self.h), Image.LANCZOS)
        return self._scaled.copy()

    def px(self, x_frac: float, y_frac: float) -> tuple[float, float]:
        return x_frac * self.w, y_frac * self.h

    def font(self, size_pt: float, serif: bool = False) -> ImageFont.FreeTypeFont:
        px = max(6, round(size_pt / 72 * self.dpi))
        path = (self.serif_path or self.font_path) if serif else self.font_path
        return ImageFont.truetype(path, px)

    # -- 写字 ---------------------------------------------------------
    def put(self, draw: ImageDraw.ImageDraw, text: str, x: float, y: float,
            size_pt: float = 12, bold: bool = False, align: str = "ls",
            shrink: float = 1.0, serif: bool = False) -> None:
        if not text:
            return
        cx, cy = self.px(x, y)
        font = self.font(size_pt * shrink, serif=serif)
        draw.text((cx, cy), text, font=font, fill=(0, 0, 0), anchor=align,
                  stroke_width=1 if bold else 0, stroke_fill=(0, 0, 0))

    def fit(self, text: str, max_frac: float, size_pt: float,
            bold: bool = False) -> float:
        """粗略估算：返回能塞进 max_frac 宽度的字号缩放比例。"""
        if not text:
            return 1.0
        font = self.font(size_pt)
        try:
            width = font.getlength(text)
        except AttributeError:          # 老版本 Pillow
            width = font.getsize(text)[0]
        limit = max_frac * self.w
        if width <= limit:
            return 1.0
        return max(0.6, limit / width)


def measure_text(sheet: Sheet, text: str, size_pt: float,
                 serif: bool = False) -> float:
    """返回文字宽度占页宽的比例，用于自动缩字号。"""
    font = sheet.font(size_pt, serif=serif)
    try:
        width = font.getlength(text)
    except AttributeError:
        width = font.getsize(text)[0]
    return width / sheet.w
