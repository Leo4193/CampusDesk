"""极简 .docx 生成器：A4 竖开、段落、单行多列表格。

只用标准库（zipfile + 手写 OOXML），不引入 python-docx 依赖——
服务器上只装了 Pillow / pypdf / openpyxl / pypinyin，多装一个包就多一处部署风险。

Word 对 OOXML 很宽容：只要 zip 结构、[Content_Types].xml、document.xml 对，
段落与表格就能正常打开；样式全部写成行内属性，不依赖 styles.xml。
"""

from __future__ import annotations

import zipfile
from io import BytesIO
from xml.sax.saxutils import escape

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"

# A4 竖开：11906 × 16838 twips；页边距 1134 twips ≈ 2cm
PAGE_W, PAGE_H = 11906, 16838
MARGIN = 1134
USABLE_W = PAGE_W - MARGIN * 2          # 9638 twips

CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="xml" ContentType="application/xml"/>
<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""

RELS = """<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="word/document.xml"/>
</Relationships>"""


def _text(value: str) -> str:
    return escape(value or "").replace("\n", "</w:t><w:br/><w:t xml:space=\"preserve\">")


def _run(text: str, *, bold=False, italic=False, underline=False,
         strike=False, mono=False, size=21, color=None) -> str:
    """一个 run。size 用半磅（21 = 10.5pt）。"""
    props = []
    font = "Consolas" if mono else "Times New Roman"
    props.append(f'<w:rFonts w:ascii="{font}" w:hAnsi="{font}" w:eastAsia="宋体"/>')
    if bold:
        props.append("<w:b/>")
    if italic:
        props.append("<w:i/>")
    if underline:
        props.append('<w:u w:val="single"/>')
    if strike:
        props.append("<w:strike/>")
    if color:
        props.append(f'<w:color w:val="{color}"/>')
    props.append(f'<w:sz w:val="{size}"/><w:szCs w:val="{size}"/>')
    return (f"<w:r><w:rPr>{''.join(props)}</w:rPr>"
            f'<w:t xml:space="preserve">{_text(text)}</w:t></w:r>')


def _para(runs: str, *, align: str = "", before: int = 0, after: int = 60,
          indent: int = 0, hanging: int = 0, spacing: int = 300,
          left_border: bool = False, bottom_border: bool = False) -> str:
    props = [f'<w:spacing w:before="{before}" w:after="{after}"'
             f' w:line="{spacing}" w:lineRule="auto"/>']
    if align:
        props.append(f'<w:jc w:val="{align}"/>')
    if indent:
        props.append(f'<w:ind w:left="{indent}" w:hanging="{hanging}"/>')
    borders = ""
    if left_border:
        borders += ('<w:left w:val="single" w:sz="12" w:space="6"'
                    ' w:color="8B1E2D"/>')
    if bottom_border:
        borders += ('<w:bottom w:val="single" w:sz="6" w:space="4"'
                    ' w:color="CCCCCC"/>')
    if borders:
        props.append(f"<w:pBdr>{borders}</w:pBdr>")
    return f"<w:p><w:pPr>{''.join(props)}</w:pPr>{runs}</w:p>"


def _cell(paragraphs: str, width: int) -> str:
    return (f"<w:tc><w:tcPr><w:tcW w:w=\"{width}\" w:type=\"dxa\"/>"
            f'<w:vAlign w:val="top"/></w:tcPr>{paragraphs or "<w:p/>"}</w:tc>')


