"""部门云盘：页面与接口。

- `/drive`：云盘首页，列出能进入的部门（主席团/root 六个，其他人一个）；
- `/drive/<dept_code>`：某个部门的文件浏览（`?folder=<id>` 进入子文件夹）；
- `/drive/file/<id>`：预览 / 下载单个文件（`?download=1` 强制下载）；
- `/drive/zip?dept=&ids=1,2`：批量下载（文件夹递归打包）；
- `/api/drive/{folder,upload,move,delete}`：新建文件夹、上传、拖动、删除。

不限文件格式，按部门限制云盘总容量（`config.DRIVE_QUOTA_BYTES`）。
接入方式同其它 v2 模块：server.py 在 do_GET/do_POST 里调用 handle()。
"""

from __future__ import annotations

import json
import traceback
from datetime import datetime
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

from . import config, drive, preview, uploads, web_v2, workcal
from .service import ValidationError

UPLOAD_MAX_FILES = 20


def _db():
    return web_v2._db


def _esc(s) -> str:
    return web_v2._esc(s)


def _js(text) -> str:
    """把文本安全地嵌进 onclick 里的 JS 字符串（先 JSON 编码，再做 HTML 转义）。"""
    return _esc(json.dumps(str(text), ensure_ascii=False))


def _shell(title, body, account=None, **kw):
    return web_v2._shell(title, body, account, **kw)


def _size_text(n) -> str:
    return drive.fmt_bytes(n) if n else "—"


_KIND_LABEL = {
    ".doc": ("DOC", "doc"), ".docx": ("DOC", "doc"), ".wps": ("DOC", "doc"),
    ".xls": ("XLS", "xls"), ".xlsx": ("XLS", "xls"), ".et": ("XLS", "xls"),
    ".csv": ("CSV", "xls"),
    ".ppt": ("PPT", "ppt"), ".pptx": ("PPT", "ppt"), ".dps": ("PPT", "ppt"),
    ".pdf": ("PDF", "pdf"),
    ".txt": ("TXT", "txt"), ".md": ("MD", "txt"), ".rtf": ("RTF", "txt"),
    ".odt": ("ODT", "doc"), ".ods": ("ODS", "xls"), ".odp": ("ODP", "ppt"),
    ".zip": ("ZIP", "zip"), ".rar": ("RAR", "zip"), ".7z": ("7Z", "zip"),
    ".jpg": ("IMG", "img"), ".jpeg": ("IMG", "img"), ".png": ("IMG", "img"),
    ".gif": ("IMG", "img"), ".webp": ("IMG", "img"), ".bmp": ("IMG", "img"),
}


def _kind_badge(name: str) -> tuple[str, str]:
    ext = Path(name).suffix.lower()
    return _KIND_LABEL.get(ext, ((ext.lstrip(".").upper() or "FILE")[:4], "txt"))


def _file_url(item) -> str:
    return f"/drive/file/{item['id']}"


def _attachment(name: str) -> str:
    ascii_name = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "._-")
                         else "_" for ch in name)
    return f'attachment; filename="{ascii_name}"; filename*=UTF-8\'\'{quote(name)}'


_PREVIEW_MIME = {"image/jpeg", "image/png", "image/gif", "image/webp",
                 "image/bmp", "application/pdf"}


# ---------------------------------------------------------------- 首页

def index_page(account) -> bytes:
    depts = drive.accessible_depts(account)
    if not depts:
        return _shell("部门云盘", """
<div class="page-head"><div><h2 style="margin:0 0 4px">部门云盘</h2>
  <div class="hint">存放各部门的共享文件。</div></div></div>
<div class="card">
  <h2>还没有部门</h2>
  <div class="hint">当前账号没有分配部门，无法使用部门云盘。如需调整，请在「编辑个人信息」里提交部门变更申请，
    审批通过后再回来。</div>
</div>""", account, active="drive")

    stats = drive.all_stats(_db())
    limit = config.DRIVE_QUOTA_BYTES
    cards = []
    for d in depts:
        s = stats.get(d["code"], {"folders": 0, "files": 0, "bytes": 0})
        pct = min(100, round(s["bytes"] * 100 / limit)) if limit else 0
        cards.append(f"""
  <a class="dcard" href="/drive/{_esc(d['code'])}">
    <div class="dcard-icon">{_FOLDER_SVG}</div>
    <div class="dcard-main">
      <div class="dcard-name">{_esc(d['short'])}<span class="dcard-full">{_esc(d['full'])}</span></div>
      <div class="dcard-meta">{s['folders']} 个文件夹 · {s['files']} 个文件</div>
      <div class="dbar"><i style="width:{pct}%"></i></div>
      <div class="dcard-meta">已用 {drive.fmt_bytes(s['bytes'])} / {drive.fmt_bytes(limit)}</div>
    </div>
    <div class="dcard-arrow">›</div>
  </a>""")

    return _shell("部门云盘", f"""
<div class="page-head">
  <div>
    <h2 style="margin:0 0 4px">部门云盘</h2>
    <div class="hint">支持任意格式文件，每个部门总量限额为{drive.fmt_bytes(limit).replace(" ", "")}。
      若要删除请联系部门管理人员或主席团成员。</div>
  </div>
</div>
<div class="dgrid">{''.join(cards)}</div>
<style>
.dgrid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(320px,1fr));gap:16px}}
.dcard{{display:flex;align-items:center;gap:14px;background:#fff;border:1px solid var(--line);
border-radius:16px;padding:18px 18px 16px 16px;text-decoration:none;color:var(--text);
box-shadow:var(--shadow-1);transition:transform .15s var(--ease),box-shadow .15s var(--ease),
border-color .15s var(--ease)}}
.dcard:hover{{transform:translateY(-2px);border-color:rgba(26,26,31,.14);
box-shadow:0 8px 24px rgba(24,24,28,.08)}}
.dcard-icon{{flex:0 0 auto;width:46px;height:38px;color:#e8b64c;display:flex;align-items:center}}
.dcard-icon svg{{width:46px;height:38px}}
.dcard-main{{flex:1 1 auto;min-width:0}}
.dcard-name{{font-size:15.5px;font-weight:600;display:flex;align-items:baseline;gap:8px;
flex-wrap:wrap}}
.dcard-full{{font-size:12px;color:var(--muted);font-weight:400}}
.dcard-meta{{font-size:12.5px;color:var(--muted);margin-top:5px}}
.dbar{{height:4px;border-radius:999px;background:#f0f0f3;margin-top:8px;overflow:hidden}}
.dbar i{{display:block;height:100%;background:var(--accent);border-radius:999px}}
.dcard-arrow{{flex:0 0 auto;color:var(--muted-2);font-size:22px;line-height:1}}
</style>""", account, active="drive")


