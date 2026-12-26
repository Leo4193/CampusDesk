"""部门例会纪要的页面与接口。

- 超级管理员（presidium/root）：`/review/minutes` 发布工作、`/review/minutes/<id>`
  查看六个部门的提交情况与正文、结束后只读；
- 部门管理员（head）：`/minutes` 看本期工作，`/minutes/<id>` 上传本部门 Word 纪要
  （模板可从页面下载），可反复替换，直到工作被结束。

接入方式同其它 v2 模块：server.py 在 do_GET/do_POST 里调用 handle()。
"""

from __future__ import annotations

import traceback

from . import accounts, config, minutes, uploads, web_v2
from .service import ValidationError


def _db():
    return web_v2._db


def _esc(s) -> str:
    return web_v2._esc(s)


def _shell(title, body, account=None, **kw):
    return web_v2._shell(title, body, account, **kw)


def _msg(notice: str = "", err: str = "") -> str:
    if err:
        return (f"<div class='warn flash' data-kind='error' style='margin-bottom:14px'>"
                f"{_esc(err)}</div>")
    if notice:
        return (f"<div class='hint ok flash' data-kind='ok' style='margin-bottom:14px'>"
                f"{_esc(notice)}</div>")
    return ""


def _actor(account) -> str:
    """署名用：系统最高管理员没有邮箱，退到显示名/账号 id，避免写 NULL。"""
    return (account["display_name"] or account["email"]
            or f"账号#{account['id']}")


# ---------------------------------------------------------------- 公共样式

_VIEW_CSS = """
.rt-view{font-size:14.5px;line-height:1.85;color:#1c1c1e}
.rt-view h1,.rt-view h2,.rt-view h3,.rt-view h4{margin:16px 0 8px;line-height:1.4}
.rt-view h2{font-size:17px}
.rt-view h3{font-size:15.5px}
.rt-view p{margin:8px 0}
.rt-view ul,.rt-view ol{margin:8px 0 8px 22px;padding:0}
.rt-view li{margin:4px 0}
.rt-view blockquote{margin:10px 0;padding:8px 14px;border-left:3px solid rgba(139,30,45,.35);
background:rgba(139,30,45,.04);color:#3a3a3c}
.rt-view table{width:100%;border-collapse:collapse;margin:10px 0}
.rt-view th,.rt-view td{border:1px solid rgba(0,0,0,.12);padding:6px 8px;font-size:13.5px}
.rt-view code{background:#f5f5f7;border-radius:5px;padding:1px 5px;font-size:13px}
.rt-view a{color:#8b1e2d}
"""

_EDITOR_CSS = """
.rt-tools{display:flex;flex-wrap:wrap;gap:6px;align-items:center;padding:10px;
border:1px solid rgba(0,0,0,.08);border-bottom:0;border-radius:12px 12px 0 0;
background:rgba(255,255,255,.9)}
.rt-tools button{padding:6px 11px;font-size:13px;border-radius:9px;background:#f0f0f3;
color:#1c1c1e;font-weight:500}
.rt-tools button:hover{background:#e6e6ea}
.rt-sep{width:1px;height:18px;background:rgba(0,0,0,.12);margin:0 4px}
.rt-editor{min-height:360px;max-height:62vh;overflow:auto;padding:18px 20px;
border:1px solid rgba(0,0,0,.08);border-radius:0 0 12px 12px;background:#fff;
font-size:14.5px;line-height:1.85;outline:none}
.rt-editor:focus{border-color:rgba(139,30,45,.35);box-shadow:0 0 0 3px rgba(139,30,45,.06)}
.rt-editor h1,.rt-editor h2,.rt-editor h3,.rt-editor h4{margin:16px 0 8px;line-height:1.4}
.rt-editor h2{font-size:17px}
.rt-editor h3{font-size:15.5px}
.rt-editor p{margin:8px 0}
.rt-editor ul,.rt-editor ol{margin:8px 0 8px 22px;padding:0}
.rt-editor blockquote{margin:10px 0;padding:8px 14px;border-left:3px solid rgba(139,30,45,.35);
background:rgba(139,30,45,.04);color:#3a3a3c}
"""


def _size_text(n) -> str:
    n = int(n or 0)
    if n <= 0:
        return "未知大小"
    if n < 1024:
        return f"{n} B"
    if n < 1024 * 1024:
        return f"{round(n / 1024)} KB"
    return f"{n / (1024 * 1024):.1f} MB"


def _due_tag(task) -> str:
    text = minutes.due_state(task)
    if not text:
        return ""
    style = ""
    if text.startswith("已逾期") or text == "今天截止":
        style = " style='color:#b3261e'"
    return f"<span class='pill'{style}>{_esc(text)}</span>"


def _task_state(task) -> str:
    return "已结束" if task["closed_at"] else "进行中"


# ---------------------------------------------------------------- 超级管理员：发布与汇总

