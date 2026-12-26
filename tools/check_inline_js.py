"""校验审批页里的内联 <script>：渲染页面 → 抽脚本 → 交给 node --check。

页面模板是 Python f-string，JS 的花括号要写两遍，改动后很容易漏一个，
浏览器里表现为「所有按钮都点不动」。这个脚本用来在提交前拦住这类错误。

用法：python tools/check_inline_js.py [node路径]
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
TMP = Path(tempfile.mkdtemp(prefix="campusdesk-js-"))
os.environ.setdefault("DATA_DIR", str(TMP))
os.environ.setdefault(
    "APP_KEY", "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff")
os.environ.setdefault("MAIL_MODE", "dev")
sys.path.insert(0, str(ROOT))

from app import server, web_certs  # noqa: E402,F401  (import server 注入 v2 依赖)

ACCOUNT = {"id": 1, "email": "9000019@example.edu.cn", "display_name": "主席",
           "role": "presidium", "student_id": "9000019", "active": 1,
           "dept_full": "", "dept_code": "", "position": "", "group_name": ""}


def node_exe() -> str:
    if len(sys.argv) > 1:
        return sys.argv[1]
    found = shutil.which("node")
    if found:
        return found
    raise SystemExit("找不到 node，可在命令行传入路径：check_inline_js.py <node>")


def main() -> int:
    ok = True
    for tab in ("leave", "volunteer", "work"):
        page = web_certs.review_page(ACCOUNT, tab).decode()
        scripts = re.findall(r"<script>(.*?)</script>", page, re.S)
        for i, js in enumerate(scripts):
            f = TMP / f"{tab}-{i}.js"
            f.write_text(js, encoding="utf-8")
            r = subprocess.run([node_exe(), "--check", str(f)],
                               capture_output=True, text=True)
            state = "OK" if r.returncode == 0 else "FAIL"
            print(f"{tab:10s} script{i} {state}")
            if r.returncode:
                ok = False
                print((r.stdout + r.stderr)[:2000])
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
