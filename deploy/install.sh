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
# 在服务器上执行：sudo bash deploy/install.sh
set -euo pipefail

APP_DIR=/opt/campusdesk
ENV_FILE=/etc/campusdesk.env
SRC="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

blue() { printf '\033[1;34m==> %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "请用 sudo 执行"

blue "检查依赖"
command -v rsync >/dev/null 2>&1 || apt-get install -y rsync >/dev/null
for pkg in python3 python3-pil nginx sqlite3; do
  dpkg -s "$pkg" >/dev/null 2>&1 || die "缺少 $pkg，请先 apt install $pkg"
done
[[ -f "$SRC/assets/base.jpg" ]] || die "缺少 assets/base.jpg"

blue "安装 Python 依赖"
if ! python3 -c "import PIL, pypdf, openpyxl, pypinyin" >/dev/null 2>&1; then
  apt-get install -y python3-pip >/dev/null 2>&1 || true
  if command -v pip3 >/dev/null 2>&1; then
    pip3 install --break-system-packages -q -r "$SRC/requirements.txt" \
      || pip3 install -q -r "$SRC/requirements.txt" \
      || die "Python 依赖安装失败，请手动执行 pip3 install -r requirements.txt"
    echo "已安装：Pillow / pypdf / openpyxl / pypinyin"
  else
    die "缺少 pip3，请先 apt install python3-pip"
  fi
else
  echo "依赖已满足"
fi

blue "检查 Office 预览组件（LibreOffice）"
if command -v soffice >/dev/null 2>&1 || command -v libreoffice >/dev/null 2>&1; then
  echo "LibreOffice 已安装"
else
  apt-get update -qq >/dev/null 2>&1 || true
  DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    libreoffice-writer libreoffice-calc libreoffice-impress >/dev/null 2>&1 || true
  if command -v soffice >/dev/null 2>&1 || command -v libreoffice >/dev/null 2>&1; then
    echo "已安装 LibreOffice（Office 文档可在线预览）"
  else
    echo "警告：LibreOffice 安装失败，Office 文档预览将不可用（仍可下载）"
  fi
fi

blue "部署代码到 $APP_DIR"
install -d -o ubuntu -g ubuntu "$APP_DIR"
rsync -a --exclude '__pycache__' "$SRC/app" "$SRC/assets" "$APP_DIR/"
chown -R ubuntu:ubuntu "$APP_DIR"
install -d -o ubuntu -g ubuntu "$APP_DIR/data" "$APP_DIR/data/pdf" "$APP_DIR/data/files" "$APP_DIR/data/preview"

blue "准备环境变量 $ENV_FILE"
if [[ ! -f "$ENV_FILE" ]]; then
  KEY=$(python3 -c 'import secrets;print(secrets.token_hex(32))')
  cat >"$ENV_FILE" <<EOF
APP_KEY=$KEY
DATA_DIR=$APP_DIR/data
BASE_IMAGE=$APP_DIR/assets/base.jpg
PORT=8080
# dev=只写日志；smtp=SMTP（163/企业邮箱）；ses=腾讯云 SES API
MAIL_MODE=dev
SMTP_HOST=smtp.163.com
SMTP_PORT=465
SMTP_USER=
SMTP_PASS=
SMTP_FROM=
SMTP_FROM_NAME=校园学生事务中心
SES_FROM=
SES_TEMPLATE_ID=
SES_REGION=ap-guangzhou
TENCENT_SECRET_ID=
TENCENT_SECRET_KEY=
EOF
  chmod 600 "$ENV_FILE"
  echo "已生成新的 APP_KEY（凭证号密钥，务必备份，丢失后已发出的凭证号将无法校验）"
else
  echo "沿用已有的 $ENV_FILE"
fi

blue "配置字体"
# 正文字体优先宋体；方正小标宋只用于首页标题，不能当正文
FONT_FILE=$(ls "$APP_DIR/assets/fonts"/simsun*.ttc 2>/dev/null | head -n1)
if [[ -z "${FONT_FILE:-}" ]]; then
  FONT_FILE=$(find "$APP_DIR/assets/fonts" -maxdepth 1 -type f \
    \( -name '*.ttc' -o -name '*.ttf' -o -name '*.otf' \) ! -iname '*fzxbs*' \
    2>/dev/null | sort | head -n1)
fi
if [[ -n "$FONT_FILE" ]]; then
  if grep -q '^APP_FONT=' "$ENV_FILE"; then
    sed -i "s|^APP_FONT=.*|APP_FONT=$FONT_FILE|" "$ENV_FILE"
  else
    echo "APP_FONT=$FONT_FILE" >>"$ENV_FILE"
  fi
  echo "字体：$FONT_FILE"
else
  echo "未找到 assets/fonts 下的字体，将回落到系统思源宋体"
fi

blue "安装 systemd 服务"
install -m 644 "$SRC/deploy/campusdesk.service" /etc/systemd/system/campusdesk.service
systemctl daemon-reload
systemctl enable campusdesk >/dev/null
systemctl restart campusdesk

blue "配置 Nginx"
install -d -m 755 /var/www/acme
install -m 644 "$SRC/deploy/nginx-limits.conf" /etc/nginx/conf.d/campusdesk-limits.conf
# 已有证书就绝不覆盖站点配置（HTTPS 一旦被换成 HTTP-only，站点会直接不可用）。
# 注意：不能用「curl ip.sb 取公网 IP」来判断——那个接口不通时会误判成"没有证书"。
CUR_IP=$(hostname -I 2>/dev/null | awk '{print $1}')
if [[ -n "$CUR_IP" && -f "/etc/letsencrypt/live/$CUR_IP/fullchain.pem" ]]; then
  echo "检测到 $CUR_IP 的证书，保留现有 Nginx 配置（不覆盖）"
elif compgen -G "/etc/letsencrypt/live/*/fullchain.pem" >/dev/null; then
  echo "检测到其它域名的证书，保守起见保留现有 Nginx 配置（不覆盖）"
else
  install -m 644 "$SRC/deploy/nginx-campusdesk.conf" /etc/nginx/sites-available/campusdesk.conf
  ln -sf /etc/nginx/sites-available/campusdesk.conf /etc/nginx/sites-enabled/campusdesk.conf
  rm -f /etc/nginx/sites-enabled/default
fi
# 上传上限：老配置可能是 2m，会让报销附件上传失败
SITE_CONF=$(ls /etc/nginx/sites-enabled/ 2>/dev/null | head -n1)
if [[ -n "$SITE_CONF" ]]; then
  SITE_PATH="/etc/nginx/sites-enabled/$SITE_CONF"
  if grep -q 'client_max_body_size' "$SITE_PATH"; then
    if ! grep -q 'client_max_body_size 30m' "$SITE_PATH"; then
      sed -i 's/client_max_body_size[^;]*;/client_max_body_size 30m;/' "$SITE_PATH"
      echo "已把上传上限改为 30m（上传附件需要）"
    fi
  else
    sed -i '0,/server[[:space:]]*{/s//server {\n    client_max_body_size 30m;/' \
      "$SITE_PATH" || true
    echo "已在站点配置中补上 client_max_body_size 30m（上传附件需要）"
  fi
fi
# 附件预览（<iframe src="/files/...">）要求站点允许同源框。老配置里是
# X-Frame-Options DENY + CSP frame-ancestors 'none'，浏览器会直接拒绝加载，
# 预览框显示“拒绝了我们的连接请求”。这里就地改掉（幂等）；只改仓库模板对
# 已有站点无效，因为 install.sh 不会覆盖已存在的站点配置。
if [[ -n "${SITE_PATH:-}" && -f "$SITE_PATH" ]]; then
  if grep -q 'X-Frame-Options DENY' "$SITE_PATH" ||
     grep -q "frame-ancestors 'none'" "$SITE_PATH"; then
    sed -i "s/X-Frame-Options DENY/X-Frame-Options SAMEORIGIN/; \
s/frame-ancestors 'none'/frame-ancestors 'self'/" "$SITE_PATH"
    echo "已把 X-Frame-Options 改为 SAMEORIGIN（附件 PDF 预览需要）"
  fi
fi
nginx -t
systemctl reload nginx

blue "安装运维脚本"
install -d -o ubuntu -g ubuntu "$APP_DIR/deploy"
for f in panic.sh unpanic.sh enable-https.sh backup-check.sh reset-data.sh; do
  install -m 755 "$SRC/deploy/$f" "$APP_DIR/deploy/$f"
done

blue "安装每日备份"
install -d -o ubuntu -g ubuntu /opt/campusdesk/backups
install -m 755 "$SRC/deploy/backup.sh" /opt/campusdesk/backup.sh
cat >/etc/cron.d/campusdesk-backup <<'EOF'
# CDSK 每日备份。日志必须落在 ubuntu 可写的路径：
# 写 /var/log/... 会在重定向阶段就失败，导致 backup.sh 根本不执行（2026-10 踩过）。
17 3 * * * ubuntu /opt/campusdesk/backup.sh >>/opt/campusdesk/backups/backup.log 2>&1
EOF
chmod 644 /etc/cron.d/campusdesk-backup

sleep 1
blue "状态"
systemctl is-active --quiet campusdesk && echo "服务运行中" || { journalctl -u campusdesk -n 30 --no-pager; die "服务启动失败"; }
curl -fsS http://127.0.0.1/health && echo " ← Nginx 反代正常"

IP=$(curl -fsS --max-time 5 https://ip.sb 2>/dev/null \
     || curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null \
     || curl -fsS --max-time 5 https://ifconfig.me 2>/dev/null \
     || hostname -I | awk '{print $1}')

# 通知邮件里的链接地址
if ! grep -q '^PUBLIC_BASE_URL=' "$ENV_FILE"; then
  if [[ -f "/etc/letsencrypt/live/$IP/fullchain.pem" ]]; then
    echo "PUBLIC_BASE_URL=https://$IP" >>"$ENV_FILE"
  else
    echo "PUBLIC_BASE_URL=http://$IP" >>"$ENV_FILE"
  fi
  systemctl restart campusdesk
fi

echo
SCHEME=http
[[ -f "/etc/letsencrypt/live/$IP/fullchain.pem" ]] && SCHEME=https
echo "部署完成：${SCHEME}://${IP}/"
echo "内部人员登录：${SCHEME}://${IP}/login"
echo "证明审批（含请假单）：${SCHEME}://${IP}/review/certs"
echo "环境变量：$ENV_FILE"
echo "日志：journalctl -u campusdesk -f"

ADMIN_COUNT=$(cd "$APP_DIR" && DATA_DIR="$APP_DIR/data" /usr/bin/python3 - <<'PY'
import sqlite3, os
p = os.path.join(os.environ["DATA_DIR"], "app.db")
try:
    print(sqlite3.connect(p).execute("SELECT COUNT(*) FROM admin").fetchone()[0])
except Exception:
    print(0)
PY
)
if [[ "${ADMIN_COUNT:-0}" == "0" ]]; then
  echo
  echo "还没有管理员账号，先创建一个（会提示设置口令）："
  echo "  cd $APP_DIR && sudo -u ubuntu DATA_DIR=$APP_DIR/data python3 -m app.admin_cli add admin --name 你的名字 --email 你的邮箱@example.edu.cn"
fi
