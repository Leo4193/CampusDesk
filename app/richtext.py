"""富文本白名单清洗。

部门例会纪要是用户提交的 HTML，直接回显等于给了存储型 XSS 的入口。
这里用标准库 HTMLParser 重新序列化：只保留排版标签，丢掉脚本、样式、
事件属性和一切外来属性；`<a>` 只允许 http(s)/mailto，并强制加 rel=noopener。

清洗是幂等的：对已清洗的 HTML 再洗一次结果不变（测试里有断言）。
"""

from __future__ import annotations

import re
from html import escape, unescape
from html.parser import HTMLParser

# 排版用途的标签；其余标签一律去掉（内容保留）
ALLOWED_TAGS = {
    "p", "div", "br", "hr", "strong", "b", "em", "i", "u", "s", "strike",
    "h1", "h2", "h3", "h4", "ul", "ol", "li", "blockquote", "pre", "code",
    "table", "thead", "tbody", "tr", "th", "td", "span", "a",
}
VOID_TAGS = {"br", "hr"}
# 开新标签时隐式结束的同名/同组标签（浏览器本来就按这个规则解析）
IMPLICIT_CLOSE = {
    "li": {"li"}, "p": {"p"}, "tr": {"tr", "td", "th"},
    "td": {"td", "th"}, "th": {"td", "th"},
}
# 整段丢弃（含内容）：脚本/样式/内嵌对象
SKIP_CONTENT = {
    "script", "style", "title", "head", "meta", "link", "iframe", "frame",
    "object", "embed", "svg", "math", "template", "noscript", "form",
    "input", "button", "textarea", "select",
}
LINK_SCHEMES = ("http://", "https://", "mailto:")

_TAG_RE = re.compile(r"<[^>]*>")


class _Cleaner(HTMLParser):
    def __init__(self, max_len: int = 200_000):
        super().__init__(convert_charrefs=True)
        self.out: list[str] = []
        self.stack: list[str] = []
        self.skip = 0
        self.max_len = max_len
        self.size = 0

    # -- 内部 ---------------------------------------------------------
    def _attrs(self, tag: str, attrs) -> str:
        if tag != "a":
            return ""
        href = ""
        for key, value in attrs:
            if key.lower() == "href" and value:
                href = value.strip()
                break
        low = href.lower()
        if not href or not low.startswith(LINK_SCHEMES):
            return ""
        return (f' href="{escape(href)}" target="_blank"'
                f' rel="noopener noreferrer"')

    def _emit(self, text: str) -> None:
        self.size += len(text)
        if self.size <= self.max_len * 4:      # 防御性上限，防止畸形输入撑爆内存
            self.out.append(text)

    # -- HTMLParser 回调 ----------------------------------------------
    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in SKIP_CONTENT:
            self.skip += 1
            return
        if self.skip or tag not in ALLOWED_TAGS:
            return
        if tag in VOID_TAGS:
            self._emit(f"<{tag}>")
            return
        for close in IMPLICIT_CLOSE.get(tag, ()):
            while self.stack and self.stack[-1] == close:
                self.stack.pop()
                self._emit(f"</{close}>")
        self._emit(f"<{tag}{self._attrs(tag, attrs)}>")
        self.stack.append(tag)

    def handle_startendtag(self, tag, attrs):
        tag = tag.lower()
        if self.skip or tag in SKIP_CONTENT or tag not in ALLOWED_TAGS:
            return
        if tag in VOID_TAGS:
            self._emit(f"<{tag}>")
            return
        attr = self._attrs(tag, attrs)
        self._emit(f"<{tag}{attr}></{tag}>")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in SKIP_CONTENT:
            self.skip = max(0, self.skip - 1)
            return
        if self.skip or tag not in ALLOWED_TAGS or tag in VOID_TAGS:
            return
        if tag not in self.stack:
            return
        while self.stack:
            top = self.stack.pop()
            self._emit(f"</{top}>")
            if top == tag:
                break

    def handle_data(self, data):
        if self.skip:
            return
        self._emit(escape(data, quote=False))


def sanitize(html: str, max_len: int = 200_000) -> str:
    """返回清洗后的 HTML（标签闭合、文本已转义）。"""
    raw = (html or "")[:max_len]
    cleaner = _Cleaner(max_len=max_len)
    try:
        cleaner.feed(raw)
        cleaner.close()
    except Exception:  # noqa: BLE001  解析异常时退回纯文本
        return escape(_TAG_RE.sub("", raw), quote=False)
    while cleaner.stack:
        cleaner._emit(f"</{cleaner.stack.pop()}>")
    return "".join(cleaner.out).strip()


