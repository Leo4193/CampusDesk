"""报销的页面与接口：活动、单项、附件、两级审批、排序、归档。"""

from __future__ import annotations

import traceback

from urllib.parse import parse_qs, urlparse

from . import accounts, config, expenses, uploads, web_v2
from .service import ValidationError

STATUS_LABEL = {
    "editing": "编辑中", "submitted": "审批中", "rejected": "已打回",
    "approved": "已通过", "voided": "已作废",
}


def _db():
    return web_v2._db


def _shell(title, body, account=None, **kw):
    return web_v2._shell(title, body, account, **kw)


def _esc(s) -> str:
    return web_v2._esc(s)


def _options(items, selected="") -> str:
    return "".join(
        f"<option value='{_esc(v)}'{' selected' if v == selected else ''}>{_esc(label)}</option>"
        for v, label in items)


# ---------------------------------------------------------------- 视图

def _inline(filename: str) -> str:
    from urllib.parse import quote
    ascii_name = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "._-")
                         else "_" for ch in filename)
    return f"inline; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


def _attachment(filename: str) -> str:
    """Content-Disposition：ASCII 兜底 + RFC5987 中文名，避免 latin-1 编码报错。"""
    from urllib.parse import quote

    ascii_name = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "._-")
                         else "_" for ch in filename)
    return f"attachment; filename=\"{ascii_name}\"; filename*=UTF-8''{quote(filename)}"


def _req(label: str) -> str:
    """必填项：左上角红 *。"""
    return f"<label><span class='req'>*</span>{_esc(label)}</label>"


def list_page(rows, account) -> bytes:
    can_create = accounts.has_permission(account, "expense.activity.create")
    can_edit = accounts.has_permission(account, "expense.activity.edit")
    can_archive = accounts.has_permission(account, "expense.archive")
    items = []
    for r in rows:
        dept = config.DEPARTMENT_BY_CODE.get(r["dept_code"], {}).get("short", r["dept_code"])
        archived = r["status"] == "archived"
        ops = [f"<a class='btnlink small dark' style='text-decoration:none'"
               f" href='/expenses/{_esc(r['code'])}'>详情</a>"]
        if can_edit and not archived:
            ops.append(
                f"<button class='btnlink small light'"
                f" onclick=\"openEditActivity('{_esc(r['code'])}')\">修改</button>")
        if can_archive and not archived:
            ops.append(
                f"<button class='btnlink small danger' onclick=\"archiveAct('{_esc(r['code'])}',"
                f"'{_esc(r['name'])}')\">归档</button>")
        items.append(f"""<tr>
<td class="mono">{_esc(r['code'])}</td>
<td>{_esc(r['name'])}</td>
<td>{_esc(dept)}</td>
<td>{_esc(r['start_date'])} ~ {_esc(r['end_date'])}</td>
<td>{r['n_expense']}</td>
<td>{expenses.amount_text(r['total_cents'])}</td>
<td>{'已归档' if archived else '进行中'}</td>
<td class="ops">{' '.join(ops)}</td>
</tr>""")
    body_rows = "".join(items) or "<tr><td colspan='8' class='hint'>还没有活动</td></tr>"
    depts = _options([(d["code"], f"{d['short']}（{d['full']}）")
                      for d in config.DEPARTMENTS])
    edit_depts = _options([(d["code"], f"{d['short']}（{d['full']}）")
                           for d in config.DEPARTMENTS])
    import json as _json
    files_map = expenses.list_files_map(_db())
    plan_json = _json.dumps({
        r["code"]: [{"id": p["id"], "name": p["name"]}
                     for p in files_map.get(r["id"], []) if p["kind"] == "plan"]
        for r in rows}, ensure_ascii=False)
    files_json = _json.dumps({
        r["code"]: [{"id": f["id"], "kind": f["kind"], "name": f["name"],
                     "size": f["size"] or 0}
                    for f in files_map.get(r["id"], [])]
        for r in rows}, ensure_ascii=False).replace("</", "<\\/")
    activity_json = _json.dumps({
        r["code"]: {"name": r["name"], "dept_code": r["dept_code"],
                    "start_date": r["start_date"], "end_date": r["end_date"]}
        for r in rows}, ensure_ascii=False)
    create_modal = f"""
<div id="newActivity" style="display:none;position:fixed;inset:0;z-index:70;
background:rgba(0,0,0,.5);align-items:center;justify-content:center;padding:20px">
  <div style="background:#fff;border-radius:16px;width:min(720px,94vw);max-height:92vh;
  overflow:auto;padding:22px;position:relative">
    <button type="button" onclick="closeNewActivity()" style="position:absolute;right:14px;
      top:12px;background:#fff;color:#1c1c1e;border:0;font-size:14px;cursor:pointer">关闭</button>
    <h2 style="margin:0 0 6px">添加活动</h2>
    <div class="hint" style="margin-bottom:14px">三项材料都可以稍后补传；
      <strong>导出决算材料</strong>与<strong>归档</strong>前必须齐全。</div>
    <form id="newActivityForm" enctype="multipart/form-data">
      {_req("活动名称")}<input name="name" required maxlength="40">
      {_req("主办部门")}<select name="dept_code" required>
        <option value="">请选择</option>{depts}</select>
      <div class="row">
        <div>{_req("开始日期")}<input type="date" name="start_date" required></div>
        <div>{_req("结束日期")}<input type="date" name="end_date" required></div>
      </div>
      <label>策划案（Word / PDF，可多份）</label>
      <input type="file" name="plan" multiple accept=".doc,.docx,.pdf">
      <label>人员清单（Word / Excel / PDF / CSV）</label>
      <input type="file" name="roster" accept=".doc,.docx,.pdf,.xls,.xlsx,.csv">
      <label>活动通知（Word / PDF / 图片）</label>
      <input type="file" name="notice" accept=".doc,.docx,.pdf,.jpg,.jpeg,.png">
      <div style="margin-top:18px;display:flex;justify-content:flex-end;gap:10px">
        <button type="button" class="btnlink light" onclick="closeNewActivity()">取消</button>
        <button type="submit" id="newActivityBtn">创建活动</button>
      </div>
    </form>
  </div>
</div>""" if can_create else ""
    return _shell("活动报销", f"""
<div class="page-head">
  <div>
    <h2 style="margin:0">活动报销</h2>
    <div class="hint">每个活动下有若干单项报销，两级审批通过后可导出决算材料。</div>
  </div>
  {"""<button type='button' class='btnlink' onclick='openNewActivity()'>+ 添加活动</button>""" if can_create else ""}
</div>
{create_modal}
<div class="card" style="padding-top:8px">
  <div class="table-wrap"><table class="grid-table">
    <thead><tr><th>编号</th><th>活动名称</th><th>主办部门</th><th>时间</th>
    <th>单项</th><th>合计</th><th>状态</th><th>操作</th></tr></thead>
    <tbody>{body_rows}</tbody></table></div>
</div>
<div id="editActivity" style="display:none;position:fixed;inset:0;z-index:70;
background:rgba(0,0,0,.5);align-items:center;justify-content:center;padding:20px">
  <div style="background:#fff;border-radius:16px;width:min(560px,94vw);padding:22px;
  position:relative">
    <h2 style="margin:0 0 14px">修改活动信息</h2>
    <form id="editActivityForm" enctype="multipart/form-data">
      <label>活动名称</label>
      <input name="name" required maxlength="40">
      <label>主办部门</label>
      <select name="dept_code" required>{edit_depts}</select>
      <div class="row">
        <div><label>开始日期</label><input type="date" name="start_date" required></div>
        <div><label>结束日期</label><input type="date" name="end_date" required></div>
      </div>
      <div style="margin-top:16px">
        <label>策划案（可多份）</label>
        <div id="editPlanList" class="plan-list"></div>
        <input type="file" name="plan" multiple accept=".doc,.docx,.pdf">
      </div>
      <div style="margin-top:14px">
        <label>人员清单</label>
        <div id="editRosterList" class="plan-list"></div>
        <input type="file" name="roster" accept=".doc,.docx,.pdf,.xls,.xlsx,.csv">
      </div>
      <div style="margin-top:14px">
        <label>活动通知</label>
        <div id="editNoticeList" class="plan-list"></div>
        <input type="file" name="notice" accept=".doc,.docx,.pdf,.jpg,.jpeg,.png">
      </div>
      <div class="hint" style="margin-top:8px">选新文件后点「保存修改」：策划案会<strong>追加</strong>，
        人员清单与活动通知会<strong>替换</strong>旧的；点「删除」立即移除该文件（不可恢复）。</div>
      <div style="margin-top:20px;display:flex;justify-content:flex-end;gap:10px">
        <button type="button" class="btnlink light" onclick="closeEditActivity()">退出</button>
        <button type="submit">保存修改</button>
      </div>
    </form>
  </div>
</div>
<script>
const ACT_DATA = {activity_json};
const PLAN_DATA = {plan_json};
const FILES_DATA = {files_json};
function filesOf(code, kind) {{
  return (FILES_DATA[code] || []).filter(f => f.kind === kind);
}}
function fileRows(code, kind) {{
  const group = filesOf(code, kind);
  if (!group.length) return '<div class="hint">还没有上传</div>';
  return group.map(f =>
    `<div class="plan-item"><span class="plan-name">${{f.name}}</span>` +
    `<button type="button" class="btnlink small danger"` +
    ` onclick="deleteFile('${{code}}',${{f.id}},'${{kind}}')">删除</button></div>`
  ).join('');
}}
function renderEditFiles(code) {{
  document.getElementById('editPlanList').innerHTML = fileRows(code, 'plan');
  document.getElementById('editRosterList').innerHTML = fileRows(code, 'roster');
  document.getElementById('editNoticeList').innerHTML = fileRows(code, 'notice');
}}
function openEditActivity(code) {{
  const d = ACT_DATA[code]; if (!d) return;
  const f = document.getElementById('editActivityForm');
  f.name.value = d.name;
  f.dept_code.value = d.dept_code;
  f.start_date.value = d.start_date;
  f.end_date.value = d.end_date;
  f.dataset.code = code;
  renderEditFiles(code);
  document.getElementById('editActivity').style.display = 'flex';
  document.body.classList.add('modal-open');
}}
function deleteFile(code, id, kind) {{
  const item = (FILES_DATA[code] || []).find(x => x.id === id);
  askConfirm('删除「' + (item ? item.name : '') + '」？保存后不可恢复。', async () => {{
    const r = await fetch('/api/activity/' + encodeURIComponent(code) + '/file/' + id + '/delete',
      {{ method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: '{{}}' }});
    const j = await r.json().catch(() => ({{ok: false, error: '删除失败'}}));
    if (!r.ok || j.ok === false) {{ showToast(j.error || '删除失败', 'error'); return; }}
    FILES_DATA[code] = (FILES_DATA[code] || []).filter(x => x.id !== id);
    PLAN_DATA[code] = filesOf(code, 'plan').map(x => ({{id: x.id, name: x.name}}));
    renderEditFiles(code);
    showToast('已删除', 'ok');
  }});
}}
function closeEditActivity() {{
  document.getElementById('editActivity').style.display = 'none';
  document.body.classList.remove('modal-open');
}}
document.getElementById('editActivityForm').addEventListener('submit', async (e) => {{
  e.preventDefault();
  const f = e.target;
  const code = f.dataset.code;
  const fd = new FormData(f);
  const rosterFile = fd.get('roster');
  const noticeFile = fd.get('notice');
  // 人员清单/活动通知走活动附件接口（各自单份，重传即替换），不混进 update
  fd.delete('roster');
  fd.delete('notice');
  const r = await fetch('/api/activity/' + encodeURIComponent(code) + '/update', {{
    method: 'POST', body: fd}});
  const j = await r.json().catch(() => ({{ok: false, error: '保存失败'}}));
  if (!r.ok || j.ok === false) {{ showToast(j.error || '保存失败', 'error'); return; }}
  for (const [kind, file] of [['roster', rosterFile], ['notice', noticeFile]]) {{
    if (!file || !file.size) continue;
    const fx = new FormData();
    fx.append('kind', kind);
    fx.append('file', file);
    const rr = await fetch('/api/activity/' + encodeURIComponent(code) + '/files',
      {{method: 'POST', body: fx}});
    const jj = await rr.json().catch(() => ({{ok: false, error: '附件上传失败'}}));
    if (!rr.ok || jj.ok === false) {{ showToast(jj.error || '附件上传失败', 'error'); return; }}
  }}
  showToast('已保存', 'ok');
  setTimeout(() => location.reload(), 600);
}});
function openNewActivity(){{
  const box = document.getElementById('newActivity');
  if (!box) return;
  box.style.display = 'flex';
  document.body.classList.add('modal-open');
  const input = box.querySelector('input[name=name]');
  if (input) setTimeout(() => input.focus(), 50);
}}
function closeNewActivity(){{
  const box = document.getElementById('newActivity');
  if (box) box.style.display = 'none';
  document.body.classList.remove('modal-open');
}}
const newActForm = document.getElementById('newActivityForm');
if (newActForm) {{
  newActForm.addEventListener('submit', async (e) => {{
    e.preventDefault();
    const btn = document.getElementById('newActivityBtn');
    btn.disabled = true;
    try {{
      const r = await fetch('/api/activity', {{
        method: 'POST', body: new FormData(newActForm),
        headers: {{'Accept': 'application/json'}}}});
      const j = await r.json().catch(() => ({{ok: false, error: '创建失败（HTTP ' + r.status + '）'}}));
      if (!r.ok || j.ok === false) {{ alert(j.error || '创建失败'); return; }}
      location.href = '/expenses/' + j.code;
    }} finally {{
      btn.disabled = false;
    }}
  }});
}}
if (location.hash === '#new-activity') openNewActivity();
async function archiveAct(code, name){{
  const input = prompt('归档后不可修改。请输入活动全名确认：');
  if (input === null) return;
  const r = await fetch('/api/activity/' + encodeURIComponent(code) + '/archive', {{
    method:'POST', headers:{{'Content-Type':'application/json'}},
    body: JSON.stringify({{confirm_name: input}})}});
  const j = await r.json().catch(()=>({{ok:false,error:'操作失败'}}));
  if (!r.ok || j.ok === false) {{ alert(j.error || '操作失败'); return; }}
  location.reload();
}}
</script>""", account, active="expenses")


