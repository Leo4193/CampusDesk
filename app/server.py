"""HTTP 服务：申请、验证、查询、下载。

单进程 ThreadingHTTPServer，前面由 Nginx 反向代理。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import threading
import traceback
import time
from datetime import date, datetime
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from . import config, leaves, mailer
from .codes import VoucherCodec
from .db import DB
from .seal import open_seal, seal
from .service import ValidationError, create_application
from .session import Signer

ROOT = Path(__file__).resolve().parent.parent

SITE_TITLE = "CampusDesk\u00a0\u00a0校园综合办公系统"

DATA = Path(os.environ.get("DATA_DIR", ROOT / "data"))
DATA.mkdir(parents=True, exist_ok=True)

KEY = bytes.fromhex(os.environ.get(
    "APP_KEY", "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"))
DB_PATH = DATA / "app.db"

db = DB(DB_PATH)
codec = VoucherCodec(KEY)
signer = Signer(KEY)

_rate: dict[str, list[float]] = {}
_rate_lock = threading.Lock()
_pdf_tokens: dict[str, tuple[int, float]] = {}


def rate_ok(key: str, limit: int, window: int) -> bool:
    now = time.time()
    with _rate_lock:
        hits = [t for t in _rate.get(key, []) if now - t < window]
        if len(hits) >= limit:
            _rate[key] = hits
            return False
        hits.append(now)
        _rate[key] = hits
    return True


PAUSE_FILE = DATA / "PAUSED"


def is_paused() -> bool:
    return PAUSE_FILE.exists()


EMAIL_DOMAIN = "@example.edu.cn"


def normalize_email(raw: str) -> str:
    """只接受学号（7 位数字），自动补上 @example.edu.cn。"""
    raw = (raw or "").strip().lower()
    if not raw:
        return ""
    if "@" not in raw:
        raw += EMAIL_DOMAIN
    return raw


def valid_student_email(email: str) -> bool:
    return bool(re.match(r"^\d{7}@example\.edu\.cn$", email))


# ---------------------------------------------------------------- 页面模板

FONT_DIR = ROOT / "assets" / "fonts"


def font_face_css() -> str:
    """本地放了方正小标宋就自动挂 @font-face；没放则用系统字体名回退。"""
    for name, fmt in (("fzxbs.woff2", "woff2"), ("fzxbs.ttf", "truetype"),
                      ("fzxbs.otf", "opentype"), ("FZXBS.ttf", "truetype")):
        if (FONT_DIR / name).exists():
            return ("@font-face{font-family:'FZXBS';src:url('/static/fonts/"
                    f"{name}') format('{fmt}');font-display:swap}}")
    return ""


CSS = """:root{--bg:#f6f6f8;--card:rgba(255,255,255,.9);--text:#3a3a42;--text-2:#55555e;
--muted:#82828d;--muted-2:#a2a2ac;--line:rgba(26,26,31,.065);--line-2:rgba(26,26,31,.045);
--accent:#8f2a38;--accent-hover:#7b2330;--accent-ink:#782531;
--accent-weak:rgba(143,42,56,.06);--accent-tint:rgba(143,42,56,.09);--accent-ring:rgba(143,42,56,.15);
--ok:#2f7d55;--ok-weak:rgba(47,125,85,.09);
--danger:#a8433a;--danger-weak:rgba(168,67,58,.08);
--radius:16px;--radius-sm:10px;--radius-xs:8px;
--shadow-1:0 1px 2px rgba(24,24,28,.035);
--shadow-2:0 1px 2px rgba(24,24,28,.03),0 10px 26px rgba(24,24,28,.04);
--shadow-pop:0 24px 64px rgba(24,24,28,.16);
--ease:cubic-bezier(.2,.7,.3,1)}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;min-height:100%;
background:
 radial-gradient(1100px 560px at 8% -12%, #ffffff 0%, rgba(255,255,255,0) 60%),
 radial-gradient(820px 460px at 102% -6%, #fbf1f3 0%, rgba(251,241,243,0) 62%),
 linear-gradient(180deg,#f7f8fa 0%, var(--bg) 46%);
background-attachment:fixed}
body{margin:0;color:var(--text);-webkit-font-smoothing:antialiased;min-height:100vh;
background:transparent;font-feature-settings:"tnum" 0;
font:15px/1.6 -apple-system,BlinkMacSystemFont,"SF Pro SC","PingFang SC",
"Helvetica Neue","Microsoft YaHei",sans-serif}
header{position:sticky;top:0;z-index:10;height:64px;padding:0 24px;display:flex;
justify-content:space-between;align-items:center;gap:12px;flex-wrap:nowrap;
background:rgba(255,255,255,.74);
backdrop-filter:saturate(180%) blur(22px);-webkit-backdrop-filter:saturate(180%) blur(22px);
border-bottom:1px solid var(--line)}
header b{font-size:19px;font-weight:400;letter-spacing:.012em;white-space:nowrap;
overflow:hidden;text-overflow:ellipsis;
font-family:'FZXBS',"FZXiaoBiaoSong-B05S","FZXiaoBiaoSongJianTi","方正小标宋简体",
"FZXBSJW","SimSun",serif}
body.modal-open header{display:none}
.org{font-size:15px;color:var(--muted);font-weight:500}
.wrap{max-width:900px;margin:0 auto;padding:28px 20px 96px;position:relative;z-index:1}
.card{background:var(--card);border-radius:var(--radius);padding:26px;margin-bottom:18px;
border:1px solid var(--line);
backdrop-filter:blur(18px) saturate(150%);-webkit-backdrop-filter:blur(18px) saturate(150%);
box-shadow:var(--shadow-2)}
h2{font-size:17px;font-weight:600;margin:0 0 14px;letter-spacing:-.012em;color:var(--text)}
h3{font-size:15px;font-weight:600;margin:0 0 10px;letter-spacing:-.01em}
label{display:block;font-size:12.5px;color:var(--muted);margin:16px 0 7px;font-weight:500}
.req{color:#c0392b;margin-right:4px;font-weight:600}
input,select,textarea{width:100%;min-height:42px;padding:11px 14px;
border:1px solid transparent;border-radius:var(--radius-sm);font:inherit;
background:#f4f5f7;color:var(--text);outline:none;
transition:background .16s var(--ease),border-color .16s var(--ease),box-shadow .16s var(--ease)}
textarea{min-height:96px;line-height:1.6;resize:vertical}
select{padding-right:36px;cursor:pointer}
input::placeholder,textarea::placeholder{color:var(--muted-2)}
input:hover,select:hover,textarea:hover{background:#eff0f3}
input:focus,select:focus,textarea:focus{background:#fff;border-color:rgba(139,30,45,.28);
box-shadow:0 0 0 4px var(--accent-ring)}
input[type=checkbox],input[type=radio]{min-height:0;width:auto;accent-color:var(--accent)}
input[type=file]{min-height:42px;padding:8px 12px;background:#fff;
border:1px dashed rgba(18,18,22,.18);cursor:pointer}
input[type=file]:hover{background:#fbfbfc;border-color:rgba(18,18,22,.3)}
input[type=file]::file-selector-button{margin-right:12px;padding:7px 14px;border-radius:9px;
border:1px solid var(--line);background:#fff;color:var(--text);font:inherit;font-size:13px;
font-weight:600;cursor:pointer;box-shadow:var(--shadow-1)}
input[type=file]::file-selector-button:hover{background:#f4f5f7}
.row{display:flex;gap:14px;flex-wrap:wrap}
.row>div{flex:1 1 190px}
button,.btnlink{display:inline-flex;align-items:center;justify-content:center;gap:6px;
padding:10px 18px;min-height:42px;border:1px solid transparent;border-radius:var(--radius-sm);
white-space:nowrap;background:#3a3a43;color:#fff;font:inherit;font-size:14px;font-weight:600;
letter-spacing:.005em;cursor:pointer;text-decoration:none;
box-shadow:0 1px 2px rgba(24,24,28,.08);
transition:background .16s var(--ease),box-shadow .16s var(--ease),transform .12s var(--ease),opacity .16s var(--ease)}
a.btnlink,a.btnlink:visited{color:#fff}
button:hover,.btnlink:hover{background:#464650;box-shadow:0 3px 10px rgba(24,24,28,.08)}
button:active,.btnlink:active{transform:translateY(1px);box-shadow:0 1px 2px rgba(24,24,28,.08)}
button:disabled{opacity:.45;cursor:not-allowed;box-shadow:none}
button.ghost{background:transparent;color:var(--text);border-color:var(--line);box-shadow:none}
button.ghost:hover{background:#f0f1f4}
.btnlink.ghost{background:transparent;color:var(--text);border-color:var(--line);box-shadow:none}
.btnlink.ghost:hover{background:#f0f1f4}
a.btnlink.ghost:visited{background:transparent;color:var(--text)}
button.approve{background:var(--ok-weak);color:var(--ok);border-color:rgba(20,108,63,.22);box-shadow:none}
button.approve:hover{background:rgba(20,108,63,.15)}
button.reject{background:var(--danger-weak);color:var(--danger);border-color:rgba(165,37,28,.22);box-shadow:none}
button.reject:hover{background:rgba(165,37,28,.15)}
button.small,.btnlink.small{min-height:32px;padding:6px 13px;font-size:12.5px;border-radius:var(--radius-xs)}
.btnlink.dark{background:var(--text);color:#fff;border-color:var(--text)}
.btnlink.light{background:#fff;color:var(--text);border-color:var(--line);box-shadow:var(--shadow-1)}
.btnlink.light:hover{background:#f7f8fa}
/* 白底按钮：<a> 还要压过 a.btnlink:visited，否则访问过的链接会是白底白字 */
a.btnlink.light:visited{background:#fff;color:var(--text);border:1px solid var(--line)}
.btnlink.danger{background:var(--danger-weak);color:var(--danger);border:1px solid rgba(165,37,28,.24)}
.btnlink.danger:hover{background:rgba(165,37,28,.15)}
.btnlink.red{background:linear-gradient(180deg,#9a3543 0%,#8b2836 100%);color:#fff;
border-color:rgba(143,42,56,.9);box-shadow:0 2px 8px rgba(143,42,56,.15)}
.btnlink.red:hover{background:linear-gradient(180deg,#8b2836 0%,#7c2030 100%)}
/* 表格行内操作：统一白底描边，避免每行出现大黑块 */
.ops .btnlink.dark,.ops .btnlink.light{background:#fff;color:var(--text);
border:1px solid var(--line);box-shadow:var(--shadow-1)}
.ops .btnlink.dark:hover,.ops .btnlink.light:hover{background:#f7f8fa}
/* iOS 式超椭圆圆角：消除圆弧与直边衔接处的曲率突变（不支持时退回普通圆角） */
@supports (corner-shape: squircle){
  .card,.entry,.tile,.btnlink,button,input,select,textarea,.side a,.side-btn,
  .logout,.pill,.seg,.cat-btn,.file-btn,.ap-tab,.ap-right,.pv-bar,.toast,
  #approveBox>div,#actFiles>div,#newActivity>div,#editActivity>div,
  #previewBox>div,#confirmBox>div,#certModal>div,#projModal>div,#taskModal>div{
    corner-shape:squircle}
}
button:focus-visible,.btnlink:focus-visible,a:focus-visible{
outline:2px solid rgba(139,30,45,.55);outline-offset:2px}
#toastWrap{position:fixed;top:20px;left:50%;transform:translateX(-50%);z-index:200;
display:flex;flex-direction:column;gap:10px;align-items:center;pointer-events:none}
.toast{pointer-events:auto;min-width:220px;max-width:min(82vw,560px);padding:12px 18px;
border-radius:12px;background:rgba(52,52,60,.93);color:#fff;font-size:13.5px;
box-shadow:var(--shadow-pop);opacity:0;transform:translateY(-10px);
transition:opacity .2s var(--ease),transform .2s var(--ease);cursor:pointer;
backdrop-filter:blur(10px);-webkit-backdrop-filter:blur(10px)}
.toast.show{opacity:1;transform:none}
.toast.ok{background:rgba(18,107,60,.96);color:#fff}
.toast.error{background:rgba(165,37,28,.96);color:#fff}
.toast,.toast.ok,.toast.error{color:#fff}
.plan-list{margin-bottom:8px}
.plan-item{display:flex;align-items:center;justify-content:space-between;gap:12px;
font-size:13px;color:var(--text-2);padding:8px 0;border-bottom:1px solid var(--line-2)}
.plan-item:last-child{border-bottom:0}
.plan-name{flex:1 1 auto;word-break:break-word}
.plan-item .btnlink{padding:4px 10px;font-size:12px;flex:0 0 auto;min-height:28px}
table{width:100%;border-collapse:collapse}
th,td{padding:11px 10px;font-size:13.5px;text-align:left;vertical-align:middle;
border-bottom:1px solid var(--line-2)}
th{font-size:12px;color:var(--muted);font-weight:500;letter-spacing:.015em;
border-bottom:1px solid var(--line);background:transparent}
td{color:var(--text-2)}
tr:last-child td{border-bottom:0}
tbody tr{transition:background .12s var(--ease)}
tbody tr:hover{background:rgba(18,18,22,.022)}
.hint{font-size:12.5px;color:var(--muted);margin-top:10px;line-height:1.6}
.ok{color:var(--ok)}
.err{color:var(--accent)}
.mono{font-family:ui-monospace,SFMono-Regular,Consolas,monospace;letter-spacing:.05em}
.big{font-size:28px;font-weight:700;letter-spacing:.02em}
.pill{display:inline-block;padding:3px 10px;border-radius:999px;font-size:12px;
background:#f4f5f7;border:1px solid var(--line-2);color:var(--text-2);margin:2px 4px 2px 0}
.warn{background:var(--accent-weak);color:var(--accent-ink);font-weight:600;
padding:11px 15px;border-radius:12px;font-size:13.5px;border:1px solid rgba(139,30,45,.14)}
a{color:inherit}
::selection{background:rgba(139,30,45,.16);color:var(--text)}
@media(prefers-reduced-motion:reduce){
*,*::before,*::after{transition-duration:.01ms !important;animation-duration:.01ms !important}}
.table-wrap{overflow-x:auto;-webkit-overflow-scrolling:touch}
.mail-input{display:flex;align-items:center;background:#f4f5f7;border:1px solid transparent;
border-radius:var(--radius-sm);padding-right:14px;
transition:background .16s var(--ease),border-color .16s var(--ease),box-shadow .16s var(--ease)}
.mail-input:focus-within{background:#fff;border-color:rgba(139,30,45,.28);
box-shadow:0 0 0 4px var(--accent-ring)}
.mail-input input{background:transparent;border:0;box-shadow:none;flex:1 1 auto;min-width:0}
.mail-input input:hover,.mail-input input:focus{background:transparent;box-shadow:none}
.mail-input .suffix{color:var(--muted);font-size:14px;white-space:nowrap;flex:0 0 auto}
.corner-mark{position:fixed;right:-60px;bottom:-60px;width:min(46vw,460px);
height:auto;opacity:.22;pointer-events:none;user-select:none;z-index:-1}
.narrow{max-width:760px;margin:0 auto}
.page-head{display:flex;justify-content:space-between;align-items:center;gap:16px;
flex-wrap:wrap;margin:4px 0 18px}
.hero{padding:64px 0 30px}
.hero .eyebrow{font-size:12.5px;color:var(--muted);letter-spacing:.16em;margin-bottom:14px;
text-transform:uppercase}
.hero-title{margin:0 0 20px;line-height:0}
.hero-title img{height:42px;width:auto;display:block}
.hero p{font-size:15.5px;color:var(--muted);max-width:560px;margin:0 0 36px;line-height:1.75}
.entries{display:grid;grid-template-columns:repeat(2,1fr);gap:18px}
@media(max-width:640px){.entries{grid-template-columns:1fr}.hero{padding:36px 0 18px}
.hero-title img{height:32px}}
.entry{display:block;background:var(--card);border-radius:var(--radius);padding:28px;
text-decoration:none;border:1px solid var(--line);box-shadow:var(--shadow-2);
transition:transform .18s var(--ease),box-shadow .18s var(--ease),border-color .18s var(--ease)}
.entry:hover{transform:translateY(-3px);border-color:rgba(18,18,22,.14);
box-shadow:0 2px 6px rgba(17,18,22,.05),0 18px 44px rgba(17,18,22,.09)}
.entry .t{font-size:19px;font-weight:600;margin-bottom:8px;letter-spacing:-.012em}
.entry .d{font-size:13.5px;color:var(--muted);line-height:1.62}
.entry .arrow{margin-top:22px;font-size:13px;color:var(--accent);font-weight:600}
.entry.primary{background:linear-gradient(150deg,#3a3a43 0%,#2f2f37 58%,#42262d 100%);
color:#fafafa;border-color:transparent}
.entry.primary .d{color:rgba(250,250,250,.72)}
.entry.primary .arrow{color:#fafafa}
.foot{font-size:12px;color:var(--muted);margin-top:36px}
"""


def page(title: str, body: str, header: str | None = None,
         org: str | None = None, wrap: bool = True) -> bytes:
    """整页外壳。全站题目栏统一；wrap=False 用于「侧边栏 + 内容区」布局。"""
    head_html = f"<b>{escape(header or SITE_TITLE)}</b>"
    org_html = f"<span class=\"org\">{escape(org)}</span>" if org else ""
    inner = f'<div class="wrap">{body}</div>' if wrap else body
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(title)}</title>
<link rel="icon" href="/favicon.ico" sizes="any">
<link rel="icon" type="image/png" href="/static/favicon.png">
<link rel="apple-touch-icon" href="/static/favicon.png">
<style>{font_face_css()}{CSS}</style></head>
<body><header>{head_html}{org_html}</header>
{inner}
<img class="corner-mark" src="/static/watermark.webp" alt="">
<div id="toastWrap"></div>
<div id="confirmBox" style="display:none;position:fixed;inset:0;z-index:210;
background:rgba(0,0,0,.45);align-items:center;justify-content:center;padding:20px">
  <div style="background:#fff;border-radius:16px;width:min(420px,92vw);padding:20px">
    <div id="confirmText" style="font-size:14px;line-height:1.6;margin-bottom:18px"></div>
    <div style="display:flex;justify-content:flex-end;gap:10px">
      <button type="button" class="btnlink light" onclick="closeConfirm()">取消</button>
      <button type="button" class="btnlink danger" onclick="runConfirm()">确定</button>
    </div>
  </div>
</div>
<script>
/* 悬浮消息条：页面顶部的提示统一以 toast 呈现 */
function showToast(text, kind) {{
  if (!text) return;
  const wrap = document.getElementById('toastWrap');
  if (!wrap) {{ return; }}
  const box = document.createElement('div');
  box.className = 'toast ' + (kind || 'ok');
  box.textContent = text;
  wrap.appendChild(box);
  requestAnimationFrame(() => box.classList.add('show'));
  const close = () => {{ box.classList.remove('show');
    setTimeout(() => box.remove(), 200); }};
  box.addEventListener('click', close);
  setTimeout(close, 4200);
}}
let confirmAction = null;
function askConfirm(text, action) {{
  confirmAction = action;
  document.getElementById('confirmText').textContent = text;
  document.getElementById('confirmBox').style.display = 'flex';
}}
function closeConfirm() {{
  document.getElementById('confirmBox').style.display = 'none';
  confirmAction = null;
}}
function runConfirm() {{
  const fn = confirmAction;
  closeConfirm();
  if (fn) fn();
}}
document.querySelectorAll('.flash').forEach(function (el) {{
  showToast((el.textContent || '').trim(), el.dataset.kind || 'ok');
  el.remove();
}});
/* 必填项统一加红色 *（对 label 紧邻的 required 控件生效） */
document.querySelectorAll('label').forEach(function (label) {{
  var field = label.nextElementSibling;
  if (field && field.matches && field.matches('input[required],select[required],textarea[required]')
      && !label.querySelector('.req')) {{
    var star = document.createElement('span');
    star.className = 'req';
    star.textContent = '*';
    label.prepend(star);
  }}
}});
</script>
</body></html>""".encode()


def home_page() -> bytes:
    body = """
<style>
.hhero{padding:54px 4px 22px}
.hhero .eyebrow{font-size:12.5px;letter-spacing:.18em;color:#8e8e93;margin-bottom:14px}
.hhero h1{font-size:44px;line-height:1.18;font-weight:400;letter-spacing:.01em;margin:0;
font-family:'FZXBS',"FZXiaoBiaoSong-B05S","FZXiaoBiaoSongJianTi","方正小标宋简体",
"FZXBSJW","STZhongsong","SimSun",serif;
color:#1c1c1e}
@media(max-width:640px){.hhero h1{font-size:29px}}
.hgrid{display:grid;grid-template-columns:1fr 34px 2fr;gap:14px;align-items:stretch}
@media(max-width:780px){.hgrid{grid-template-columns:1fr}.hdiv{display:none}}
.hpanel{display:flex;flex-direction:column;justify-content:space-between;
border-radius:22px;padding:26px 24px;text-decoration:none;color:#1c1c1e;
background:rgba(255,255,255,.72);backdrop-filter:blur(18px) saturate(160%);
-webkit-backdrop-filter:blur(18px) saturate(160%);
border:1px solid rgba(0,0,0,.06);
box-shadow:0 1px 2px rgba(0,0,0,.03),0 12px 32px rgba(0,0,0,.04);
transition:transform .2s ease,box-shadow .2s ease,background .2s ease}
.hpanel:hover{transform:translateY(-2px);
box-shadow:0 2px 6px rgba(0,0,0,.05),0 18px 44px rgba(0,0,0,.07);
background:rgba(255,255,255,.86)}
.hred{background:rgba(139,30,45,.07);border-color:rgba(139,30,45,.13)}
.hred:hover{background:rgba(139,30,45,.10)}
.hred .ht{color:#8b1e2d}
.hred .ha{color:#8b1e2d}
.hwide{grid-column:1 / -1}
.hright{display:flex;flex-direction:column;gap:14px}
.hrow{display:grid;grid-template-columns:1fr 1fr;gap:14px}
@media(max-width:780px){.hrow{grid-template-columns:1fr}.hwide{grid-column:auto}}
.ht{font-size:20px;font-weight:600;letter-spacing:-.01em}
.hd{font-size:13px;color:#6e6e73;line-height:1.65;margin-top:8px}
.ha{margin-top:22px;font-size:13px;font-weight:600;color:#8b1e2d}
.hdiv{display:flex;align-items:center;justify-content:center;position:relative}
.hdiv::before{content:"";position:absolute;top:6%;bottom:6%;width:1px;
background:linear-gradient(to bottom,transparent,rgba(0,0,0,.12),transparent)}
.hdiv span{position:relative;width:30px;height:30px;border-radius:50%;display:flex;
align-items:center;justify-content:center;font-size:20px;color:#8b1e2d;
background:rgba(255,255,255,.92);border:1px solid rgba(0,0,0,.07);
box-shadow:0 2px 8px rgba(0,0,0,.05)}
.hfoot{font-size:12.5px;color:#8e8e93;margin-top:26px;line-height:1.7}
</style>
<div class="hhero">
  <div class="eyebrow">STUDENT AFFAIRS · 学生事务</div>
  <h1>CampusDesk · 校园办公系统</h1>
</div>

<div class="hgrid">
  <a class="hpanel" href="/login">
    <div><div class="ht">内部人员登录</div></div>
    <div class="ha">去登陆 →</div>
  </a>

  <div class="hdiv" aria-hidden="true"><span>›</span></div>

  <div class="hright">
    <div class="hrow">
      <a class="hpanel hred" href="/apply">
        <div><div class="ht">申请请假单</div></div>
        <div class="ha">去申请 →</div>
      </a>
      <a class="hpanel hred" href="/cert/volunteer/apply">
        <div><div class="ht">开具志愿服务证明</div></div>
        <div class="ha">去申请 →</div>
      </a>
    </div>
    <a class="hpanel hwide" href="/query">
      <div>
        <div class="ht">查询凭证申请结果</div>
        <div class="hd">使用学校邮箱查询，仅支持<b>请假单</b>及<b>志愿服务证明</b>。</div>
      </div>
      <div class="ha">去查询 →</div>
    </a>
  </div>
</div>

<div class="hfoot">办公时间：工作日9:00-18:30　·　如遇问题请联系校园办公服务平台</div>"""
    return page("CampusDesk · 校园办公系统", body)


def index_page(account=None) -> bytes:
    colleges = "".join(f"<option>{escape(c)}</option>" for c in config.COLLEGES)
    account_email = escape((account["email"] or "")) if account else ""
    account_name = escape(account["display_name"] or "") if account else ""
    account_sid = escape(account["student_id"] or "") if account else ""
    form_style = "" if account else "display:none"
    auth_card = "" if account else """
<div class="card" id="authCard">
  <h2>验证学校邮箱</h2>
  <div class="row">
    <div><label>学号</label>
      <div class="mail-input">
        <input id="email" inputmode="numeric" maxlength="7" placeholder="9000021"
               autocomplete="off">
        <span class="suffix">@example.edu.cn</span>
      </div></div>
    <div style="flex:0 0 130px;align-self:flex-end">
      <button class="ghost" id="sendBtn">发送验证码</button></div>
  </div>
  <div class="row">
    <div><label>验证码</label><input id="code" inputmode="numeric" maxlength="6" placeholder="6 位数字"></div>
    <div style="flex:0 0 130px;align-self:flex-end"><button id="verifyBtn">验证</button></div>
  </div>
  <div class="hint" id="authMsg">只接受 @example.edu.cn 邮箱；验证码 10 分钟内有效。</div>
</div>
"""
    body = f"""
<div class="narrow">
<div style="margin-bottom:14px"><a href="{"/home" if account else "/"}" class="small"
style="text-decoration:none">← {"返回工作台" if account else "返回主页"}</a></div>
{auth_card}
<form class="card" id="form" style="{form_style}">
  <h2>填写申请单</h2>
  <div class="row">
    <div><label>姓名</label><input name="name" required maxlength="20" value="{account_name}"></div>
    <div><label>学号</label><input name="student_id" required pattern="\\d{{7}}"
      maxlength="7" inputmode="numeric" placeholder="9000021" value="{account_sid}"></div>
  </div>
  <label>学院</label>
  <select name="college" required><option value="">请选择</option>{colleges}</select>
  <label>申请事由（≤{config.REASON_MAX} 字，所有条目共用）</label>
  <input name="reason" required maxlength="{config.REASON_MAX}">

  <h2 style="margin-top:20px">请假条目</h2>
  <div class="table-wrap"><table><thead><tr><th>日期</th><th>起始节</th><th>结束节</th><th>课号</th>
  <th>课程名称</th><th>任课教师</th><th></th></tr></thead><tbody id="items"></tbody></table></div>
  <div style="margin-top:10px;display:flex;justify-content:flex-end">
    <button type="button" class="ghost" id="addItem">+ 添加条目</button></div>

  <div style="margin-top:18px"><button type="submit" id="submitBtn">提交申请</button></div>
  <label style="display:flex;gap:8px;align-items:center;margin-top:14px;color:var(--text);
    font-size:13.5px;font-weight:400">
    <input type="checkbox" id="notifyBox" checked style="width:auto">
    审批结果出来后发邮件通知我（学校邮箱加密保存）
  </label>
  <div class="hint">提交后立即生成请假单编号；审批通过后可用学校邮箱查询并下载 PDF。</div>
</form>

<div class="card" id="result" style="display:none">
  <h2>申请已提交</h2>
  <div>凭证号</div><div class="big mono" id="voucher"></div>
  <div class="warn" style="margin-top:8px">请妥善保存此编号，凭此编号下载请假单。</div>
  <div style="margin-top:14px" id="slips"></div>
  <div style="margin-top:18px"><a class="btnlink" href="/query">查询申请进度</a></div>
</div>

</div>

<script>
const REASON_MAX = {config.REASON_MAX};
const ACCOUNT_EMAIL = "{account_email}";
let verified = {str(account is not None).lower()};

document.getElementById('addItem').onclick = () => addRow();
function addRow(v={{}}) {{
  const tb = document.getElementById('items');
  const tr = document.createElement('tr');
  tr.innerHTML = `
    <td><input type="date" name="course_date" required value="${{v.course_date||''}}"></td>
    <td><input type="number" name="period_start" min="1" max="12" required style="width:70px" value="${{v.period_start||1}}"></td>
    <td><input type="number" name="period_end" min="1" max="12" required style="width:70px" value="${{v.period_end||2}}"></td>
    <td><input name="course_code" required maxlength="20" value="${{v.course_code||''}}"></td>
    <td><input name="course_name" required maxlength="40" value="${{v.course_name||''}}"></td>
    <td><input name="teacher" required maxlength="20" value="${{v.teacher||''}}"></td>
    <td><button type="button" class="small reject" onclick="this.closest('tr').remove()">删</button></td>`;
  tb.appendChild(tr);
}}
addRow();

async function api(path, data) {{
  const r = await fetch(path, {{method:'POST',headers:{{'Content-Type':'application/json'}},
    body:JSON.stringify(data)}});
  const j = await r.json().catch(()=>({{ok:false,error:'服务异常'}}));
  if (!r.ok || j.ok === false) throw new Error(j.error || '请求失败');
  return j;
}}

if (document.getElementById('sendBtn')) document.getElementById('sendBtn').onclick = async (e) => {{
  const email = (document.getElementById('email').value.trim() + '@example.edu.cn');
  const msg = document.getElementById('authMsg');
  e.target.disabled = true;
  try {{
    await api('/api/code', {{email}});
    msg.className = 'hint ok';
    msg.textContent = '验证码已发送，请检查收件箱（含垃圾箱）。';
  }} catch (err) {{
    msg.className = 'hint err'; msg.textContent = err.message;
  }} finally {{ setTimeout(()=>e.target.disabled=false, 30000); }}
}};

if (document.getElementById('verifyBtn')) document.getElementById('verifyBtn').onclick = async (e) => {{
  const email = (document.getElementById('email').value.trim() + '@example.edu.cn');
  const code = document.getElementById('code').value.trim();
  const msg = document.getElementById('authMsg');
  e.target.disabled = true;
  try {{
    await api('/api/verify', {{email, code}});
    verified = true;
    msg.className = 'hint ok'; msg.textContent = '邮箱已验证。';
    document.getElementById('form').style.display = 'block';
    document.getElementById('authCard').style.display = 'none';
  }} catch (err) {{
    msg.className = 'hint err'; msg.textContent = err.message;
  }} finally {{ e.target.disabled = false; }}
}};

document.getElementById('form').onsubmit = async (e) => {{
  e.preventDefault();
  const f = new FormData(e.target);
  const items = [...document.querySelectorAll('#items tr')].map(tr => ({{
    course_date: tr.querySelector('[name=course_date]').value,
    period_start: +tr.querySelector('[name=period_start]').value,
    period_end: +tr.querySelector('[name=period_end]').value,
    course_code: tr.querySelector('[name=course_code]').value.trim(),
    course_name: tr.querySelector('[name=course_name]').value.trim(),
    teacher: tr.querySelector('[name=teacher]').value.trim(),
  }}));
  const payload = {{
    name: f.get('name').trim(), student_id: f.get('student_id').trim(),
    college: f.get('college'), reason: f.get('reason').trim(), items,
    email: ACCOUNT_EMAIL || (document.getElementById('email').value.trim() + '@example.edu.cn'),
    notify: document.getElementById('notifyBox').checked,
  }};
  e.target.querySelector('#submitBtn').disabled = true;
  try {{
    const j = await api('/api/submit', payload);
    document.getElementById('form').style.display = 'none';
    document.getElementById('result').style.display = 'block';
    document.getElementById('voucher').textContent = j.voucher;
    document.getElementById('slips').innerHTML = j.items.map(i =>
      `<div class="pill">${{i.course_date}} 第${{i.period_start}}-${{i.period_end}}节</div>`).join(' ');
  }} catch (err) {{
    alert(err.message);
    e.target.querySelector('#submitBtn').disabled = false;
  }}
}};
</script>"""
    if account:
        return web_v2._shell("申请请假单", body, account, active="cert-apply")
    return page("申请请假单", body)


def query_page() -> bytes:
    """游客查询凭证：只验证一次学校邮箱，通过后进入结果页（请假单 + 志愿证明）。"""
    return page("查询凭证", """
<div class="narrow" style="max-width:560px">
<div style="margin-bottom:14px"><a href="/" class="small"
style="text-decoration:none">← 返回主页</a></div>
<div class="card" id="qcard">
  <h2>查询我的凭证</h2>
  <label>学号</label>
  <div style="display:flex;gap:10px;align-items:flex-start;flex-wrap:nowrap">
    <div class="mail-input" style="flex:1 1 auto;min-width:0">
      <input id="email" inputmode="numeric" maxlength="7" placeholder="9000021"
             autocomplete="off">
      <span class="suffix">@example.edu.cn</span>
    </div>
    <button class="ghost" id="sendBtn" type="button"
            style="flex:0 0 auto;white-space:nowrap">发送验证码</button>
  </div>
  <label>验证码</label>
  <input id="code" inputmode="numeric" maxlength="6" placeholder="6 位数字">
  <div style="margin-top:18px"><button id="goBtn" type="button">查询</button></div>
  <div class="hint" id="msg">验证开具申请时使用的学校邮箱，可同时查看该邮箱下的请假单与志愿服务证明。</div>
</div>
</div>
<script>
const msg = document.getElementById('msg');
document.getElementById('sendBtn').onclick = async (e) => {
  const email = (document.getElementById('email').value.trim() + '@example.edu.cn');
  e.target.disabled = true;
  try {
    const r = await fetch('/api/code', {method:'POST',
      headers:{'Content-Type':'application/json'}, body: JSON.stringify({email})});
    const j = await r.json();
    if (!r.ok || j.ok === false) throw new Error(j.error || '发送失败');
    msg.className = 'hint ok';
    msg.textContent = '验证码已发送，请检查收件箱（含垃圾箱）。';
  } catch (err) {
    msg.className = 'hint err'; msg.textContent = err.message;
  } finally { setTimeout(() => e.target.disabled = false, 30000); }
};
document.getElementById('goBtn').onclick = async (e) => {
  const email = (document.getElementById('email').value.trim() + '@example.edu.cn');
  const code = document.getElementById('code').value.trim();
  e.target.disabled = true;
  try {
    const r = await fetch('/api/verify', {method:'POST',
      headers:{'Content-Type':'application/json'}, body: JSON.stringify({email, code})});
    const j = await r.json();
    if (!r.ok || j.ok === false) throw new Error(j.error || '验证失败');
    location.href = '/query/results';
  } catch (err) {
    msg.className = 'hint err'; msg.textContent = err.message;
    e.target.disabled = false;
  }
};
</script>""")


def query_results_page(apps: list[dict], certs: list, email_hint: str) -> bytes:
    """验证一次邮箱后：左栏请假单、右栏志愿服务证明。"""
    if not apps:
        left = ("<div class='hint'>这个邮箱下还没有请假单。"
                "<br><br><a class='btnlink small' href='/apply'>去申请请假单</a></div>")
    else:
        blocks = []
        for app in apps:
            pills = " ".join(
                f"<span class='pill'>{escape(i['course_date'])} "
                f"第{i['period_start']}-{i['period_end']}节</span>" for i in app["items"])
            pill = {"approved": "已通过", "partial": "部分通过", "rejected": "已驳回",
                    "voided": "已作废"}.get(app["status"], "待审批")
            dl = ""
            if app.get("_token"):
                dl = (f"<div style='margin-top:14px'>"
                      f"<a class='btnlink small' href='/pdf/{app['_token']}'>下载请假单 PDF</a></div>")
            blocks.append(f"""
<div class="qitem">
  <div class="qline1">
    <span class="mono">{escape(app['voucher'])}</span>
    <span class="pill">{pill}</span>
  </div>
  <div class="qline2 hint">{escape(app['submitted_at'][:16])}　·　{escape(app['reason'])}　·　
    {len(app['items'])} 条 {dl}</div>
</div>""")
        left = "".join(blocks)

    if not certs:
        right = ("<div class='hint'>这个邮箱下还没有志愿服务证明。"
                 "<br><br><a class='btnlink small' href='/cert/volunteer/apply'>"
                 "去申请志愿服务证明</a></div>")
    else:
        rows = []
        for c in certs:
            try:
                payload = json.loads(c["payload"] or "{}")
            except Exception:  # noqa: BLE001
                payload = {}
            status = {"submitted": "待审批", "approved": "已通过",
                      "rejected": "已驳回"}.get(c["status"], c["status"])
            if c["status"] == "approved":
                op = (f"<a class='btnlink small' href='/cert/pdf/{escape(c['voucher'])}'>"
                      "下载 PDF</a>")
            else:
                op = "<span class='hint'>—</span>"
            rows.append(f"""<tr>
<td class="mono">{escape(c['voucher'])}</td>
<td>{escape(payload.get('service_date', ''))}</td>
<td>{escape(payload.get('activity_name', ''))}</td>
<td>{status}</td>
<td>{op}</td></tr>""")
        right = ("<div class='table-wrap'><table class='qtable'>"
                 "<thead><tr><th>凭证号</th><th>服务日期</th><th>服务项目</th>"
                 "<th>状态</th><th>操作</th></tr></thead>"
                 f"<tbody>{''.join(rows)}</tbody></table></div>")

    body = f"""
<div style="width:100%;max-width:none;padding:16px 24px 24px">
<div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:16px;
gap:12px;flex-wrap:wrap">
  <div class="small">{escape(email_hint)}</div>
  <div style="display:flex;gap:10px">
    <a href="/query/logout" class="btnlink small" style="text-decoration:none">换个邮箱</a>
    <a href="/" class="btnlink small ghost" style="text-decoration:none">返回主页</a>
  </div>
</div>
<div class="qcols">
  <div class="card qcard">
    <h2>请假单</h2>
    <div class="qscroll">{left}</div>
  </div>
  <div class="card qcard">
    <h2>志愿服务证明</h2>
    <div class="qscroll">{right}</div>
  </div>
</div>
<div class="hint">审批通常在 1 个工作日内完成，可稍后再来查看。</div>
</div>
<style>
.qcols{{display:grid;grid-template-columns:1fr 1fr;gap:16px;
height:calc(100vh - 210px);min-height:420px}}
@media(max-width:900px){{.qcols{{grid-template-columns:1fr;height:auto}}}}
.qcard{{display:flex;flex-direction:column;height:100%;margin-bottom:0}}
.qscroll{{flex:1 1 auto;overflow:auto;padding-right:6px}}
.qitem{{padding:10px 0;border-top:1px solid var(--line)}}
.qitem:first-child{{border-top:0;padding-top:0}}
.qline1{{display:flex;justify-content:space-between;align-items:center;gap:10px}}
.qline2{{margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}}
.qline2 .btnlink{{margin-left:6px}}
.qtable{{table-layout:fixed;width:100%}}
.qtable th:nth-child(1){{width:24%}}
.qtable th:nth-child(2){{width:16%}}
.qtable th:nth-child(3){{width:28%}}
.qtable th:nth-child(4){{width:12%}}
.qtable th:nth-child(5){{width:20%}}
.qtable td{{vertical-align:middle;word-break:break-all}}
.qtable td:nth-child(2),.qtable td:nth-child(4),.qtable td:nth-child(5){{white-space:nowrap}}
</style>"""
    return page("我的凭证", body, wrap=False)


def render_result(app: dict) -> str:
    status_map = {"submitted": "待审批", "approved": "已通过", "partial": "部分通过",
                  "rejected": "已驳回", "voided": "已作废"}
    rows = "".join(
        f"<tr><td>{escape(i['course_date'])} 第{i['period_start']}-{i['period_end']}节</td>"
        f"<td>{escape(i['course_name'])}</td>"
        f"<td>{escape({'pending': '待审批', 'approved': '已通过', 'rejected': '未通过'}.get(i['status'], i['status']))}"
        f"{'（' + escape(i['reject_reason']) + '）' if i.get('reject_reason') else ''}</td></tr>"
        for i in app["items"])
    html = (f"<h2>状态：{status_map.get(app['status'], app['status'])}</h2>"
            f"<div class='hint'>提交时间 {escape(app['submitted_at'])}</div>"
            f"<table style='margin-top:10px'><thead><tr>"
            f"<th>时间</th><th>课程</th><th>结果</th></tr></thead><tbody>{rows}</tbody></table>")
    if app["status"] in ("approved", "partial") and any(
            i["status"] == "approved" for i in app["items"]):
        html += (f"<div style='margin-top:16px'>"
                 f"<a class='btnlink' href='/pdf/{app['_token']}'>下载请假单 PDF</a></div>")
    return html


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "CampusDesk/0.1"

    # -- 基础工具 ----------------------------------------------------
    def log_message(self, fmt, *args):
        print(f"[{datetime.now():%H:%M:%S}] {self.client_ip()} {fmt % args}", flush=True)

    def client_ip(self) -> str:
        fwd = self.headers.get("X-Forwarded-For", "")
        return (fwd.split(",")[0].strip() if fwd else self.client_address[0])

    def body_json(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 400_000:
            return {}
        try:
            return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception:
            return {}

    def cookies(self) -> dict:
        out = {}
        raw = self.headers.get("Cookie", "")
        for part in raw.split(";"):
            if "=" in part:
                k, v = part.split("=", 1)
                out[k.strip()] = v.strip()
        return out

    def send(self, status: int, body: bytes, ctype: str, headers: dict | None = None):
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "same-origin")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def html(self, body: bytes, status: int = 200, headers: dict | None = None):
        h = {"Cache-Control": "no-store"}
        h.update(headers or {})
        self.send(status, body, "text/html; charset=utf-8", h)

    def json(self, obj: dict, status: int = 200, headers: dict | None = None):
        self.send(status, json.dumps(obj, ensure_ascii=False).encode(),
                  "application/json; charset=utf-8", headers)

    def fail(self, msg: str, status: int = 400):
        self.json({"ok": False, "error": msg}, status)

    def redirect(self, to: str, headers: dict | None = None):
        h = {"Location": to, "Cache-Control": "no-store"}
        h.update(headers or {})
        self.send_response(303)
        for k, v in h.items():
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def paused_response(self):
        self.html(page("服务已冻结", """
<div class="card" style="max-width:560px">
  <h2>服务暂时冻结</h2>
  <div class="hint">站点已进入安全冻结状态，全部访问已停止。请联系管理员恢复。</div>
</div>"""), 503)

    def body_form(self) -> dict:
        n = int(self.headers.get("Content-Length") or 0)
        if n <= 0 or n > 100_000:
            return {}
        raw = self.rfile.read(n).decode("utf-8", "ignore")
        return {k: v[0] for k, v in parse_qs(raw).items()}

    def cookie_secure(self) -> str:
        return "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""

    # -- 路由 --------------------------------------------------------
    def do_GET(self):
        try:
            return self._get_dispatch()
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            try:
                self.send(500, b"<h1>500</h1><p>\xe6\x9c\x8d\xe5\x8a\xa1\xe5\x86\x85\xe9\x83\xa8\xe9\x94\x99\xe8\xaf\xaf</p>",
                          "text/html; charset=utf-8")
            except Exception:  # noqa: BLE001
                pass
            return

    def _get_dispatch(self):
        path = urlparse(self.path).path
        if path != "/health" and is_paused():
            return self.paused_response()
        if path == "/health":
            return self.send(200, b"ok", "text/plain")
        if web_v2.handle(self, path, "GET"):
            return
        if web_certs.handle(self, path, "GET"):
            return

        if web_census.handle(self, path, "GET"):
            return


        if web_expenses.handle(self, path, "GET"):
            return



        if web_review.handle(self, path, "GET"):
            return




        if web_projects.handle(self, path, "GET"):
            return
        if web_minutes.handle(self, path, "GET"):
            return
        if web_workcal.handle(self, path, "GET"):
            return
        if web_drive.handle(self, path, "GET"):
            return
        if web_stats.handle(self, path, "GET"):
            return
        if path == "/static/title.png":
            f = ROOT / "assets" / "title.png"
            if f.exists():
                return self.send(200, f.read_bytes(), "image/png",
                                 {"Cache-Control": "public, max-age=86400"})
            return self.send(404, b"not found", "text/plain")
        if path == "/favicon.ico":
            f = ROOT / "assets" / "favicon.ico"
            if f.exists():
                return self.send(200, f.read_bytes(), "image/x-icon",
                                 {"Cache-Control": "public, max-age=604800"})
            return self.send(404, b"not found", "text/plain")
        if path == "/static/favicon.png":
            f = ROOT / "assets" / "favicon-192.png"
            if f.exists():
                return self.send(200, f.read_bytes(), "image/png",
                                 {"Cache-Control": "public, max-age=604800"})
            return self.send(404, b"not found", "text/plain")
        if path == "/static/watermark.webp":
            f = ROOT / "assets" / "watermark.webp"
            if f.exists():
                return self.send(200, f.read_bytes(), "image/webp",
                                 {"Cache-Control": "public, max-age=86400"})
            return self.send(404, b"not found", "text/plain")
        if path.startswith("/static/fonts/"):
            name = path.rsplit("/", 1)[-1]
            if not re.match(r"^[A-Za-z0-9_.-]+$", name):
                return self.send(404, b"not found", "text/plain")
            f = FONT_DIR / name
            if not f.exists():
                return self.send(404, b"not found", "text/plain")
            mime = {"woff2": "font/woff2", "ttf": "font/ttf",
                    "otf": "font/otf"}.get(f.suffix.lstrip(".").lower(),
                                           "application/octet-stream")
            return self.send(200, f.read_bytes(), mime,
                             {"Cache-Control": "public, max-age=86400"})
        if path.startswith("/admin"):
            # 独立请假单后台已下线，旧书签统一回到「证明审批 → 请假单审批」
            return self.redirect("/review/certs?type=leave")
        if path == "/":
            return self.html(home_page())
        if path == "/apply":
            return self.html(index_page(web_v2.current_account(self)))
        if path == "/query":
            return self.html(query_page())
        if path == "/query/results":
            return self.query_results()
        if path == "/query/logout":
            return self.redirect("/query", {"Set-Cookie": "vs=; Path=/; Max-Age=0"})
        if path.startswith("/my/leave/") and path.endswith("/pdf"):
            return self.my_leave_pdf(path)
        if path.startswith("/pdf/"):
            return self.download_pdf(path.rsplit("/", 1)[-1])
        return self.html(page("404", "<div class='card'>页面不存在</div>"), 404)

    def do_HEAD(self):
        # 复用 GET 路由；send() 会自动省略响应体
        self.do_GET()

    def do_POST(self):
        try:
            return self._post_dispatch()
        except (BrokenPipeError, ConnectionResetError):
            return
        except Exception:  # noqa: BLE001
            traceback.print_exc()
            try:
                self.send(500, b"<h1>500</h1><p>\xe6\x9c\x8d\xe5\x8a\xa1\xe5\x86\x85\xe9\x83\xa8\xe9\x94\x99\xe8\xaf\xaf</p>",
                          "text/html; charset=utf-8")
            except Exception:  # noqa: BLE001
                pass
            return

    def _post_dispatch(self):
        path = urlparse(self.path).path
        if is_paused():
            return self.paused_response()
        if web_v2.handle(self, path, "POST"):
            return
        if web_certs.handle(self, path, "POST"):
            return

        if web_census.handle(self, path, "POST"):
            return


        if web_expenses.handle(self, path, "POST"):
            return



        if web_review.handle(self, path, "POST"):
            return




        if web_projects.handle(self, path, "POST"):
            return
        if web_minutes.handle(self, path, "POST"):
            return
        if web_workcal.handle(self, path, "POST"):
            return
        if web_drive.handle(self, path, "POST"):
            return
        if path.startswith("/admin"):
            # 独立请假单后台已下线：审批动作统一走 /api/review/leave/…
            return self.fail("接口不存在", 404)
        routes = {
            "/api/code": self.api_code,
            "/api/verify": self.api_verify,
            "/api/submit": self.api_submit,
            "/api/query": self.api_query,
        }
        fn = routes.get(path)
        if not fn:
            return self.fail("接口不存在", 404)
        try:
            fn()
        except ValidationError as e:
            self.fail(str(e))
        except Exception as e:  # noqa: BLE001
            print("ERROR", repr(e), flush=True)
            self.fail("服务内部错误，请稍后再试", 500)

    # -- API ---------------------------------------------------------
    def api_code(self):
        data = self.body_json()
        email = normalize_email(data.get("email", ""))
        if not valid_student_email(email):
            return self.fail("请输入 7 位学号")
        ip = self.client_ip()
        if not rate_ok(f"ip:{ip}", 10, 3600):
            return self.fail("请求过于频繁，请稍后再试", 429)
        if not rate_ok(f"mail:{email}", 1, 60):
            return self.fail("验证码已发送，请 60 秒后再试", 429)

        code = f"{secrets.randbelow(1_000_000):06d}"
        email_hmac = hmac.new(KEY, email.encode(), hashlib.sha256).hexdigest()
        code_hmac = hmac.new(KEY, f"{email_hmac}:{code}".encode(), hashlib.sha256).hexdigest()
        now = datetime.now()
        with db.tx() as conn:
            conn.execute(
                "INSERT INTO verify_code(email_hmac, code_hmac, expires_at, created_at, ip)"
                " VALUES(?,?,?,?,?)",
                (email_hmac, code_hmac,
                 (now.timestamp() + 600), now.strftime("%Y-%m-%d %H:%M:%S"), ip))
        try:
            mailer.send_code(email, code)
        except Exception as e:  # noqa: BLE001
            print("MAIL FAIL", repr(e), flush=True)
            return self.fail("验证码发送失败，请联系学生事务中心", 502)
        self.json({"ok": True})

    def api_verify(self):
        data = self.body_json()
        email = normalize_email(data.get("email", ""))
        code = (data.get("code") or "").strip()
        if not valid_student_email(email):
            return self.fail("请输入 7 位学号")
        if not code:
            return self.fail("请输入验证码")
        email_hmac = hmac.new(KEY, email.encode(), hashlib.sha256).hexdigest()
        code_hmac = hmac.new(KEY, f"{email_hmac}:{code}".encode(), hashlib.sha256).hexdigest()
        with db.tx() as conn:
            row = conn.execute(
                "SELECT * FROM verify_code WHERE email_hmac=? AND used=0 AND purpose='apply'"
                " ORDER BY id DESC LIMIT 1", (email_hmac,)).fetchone()
            if not row:
                return self.fail("请先获取验证码")
            if float(row["expires_at"]) < time.time():
                return self.fail("验证码已过期，请重新获取")
            if row["attempts"] >= 5:
                return self.fail("尝试次数过多，请重新获取验证码")
            if not hmac.compare_digest(row["code_hmac"], code_hmac):
                conn.execute("UPDATE verify_code SET attempts=attempts+1 WHERE id=?", (row["id"],))
                return self.fail("验证码不正确")
            conn.execute("UPDATE verify_code SET used=1 WHERE id=?", (row["id"],))

        token = signer.dumps({"e": email_hmac, "m": seal(KEY, email),
                              "exp": time.time() + 3600})
        out = {"ok": True}
        # 注册页验证邮箱成功后进入注册状态页（待审批 → 已提交；
        # 已通过 → 你已拥有内部账号；已驳回 → 回到可重填的表单）。
        if (data.get("next") or "") == "register":
            out["redirect"] = "/register/submitted"
        self.json(out, 200, {
            "Set-Cookie": f"vs={token}; Path=/; HttpOnly; SameSite=Lax;"
                          f" Max-Age=3600{self.cookie_secure()}"})

    def api_submit(self):
        data = self.body_json()
        account = web_v2.current_account(self)
        sess = signer.loads(self.cookies().get("vs", ""))
        if account:
            # 已登录：用账号邮箱提交，不再要求验证码
            email = account["email"]
            email_hmac = hmac.new(KEY, email.encode(), hashlib.sha256).hexdigest()
        else:
            if not sess:
                return self.fail("请先验证学校邮箱（会话已过期，请重新验证）", 401)
            email = normalize_email(data.get("email", ""))
            if email:
                if hmac.new(KEY, email.encode(), hashlib.sha256).hexdigest() != sess["e"]:
                    return self.fail("学号与验证时不一致，请重新验证", 400)
            email_hmac = sess["e"]
        notify = data.get("notify", True) not in (False, "false", 0, "0")
        email_enc = seal(KEY, email) if (email and notify) else None

        app = create_application(
            db, codec,
            name=data.get("name", ""), student_id=data.get("student_id", ""),
            college=data.get("college", ""), reason=data.get("reason", ""),
            email_hmac=email_hmac, email_enc=email_enc,
            items=data.get("items") or [],
            ip=self.client_ip(), ua=self.headers.get("User-Agent", "")[:200])
        self.json({"ok": True, **{k: app[k] for k in ("voucher", "submitted_at")},
                   "items": [{k: i[k] for k in ("slip_no", "course_date",
                                                 "period_start", "period_end")}
                             for i in app["items"]]})

    def api_query(self):
        ip = self.client_ip()
        if not rate_ok(f"q:{ip}", 30, 3600):
            return self.fail("查询过于频繁，请稍后再试", 429)
        data = self.body_json()
        voucher = (data.get("voucher") or "").strip().upper().replace(" ", "")
        sid = (data.get("student_id") or "").strip()
        if not voucher or not sid:
            return self.fail("请填写凭证号和学号")
        if codec.check(voucher) is None:
            self.log_query(None, "invalid", ip)
            return self.fail("凭证号或学号不正确", 404)

        with db.connect() as conn:
            row = conn.execute("SELECT * FROM application WHERE voucher=?", (voucher,)).fetchone()
            if not row or row["student_id"] != sid:
                self.log_query(None, "mismatch", ip)
                return self.fail("凭证号或学号不正确", 404)
            items = [dict(r) for r in conn.execute(
                "SELECT * FROM item WHERE application_id=? ORDER BY seq", (row["id"],))]

        app = dict(row)
        app["items"] = items
        if any(i["status"] == "approved" for i in items) and app["status"] != "voided":
            token = secrets.token_urlsafe(16)
            _pdf_tokens[token] = [app["id"], time.time() + 1800, 0]
            app["_token"] = token
        self.log_query(app["id"], "view", ip)
        self.json({"ok": True, "html": render_result(app)})

    def my_leave_pdf(self, path: str):
        """登录用户在「查看我的凭证」里直接下载请假单，不再验证邮箱。"""
        account = web_v2.current_account(self)
        if not account:
            return self.redirect("/login")
        try:
            app_id = int(path.strip("/").split("/")[2])
        except (IndexError, ValueError):
            return self.html(page("404", "<div class='card'>申请不存在</div>"), 404)
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM application WHERE id=?",
                               (app_id,)).fetchone()
        if not row:
            return self.html(page("404", "<div class='card'>申请不存在</div>"), 404)
        email_hmac = hmac.new(KEY, (account["email"] or "").encode(),
                              hashlib.sha256).hexdigest()
        if (row["email_hmac"] != email_hmac
                and row["student_id"] != (account["student_id"] or "")):
            return self.html(page("403", "<div class='card'>无权下载该请假单</div>"), 403)
        pdf, _ = leaves.ensure_pdf(db, app_id)
        if not pdf:
            return self.html(page("无可用单据", "<div class='card'>请等待审批通过</div>"), 404)
        self.send(200, pdf.read_bytes(), "application/pdf", {
            "Content-Disposition": f'attachment; filename="leave-{app_id}.pdf"',
            "Cache-Control": "no-store"})

    def query_results(self):
        sess = signer.loads(self.cookies().get("vs", ""))
        if not sess:
            return self.redirect("/query")
        email = ""
        if sess.get("m"):
            try:
                email = open_seal(KEY, sess["m"])
            except Exception:  # noqa: BLE001
                email = ""
        with db.connect() as conn:
            apps = [dict(r) for r in conn.execute(
                "SELECT * FROM application WHERE email_hmac=? ORDER BY id DESC LIMIT 50",
                (sess["e"],))]
            for app in apps:
                app["items"] = [dict(r) for r in conn.execute(
                    "SELECT * FROM item WHERE application_id=? ORDER BY seq", (app["id"],))]
            certs = []
            if email:
                certs = conn.execute(
                    "SELECT * FROM certificate WHERE email=? AND kind=?"
                    " ORDER BY id DESC LIMIT 50",
                    (email, "volunteer")).fetchall()
        for app in apps:
            if any(i["status"] == "approved" for i in app["items"]) and app["status"] != "voided":
                token = secrets.token_urlsafe(16)
                _pdf_tokens[token] = [app["id"], time.time() + 1800, 0]
                app["_token"] = token
        self.html(query_results_page(
            apps, certs,
            f"已验证学校邮箱 · 请假单 {len(apps)} 条 · 志愿服务证明 {len(certs)} 条"))

    def download_pdf(self, token: str):
        ent = _pdf_tokens.get(token)
        if not ent or ent[1] < time.time():
            return self.html(page("链接失效", "<div class='card'>"
                                  "下载链接已过期，请重新查询。</div>"), 410)
        app_id = ent[0]
        path, _ = leaves.ensure_pdf(db, app_id)
        if not path:
            return self.html(page("无可用单据", "<div class='card'>没有可下载的单据。</div>"), 404)
        ent[2] += 1
        data = path.read_bytes()
        leaves.log_query(db, app_id, f"download#{ent[2]}", self.client_ip(),
                         action="download", ua=self.headers.get("User-Agent", ""))
        self.send(200, data, "application/pdf", {
            "Content-Disposition": f'attachment; filename="leave-{app_id}.pdf"',
            "Cache-Control": "no-store"})

    def log_query(self, app_id, result, ip, action="query"):
        leaves.log_query(db, app_id, result, ip, action=action,
                         ua=self.headers.get("User-Agent", ""))


# v2 路由挂载：账号登录 / 个人信息 / 登录后首页。放在 Handler 之后注入依赖，
# 避免与 server 的模块级对象形成循环导入。
from . import web_v2  # noqa: E402
from . import web_certs  # noqa: E402
from . import web_census  # noqa: E402
from . import web_expenses  # noqa: E402
from . import web_drive  # noqa: E402
from . import web_workcal  # noqa: E402
from . import web_minutes  # noqa: E402
from . import web_review  # noqa: E402
from . import web_projects  # noqa: E402
from . import web_stats  # noqa: E402

web_v2.init(db=db, signer=signer, key=KEY, page=page, rate_ok=rate_ok)
web_certs.init = None  # web_certs 通过 web_v2 取依赖，这里只是显式声明挂载点


def main():
    port = int(os.environ.get("PORT", "8080"))
    srv = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    print(f"listening on 127.0.0.1:{port}  mail_mode={'dev' if mailer.is_dev() else 'smtp'}",
          flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
