"""本地开发启动器：加载 .env.local → 启动 app.server。

用法：
    python tools/dev.py            # 读 .env.local
    python tools/dev.py --env .env.test

说明：
    - 已存在的同名环境变量优先（方便临时覆盖，如 PORT=9000 python tools/dev.py）
    - 相对路径（DATA_DIR / BASE_IMAGE / APP_FONT）以仓库根为基准
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_env(path: Path) -> None:
    if not path.exists():
        print(f"[dev] 未找到 {path.name}，使用进程环境变量与默认值", flush=True)
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())
    print(f"[dev] 已加载 {path.name}", flush=True)


def main() -> int:
    env_name = ".env.local"
    if "--env" in sys.argv:
        env_name = sys.argv[sys.argv.index("--env") + 1]

    load_env(ROOT / env_name)
    os.environ.setdefault("DATA_DIR", "./data")
    os.environ.setdefault("MAIL_MODE", "dev")
    os.chdir(ROOT)
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))

    print(f"[dev] DATA_DIR={os.environ['DATA_DIR']} "
          f"MAIL_MODE={os.environ['MAIL_MODE']} "
          f"PORT={os.environ.get('PORT', '8080')}", flush=True)

    from app.server import main as serve  # 延迟导入：先设好环境变量
    serve()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