def new_activity_page(account, err: str = "") -> bytes:
    depts = _options([(d["code"], f"{d['short']}（{d['full']}）")
                      for d in config.DEPARTMENTS])
    err_html = f"<div class='warn flash' data-kind='error' style='margin-bottom:14px'>{_esc(err)}</div>" if err else ""
    return _shell("添加活动", f"""
<div style="max-width:760px">
  <div style="margin-bottom:14px"><a href="/expenses" class="small" style="text-decoration:none">← 返回活动列表</a></div>
  {err_html}
  <form class="card" method="post" action="/api/activity" enctype="multipart/form-data">
    <h2>添加活动</h2>
    {_req("活动名称")}<input name="name" required maxlength="40">
    {_req("主办部门")}<select name="dept_code" required><option value="">请选择</option>{depts}</select>
    <div class="row">
      <div>{_req("开始日期")}<input type="date" name="start_date" required></div>
      <div>{_req("结束日期")}<input type="date" name="end_date" required></div>
    </div>
    <label>策划案（Word / PDF，可多份）</label>
    <input type="file" name="plan" multiple accept=".doc,.docx,.pdf">
    <label>人员清单（Word / Excel / PDF / CSV）</label>
    <input type="file" name="roster" accept=".doc,.docx,.pdf,.xls,.xlsx,.csv">
    <label>活动通知（Word / PDF / 图片）</label>
    <input type="file" name="notice" accept=".doc,.docx,.pdf,.jpg,.jpeg,.png">
    <div class="hint">三项材料都可以稍后补传；导出决算材料与归档前必须齐全。</div>
    <div style="margin-top:16px"><button type="submit">创建活动</button></div>
  </form>
</div>""", account, active="expenses")


BACK_LINK = ('<a class="btnlink light small" style="text-decoration:none;'
             'background:#fff;color:#1c1c1e" href="/expenses">← 返回活动列表</a>')


