"""富文本白名单清洗的单元测试（部门例会纪要的安全边界）。"""

from __future__ import annotations

import unittest

from app import richtext


class Sanitize(unittest.TestCase):
    def test_keeps_layout_tags(self):
        html = ("<h2>标题</h2><p>正文<strong>加粗</strong><em>斜体</em></p>"
                "<ul><li>一</li><li>二</li></ul><blockquote>引用</blockquote>")
        self.assertEqual(richtext.sanitize(html), html)

    def test_drops_script_and_style_blocks(self):
        out = richtext.sanitize("<p>前</p><script>alert(1)</script>"
                                "<style>p{color:red}</style><p>后</p>")
        self.assertEqual(out, "<p>前</p><p>后</p>")

    def test_drops_event_handlers_and_styles(self):
        out = richtext.sanitize('<p onclick="x()" style="color:red" class="a">段落</p>')
        self.assertEqual(out, "<p>段落</p>")
        self.assertNotIn("onclick", out)
        self.assertNotIn("style", out)

    def test_drops_dangerous_links(self):
        out = richtext.sanitize('<a href="javascript:alert(1)">坏</a>')
        self.assertEqual(out, "<a>坏</a>")

    def test_keeps_safe_links_with_rel(self):
        out = richtext.sanitize('<a href="https://example.edu.cn/a?b=1&c=2">好</a>')
        self.assertIn('href="https://example.edu.cn/a?b=1&amp;c=2"', out)
        self.assertIn('rel="noopener noreferrer"', out)

    def test_closes_unclosed_tags(self):
        self.assertEqual(richtext.sanitize("<p>未闭合<em>强调"),
                         "<p>未闭合<em>强调</em></p>")

    def test_implicit_list_item_close(self):
        self.assertEqual(richtext.sanitize("<ul><li>一<li>二</ul>"),
                         "<ul><li>一</li><li>二</li></ul>")

    def test_escapes_stray_angle_brackets(self):
        self.assertEqual(richtext.sanitize("5 < 6 & 7 > 3"),
                         "5 &lt; 6 &amp; 7 &gt; 3")

    def test_images_and_unknown_tags_are_dropped(self):
        out = richtext.sanitize("<img src=x onerror=alert(1)><marquee>跑马灯</marquee>")
        self.assertEqual(out, "跑马灯")

    def test_idempotent(self):
        html = ('<h2>会议</h2><p>a<br>b</p><table><tr><td>1</td></tr></table>'
                '<a href="http://x.cn">l</a>')
        once = richtext.sanitize(html)
        self.assertEqual(richtext.sanitize(once), once)

    def test_plain_text_and_summary(self):
        html = richtext.sanitize("<p>第一段</p><p>第二段</p>")
        self.assertEqual(richtext.plain_text(html).replace("\n", ""), "第一段第二段")
        long = "<p>" + "字" * 80 + "</p>"
        self.assertTrue(richtext.summary(long).endswith("…"))
        self.assertEqual(len(richtext.summary(long, limit=10)), 11)

    def test_empty_content(self):
        for raw in ("", "<p></p>", "<p>&nbsp;</p>", "<script>x</script>"):
            self.assertEqual(richtext.plain_text(richtext.sanitize(raw)), "", raw)


class ToBlocks(unittest.TestCase):
    """导出 Word 用的块结构。"""

    def test_blocks_and_inline_styles(self):
        blocks = richtext.to_blocks(
            "<h2>标题</h2><p>甲<strong>乙</strong><em>丙</em></p>")
        self.assertEqual([b["kind"] for b in blocks], ["h2", "p"])
        runs = blocks[1]["runs"]
        self.assertEqual("".join(r["text"] for r in runs), "甲乙丙")
        self.assertTrue(runs[1]["bold"])
        self.assertTrue(runs[2]["italic"])

    def test_list_markers(self):
        blocks = richtext.to_blocks("<ul><li>一</li><li>二</li></ul>")
        self.assertEqual([b["kind"] for b in blocks], ["li", "li"])
        self.assertFalse(blocks[0]["ordered"])
        ordered = richtext.to_blocks("<ol><li>甲</li><li>乙</li></ol>")
        self.assertTrue(ordered[0]["ordered"])
        self.assertEqual(ordered[1]["index"], 2)

    def test_table_cells_flattened(self):
        blocks = richtext.to_blocks("<table><tr><td>A</td><td>B</td></tr></table>")
        self.assertEqual("".join(r["text"] for r in blocks[0]["runs"]), "A　|　B")

    def test_br_and_empty(self):
        self.assertEqual(richtext.to_blocks(""), [])
        blocks = richtext.to_blocks("<p>一<br>二</p>")
        self.assertEqual("".join(r["text"] for r in blocks[0]["runs"]), "一\n二")


if __name__ == "__main__":
    unittest.main()
