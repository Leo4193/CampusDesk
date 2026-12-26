"""v2：账号登录、个人信息、登录后首页。

接入方式：`server.py` 在 do_GET/do_POST 里调用 `handle(self, path, method)`，
本模块返回 True 表示已处理。这样 v1 的请假单流程完全不用动。

约定：
- 会话 Cookie `acc`：签名 JSON `{u: 账号 id, exp: 时间戳}`，30 分钟滑动
- 中间态 Cookie：`lgn`（已过口令、待验证码）、`lgn2`（待设置新口令）
- 所有写操作都落 audit_log
"""

from __future__ import annotations

import hashlib
import hmac
import html as html_mod
import json
import secrets
import time
from datetime import datetime
from urllib.parse import parse_qs, urlparse

from . import accounts, config, mailer
from .accounts import role_of

# ---------------------------------------------------------------- 由 server 注入

_db = _signer = _page = _rate_ok = None
_key = b""


def init(*, db, signer, key: bytes, page, rate_ok) -> None:
    global _db, _signer, _key, _page, _rate_ok
    _db, _signer, _key, _page, _rate_ok = db, signer, key, page, rate_ok


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _esc(s) -> str:
    return html_mod.escape(str(s if s is not None else ""))


def _mask_email(email: str) -> str:
    name, _, domain = (email or "").partition("@")
    if len(name) <= 3:
        return name + "***@" + domain
    return f"{name[:3]}****{name[-1:]}@{domain}"


# ---------------------------------------------------------------- 请求解析

def _body(h) -> dict:
    """同时接受 application/json 与 form-urlencoded。"""
    ctype = (h.headers.get("Content-Type") or "").lower()
    if "json" in ctype:
        return h.body_json()
    return h.body_form()


def _cookie(h, name: str) -> str:
    return h.cookies().get(name, "")


def _cookie_header(name: str, value: str, max_age: int, secure: bool, strict=True) -> str:
    same = "Strict" if strict else "Lax"
    s = f"{name}={value}; Path=/; HttpOnly; SameSite={same}; Max-Age={max_age}"
    return s + ("; Secure" if secure else "")


def _secure(h) -> bool:
    return h.headers.get("X-Forwarded-Proto") == "https"


def _clear(name: str) -> str:
    return f"{name}=; Path=/; HttpOnly; Max-Age=0"


# ---------------------------------------------------------------- 验证码

def _email_hmac(email: str) -> str:
    return hmac.new(_key, accounts.normalize_email(email).encode(), hashlib.sha256).hexdigest()


def _send_code(email: str, purpose: str, ip: str) -> None:
    code = f"{secrets.randbelow(1_000_000):06d}"
    eh = _email_hmac(email)
    ch = hmac.new(_key, f"{eh}:{code}".encode(), hashlib.sha256).hexdigest()
    with _db.tx() as conn:
        conn.execute(
            "INSERT INTO verify_code(email_hmac, code_hmac, purpose, expires_at,"
            " created_at, ip) VALUES(?,?,?,?,?,?)",
            (eh, ch, purpose, time.time() + 600, _now(), ip))
    mailer.send_code(email, code, purpose=purpose)


def _check_code(email: str, code: str, purpose: str) -> str:
    """返回错误说明，空串表示通过。"""
    eh = _email_hmac(email)
    ch = hmac.new(_key, f"{eh}:{code}".encode(), hashlib.sha256).hexdigest()
    with _db.tx() as conn:
        row = conn.execute(
            "SELECT * FROM verify_code WHERE email_hmac=? AND purpose=? AND used=0"
            " ORDER BY id DESC LIMIT 1", (eh, purpose)).fetchone()
        if not row:
            return "请先获取验证码"
        if float(row["expires_at"]) < time.time():
            return "验证码已过期，请重新获取"
        if row["attempts"] >= 5:
            return "尝试次数过多，请重新获取验证码"
        if not hmac.compare_digest(row["code_hmac"], ch):
            conn.execute("UPDATE verify_code SET attempts=attempts+1 WHERE id=?", (row["id"],))
            return "验证码不正确"
        conn.execute("UPDATE verify_code SET used=1 WHERE id=?", (row["id"],))
    return ""


# ---------------------------------------------------------------- 会话

SESSION_SECONDS = 30 * 60


def _epoch() -> str:
    """全站会话版本号：deploy/panic.sh 会把它改成当前时间戳，
    于是冻结前签发的会话全部失效（解冻后需要重新登录）。"""
    with _db.connect() as conn:
        row = conn.execute("SELECT value FROM meta WHERE key='admin_epoch'").fetchone()
    return str(row["value"]) if row and row["value"] is not None else "0"


def _issue_session(h, account_id: int) -> dict:
    token = _signer.dumps({"u": account_id, "e": _epoch(),
                           "exp": time.time() + SESSION_SECONDS})
    return {"Set-Cookie": _cookie_header("acc", token, SESSION_SECONDS, _secure(h))}


def current_account(h):
    data = _signer.loads(_cookie(h, "acc"))
    if not data:
        return None
    try:
        aid = int(data["u"])
    except (KeyError, TypeError, ValueError):
        return None
    if str(data.get("e", "")) != _epoch():
        return None
    with _db.connect() as conn:
        row = accounts.find_by_id(conn, aid)
    if not row or not row["active"]:
        return None
    return row


def _session_headers(h, account) -> dict:
    """会话剩余不足 25 分钟时续期。"""
    data = _signer.loads(_cookie(h, "acc"))
    if data and int(data.get("exp", 0)) - time.time() > 25 * 60:
        return {}
    return _issue_session(h, account["id"])


# ---------------------------------------------------------------- 视图

_CSS_EXTRA = """
<style>
.auth{max-width:580px;margin:36px auto}
.tabs{display:flex;gap:8px;margin-bottom:18px}
.tabs a{padding:8px 16px;border-radius:999px;background:#f5f5f7;text-decoration:none;
font-size:13.5px;color:#3a3a3c}
.tabs a.on{background:var(--text);color:#fff}
.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:14px}
@media(max-width:680px){.grid{grid-template-columns:1fr}}
.tile{display:block;background:var(--card);border-radius:14px;padding:20px;
text-decoration:none;box-shadow:0 1px 2px rgba(0,0,0,.04),0 8px 24px rgba(0,0,0,.03)}
.tile:hover{transform:translateY(-1px)}
.tile .t{font-size:16px;font-weight:600;margin-bottom:6px}
.tile .d{font-size:13px;color:var(--muted);line-height:1.6}
.tile.off{opacity:.45;pointer-events:none}
.kv{display:grid;grid-template-columns:130px 1fr;gap:10px 14px;font-size:14px}
.kv dt{color:var(--muted)}
.kv dd{margin:0}
.tagline{font-size:12.5px;color:var(--muted);margin-top:6px}
</style>
"""


