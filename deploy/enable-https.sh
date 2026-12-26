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
# 给服务器 IP 申请 Let's Encrypt 证书并切换到 HTTPS。
#
# 用法：sudo bash deploy/enable-https.sh you@example.edu.cn
#
# 前置：80 端口已放通（证书续期也依赖它），域名无需备案。
set -euo pipefail

IP="${IP:-$(curl -fsS --max-time 5 https://ip.sb || hostname -I | awk '{print $1}')}"
EMAIL="${1:-}"

blue() { printf '\033[1;34m==> %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31mERROR: %s\033[0m\n' "$*" >&2; exit 1; }

[[ $EUID -eq 0 ]] || die "请用 sudo 执行"
[[ -n "$EMAIL" ]] || die "请提供邮箱：sudo bash deploy/enable-https.sh you@example.edu.cn"

blue "目标 IP：$IP"

blue "安装 certbot（需要 5.4+ 才支持 IP 证书）"

certbot_version_ok() {
  command -v certbot >/dev/null 2>&1 || return 1
  local v major minor
  v=$(certbot --version 2>/dev/null | awk '{print $2}')
  [[ -n "$v" ]] || return 1
  major=${v%%.*}
  minor=$(echo "$v" | cut -d. -f2)
  [[ "$major" -gt 5 ]] || { [[ "$major" -eq 5 ]] && [[ "$minor" -ge 4 ]]; }
}

if ! certbot_version_ok; then
  # 1) 优先用 snap（版本最新）
  if command -v snap >/dev/null 2>&1; then
    echo "尝试通过 snap 安装，可能需要等正在进行的 snap 操作结束……"
    for i in $(seq 1 18); do
      out=$(snap install --classic certbot 2>&1) && { echo "$out"; break; }
      echo "$out"
      if echo "$out" | grep -q "already installed"; then break; fi
      if echo "$out" | grep -qi "change in progress"; then
        echo "  等待进行中的 snap 任务结束（$i/18）……"
        sleep 10
        continue
      fi
      break
    done
    command -v certbot >/dev/null 2>&1 || ln -sf /snap/bin/certbot /usr/bin/certbot 2>/dev/null || true
  fi

  # 2) snap 不可用时，用 Python 虚拟环境装最新版
  if ! certbot_version_ok; then
    echo "snap 方式不可用，改用 pip 安装到 /opt/certbot-venv"
    apt-get update -qq
    apt-get install -y -qq python3-venv >/dev/null
    python3 -m venv /opt/certbot-venv
    /opt/certbot-venv/bin/pip install -q --upgrade pip
    /opt/certbot-venv/bin/pip install -q "certbot>=5.4"
    ln -sf /opt/certbot-venv/bin/certbot /usr/local/bin/certbot
  fi
fi

certbot_version_ok || die "certbot 仍未就绪，请先执行：sudo snap changes 查看卡住的任务，或 sudo apt install python3-venv 后重跑"
certbot --version

blue "准备验证目录"
install -d -m 755 /var/www/acme

blue "申请证书（6 天有效期，自动续期）"
if [[ ! -d "/etc/letsencrypt/live/$IP" ]]; then
  certbot certonly --webroot -w /var/www/acme \
    --ip-address "$IP" \
    --preferred-profile shortlived \
    --agree-tos --non-interactive -m "$EMAIL" \
    --deploy-hook "systemctl reload nginx"
else
  echo "证书已存在，跳过申请"
fi

[[ -f "/etc/letsencrypt/live/$IP/fullchain.pem" ]] || die "证书申请失败，请检查 80 端口和 certbot 日志"

blue "写入 HTTPS 配置"
cat >/etc/nginx/sites-available/campusdesk.conf <<NGINX
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    server_name _;

    location ^~ /.well-known/acme-challenge/ {
        root /var/www/acme;
        default_type text/plain;
    }
    location / {
        return 301 https://\$host\$request_uri;
    }
}

server {
    listen 443 ssl http2 default_server;
    listen [::]:443 ssl http2 default_server;
    server_name _;

    ssl_certificate     /etc/letsencrypt/live/$IP/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/$IP/privkey.pem;
    ssl_protocols TLSv1.2 TLSv1.3;
    ssl_prefer_server_ciphers off;
    ssl_session_cache shared:SSL:10m;
    ssl_session_timeout 1d;

    add_header Strict-Transport-Security "max-age=31536000" always;
    # X-Frame-Options 必须是 SAMEORIGIN、CSP 必须是 frame-ancestors 'self'：
    # 报销附件预览用 <iframe src="/files/..."> 内嵌本站 PDF，DENY / 'none' 会让
    # 预览框显示“拒绝了我们的连接请求”。SAMEORIGIN 同样挡住外站点击劫持。
    add_header X-Content-Type-Options nosniff always;
    add_header X-Frame-Options SAMEORIGIN always;
    add_header Referrer-Policy same-origin always;
    add_header Content-Security-Policy "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; script-src 'self' 'unsafe-inline'; form-action 'self'; frame-ancestors 'self'" always;

    client_max_body_size 30m;
    server_tokens off;
    gzip on;
    gzip_types text/css application/javascript application/json;
    gzip_min_length 1024;

    location = /health {
        proxy_pass http://127.0.0.1:8080/health;
        access_log off;
    }
    location /api/ {
        limit_req zone=campusdesk_api burst=12 nodelay;
        limit_conn campusdesk_conn 20;
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_read_timeout 60s;
    }
    location / {
        proxy_pass http://127.0.0.1:8080;
        proxy_http_version 1.1;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto https;
        proxy_read_timeout 60s;
        proxy_connect_timeout 5s;
    }
}
NGINX

nginx -t
systemctl reload nginx

blue "检查证书续期"
if [[ -x /opt/certbot-venv/bin/certbot ]]; then
  cat >/etc/systemd/system/campusdesk-certbot-renew.service <<'EOF'
[Unit]
Description=Renew CDSK IP certificate
[Service]
Type=oneshot
ExecStart=/opt/certbot-venv/bin/certbot renew --quiet --deploy-hook "systemctl reload nginx"
EOF
  cat >/etc/systemd/system/campusdesk-certbot-renew.timer <<'EOF'
[Unit]
Description=Daily renewal for CDSK IP certificate
[Timer]
OnCalendar=*-*-* 03:20:00
RandomizedDelaySec=1800
[Install]
WantedBy=timers.target
EOF
  systemctl daemon-reload
  systemctl enable --now campusdesk-certbot-renew.timer
  echo "已安装续期定时器 campusdesk-certbot-renew.timer（每天 03:20 左右）"
fi
systemctl list-timers 2>/dev/null | grep -i -E "certbot" || echo "提示：未发现 certbot 定时器，请手动确认续期"

echo
echo "完成：https://$IP/"
echo "证书路径：/etc/letsencrypt/live/$IP/"
echo "浏览器首次访问请确认证书域名是 $IP（Let's Encrypt 签发）"
