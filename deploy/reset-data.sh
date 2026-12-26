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
# 清空平台数据（账号 / 申请 / 证明 / 报销 / 附件），保留程序与备份
# 用法： sudo bash deploy/reset-data.sh --yes
#       sudo bash deploy/reset-data.sh            # 交互确认
set -euo pipefail

APP_DIR=/opt/campusdesk
DATA="$APP_DIR/data"

blue() { printf '\033[1;34m==> %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "请用 sudo 执行"

if [[ "${1:-}" != "--yes" ]]; then
  echo "这会删除：所有账号、请假单、证明、人事清查、报销与附件（不可撤销）。"
  read -r -p "确认请输入 RESET：" ans
  [[ "$ans" == "RESET" ]] || { echo "已取消"; exit 1; }
fi

blue "先备份当前数据"
if [[ -x "$APP_DIR/backup.sh" ]]; then
  sudo -u ubuntu "$APP_DIR/backup.sh" || echo "备份失败（继续，但请留意）"
fi

blue "停止服务"
systemctl stop campusdesk

blue "清空数据库与文件"
rm -f "$DATA/app.db" "$DATA/app.db-wal" "$DATA/app.db-shm"
install -d -o ubuntu -g ubuntu "$DATA/pdf" "$DATA/files"
find "$DATA/pdf" -mindepth 1 -delete 2>/dev/null || true
find "$DATA/files" -mindepth 1 -delete 2>/dev/null || true
chown -R ubuntu:ubuntu "$DATA"

blue "启动服务（会自动建空库并建表）"
systemctl start campusdesk
sleep 2
systemctl is-active --quiet campusdesk || { journalctl -u campusdesk -n 40 --no-pager; die "服务启动失败"; }
curl -fsS http://127.0.0.1/health >/dev/null && echo "服务正常"

blue "完成"
echo "数据已清空。接下来创建超级管理员账号："
echo "  cd $APP_DIR"
echo "  sudo -u ubuntu DATA_DIR=$DATA python3 -m app.admin_cli add <学号> --name '姓名' --email <学号>@example.edu.cn --role presidium"