_APP_CSS = """<style>.app{display:grid;grid-template-columns:minmax(0,1fr);
min-height:calc(100vh - 64px);position:relative;z-index:1;
transition:grid-template-columns .18s var(--ease)}
.app.side-open{grid-template-columns:236px minmax(0,1fr)}
@media(max-width:900px){.app{grid-template-columns:1fr}
.app.side-open{grid-template-columns:1fr}}
.side{position:sticky;top:64px;align-self:start;height:calc(100vh - 64px);overflow:hidden;
padding:16px 14px 22px;background:rgba(255,255,255,.52);
backdrop-filter:blur(22px) saturate(150%);-webkit-backdrop-filter:blur(22px) saturate(150%);
border-right:1px solid var(--line);display:flex;flex-direction:column;gap:1px}
.side-toggle{display:inline-flex;align-items:center;gap:6px;padding:7px 13px;
border-radius:10px;background:#fff;border:1px solid var(--line);box-shadow:var(--shadow-1);
color:var(--text-2);font:inherit;font-size:13px;font-weight:600;cursor:pointer;
transition:background .15s var(--ease),border-color .15s var(--ease)}
.side-toggle:hover{background:#f7f8fa;border-color:rgba(18,18,22,.16);color:var(--text)}
.side-toggle svg{width:16px;height:16px}
.app:not(.side-open) .side{display:none}
@media(max-width:900px){.app.side-open .side{display:none}}
.side-scroll > a:first-child{font-weight:600}
.side a{position:relative;display:block;padding:8px 12px;border-radius:9px;color:var(--text-2);
text-decoration:none;font-size:13.5px;
transition:background .15s var(--ease),color .15s var(--ease)}
.side a:hover{background:rgba(18,18,22,.05);color:var(--text)}
.side a.on,.side .sub.on{background:var(--accent-tint);color:var(--accent-ink);font-weight:600;
box-shadow:inset 0 0 0 1px rgba(143,42,56,.13)}
.side .cap{font-size:11.5px;color:var(--muted-2);padding:16px 12px 6px;letter-spacing:.07em;
font-weight:500}
.side .sub{padding-left:22px;font-size:13px;color:var(--text-2)}
.side .grow{flex:1 1 auto;min-height:6px}
.side-scroll{flex:1 1 auto;min-height:0;overflow-y:auto;overflow-x:hidden;
display:flex;flex-direction:column;gap:1px;padding-right:2px;scrollbar-width:thin}
.side-scroll::-webkit-scrollbar{width:6px}
.side-scroll::-webkit-scrollbar-thumb{background:rgba(18,18,22,.16);border-radius:3px}
.side-btn{display:block;flex:0 0 auto;margin-top:10px;margin-bottom:0;padding:11px 14px;
border-radius:12px;background:#fff;border:1px solid var(--line);color:var(--text) !important;
font-weight:600;text-align:left;font-size:13px;text-decoration:none;box-shadow:var(--shadow-1);
transition:background .15s var(--ease),border-color .15s var(--ease)}
.side-btn:hover{background:#f7f8fa;border-color:rgba(18,18,22,.16)}
.side-btn.on{background:var(--accent-tint);border-color:rgba(139,30,45,.18);
color:var(--accent-ink) !important}
.side-btn-sub{display:block;font-size:11px;font-weight:400;margin-top:2px;color:var(--muted)}
.main{padding:12px 34px 80px;min-width:0}
.topbar{display:flex;justify-content:space-between;align-items:center;gap:12px;
padding:2px 0 10px;min-height:44px}
.topbar-left{display:flex;align-items:center;gap:10px;min-width:0}
.logout{background:#fff;color:var(--text-2);border-radius:999px;padding:7px 16px;
text-decoration:none;font-size:13px;font-weight:600;border:1px solid var(--line);
box-shadow:var(--shadow-1);transition:background .15s var(--ease),color .15s var(--ease)}
.logout:hover{background:#f6f6f8;color:var(--text)}
.hello{font-size:28px;font-weight:600;letter-spacing:-.022em;margin:8px 0 10px}
.hello small{font-size:14px;color:var(--muted-2);font-weight:400;margin-left:6px;
letter-spacing:0;font-variant-numeric:tabular-nums}
.meta{font-size:13.5px;color:var(--muted);line-height:1.9}
.grp{display:grid;grid-template-columns:120px 1fr;gap:16px;align-items:center;
padding:16px 0;border-top:1px solid var(--line-2)}
@media(max-width:700px){.grp{grid-template-columns:1fr;gap:8px}}
.grp .label{font-size:12.5px;color:var(--muted-2);letter-spacing:.04em}
.grp .links{display:flex;flex-wrap:wrap;gap:10px}
.grp .links a{padding:9px 16px;border-radius:11px;background:#fff;
border:1px solid var(--line);text-decoration:none;color:var(--text);font-size:13.5px;
font-weight:500;box-shadow:var(--shadow-1);
transition:transform .15s var(--ease),background .15s var(--ease),border-color .15s var(--ease)}
.grp .links a:hover{background:#fff;border-color:rgba(26,26,31,.13);transform:translateY(-1px);
box-shadow:0 4px 14px rgba(24,24,28,.05)}
.grp .links a.red{background:#fff;color:var(--accent-ink);font-weight:600;
border-color:rgba(143,42,56,.18);box-shadow:0 1px 2px rgba(143,42,56,.04)}
.grp .links a.ghost{color:var(--muted);background:transparent;box-shadow:none;
border-color:transparent}</style>
"""

# 兼容旧代码：部分页面仍引用 _CSS_EXTRA 里的 .auth / .tile 等类
_CSS_EXTRA = _APP_CSS + """
<style>
.auth{max-width:580px;margin:56px auto;position:relative}
.auth::before{content:"";position:absolute;inset:-52px -44px;border-radius:44px;z-index:-1;
background:radial-gradient(62% 60% at 50% 42%,rgba(143,42,56,.06),rgba(143,42,56,0) 72%)}
.auth .card{padding:32px 32px 28px;border-radius:18px;
box-shadow:0 2px 6px rgba(24,24,28,.03),0 26px 64px rgba(24,24,28,.06)}
.auth .card h2{font-size:22px;font-weight:600;letter-spacing:-.02em;margin:0 0 20px}
.auth .card h2::after{content:"";display:block;width:30px;height:3px;border-radius:2px;
background:var(--accent);margin-top:12px}
.auth input{background:#fff;border-color:var(--line)}
.auth button,.auth .btnlink{min-height:44px}
.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:16px}
@media(max-width:680px){.grid{grid-template-columns:1fr}}
.tile{display:block;background:#fff;border-radius:14px;padding:20px;
text-decoration:none;box-shadow:var(--shadow-1);border:1px solid var(--line);
transition:transform .15s var(--ease),box-shadow .15s var(--ease),border-color .15s var(--ease)}
.tile:hover{transform:translateY(-2px);border-color:rgba(26,26,31,.12);
box-shadow:0 6px 20px rgba(24,24,28,.05)}
.tile .t{font-size:16px;font-weight:600;margin-bottom:6px;letter-spacing:-.01em}
.tile .d{font-size:13px;color:var(--muted);line-height:1.6}
.tile.off{opacity:.45;pointer-events:none}
.kv{display:grid;grid-template-columns:132px 1fr;gap:11px 16px;font-size:14px}
.kv dt{color:var(--muted)}
.kv dd{margin:0;color:var(--text)}
</style>
"""

# 侧边栏一级/二级结构与主页的六个模块保持一致
NAV_GROUPS = [
    ("证明", [("申请请假单", "/apply", "cert-apply"),
              ("申请工作证明", "/cert/work/apply", "cert-work"),
              ("查看我的凭证", "/my", "my"),
              ("证明审批", "/review/certs", "review-certs")]),
    ("报销", [("活动报销", "/expenses", "expenses")]),
    ("例会", []),                    # 具体入口按权限在下面补
    ("云盘", []),                    # 部门云盘 + 工作日历，按权限补
    ("人事管理", []),
    ("志愿服务", [("开具志愿服务证明", "/cert/volunteer/apply", "cert-vol")]),
]


def _nav_for(account) -> list[tuple[str, list[tuple[str, str, str]]]]:
    """侧边栏结构：与主页六个模块、以及各自二级入口的顺序完全一致。"""
    links = _module_links(account)
    active_key = {
        "/apply": "cert-apply", "/cert/work/apply": "cert-work",
        "/cert/volunteer/apply": "cert-vol", "/my": "my",
        "/review/certs?type=leave": "review-certs",
        "/expenses": "expenses", "/review/minutes": "minutes-review",
        "/minutes": "minutes", "/drive": "drive",
        "/drive/calendar": "calendar", "/census/admin": "census-admin",
        "/census": "census", "/census/people": "census-people",
        "/review/projects": "projects", "/volunteer-stats": "vol-stats",
        "/review/profiles": "review-profiles",
    }
    out = []
    for key, title, _color, _path in MODULES:
        items = links.get(key) or []
        if not items:
            continue
        out.append((title, [(text, href, active_key.get(href, key))
                            for text, href, _cls in items]))
    return out