def detail_page(activity, rows, account, notice: str = "", err: str = "") -> bytes:
    archived = activity["status"] == "archived"
    can_add = not archived
    can_all = accounts.has_permission(account, "expense.view.all")
    can_dept = accounts.can_approve_expense(account, "dept", activity["dept_code"])
    can_chair = accounts.can_approve_expense(account, "chair", activity["dept_code"])
    can_export = accounts.has_permission(account, "expense.export")
    can_view_stats = accounts.has_permission(account, "expense.view.all")
    can_reorder = accounts.has_permission(account, "expense.reorder") and not archived
    can_edit_files = accounts.has_permission(account, "expense.activity.edit")
    act_files = expenses.list_files(_db(), activity["id"])
    missing_files = expenses.missing_activity_files(_db(), activity["id"])

    entries = []
    for idx, r in enumerate(rows):
        cat = config.EXPENSE_CATEGORY_BY_KEY.get(r["category"], {}).get("name", r["category"])
        editable = r["status"] in ("editing", "rejected")
        mine = r["applicant_id"] == account["id"]
        can_touch = editable and (mine or can_dept)
        # 谁能看这条报销项：申请人本人、主办部门负责人、主席团（can_dept 含主席团）
        can_view_row = mine or can_dept

        def file_btn(kind, label):
            if r["status"] == "voided" or not can_view_row:
                return f"<span class='file-btn off'>{label}</span>"
            group = [f for f in r["files"] if f["kind"] == kind]
            if not group:
                return f"<span class='file-btn off'>{label}</span>"
            first = group[0]
            suffix = f"({len(group)})" if len(group) > 1 else ""
            return (f"<button type='button' class='file-btn'"
                    f" onclick=\"previewFile({first['id']})\">"
                    f"{label}{suffix}</button>")

        ops = []
        if can_touch:
            ops.append(f"<a class='small' href='/expenses/{_esc(activity['code'])}/item/{r['id']}'>编辑</a>")
            ops.append(f"<button class='small primary' onclick=\"submitIt({r['id']})\">提交审核</button>")
        if r["status"] == "submitted":
            stage = "dept" if can_dept and not r["dept_at"] else (
                "chair" if can_chair and r["dept_at"] else "")
            if stage:
                ops.append(f"<button class='small approve' onclick=\"openApprove({r['id']})\">去审批</button>")
        if r["status"] == "approved":
            if can_view_row:
                ops.append(f"<button class='small' onclick=\"openView({r['id']})\">查看详情</button>")
                ops.append(f"<button class='small reject' onclick=\"voidIt({r['id']})\">作废</button>")
            # 导出只在审批通过后出现（与删除互斥）
            if can_export:
                ops.append(f"<a class='small ghost' href='/expenses/{_esc(activity['code'])}/item/{r['id']}/export'>导出</a>")
        can_delete_row = expenses.can_delete(account, r, activity)
        if archived and not accounts.has_permission(account, "expense.unarchive"):
            can_delete_row = False
        if can_delete_row:
            ops.append(f"<button class='small reject' onclick=\"deleteIt({r['id']})\">删除</button>")

        state = STATUS_LABEL.get(r["status"], r["status"])
        if r["status"] == "submitted" and r["dept_at"]:
            state += "（部门通过）"
        # 打回原因不放在表格里（太占地、也不是给全员看的），只标「已打回」；
        # 原因在编辑页和审批记录里能看到

        entries.append(f"""<tr data-id="{r['id']}" data-status="{r['status']}"
        data-cat="{r['category']}" data-applicant="{_esc(r['applicant_name'] or '')}"
        data-key="{_esc((r['item_name'] or '') + ' ' + (r['summary'] or '') + ' ' + (r['applicant_name'] or ''))}"
        {'draggable="true"' if can_reorder else ''}>
<td class="idx">{idx + 1}</td>
<td>{_esc(cat)}</td>
<td>{expenses.amount_text(r['amount_cents'])}</td>
<td>{_esc(r['summary'])}</td>
<td>{_esc(r['applicant_name'])}</td>
<td class="files">{file_btn('order', '订单')}{file_btn('payment', '支付')}{file_btn('invoice', '发票')}{file_btn('note', '说明')}</td>
<td class="state">{_esc(state)}</td>
<td class="ops">{' '.join(ops)}</td>
</tr>""")

    body_rows = "".join(entries) or "<tr><td colspan='8' class='hint'>还没有报销项</td></tr>"
    total = sum(r["amount_cents"] for r in rows if r["status"] != "voided")
    approved_total = sum(r["amount_cents"] for r in rows
                         if r["status"] == "approved")
    import json as _json
    label_map = {"order": "订单", "payment": "支付", "invoice": "发票", "note": "行程单/说明"}
    kind_order = {"order": 0, "payment": 1, "invoice": 2, "note": 3}
    exp_data = {}
    preview_data = {}
    for r in rows:
        mine = r["applicant_id"] == account["id"]
        # 详情只给申请人 / 主办部门负责人 / 主席团看；其他人连数据都不下发
        if not (mine or can_dept):
            continue
        stage = ("dept" if can_dept and not r["dept_at"]
                 else ("chair" if can_chair and r["dept_at"] else ""))
        group = sorted(r.get("files") or [],
                       key=lambda f: (kind_order.get(f["kind"], 9), f["id"]))
        preview_list = [{"u": f"/files/{f['id']}", "m": f["mime"] or "",
                         "l": label_map.get(f["kind"], f["kind"])} for f in group]
        for i, f in enumerate(group):
            preview_data[str(f["id"])] = {"list": preview_list, "i": i}
        exp_data[r["id"]] = {
            "applicant": r["applicant_name"] or "",
            "category": config.EXPENSE_CATEGORY_BY_KEY.get(r["category"], {}).get("name", r["category"]),
            "item_name": r["item_name"] or "",
            "amount": expenses.amount_text(r["amount_cents"]),
            "quantity": r["quantity"] or 1,
            "summary": r["summary"] or "",
            "invoice_no": r["invoice_no"] or "",
            "invoice_code": r["invoice_code"] or "",
            "invoice_type": r["invoice_type"] or "",
            "remit_method": r["remit_method"] or "",
            "public_transfer": r["public_transfer"] or "",
            "state": STATUS_LABEL.get(r["status"], r["status"]),
            "stage": stage,
            "files": [{"label": label_map.get(f["kind"], f["kind"]),
                       "url": f"/files/{f['id']}",
                       "mime": f["mime"] or ""} for f in group],
        }
    exp_data_json = _json.dumps(exp_data, ensure_ascii=False)
    preview_json = _json.dumps(preview_data, ensure_ascii=False).replace("</", "<\\/")

    msg = ""
    if err:
        msg = f"<div class='warn flash' data-kind='error' style='margin-bottom:12px'>{_esc(err)}</div>"
    elif notice:
        msg = f"<div class='hint ok flash' data-kind='ok' style='margin-bottom:12px'>{_esc(notice)}</div>"

    # 归档/撤销归档都不在页面上暴露：归档在列表页，撤销归档由管理员在服务器用
    # `python3 -m app.admin_cli unarchive <活动编号> --reason ...` 处理
    archive_bar = ""

    files_json = __import__("json").dumps(
        [{"id": f["id"], "kind": f["kind"], "name": f["name"],
          "size": f["size"] or 0,
          "url": f"/files/afile/{f['id']}",
          "at": (f["created_at"] or "")[:16]} for f in act_files],
        ensure_ascii=False).replace("</", "<\\/")
    file_kinds_json = __import__("json").dumps(
        [[k, label] for k, label in config.ACTIVITY_FILE_KINDS], ensure_ascii=False)
    file_accept_json = __import__("json").dumps({
        "plan": ",".join(sorted(config.PLAN_EXTS)),
        "roster": ",".join(sorted(config.ROSTER_EXTS)),
        "notice": ",".join(sorted(config.NOTICE_EXTS)),
    }, ensure_ascii=False)
    missing_html = ""
    if missing_files:
        if len(missing_files) == 1:
            names = missing_files[0]
        else:
            names = "、".join(missing_files[:-1]) + "和" + missing_files[-1]
        missing_html = (
            f"<div class='warn' style='margin-bottom:14px'>提示：活动附件缺项"
            f"（缺少{_esc(names)}），请在结项前补齐</div>")

    return _shell("活动详情", f"""
<div class="page-head">
  <div>
    <div class="crumb"><a href="/expenses">活动报销</a> / {_esc(activity['code'])}</div>
    <h2 style="margin:2px 0 8px">{_esc(activity['name'])}</h2>
    <div class="hint">
      {_esc(config.DEPARTMENT_BY_CODE.get(activity['dept_code'], {}).get('full', activity['dept_code']))}
      · {_esc(activity['start_date'])} ~ {_esc(activity['end_date'])}
      · {'已归档' if archived else '进行中'}
    </div>
    <div class="amount-row">
      <div class="amounts">
        <div class="amt">已申报金额：<span>￥{expenses.amount_text(total)}</span></div>
        <div class="amt ok">审批通过金额：<span>￥{expenses.amount_text(approved_total)}</span></div>
      </div>
      {f'<a class="btnlink red" href="/expenses/{_esc(activity['code'])}/export">导出决算材料</a>' if can_export else ''}
    </div>
  </div>
  <div class="head-ops">
    <button type="button" class="btnlink ghost" onclick="openActFiles()">查看活动附件</button>
    {'<a class="btnlink" href="/expenses/' + _esc(activity['code']) + '/item/new">+ 添加报销项</a>' if can_add else ''}
    {archive_bar}
  </div>
</div>
{msg}
{missing_html}
<div class="card items-card">
  <div class="items-head">
    <div style="display:flex;gap:10px;align-items:center">
      <h2 style="margin:0">报销项（{len(rows)}）</h2>
      {'<button type="button" class="btnlink small ghost" onclick="oneClickSort()">一键排序</button>' if can_reorder else ''}
    </div>
    <div class="items-tools">
      <select id="filterStatus">
        <option value="">全部状态</option>
        <option value="editing">待提交</option>
        <option value="submitted">待审批</option>
        <option value="approved">已通过</option>
        <option value="rejected">已驳回</option>
        <option value="voided">已作废</option>
      </select>
      <select id="filterCat">
        <option value="">全部类型</option>
        {''.join(f'<option value="{c["key"]}">{c["name"]}</option>' for c in config.EXPENSE_CATEGORIES)}
      </select>
      <input id="filterApplicant" placeholder="搜索经办人">
      <button type="button" class="btnlink small" onclick="applyFilter()">筛选</button>
      {f'<a class="btnlink small" style="background:#fff;color:#1c1c1e;border:1px solid rgba(0,0,0,.12)" href="/expenses/{_esc(activity['code'])}/stats">活动报销统计</a>' if can_view_stats else ''}
    </div>
  </div>
  <div class="table-wrap tall"><table class="grid-table" id="itemsTable">
    <thead><tr><th>#</th><th>类别</th><th>金额</th><th>用途</th><th>经办人</th>
    <th>附件</th><th>状态</th><th>操作</th></tr></thead>
    <tbody>{body_rows}</tbody></table></div>
  <div class="hint" id="emptyHint" style="display:none">没有符合条件的报销项。</div>
</div>
<div id="approveBox" style="display:none;position:fixed;inset:0;z-index:70;
background:rgba(0,0,0,.55);align-items:center;justify-content:center;padding:20px">
  <div style="background:#fff;border-radius:16px;width:min(1240px,96vw);height:90vh;
  padding:16px 18px 14px;position:relative;display:flex;flex-direction:column">
    <button type="button" onclick="closeApprove()" style="position:absolute;right:14px;top:12px;
      background:#1c1c1e;color:#fff;border:0;border-radius:10px;padding:6px 14px;
      font-size:13px;cursor:pointer">关闭</button>
    <div id="approveBody" style="flex:1 1 auto;min-height:0"></div>
  </div>
</div>
<div id="actFiles" style="display:none;position:fixed;inset:0;z-index:80;
background:rgba(0,0,0,.5);align-items:center;justify-content:center;padding:20px">
  <div style="background:#fff;border-radius:16px;width:min(760px,94vw);max-height:90vh;
  overflow:auto;padding:22px;position:relative">
    <button type="button" onclick="closeActFiles()" style="position:absolute;right:14px;
      top:12px;background:#fff;color:#1c1c1e;border:0;font-size:14px;cursor:pointer">关闭</button>
    <h2 style="margin:0 0 6px">活动附件</h2>
    <div class="hint" style="margin-bottom:14px">策划案可多份；人员清单、活动通知各一份，
      重传即替换旧文件。导出决算材料与归档前必须三类齐全。</div>
    <div id="actFilesBody"></div>
  </div>
</div>
<div id="previewBox" style="display:none;position:fixed;inset:0;z-index:95;
background:rgba(0,0,0,.55);align-items:center;justify-content:center;padding:20px">
  <div style="width:min(1180px,96vw);height:90vh;background:#fff;border-radius:14px;
  overflow:hidden;display:flex;flex-direction:column">
    <div class="pv-bar">
      <span class="pv-title" id="pvTitle">附件预览</span>
      <div class="pv-tools">
        <span id="pvNav" style="display:none;align-items:center;gap:8px">
          <button type="button" id="pvPrev" onclick="pvPrev()">‹ 查看上一项</button>
          <span id="pvCount" style="font-size:12.5px;color:var(--muted)">1 / 1</span>
          <button type="button" id="pvNext" onclick="pvNext()">查看下一项 ›</button>
        </span>
        <span id="pvZoom" style="display:none;align-items:center;gap:8px">
          <button type="button" onclick="zoomImage(-0.2)">－</button>
          <span id="pvScale">100%</span>
          <button type="button" onclick="zoomImage(0.2)">＋</button>
          <button type="button" onclick="zoomImage(0)">复位</button>
        </span>
        <button type="button" class="pv-close" onclick="closePreview()">关闭</button>
      </div>
    </div>
    <div class="pv-body" id="pvBody" style="flex:1 1 auto;overflow:auto;background:#f5f5f7;
    display:flex;align-items:flex-start;justify-content:center"></div>
  </div>
</div>
<style>
.page-head{{display:flex;justify-content:space-between;align-items:flex-start;gap:16px;
flex-wrap:wrap;margin:6px 0 16px}}
.head-ops{{display:flex;gap:10px;align-items:center;flex-wrap:wrap;justify-content:flex-end}}
.crumb{{font-size:12.5px;color:#8e8e93}}
.crumb a{{color:#8e8e93;text-decoration:none}}
.amount-row{{display:flex;justify-content:space-between;align-items:flex-end;gap:16px;
flex-wrap:wrap;margin-top:10px}}
.amounts{{display:flex;flex-direction:column;gap:6px}}
.amt{{font-size:14px;color:var(--muted);font-weight:500}}
.amt span{{font-size:24px;margin-left:6px;color:var(--text);font-weight:650;
font-variant-numeric:tabular-nums}}
.amt.ok{{color:var(--muted)}}
.amt.ok span{{color:var(--ok)}}
.btnlink.red{{background:var(--accent);color:#fff;border:1px solid var(--accent);
box-shadow:0 4px 14px rgba(139,30,45,.22)}}
.cat-bar{{display:flex;gap:8px;flex-wrap:wrap;margin:4px 0 12px}}
.cat-btn{{padding:7px 14px;border-radius:999px;border:1px solid var(--line);
background:#fff;font:inherit;font-size:13px;color:var(--text-2);cursor:pointer;
transition:background .15s var(--ease),border-color .15s var(--ease)}}
.cat-btn:hover{{background:#f6f7f9;border-color:rgba(18,18,22,.14)}}
.cat-btn.on{{background:var(--accent-tint);color:var(--accent-ink);
border-color:rgba(139,30,45,.22);font-weight:600}}
.btnlink.ghost{{background:#fff;color:var(--text);border:1px solid var(--line);
box-shadow:var(--shadow-1)}}
.items-card{{padding:18px 18px 14px}}
.items-head{{display:flex;justify-content:space-between;align-items:center;gap:12px;
flex-wrap:wrap;margin-bottom:10px}}
.items-tools{{display:flex;gap:8px;align-items:center;flex-wrap:wrap;flex:0 0 auto}}
.items-tools select,.items-tools input{{width:auto;flex:0 0 auto;min-width:140px;
padding:8px 12px;border-radius:10px;border:1px solid rgba(0,0,0,.08);
background:rgba(255,255,255,.7);font:inherit;font-size:13px}}
.items-tools .btnlink{{flex:0 0 auto;padding:9px 16px;font-size:13px;border-radius:11px}}
.tall{{max-height:70vh;overflow:auto}}
.grid-table th{{position:sticky;top:0;background:rgba(250,250,250,.95);backdrop-filter:blur(6px);z-index:1}}
.grid-table td,.grid-table th{{padding:10px 8px}}
.grid-table tbody tr{{transition:background .12s ease}}
.grid-table tbody tr:hover{{background:rgba(0,0,0,.02)}}
.grid-table tbody tr.dragging{{opacity:.4}}
.grid-table tbody tr.drop-target{{box-shadow:inset 0 2px 0 #8b1e2d}}
.idx{{color:#8e8e93;width:36px}}
.ops{{white-space:nowrap}}
.ops .small,.ops a.small{{margin-right:4px}}
.ops a.small{{display:inline-block;padding:6px 12px;border-radius:9px;min-height:32px;
background:#fff;border:1px solid var(--line);box-shadow:var(--shadow-1);
color:var(--text);text-decoration:none;font-size:12.5px}}
.ops a.small:hover{{background:#f7f8fa}}
.files{{white-space:nowrap}}
.plan-list{{margin-bottom:8px}}
.plan-item{{display:flex;align-items:center;justify-content:space-between;
gap:10px;font-size:13px;color:#3a3a3c;padding:6px 0;
border-bottom:1px dashed rgba(0,0,0,.06)}}
.plan-item:last-child{{border-bottom:0}}
.plan-name{{flex:1 1 auto;word-break:break-word}}
.plan-item .btnlink{{padding:4px 10px;font-size:12px}}
.ops .btnlink.dark,.ops a.btnlink.dark{{background:#fff;color:var(--text);
border:1px solid rgba(18,18,22,.16);text-decoration:none;box-shadow:var(--shadow-1)}}
.ops .btnlink.dark:hover,.ops a.btnlink.dark:hover{{background:#f4f5f7;color:var(--text)}}
.ops .btnlink.light,.ops a.btnlink.light{{background:#fff;color:var(--text);
border:1px solid var(--line);text-decoration:none;box-shadow:var(--shadow-1)}}
.ops .btnlink.light:hover,.ops a.btnlink.light:hover{{background:#f7f8fa}}
.ops button.small:not(.approve):not(.reject){{background:#fff;color:var(--text);
border:1px solid var(--line);box-shadow:var(--shadow-1)}}
.ops button.small:not(.approve):not(.reject):hover{{background:#f7f8fa}}
/* 提交审核：唯一的黑底主按钮 */
.ops button.small.primary{{background:#1c1c1e;color:#fff;border:1px solid #1c1c1e;
box-shadow:var(--shadow-1)}}
.ops button.small.primary:hover{{background:#2c2c33;color:#fff}}
.ops .btnlink.danger,.ops a.btnlink.danger{{background:var(--danger-weak);
color:var(--danger);border:1px solid rgba(165,37,28,.24);text-decoration:none}}
.file-btn{{display:inline-block;padding:6px 12px;border-radius:9px;font-size:12.5px;
background:#fff;border:1px solid var(--line);box-shadow:var(--shadow-1);
color:var(--text);text-decoration:none;margin-right:4px}}
.file-btn:hover{{background:#f7f8fa}}
.file-btn.off{{opacity:.35}}
.req{{color:#c0392b;margin-right:4px}}
.pv-bar{{display:flex;justify-content:space-between;align-items:center;
padding:10px 14px;border-bottom:1px solid rgba(0,0,0,.08);background:#fff}}
.pv-title{{font-size:14px;font-weight:600}}
.pv-tools{{display:flex;gap:8px;align-items:center}}
.pv-tools button{{background:#fff;color:#1c1c1e;border:1px solid rgba(0,0,0,.14);
border-radius:8px;padding:5px 12px;font-size:13px;cursor:pointer}}
.pv-tools .pv-close{{background:#1c1c1e;color:#fff;border-color:#1c1c1e}}
.pv-tools button:disabled{{opacity:.4;cursor:not-allowed}}
/* 审批弹窗：左详情 + 右附件预览（一屏两窗格） */
.ap-grid{{display:grid;grid-template-columns:360px minmax(0,1fr);gap:16px;height:100%}}
@media(max-width:980px){{.ap-grid{{grid-template-columns:1fr;height:auto}}}}
.ap-left{{min-width:0;overflow:auto;padding:4px 2px 0;display:flex;flex-direction:column}}
.ap-left .kv{{font-size:13.5px}}
.ap-actions{{margin-top:auto;padding-top:18px;display:flex;gap:8px;flex-wrap:wrap;align-items:center}}
.ap-actions #rejectReason{{flex:1 1 120px;min-width:0;padding:8px 12px;border-radius:10px;
border:1px solid rgba(0,0,0,.12);font-size:13px}}
.ap-right{{min-width:0;display:flex;flex-direction:column;border:1px solid rgba(0,0,0,.08);
border-radius:12px;overflow:hidden;background:#f5f5f7}}
.ap-tabs{{display:flex;gap:6px;flex-wrap:wrap;padding:8px 10px;background:#fff;
border-bottom:1px solid rgba(0,0,0,.08)}}
.ap-tab{{padding:6px 12px;border-radius:8px;border:1px solid rgba(0,0,0,.1);
background:#f5f5f7;color:#1c1c1e;font:inherit;font-size:13px;cursor:pointer}}
.ap-tab.on{{background:rgba(139,30,45,.10);border-color:rgba(139,30,45,.25);
color:#8b1e2d;font-weight:600}}
.ap-pv{{flex:1 1 auto;min-height:0;display:flex;flex-direction:column;overflow:hidden}}
.ap-zoombar{{display:flex;gap:8px;align-items:center;padding:6px 10px;background:#fff;
border-bottom:1px solid rgba(0,0,0,.06);font-size:12.5px;color:#3a3a3c}}
.ap-zoombar button{{background:#fff;color:#1c1c1e;border:1px solid rgba(0,0,0,.12);
border-radius:7px;padding:3px 10px;font-size:12.5px;cursor:pointer}}
.ap-canvas{{flex:1 1 auto;overflow:auto;padding:10px;display:flex;
align-items:flex-start;justify-content:center}}
.ap-canvas img{{max-width:100%;height:auto;background:#fff;
box-shadow:0 4px 20px rgba(0,0,0,.10)}}
.ap-frame{{flex:1 1 auto;width:100%;height:100%;border:0;background:#fff}}
/* 活动附件弹窗 */
.af-group{{border-top:1px solid rgba(0,0,0,.07);padding:12px 0 14px}}
.af-group:first-child{{border-top:0}}
.af-head{{display:flex;justify-content:space-between;align-items:baseline;gap:10px;
margin-bottom:6px}}
.af-row{{display:flex;align-items:center;gap:10px;padding:5px 0;font-size:13.5px}}
.af-name{{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;
white-space:nowrap;color:#1c1c1e;text-decoration:none}}
.af-name:hover{{color:#8b1e2d;text-decoration:underline}}
.af-meta{{flex:0 0 auto;font-size:12px;color:#8e8e93}}
.af-up{{display:flex;gap:8px;align-items:center;margin-top:8px;flex-wrap:wrap}}
.af-up input[type=file]{{flex:1 1 220px;min-width:0;padding:8px 10px;border-radius:10px;
background:#f5f5f7;border:1px solid rgba(0,0,0,.08);font-size:13px}}
</style>
<script>
async function post(url, data){{
  const r = await fetch(url, {{method:'POST', headers:{{'Content-Type':'application/json'}},
    body: JSON.stringify(data || {{}})}});
  const j = await r.json().catch(()=>({{ok:false, error:'操作失败'}}));
  if (!r.ok || j.ok === false) {{ alert(j.error || '操作失败'); return false; }}
  return true;
}}
async function submitIt(id){{ if (await post('/api/expense/' + id + '/submit')) location.reload(); }}
async function approveIt(id, stage){{ if (await post('/api/expense/' + id + '/approve/' + stage)) location.reload(); }}
async function rejectIt(id){{
  const reason = prompt('打回理由'); if (!reason) return;
  if (await post('/api/expense/' + id + '/reject', {{reason}})) location.reload();
}}
async function voidIt(id){{
  const reason = prompt('作废原因'); if (!reason) return;
  if (await post('/api/expense/' + id + '/void', {{reason}})) location.reload();
}}
const EXP_DATA = {exp_data_json};
const ACT_CODE = "{activity['code']}";
const CAN_EDIT_FILES = {"true" if (can_edit_files and not archived) else "false"};
const ACT_FILES = {files_json};
const FILE_KINDS = {file_kinds_json};
const FILE_ACCEPT = {file_accept_json};
function fmtSize(n) {{
  if (!n) return '';
  if (n < 1024) return n + ' B';
  if (n < 1048576) return Math.round(n / 1024) + ' KB';
  return (n / 1048576).toFixed(1) + ' MB';
}}
function openActFiles() {{
  renderActFiles();
  document.getElementById('actFiles').style.display = 'flex';
  document.body.classList.add('modal-open');
}}
function closeActFiles() {{
  document.getElementById('actFiles').style.display = 'none';
  document.body.classList.remove('modal-open');
}}
function renderActFiles() {{
  const body = document.getElementById('actFilesBody');
  body.innerHTML = FILE_KINDS.map(([kind, label]) => {{
    const group = ACT_FILES.filter(f => f.kind === kind);
    const rows = group.length ? group.map(f => `
      <div class="af-row">
        <a class="af-name" href="${{f.url}}" target="_blank" rel="noopener">${{f.name}}</a>
        <span class="af-meta">${{f.at || ''}} ${{f.size ? '· ' + fmtSize(f.size) : ''}}</span>
        <a class="btnlink small light" href="${{f.url}}" download="${{f.name}}">下载</a>
        ${{CAN_EDIT_FILES ? `<button type="button" class="btnlink small danger" onclick="delActFile(${{f.id}})">删除</button>` : ''}}
      </div>`).join('')
      : '<div class="hint" style="margin:2px 0 8px">还没有上传</div>';
    const upload = CAN_EDIT_FILES ? `
      <div class="af-up">
        <input type="file" id="af-${{kind}}" accept="${{FILE_ACCEPT[kind] || ''}}">
        <button type="button" class="btnlink small" onclick="uploadActFile('${{kind}}')">${{group.length ? '重传替换' : '上传'}}</button>
      </div>` : '';
    return `<div class="af-group">
      <div class="af-head"><b>${{label}}</b>
        <span class="hint">${{group.length ? group.length + ' 个文件' : '缺失'}}</span></div>
      ${{rows}}${{upload}}</div>`;
  }}).join('');
}}
async function uploadActFile(kind) {{
  const input = document.getElementById('af-' + kind);
  if (!input || !input.files || !input.files.length) {{ alert('请先选择文件'); return; }}
  const fd = new FormData();
  fd.append('kind', kind);
  fd.append('file', input.files[0]);
  const r = await fetch('/api/activity/' + encodeURIComponent(ACT_CODE) + '/files',
    {{method: 'POST', body: fd}});
  const j = await r.json().catch(() => ({{ok: false, error: '上传失败（HTTP ' + r.status + '）'}}));
  if (!r.ok || j.ok === false) {{ alert(j.error || '上传失败'); return; }}
  location.reload();
}}
async function delActFile(id) {{
  if (!confirm('删除后不可恢复，确定删除这个附件？')) return;
  const r = await fetch('/api/activity/' + encodeURIComponent(ACT_CODE) + '/file/' + id + '/delete',
    {{method: 'POST', headers: {{'Content-Type': 'application/json'}}, body: '{{}}'}});
  const j = await r.json().catch(() => ({{ok: false, error: '删除失败'}}));
  if (!r.ok || j.ok === false) {{ alert(j.error || '删除失败'); return; }}
  location.reload();
}}
if (location.hash === '#files') openActFiles();
function openView(id) {{ openApprove(id, true); }}
function openApprove(id, viewOnly) {{
  const d = EXP_DATA[id]; if (!d) return;
  const files = (d.files || []);
  const tabs = files.length ? files.map((f, i) =>
    `<button type="button" class="ap-tab${{i === 0 ? ' on' : ''}}"` +
    ` data-url="${{f.url}}" data-mime="${{f.mime || ''}}"` +
    ` onclick="apPreview(this)">${{f.label}}</button>`
  ).join(' ') : '<span class="hint">没有附件</span>';
  const actions = viewOnly ? '' : `
        <div class="ap-actions">
          <button class="small approve" onclick="modalApproveExp(${{id}},'${{d.stage}}')">审批通过</button>
          <input id="rejectReason" placeholder="打回理由">
          <button class="small reject" onclick="modalRejectExp(${{id}},'${{d.stage}}')">打回</button>
        </div>`;
  document.getElementById('approveBody').innerHTML = `
    <div class="ap-grid">
      <div class="ap-left">
        <h2 style="margin:0 0 12px">报销项详情</h2>
        <div class="kv">
          <dt>经办人</dt><dd>${{d.applicant}}</dd>
          <dt>报销类别</dt><dd>${{d.category}}</dd>
          <dt>购买内容</dt><dd>${{d.item_name}}</dd>
          <dt>金额</dt><dd>￥${{d.amount}}（数量 ${{d.quantity}}）</dd>
          <dt>用途</dt><dd>${{d.summary}}</dd>
          <dt>发票号码</dt><dd>${{d.invoice_no}}</dd>
          <dt>发票代码</dt><dd>${{d.invoice_code || '—'}}</dd>
          <dt>发票类型</dt><dd>${{d.invoice_type}}</dd>
          <dt>汇款方式</dt><dd>${{d.remit_method}}</dd>
          <dt>是否对公</dt><dd>${{d.public_transfer}}</dd>
          <dt>审批状态</dt><dd>${{d.state}}</dd>
        </div>${{actions}}
      </div>
      <div class="ap-right">
        <div class="ap-tabs">${{tabs}}</div>
        <div class="ap-pv" id="apPv">
          <div class="hint" style="padding:24px">点上方附件标签查看内容</div>
        </div>
      </div>
    </div>`;
  document.getElementById('approveBox').style.display = 'flex';
  document.body.classList.add('modal-open');
  const first = document.querySelector('.ap-tab');
  if (first) apPreview(first);
}}
let apScale = 1;
function apPreview(btn) {{
  document.querySelectorAll('.ap-tab').forEach(b => b.classList.toggle('on', b === btn));
  const url = btn.dataset.url, mime = btn.dataset.mime || '';
  const pv = document.getElementById('apPv');
  apScale = 1;
  if (mime.indexOf('image/') === 0) {{
    pv.innerHTML = `<div class="ap-zoombar">
        <button type="button" onclick="apZoom(-0.2)">－</button>
        <span id="apScale">100%</span>
        <button type="button" onclick="apZoom(0.2)">＋</button>
        <button type="button" onclick="apZoom(0)">复位</button>
      </div>
      <div class="ap-canvas"><img id="apImg" src="${{url}}" alt=""></div>`;
  }} else {{
    pv.innerHTML = `<iframe src="${{url}}" class="ap-frame" title="附件预览"></iframe>`;
  }}
}}
function apZoom(delta) {{
  const img = document.getElementById('apImg');
  if (!img) return;
  if (delta === 0) {{
    apScale = 1;
    img.style.width = 'auto';
    img.style.maxWidth = '100%';
  }} else {{
    apScale = Math.min(4, Math.max(0.2, apScale + delta));
    img.style.maxWidth = 'none';
    img.style.width = Math.round(img.naturalWidth * apScale) + 'px';
  }}
  const label = document.getElementById('apScale');
  if (label) label.textContent = Math.round(apScale * 100) + '%';
}}
function closeApprove() {{
  document.getElementById('approveBox').style.display = 'none';
  const body = document.getElementById('approveBody');
  if (body) body.innerHTML = '';
  const preview = document.getElementById('previewBox');
  if (!preview || preview.style.display !== 'flex') {{
    document.body.classList.remove('modal-open');
  }}
}}
async function modalApproveExp(id, stage) {{
  if (await post('/api/expense/' + id + '/approve/' + stage, {{}})) location.reload();
}}
async function modalRejectExp(id, stage) {{
  const el = document.getElementById('rejectReason');
  const reason = (el && el.value || '').trim();
  if (!reason) {{ alert('请填写打回理由'); if (el) el.focus(); return; }}
  if (await post('/api/expense/' + id + '/reject/' + stage, {{reason}})) location.reload();
}}
let pvScale = 1;
let pvList = [];
let pvIndex = 0;
const PREVIEW = {preview_json};
function preview(url, mime) {{
  pvList = [{{u: url, m: mime || '', l: ''}}];
  pvIndex = 0;
  renderPreview();
}}
function previewFile(fid) {{
  const p = PREVIEW[String(fid)];
  if (!p || !p.list || !p.list.length) return;
  pvList = p.list;
  pvIndex = p.i || 0;
  renderPreview();
}}
function pvPrev() {{ if (pvIndex > 0) {{ pvIndex--; renderPreview(); }} }}
function pvNext() {{
  if (pvIndex < pvList.length - 1) {{ pvIndex++; renderPreview(); }}
}}
function renderPreview() {{
  const box = document.getElementById('previewBox');
  if (!box || !pvList.length) return;
  const item = pvList[pvIndex] || pvList[0];
  const isImage = (item.m || '').indexOf('image/') === 0;
  const body = document.getElementById('pvBody');
  pvScale = 1;
  body.innerHTML = isImage
    ? '<img id="pvImg" src="' + item.u + '" style="max-width:100%;height:auto;' +
      'background:#fff;box-shadow:0 4px 24px rgba(0,0,0,.12)">'
    : '<iframe src="' + item.u + '" style="width:100%;height:100%;' +
      'border:0;background:#fff"></iframe>';
  const zoom = document.getElementById('pvZoom');
  if (zoom) zoom.style.display = isImage ? 'flex' : 'none';
  const scale = document.getElementById('pvScale');
  if (scale) scale.textContent = '100%';
  const many = pvList.length > 1;
  const nav = document.getElementById('pvNav');
  if (nav) nav.style.display = many ? 'flex' : 'none';
  const prev = document.getElementById('pvPrev'), next = document.getElementById('pvNext');
  if (prev) prev.disabled = pvIndex <= 0;
  if (next) next.disabled = pvIndex >= pvList.length - 1;
  const count = document.getElementById('pvCount');
  if (count) count.textContent = (pvIndex + 1) + ' / ' + pvList.length;
  const title = document.getElementById('pvTitle');
  if (title) {{
    title.textContent = '附件预览' + (many ? '（' + (pvIndex + 1) + '/' + pvList.length + '）' : '');
  }}
  box.style.display = 'flex';
  document.body.classList.add('modal-open');
}}
function zoomImage(delta) {{
  const img = document.getElementById('pvImg');
  if (!img) return;
  if (delta === 0) {{
    pvScale = 1;
    img.style.maxWidth = '100%';
    img.style.width = 'auto';
  }} else {{
    pvScale = Math.min(4, Math.max(0.2, pvScale + delta));
    img.style.maxWidth = 'none';
    img.style.width = Math.round(img.naturalWidth * pvScale) + 'px';
  }}
  const label = document.getElementById('pvScale');
  if (label) label.textContent = Math.round(pvScale * 100) + '%';
}}
function closePreview() {{
  const box = document.getElementById('previewBox');
  if (box) box.style.display = 'none';
  const body = document.getElementById('pvBody');
  if (body) body.innerHTML = '';
  pvScale = 1;
  const approve = document.getElementById('approveBox');
  if (!approve || approve.style.display !== 'flex') {{
    document.body.classList.remove('modal-open');
  }}
}}
async function deleteIt(id){{
  askConfirm('删除后不可恢复，确定删除这条报销项？', async () => {{
    if (await post('/api/expense/' + id + '/delete', {{}})) location.reload();
  }});
}}
async function oneClickSort(){{
  if (!confirm('一键排序会打乱拖动排序结果，是否继续？')) return;
  if (await post('/api/activity/{activity['id']}/sort', {{}})) location.reload();
}}

// —— 筛选：状态 + 类型 + 经办人 ——
const statusSel = document.getElementById('filterStatus');
const catSel = document.getElementById('filterCat');
const applicantInput = document.getElementById('filterApplicant');
function applyFilter(){{
  const s = statusSel.value, c = catSel.value, k = (applicantInput.value || '').trim();
  let shown = 0;
  document.querySelectorAll('#itemsTable tbody tr[data-id]').forEach(tr => {{
    const okStatus = !s || tr.dataset.status === s;
    const okCat = !c || tr.dataset.cat === c;
    const okKey = !k || (tr.dataset.applicant || '').indexOf(k) >= 0;
    const show = okStatus && okCat && okKey;
    tr.style.display = show ? '' : 'none';
    if (show) shown++;
  }});
  document.getElementById('emptyHint').style.display = shown ? 'none' : '';
}}
if (applicantInput) applicantInput.oninput = applyFilter;
if (statusSel) statusSel.onchange = applyFilter;
if (catSel) catSel.onchange = applyFilter;

// —— 拖动排序（仅主席团） ——
const draggable = {str(can_reorder).lower()};
if (draggable) {{
  let dragEl = null;
  document.querySelectorAll('#itemsTable tbody tr[data-id]').forEach(tr => {{
    tr.addEventListener('dragstart', e => {{ dragEl = tr; tr.classList.add('dragging'); }});
    tr.addEventListener('dragend', () => {{ tr.classList.remove('dragging');
      document.querySelectorAll('.drop-target').forEach(x => x.classList.remove('drop-target')); }});
    tr.addEventListener('dragover', e => {{
      e.preventDefault();
      if (!dragEl || dragEl === tr) return;
      tr.classList.add('drop-target');
    }});
    tr.addEventListener('dragleave', () => tr.classList.remove('drop-target'));
    tr.addEventListener('drop', async e => {{
      e.preventDefault(); tr.classList.remove('drop-target');
      if (!dragEl || dragEl === tr) return;
      const tbody = tr.parentNode;
      const rows = [...tbody.querySelectorAll('tr[data-id]')];
      const from = rows.indexOf(dragEl), to = rows.indexOf(tr);
      if (from < to) tr.after(dragEl); else tr.before(dragEl);
      const ids = [...tbody.querySelectorAll('tr[data-id]')].map(x => +x.dataset.id);
      tbody.querySelectorAll('tr[data-id]').forEach((x, i) => {{
        const c = x.querySelector('.idx'); if (c) c.textContent = i + 1;
      }});
      await post('/api/activity/{activity['id']}/reorder', {{ids}});
    }});
  }});
}}
</script>""", account, active="expenses", top_left=BACK_LINK)


