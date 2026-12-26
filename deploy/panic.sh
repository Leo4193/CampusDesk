#!/usr/bin/env bash
# 兼容 Windows 下打包带来的 CRLF：先自愈再执行（服务器 bash 会因 \r 报 invalid option name）
if grep -q $'\r' "$0" 2>/dev/null; then
  sed -i 's/\r$//' "$0" 2>/dev/null || true
  if grep -q $'\r' "$0" 2>/dev/null; then
    tr -d '\r' <"$0" >"$0.tmp" && mv "$0.tmp" "$0"
  fi
  chmod +x "$0" 2>/dev/null || true
  exec bash "$0" "$@"
fi
# 一键冻结：停止全部访问并作废所有管理员会话。恢复用 unpanic.sh。
set -euo pipefail

APP_DIR=/opt/campusdesk
DB="$APP_DIR/data/app.db"

now=$(date '+%Y-%m-%d %H:%M:%S')
printf '%s\n' "$now" > "$APP_DIR/data/PAUSED"

if command -v sqlite3 >/dev/null 2>&1 && [[ -f "$DB" ]]; then
  sqlite3 "$DB" "INSERT INTO meta(key,value) VALUES('admin_epoch', strftime('%s','now'))
                 ON CONFLICT(key) DO UPDATE SET value=excluded.value;"
fi

echo "已冻结：$now"
echo "所有页面返回 503，管理员会话已失效。"
echo "恢复：sudo /opt/campusdesk/deploy/unpanic.sh"