def _sidebar(account, active: str = "") -> str:
    parts = [f"<a href='/home'{' class=on' if active == 'home' else ''}>首页</a>"]
    for title, links in _nav_for(account):
        parts.append(f"<div class='cap'>{title}</div>")
        for label, href, key in links:
            cls = " class='sub on'" if active == key else " class='sub'"
            parts.append(f"<a href='{href}'{cls}>{label}</a>")

    cls = " side-btn on" if active == "profile" else " side-btn"
    sub = ("" if accounts.role_of(account) == config.ROLE_ROOT
           else "<span class='side-btn-sub'>（修改密码）</span>")
    button = f"<a href='/profile' class='{cls}'>编辑个人信息{sub}</a>"
    return "<div class='side-scroll'>" + "".join(parts) + "</div>" + button


def _shell(title: str, body: str, account=None, active: str = "",
           top_left: str = "") -> bytes:
    if not account:
        raw = _page(title, body)
        return raw.replace(b"</head>", _CSS_EXTRA.encode() + b"</head>", 1)
    # 首页默认收起侧栏，其他页面默认展开
    default_open = "false" if active == "home" else "true"
    shell_cls = "app" if default_open == "false" else "app side-open"
    html = f"""
<div class="{shell_cls}" id="appShell" data-default-open="{default_open}">
  <nav class="side">{_sidebar(account, active)}</nav>
  <main class="main">
    <div class="topbar"><span class="topbar-left">
      <button type="button" class="side-toggle" id="sideToggle" onclick="toggleSide()"
        aria-controls="appShell" aria-expanded="{default_open}">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"
          stroke-linecap="round"><path d="M4 7h16M4 12h16M4 17h16"/></svg>
        菜单
      </button>{top_left}</span>
      <a class="logout" href="/logout">退出</a></div>
    {body}
  </main>
</div>
<script>
function toggleSide(force) {{
  const shell = document.getElementById('appShell');
  const btn = document.getElementById('sideToggle');
  if (!shell) return;
  const open = (force === undefined) ? !shell.classList.contains('side-open') : !!force;
  shell.classList.toggle('side-open', open);
  if (btn) btn.setAttribute('aria-expanded', open ? 'true' : 'false');
}}
(function () {{
  // 默认展开状态由服务端决定（首页收起、其他页展开）；
  // 同一次浏览里的手动折叠/展开只影响当前页，不跨页记忆。
  const shell = document.getElementById('appShell');
  const btn = document.getElementById('sideToggle');
  if (shell && btn) {{
    btn.setAttribute('aria-expanded',
      shell.classList.contains('side-open') ? 'true' : 'false');
  }}
  document.querySelectorAll('.side a').forEach(function (a) {{
    a.addEventListener('click', function () {{
      if (window.innerWidth > 900) toggleSide(false);
    }});
  }});
}})();
</script>"""
    raw = _page(title, html, wrap=False)
    return raw.replace(b"</head>", _CSS_EXTRA.encode() + b"</head>", 1)


def login_page(err: str = "") -> bytes:
    err_html = f"<div class='warn flash' data-kind='error' style='margin-bottom:14px'>{_esc(err)}</div>" if err else ""
    return _shell("登录", f"""
<div class="auth">
  <div class="card">
    <h2>登录</h2>
    {err_html}
    <form method="post" action="/api/login">
      <label>学校邮箱</label>
      <input name="email" type="text" placeholder="9000021@example.edu.cn"
             autocomplete="username" required>
      <label>密码</label>
      <input name="password" type="password" autocomplete="current-password" required>
      <div style="margin-top:16px;display:flex;justify-content:space-between;
        align-items:center">
        <button type="submit">登录</button>
        <a href="/register" style="text-decoration:none;font-size:13.5px">注册 →</a>
      </div>
    </form>
    <div class="hint">首次登录需要邮箱验证码并设置密码；密码每 60 天需要更换一次。</div>
    <div class="hint"><a href="/">← 返回首页</a></div>
  </div>
</div>""")


def code_page(email: str, err: str = "") -> bytes:
    err_html = f"<div class='warn flash' data-kind='error' style='margin-bottom:14px'>{_esc(err)}</div>" if err else ""
    return _shell("邮箱验证码", f"""
<div class="auth">
  <div class="card">
    <h2>输入邮箱验证码</h2>
    <div class="hint">验证码已发送到 {_esc(_mask_email(email))}，10 分钟内有效。</div>
    {err_html}
    <form method="post" action="/api/login/code">
      <label>6 位验证码</label>
      <input name="code" inputmode="numeric" maxlength="6" autofocus required>
      <div style="margin-top:16px"><button type="submit">验证</button></div>
    </form>
    <form method="post" action="/api/login/resend" style="margin-top:10px">
      <button class="ghost" type="submit">重新发送</button>
    </form>
  </div>
</div>""")


def password_page(err: str = "") -> bytes:
    err_html = f"<div class='warn flash' data-kind='error' style='margin-bottom:14px'>{_esc(err)}</div>" if err else ""
    rule = (f"至少 {config.PASSWORD_MIN_LEN} 位，且大写字母、小写字母、数字、"
            f"特殊符号中至少包含 {config.PASSWORD_MIN_CLASSES} 类")
    return _shell("设置密码", f"""
<div class="auth">
  <div class="card">
    <h2>设置新密码</h2>
    <div class="hint">{_esc(rule)}</div>
    {err_html}
    <form method="post" action="/api/login/password">
      <label>新密码</label>
      <input name="password" type="password" autocomplete="new-password" required>
      <label>确认新密码</label>
      <input name="confirm" type="password" autocomplete="new-password" required>
      <div style="margin-top:16px"><button type="submit">保存并登录</button></div>
    </form>
  </div>
</div>""")


def _tile(href: str, title: str, desc: str, enabled: bool = True) -> str:
    cls = "tile" if enabled else "tile off"
    hint = "" if enabled else "（即将开放）"
    return (f"<a class='{cls}' href='{href}'><div class='t'>{_esc(title)}{hint}</div>"
            f"<div class='d'>{_esc(desc)}</div></a>")


def _recent_records(account, limit: int = 6) -> list[dict]:
    """登录用户的最近记录：两类证明 + 请假单。"""
    out = []
    eh = hmac.new(_key, (account["email"] or "").encode(), hashlib.sha256).hexdigest()
    with _db.connect() as conn:
        certs = conn.execute(
            "SELECT * FROM certificate WHERE applicant_id=? ORDER BY id DESC LIMIT ?",
            (account["id"], limit)).fetchall()
        apps = conn.execute(
            "SELECT * FROM application WHERE email_hmac=? ORDER BY id DESC LIMIT ?",
            (eh, limit)).fetchall()
    cert_status = {"submitted": "待审批", "approved": "已通过", "rejected": "已驳回"}
    app_status = {"submitted": "待审批", "approved": "已通过", "partial": "部分通过",
                  "rejected": "已驳回", "voided": "已作废"}
    for r in certs:
        out.append({
            "kind": config.CERT_LABEL.get(r["kind"], r["kind"]),
            "no": r["serial_no"] or r["voucher"],
            "status": cert_status.get(r["status"], r["status"]),
            "at": r["submitted_at"],
            "href": f"/cert/pdf/{r['voucher']}" if r["status"] == "approved" else "",
        })
    for r in apps:
        out.append({
            "kind": "事假证明",
            "no": r["voucher"],
            "status": app_status.get(r["status"], r["status"]),
            "at": r["submitted_at"],
            "href": (f"/my/leave/{r['id']}/pdf"
                     if r["status"] in ("approved", "partial") else ""),
        })
    out.sort(key=lambda x: x["at"] or "", reverse=True)
    return out[:limit]


ROLE_TEXT = {
    config.ROLE_MEMBER: "工作人员",
    config.ROLE_HEAD: "管理员",
    config.ROLE_PRESIDIUM: "超级管理员",
    config.ROLE_ROOT: "超级管理员",
}