def item_form_page(activity, account, row=None, err: str = "") -> bytes:
    cats = _options([(c["key"], c["name"]) for c in config.EXPENSE_CATEGORIES],
                    row["category"] if row else "")
    types = _options([(t, t) for t in config.INVOICE_TYPES],
                     row["invoice_type"] if row else "")
    remits = _options([(t, t) for t in config.REMIT_METHODS],
                      row["remit_method"] if row else "转卡")
    public = _options([(t, t) for t in config.YES_NO],
                      row["public_transfer"] if row else "否")
    action = (f"/api/expense/{row['id']}" if row
              else f"/api/expense?activity={activity['code']}")
    err_html = f"<div class='warn flash' data-kind='error' style='margin-bottom:14px'>{_esc(err)}</div>" if err else ""
    reject_html = ""
    if row and row["status"] == "rejected" and row["reject_reason"]:
        stage = "部门" if (row["reject_stage"] or "dept") == "dept" else "主席团"
        reject_html = (f"<div class='warn' style='margin-bottom:14px'>"
                       f"{stage}打回原因：{_esc(row['reject_reason'])}"
                       f"<br><span class='hint'>改完点「保存」，再在活动详情页点「提交审核」重新送审。</span>"
                       f"</div>")
    kind_label = {"order": "订单截图", "payment": "支付记录",
                  "invoice": "发票（PDF）", "note": "行程单/说明文件"}
    groups = {k: [] for k in kind_label}
    if row and row.get("files"):
        for f in row["files"]:
            groups.setdefault(f["kind"], []).append(f)

    def up_group(kind: str, accept: str, required: bool) -> str:
        label = kind_label[kind]
        head = f"<span class='req'>*</span>{label}" if required else label
        rows = "".join(
            f"<div class='up-row existing'><span class='fname'>{_esc(f['name'])}</span>"
            f"<label class='rm'><input type='checkbox' class='rmbox' value='{f['id']}'> 删除</label></div>"
            for f in groups.get(kind, []))
        return f"""
<div class="up-group">
  <div class="up-label">{head}</div>
  <div class="up-rows" id="rows-{kind}">
    <div class="up-row"><input type="file" name="{kind}" accept="{accept}"></div>
    {rows}
  </div>
  <button type="button" class="link-add" onclick="addUpRow('{kind}','{accept}')">＋ 添加其它文件</button>
</div>"""

    upload_html = (up_group("order", "image/*", True)
                   + up_group("payment", "image/*", True)
                   + up_group("invoice", "application/pdf", True)
                   + up_group("note", "image/*,application/pdf", False))
    amount = ((row["amount_cents"] or 0) / 100) if row else ""
    qty = row["quantity"] if row and row.get("quantity") else 1
    return _shell("报销项", f"""
<div style="max-width:820px">
  <div style="margin-bottom:14px"><a href="/expenses/{_esc(activity['code'])}"
    class="small" style="text-decoration:none">← 返回活动</a></div>
  {err_html}
  {reject_html}
  <form class="card" method="post" action="{action}" enctype="multipart/form-data">
    <h2>{"编辑报销项" if row else "添加报销项"}</h2>
    <div class="row">
      <div>{_req("报销类别")}<select name="category" required><option value="">请选择</option>{cats}</select></div>
      <div>{_req("购买内容")}<input name="item_name" required maxlength="100"
        value="{_esc(row['item_name']) if row else ''}" placeholder="如：打印物料"></div>
    </div>
    <div class="row">
      <div>{_req("购买数量")}<input name="quantity" id="qty" type="number" min="1" max="999" required
        value="{qty}"></div>
      <div>{_req("金额（元）")}<input name="amount" id="amountInput" required inputmode="decimal"
        value="{amount}" placeholder="直接填总金额"></div>
    </div>
    <div class="amount-box">金额：<b id="amountPreview">0.00</b> 元</div>
    {_req("用途说明")}<input name="summary" required maxlength="100"
      value="{_esc(row['summary']) if row else ''}">
    {_req("发票号码")}<input name="invoice_no" required maxlength="40"
      value="{_esc(row['invoice_no']) if row else ''}">
    <div class="row">
      <div><label>发票代码（选填）</label><input name="invoice_code" maxlength="40"
        value="{_esc(row['invoice_code']) if row else ''}"></div>
      <div>{_req("发票类型")}<select name="invoice_type" required><option value="">请选择</option>{types}</select></div>
    </div>
    <div class="row">
      <div>{_req("汇款方式")}<select name="remit_method" required>{remits}</select></div>
      <div>{_req("是否对公转账")}<select name="public_transfer" required>{public}</select></div>
    </div>

    <h2 style="margin-top:22px">附件</h2>
    <div class="hint">交通费请另行提供平台下载的行程单；若发票金额与实际付款金额不符，请上传一份说明文件。</div>
    <input type="hidden" name="remove_files" id="removeFiles">
    {upload_html}
    <div style="margin-top:16px"><button type="submit">保存</button></div>
  </form>
</div>
<style>
.req{{color:#c0392b;margin-right:4px}}
.up-group{{border:1px solid rgba(0,0,0,.10);border-radius:12px;padding:12px 14px;
margin-top:12px;background:rgba(255,255,255,.6)}}
.up-label{{font-size:13px;color:#3a3a3c;margin-bottom:8px;font-weight:600}}
.up-rows{{display:flex;flex-direction:column;gap:8px}}
.up-row{{display:flex;align-items:center;gap:10px}}
.up-row.existing{{background:rgba(0,0,0,.03);padding:6px 10px;border-radius:8px}}
.up-row .fname{{flex:1 1 auto;font-size:13px;color:#3a3a3c}}
.up-row .rm{{font-size:12px;color:#b3261e;display:flex;gap:6px;align-items:center}}
.up-row .rm input{{width:auto}}
.link-add{{margin-top:8px;background:none;border:0;color:#1a73e8;font-size:13px;
cursor:pointer;padding:0}}
.reset-btn{{background:none;border:0;color:#b3261e;font-size:12px;margin-left:8px;cursor:pointer}}
.amount-box{{margin:16px 0 4px;font-size:14px;color:var(--muted)}}
.amount-box b{{font-size:36px;color:var(--accent);font-weight:650;letter-spacing:-.02em;
font-variant-numeric:tabular-nums;margin:0 6px}}
#approveBox{{backdrop-filter:blur(6px);-webkit-backdrop-filter:blur(6px)}}
#actFiles{{backdrop-filter:blur(6px);-webkit-backdrop-filter:blur(6px)}}
</style>
<script>
function addUpRow(kind, accept) {{
  const box = document.getElementById('rows-' + kind);
  const div = document.createElement('div');
  div.className = 'up-row';
  div.innerHTML = '<input type="file" name="' + kind + '" accept="' + accept + '">' +
    '<button type="button" class="reset-btn" onclick="this.parentNode.remove()">移除</button>';
  box.appendChild(div);
}}
const formEl = document.querySelector('form.card');
if (formEl) formEl.addEventListener('submit', () => {{
  const ids = [...document.querySelectorAll('.rmbox:checked')].map(c => c.value);
  document.getElementById('removeFiles').value = ids.join(',');
}});
const amountInput = document.getElementById('amountInput');
const preview = document.getElementById('amountPreview');
function calc(){{
  const v = parseFloat((amountInput.value || '0').replace(/,/g, '')) || 0;
  preview.textContent = v.toFixed(2);
}}
if (amountInput) {{ amountInput.oninput = calc; calc(); }}
</script>""", account, active="expenses")


