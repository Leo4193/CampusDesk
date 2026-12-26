"""部署配置测试：附件 PDF 预览靠同源 <iframe>，安全响应头不能把它打死。

2026-11-08 线上故障：`/files/<id>` 的响应被 Nginx 加了 `X-Frame-Options: DENY`
和 CSP `frame-ancestors 'none'`，预览框只显示“拒绝了我们的连接请求”。
"""

from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIGS = [
    ROOT / "deploy" / "nginx-campusdesk.conf",
    ROOT / "deploy" / "enable-https.sh",
]


class TestFrameHeaders(unittest.TestCase):
    def test_configs_allow_same_origin_frames(self):
        for path in CONFIGS:
            text = path.read_text(encoding="utf-8")
            with self.subTest(path=path.name):
                self.assertIn("X-Frame-Options SAMEORIGIN", text)
                self.assertIn("frame-ancestors 'self'", text)
                self.assertNotIn("X-Frame-Options DENY", text)
                self.assertNotIn("frame-ancestors 'none'", text)

    def test_install_sh_heals_existing_site_config(self):
        text = (ROOT / "deploy" / "install.sh").read_text(encoding="utf-8")
        self.assertIn("X-Frame-Options SAMEORIGIN", text)
        self.assertIn("frame-ancestors 'self'", text)


if __name__ == "__main__":
    unittest.main()