MODULES = [
    ("cert", "证明", "#8f2a38", "M12 3 4 6v5.2c0 4.4 3.1 8.2 8 9.8 4.9-1.6 8-5.4 8-9.8V6l-8-3Z"),
    ("expense", "报销", "#2f6f8f", "M4 6h16v12H4V6Zm0 4h16M8 15h4"),
    ("minutes", "例会", "#4a6b3a", "M5 4h14v16H5V4Zm4 4h6M9 12h6M9 16h4"),
    ("drive", "云盘", "#b0762a", "M6 18h12a3 3 0 0 0 .5-5.96A5 5 0 0 0 9 9.5 3.5 3.5 0 0 0 6 18Z"),
    ("census", "人事管理", "#6b4a8f", "M12 11a4 4 0 1 0 0-8 4 4 0 0 0 0 8Zm-8 9a8 8 0 0 1 16 0"),
    ("volunteer", "志愿服务", "#2f7d55", "M12 20s-7-4.3-7-9a4 4 0 0 1 7-2.6A4 4 0 0 1 19 11c0 4.7-7 9-7 9Z"),
]


def _module_links(account) -> dict[str, list[tuple[str, str, str]]]:
    """六个一级模块 → 各自的二级入口。"""
    from . import census as census_mod
    from . import minutes as minutes_mod

    role = role_of(account)
    round_no = census_mod.current_round(_db)
    needs = census_mod.needs_census(account, round_no)

    # 顺序固定为：申请请假单 → 申请工作证明 → 查看我的凭证 → 证明审批
    cert = [("申请请假单", "/apply", "red"),
            ("申请工作证明", "/cert/work/apply", "red"),
            ("查看我的凭证", "/my", "")]
    if accounts.has_permission(account, "cert.approve"):
        cert.append(("证明审批", "/review/certs?type=leave", ""))
    if accounts.has_permission(account, "profile.sensitive.review"):
        n = accounts.pending_profile_count(_db, account)
        if n:
            cert.append((f"个人信息变更（{n}）", "/review/profiles", ""))

    expense = [("活动报销", "/expenses", "red")]

    minutes = []
    if accounts.has_permission(account, "minutes.publish"):
        minutes.append(("例会纪要（发布 / 汇总）", "/review/minutes", "red"))
    elif accounts.has_permission(account, "minutes.upload"):
        open_n = len(minutes_mod.open_tasks(_db))
        label = f"上传部门例会纪要（{open_n} 期待办）" if open_n else "例会纪要"
        minutes.append((label, "/minutes", "red"))

    drive = []
    if accounts.has_permission(account, "drive.view") and (
            (account["dept_code"] or "").strip()
            or role in (config.ROLE_PRESIDIUM, config.ROLE_ROOT)):
        drive = [("部门云盘", "/drive", ""), ("工作日历", "/drive/calendar", "")]

    # 顺序固定为：人事清查管理 → 填写人事清查问卷 → 人员信息统计
    census = []
    if accounts.has_permission(account, "census.review"):
        census.append(("人事清查管理", "/census/admin", ""))
    if role != config.ROLE_ROOT:
        label = "我的人事清查问卷" if round_no else "填写人事清查问卷"
        if needs:
            label += "（本轮待完成）"
        census.append((label, "/census", ""))
    if accounts.has_permission(account, "census.people"):
        census.append(("人员信息统计", "/census/people", ""))

    volunteer = [("开具志愿服务证明", "/cert/volunteer/apply", "red")]
    if accounts.has_permission(account, "census.start"):
        volunteer.append(("服务项目库", "/review/projects", ""))
        volunteer.append(("志愿服务统计", "/volunteer-stats", ""))

    return {"cert": cert, "expense": expense, "minutes": minutes,
            "drive": drive, "census": census, "volunteer": volunteer}


def _home_calendar(account) -> str:
    """首页右侧的工作日历：整学期 18 周，排成 3 行 × 6 周。

    - 主席团 / root：默认空，由本人自选（最多 10 项）放在桌面上；
    - 其他成员：只显示本部门的工作。
    """
    from . import workcal

    is_super = accounts.role_of(account) in (config.ROLE_PRESIDIUM, config.ROLE_ROOT)
    depts = []
    if is_super:
        depts = list(config.DEPARTMENTS)
    else:
        dept = config.DEPARTMENT_BY_CODE.get((account["dept_code"] or "").strip())
        if dept:
            depts = [dept]
    if not depts:
        return ("<div class='hc'><div class='hc-empty'>"
                "你还没有分配部门，暂时看不到工作日历。</div></div>")

    dept = depts[0]
    school_year, season = workcal.current_term()
    term = workcal.get_term(_db, school_year, season)
    term_id = int(term["id"]) if term else 0
    weeks = workcal.week_rows(term)

    if is_super:
        pins = workcal.pinned_ids(_db, account["id"])
        roots = workcal.items_by_ids(_db, account, pins, dept["code"])
        can_pin = True
    else:
        roots = workcal.list_items(_db, term_id, account, dept["code"], season)
        can_pin = False

    today = datetime.now().date()
    now_index = None
    for w in weeks:
        if w["monday"] and w["monday"] <= today <= w["sunday"]:
            now_index = w["index"]
            break

    per_row = 6
    blocks = []
    for start in range(0, workcal.TOTAL_WEEKS, per_row):
        view = weeks[start:start + per_row]
        first, last = view[0]["index"], view[-1]["index"]
        cols = len(view)

        def cells(it) -> str:
            runs = []
            for w in sorted(it["weeks"]):
                if runs and w == runs[-1][1] + 1:
                    runs[-1][1] = w
                else:
                    runs.append([w, w])
            out = []
            for a, b in runs:
                if b < first or a > last:
                    continue
                s0, e0 = max(a, first), min(b, last)
                left = (s0 - first) / cols * 100
                width = (e0 - s0 + 1) / cols * 100
                cls = "hc-bar" + (" event" if it["kind"] == "event" else "")
                out.append(
                    f"<span class='{cls}' style='left:{left:.4f}%;width:{width:.4f}%'"
                    f" title='{_esc(it['title'])}'>{_esc(it['title'])}</span>")
            return "".join(out)

        head = "".join(
            f"<div class='hc-w{' now' if w['index'] == now_index else ''}'>"
            f"<b>{_esc(w['short'] if w['teaching'] is None else str(w['teaching']))}</b>"
            f"<span>{_esc(w['monday_text'] or '')}</span></div>"
            for w in view)

        rows = []
        for it in roots:
            bar = cells(it)
            if not bar:
                continue
            rows.append(
                f"<div class='hc-row'><div class='hc-name'>{_esc(it['title'])}</div>"
                f"<div class='hc-track'>{bar}</div></div>")
        if not rows:
            if is_super:
                hint = ("还没有选择要展示的工作，点「选择工作」挑几项放到桌面"
                        if not roots else "已选工作不在这个学期的时间范围内")
            else:
                hint = "这几周没有工作安排"
            rows.append(f"<div class='hc-empty sm'>{hint}</div>")
        blocks.append(
            f"<div class='hc-block'><div class='hc-weeks'>{head}</div>"
            f"{''.join(rows)}</div>")

    cal_url = f"/drive/{dept['code']}/calendar"
    title = "工作日历" if is_super else f"工作日历 · {dept['short']}"
    sub = (f"{workcal.term_short(school_year, season)} · 整学期 18 周（3 行 × 6 周）"
           + (f" · 已选 {len(roots)}/{config.HOME_PIN_MAX} 项" if is_super else ""))
    pin_btn = ('<button type="button" class="hc-pin" onclick="event.stopPropagation();'
               'openPin()">选择工作</button>' if can_pin else "")
    return f"""
<div class="hc" data-href="{cal_url}" onclick="gotoCal(event)">
<div class="hc-head">
  <span class="hc-title">{_esc(title)}</span>
  <span class="hc-actions">{pin_btn}
    <a class="hc-link" href="{cal_url}" onclick="event.stopPropagation()">打开日历 ›</a>
  </span>
</div>
<div class="hc-sub">{_esc(sub)}</div>
<div class="hc-grid">{''.join(blocks)}</div>
</div>
{_pin_modal(account) if can_pin else ""}"""