# ---------------------------------------------------------------- 路由

def handle(h, path: str, method: str) -> bool:
    if method == "GET":
        return _get(h, path)
    return _post(h, path)


def _get(h, path: str) -> bool:
    account = web_v2.current_account(h)
    if path.startswith("/files/"):
        return _serve_file(h, path, account)
    if not account:
        return False
    if path == "/expenses":
        h.html(list_page(expenses.list_activities(_db()), account))
        return True
    if path == "/expenses/new":
        h.redirect("/expenses#new-activity")
        return True
    if path.startswith("/expenses/"):
        parts = path.strip("/").split("/")
        code = parts[1]
        activity = expenses.get_activity_by_code(_db(), code)
        if not activity:
            h.html(_shell("未找到", "<div class='card'>活动不存在。</div>"), 404)
            return True
        if len(parts) == 2:
            rows = expenses.list_expenses(_db(), activity["id"], account)
            notice = "已保存" if "saved=1" in h.path else ""
            h.html(detail_page(activity, rows, account, notice=notice))
            return True
        if len(parts) == 3 and parts[2] == "stats":
            if not accounts.has_permission(account, "expense.view.all"):
                h.html(_shell("无权查看", "<div class='card'>只有主席团可以查看报销统计。</div>"), 403)
                return True
            from . import web_stats
            rows = expenses.list_expenses(_db(), activity["id"], account)
            h.html(web_stats.expense_stats_page(activity, rows, account))
            return True
        if len(parts) == 3 and parts[2] == "export":
            if not accounts.has_permission(account, "expense.export"):
                h.html(_shell("无权导出", "<div class='card'>只有主席团可以导出。</div>"), 403)
                return True
            missing = expenses.missing_activity_files(_db(), activity["id"])
            if missing:
                h.html(_shell("材料不齐", f"""
<div class='card'>
  <h2>还缺活动附件</h2>
  <p>导出决算材料前请先在「查看活动附件」里上传：<strong>{_esc('、'.join(missing))}</strong>。</p>
  <p style="margin-top:14px"><a class="btnlink light small" style="text-decoration:none"
     href="/expenses/{_esc(activity['code'])}">返回活动</a></p>
</div>"""), 400)
                return True
            from . import exports
            rows = expenses.list_expenses(_db(), activity["id"], account)
            ghosts = accounts.ghost_ids(_db())
            rows = [r for r in rows if r["applicant_id"] not in ghosts]
            # 只导出「审批通过」的条目；编辑中/待审/打回/作废一律不进决算
            rows = exports.exportable_rows(rows)
            if not rows:
                h.html(_shell("暂无可导出的内容", f"""
<div class='card'>
  <h2>还没有审批通过的报销项</h2>
  <p>决算材料只收录<strong>审批通过</strong>的报销项。编辑中、待审批、被打回、已作废的条目都不会导出。</p>
  <p style="margin-top:14px"><a class="btnlink light small" style="text-decoration:none"
     href="/expenses/{_esc(activity['code'])}">返回活动</a></p>
</div>"""), 400)
                return True
            staff = _staff_info([r["student_id"] for r in rows])
            data, filename = exports.export_zip(
                activity, rows, staff, files=expenses.list_files(_db(), activity["id"]))
            h.send(200, data, "application/zip", {
                "Content-Disposition": _attachment(filename),
                "Cache-Control": "no-store"})
            return True
        if len(parts) == 5 and parts[2] == "item" and parts[4] == "export":
            if not accounts.has_permission(account, "expense.export"):
                h.html(_shell("无权导出", "<div class='card'>只有主席团可以导出。</div>"), 403)
                return True
            row = expenses.get_expense(_db(), int(parts[3])) if parts[3].isdigit() else None
            if not row or row["activity_id"] != activity["id"]:
                h.html(_shell("未找到", "<div class='card'>报销项不存在。</div>"), 404)
                return True
            if row["status"] != "approved":
                h.html(_shell("不能导出", "<div class='card'>只有<strong>审批通过</strong>的"
                                        "报销项才能导出。</div>"), 400)
                return True
            files = expenses.files_of(_db(), row["id"])
            row = dict(row)
            row["files"] = files
            from . import exports
            data, filename = exports.single_expense_zip(activity, row)
            h.send(200, data, "application/zip", {
                "Content-Disposition": _attachment(filename),
                "Cache-Control": "no-store"})
            return True
        if len(parts) == 4 and parts[2] == "item":
            if parts[3] == "new":
                h.html(item_form_page(activity, account))
                return True
            row = expenses.get_expense(_db(), int(parts[3])) if parts[3].isdigit() else None
            if not row or row["activity_id"] != activity["id"]:
                h.html(_shell("未找到", "<div class='card'>报销项不存在。</div>"), 404)
                return True
            can_edit_row = (row["applicant_id"] == account["id"]
                            or accounts.can_approve_expense(
                                account, "dept", activity["dept_code"]))
            if not can_edit_row:
                h.html(_shell("无权编辑", """
<div class="card">
  <h2>无权编辑这条报销项</h2>
  <p>只能由申请人本人、活动主办部门的负责人或主席团编辑；其他部门不能代改。</p>
</div>"""), 403)
                return True
            files = expenses.files_of(_db(), row["id"])
            row = dict(row)
            row["files"] = files
            h.html(item_form_page(activity, account, row=row))
            return True
    return False


