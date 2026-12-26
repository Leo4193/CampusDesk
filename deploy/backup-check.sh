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
# 备份可用性演练：把最近一份备份还原到临时库，校验完整性并统计行数。
set -euo pipefail

BK=/opt/campusdesk/backups
LATEST=$(ls -t "$BK"/app-*.db.gz 2>/dev/null | head -n1 || true)
[[ -n "$LATEST" ]] || { echo "没有找到备份文件"; exit 1; }

TMP=$(mktemp /tmp/campusdesk-restore-XXXXXX.db)
trap 'rm -f "$TMP"' EXIT

gunzip -c "$LATEST" > "$TMP"
echo "备份文件：$LATEST"
echo -n "完整性："
sqlite3 "$TMP" "PRAGMA integrity_check;"
echo -n "申请表："
sqlite3 "$TMP" "SELECT COUNT(*) FROM application;"
echo -n "条目表："
sqlite3 "$TMP" "SELECT COUNT(*) FROM item;"
echo -n "最早提交："
sqlite3 "$TMP" "SELECT MIN(submitted_at) FROM application;"
echo "还原演练通过（临时库已清理）"