def _pin_modal(account) -> str:
    from . import workcal

    school_year, season = workcal.current_term()
    term = workcal.get_term(_db, school_year, season)
    term_id = int(term["id"]) if term else 0
    items = workcal.all_items(_db, account, term_id, season)
    pins = set(workcal.pinned_ids(_db, account["id"]))
    rows = "".join(
        f"<label class='pin-row'>"
        f"<input type='checkbox' class='pin-ck' value='{it['id']}'"
        f"{' checked' if int(it['id']) in pins else ''}>"
        f"<span class='pin-t'>{_esc(it['title'])}</span>"
        f"<span class='pin-m'>{_esc('、'.join(d['short'] for d in it['depts']))}"
        f" · {_esc(workcal.weeks_text(it['weeks']))}</span></label>"
        for it in items)
    if not rows:
        rows = "<div class='hint' style='padding:16px 0'>这个学期还没有工作安排。</div>"
    return f"""
<div id="pinModal" class="dmodal" style="display:none">
  <div class="dmodal-card" style="width:min(620px,94vw)">
    <h2 style="margin:0 0 6px">选择桌面展示的工作</h2>
    <div class="hint" style="margin:0 0 10px">最多选 {config.HOME_PIN_MAX} 项，
      只影响你自己的主页，不影响其他人和日历本身。</div>
    <div id="pinError" class="dm-error" style="display:none"></div>
    <div class="pin-list">{rows}</div>
    <div class="dmodal-ops">
      <button type="button" class="btnlink small light" onclick="closePin()">取消</button>
      <button type="button" class="btnlink small" onclick="savePin()">保存</button>
    </div>
  </div>
</div>"""


def home_page(account) -> bytes:
    role = role_of(account)
    name = account["display_name"] or account["student_id"]
    links_by_module = _module_links(account)

    # 每行 3 个模块；二级按钮插在「所点模块所在行的下方」，作为整行宽的网格项
    per_row = 3
    grid_items: list[str] = []
    row_cards: list[str] = []
    row_panels: list[str] = []

    def flush_row() -> None:
        nonlocal row_cards, row_panels
        if not row_cards:
            return
        grid_items.extend(row_cards)
        grid_items.extend(row_panels)      # 二级按钮紧跟本行，占满整行
        row_cards, row_panels = [], []

    for idx, (key, title, color, path) in enumerate(MODULES):
        items = links_by_module.get(key) or []
        count = len(items)
        # 六个一级模块固定展示；当前账号没有可用功能时置灰不可点
        if not items:
            row_cards.append(f"""
  <div class="mod off" title="当前账号没有该模块的权限">
    <span class="mod-ico" style="--c:{color}">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"
        stroke-linecap="round" stroke-linejoin="round"><path d="{path}"/></svg>
    </span>
    <span class="mod-name">{_esc(title)}</span>
    <span class="mod-count">—</span>
  </div>""")
        else:
            row_cards.append(f"""
  <button type="button" class="mod" data-mod="{key}" onclick="pickMod('{key}')">
    <span class="mod-ico" style="--c:{color}">
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.6"
        stroke-linecap="round" stroke-linejoin="round"><path d="{path}"/></svg>
    </span>
    <span class="mod-name">{_esc(title)}</span>
    <span class="mod-count">{count}</span>
  </button>""")
            links = "".join(
                f"<a class='{cls}' href='{href}'>{_esc(text)}</a>"
                for text, href, cls in items)
            row_panels.append(f"""
  <div class="mpanel" id="mp-{key}" style="display:none">
    <span class="mp-title">{_esc(title)}</span>
    <div class="mp-links">{links}</div>
    <button type="button" class="mp-close" onclick="pickMod(null)" title="收起">×</button>
  </div>""")
        if (idx + 1) % per_row == 0:
            flush_row()
    flush_row()

    dept_text = ("主席团" if role in (config.ROLE_PRESIDIUM, config.ROLE_ROOT)
                 else (account["dept_full"] or "未分配"))
    return _shell("首页", f"""
<div class="hello">你好，{_esc(name)}<small>（{_esc(account['student_id'] or '-')}）</small></div>
<div class="meta">部门：{_esc(dept_text)} · 权限：{_esc(ROLE_TEXT.get(role, role))}</div>
<div class="hm">
  <div class="hm-left">
    <div class="mods">{''.join(grid_items)}</div>
  </div>
  <aside class="hm-right">
    {_home_calendar(account)}
  </aside>
</div>
<style>
.hm{{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:22px;
align-items:start;margin-top:18px}}
.hm-left{{display:flex;flex-direction:column;min-width:0}}
@media(max-width:1080px){{.hm{{grid-template-columns:1fr}}}}
.hm-left{{min-width:0}}
.mods{{display:grid;grid-template-columns:repeat(3,minmax(0,1fr));gap:14px;
margin:0}}
@media(max-width:760px){{.mods{{grid-template-columns:repeat(2,minmax(0,1fr))}}}}
.mod{{position:relative;display:flex;flex-direction:column;align-items:flex-start;gap:10px;
padding:18px 16px;border-radius:16px;background:#fff;border:1px solid var(--line);
box-shadow:var(--shadow-1);cursor:pointer;text-align:left;font:inherit;
color:var(--text);min-height:132px;justify-content:flex-start;
transition:transform .15s var(--ease),box-shadow .15s var(--ease),border-color .15s var(--ease)}}
.mod:hover{{transform:translateY(-2px);border-color:rgba(26,26,31,.14);
box-shadow:0 8px 22px rgba(24,24,28,.07)}}
.mod.off{{opacity:.45;cursor:default;box-shadow:none}}
.mod.off:hover{{transform:none;border-color:var(--line);box-shadow:none}}
.mod.on{{border-color:rgba(143,42,56,.28);box-shadow:0 0 0 3px var(--accent-ring)}}
.mod-ico{{display:inline-flex;align-items:center;justify-content:center;width:44px;height:44px;
border-radius:13px;background:color-mix(in srgb,var(--c) 12%,#fff);color:var(--c)}}
.mod-ico svg{{width:24px;height:24px}}
.mod-name{{font-size:15px;font-weight:600;letter-spacing:-.01em;color:var(--text);
margin-top:auto}}
.mod-count{{position:absolute;top:14px;right:14px;font-size:11px;color:var(--muted);
background:#f4f5f7;border-radius:999px;padding:1px 8px}}
.mpanel{{grid-column:1/-1;display:flex;align-items:center;flex-wrap:wrap;gap:10px 14px;
padding:2px 0 4px}}
.mp-title{{font-size:12.5px;color:var(--muted);letter-spacing:.02em;flex:0 0 auto}}
.mp-close{{order:99;margin-left:auto;border:0;background:transparent;font-size:17px;
line-height:1;color:var(--muted);cursor:pointer;padding:0 4px}}
.mp-close:hover{{color:var(--text)}}
.mp-links{{display:flex;flex-wrap:wrap;gap:10px;flex:1 1 auto}}
.mp-links a{{padding:9px 16px;border-radius:11px;background:#fff;border:1px solid var(--line);
text-decoration:none;color:var(--text);font-size:13.5px;font-weight:500;
box-shadow:var(--shadow-1);transition:transform .15s var(--ease),background .15s var(--ease),
border-color .15s var(--ease)}}
.mp-links a:hover{{background:#fff;border-color:rgba(26,26,31,.13);transform:translateY(-1px)}}
.mp-links a.red{{color:var(--accent-ink);font-weight:600;
border-color:rgba(143,42,56,.18)}}
.hm-right{{min-width:0;align-self:start;position:sticky;top:78px}}
.hc{{background:#fff;border:1px solid var(--line);border-radius:16px;padding:16px;
box-shadow:var(--shadow-1);cursor:pointer;transition:border-color .15s var(--ease),
box-shadow .15s var(--ease)}}
.hc:hover{{border-color:rgba(26,26,31,.14);box-shadow:0 6px 20px rgba(24,24,28,.06)}}
.hc-head{{display:flex;justify-content:space-between;align-items:center;gap:10px}}
.hc-title{{font-size:14px;font-weight:600}}
.hc-link{{font-size:12.5px;color:var(--accent-ink);text-decoration:none;font-weight:600}}
.hc-link:hover{{text-decoration:underline}}
.hc-sub{{font-size:11.5px;color:var(--muted);margin:4px 0 10px}}
.hc-grid{{display:flex;flex-direction:column;gap:10px}}
.hc-block{{border-top:1px solid var(--line-2);padding-top:8px}}
.hc-block:first-child{{border-top:0;padding-top:0}}
.hc-weeks{{display:grid;grid-template-columns:repeat(6,1fr);gap:0;margin-bottom:4px}}
.hc-w{{display:flex;flex-direction:column;align-items:center;gap:1px;
font-size:10.5px;color:var(--muted);padding:5px 2px;border-left:1px solid var(--line-2)}}
.hc-w:first-child{{border-left:0}}
.hc-w b{{font-size:11px;font-weight:600;color:var(--text-2)}}
.hc-w.now b{{color:var(--accent)}}
.hc-w.now span{{color:var(--accent)}}
.hc-row{{display:grid;grid-template-columns:88px minmax(0,1fr);align-items:center;gap:8px;
padding:3px 0}}
.hc-name{{font-size:12px;color:var(--text-2);overflow:hidden;text-overflow:ellipsis;
white-space:nowrap}}
.hc-track{{position:relative;height:18px;border-radius:6px;background:#fafafb;
background-image:repeating-linear-gradient(to right,
  rgba(26,26,31,.05) 0 1px, transparent 1px calc(100% / 6))}}
.hc-bar{{position:absolute;top:3px;bottom:3px;border-radius:5px;background:#e7ecf6;
color:#2f3a52;font-size:10.5px;line-height:14px;padding:0 5px;overflow:hidden;
white-space:nowrap;text-overflow:ellipsis;border:1px solid rgba(47,58,82,.12)}}
.hc-bar.event{{background:#f7ebed;color:#7a2733;border-color:rgba(143,42,56,.16)}}
.hc-actions{{display:flex;align-items:center;gap:10px}}
.hc-pin{{border:1px solid var(--line);background:#fff;color:var(--text-2);
border-radius:9px;padding:4px 10px;font:inherit;font-size:12px;font-weight:600;
cursor:pointer;box-shadow:var(--shadow-1)}}
.hc-pin:hover{{background:#f7f8fa;color:var(--accent-ink)}}
.dmodal{{position:fixed;inset:0;z-index:80;background:rgba(17,18,22,.5);
align-items:center;justify-content:center;padding:20px;backdrop-filter:blur(4px)}}
.dmodal-card{{background:#fff;border-radius:16px;width:min(440px,94vw);padding:22px;
box-shadow:var(--shadow-pop)}}
.dmodal-ops{{display:flex;justify-content:flex-end;gap:10px;margin-top:18px}}
.dm-error{{font-size:12.5px;color:var(--danger);background:var(--danger-weak);
border-radius:8px;padding:8px 10px;margin:0 0 10px}}
.pin-list{{max-height:46vh;overflow:auto;border:1px solid var(--line);border-radius:10px}}
.pin-row{{display:flex;align-items:center;gap:10px;padding:9px 12px;
border-bottom:1px solid var(--line-2);font-size:13px;cursor:pointer}}
.pin-row:last-child{{border-bottom:0}}
.pin-row:hover{{background:#f7f8fa}}
.pin-row input{{width:15px;height:15px;accent-color:var(--accent);flex:0 0 auto}}
.pin-t{{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.pin-m{{flex:0 0 auto;font-size:11.5px;color:var(--muted)}}
.hc-empty{{font-size:12.5px;color:var(--muted);padding:18px 0;text-align:center}}
.hc-empty.sm{{font-size:11.5px;padding:6px 0}}

</style>
<script>
function gotoCal(ev) {{
  const box = ev.currentTarget;
  const url = box && box.dataset ? box.dataset.href : '';
  if (url) location.href = url;
}}
function pickMod(key) {{
  document.querySelectorAll('.mod').forEach(el => {{
    el.classList.toggle('on', key && el.dataset.mod === key);
  }});
  document.querySelectorAll('.mpanel').forEach(el => {{
    el.style.display = (key && el.id === 'mp-' + key) ? '' : 'none';
  }});
}}
function openPin() {{
  const box = document.getElementById('pinModal');
  if (!box) return;
  document.getElementById('pinError').style.display = 'none';
  box.style.display = 'flex';
  document.body.classList.add('modal-open');
}}
function closePin() {{
  const box = document.getElementById('pinModal');
  if (!box) return;
  box.style.display = 'none';
  document.body.classList.remove('modal-open');
}}
function savePin() {{
  const cks = [...document.querySelectorAll('.pin-ck')];
  const ids = cks.filter(c => c.checked).map(c => Number(c.value));
  const err = document.getElementById('pinError');
  if (ids.length > {config.HOME_PIN_MAX}) {{
    err.textContent = '最多选择 {config.HOME_PIN_MAX} 项工作';
    err.style.display = 'block';
    return;
  }}
  fetch('/api/calendar/pin', {{method: 'POST',
    headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify({{ids}})}})
    .then(async r => {{
      const j = await r.json().catch(() => ({{ok: false, error: '保存失败'}}));
      if (!r.ok || j.ok === false) {{
        err.textContent = j.error || '保存失败';
        err.style.display = 'block';
        return;
      }}
      location.reload();
    }});
}}
document.addEventListener('keydown', (e) => {{
  if (e.key === 'Escape') {{ pickMod(null); closePin(); }}
}});
</script>""", account, active="home")