# ---------------------------------------------------------------- 部门浏览

def dept_page(account, dept, parent_id: int | None) -> bytes:
    db = _db()
    code = dept["code"]
    items = drive.list_items(db, code, parent_id)
    trail = drive.breadcrumb(db, code, parent_id)
    can_delete = drive.can_delete(account, code)
    depts = drive.accessible_depts(account)
    st = drive.stats(db, code)
    q = drive.quota(db, code)
    pct = min(100, round(q["used"] * 100 / q["limit"])) if q["limit"] else 0

    dept_links = "".join(
        f"<a class=\"{'on' if d['code'] == code else ''}\" href=\"/drive/{_esc(d['code'])}\">"
        f"<span class='dshort'>{_esc(d['short'])}</span>"
        f"<span class='dfull'>{_esc(d['full'])}</span></a>"
        for d in depts)

    crumbs = [f"<a class='crumb-item dropzone' data-parent='' href='/drive/{_esc(code)}'>"
              f"{_esc(dept['short'])}</a>"]
    for i, node in enumerate(trail):
        last = i == len(trail) - 1
        label = _esc(node["name"])
        if last:
            crumbs.append(f"<span class='crumb-item current'>{label}</span>")
        else:
            crumbs.append(
                f"<a class='crumb-item dropzone' data-parent='{node['id']}'"
                f" href='/drive/{_esc(code)}?folder={node['id']}'>{label}</a>")

    rows = []
    for it in items:
        is_folder = it["kind"] == drive.FOLDER
        if is_folder:
            href = f"/drive/{_esc(code)}?folder={it['id']}"
            icon = f"<span class='dl-icon'>{_FOLDER_SVG}</span>"
            size = "—"
            name_attr = ""
            ops = []
        else:
            href = _file_url(it)
            label, cls = _kind_badge(it["name"])
            icon = f"<span class='dfile df-{cls}'>{_esc(label)}</span>"
            size = _size_text(it["size"])
            name_attr = (f" onclick=\"preview({it['id']}, {_js(it['name'])});"
                         f" return false;\"")
            ops = [f"<a class='small dbtn' href='{href}?download=1' download>下载</a>"]
        ops.append(
            f"<button type='button' class='small dbtn'"
            f" onclick=\"renameItem({it['id']}, {_js(it['name'])},"
            f" {'true' if is_folder else 'false'})\">重命名</button>")
        if can_delete:
            ops.append(
                f"<button type='button' class='small reject'"
                f" onclick=\"delItem({it['id']}, {_js(it['name'])},"
                f" {'true' if is_folder else 'false'})\">删除</button>")
        rows.append(f"""
<tr class="drow{' is-folder' if is_folder else ''}" draggable="true"
    data-id="{it['id']}" data-kind="{it['kind']}"
    data-parent="{it['parent_id'] or ''}" data-name="{_esc(it['name'])}"
    data-size="{it['size'] if not is_folder else 0}">
  <td class="pickcol"><input type="checkbox" class="pick" value="{it['id']}"></td>
  <td class="dname"><a class="dlink" href="{href}"{name_attr}>{icon}
    <span class="dtext">{_esc(it['name'])}</span></a></td>
  <td class="dsize">{size}</td>
  <td class="dtime">{_esc(it['created_at'])}</td>
  <td class="dwho">{_esc(it['created_by'])}</td>
  <td class="dops">{''.join(ops) if ops else "<span class='hint'>—</span>"}</td>
</tr>""")

    body_rows = "".join(rows) or (
        "<tr><td colspan='6' class='dempty'>这个文件夹还是空的：点右上角「上传文件」"
        "或先「新建文件夹」整理一下吧。</td></tr>")

    return _shell(f"部门云盘 · {dept['short']}", f"""
<div class="drive-head">
  <div class="crumbs">
    <a class="crumb-root" href="/drive">部门云盘</a>
    <span class="crumb-sep">/</span>{''.join(crumbs)}
  </div>
  <div class="drive-actions">
    <input id="driveSearch" type="search" placeholder="搜索当前目录" autocomplete="off">
    <button type="button" class="btnlink small light" id="batchBtn" onclick="downloadPicked()"
      disabled>下载所选</button>
    <button type="button" class="btnlink small light" onclick="newFolder()">新建文件夹</button>
    <button type="button" class="btnlink small light" onclick="pickFolder()">上传文件夹</button>
    <button type="button" class="btnlink small" id="uploadBtn" onclick="pickFiles()">上传文件</button>
    <input id="filePicker" type="file" multiple hidden>
    <input id="dirPicker" type="file" webkitdirectory directory multiple hidden>
  </div>
</div>
<div class="drive">
  <aside class="drive-side">
    <div class="side-cap">部门</div>
    {dept_links}
    <a class="side-entry" href="/drive/{_esc(code)}/calendar">📅 工作日历</a>
    <div class="side-entry-note">当前学期：{_esc(workcal.term_short(*workcal.current_term()))}</div>
    <div class="side-stat">
      <div class="dbar"><i style="width:{pct}%"></i></div>
      <div style="margin-top:8px">{st['folders']} 个文件夹 · {st['files']} 个文件<br>
      已用 {drive.fmt_bytes(q['used'])} / {drive.fmt_bytes(q['limit'])}</div>
    </div>
  </aside>
  <section class="drive-main">
    <div class="table-wrap">
      <table class="dtable">
        <thead><tr>
          <th class="pickcol"><input type="checkbox" id="pickAll"></th>
          <th>名称</th><th style="width:100px">大小</th>
          <th style="width:165px">修改时间</th><th style="width:105px">上传人</th>
          <th style="width:{'240px' if can_delete else '180px'}">操作</th></tr></thead>
        <tbody>{body_rows}</tbody>
      </table>
    </div>
    <div class="drive-foot">
      <span id="driveCount">共 {len(items)} 项</span>
      <span class="hint" id="uploadMsg">不限文件格式；单文件不超过 20 MB，每个部门总量 {drive.fmt_bytes(q['limit'])}。
        点文件名可预览（Office 文档首次预览需转换，稍等几秒），拖动文件到文件夹即可归类。</span>
    </div>
  </section>
</div>

<div id="folderModal" class="dmodal" style="display:none">
  <div class="dmodal-card">
    <h2 style="margin:0 0 6px">新建文件夹</h2>
    <div class="hint" style="margin:0 0 14px">名称不超过 {config.DRIVE_NAME_MAX} 个字符，不能包含 / \\ : * ? " &lt; &gt; |</div>
    <input id="folderName" maxlength="{config.DRIVE_NAME_MAX}" placeholder="例如：2026 年部门资料">
    <div class="dmodal-ops">
      <button type="button" class="btnlink small light" onclick="closeFolder()">取消</button>
      <button type="button" class="btnlink small" onclick="createFolder()">创建</button>
    </div>
  </div>
</div>

<div id="renameModal" class="dmodal" style="display:none">
  <div class="dmodal-card">
    <h2 style="margin:0 0 6px">重命名</h2>
    <div class="hint" style="margin:0 0 14px">名称不超过 {config.DRIVE_NAME_MAX} 个字符，不能包含 / \\ : * ? " &lt; &gt; |；同目录不能重名。<br>
      文件只改主文件名，<b>扩展名/格式固定不变</b>。</div>
    <div id="renameError" class="dm-error" style="display:none"></div>
    <div class="dm-row">
      <input id="renameName" maxlength="{config.DRIVE_NAME_MAX}" placeholder="新的文件或文件夹名称">
      <span id="renameExt" class="dm-ext" style="display:none"></span>
    </div>
    <div class="dmodal-ops">
      <button type="button" class="btnlink small light" onclick="closeRename()">取消</button>
      <button type="button" class="btnlink small" onclick="doRename()">保存</button>
    </div>
  </div>
</div>

<div id="pvModal" class="dmodal" style="display:none">
  <div class="pv-card">
    <div class="pv-head">
      <b id="pvName"></b>
      <span style="display:flex;gap:10px;align-items:center">
        <a id="pvDownload" class="btnlink small light" href="#" download>下载</a>
        <button type="button" class="btnlink small" onclick="closePreview()">关闭</button>
      </span>
    </div>
    <div id="pvBody" class="pv-body"></div>
  </div>
</div>

<style>
.drive-head{{display:flex;justify-content:space-between;align-items:center;gap:14px;
flex-wrap:wrap;margin:2px 0 14px}}
.crumbs{{display:flex;align-items:center;gap:6px;flex-wrap:wrap;font-size:13.5px;min-width:0}}
.crumb-root{{color:var(--muted);text-decoration:none}}
.crumb-root:hover{{color:var(--accent)}}
.crumb-sep{{color:var(--muted-2)}}
.crumb-item{{padding:4px 9px;border-radius:8px;text-decoration:none;color:var(--text);
max-width:260px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.crumb-item.current{{background:var(--accent-tint);color:var(--accent-ink);font-weight:600}}
a.crumb-item:hover{{background:#f2f3f5}}
.crumb-item.drop-ok{{background:rgba(143,42,56,.10);box-shadow:inset 0 0 0 1px rgba(143,42,56,.25)}}
.drive-actions{{display:flex;gap:10px;align-items:center;flex-wrap:wrap}}
.drive-actions #driveSearch{{width:180px;height:36px;min-height:36px;padding:7px 12px;
border-radius:10px;border:1px solid var(--line);background:#fff;font-size:13px}}
.drive-actions .btnlink{{min-height:36px}}
.drive-actions .btnlink:disabled{{opacity:.45;cursor:not-allowed}}
.drive{{display:grid;grid-template-columns:220px minmax(0,1fr);gap:18px;align-items:start}}
@media(max-width:900px){{.drive{{grid-template-columns:1fr}}.drive-side{{display:none}}}}
.drive-side{{background:#fff;border:1px solid var(--line);border-radius:14px;padding:12px;
box-shadow:var(--shadow-1);position:sticky;top:78px}}
.side-cap{{font-size:11.5px;color:var(--muted-2);letter-spacing:.07em;padding:4px 8px 8px}}
.drive-side a{{display:block;padding:9px 10px;border-radius:9px;text-decoration:none;
color:var(--text);transition:background .14s var(--ease)}}
.drive-side a:hover{{background:#f4f5f7}}
.drive-side a.on{{background:var(--accent-tint);color:var(--accent-ink)}}
.dshort{{display:block;font-size:13.5px;font-weight:600}}
.dfull{{display:block;font-size:11px;color:var(--muted);margin-top:2px;line-height:1.3}}
.drive-side a.on .dfull{{color:rgba(120,37,49,.75)}}
.side-entry{{margin-top:8px;background:#f7f8fa;font-size:13.5px;font-weight:600}}
.side-entry-note{{font-size:11.5px;color:var(--muted);padding:6px 4px 0;
text-align:center;line-height:1.4}}
.side-stat{{margin-top:10px;padding:10px 8px 2px;border-top:1px solid var(--line-2);
font-size:11.5px;color:var(--muted);line-height:1.6}}
.dbar{{height:4px;border-radius:999px;background:#f0f0f3;overflow:hidden}}
.dbar i{{display:block;height:100%;background:var(--accent);border-radius:999px}}
.drive-main{{min-width:0;background:#fff;border:1px solid var(--line);border-radius:14px;
box-shadow:var(--shadow-1);overflow:hidden}}
.dtable{{width:100%;border-collapse:collapse}}
.dtable th{{text-align:left;font-size:12px;color:var(--muted);font-weight:500;
padding:12px 14px;border-bottom:1px solid var(--line);background:rgba(250,250,251,.7)}}
.dtable td{{padding:11px 14px;border-bottom:1px solid var(--line-2);font-size:13.5px;
color:var(--text-2);vertical-align:middle}}
.dtable tr:last-child td{{border-bottom:0}}
.pickcol{{width:38px;padding-left:14px;padding-right:0!important}}
.pickcol input{{width:15px;height:15px;margin:0;accent-color:var(--accent);cursor:pointer}}
.drow{{transition:background .12s var(--ease)}}
.drow:hover{{background:rgba(18,18,22,.025)}}
.drow.dragging{{opacity:.45}}
.drow.drop-ok{{background:rgba(143,42,56,.06);box-shadow:inset 3px 0 0 var(--accent)}}
.dname{{min-width:0}}
.dlink{{display:flex;align-items:center;gap:10px;text-decoration:none;color:var(--text);
min-width:0}}
.dlink:hover .dtext{{color:var(--accent);text-decoration:underline}}
.dtext{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.dl-icon{{flex:0 0 auto;width:26px;height:21px;color:#e8b64c;display:flex}}
.dl-icon svg{{width:26px;height:21px}}
.dfile{{flex:0 0 auto;display:inline-flex;align-items:center;justify-content:center;
width:34px;height:34px;border-radius:9px;font-size:9.5px;font-weight:700;
letter-spacing:.02em;color:#fff;background:#8e8e99}}
.df-doc{{background:#3b6fd4}} .df-xls{{background:#2f8f5b}} .df-ppt{{background:#d07a2a}}
.df-pdf{{background:#c0392b}} .df-txt{{background:#8e8e99}} .df-zip{{background:#7b5ea7}}
.df-img{{background:#2a9d8f}}
.dsize,.dtime,.dwho{{white-space:nowrap;font-size:12.5px;color:var(--muted)}}
.dops{{white-space:nowrap;text-align:right}}
.dops .small{{margin-left:6px}}
.dops .dbtn{{display:inline-flex;align-items:center;justify-content:center;
min-height:30px;padding:4px 12px;border-radius:8px;background:#fff;
border:1px solid var(--line);box-shadow:var(--shadow-1);color:var(--text);
text-decoration:none;font-size:12.5px;line-height:1;cursor:pointer;
font-family:inherit;transition:background .14s var(--ease),
border-color .14s var(--ease)}}
.dops .dbtn:hover{{background:#f6f7f9;border-color:rgba(26,26,31,.12);color:var(--accent)}}
.dempty{{padding:44px 20px!important;text-align:center;color:var(--muted);font-size:13px}}
.drive-foot{{display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;
padding:10px 14px;border-top:1px solid var(--line-2);font-size:12px;color:var(--muted)}}
.drive-foot .hint{{margin:0}}
.dmodal{{position:fixed;inset:0;z-index:80;background:rgba(17,18,22,.5);
align-items:center;justify-content:center;padding:20px;backdrop-filter:blur(4px)}}
.dmodal-card{{background:#fff;border-radius:16px;width:min(440px,94vw);padding:22px;
box-shadow:var(--shadow-pop)}}
.dmodal-card input{{width:100%}}
.dmodal-ops{{display:flex;justify-content:flex-end;gap:10px;margin-top:18px}}
.dm-error{{font-size:12.5px;color:var(--danger);background:var(--danger-weak);
border-radius:8px;padding:8px 10px;margin:0 0 10px}}
.dm-row{{display:flex;align-items:stretch}}
.dm-row input{{flex:1 1 auto;width:auto;min-width:0;border-radius:10px 0 0 10px}}
.dm-ext{{display:none;align-items:center;padding:0 12px;background:#f4f5f7;
border:1px solid transparent;border-left:1px solid var(--line);
border-radius:0 10px 10px 0;color:var(--muted);font-size:13px;white-space:nowrap}}
.pv-card{{background:#fff;border-radius:16px;width:min(1000px,96vw);height:88vh;
display:flex;flex-direction:column;overflow:hidden;box-shadow:var(--shadow-pop)}}
.pv-head{{display:flex;justify-content:space-between;align-items:center;gap:14px;
padding:12px 16px;border-bottom:1px solid var(--line);font-size:13.5px}}
.pv-head b{{overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.pv-body{{flex:1 1 auto;min-height:0;background:#f6f6f8;display:flex;
align-items:center;justify-content:center;overflow:auto;padding:0;position:relative}}
.pv-loading{{position:absolute;inset:0;z-index:2;display:flex;align-items:center;
justify-content:center;background:#f6f6f8;color:var(--muted);font-size:14px}}
.pv-body img{{max-width:100%;max-height:100%;background:#fff}}
.pv-body iframe{{width:100%;height:100%;border:0;background:#fff}}
.pv-body pre{{margin:0;width:100%;height:100%;overflow:auto;padding:18px 20px;
background:#fff;font:13px/1.7 ui-monospace,SFMono-Regular,Consolas,monospace;
white-space:pre-wrap;word-break:break-word}}
.pv-empty{{padding:30px;text-align:center;color:var(--muted);font-size:14px;line-height:1.9}}
</style>

<script>
const DEPT = "{_esc(code)}";
const PARENT = {int(parent_id) if parent_id else 'null'};
const CAN_DELETE = {'true' if can_delete else 'false'};

// —— 上传（文件 / 文件夹） ——
function pickFiles() {{ document.getElementById('filePicker').click(); }}
function pickFolder() {{ document.getElementById('dirPicker').click(); }}

document.getElementById('filePicker').addEventListener('change', async (e) => {{
  const files = [...e.target.files || []];
  if (!files.length) return;
  const btn = document.getElementById('uploadBtn');
  const msg = document.getElementById('uploadMsg');
  const fd = new FormData();
  files.forEach(f => fd.append('file', f));
  btn.disabled = true;
  btn.textContent = '上传中…';
  try {{
    const q = '?dept=' + encodeURIComponent(DEPT) + (PARENT ? '&parent=' + PARENT : '');
    const r = await fetch('/api/drive/upload' + q, {{method: 'POST', body: fd}});
    const j = await r.json().catch(() => ({{ok: false, error: '上传失败（HTTP ' + r.status + '）'}}));
    if (!r.ok || j.ok === false) {{ alert(j.error || '上传失败'); return; }}
    location.reload();
  }} finally {{
    btn.disabled = false;
    btn.textContent = '上传文件';
    e.target.value = '';
  }}
}});

document.getElementById('dirPicker').addEventListener('change', async (e) => {{
  const files = [...e.target.files || []];
  if (!files.length) return;
  const btn = document.querySelector('button[onclick="pickFolder()"]');
  const msg = document.getElementById('uploadMsg');
  const total = files.length;
  let done = 0;
  btn.disabled = true;
  for (const f of files) {{
    done += 1;
    btn.textContent = '上传中 ' + done + '/' + total;
    const rel = (f.webkitRelativePath || f.name).split('/');
    rel.pop();
    const dir = rel.join('/');
    const fd = new FormData();
    fd.append('file', f);
    const q = '?dept=' + encodeURIComponent(DEPT) + (PARENT ? '&parent=' + PARENT : '') +
      (dir ? '&path=' + encodeURIComponent(dir) : '');
    const r = await fetch('/api/drive/upload' + q, {{method: 'POST', body: fd}});
    const j = await r.json().catch(() => ({{ok: false, error: '上传失败'}}));
    if (!r.ok || j.ok === false) {{
      alert('「' + f.name + '」上传失败：' + (j.error || '未知错误'));
      break;
    }}
  }}
  btn.disabled = false;
  btn.textContent = '上传文件夹';
  e.target.value = '';
  location.reload();
}});

// —— 新建文件夹 ——
function newFolder() {{
  const box = document.getElementById('folderModal');
  box.style.display = 'flex';
  document.body.classList.add('modal-open');
  const input = document.getElementById('folderName');
  input.value = '';
  setTimeout(() => input.focus(), 40);
}}
function closeFolder() {{
  document.getElementById('folderModal').style.display = 'none';
  document.body.classList.remove('modal-open');
}}
async function createFolder() {{
  const input = document.getElementById('folderName');
  const name = (input.value || '').trim();
  if (!name) {{ alert('请输入文件夹名称'); input.focus(); return; }}
  const payload = {{dept: DEPT, parent: PARENT, name}};
  const r = await fetch('/api/drive/folder', {{
    method: 'POST', headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify(payload)}});
  const j = await r.json().catch(() => ({{ok: false, error: '创建失败'}}));
  if (!r.ok || j.ok === false) {{ alert(j.error || '创建失败'); return; }}
  location.reload();
}}
document.getElementById('folderName').addEventListener('keydown', (e) => {{
  if (e.key === 'Enter') {{ e.preventDefault(); createFolder(); }}
  if (e.key === 'Escape') closeFolder();
}});

// —— 重命名 ——
let renameTarget = null;
function renameItem(id, name, isFolder) {{
  renameTarget = id;
  const box = document.getElementById('renameModal');
  box.style.display = 'flex';
  document.body.classList.add('modal-open');
  const err = document.getElementById('renameError');
  err.style.display = 'none';
  err.textContent = '';
  const input = document.getElementById('renameName');
  const extBox = document.getElementById('renameExt');
  let base = name || '';
  if (!isFolder) {{
    const dot = base.lastIndexOf('.');
    if (dot > 0) {{
      extBox.textContent = base.slice(dot);
      extBox.style.display = 'inline-flex';
      base = base.slice(0, dot);
    }} else {{
      extBox.style.display = 'none';
    }}
  }} else {{
    extBox.style.display = 'none';
  }}
  input.value = base;
  setTimeout(() => {{ input.focus(); input.select(); }}, 40);
}}
function closeRename() {{
  document.getElementById('renameModal').style.display = 'none';
  document.body.classList.remove('modal-open');
}}
async function doRename() {{
  const input = document.getElementById('renameName');
  const err = document.getElementById('renameError');
  const name = (input.value || '').trim();
  const bad = (msg) => {{ err.textContent = msg; err.style.display = 'block'; }};
  if (!name) {{ bad('请输入名称'); input.focus(); return; }}
  const r = await fetch('/api/drive/rename', {{
    method: 'POST', headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify({{dept: DEPT, id: Number(renameTarget), name}})}});
  const j = await r.json().catch(() => ({{ok: false, error: '重命名失败'}}));
  if (!r.ok || j.ok === false) {{ bad(j.error || '重命名失败'); return; }}
  location.reload();
}}
document.getElementById('renameName').addEventListener('keydown', (e) => {{
  if (e.key === 'Enter') {{ e.preventDefault(); doRename(); }}
  if (e.key === 'Escape') closeRename();
}});

// —— 删除 ——
function delItem(id, name, isFolder) {{
  if (!CAN_DELETE) return;
  const extra = isFolder ? '文件夹里的内容会一起删除，' : '';
  askConfirm('确定删除「' + name + '」？' + extra + '删除后不可恢复。', async () => {{
    const payload = {{dept: DEPT, id}};
    const r = await fetch('/api/drive/delete', {{
      method: 'POST', headers: {{'Content-Type': 'application/json'}},
      body: JSON.stringify(payload)}});
    const j = await r.json().catch(() => ({{ok: false, error: '删除失败'}}));
    if (!r.ok || j.ok === false) {{ alert(j.error || '删除失败'); return; }}
    location.reload();
  }});
}}

// —— 预览 ——
const TEXT_PREVIEW = ['txt', 'md', 'csv', 'json', 'log', 'ini', 'yml', 'yaml'];
const IMG_PREVIEW = ['jpg', 'jpeg', 'png', 'gif', 'webp', 'bmp'];
const OFFICE_PREVIEW = ['doc', 'docx', 'wps', 'xls', 'xlsx', 'et',
  'ppt', 'pptx', 'dps', 'odt', 'ods', 'odp', 'rtf'];
function preview(id, name) {{
  const body = document.getElementById('pvBody');
  const modal = document.getElementById('pvModal');
  const ext = (name.split('.').pop() || '').toLowerCase();
  document.getElementById('pvName').textContent = name;
  document.getElementById('pvDownload').href = '/drive/file/' + id + '?download=1';
  body.innerHTML = '';
  if (IMG_PREVIEW.includes(ext)) {{
    const img = document.createElement('img');
    img.src = '/drive/file/' + id;
    body.appendChild(img);
  }} else if (ext === 'pdf') {{
    const frame = document.createElement('iframe');
    frame.src = '/drive/file/' + id;
    body.appendChild(frame);
  }} else if (OFFICE_PREVIEW.includes(ext)) {{
    const loading = document.createElement('div');
    loading.className = 'pv-loading';
    loading.textContent = '正在生成预览，请稍候…';
    const frame = document.createElement('iframe');
    frame.addEventListener('load', () => loading.remove());
    frame.src = '/drive/preview/' + id;
    body.appendChild(loading);
    body.appendChild(frame);
  }} else if (TEXT_PREVIEW.includes(ext)) {{
    const pre = document.createElement('pre');
    pre.textContent = '加载中…';
    body.appendChild(pre);
    fetch('/drive/file/' + id).then(r => r.text()).then(txt => {{
      pre.textContent = txt.length > 200000 ? txt.slice(0, 200000) + '\\n\\n（内容过长，仅显示前 20 万字符，请下载查看完整文件）' : txt;
    }}).catch(() => {{ pre.textContent = '读取失败，请下载后查看。'; }});
  }} else {{
    body.innerHTML = '<div class="pv-empty">该格式暂不支持预览。<br>请点右上角「下载」查看。</div>';
  }}
  modal.style.display = 'flex';
  document.body.classList.add('modal-open');
}}
function closePreview() {{
  document.getElementById('pvModal').style.display = 'none';
  document.getElementById('pvBody').innerHTML = '';
  document.body.classList.remove('modal-open');
}}

// —— 拖动归类 ——
let dragId = null;
document.querySelectorAll('tr.drow').forEach((row) => {{
  row.addEventListener('dragstart', (e) => {{
    dragId = row.dataset.id;
    row.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
    try {{ e.dataTransfer.setData('text/plain', String(dragId)); }} catch (err) {{}}
  }});
  row.addEventListener('dragend', () => {{
    dragId = null;
    row.classList.remove('dragging');
    document.querySelectorAll('.drop-ok').forEach(x => x.classList.remove('drop-ok'));
  }});
  if (row.dataset.kind === 'folder') {{
    row.addEventListener('dragover', (e) => {{
      if (!dragId || dragId === row.dataset.id) return;
      e.preventDefault();
      e.dataTransfer.dropEffect = 'move';
      row.classList.add('drop-ok');
    }});
    row.addEventListener('dragleave', () => row.classList.remove('drop-ok'));
    row.addEventListener('drop', async (e) => {{
      e.preventDefault();
      row.classList.remove('drop-ok');
      await moveInto(dragId, row.dataset.id);
    }});
  }}
}});
document.querySelectorAll('.crumb-item.dropzone').forEach((crumb) => {{
  crumb.addEventListener('dragover', (e) => {{
    if (!dragId) return;
    e.preventDefault();
    crumb.classList.add('drop-ok');
  }});
  crumb.addEventListener('dragleave', () => crumb.classList.remove('drop-ok'));
  crumb.addEventListener('drop', async (e) => {{
    e.preventDefault();
    crumb.classList.remove('drop-ok');
    await moveInto(dragId, crumb.dataset.parent || '');
  }});
}});
async function moveInto(id, parent) {{
  if (!id) return;
  const r = await fetch('/api/drive/move', {{
    method: 'POST', headers: {{'Content-Type': 'application/json'}},
    body: JSON.stringify({{dept: DEPT, id: Number(id),
      parent: parent ? Number(parent) : null}})}});
  const j = await r.json().catch(() => ({{ok: false, error: '移动失败'}}));
  if (!r.ok || j.ok === false) {{ alert(j.error || '移动失败'); return; }}
  location.reload();
}}

// —— 多选 + 批量下载 ——
const picks = () => [...document.querySelectorAll('.pick')];
const pickAll = document.getElementById('pickAll');
function refreshPicks() {{
  const on = picks().filter(x => x.checked);
  const btn = document.getElementById('batchBtn');
  btn.disabled = on.length === 0;
  btn.textContent = on.length ? ('下载所选（' + on.length + '）') : '下载所选';
  if (pickAll) {{
    pickAll.checked = on.length > 0 && on.length === picks().length;
    pickAll.indeterminate = on.length > 0 && on.length < picks().length;
  }}
}}
picks().forEach(x => x.addEventListener('change', refreshPicks));
if (pickAll) pickAll.addEventListener('change', () => {{
  picks().forEach(x => {{ x.checked = pickAll.checked; }});
  refreshPicks();
}});
function downloadPicked() {{
  const ids = picks().filter(x => x.checked).map(x => x.value);
  if (!ids.length) return;
  const url = '/drive/zip?dept=' + encodeURIComponent(DEPT) +
    '&ids=' + encodeURIComponent(ids.join(','));
  const a = document.createElement('a');
  a.href = url;
  document.body.appendChild(a);
  a.click();
  a.remove();
}}

// —— 当前目录过滤 ——
const search = document.getElementById('driveSearch');
if (search) {{
  search.addEventListener('input', () => {{
    const kw = search.value.trim().toLowerCase();
    let shown = 0;
    document.querySelectorAll('tr.drow').forEach((row) => {{
      const hit = !kw || (row.dataset.name || '').toLowerCase().includes(kw);
      row.style.display = hit ? '' : 'none';
      if (hit) shown++;
    }});
    const count = document.getElementById('driveCount');
    if (count) count.textContent = kw ? ('筛选出 ' + shown + ' 项') : ('共 ' +
      document.querySelectorAll('tr.drow').length + ' 项');
  }});
}}

document.addEventListener('keydown', (e) => {{
  if (e.key === 'Escape') {{ closeFolder(); closeRename(); closePreview(); }}
}});
</script>""", account, active="drive")