def _resolve_activity(token: str):
    """路由里活动既可能用数据库 id，也可能用 11 位活动编号。"""
    if token.isdigit():
        found = expenses.get_activity(_db(), int(token))
        if found:
            return found
    return expenses.get_activity_by_code(_db(), token)


def _staff_info(student_ids: list[str]) -> dict[str, dict]:
    ids = [s for s in set(student_ids) if s]
    if not ids:
        return {}
    marks = ",".join("?" * len(ids))
    with _db().connect() as conn:
        rows = conn.execute(
            f"SELECT student_id, card_no, phone, display_name FROM admin"
            f" WHERE student_id IN ({marks})", tuple(ids)).fetchall()
    return {r["student_id"]: {"card_no": r["card_no"] or "",
                              "phone": r["phone"] or "",
                              "name": r["display_name"] or ""} for r in rows}


def _serve_file(h, path: str, account) -> bool:
    from pathlib import Path

    if not account:
        h.redirect("/login")
        return True
    parts = path.strip("/").split("/")
    try:
        if parts[1] == "afile" and len(parts) == 3:
            fid = int(parts[2]) if parts[2].isdigit() else 0
            with _db().connect() as conn:
                f = conn.execute("SELECT * FROM activity_file WHERE id=?",
                                 (fid,)).fetchone()
            if not f:
                h.send(404, b"not found", "text/plain")
                return True
            p = Path(f["path"])
            if not p.exists():
                h.send(404, b"not found", "text/plain")
                return True
            h.send(200, p.read_bytes(), uploads.guess_mime(p.suffix.lower()), {
                "Content-Disposition": _inline(f["name"] or p.name),
                "Cache-Control": "no-store"})
            return True
        if parts[1] == "plan" and len(parts) == 3:
            activity = expenses.get_activity(_db(), int(parts[2]))
            if not activity or not activity["plan_path"]:
                h.send(404, b"not found", "text/plain")
                return True
            p = Path(activity["plan_path"])
            if not p.exists():
                h.send(404, b"not found", "text/plain")
                return True
            h.send(200, p.read_bytes(), uploads.guess_mime(p.suffix.lower()), {
                "Content-Disposition": _inline(activity["plan_name"] or p.name),
                "Cache-Control": "no-store"})
            return True

        fid = int(parts[1]) if parts[1].isdigit() else 0
        with _db().connect() as conn:
            f = conn.execute("SELECT * FROM expense_file WHERE id=?", (fid,)).fetchone()
        if not f:
            h.send(404, b"not found", "text/plain")
            return True
        row = expenses.get_expense(_db(), f["expense_id"])
        if not row:
            h.send(404, b"not found", "text/plain")
            return True
        if row["status"] == "voided":
            h.send(403, b"voided", "text/plain")
            return True
        activity = expenses.get_activity(_db(), row["activity_id"])
        can_see = (row["applicant_id"] == account["id"]
                   or (activity is not None and accounts.can_approve_expense(
                       account, "dept", activity["dept_code"])))
        if not can_see:
            h.send(403, b"forbidden", "text/plain")
            return True
        p = Path(f["path"])
        if not p.exists():
            h.send(404, b"not found", "text/plain")
            return True
        h.send(200, p.read_bytes(), f["mime"] or uploads.guess_mime(p.suffix.lower()),
               {"Content-Disposition": _inline(f["name"]),
                "Cache-Control": "no-store"})
        return True
    except (ValueError, IndexError):
        h.send(404, b"not found", "text/plain")
        return True