def my_page(account) -> bytes:
    records = _recent_records(account, limit=50)

    def action(r):
        if not r["href"]:
            return "—"
        return (f"<a class='btnlink small' style='text-decoration:none'"
                f" href='{_esc(r['href'])}'>下载</a>")

    if records:
        rows = "".join(
            f"<tr><td>{_esc(r['kind'])}</td>"
            f"<td class='mono'>{_esc(r['no'])}</td>"
            f"<td>{_esc(r['status'])}</td>"
            f"<td>{_esc(r['at'])}</td>"
            f"<td>{action(r)}</td></tr>"
            for r in records)
        table = f"""<div class="table-wrap"><table id="myTable">
      <thead><tr><th>类型</th><th>编号</th><th>状态</th><th>提交时间</th><th>操作</th></tr></thead>
      <tbody>{rows}</tbody></table></div>"""
    else:
        table = "<div class='hint'>你还没有申请记录。</div>"
    return _shell("查看我的凭证", f"""
<div class="card">
  <h2>我的凭证</h2>
  <div class="hint">这里汇总你在本账号下提交过的全部证明。</div>
  {table}
</div>
<style>
#myTable td,#myTable th{{height:56px;vertical-align:middle}}
</style>""", account, active="my")


def _sel(name, options, current, blank="请选择") -> str:
    opts = "".join(
        f"<option value='{_esc(o)}'{' selected' if o == current else ''}>{_esc(o)}</option>"
        for o in options)
    return f"<select name='{name}' required><option value=''>{blank}</option>{opts}</select>"