# ---------------------------------------------------------------- 文件下载

def _serve_file(h, path: str, account) -> bool:
    parts = [p for p in path.split("/") if p]
    if len(parts) != 3 or not parts[2].isdigit():
        return False
    item_id = int(parts[2])
    item = drive.get_item(_db(), item_id)
    if not item or item["kind"] != drive.FILE:
        h.send(404, b"not found", "text/plain")
        return True
    try:
        drive.require_dept(account, item["dept_code"])
    except ValidationError:
        h.send(403, b"forbidden", "text/plain")
        return True
    p = Path(item["stored_path"] or "")
    if not p.exists():
        h.send(404, b"not found", "text/plain")
        return True
    ext = p.suffix.lower()
    mime = uploads.guess_mime(ext)
    if ext in (".txt", ".md", ".csv"):
        mime = "text/plain; charset=utf-8"
    inline = mime.split(";")[0].strip() in _PREVIEW_MIME
    q = parse_qs(urlparse(h.path).query)
    if (q.get("download") or [""])[0] == "1":
        inline = False
    disposition = ("inline; " if inline else "") + _attachment(item["name"])
    h.send(200, p.read_bytes(), mime, {
        "Content-Disposition": disposition,
        "X-Content-Type-Options": "nosniff",
        "Cache-Control": "no-store"})
    return True