def review_page(account, notice: str = "", err: str = "") -> bytes:
    tasks = minutes.list_tasks(_db())
    total_dept = len(config.DEPARTMENTS)
    rows = []
    for t in tasks:
        n = t["n_submitted"] or 0
        op = (f"<a class='btnlink small ghost'"
              f" href='/review/minutes/{t['id']}'>查看</a>"
              f"<button class='small ghost' type='button'"
              f" onclick=\"editTask({t['id']})\">编辑</button>"
              f"<button class='small reject' type='button'"
              f" onclick=\"delTask({t['id']})\">删除</button>")
        rows.append(f"""<tr>
<td class="mtitle">{_esc(t['title'])}</td>
<td class="mnowrap">{f"第 {t['week_no']} 周" if t['week_no'] else '—'}</td>
<td class="mnowrap">{_esc(t['published_at'][:10])}</td>
<td class="mnowrap">{_esc(t['due_at'] or '—')}</td>
<td class="mnowrap">{n}/{total_dept}</td>
<td class="mnowrap">{_task_state(t)}</td>
<td class="mops">{op}</td></tr>""")
    body = "".join(rows) or (
        f"<tr><td colspan='7' class='hint'>还没有发布过例会纪要工作</td></tr>")

    import json as _json
    tasks_json = _json.dumps({
        t["id"]: {"title": t["title"], "week_no": t["week_no"],
                  "due_at": t["due_at"] or "", "note": t["note"] or "",
                  "n_submitted": t["n_submitted"] or 0}
        for t in tasks}, ensure_ascii=False).replace("</", "<\\/")

    week_opts = "".join(f"<option value='{i}'>第 {i} 周</option>"
                        for i in range(config.MINUTES_WEEK_MIN,
                                       config.MINUTES_WEEK_MAX + 1))
    return _shell("例会纪要", f"""
<div style="max-width:1180px;margin:0 auto">
  {_msg(notice, err)}
  <div class="card">
    <h2>发布「上传部门例会纪要」工作</h2>
    <div class="hint">发布后，{len(config.DEPARTMENTS)} 个部门的管理员会在「部门例会 → 例会纪要」里看到这条工作，
      上传本部门纪要；点「结束工作」后各部门只能查看，不能修改。</div>
    <form id="pubForm" style="margin-top:12px">
      <div class="row">
        <div><label>标题</label>
          <input name="title" required maxlength="{config.MINUTES_TITLE_MAX}"></div>
        <div><label>教学周</label>
          <select name="week_no" required>
            <option value="" selected>选择</option>{week_opts}
          </select></div>
      </div>
      <div class="row">
        <div><label>截止日期</label><input name="due_at" type="date" required></div>
        <div><label>说明</label>
          <input name="note" maxlength="{config.MINUTES_NOTE_MAX}"></div>
      </div>
      <div style="margin-top:14px"><button type="submit">发布</button></div>
    </form>
  </div>
  <div class="card">
    <h2>已发布（{len(tasks)}）</h2>
    <div class="table-wrap"><table class="mtable">
      <thead><tr><th>标题</th><th>教学周</th><th>发布</th><th>截止</th><th>提交进度</th>
      <th>状态</th><th>操作</th></tr></thead>
      <tbody>{body}</tbody></table></div>
  </div>
</div>
<style>
.mtable{{table-layout:fixed;width:100%}}
.mtable th:nth-child(1),.mtable td:nth-child(1){{width:30%}}
.mtable th:nth-child(2),.mtable td:nth-child(2){{width:8%}}
.mtable th:nth-child(3),.mtable td:nth-child(3){{width:10%}}
.mtable th:nth-child(4),.mtable td:nth-child(4){{width:10%}}
.mtable th:nth-child(5),.mtable td:nth-child(5){{width:9%}}
.mtable th:nth-child(6),.mtable td:nth-child(6){{width:8%}}
.mtable th:nth-child(7),.mtable td:nth-child(7){{width:25%}}
.mtable .mtitle{{word-break:break-word;white-space:normal;line-height:1.5}}
.mtable .mnowrap{{white-space:nowrap}}
.mtable .mops{{white-space:nowrap;text-align:right}}
.mtable .mops .small{{margin-left:6px}}
</style>
<script>
document.getElementById('pubForm').onsubmit = async (e) => {{
  e.preventDefault();
  const f = new FormData(e.target);
  const r = await fetch('/api/minutes/task', {{method:'POST',
    headers:{{'Content-Type':'application/json'}},
    body: JSON.stringify({{
      title: (f.get('title') || '').trim(),
      week_no: Number(f.get('week_no') || 0),
      due_at: f.get('due_at') || '',
      note: (f.get('note') || '').trim(),
    }})}});
  const j = await r.json().catch(()=>({{ok:false, error:'发布失败（HTTP ' + r.status + '）'}}));
  if (!r.ok || j.ok === false) {{ alert(j.error || '发布失败'); return; }}
  location.href = '/review/minutes/' + j.id;
}};

const TASKS = {tasks_json};
let editingId = null;
function editTask(id){{
  const t = TASKS[id]; if (!t) return;
  editingId = id;
  document.getElementById('tmTitle').value = t.title || '';
  document.getElementById('tmWeek').value = t.week_no || '';
  document.getElementById('tmDue').value = t.due_at || '';
  document.getElementById('tmNote').value = t.note || '';
  document.getElementById('taskModal').style.display = 'flex';
  document.body.classList.add('modal-open');
}}
function closeTaskEdit(){{
  document.getElementById('taskModal').style.display = 'none';
  document.body.classList.remove('modal-open');
  editingId = null;
}}
async function saveTaskEdit(){{
  if (!editingId) return;
  const btn = document.getElementById('tmSave');
  btn.disabled = true;
  try {{
    const r = await fetch('/api/minutes/task/' + editingId + '/update', {{
      method:'POST', headers:{{'Content-Type':'application/json'}},
      body: JSON.stringify({{
        title: document.getElementById('tmTitle').value.trim(),
        week_no: Number(document.getElementById('tmWeek').value || 0),
        due_at: document.getElementById('tmDue').value || '',
        note: document.getElementById('tmNote').value.trim(),
      }})}});
    const j = await r.json().catch(()=>({{ok:false, error:'保存失败（HTTP ' + r.status + '）'}}));
    if (!r.ok || j.ok === false) {{ alert(j.error || '保存失败'); return; }}
    location.reload();
  }} finally {{
    btn.disabled = false;
  }}
}}
async function delTask(id){{
  const t = TASKS[id]; if (!t) return;
  const n = t.n_submitted || 0;
  const tip = '删除后「' + t.title + '」'
    + (n ? '及其 ' + n + ' 个部门已提交的纪要' : '')
    + '会一并删除，无法恢复。\\n请输入完整标题确认：';
  const input = prompt(tip);
  if (input === null) return;
  const r = await fetch('/api/minutes/task/' + id + '/delete', {{
    method:'POST', headers:{{'Content-Type':'application/json'}},
    body: JSON.stringify({{confirm_title: input}})}});
  const j = await r.json().catch(()=>({{ok:false, error:'删除失败（HTTP ' + r.status + '）'}}));
  if (!r.ok || j.ok === false) {{ alert(j.error || '删除失败'); return; }}
  location.reload();
}}
</script>
<div id="taskModal" style="display:none;position:fixed;inset:0;z-index:120;
background:rgba(0,0,0,.45);align-items:center;justify-content:center;padding:20px">
  <div style="background:#fff;border-radius:16px;width:min(640px,94vw);padding:22px">
    <h2 style="margin:0 0 6px">修改已发布的工作</h2>
    <div class="hint" style="margin-bottom:12px">只改这一期的标题/教学周/截止日期/说明，
      各部门已提交的纪要与提交时间不受影响。</div>
    <div class="row">
      <div><label>标题</label>
        <input id="tmTitle" maxlength="{config.MINUTES_TITLE_MAX}"></div>
      <div><label>教学周</label>
        <select id="tmWeek"><option value="">选择</option>{week_opts}</select></div>
    </div>
    <div class="row">
      <div><label>截止日期</label><input id="tmDue" type="date"></div>
      <div><label>说明</label>
        <input id="tmNote" maxlength="{config.MINUTES_NOTE_MAX}"></div>
    </div>
    <div style="margin-top:20px;display:flex;justify-content:flex-end;gap:10px">
      <button type="button" class="btnlink light" onclick="closeTaskEdit()">取消</button>
      <button type="button" class="btnlink dark" id="tmSave" onclick="saveTaskEdit()">保存修改</button>
    </div>
  </div>
</div>""", account, active="minutes-review")


