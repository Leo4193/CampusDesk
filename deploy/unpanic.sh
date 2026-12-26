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
# 解除冻结。
set -euo pipefail

APP_DIR=/opt/campusdesk
rm -f "$APP_DIR/data/PAUSED"
echo "已解除冻结，站点恢复访问。"
echo "管理员需要重新登录（旧会话在冻结时已作废）。"
