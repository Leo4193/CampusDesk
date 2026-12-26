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
# 每日备份：SQLite 一致性备份 + PDF 目录 + 报销附件，保留 30 天
set -euo pipefail

APP_DIR=/opt/campusdesk
BK=$APP_DIR/backups
mkdir -p "$BK"
DAY=$(date +%Y%m%d)

sqlite3 "$APP_DIR/data/app.db" ".backup '$BK/app-$DAY.db'"
gzip -f "$BK/app-$DAY.db"

tar -czf "$BK/pdf-$DAY.tar.gz" -C "$APP_DIR/data" pdf 2>/dev/null || true

# v2：报销附件（订单截图/支付记录/发票/策划案）同样必须备份
if [[ -d "$APP_DIR/data/files" ]]; then
  tar -czf "$BK/files-$DAY.tar.gz" -C "$APP_DIR/data" files 2>/dev/null || true
fi

find "$BK" -type f -mtime +30 -delete
echo "$(date '+%F %T') backup ok"