def task_page(account, task, notice: str = "", err: str = "") -> bytes:
    depts = minutes.dept_status(_db(), task["id"], task)
    submitted = [d for d in depts if d["submitted"]]
    missing = [d for d in depts if not d["submitted"]]
    total = len(depts)
    n_late = sum(1 for d in depts if d["late"])

    rows = "".join(
        f"""<tr>
<td>{_esc(d['short'])}<br><span class="hint">{_esc(d['full'])}</span></td>
<td>{'已提交' if d['submitted'] else '未提交'}
  {"<span class='pill'>补交</span>" if d['late'] else ""}</td>
<td>{_esc(d['author_name'] or '—')}</td>
<td class="mnowrap">{_esc(d['updated_at'] or '—')}</td>
<td class="mnowrap">{_esc(d['file_name']) if d['has_file'] else (f"{d['plain_len'] or 0} 字" if d['submitted'] else '—')}</td>
<td class="mnowrap">{f"<a class='btnlink small ghost' href='/review/minutes/{task['id']}/dept/{d['code']}'>查看</a>" if d['submitted'] else ''}</td>
</tr>""" for d in depts)

    missing_text = ("全部部门都已提交 🎉" if not missing
                    else "未提交：" + "、".join(d["short"] for d in missing))
    if n_late:
        missing_text += f"　·　其中 {n_late} 个部门为截止后补交"

    action = ("<button type='button' class='btnlink small danger'"
              " onclick=\"closeTask()\">结束工作</button>"
              if not task["closed_at"] else
              "<button type='button' class='btnlink small ghost'"
              " onclick=\"reopenTask()\">重新开启</button>")

    return _shell("例会纪要 · 汇总", f"""
<div style="max-width:1100px;margin:0 auto">
  {_msg(notice, err)}
  <div class="card">
    <div style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;
      align-items:flex-start">
      <div>
        <h2 style="margin-bottom:8px">{_esc(task['title'])}</h2>
        <div class="hint">发布人 {_esc(task['published_by'])}　·　
          第 {task['week_no'] or '—'} 周　·　
          发布 {_esc(task['published_at'])}　·　截止 {_esc(task['due_at'] or '未设置')}
          　·　状态 {_task_state(task)} {_due_tag(task)}</div>
        {f"<div class='hint' style='margin-top:8px'>说明：{_esc(task['note'])}</div>" if task['note'] else ""}
      </div>
      <div style="display:flex;gap:10px;flex-wrap:wrap;align-items:center">{action}
        <a class="btnlink small dark" href="/review/minutes/{task['id']}/export.zip">导出压缩包</a>
        <a class="btnlink small light" href="/review/minutes">返回列表</a></div>
    </div>
  </div>
  <div class="card">
    <h2>提交情况（{len(submitted)}/{total}）</h2>
    <div class="hint">{_esc(missing_text)}</div>
    <div class="table-wrap" style="margin-top:10px"><table class="mtable">
      <thead><tr><th>部门</th><th>状态</th><th>提交人</th><th>更新时间</th><th>文件</th>
      <th>操作</th></tr></thead><tbody>{rows}</tbody></table></div>
  </div>
</div>
<style>
.mtable{{table-layout:fixed;width:100%}}
.mtable th:nth-child(1),.mtable td:nth-child(1){{width:28%}}
.mtable th:nth-child(2),.mtable td:nth-child(2){{width:11%}}
.mtable th:nth-child(3),.mtable td:nth-child(3){{width:13%}}
.mtable th:nth-child(4),.mtable td:nth-child(4){{width:18%}}
.mtable th:nth-child(5),.mtable td:nth-child(5){{width:20%}}
.mtable th:nth-child(6),.mtable td:nth-child(6){{width:10%}}
.mtable .mnowrap{{white-space:nowrap}}
.mtable td:nth-child(5){{white-space:normal;word-break:break-all;line-height:1.45}}
</style>
<script>
async function act(url, body){{
  const r = await fetch(url, {{method:'POST',
    headers:{{'Content-Type':'application/json'}},
    body: JSON.stringify(body || {{}})}});
  const j = await r.json().catch(()=>({{ok:false, error:'操作失败'}}));
  if (!r.ok || j.ok === false) {{ alert(j.error || '操作失败'); return; }}
  location.reload();
}}
function closeTask(){{
  askConfirm('结束后各部门只能查看、不能再修改，确定结束这期工作？',
    () => act('/api/minutes/task/{task['id']}/close'));
}}
function reopenTask(){{ act('/api/minutes/task/{task['id']}/reopen'); }}
</script>""", account, active="minutes-review")