def profile_page(account, notice: str = "", err: str = "") -> bytes:
    def field(label, name, value, kind="text", readonly=False):
        ro = " readonly" if readonly else ""
        return (f"<label>{_esc(label)}</label>"
                f"<input name='{name}' value='{_esc(value)}' type='{kind}'{ro}>")

    msg = ""
    if err:
        msg = f"<div class='warn flash' data-kind='error' style='margin-bottom:14px'>{_esc(err)}</div>"
    elif notice:
        msg = f"<div class='hint ok flash' data-kind='ok' style='margin-bottom:14px'>{_esc(notice)}</div>"

    card = accounts.visible_card(account, account)
    role = role_of(account)
    if role == config.ROLE_ROOT:
        return _shell("个人信息", f"""
<div style="max-width:560px;margin:0 auto">
{msg}
  <div class="card">
    <h2>系统最高管理员</h2>
    <form method="post" action="/api/profile/save">
      <label>姓名</label>
      <input name="display_name" value="{_esc(account['display_name'] or '')}" maxlength="20">
      <label>手机号</label>
      <input name="phone" value="{_esc(account['phone'] or '')}" maxlength="11">
      <div style="margin-top:16px"><button type="submit">保存</button></div>
    </form>
    <div class="hint">该账号不参与人事清查，不绑定邮箱/学号/部门/任职，也不保存银行卡信息；
      不需要修改密码，遗忘时请在服务器上执行
      <code>python3 -m app.admin_cli bootstrap</code> 重置。</div>
  </div>
</div>""", account, active="profile")
    is_admin = role == config.ROLE_PRESIDIUM

    if is_admin:
        # 主席团/系统管理员：部门与任职不可自行修改，只显示
        org_card = f"""
  <div class="card">
    <h2>部门与任职</h2>
    <div class="kv">
      <dt>邮箱</dt><dd>{_esc(account["email"])}</dd>
      <dt>任职</dt><dd>主席团成员</dd>
    </div>
    <div class="hint">主席团成员的部门与任职由系统管理员（admin）统一维护，不能在页面上修改。</div>
  </div>"""
    else:
        dept_opts = "".join(
            f"<option value='{_esc(d['full'])}'"
            f"{' selected' if d['full'] == (account['dept_full'] or '') else ''}>"
            f"{_esc(d['full'])}</option>" for d in config.DEPARTMENTS)
        pos_opts = "".join(
            f"<option value='{_esc(p)}'"
            f"{' selected' if p == (account['position'] or '') else ''}>{_esc(p)}</option>"
            for p in config.POSITIONS)
        org_card = f"""
  <div class="card">
    <h2>部门与任职</h2>
    <div class="kv">
      <dt>邮箱</dt><dd>{_esc(account["email"])}</dd>
      <dt>部门</dt><dd>{_esc(account["dept_full"]) or "—"}</dd>
      <dt>任职</dt><dd>{_esc(account["position"]) or "—"}</dd>
      <dt>组别</dt><dd>{_esc(account["group_name"]) or "—"}</dd>
      <dt>角色</dt><dd>{_esc(config.ROLE_LABEL[role])}</dd>
    </div>
    <form method="post" action="/api/profile/request" style="margin-top:16px">
      <label>部门</label>
      <select name="dept_full"><option value="">不修改</option>{dept_opts}</select>
      <div class="row">
        <div><label>任职</label>
          <select name="position"><option value="">不修改</option>{pos_opts}</select></div>
        <div><label>组别（可自行填写）</label>
          <input name="group_name" value="{_esc(account['group_name'])}" maxlength="30"></div>
      </div>
      <div style="margin-top:12px"><button class="ghost" type="submit">提交变更申请</button></div>
    </form>
    <div class="hint">部门、任职、组别的变更需经部门负责人或主席团审批后生效。</div>
  </div>"""

    return _shell("个人信息", f"""
<div style="max-width:760px;margin:0 auto">
{msg}
  <div class="card">
    <h2>基本信息</h2>
    <form method="post" action="/api/profile/save">
      <div class="row">
        <div>{field("姓名", "display_name", account["display_name"])}</div>
        <div>{field("学号", "student_id", account["student_id"], readonly=True)}</div>
      </div>
      <div class="row">
        <div><label>性别</label>{_sel("gender", config.GENDERS, account["gender"])}</div>
        <div><label>年级</label>{_sel("grade", config.GRADES, account["grade"])}</div>
      </div>
      <div class="row">
        <div><label>学院</label>{_sel("college", config.COLLEGES, account["college"])}</div>
        <div>{field("专业", "major", account["major"])}</div>
      </div>
      <div class="row">
        <div><label>政治面貌</label>{_sel("politics", config.POLITICS, account["politics"])}</div>
        <div>{field("生日", "birthday", account["birthday"], kind="date")}</div>
      </div>
      <div class="row">
        <div>{field("手机号", "phone", account["phone"])}</div>
        <div>{field("农行卡号", "card_no", card)}</div>
      </div>
      <div class="hint">卡号只用于报销打款，完整号码仅你本人与主席团可见。</div>
      <div style="margin-top:16px"><button type="submit">保存</button></div>
    </form>
  </div>
{org_card}
  <div class="card" id="password">
    <h2>修改密码</h2>
    <form method="post" action="/api/profile/password">
      <label>当前密码</label><input type="password" name="old" autocomplete="current-password" required>
      <label>新密码</label><input type="password" name="new" autocomplete="new-password" required>
      <label>确认新密码</label><input type="password" name="confirm" autocomplete="new-password" required>
      <div style="margin-top:16px"><button type="submit">更新密码</button></div>
    </form>
  </div>
</div>""", account, active="profile")


# ---------------------------------------------------------------- 路由

DIRECT_FIELDS = ("display_name", "gender", "grade", "college", "major",
                 "politics", "birthday", "phone", "card_no")
SENSITIVE_FIELDS = {"dept_full": "dept_full", "position": "position",
                    "group_name": "group_name"}


def handle(h, path: str, method: str) -> bool:
    if method == "GET":
        return _handle_get(h, path)
    if method == "POST":
        return _handle_post(h, path)
    return False


def _handle_get(h, path: str) -> bool:
    if path in ("/login", ""):
        if current_account(h):
            h.redirect("/home")
        else:
            h.html(login_page())
        return True

    if path == "/logout":
        h.redirect("/", {"Set-Cookie": _clear("acc")})
        return True

    if path == "/home":
        account = current_account(h)
        if not account:
            h.redirect("/login")
            return True
        h.html(home_page(account), 200, _session_headers(h, account))
        return True

    if path == "/profile":
        account = current_account(h)
        if not account:
            h.redirect("/login")
            return True
        ok = urlparse(h.path).query
        notice = "已保存" if "saved=1" in ok else ("密码已更新" if "pw=1" in ok else "")
        h.html(profile_page(account, notice=notice), 200, _session_headers(h, account))
        return True

    if path == "/my":
        account = current_account(h)
        if not account:
            h.redirect("/login")
            return True
        h.html(my_page(account), 200, _session_headers(h, account))
        return True

    if path == "/login/code":
        pending = _signer.loads(_cookie(h, "lgn"))
        if not pending:
            h.redirect("/login")
            return True
        with _db.connect() as conn:
            row = accounts.find_by_id(conn, int(pending["u"]))
        h.html(code_page(row["email"] if row else ""))
        return True

    if path == "/login/password":
        pending = _signer.loads(_cookie(h, "lgn2"))
        if not pending:
            h.redirect("/login")
            return True
        h.html(password_page())
        return True

    return False


def _need_code(account, round_no: int) -> bool:
    if account["must_change"]:
        return True
    if accounts.password_expired(account):
        return True
    if int(account["verified_round"] or 0) < round_no:
        return True
    return False


def _current_round(conn) -> int:
    row = conn.execute("SELECT MAX(round_no) AS r FROM census").fetchone()
    return int(row["r"] or 0) if row else 0


