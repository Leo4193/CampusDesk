"""审批台：个人信息变更申请（部门/任职/组别）。

单独成一个模块，避免 web_v2 继续膨胀；接入方式同其它 v2 模块。
"""

from __future__ import annotations

import json

from . import accounts, config, web_v2

STATUS_LABEL = {"pending": "待审批", "approved": "已通过", "rejected": "已不通过"}


def _db():
    return web_v2._db


def _esc(s) -> str:
    return web_v2._esc(s)


def _shell(title, body, account=None, **kw):
    return web_v2._shell(title, body, account, **kw)


def review_page(rows, account) -> bytes:
    items = []
    for r in rows:
        try:
            fields = json.loads(r["fields"])
        except Exception:  # noqa: BLE001
            fields = {}
        changes = "；".join(f"{k} → {v}" for k, v in fields.items())
        items.append(f"""<tr>
<td>{_esc(r['display_name'])}<br><span class="hint">{_esc(r['student_id'])}</span></td>
<td>{_esc(changes)}</td>
<td>{_esc(r['reason'] or '—')}</td>
<td>{_esc(r['created_at'])}</td>
<td>
  <button class="small approve" onclick="act({r['id']},'approve')">通过</button>
  <button class="small reject" onclick="act({r['id']},'reject')">不通过</button>
</td></tr>""")
    body_rows = "".join(items) or "<tr><td colspan='5' class='hint'>没有待审批的变更申请</td></tr>"
    return _shell("个人信息变更审批", f"""
<div style="max-width:960px;margin:0 auto">
  <div class="card">
    <h2>待审批的变更申请（{len(rows)}）</h2>
    <div class="hint">部门负责人只能审批本部门成员；主席团可审批全部。通过后立即生效。</div>
    <div class="table-wrap"><table>
      <thead><tr><th>成员</th><th>申请变更</th><th>理由</th><th>提交时间</th><th>操作</th></tr></thead>
      <tbody>{body_rows}</tbody></table></div>
  </div>
</div>
<script>
async function act(id, action){{
  let note = '';
  if (action === 'reject') {{
    note = prompt('不通过的原因');
    if (!note) return;
  }}
  const r = await fetch('/api/profile-request/' + id + '/' + action, {{method:'POST',
    headers:{{'Content-Type':'application/json'}}, body: JSON.stringify({{note}})}});
  const j = await r.json().catch(()=>({{ok:false,error:'操作失败'}}));
  if (!r.ok || j.ok === false) {{ alert(j.error || '操作失败'); return; }}
  location.reload();
}}
</script>""", account)


def handle(h, path: str, method: str) -> bool:
    account = web_v2.current_account(h)
    if method == "GET" and path == "/review/profiles":
        if not account or not accounts.has_permission(account, "profile.sensitive.review"):
            h.redirect("/login")
            return True
        rows = accounts.list_profile_requests(_db(), account)
        h.html(review_page(rows, account))
        return True

    if method == "POST" and path.startswith("/api/profile-request/"):
        parts = path.strip("/").split("/")     # api profile-request <id> <action>
        if len(parts) != 4 or not parts[2].isdigit():
            h.fail("接口不存在", 404)
            return True
        if not account or not accounts.has_permission(account, "profile.sensitive.review"):
            h.fail("没有审批权限", 403)
            return True
        data = web_v2._body(h)
        try:
            accounts.review_profile_request(
                _db(), int(parts[2]), account, parts[3],
                note=data.get("note", ""), ip=h.client_ip())
        except ValueError as exc:
            h.fail(str(exc))
            return True
        h.json({"ok": True})
        return True

    return False
