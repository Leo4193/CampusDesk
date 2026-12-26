"""本地测试入口：一条命令搞定「造数据 + 起服务 + 打开浏览器」。

用法（在仓库根目录）：
    python tools/local_test.py                 # http://127.0.0.1:8080，数据在 .local-data/
    python tools/local_test.py --fresh         # 先清空数据再来
    python tools/local_test.py --port 9000
    python tools/local_test.py --no-open       # 不自动开浏览器
    python tools/local_test.py --data D:\\tmp\\campusdesk-test

它做的事：
1. 把 DATA_DIR 指到本地测试目录（默认 .local-data，绝不碰 ./data 与线上 /opt/campusdesk）
2. 没有账号就自动造演示数据（4 个账号 + 1 轮清查 + 2 个志愿项目 + 1 个活动）
3. 打印地址与账号口令，然后启动服务；Ctrl+C 结束

验证码不会真的发邮件，都在 <数据目录>/dev_mail.log 里。
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys
import threading
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

DEV_APP_KEY = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"


def _free_port(start: int, tries: int = 20) -> int:
    """从 start 开始找第一个能 bind 的本地端口（8080 常被别的程序占用）。"""
    import socket

    for offset in range(tries):
        port = start + offset
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                sock.bind(("127.0.0.1", port))
            except OSError:
                continue
            return port
    return start


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=str(ROOT / ".local-data"),
                    help="本地测试数据目录（默认 .local-data）")
    ap.add_argument("--port", type=int, default=8080)
    ap.add_argument("--fresh", action="store_true", help="启动前清空数据目录")
    ap.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    ap.add_argument("--no-seed", action="store_true", help="不造演示数据")
    args = ap.parse_args()

    data = Path(args.data).expanduser().resolve()
    if str(data).startswith("/opt/campusdesk"):
        print("拒绝执行：这是生产目录", file=sys.stderr)
        return 2
    if args.fresh and data.exists():
        shutil.rmtree(data)
        print(f"[local] 已清空 {data}", flush=True)
    data.mkdir(parents=True, exist_ok=True)

    os.environ["DATA_DIR"] = str(data)
    os.environ.setdefault("MAIL_MODE", "dev")
    os.environ.setdefault("APP_KEY", DEV_APP_KEY)

    port = _free_port(args.port)
    if port != args.port:
        print(f"[local] 端口 {args.port} 被占用，改用 {port}", flush=True)
    os.environ["PORT"] = str(port)

    if not args.no_seed:
        from tools.seed_demo import seed
        seed(data)

    url = f"http://127.0.0.1:{port}/"
    print("\n" + "=" * 64)
    print(f"  本地测试入口：{url}")
    print(f"  数据目录：{data}")
    print(f"  验证码：{data / 'dev_mail.log'}")
    print("  账号：9000019@example.edu.cn / ChairPass123!   （超级管理员）")
    print("        9000002@example.edu.cn / HeadPass1234!   （管理员）")
    print("        9000001@example.edu.cn / MemberPass123!  （工作人员）")
    print("  停止：Ctrl+C")
    print("=" * 64 + "\n", flush=True)

    if not args.no_open:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    os.chdir(ROOT)
    from app.server import main as serve
    serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