def dept_detail_page(account, task, dept) -> bytes:
    """某一期里某个部门的纪要正文（汇总页点「查看」进来）。"""
    if not dept["submitted"]:
        return _shell("例会纪要", f"""
<div style="max-width:900px;margin:0 auto">
  <div class="card">
    <h2>{_esc(dept['short'])} · {_esc(dept['full'])}</h2>
    <div class="hint">该部门还没有提交这一期的纪要。</div>
    <div style="margin-top:14px"><a class="btnlink small light"
      href="/review/minutes/{task['id']}">返回汇总</a></div>
  </div>
</div>""", account, active="minutes-review")

    late = "<span class='pill'>补交</span>" if dept["late"] else ""
    if dept["has_file"]:
        meta_extra = f"　·　{_esc(dept['file_name'])}（{_size_text(dept['file_size'])}）"
    else:
        meta_extra = f"　·　{dept['plain_len']} 字"
    if dept["has_file"]:
        body_card = f"""
  <div class="card">
    <h2>纪要文件</h2>
    <div class="mfile">
      <span class="mfile-name">{_esc(dept['file_name'])}</span>
      <span class="hint">{_size_text(dept['file_size'])}</span>
      <a class="btnlink small" href="/review/minutes/{task['id']}/dept/{dept['code']}/file"
         download>下载 Word</a>
    </div>
    {f'<div class="hint" style="margin-top:14px">新版之前的文字纪要内容：</div><div class="rt-view" style="margin-top:8px">{dept["html"]}</div>' if dept['html'] else ''}
  </div>"""
    else:
        body_card = f"""
  <div class="card">
    <div class="rt-view">{dept['html']}</div>
  </div>"""
    return _shell("例会纪要 · 部门正文", f"""
<div style="max-width:900px;margin:0 auto">
  <div class="card">
    <div style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;
      align-items:flex-start">
      <div>
        <h2 style="margin-bottom:8px">{_esc(dept['short'])} · {_esc(dept['full'])}</h2>
        <div class="hint">{_esc(task['title'])}　·　第 {task['week_no'] or '—'} 周
          　·　截止 {_esc(task['due_at'] or '未设置')}</div>
        <div class="hint">提交人：{_esc(dept['author_name'] or dept['author_email'])}
          　·　首次提交：{_esc(dept['submitted_at'])}
          　·　最后修改：{_esc(dept['updated_at'])}{meta_extra} {late}</div>
      </div>
      <div><a class="btnlink small light"
        href="/review/minutes/{task['id']}">返回汇总</a></div>
    </div>
  </div>{body_card}
</div>
<style>
.mfile{{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:12px 0}}
.mfile-name{{flex:1 1 auto;min-width:0;word-break:break-all;font-size:14px}}
{_VIEW_CSS}
</style>""", account, active="minutes-review")


