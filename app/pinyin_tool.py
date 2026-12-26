"""中文姓名 → 英文（拼音）转写。

规则（与需求一致）：
- **姓一个词，名一个词**：张思远 → Zhang Siyuan；张思 → Zhang Si
- 复姓按常见复姓表处理：欧阳 → Ouyang
- 名超过一个字时合并成一个词，首字母大写
- 非中文字符原样保留（英文名/生僻字混合时不会丢内容）
"""

from __future__ import annotations

import re

try:
    from pypinyin import Style, pinyin
except Exception:  # pragma: no cover - 没装 pypinyin 时退化为原文
    Style = None
    pinyin = None

# 常见复姓（两字）
COMPOUND_SURNAMES = {
    "欧阳", "太史", "端木", "上官", "司马", "东方", "独孤", "南宫", "万俟",
    "闻人", "夏侯", "诸葛", "尉迟", "公羊", "赫连", "澹台", "皇甫", "宗政",
    "濮阳", "公冶", "太叔", "申屠", "公孙", "慕容", "仲孙", "钟离", "长孙",
    "宇文", "司徒", "鲜于", "司空", "闾丘", "子车", "亓官", "司寇", "巫马",
    "公西", "颛孙", "壤驷", "公良", "漆雕", "乐正", "宰父", "谷梁", "拓跋",
    "夹谷", "轩辕", "令狐", "段干", "百里", "呼延", "东郭", "南门", "羊舌",
    "微生", "梁丘", "左丘", "东门", "西门", "南宫", "第五",
}

HANZI_RE = re.compile(r"[\u4e00-\u9fff]")


def _syllables(text: str) -> list[str]:
    if pinyin is None:
        return []
    out = []
    for item in pinyin(text, style=Style.NORMAL, errors="ignore"):
        if item and item[0]:
            out.append(item[0])
    return out


def _cap(word: str) -> str:
    return word[:1].upper() + word[1:].lower() if word else ""


def english_name(chinese: str) -> str:
    """把中文姓名转成 `Zhang Siyuan` 形式；无法识别时回退为原文。"""
    raw = (chinese or "").strip()
    if not raw:
        return ""
    compact = raw.replace(" ", "")
    m = re.match(r"^([\u4e00-\u9fff]+)(.*)$", compact)
    if not m:
        return raw
    han, tail = m.group(1), m.group(2).strip()

    surname_chars = 2 if (len(han) >= 2 and han[:2] in COMPOUND_SURNAMES) else 1
    surname, given = han[:surname_chars], han[surname_chars:]

    s_syl = _syllables(surname)
    if not s_syl:
        return raw
    surname_en = _cap("".join(s_syl))
    given_en = _cap("".join(_syllables(given))) if given else ""

    base = f"{surname_en} {given_en}".strip()
    return (base + (" " + tail if tail else "")).strip()


def english_name_parts(chinese: str) -> tuple[str, str]:
    """返回 (姓, 名) 两段拼音，供需要分栏展示的场景使用。"""
    full = english_name(chinese)
    parts = full.split(" ", 1)
    return (parts[0], parts[1] if len(parts) > 1 else "")
