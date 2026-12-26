"""Office 预览转换的缓存与降级测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from app import preview


class PreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.src = self.root / "报告.docx"
        self.src.write_bytes(b"docx-bytes")
        self.item = {"id": 7, "name": "报告.docx", "stored_path": str(self.src)}
        self.cache = self.root / "preview"
        self.cache.mkdir()
        self._patch = mock.patch.object(preview, "_cache_dir", return_value=self.cache)
        self._patch.start()
        preview._LAST_CLEAN = 0

    def tearDown(self):
        self._patch.stop()
        self.tmp.cleanup()

    def test_is_office(self):
        for name in ("a.doc", "a.docx", "a.ppt", "a.pptx", "a.xls", "a.xlsx"):
            self.assertTrue(preview.is_office(name), name)
        for name in ("a.png", "a.pdf", "a.zip", "a.txt"):
            self.assertFalse(preview.is_office(name), name)

    def test_missing_soffice_raises(self):
        with mock.patch.object(preview, "soffice_bin", return_value=None):
            with self.assertRaises(preview.PreviewError) as ctx:
                preview.pdf_for(self.item)
        self.assertIn("LibreOffice", str(ctx.exception))

    def test_convert_once_then_cache(self):
        calls = []

        def fake_convert(exe, src, cache):
            calls.append((exe, src))
            cache.write_bytes(b"%PDF-1.4 fake")

        with mock.patch.object(preview, "soffice_bin", return_value="/usr/bin/soffice"):
            with mock.patch.object(preview, "_convert", side_effect=fake_convert):
                first = preview.pdf_for(self.item)
                second = preview.pdf_for(self.item)
        self.assertEqual(first, b"%PDF-1.4 fake")
        self.assertEqual(second, first)
        self.assertEqual(len(calls), 1)
        self.assertTrue(preview.cache_path(self.item).exists())

    def test_missing_source_raises(self):
        item = dict(self.item, stored_path=str(self.root / "nope.docx"))
        with self.assertRaises(preview.PreviewError):
            preview.pdf_for(item)

    def test_cache_key_changes_with_mtime(self):
        path = preview.cache_path(self.item)
        self.src.write_bytes(b"changed")
        self.assertNotEqual(path, preview.cache_path(self.item))


if __name__ == "__main__":
    unittest.main()