def plain_text(html: str) -> str:
    """取纯文本（用于判空、字数与摘要）。输入应为已清洗的 HTML。"""
    text = _TAG_RE.sub("", html or "")
    return unescape(text).replace("\xa0", " ").strip()


def summary(html: str, limit: int = 60) -> str:
    text = re.sub(r"\s+", " ", plain_text(html))
    return text if len(text) <= limit else text[:limit] + "…"


# ---------------------------------------------------------------- 导出用：块结构

_BLOCK_KIND = {
    "h1": "h1", "h2": "h2", "h3": "h3", "h4": "h3",
    "li": "li", "blockquote": "quote", "tr": "p",
    "p": "p", "div": "p", "pre": "p",
}
_INLINE_STYLE = {"strong": "bold", "b": "bold", "em": "italic", "i": "italic",
                 "u": "underline", "s": "strike", "strike": "strike",
                 "code": "mono"}


class _BlockParser(HTMLParser):
    """把清洗过的 HTML 拍平成「段落块 + 行内样式」，供 docx 导出。"""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.blocks: list[dict] = []
        self.runs: list[dict] = []
        self.styles: list[str] = []
        self.kind = "p"
        self.ordered = False
        self.list_stack: list[str] = []
        self.li_index = 0

    # -- 内部 ---------------------------------------------------------
    def _flush(self):
        text_parts = [r["text"] for r in self.runs]
        if "".join(text_parts).strip():
            self.blocks.append({"kind": self.kind, "runs": self.runs,
                                "ordered": self.ordered, "index": self.li_index})
        self.runs = []
        self.kind = "p"
        self.ordered = False

    def _add(self, text: str):
        if not text:
            return
        style = set(self.styles)
        self.runs.append({"text": text, "bold": "bold" in style,
                          "italic": "italic" in style,
                          "underline": "underline" in style,
                          "strike": "strike" in style,
                          "mono": "mono" in style})

    # -- HTMLParser 回调 ----------------------------------------------
    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in ("ul", "ol"):
            self.list_stack.append("ol" if tag == "ol" else "ul")
            return
        if tag == "li":
            self._flush()
            self.kind = "li"
            self.ordered = bool(self.list_stack and self.list_stack[-1] == "ol")
            self.li_index += 1
            return
        if tag == "br":
            self._add("\n")
            return
        if tag in _INLINE_STYLE:
            self.styles.append(_INLINE_STYLE[tag])
            return
        if tag in _BLOCK_KIND:
            self._flush()
            self.kind = _BLOCK_KIND[tag]
            return
        if tag in ("td", "th"):
            self._add("　|　")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in ("ul", "ol"):
            self._flush()
            if self.list_stack:
                self.list_stack.pop()
            self.li_index = 0
            return
        if tag in ("li", "p", "div", "pre", "tr", "blockquote",
                   "h1", "h2", "h3", "h4"):
            self._flush()
            return
        if tag in _INLINE_STYLE and self.styles:
            for i in range(len(self.styles) - 1, -1, -1):
                if self.styles[i] == _INLINE_STYLE[tag]:
                    del self.styles[i]
                    break

    def handle_data(self, data):
        self._add(data)


def to_blocks(html: str) -> list[dict]:
    """返回 [{kind, runs:[{text,bold,italic,underline,strike,mono}], ordered, index}]。

    kind: p / h1 / h2 / h3 / li / quote。空白块会被丢掉。
    """
    parser = _BlockParser()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception:  # noqa: BLE001
        return [{"kind": "p", "runs": [{"text": plain_text(html or ""),
                                        "bold": False, "italic": False,
                                        "underline": False, "strike": False,
                                        "mono": False}],
                 "ordered": False, "index": 0}]
    parser._flush()
    # 去掉行内表格分隔符残留（首个 run 的前导、末个 run 的尾随）
    blocks = []
    for block in parser.blocks:
        runs = block["runs"]
        if not runs:
            continue
        runs[0]["text"] = runs[0]["text"].lstrip("　| ")
        runs[-1]["text"] = runs[-1]["text"].rstrip("　| ")
        runs = [r for r in runs if r["text"]]
        if runs and "".join(r["text"] for r in runs).strip():
            blocks.append({**block, "runs": runs})
    return blocks