# ---------------------------------------------------------------- 部门管理员：上传纪要

def dept_page(account, notice: str = "", err: str = "") -> bytes:
    db = _db()
    dept_code = (account["dept_code"] or "").strip()
    dept = config.DEPARTMENT_BY_CODE.get(dept_code)
    if not dept:
        return _shell("例会纪要", f"""
<div style="max-width:860px;margin:0 auto">{_msg(notice, err)}
  <div class="card">
    <h2>例会纪要</h2>
    <div class="hint">当前账号没有部门，无法上传部门纪要。如需调整部门，请在「编辑个人信息」里提交部门变更申请，
      经审批后再回来上传。</div>
  </div>
</div>""", account, active="minutes")

    cards = []
    for t in minutes.open_tasks(db):
        sub = minutes.get_submission(db, t["id"], dept_code)
        late = "<span class='pill'>补交</span>" if minutes.is_late(t, sub) else ""
        if sub:
            op = f"<a class='btnlink small' href='/minutes/{t['id']}'>修改纪要</a>"
            if sub["file_path"]:
                state = (f"已提交（{_esc(sub['file_name'] or 'Word 纪要')}，最后修改 "
                         f"{_esc(sub['updated_at'])}）{late}")
            else:
                state = (f"已提交（{sub['plain_len']} 字，最后修改 "
                         f"{_esc(sub['updated_at'])}）{late}")
        else:
            op = f"<a class='btnlink small' href='/minutes/{t['id']}'>撰写纪要</a>"
            state = ("未提交" + ("<span class='pill'>已过截止，提交后记为补交</span>"
                                 if minutes.is_overdue(t) else ""))
        cards.append(f"""
  <div class="card">
    <div style="display:flex;justify-content:space-between;gap:14px;flex-wrap:wrap">
      <div style="flex:1 1 420px">
        <h2 style="margin-bottom:8px">{_esc(t['title'])}</h2>
        <div class="hint">第 {t['week_no'] or '—'} 周　·　发布人 {_esc(t['published_by'])}　·　
          截止：{_esc(t['due_at'] or '未设置')} {_due_tag(t)}　·　{state}</div>
        {f"<div class='hint' style='margin-top:6px'>说明：{_esc(t['note'])}</div>" if t['note'] else ""}
      </div>
      <div style="display:flex;align-items:flex-start">{op}</div>
    </div>
  </div>""")

    if not cards:
        cards.append("""
  <div class="card">
    <h2>本期例会纪要</h2>
    <div class="hint">超级管理员还没有发布例会纪要工作；发布后这里会出现上传入口。</div>
  </div>""")

    history = minutes.dept_history(db, dept_code)
    rows = "".join(
        f"""<tr><td>{_esc(h['title'])}<br>
<span class="hint">第 {h['week_no'] or '—'} 周</span></td>
<td class="mnowrap">{_esc(h['due_at'] or '—')}</td>
<td class="mnowrap">{'已结束' if h['closed_at'] else '进行中'}
  {"<span class='pill'>补交</span>" if minutes.is_late({"due_at": h["due_at"]}, h) else ""}</td>
<td class="mnowrap">{_esc(h['file_name']) if h.get('file_path') else f"{h['plain_len']} 字"}</td>
<td class="mnowrap">{_esc(h['updated_at'])}</td>
<td class="mnowrap"><a class="btnlink small ghost" href="/minutes/{h['task_id']}">查看</a></td></tr>"""
        for h in history) or "<tr><td colspan='6' class='hint'>还没有提交过纪要</td></tr>"

    return _shell("例会纪要", f"""
<div style="max-width:1000px;margin:0 auto">
  {_msg(notice, err)}
  <div class="hint" style="margin:0 2px 12px">部门：{_esc(dept['full'])}</div>
  {''.join(cards)}
  <div class="card">
    <h2>本部门提交记录（{len(history)}）</h2>
    <div class="table-wrap"><table class="mtable">
      <thead><tr><th>工作标题</th><th>截止</th><th>状态</th><th>文件</th>
      <th>最后修改</th><th>操作</th></tr></thead><tbody>{rows}</tbody></table></div>
  </div>
</div>
<style>
.mtable{{table-layout:fixed;width:100%}}
.mtable th:nth-child(1),.mtable td:nth-child(1){{width:32%}}
.mtable th:nth-child(2),.mtable td:nth-child(2){{width:11%}}
.mtable th:nth-child(3),.mtable td:nth-child(3){{width:10%}}
.mtable th:nth-child(4),.mtable td:nth-child(4){{width:20%}}
.mtable th:nth-child(5),.mtable td:nth-child(5){{width:17%}}
.mtable th:nth-child(6),.mtable td:nth-child(6){{width:10%}}
.mtable .mnowrap{{white-space:nowrap}}
.mtable td:nth-child(4){{white-space:normal;word-break:break-all;line-height:1.45}}
.mtable td:first-child{{word-break:break-word;white-space:normal;line-height:1.5}}
</style>""", account, active="minutes")