def _serve_preview(h, path: str, account) -> bool:
    """Office 文件转 PDF 后内联返回，供预览弹窗 iframe 使用。"""
    parts = [p for p in path.split("/") if p]
    if len(parts) != 3 or not parts[2].isdigit():
        return False
    item = drive.get_item(_db(), int(parts[2]))
    if not item or item["kind"] != drive.FILE:
        h.send(404, b"not found", "text/plain")
        return True
    try:
        drive.require_dept(account, item["dept_code"])
    except ValidationError:
        h.send(403, b"forbidden", "text/plain")
        return True
    if not preview.is_office(item["name"]):
        h.send(400, b"unsupported", "text/plain")
        return True
    try:
        data = preview.pdf_for(item)
    except preview.PreviewError as exc:
        h.send(503, str(exc).encode("utf-8"), "text/plain; charset=utf-8",
               {"Cache-Control": "no-store"})
        return True
    stem = item["name"].rsplit(".", 1)[0] or "preview"
    h.send(200, data, "application/pdf", {
        "Content-Disposition": "inline; " + _attachment(stem + ".pdf").split("; ", 1)[1],
        "Cache-Control": "private, max-age=300",
        "X-Content-Type-Options": "nosniff"})
    return True


def _serve_zip(h, account) -> bool:
    q = parse_qs(urlparse(h.path).query)
    try:
        dept = drive.require_dept(account, (q.get("dept") or [""])[0])
        raw = (q.get("ids") or [""])[0]
        ids = [int(x) for x in raw.split(",") if x.strip().isdigit()]
        if not ids:
            raise ValidationError("请选择要下载的文件")
        data, count, _total = drive.zip_items(_db(), dept["code"], ids)
    except ValidationError as exc:
        h.html(_shell("下载失败", f"<div class='card'>{_esc(str(exc))}</div>",
                      account), 400)
        return True
    stamp = datetime.now().strftime("%Y%m%d_%H%M")
    filename = f"{dept['short']}_云盘_{stamp}.zip"
    h.send(200, data, "application/zip", {
        "Content-Disposition": _attachment(filename),
        "Cache-Control": "no-store"})
    return True