def _handle_post(h, path: str) -> bool:
    ip = h.client_ip()

    if path == "/api/calendar/pin":
        account = current_account(h)
        if not account:
            h.fail("请先登录", 401)
            return True
        from . import workcal
        from .service import ValidationError

        try:
            data = _body(h)
            ids = data.get("ids")
            if isinstance(ids, (str, int)):
                ids = [ids]
            workcal.set_pins(_db, account, 0, ids or [])
            h.json({"ok": True})
        except ValidationError as exc:
            h.fail(str(exc))
        except Exception as exc:  # noqa: BLE001
            h.fail(f"保存失败：{type(exc).__name__}: {exc}", 500)
        return True

    if path == "/api/login":
        data = _body(h)
        ident = (data.get("email") or "").strip()
        password = data.get("password", "")
        if not _rate_ok(f"login:{ip}", 10, 900):
            h.html(login_page("尝试过于频繁，请 15 分钟后再试"), 429)
            return True
        if ident.lower() == "admin":
            row, err = accounts.authenticate_admin(_db, password)
            if not row:
                with _db.tx() as conn:
                    accounts.audit(conn, "admin", "login.fail", "", "", ip)
                h.html(login_page(err), 401)
                return True
            accounts.touch_login(_db, row["id"])
            accounts.audit_db(_db, "admin", "login.ok.admin", str(row["id"]), "", ip)
            h.redirect("/home", _issue_session(h, row["id"]))
            return True
        email = accounts.normalize_email(ident)
        if not accounts.is_school_email(email):
            h.html(login_page("请使用 学号@example.edu.cn 登录"), 400)
            return True
        row, err = accounts.authenticate(_db, email, password)
        if not row:
            with _db.tx() as conn:
                accounts.audit(conn, email, "login.fail", "", "", ip)
            h.html(login_page(err), 401)
            return True

        with _db.connect() as conn:
            round_no = _current_round(conn)
        if _need_code(row, round_no):
            try:
                _send_code(row["email"], "login", ip)
            except Exception as exc:  # noqa: BLE001
                print("LOGIN MAIL FAIL", repr(exc), flush=True)
                h.html(login_page("验证码发送失败，请稍后再试"), 502)
                return True
            token = _signer.dumps({"u": row["id"], "exp": time.time() + 900})
            h.html(code_page(row["email"]), 200,
                   {"Set-Cookie": _cookie_header("lgn", token, 900, _secure(h))})
            return True

        accounts.touch_login(_db, row["id"])
        accounts.audit_db(_db, row["email"], "login.ok", str(row["id"]), "", ip)
        h.redirect("/home", _issue_session(h, row["id"]))
        return True

    if path == "/api/login/resend":
        pending = _signer.loads(_cookie(h, "lgn"))
        if not pending:
            h.redirect("/login")
            return True
        with _db.connect() as conn:
            row = accounts.find_by_id(conn, int(pending["u"]))
        if row:
            try:
                _send_code(row["email"], "login", ip)
            except Exception as exc:  # noqa: BLE001
                print("LOGIN MAIL FAIL", repr(exc), flush=True)
        h.html(code_page(row["email"] if row else ""))
        return True

    if path == "/api/login/code":
        pending = _signer.loads(_cookie(h, "lgn"))
        if not pending:
            h.redirect("/login")
            return True
        with _db.connect() as conn:
            row = accounts.find_by_id(conn, int(pending["u"]))
        if not row:
            h.redirect("/login")
            return True
        data = _body(h)
        err = _check_code(row["email"], (data.get("code") or "").strip(), "login")
        if err:
            h.html(code_page(row["email"], err), 400)
            return True

        with _db.connect() as conn:
            round_no = _current_round(conn)
        accounts.mark_email_verified(_db, row["id"], round_no)
        with _db.connect() as conn:
            row = accounts.find_by_id(conn, row["id"])

        if row["must_change"] or accounts.password_expired(row):
            token = _signer.dumps({"u": row["id"], "exp": time.time() + 900})
            h.html(password_page(), 200, {
                "Set-Cookie": _cookie_header("lgn2", token, 900, _secure(h)),
            })
            return True

        accounts.touch_login(_db, row["id"])
        accounts.audit_db(_db, row["email"], "login.ok.code", str(row["id"]), "", ip)
        h.redirect("/home", _issue_session(h, row["id"]))
        return True

    if path == "/api/login/password":
        pending = _signer.loads(_cookie(h, "lgn2"))
        if not pending:
            h.redirect("/login")
            return True
        data = _body(h)
        pw, confirm = data.get("password", ""), data.get("confirm", "")
        if pw != confirm:
            h.html(password_page("两次输入不一致"), 400)
            return True
        try:
            accounts.set_password(_db, int(pending["u"]), pw)
        except ValueError as exc:
            h.html(password_page(str(exc)), 400)
            return True
        accounts.touch_login(_db, int(pending["u"]))
        accounts.audit_db(_db, "", "password.set", str(pending["u"]), "", ip)
        headers = _issue_session(h, int(pending["u"]))
        headers["Set-Cookie"] = "; ".join([
            headers["Set-Cookie"], _clear("lgn"), _clear("lgn2")])
        h.redirect("/home", headers)
        return True

    if path == "/api/profile/save":
        account = current_account(h)
        if not account:
            h.redirect("/login")
            return True
        data = _body(h)
        updates = {}
        for name in DIRECT_FIELDS:
            if name in data:
                value = (data[name] or "").strip()
                if name == "card_no":
                    digits = "".join(ch for ch in value if ch.isdigit())
                    if digits and not (15 <= len(digits) <= 19):
                        h.html(profile_page(account, err="卡号位数不正确"), 400)
                        return True
                    value = digits
                if name == "display_name" and not value:
                    h.html(profile_page(account, err="姓名不能为空"), 400)
                    return True
                if name == "phone" and value and not value.isdigit():
                    h.html(profile_page(account, err="手机号只能是数字"), 400)
                    return True
                if name == "gender" and value not in config.GENDERS:
                    h.html(profile_page(account, err="请选择性别"), 400)
                    return True
                if name == "grade" and value not in config.GRADES:
                    h.html(profile_page(account, err="请选择年级"), 400)
                    return True
                if name == "college" and value not in config.COLLEGES:
                    h.html(profile_page(account, err="请选择学院"), 400)
                    return True
                if name == "politics" and value not in config.POLITICS:
                    h.html(profile_page(account, err="请选择政治面貌"), 400)
                    return True
                updates[name] = value
        if updates:
            accounts.update_profile(_db, account["id"], **updates)
            accounts.audit_db(_db, account["email"], "profile.update",
                              str(account["id"]), json.dumps(updates, ensure_ascii=False), ip)
        h.redirect("/profile?saved=1")
        return True

    if path == "/api/profile/request":
        account = current_account(h)
        if not account:
            h.redirect("/login")
            return True
        if role_of(account) in (config.ROLE_PRESIDIUM, config.ROLE_ROOT):
            h.html(profile_page(account, err="主席团成员的部门与任职由系统管理员维护"), 403)
            return True
        data = _body(h)
        fields = {}
        for name in SENSITIVE_FIELDS:
            value = (data.get(name) or "").strip()
            if value and value != (account[name] or ""):
                fields[name] = value
        if not fields:
            h.redirect("/profile")
            return True
        try:
            accounts.create_profile_request(
                _db, account["id"], fields,
                (data.get("reason") or "").strip() or "个人申请变更", ip)
        except ValueError as exc:
            h.html(profile_page(account, err=str(exc)), 400)
            return True
        h.redirect("/profile?saved=1")
        return True

    if path == "/api/profile/password":
        account = current_account(h)
        if not account:
            h.redirect("/login")
            return True
        data = _body(h)
        old, new, confirm = (data.get("old", ""), data.get("new", ""),
                             data.get("confirm", ""))
        from .auth import verify_password
        if not verify_password(old, account["password_hash"]):
            h.html(profile_page(account, err="当前密码不正确"), 400)
            return True
        if new != confirm:
            h.html(profile_page(account, err="两次输入的新密码不一致"), 400)
            return True
        try:
            accounts.set_password(_db, account["id"], new)
        except ValueError as exc:
            h.html(profile_page(account, err=str(exc)), 400)
            return True
        accounts.audit_db(_db, account["email"], "password.change",
                          str(account["id"]), "", ip)
        h.redirect("/profile?pw=1")
        return True

    return False