def editor_page(account, task, submission, readonly: bool) -> bytes:
    has_file = bool(submission and submission["file_path"])
    late = "<span class='pill'>补交</span>" if minutes.is_late(task, submission) else ""
    if submission:
        meta = (f"提交人：{_esc(submission['author_name'] or submission['author_email'])}"
                f"　·　最后修改：{_esc(submission['updated_at'])} {late}")
    else:
        meta = "还没有提交"

    notice = ""
    if not readonly and minutes.is_overdue(task) and not submission:
        notice = ("<div class='warn' style='margin-top:10px'>已过截止日期，"
                  "现在提交会记为「补交」。</div>")

    head = f"""
<div class="card">
  <div style="display:flex;justify-content:space-between;gap:14px;flex-wrap:wrap">
    <div style="flex:1 1 420px">
      <h2 style="margin-bottom:8px">{_esc(task['title'])}</h2>
      <div class="hint">部门：{_esc(account['dept_full'] or '')}　·　第 {task['week_no'] or '—'} 周　·　
        截止：{_esc(task['due_at'] or '未设置')} {_due_tag(task)}</div>
      <div class="hint">{meta}</div>
      {f"<div class='hint' style='margin-top:6px'>说明：{_esc(task['note'])}</div>" if task['note'] else ""}
      {notice}
    </div>
    <div style="display:flex;align-items:flex-start">
      <a class="btnlink small light" href="/minutes">返回</a></div>
  </div>
</div>"""

    file_box = ""
    if submission and has_file:
        file_box = f"""
    <div class="mfile">
      <span class="mfile-name">{_esc(submission['file_name'])}</span>
      <span class="hint">{_size_text(submission['file_size'])}</span>
      <a class="btnlink small light" href="/minutes/{task['id']}/file" download>下载当前文件</a>
    </div>"""
        if submission["content_html"]:
            file_box += (f'<div class="hint" style="margin-top:12px">'
                         f'新版之前提交的文字纪要：</div>'
                         f'<div class="rt-view" style="margin-top:8px">'
                         f'{submission["content_html"]}</div>')
    elif submission and submission["content_html"]:
        file_box = f"""
    <div class="hint">这一期提交的是旧版文字纪要；新版统一改用 Word 文档，
      可以下载后继续编辑，或直接上传新的 .docx 替换。</div>
    <div class="rt-view" style="margin-top:10px">{submission['content_html']}</div>
    <div style="margin-top:12px"><a class="btnlink small light"
      href="/minutes/{task['id']}/legacy.docx" download>下载为 Word</a></div>"""

    if readonly:
        return _shell("例会纪要", f"""
<div style="max-width:1000px;margin:0 auto">
  {head}
  <div class="card">
    <h2>纪要文件</h2>
    <div class="hint">该工作已结束，只能查看；如需修改请联系主席团重新开启。</div>
    {file_box or "<div class='hint' style='margin-top:10px'>还没有提交纪要。</div>"}
  </div>
</div>
<style>{_VIEW_CSS}
.mfile{{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:12px 0}}
.mfile-name{{flex:1 1 auto;min-width:0;word-break:break-all;font-size:14px}}
</style>""", account, active="minutes")

    return _shell("例会纪要", f"""
<div style="max-width:1000px;margin:0 auto">
  {head}
  <div class="card">
    <h2>上传纪要</h2>
    <div class="hint">统一提交 <strong>Word 文档</strong>（.docx / .doc）：先下载模板，
      填好后保存为 .docx 再上传。重新上传会替换本部门这一期已提交的文件。
      上传后主席团可一键打包下载。</div>
    <div class="mfile">
      <a class="btnlink small light" href="/minutes/template.docx" download>下载模板（Word）</a>
      <span class="hint">学生事务中心的正式会议纪要格式，填好部门、出席与议程后保存上传</span>
    </div>
    {file_box}
    <div style="margin-top:16px">
      <input type="file" id="minutesFile" name="file" accept=".docx,.doc">
    </div>
    <div style="margin-top:14px;display:flex;gap:12px;align-items:center;flex-wrap:wrap">
      <button type="button" id="saveBtn" onclick="saveMinutes()">提交纪要</button>
      <span class="hint" id="saveMsg">只支持 .docx / .doc，单文件不超过 20 MB</span>
    </div>
  </div>
</div>
<style>
.mfile{{display:flex;align-items:center;gap:12px;flex-wrap:wrap;padding:12px 0}}
.mfile-name{{flex:1 1 auto;min-width:0;word-break:break-all;font-size:14px}}
{_VIEW_CSS}
</style>
<script>
async function saveMinutes(){{
  const input = document.getElementById('minutesFile');
  const btn = document.getElementById('saveBtn');
  const msg = document.getElementById('saveMsg');
  if (!input.files || !input.files.length) {{ alert('请选择要上传的 Word 文件'); return; }}
  const f = input.files[0];
  if (!/\\.(docx|doc)$/i.test(f.name)) {{ alert('只支持 .docx / .doc 文件'); return; }}
  if (f.size > 20 * 1024 * 1024) {{ alert('文件不能超过 20 MB'); return; }}
  const fd = new FormData();
  fd.append('file', f);
  btn.disabled = true;
  msg.className = 'hint';
  msg.textContent = '正在上传…';
  try {{
    const r = await fetch('/api/minutes/{task['id']}/save', {{method: 'POST', body: fd}});
    const j = await r.json().catch(() => ({{ok: false, error: '上传失败（HTTP ' + r.status + '）'}}));
    if (!r.ok || j.ok === false) {{
      msg.className = 'hint err';
      msg.textContent = j.error || '上传失败';
      alert(j.error || '上传失败');
      return;
    }}
    msg.className = 'hint ok';
    msg.textContent = '已提交：' + (j.name || f.name);
    if (typeof showToast === 'function') showToast('纪要已提交');
    location.reload();
  }} finally {{
    btn.disabled = false;
  }}
}}
</script>""", account, active="minutes")