# ---------------------------------------------------------------- 路由

def handle(h, path: str, method: str) -> bool:
    if method == "GET":
        return _get(h, path)
    if method == "POST":
        return _post(h, path)
    return False


def _get(h, path: str) -> bool:
    account = web_v2.current_account(h)
    if not account:
        if path.startswith("/drive"):
            h.redirect("/login")
            return True
        return False

    if path.startswith("/drive/preview/"):
        return _serve_preview(h, path, account)

    if path.startswith("/drive/file/"):
        return _serve_file(h, path, account)

    if path == "/drive/zip":
        return _serve_zip(h, account)

    if path == "/drive" or path == "/drive/":
        h.html(index_page(account))
        return True

    if path.startswith("/drive/"):
        parts = [p for p in path.split("/") if p]
        if len(parts) != 2:
            return False
        code = parts[1]
        try:
            dept = drive.require_dept(account, code)
        except ValidationError as exc:
            h.html(_shell("无权访问", f"<div class='card'>{_esc(str(exc))}</div>",
                          account), 403)
            return True
        folder = None
        q = parse_qs(urlparse(h.path).query)
        raw = (q.get("folder") or [""])[0]
        if raw.isdigit():
            folder = int(raw)
            row = drive.get_item_in_dept(_db(), dept["code"], folder)
            if not row or row["kind"] != drive.FOLDER:
                h.html(_shell("未找到", "<div class='card'>文件夹不存在或已被删除。</div>",
                              account), 404)
                return True
        h.html(dept_page(account, dept, folder))
        return True

    return False


