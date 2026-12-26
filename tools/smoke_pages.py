"""页面冒烟检查：起服务，抓首页与查询页，确认关键元素存在。"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import time
from http.client import HTTPConnection
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / ".tmp-smoke"
PORT = 18082


def main() -> int:
    shutil.rmtree(DATA, ignore_errors=True)
    DATA.mkdir(parents=True, exist_ok=True)
    env = dict(os.environ, DATA_DIR=str(DATA), PORT=str(PORT), MAIL_MODE="dev",
               PYTHONPATH=str(ROOT), PYTHONIOENCODING="utf-8")
    proc = subprocess.Popen([sys.executable, "-m", "app.server"], cwd=str(ROOT), env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(60):
            try:
                conn = HTTPConnection("127.0.0.1", PORT, timeout=2)
                conn.request("GET", "/health")
                if conn.getresponse().status == 200:
                    break
            except OSError:
                time.sleep(0.2)

        checks = [
            ("/", ["内部人员登录", "申请请假单", "志愿服务证明", "查询凭证"]),
            ("/apply", ["验证学校邮箱", "请假条目", "@example.edu.cn"]),
            ("/query", ["查询我的凭证", "发送验证码", "@example.edu.cn"]),
            ("/login", ["学校邮箱", "密码"]),
            ("/cert/volunteer/apply", ["志愿服务证明", "验证学校邮箱"]),
        ]
        ok = True
        for path, markers in checks:
            conn = HTTPConnection("127.0.0.1", PORT, timeout=10)
            conn.request("GET", path)
            resp = conn.getresponse()
            html = resp.read().decode("utf-8", "ignore")
            missing = [m for m in markers if m not in html]
            print(f"{path:8s} {resp.status} {len(html):6d}B  missing={missing}")
            ok = ok and resp.status == 200 and not missing
        return 0 if ok else 1
    finally:
        proc.terminate()
        proc.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