# ---------------------------------------------------------------- 路由

def handle(h, path: str, method: str) -> bool:
    account = web_v2.current_account(h)
    if method == "GET":
        return _get(h, path, account)
    if method == "POST":
        return _post(h, path, account)
    return False


def _not_found(h, account, text: str = "该工作不存在或已被删除。") -> bool:
    h.html(_shell("未找到", f"<div class='card'>{text}</div>", account), 404)
    return True


def _export_zip(h, task, account) -> bool:
    """一键导出：各部门 Word 打包成 zip（1_第X周_综合.docx，按部门顺序）。"""
    from urllib.parse import quote

    try:
        data, filename = minutes.export_zip(_db(), task["id"])
    except ValueError as exc:
        h.html(_shell("导出失败", f"<div class='card'>{_esc(str(exc))}</div>", account), 404)
        return True
    except Exception as exc:  # noqa: BLE001
        print("MINUTES EXPORT FAIL", repr(exc), flush=True)
        h.html(_shell("导出失败", "<div class='card'>导出失败，请稍后再试。</div>", account), 500)
        return True
    ascii_name = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "._-")
                         else "_" for ch in filename)
    h.send(200, data, "application/zip",
           {"Content-Disposition": (f'attachment; filename="{ascii_name}";'
                                    f" filename*=UTF-8''{quote(filename)}"),
            "Cache-Control": "no-store"})
    return True


def _send_docx(h, data: bytes, filename: str) -> None:
    from urllib.parse import quote

    ascii_name = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "._-")
                         else "_" for ch in filename)
    h.send(200, data,
           "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
           {"Content-Disposition": (f'attachment; filename="{ascii_name}";'
                                    f" filename*=UTF-8''{quote(filename)}"),
            "Cache-Control": "no-store"})


def _task_id(path: str):
    try:
        return int(path.rstrip("/").rsplit("/", 1)[-1])
    except ValueError:
        return 0


def _get(h, path: str, account) -> bool:
    if path == "/review/minutes":
        if not account:
            h.redirect("/login")
            return True
        if not accounts.has_permission(account, "minutes.publish"):
            h.redirect("/minutes" if accounts.has_permission(account, "minutes.upload")
                       else "/home")
            return True
        h.html(review_page(account))
        return True

    if path.startswith("/review/minutes/"):
        if not account:
            h.redirect("/login")
            return True
        if not accounts.has_permission(account, "minutes.publish"):
            h.redirect("/minutes" if accounts.has_permission(account, "minutes.upload")
                       else "/home")
            return True
        parts = [p for p in path.split("/") if p]     # review minutes <id> […]
        try:
            task_id = int(parts[2])
        except (IndexError, ValueError):
            return _not_found(h, account)
        task = minutes.get_task(_db(), task_id)
        if not task:
            return _not_found(h, account)

        if len(parts) == 4 and parts[3] == "export.zip":
            return _export_zip(h, task, account)
        if len(parts) == 4 and parts[3] == "export.docx":
            # 旧链接兼容：Word 导出已改成压缩包
            h.redirect(f"/review/minutes/{task_id}/export.zip")
            return True
        if len(parts) == 6 and parts[3] == "dept" and parts[5] == "file":
            code = parts[4]
            try:
                data, name = minutes.submission_download(_db(), task_id, code)
            except ValueError as exc:
                return _not_found(h, account, str(exc))
            _send_docx(h, data, name)
            return True
        if len(parts) == 5 and parts[3] == "dept":
            code = parts[4]
            dept = next((d for d in minutes.dept_status(_db(), task_id, task)
                         if d["code"] == code), None)
            if not dept:
                return _not_found(h, account, "部门不存在。")
            h.html(dept_detail_page(account, task, dept))
            return True
        if len(parts) == 3:
            h.html(task_page(account, task))
            return True
        return _not_found(h, account, "页面不存在。")

    if path == "/minutes":
        if not account:
            h.redirect("/login")
            return True
        if not accounts.has_permission(account, "minutes.upload"):
            h.redirect("/review/minutes"
                       if accounts.has_permission(account, "minutes.publish")
                       else "/home")
            return True
        h.html(dept_page(account))
        return True

    if path == "/minutes/template.docx":
        if not account:
            h.redirect("/login")
            return True
        if not (accounts.has_permission(account, "minutes.upload")
                or accounts.has_permission(account, "minutes.publish")):
            h.redirect("/home")
            return True
        _send_docx(h, minutes.template_docx(), "部门例会会议纪要模版.docx")
        return True

    if path.startswith("/minutes/") and (path.endswith("/file")
                                         or path.endswith("/legacy.docx")):
        # /minutes/<id>/file、/minutes/<id>/legacy.docx：本部门下载自己提交的纪要
        parts = [p for p in path.split("/") if p]      # minutes <id> file
        if len(parts) == 3 and parts[1].isdigit():
            if not account:
                h.redirect("/login")
                return True
            if not accounts.has_permission(account, "minutes.upload"):
                h.redirect("/home")
                return True
            dept_code = (account["dept_code"] or "").strip()
            try:
                data, name = minutes.submission_download(_db(), int(parts[1]), dept_code)
            except ValueError as exc:
                return _not_found(h, account, str(exc))
            _send_docx(h, data, name)
            return True

    if path.startswith("/minutes/"):
        if not account:
            h.redirect("/login")
            return True
        if not accounts.has_permission(account, "minutes.upload"):
            h.redirect("/home")
            return True
        task_id = _task_id(path)
        task = minutes.get_task(_db(), task_id) if task_id else None
        if not task:
            return _not_found(h, account)
        sub = minutes.get_submission(_db(), task_id, (account["dept_code"] or "").strip())
        h.html(editor_page(account, task, sub, readonly=bool(task["closed_at"])))
        return True

    return False


