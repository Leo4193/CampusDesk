"""志愿服务项目库的管理页面（仅超级管理员）。"""

from __future__ import annotations

from . import accounts, config, projects, web_v2


def _db():
    return web_v2._db


def _esc(s) -> str:
    return web_v2._esc(s)


def _shell(title, body, account=None, **kw):
    return web_v2._shell(title, body, account, **kw)


def page(rows, account, notice: str = "", err: str = "") -> bytes:
    items = "".join(
        f"""<tr>
<td class="pname">{_esc(r['name_cn'])}</td>
<td class="pname">{_esc(r['name_en'])}</td>
<td class="pnowrap">{_esc(r['year'] or '—')}</td>
<td class="pnowrap">{"启用" if r['active'] else "已停用"}</td>
<td class="pnowrap">{_esc(r['created_at'])}</td>
<td>
  <button class="small ghost" onclick="openProjectEdit({r['id']})">编辑</button>
  {"" if not r['active'] else f'<button class="small reject" onclick="deact({r['id']})">停用</button>'}
</td></tr>""" for r in rows) or \
        "<tr><td colspan='6' class='hint'>还没有项目，先添加一个</td></tr>"

    msg = ""
    if err:
        msg = f"<div class='warn flash' data-kind='error' style='margin-bottom:14px'>{_esc(err)}</div>"
    elif notice:
        msg = f"<div class='hint ok flash' data-kind='ok' style='margin-bottom:14px'>{_esc(notice)}</div>"

    import json as _json
    project_json = _json.dumps({
        r["id"]: {"name_cn": r["name_cn"], "name_en": r["name_en"],
                  "year": r["year"], "active": bool(r["active"])}
        for r in rows}, ensure_ascii=False)
    return _shell("志愿服务项目库", f"""
<div style="max-width:1180px;margin:0 auto">
  {msg}
  <div class="card">
    <h2>添加项目</h2>
    <div class="hint">志愿者证明只能从这里选项目；中英文都会打印到证明上，请规范填写。</div>
    <form id="createForm" style="margin-top:12px">
      <div class="row">
        <div><label>中文名称</label><input name="name_cn" required maxlength="{config.PROJECT_NAME_MAX}"></div>
        <div><label>英文名称</label><input name="name_en" required maxlength="{config.PROJECT_NAME_EN_MAX}"
          placeholder="Volunteer Service for ..."></div>
      </div>
      <div class="row">
        <div><label>年份</label><input name="year" type="number" min="2000" max="2100"
          placeholder="2026" required></div>
        <div style="align-self:flex-end"><button type="submit">添加</button></div>
      </div>
    </form>
  </div>
  <div class="card">
    <h2>项目列表（{len(rows)}）</h2>
    <div class="table-wrap"><table class="ptable">
      <thead><tr><th>中文</th><th>英文</th><th>年份</th><th>状态</th>
      <th>创建时间</th><th class="pnowrap">操作</th></tr></thead>
      <tbody>{items}</tbody></table></div>
  </div>
</div>
<div id="projModal" style="display:none;position:fixed;inset:0;z-index:120;
background:rgba(0,0,0,.45);align-items:center;justify-content:center;padding:20px">
  <div style="background:#fff;border-radius:16px;width:min(520px,94vw);padding:22px">
    <h2 style="margin:0 0 14px">编辑项目</h2>
    <label>中文名称</label><input id="pmCn" maxlength="{config.PROJECT_NAME_MAX}">
    <label>英文名称</label><input id="pmEn" maxlength="{config.PROJECT_NAME_EN_MAX}">
    <label>年份</label><input id="pmYear" type="number" min="2000" max="2100">
    <div style="margin-top:20px;display:flex;justify-content:flex-end;gap:10px">
      <button type="button" class="btnlink light" onclick="closeProjectEdit()">退出</button>
      <button type="button" class="btnlink dark" onclick="saveProject()">保存修改</button>
    </div>
  </div>
</div>

<style>
.ptable{{table-layout:fixed;width:100%}}
.ptable th:nth-child(1),.ptable td:nth-child(1){{width:26%}}
.ptable th:nth-child(2),.ptable td:nth-child(2){{width:26%}}
.ptable th:nth-child(3),.ptable td:nth-child(3){{width:7%}}
.ptable th:nth-child(4),.ptable td:nth-child(4){{width:8%}}
.ptable th:nth-child(5),.ptable td:nth-child(5){{width:19%}}
.ptable th:nth-child(6),.ptable td:nth-child(6){{width:14%}}
.ptable td{{vertical-align:middle}}
.ptable .pname{{word-break:break-word;white-space:normal;line-height:1.5}}
.ptable .pnowrap,.ptable th.pnowrap{{white-space:nowrap}}
.ptable td:last-child .small{{margin-right:6px}}
</style>
<script>
async function post(url, data){{
  const r = await fetch(url, {{method:'POST', headers:{{'Content-Type':'application/json'}},
    body: JSON.stringify(data)}});
  const j = await r.json().catch(()=>({{ok:false,error:'操作失败'}}));
  if (!r.ok || j.ok === false) {{ alert(j.error || '操作失败'); return; }}
  location.reload();
}}
const PROJECTS = {project_json};
let editingId = null;
function openProjectEdit(id){{
  const p = PROJECTS[id]; if (!p) return;
  editingId = id;
  document.getElementById('pmCn').value = p.name_cn;
  document.getElementById('pmEn').value = p.name_en;
  document.getElementById('pmYear').value = p.year || '';
  document.getElementById('projModal').style.display = 'flex';
  document.body.classList.add('modal-open');
}}
function closeProjectEdit(){{
  document.getElementById('projModal').style.display = 'none';
  document.body.classList.remove('modal-open');
}}
function saveProject(){{
  post('/api/project/update', {{
    id: editingId,
    name_cn: document.getElementById('pmCn').value.trim(),
    name_en: document.getElementById('pmEn').value.trim(),
    year: document.getElementById('pmYear').value
      ? Number(document.getElementById('pmYear').value) : null,
    active: true,
  }});
}}
function deact(id){{
  askConfirm('停用后不能再被选中，确定停用该项目？',
    () => post('/api/project/deactivate', {{id}}));
}}
document.getElementById('createForm').onsubmit = (e) => {{
  e.preventDefault();
  const f = new FormData(e.target);
  post('/api/project/create', {{
    name_cn: f.get('name_cn'), name_en: f.get('name_en'),
    year: f.get('year') ? Number(f.get('year')) : null,
  }});
}};
</script>""", account)


def handle(h, path: str, method: str) -> bool:
    account = web_v2.current_account(h)
    if method == "GET" and path == "/review/projects":
        if not account or not accounts.has_permission(account, "census.start"):
            h.redirect("/login")
            return True
        rows = projects.list_projects(_db(), active_only=False)
        h.html(page(rows, account))
        return True

    if method == "POST" and path.startswith("/api/project/"):
        if not account or not accounts.has_permission(account, "census.start"):
            h.fail("没有权限", 403)
            return True
        action = path.rsplit("/", 1)[-1]
        data = web_v2._body(h)
        try:
            if action == "create":
                projects.create_project(_db(), account["email"],
                                        data.get("name_cn", ""), data.get("name_en", ""),
                                        data.get("year"))
            elif action == "update":
                projects.update_project(_db(), account["email"], int(data.get("id")),
                                        data.get("name_cn", ""), data.get("name_en", ""),
                                        bool(data.get("active", True)),
                                        data.get("year"))
            elif action == "deactivate":
                projects.deactivate(_db(), account["email"], int(data.get("id")))
            else:
                h.fail("未知操作", 404)
                return True
        except (ValueError, TypeError) as exc:
            h.fail(str(exc))
            return True
        h.json({"ok": True})
        return True

    return False