def _post(h, path: str) -> bool:
    account = web_v2.current_account(h)
    ip = h.client_ip()

    if path == "/api/activity":
        if not account or not accounts.has_permission(account, "expense.activity.create"):
            h.fail("没有权限", 403)
            return True
        wants_json = "application/json" in (h.headers.get("Accept") or "")
        fields, files = uploads.read_form(h)
        try:
            plan_parts = uploads.pick(files, "plan")
            roster_parts = uploads.pick(files, "roster")
            notice_parts = uploads.pick(files, "notice")
            saved_plan = (uploads.save_file(plan_parts[0], subdir="plans",
                                            allowed_exts=config.PLAN_EXTS)
                          if plan_parts else None)
            saved_roster = (uploads.save_file(roster_parts[0], subdir="rosters",
                                              allowed_exts=config.ROSTER_EXTS)
                            if roster_parts else None)
            saved_notice = (uploads.save_file(notice_parts[0], subdir="notices",
                                              allowed_exts=config.NOTICE_EXTS)
                            if notice_parts else None)
            out = expenses.create_activity(
                _db(), account, name=fields.get("name", ""),
                dept_code=fields.get("dept_code", ""),
                start=fields.get("start_date", ""), end=fields.get("end_date", ""),
                plan_path=saved_plan["path"] if saved_plan else None,
                plan_name=saved_plan["name"] if saved_plan else None,
                roster_path=saved_roster["path"] if saved_roster else None,
                roster_name=saved_roster["name"] if saved_roster else None,
                notice_path=saved_notice["path"] if saved_notice else None,
                notice_name=saved_notice["name"] if saved_notice else None,
                ip=ip)
            for part in plan_parts[1:]:
                saved = uploads.save_file(part, subdir="plans",
                                          allowed_exts=config.PLAN_EXTS)
                expenses.add_activity_file(_db(), account, out["id"], "plan",
                                           path=saved["path"], name=saved["name"],
                                           size=saved["size"], ip=ip)
        except ValidationError as exc:
            if wants_json:
                h.fail(str(exc))
            else:
                h.html(new_activity_page(account, str(exc)), 400)
            return True
        except Exception as exc:  # noqa: BLE001
            # 兜底：任何未预期的数据库错误也要给出可读提示，不能只丢 500
            traceback.print_exc()
            msg = f"创建失败：{type(exc).__name__}: {exc}"
            if wants_json:
                h.fail(msg, 500)
            else:
                h.html(new_activity_page(account, msg), 500)
            return True
        if wants_json:
            h.json({"ok": True, "id": out["id"], "code": out["code"]})
        else:
            h.redirect(f"/expenses/{out['code']}")
        return True

    if path == "/api/expense":
        if not account:
            h.fail("请先登录", 401)
            return True
        q = parse_qs(urlparse(h.path).query)
        code = (q.get("activity") or [""])[0]
        activity = expenses.get_activity_by_code(_db(), code)
        if not activity:
            h.fail("活动不存在", 404)
            return True
        fields, files = uploads.read_form(h)
        try:
            eid = expenses.add_expense(_db(), account, activity["id"], fields, ip)
            _store_files(eid, activity["code"], files)
        except ValidationError as exc:
            h.html(item_form_page(activity, account, err=str(exc)), 400)
            return True
        h.redirect(f"/expenses/{activity['code']}?saved=1")
        return True

    if path.startswith("/api/expense/"):
        parts = path.strip("/").split("/")     # api expense <id> [<action>]
        if not account or len(parts) < 3:
            h.fail("接口不存在", 404)
            return True
        if not parts[2].isdigit():
            h.fail("接口不存在", 404)
            return True
        eid = int(parts[2])

        # 编辑（multipart，带新附件）
        if len(parts) == 3:
            row = expenses.get_expense(_db(), eid)
            if not row:
                h.fail("报销项不存在", 404)
                return True
            activity = expenses.get_activity(_db(), row["activity_id"])
            fields, files = uploads.read_form(h)
            try:
                expenses.update_expense(_db(), account, eid, fields, ip)
                removed = (fields.get("remove_files") or "").strip()
                if removed:
                    ids = [int(x) for x in removed.split(",") if x.strip().isdigit()]
                    expenses.remove_files(_db(), eid, ids)
                if files:
                    _store_files(eid, activity["code"], files)
            except ValidationError as exc:
                files_now = expenses.files_of(_db(), eid)
                row2 = dict(expenses.get_expense(_db(), eid))
                row2["files"] = files_now
                h.html(item_form_page(activity, account, row=row2, err=str(exc)), 400)
                return True
            h.redirect(f"/expenses/{activity['code']}?saved=1")
            return True

        action = parts[3]
        if len(parts) == 6 and parts[3] == "plan" and parts[5] == "delete":
            action = "plan-delete"
        ctype = h.headers.get("Content-Type") or ""
        is_multipart = "multipart/form-data" in ctype
        data = {} if is_multipart else web_v2._body(h)
        try:
            if action == "submit":
                expenses.submit_expense(_db(), account, eid, ip)
            elif action == "approve":
                stage = parts[4] if len(parts) > 4 else ""
                expenses.approve(_db(), account, eid, stage, ip)
            elif action == "reject":
                stage = parts[4] if len(parts) > 4 else "dept"
                expenses.reject(_db(), account, eid, stage,
                                data.get("reason", ""), ip)
            elif action == "void":
                expenses.void(_db(), account, eid, data.get("reason", ""), ip)
            elif action == "delete_voided":
                expenses.delete_voided(_db(), account, eid, ip)
            elif action == "delete":
                expenses.delete_expense(_db(), account, eid, ip)
            else:
                h.fail("未知操作", 404)
                return True
        except ValidationError as exc:
            h.fail(str(exc))
            return True
        h.json({"ok": True})
        return True

    if path.startswith("/api/activity/"):
        parts = path.strip("/").split("/")     # api activity <id|code> <action>
        if not account or len(parts) < 4:
            h.fail("接口不存在", 404)
            return True
        activity = _resolve_activity(parts[2])
        if not activity:
            h.fail("活动不存在", 404)
            return True
        aid = activity["id"]
        action = parts[3]
        ctype = h.headers.get("Content-Type") or ""
        is_multipart = "multipart/form-data" in ctype
        data = {} if is_multipart else web_v2._body(h)
        try:
            if action == "files":
                if not accounts.has_permission(account, "expense.activity.edit"):
                    h.fail("没有权限", 403)
                    return True
                fields, files = uploads.read_form(h)
                kind = (fields.get("kind") or "").strip()
                if kind not in config.ACTIVITY_FILE_LABEL:
                    h.fail("未知的附件类型")
                    return True
                picked = uploads.pick(files, "file")
                if not picked:
                    h.fail("请选择要上传的文件")
                    return True
                exts = {"plan": config.PLAN_EXTS, "roster": config.ROSTER_EXTS,
                        "notice": config.NOTICE_EXTS}[kind]
                saved = uploads.save_file(picked[0], subdir=f"{activity['code']}/{kind}",
                                          allowed_exts=exts)
                expenses.add_activity_file(_db(), account, aid, kind,
                                           path=saved["path"], name=saved["name"],
                                           size=saved["size"], ip=ip)
                h.json({"ok": True})
                return True
            if (action == "file" and len(parts) == 6 and parts[5] == "delete"
                    and parts[4].isdigit()):
                if not accounts.has_permission(account, "expense.activity.edit"):
                    h.fail("没有权限", 403)
                    return True
                expenses.remove_activity_file(_db(), account, aid, int(parts[4]), ip)
                h.json({"ok": True})
                return True
            if action == "update":
                if not accounts.has_permission(account, "expense.activity.edit"):
                    h.fail("没有权限", 403)
                    return True
                if is_multipart:
                    fields, files = uploads.read_form(h)
                else:
                    fields, files = data, []
                result = expenses.update_activity(
                    _db(), account, aid, name=fields.get("name", ""),
                    dept_code=fields.get("dept_code", ""),
                    start=fields.get("start_date", ""),
                    end=fields.get("end_date", ""), ip=ip)
                for pid in (fields.get("remove_plans_csv") or "").split(","):
                    if pid.strip().isdigit():
                        expenses.remove_plan(_db(), account, aid, int(pid), ip)

                exts = set(config.WORD_EXTS) | {".pdf"}
                for part in uploads.pick(files, "plan"):
                    saved = uploads.save_file(part, subdir="plans", allowed_exts=exts)
                    expenses.add_plan(_db(), account, aid, path=saved["path"],
                                      name=saved["name"], ip=ip)
                h.json({"ok": True, **result})
                return True
            if action == "plan-delete":
                if not accounts.has_permission(account, "expense.activity.edit"):
                    h.fail("没有权限", 403)
                    return True
                if not parts[4].isdigit():
                    h.fail("接口不存在", 404)
                    return True
                expenses.remove_plan(_db(), account, aid, int(parts[4]), ip)
                h.json({"ok": True})
                return True
            if action == "archive":
                expenses.archive(_db(), account, aid, data.get("confirm_name", ""), ip)
            elif action == "reorder":
                ids = [int(x) for x in (data.get("ids") or [])]
                expenses.reorder(_db(), account, aid, ids, ip)
            elif action == "sort":
                expenses.sort_items(_db(), account, aid, ip)
            else:
                h.fail("未知操作", 404)
                return True
        except ValidationError as exc:
            h.fail(str(exc))
            return True
        h.json({"ok": True})
        return True

    return False


def _store_files(expense_id: int, activity_code: str, files) -> None:
    """按 kind 落盘并入库；发票必须恰好 1 个。"""
    subdir = f"{activity_code}/{expense_id}"
    for part in uploads.pick(files, "order"):
        saved = uploads.save_file(part, subdir=subdir, allowed_exts=config.IMAGE_EXTS)
        expenses.add_file(_db(), expense_id, kind="order", **saved)
    for part in uploads.pick(files, "payment"):
        saved = uploads.save_file(part, subdir=subdir, allowed_exts=config.IMAGE_EXTS)
        expenses.add_file(_db(), expense_id, kind="payment", **saved)
    for part in uploads.pick(files, "invoice"):
        saved = uploads.save_file(part, subdir=subdir, allowed_exts=config.INVOICE_EXTS)
        expenses.add_file(_db(), expense_id, kind="invoice", **saved)
    note_exts = set(config.IMAGE_EXTS) | set(config.INVOICE_EXTS)
    for part in uploads.pick(files, "note"):
        saved = uploads.save_file(part, subdir=subdir, allowed_exts=note_exts)
        expenses.add_file(_db(), expense_id, kind="note", **saved)