class Docx:
    """按顺序攒段落；也可以放一个「一行 N 列」的表格。"""

    def __init__(self):
        self.body: list[str] = []

    # -- 段落 ---------------------------------------------------------
    def heading(self, text: str, *, size: int = 32, align: str = "",
                before: int = 0, after: int = 120) -> None:
        self.body.append(_para(_run(text, bold=True, size=size), align=align,
                               before=before, after=after, spacing=320))

    def paragraph(self, text: str, *, size: int = 21, align: str = "",
                  before: int = 0, after: int = 60) -> None:
        self.body.append(_para(_run(text, size=size), align=align,
                               before=before, after=after))

    def blocks(self, blocks: list[dict], *, size: int = 21) -> None:
        """把 richtext.to_blocks() 的块写成一串段落。"""
        for block in blocks:
            kind = block.get("kind", "p")
            runs = "".join(
                _run(r["text"], bold=r.get("bold"), italic=r.get("italic"),
                     underline=r.get("underline"), strike=r.get("strike"),
                     mono=r.get("mono"),
                     size=size + (2 if kind in ("h1", "h2") else 0))
                for r in block["runs"])
            if kind in ("h1", "h2", "h3"):
                self.body.append(_para(runs, before=120 if kind != "h3" else 80,
                                       after=60))
            elif kind == "li":
                mark = f"{block.get('index', 1)}. " if block.get("ordered") else "• "
                self.body.append(_para(_run(mark, size=size) + runs,
                                       indent=340, hanging=200, after=40))
            elif kind == "quote":
                self.body.append(_para(runs, indent=340, left_border=True,
                                       after=80))
            else:
                self.body.append(_para(runs, after=60))

    # -- 表格 ---------------------------------------------------------
    def _cell_paragraphs(self, cell: dict, size: int) -> str:
        inner = [_para(_run(cell.get("title", ""), bold=True, size=size + 3),
                       after=80, spacing=280, bottom_border=True)]
        inner.extend(
            _para(
                "".join(_run(r["text"], bold=r.get("bold"),
                             italic=r.get("italic"),
                             underline=r.get("underline"),
                             strike=r.get("strike"), size=size)
                        for r in block["runs"]),
                indent=200 if block.get("kind") == "li" else 0,
                hanging=200 if block.get("kind") == "li" else 0,
                after=50, spacing=280)
            for block in cell.get("blocks", []))
        return "".join(inner)

    def table(self, rows: list[list[dict]], *, widths: list[int] | None = None,
              size: int = 21) -> None:
        """通用表格。rows 是「一行若干格」的列表，每格 {title, blocks}。

        部门例会纪要导出的用法是「一列六行」：每行一个部门，整页通栏。
        """
        if not rows:
            return
        ncols = max(len(row) for row in rows)
        if not widths:
            widths = [USABLE_W // max(1, ncols)] * ncols
        grid = "".join(f'<w:gridCol w:w="{w}"/>' for w in widths)
        borders = "".join(
            f'<w:{side} w:val="single" w:sz="4" w:space="0" w:color="999999"/>'
            for side in ("top", "left", "bottom", "right", "insideH", "insideV"))
        trs = []
        for row in rows:
            cells = "".join(_cell(self._cell_paragraphs(cell, size), width)
                            for cell, width in zip(row, widths))
            trs.append(f"<w:tr>{cells}</w:tr>")
        self.body.append(
            f'<w:tbl><w:tblPr><w:tblW w:w="{sum(widths)}" w:type="dxa"/>'
            f'<w:tblBorders>{borders}</w:tblBorders>'
            f'<w:tblLayout w:type="fixed"/>'
            f'<w:tblCellMar><w:top w:w="80" w:type="dxa"/>'
            f'<w:left w:w="100" w:type="dxa"/><w:bottom w:w="80" w:type="dxa"/>'
            f'<w:right w:w="100" w:type="dxa"/></w:tblCellMar></w:tblPr>'
            f"<w:tblGrid>{grid}</w:tblGrid>{''.join(trs)}</w:tbl>")

    # -- 输出 ---------------------------------------------------------
    def build(self) -> bytes:
        sect = (f'<w:sectPr><w:pgSz w:w="{PAGE_W}" w:h="{PAGE_H}"/>'
                f'<w:pgMar w:top="{MARGIN}" w:right="{MARGIN}" w:bottom="{MARGIN}"'
                f' w:left="{MARGIN}" w:header="851" w:footer="992" w:gutter="0"/>'
                f"</w:sectPr>")
        document = (f'<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                    f'<w:document xmlns:w="{W}"><w:body>'
                    f'{"".join(self.body)}{sect}</w:body></w:document>')
        buf = BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", CONTENT_TYPES)
            zf.writestr("_rels/.rels", RELS)
            zf.writestr("word/document.xml", document)
        return buf.getvalue()