def _post(h, path: str, account) -> bool:
    if path == "/api/minutes/task":
        if not account or not accounts.has_permission(account, "minutes.publish"):
            h.fail("没有权限", 403)
            return True
        data = web_v2._body(h)
        try:
            task_id = minutes.publish(_db(), _actor(account),
                                      data.get("title", ""), data.get("note", ""),
                                      data.get("due_at", ""), data.get("week_no"))
        except ValueError as exc:
            h.fail(str(exc))
            return True
        except Exception as exc:  # noqa: BLE001
            # 别让前端只看到「发布失败」：把类名和真实原因回给已登录的主席团，
            # 同时把 traceback 打到 journal，方便事后定位。
            traceback.print_exc()
            print("MINUTES PUBLISH FAIL", repr(exc), flush=True)
            h.fail(f"发布失败：{type(exc).__name__}: {exc}", 500)
            return True
        h.json({"ok": True, "id": task_id})
        return True

    if path.startswith("/api/minutes/task/"):
        parts = path.strip("/").split("/")      # api minutes task <id> <action>
        if len(parts) != 5 or not parts[3].isdigit():
            h.fail("接口不存在", 404)
            return True
        if not account or not accounts.has_permission(account, "minutes.publish"):
            h.fail("没有权限", 403)
            return True
        task_id, action = int(parts[3]), parts[4]
        data = web_v2._body(h)
        result = {}
        try:
            if action == "close":
                minutes.close_task(_db(), _actor(account), task_id)
            elif action == "reopen":
                minutes.reopen_task(_db(), _actor(account), task_id)
            elif action == "update":
                minutes.update_task(_db(), _actor(account), task_id,
                                    data.get("title", ""), data.get("note", ""),
                                    data.get("due_at", ""), data.get("week_no"))
            elif action == "delete":
                result = minutes.delete_task(_db(), _actor(account), task_id,
                                             data.get("confirm_title", ""))
            else:
                h.fail("未知操作", 404)
                return True
        except ValueError as exc:
            h.fail(str(exc))
            return True
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            print("MINUTES TASK ACT FAIL", repr(exc), flush=True)
            h.fail(f"操作失败：{type(exc).__name__}: {exc}", 500)
            return True
        h.json({"ok": True, **result})
        return True

    if path.startswith("/api/minutes/"):
        parts = path.strip("/").split("/")      # api minutes <id> save
        if len(parts) != 4 or not parts[2].isdigit() or parts[3] != "save":
            h.fail("接口不存在", 404)
            return True
        if not account or not accounts.has_permission(account, "minutes.upload"):
            h.fail("没有权限", 403)
            return True
        task_id = int(parts[2])
        if uploads.is_multipart(h):
            try:
                _fields, files = uploads.read_form(h)
                picked = uploads.pick(files, "file")
                if not picked:
                    raise ValidationError("请选择要上传的 Word 文件")
                saved = uploads.save_file(picked[0], subdir=f"minutes/{task_id}",
                                          allowed_exts=config.MINUTES_FILE_EXTS)
                out = minutes.save_file(_db(), account, task_id,
                                        path=saved["path"], name=saved["name"],
                                        size=saved["size"])
            except (ValidationError, ValueError) as exc:
                h.fail(str(exc))
                return True
            except Exception as exc:  # noqa: BLE001
                traceback.print_exc()
                print("MINUTES UPLOAD FAIL", repr(exc), flush=True)
                h.fail(f"上传失败：{type(exc).__name__}: {exc}", 500)
                return True
            h.json({"ok": True, **out})
            return True

        data = web_v2._body(h)
        try:
            out = minutes.save(_db(), account, task_id, data.get("html", ""))
        except ValueError as exc:
            h.fail(str(exc))
            return True
        except Exception as exc:  # noqa: BLE001
            traceback.print_exc()
            print("MINUTES SAVE FAIL", repr(exc), flush=True)
            h.fail(f"保存失败：{type(exc).__name__}: {exc}", 500)
            return True
        h.json({"ok": True, **out})
        return True

    return False