def _post(h, path: str) -> bool:
    if not path.startswith("/api/drive/"):
        return False
    account = web_v2.current_account(h)
    if not account:
        h.fail("请先登录", 401)
        return True

    try:
        if path == "/api/drive/folder":
            data = web_v2._body(h)
            dept = drive.require_dept(account, data.get("dept"))
            parent = _int_or_none(data.get("parent"))
            drive.create_folder(_db(), account, dept["code"], parent,
                                data.get("name", ""))
            h.json({"ok": True})
            return True

        if path == "/api/drive/upload":
            q = parse_qs(urlparse(h.path).query)
            dept = drive.require_dept(account, (q.get("dept") or [""])[0])
            parent = _int_or_none((q.get("parent") or [""])[0])
            rel = (q.get("path") or [""])[0]
            segments = [s for s in rel.replace("\\", "/").split("/")
                        if s and s not in (".", "..")]
            if not uploads.is_multipart(h):
                h.fail("上传格式不正确")
                return True
            _fields, files = uploads.read_form(h)
            picked = uploads.pick(files, "file")
            if not picked:
                h.fail("请选择要上传的文件")
                return True
            if len(picked) > UPLOAD_MAX_FILES:
                h.fail(f"一次最多上传 {UPLOAD_MAX_FILES} 个文件")
                return True
            if segments:
                parent = drive.ensure_folder_path(_db(), account, dept["code"],
                                                  parent, segments)
            # 先按本次总量做一次容量预检，避免传到一半才失败
            drive.check_quota(_db(), dept["code"], sum(p.size for p in picked))
            ids: list[int] = []
            saved_paths: list[str] = []
            try:
                for part in picked:
                    saved = uploads.save_file(part, subdir=f"drive/{dept['code']}")
                    saved_paths.append(saved["path"])
                    ids.append(drive.save_upload(
                        _db(), account, dept["code"], parent,
                        path=saved["path"], name=saved["name"],
                        size=saved["size"], mime=saved["mime"]))
            except ValidationError:
                drive.force_delete(_db(), dept["code"], ids)
                for p in saved_paths:
                    try:
                        Path(p).unlink(missing_ok=True)
                    except OSError:
                        pass
                raise
            h.json({"ok": True, "ids": ids})
            return True

        if path == "/api/drive/rename":
            data = web_v2._body(h)
            dept = drive.require_dept(account, data.get("dept"))
            item_id = data.get("id")
            if not str(item_id).isdigit():
                h.fail("文件不存在")
                return True
            name = drive.rename(_db(), account, dept["code"], int(item_id),
                                data.get("name", ""))
            h.json({"ok": True, "name": name})
            return True

        if path == "/api/drive/move":
            data = web_v2._body(h)
            dept = drive.require_dept(account, data.get("dept"))
            item_id = data.get("id")
            if not str(item_id).isdigit():
                h.fail("文件不存在")
                return True
            drive.move(_db(), account, dept["code"], int(item_id),
                       _int_or_none(data.get("parent")))
            h.json({"ok": True})
            return True

        if path == "/api/drive/delete":
            data = web_v2._body(h)
            dept = drive.require_dept(account, data.get("dept"))
            item_id = data.get("id")
            if not str(item_id).isdigit():
                h.fail("文件不存在")
                return True
            count = drive.delete(_db(), account, dept["code"], int(item_id))
            h.json({"ok": True, "deleted": count})
            return True
    except ValidationError as exc:
        h.fail(str(exc))
        return True
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        print("DRIVE FAIL", repr(exc), flush=True)
        h.fail(f"操作失败：{type(exc).__name__}: {exc}", 500)
        return True

    h.fail("接口不存在", 404)
    return True


def _int_or_none(value):
    text = str(value or "").strip()
    return int(text) if text.isdigit() and int(text) > 0 else None


_FOLDER_SVG = (
    '<svg viewBox="0 0 46 38" fill="none" xmlns="http://www.w3.org/2000/svg" '
    'aria-hidden="true"><path d="M4 9.5A3.5 3.5 0 0 1 7.5 6h9.6c1.1 0 2.1.5 '
    '2.8 1.4l2.1 2.6H38a4 4 0 0 1 4 4v14a3.5 3.5 0 0 1-3.5 3.5h-31A3.5 3.5 0 0 '
    '1 4 28V9.5Z" fill="currentColor" opacity=".55"/><path d="M4 14.5h38V28a3.5 '
    '3.5 0 0 1-3.5 3.5h-31A3.5 3.5 0 0 1 4 28V14.5Z" fill="currentColor"/></svg>')
