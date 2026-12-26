"""证明的页面与接口：志愿服务证明、工作证明、审批台。

接入方式同 web_v2：server.py 在 do_GET/do_POST 里调用 handle(h, path, method)。
"""

from __future__ import annotations

import hashlib
import hmac
import json
from datetime import datetime

from . import accounts, certificates, config, leaves, pinyin_tool, projects, web_v2
from .accounts import role_of
from .codes import VoucherCodec
from .service import ValidationError


def _db():
    return web_v2._db


def _codec() -> VoucherCodec:
    return VoucherCodec(web_v2._key)


def _esc(s) -> str:
    return web_v2._esc(s)


def _shell(title, body, account=None, **kw):
    return web_v2._shell(title, body, account, **kw)


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


# ---------------------------------------------------------------- 视图

def _options(items, selected="") -> str:
    out = []
    for it in items:
        sel = " selected" if it == selected else ""
        out.append(f"<option{sel}>{_esc(it)}</option>")
    return "".join(out)


def _guest_email(h) -> str:
    """游客验证邮箱后，从 vs 会话里取出明文邮箱（加密存放）。"""
    from .seal import open_seal

    sess = web_v2._signer.loads(web_v2._cookie(h, "vs"))
    if not sess or not sess.get("m"):
        return ""
    try:
        return open_seal(web_v2._key, sess["m"])
    except Exception:  # noqa: BLE001
        return ""


def volunteer_verify_page() -> bytes:
    """游客第一步：只验证学校邮箱；通过后跳到填报页。"""
    return _shell("开具志愿服务证明", """
<div class="narrow" style="max-width:560px;margin:0 auto">
  <div style="margin-bottom:14px"><a href="/" class="small"
    style="text-decoration:none">← 返回主页</a></div>
  <div class="card" id="authCard">
    <h2>验证学校邮箱</h2>
    <label>学号</label>
    <div class="row">
      <div style="flex:1 1 auto">
        <div class="mail-input">
          <input id="email" inputmode="numeric" maxlength="7" placeholder="9000021" autocomplete="off">
          <span class="suffix">@example.edu.cn</span>
        </div>
      </div>
      <div style="flex:0 0 132px;align-self:flex-end">
        <button class="ghost" type="button" id="sendBtn"
          style="white-space:nowrap">发送验证码</button></div>
    </div>
    <label>验证码</label>
    <input id="code" inputmode="numeric" maxlength="6" placeholder="6 位数字">
    <div style="margin-top:18px"><button type="button" id="verifyBtn">验证并继续</button></div>
    <div class="hint" id="authMsg">只接受 @example.edu.cn 邮箱；验证码 10 分钟内有效。</div>
  </div>
</div>
<script>
const authMsg = document.getElementById('authMsg');
async function post(url, data){
  const r = await fetch(url, {method:'POST',headers:{'Content-Type':'application/json'},
    body: JSON.stringify(data)});
  const j = await r.json().catch(()=>({ok:false,error:'服务异常'}));
  if(!r.ok || j.ok===false) throw new Error(j.error||'请求失败');
  return j;
}
document.getElementById('sendBtn').onclick = async (e) => {
  e.target.disabled = true;
  try {
    await post('/api/code', {email: document.getElementById('email').value.trim()+'@example.edu.cn'});
    authMsg.className='hint ok'; authMsg.textContent='验证码已发送，请检查收件箱（含垃圾箱）。';
  } catch(err) { authMsg.className='hint err'; authMsg.textContent=err.message; }
  finally { setTimeout(()=>e.target.disabled=false, 30000); }
};
document.getElementById('verifyBtn').onclick = async (e) => {
  e.target.disabled = true;
  try {
    await post('/api/verify', {email: document.getElementById('email').value.trim()+'@example.edu.cn',
      code: document.getElementById('code').value.trim()});
    location.href = '/cert/volunteer/form';
  } catch(err) {
    authMsg.className='hint err'; authMsg.textContent=err.message;
    e.target.disabled=false;
  }
};
</script>""")


def volunteer_form_html(account=None, email: str = "") -> str:
    from . import projects as project_mod
    rows = project_mod.list_projects(_db())
    options = "".join(
        f"<option value='{r['id']}'>{_esc(r['name_cn'])}（{_esc(r['name_en'])}）</option>"
        for r in rows) or "<option value=''>（暂无项目，请联系主席团录入）</option>"
    hidden = f"<input type='hidden' name='email' value='{_esc(email)}'>" if email else ""
    return f"""
<form class="card" id="volForm">
  <h2>填写证明内容</h2>
  {hidden}
  <div class="row">
    <div><label>姓名（中文）</label><input name="name" id="nameCn" required maxlength="20"
         value="{_esc(account['display_name'] if account else '')}"></div>
    <div><label>姓名（英文）</label><input name="name_en" id="nameEn" required maxlength="60"
         placeholder="Zhang San"
         value="{_esc(pinyin_tool.english_name(account['display_name']) if account and account['display_name'] else '')}"></div>
  </div>
  <div class="row">
    <div><label>学号</label><input name="student_id" required pattern="\\d{{7}}" maxlength="7"
         value="{_esc(account['student_id'] if account else '')}"></div>
    <div><label>服务日期</label><input type="date" name="service_date" required></div>
  </div>
  <label>选择服务项目</label>
  <select name="project_id" required>{options}</select>
  <div style="margin-top:16px"><button type="submit">提交申请</button></div>
</form>
<script>
(async () => {{
  const nameCn = document.getElementById('nameCn');
  const nameEn = document.getElementById('nameEn');
  if (!nameCn || !nameEn) return;
  let autoEn = true;
  nameEn.addEventListener('input', () => {{ autoEn = false; }});
  nameCn.addEventListener('blur', async () => {{
    const v = nameCn.value.trim();
    if (!v || (nameEn.value.trim() && !autoEn)) return;
    try {{
      const r = await fetch('/api/pinyin?name=' + encodeURIComponent(v));
      const j = await r.json();
      if (j.ok && j.name_en) {{ nameEn.value = j.name_en; autoEn = true; }}
    }} catch (e) {{ /* 失败就让用户手填 */ }}
  }});
  document.getElementById('volForm').onsubmit = async (e) => {{
    e.preventDefault();
    const payload = Object.fromEntries(new FormData(e.target).entries());
    try {{
      const r = await fetch('/api/cert/volunteer', {{method:'POST',
        headers:{{'Content-Type':'application/json'}}, body: JSON.stringify(payload)}});
      const j = await r.json().catch(()=>({{ok:false,error:'提交失败'}}));
      if (!r.ok || j.ok === false) throw new Error(j.error || '提交失败');
      location.href = '/cert/result?voucher=' + encodeURIComponent(j.voucher);
    }} catch (err) {{ alert(err.message); }}
  }};
}})();
</script>"""


def volunteer_form_page(account=None, email: str = "") -> bytes:
    return _shell("开具志愿服务证明", f"""
<div class="narrow" style="max-width:760px;margin:0 auto">
  <div style="margin-bottom:14px"><a href="/home" class="small" style="text-decoration:none">← 返回工作台</a></div>
  {volunteer_form_html(account, email)}
</div>""", account, active="cert-vol")


def work_form_html(account) -> str:
    depts = _options(config.DEPARTMENT_FULL)
    campuses = _options(config.CAMPUSES)
    row_tpl = f"""
    <tr>
      <td><input type="month" name="start_ym" required></td>
      <td><input type="month" name="end_ym" required></td>
      <td><select name="campus">{campuses}</select></td>
      <td><select name="dept_full">{depts}</select></td>
      <td><input name="position" required maxlength="30" placeholder="志愿者 / 组长"></td>
      <td><button type="button" class="small reject" onclick="this.closest('tr').remove()">删</button></td>
    </tr>"""
    return f"""
<form class="card" id="workForm">
  <h2>工作证明</h2>
  <div class="row">
    <div><label>姓名</label><input name="name" required maxlength="20"
         value="{_esc(account['display_name'])}"></div>
    <div><label>学号</label><input name="student_id" required pattern="\\d{{7}}" maxlength="7"
         value="{_esc(account['student_id'])}"></div>
  </div>

  <h2 style="margin-top:20px">任职经历（最多 {config.POSITION_RECORD_MAX} 段）</h2>
  <div class="table-wrap"><table class="work-table">
    <colgroup>
      <col style="width:14%"><col style="width:14%"><col style="width:15%">
      <col style="width:28%"><col style="width:20%"><col style="width:9%">
    </colgroup>
    <thead><tr>
    <th>起始</th><th>截止</th><th>校区</th><th>部门</th><th>职位</th><th></th>
  </tr></thead><tbody id="workRows">{row_tpl}</tbody></table></div>
  <div style="margin-top:10px;display:flex;justify-content:space-between">
    <button type="button" class="ghost" id="workAddRow">+ 添加一段</button>
    <span class="hint" id="workCount"></span>
  </div>

  <div style="margin-top:18px"><button type="submit">提交申请</button></div>
</form>
<style>
/* 任职经历一行 6 列：校区/部门的文字较长，固定列宽并单独收窄内边距，避免下拉框截断 */
.work-table{{table-layout:fixed;width:100%}}
.work-table th,.work-table td{{padding:9px 6px}}
.work-table input,.work-table select{{padding:10px 8px;font-size:13px}}
.work-table td:last-child{{text-align:center}}
@media(max-width:900px){{.work-table{{min-width:720px}}}}
</style>
<script>
(() => {{
  const MAX = {config.POSITION_RECORD_MAX};
  const tb = document.getElementById('workRows');
  const count = document.getElementById('workCount');
  function refreshCount() {{
    count.textContent = tb.querySelectorAll('tr').length + ' / ' + MAX + ' 段';
  }}
  document.getElementById('workAddRow').onclick = () => {{
    if (tb.querySelectorAll('tr').length >= MAX) {{ alert('最多 ' + MAX + ' 段'); return; }}
    const tr = document.createElement('tr');
    tr.innerHTML = {json.dumps(row_tpl, ensure_ascii=False)};
    tb.appendChild(tr); refreshCount();
  }};
  refreshCount();
  document.getElementById('workForm').onsubmit = async (e) => {{
    e.preventDefault();
    const f = new FormData(e.target);
    const positions = [...tb.querySelectorAll('tr')].map(tr => ({{
      start_ym: tr.querySelector('[name=start_ym]').value,
      end_ym: tr.querySelector('[name=end_ym]').value,
      campus: tr.querySelector('[name=campus]').value,
      dept_full: tr.querySelector('[name=dept_full]').value,
      position: tr.querySelector('[name=position]').value.trim(),
    }}));
    const payload = {{name: f.get('name').trim(), student_id: f.get('student_id').trim(),
      positions}};
    try {{
      const r = await fetch('/api/cert/work', {{method:'POST',
        headers:{{'Content-Type':'application/json'}}, body: JSON.stringify(payload)}});
      const j = await r.json();
      if (!r.ok || j.ok === false) throw new Error(j.error || '提交失败');
      location.href = '/cert/result?voucher=' + encodeURIComponent(j.voucher);
    }} catch (err) {{ alert(err.message); }}
  }};
}})();
</script>"""


def work_form_page(account) -> bytes:
    return _shell("申请工作证明", f"""
<div style="max-width:1000px;margin:0 auto">
  <div style="margin-bottom:14px"><a href="/home" class="small" style="text-decoration:none">← 返回工作台</a></div>
  {work_form_html(account)}
</div>""", account, active="cert-work")


def result_page(row) -> bytes:
    approved = row["status"] == "approved"
    serial = row["serial_no"] or ""
    body = f"""
<div style="max-width:760px;margin:0 auto">
  <div class="card">
    <h2>申请已提交</h2>
    <div>凭证号</div><div class="big mono">{_esc(row['voucher'])}</div>
    {f"<div>工作证明编号（开具后生成）</div><div class='mono'>{_esc(serial)}</div>" if serial else ""}
    <div class="hint">审批通过后可在此页或凭凭证号下载 PDF。</div>
    <div style="margin-top:14px">
      {"<a class='btnlink' href='/cert/pdf/" + _esc(row['voucher']) + "'>下载 PDF</a>" if approved else "<span class='pill'>待审批</span>"}
    </div>
    <div class="hint" style="margin-top:14px"><a href="/home">返回工作台</a></div>
  </div>
</div>"""
    return _shell("申请结果", body)


STATUS_TABS = [("submitted", "待审核"), ("done", "已审核"),
               ("voided", "已作废"), ("all", "全部")]
STATUS_LABEL = {"submitted": "待审批", "approved": "已通过", "rejected": "已驳回",
                "voided": "已作废", "pending": "待审批", "partial": "部分通过"}


def _leave_span(r) -> str:
    first, last = r.get("first_date"), r.get("last_date")
    if not first:
        return "—"
    return f"{first} ~ {last}" if last and last != first else first


def _leave_state(r) -> str:
    state = STATUS_LABEL.get(r["status"], r["status"])
    pending = r.get("n_pending") or 0
    if r["status"] == "submitted" and pending and pending != (r.get("n_items") or 0):
        state += f"（{pending} 条待审）"
    if r.get("is_retro"):
        state += "<span class='pill'>补开</span>"
    return state


def _leave_table(rows, status_tab: str) -> str:
    if not rows:
        return "<div class='hint'>没有记录。</div>"
    parts = []
    for r in rows:
        app_id = r["app_id"]
        state = r["status"]
        ops = (f"<button class='small ghost' onclick=\"leaveDetail({app_id})\">"
               f"查看详情</button>")
        if state == "submitted":
            ops += (f"<button class='small approve'"
                    f" onclick=\"leaveAppAct({app_id},'approve')\">通过</button>"
                    f"<button class='small reject'"
                    f" onclick=\"leaveAppAct({app_id},'reject')\">驳回</button>")
        elif state in ("approved", "partial"):
            ops += (f"<a class='btnlink small ghost'"
                    f" href='/review/leave/app/{app_id}/pdf'>下载</a>"
                    f"<button class='small reject'"
                    f" onclick=\"leaveVoid({app_id})\">作废</button>")
        elif state == "voided":
            ops += (f"<button class='small approve'"
                    f" onclick=\"leaveReissue({app_id})\">重开</button>")
        parts.append(f"""<tr>
<td><input type="checkbox" class="pick leave-pick" value="{app_id}"></td>
<td class="mono">{_esc(r['voucher'])}</td>
<td>{_esc(r['name'])}</td>
<td>{_esc(r['student_id'])}</td>
<td>{_esc(_leave_span(r))}<br><span class="hint">共 {r.get('n_items') or 0} 条</span></td>
<td>{_leave_state(r)}</td>
<td class="ops">{ops}</td></tr>""")
    return f"""<div class="table-wrap"><table>
<thead><tr><th><input type="checkbox" onclick="document.querySelectorAll('.leave-pick').forEach(c=>c.checked=this.checked)"></th>
<th>凭证号</th><th>姓名</th><th>学号</th><th>请假时间</th><th>状态</th>
<th>操作</th></tr></thead>
<tbody>{''.join(parts)}</tbody></table></div>"""


def _cert_rows(kind: str, status_tab: str) -> list:
    with _db().connect() as conn:
        if status_tab == "submitted":
            return [dict(r) for r in conn.execute(
                "SELECT * FROM certificate WHERE kind=? AND status='submitted'"
                " ORDER BY id DESC LIMIT 200", (kind,)).fetchall()]
        if status_tab in ("done", "all"):
            where = ("status IN ('approved','rejected')" if status_tab == "done"
                     else "1=1")
            return [dict(r) for r in conn.execute(
                f"SELECT * FROM certificate WHERE kind=? AND {where}"
                " ORDER BY id DESC LIMIT 300", (kind,)).fetchall()]
        return [dict(r) for r in conn.execute(
            "SELECT * FROM certificate WHERE kind=? AND status='voided'"
            " ORDER BY id DESC LIMIT 300", (kind,)).fetchall()]


def _cert_table(rows, kind: str, status_tab: str) -> str:
    is_work = kind == config.CERT_WORK
    ratings = "".join(f"<option value='{r}'>{r}</option>" for r in certificates.RATINGS)
    parts = []
    import json as _json
    for r in rows:
        payload = {}
        try:
            payload = _json.loads(r["payload"] or "{}")
        except Exception:  # noqa: BLE001
            pass
        activity = payload.get("activity_name", "—")
        detail_btn = (f"<button class='small ghost' onclick=\"certDetail({r['id']})\">查看详情</button>"
                      if is_work else "")
        # 状态与操作一律按记录本身的 status 渲染，避免「全部」页把已通过的
        # 记录显示成「已作废」（以前是按标签页判断的，切换标签就换了口径）
        row_status = r["status"]
        if row_status == "submitted":
            rating_td = (f"<td><select id='rating-{r['id']}' class='tiny'>"
                         f"<option value=''>选择评级</option>{ratings}</select></td>"
                         if is_work else "")
            ops = (f"<button class='small approve' onclick=\"certAct({r['id']},'approve','{kind}')\">通过</button>"
                   f"<button class='small reject' onclick=\"certAct({r['id']},'reject','{kind}')\">驳回</button>")
            state = "待审批"
        elif row_status == "voided":
            rating_td = f"<td>{_esc(r['rating'] or '—')}</td>" if is_work else ""
            ops = (f"<button class='small approve' onclick=\"reissueAct({r['id']})\">重开</button>")
            reason = (r["void_reason"] or "").strip()
            state = f"已作废（{_esc(reason)}）" if reason else "已作废"
        elif row_status == "approved":
            rating_td = f"<td>{_esc(r['rating'] or '—')}</td>" if is_work else ""
            ops = (f"<a class='btnlink small ghost' href='/cert/pdf/{_esc(r['voucher'])}'>下载</a>"
                   f"<button class='small reject' onclick=\"voidAct({r['id']})\">作废</button>")
            state = "已通过"
        else:                                    # rejected / 其它
            rating_td = f"<td>{_esc(r['rating'] or '—')}</td>" if is_work else ""
            ops = f"<span class='hint'>{_esc(r['reject_reason'] or '')}</span>"
            state = STATUS_LABEL.get(row_status, row_status)
        ops = detail_btn + ops
        mid = (f"<td>{_esc(r['submitted_at'])}</td>" if is_work
               else f"<td>{_esc(activity)}</td>")
        parts.append(f"""<tr>
<td><input type="checkbox" class="pick" value="{r['id']}"></td>
<td class="mono">{_esc(r['voucher'])}</td>
<td>{_esc(r['name'])}</td>
<td>{_esc(r['student_id'])}</td>
{rating_td}
{mid}
<td>{state}</td>
<td class="ops">{ops}</td></tr>""")
    rating_th = "<th>绩效评级</th>" if is_work else ""
    mid_th = "<th>提交时间</th>" if is_work else "<th>申请活动</th>"
    empty = "" if rows else "<div class='hint'>没有记录。</div>"
    return f"""
<div class="table-wrap"><table>
<thead><tr><th></th><th>凭证号</th><th>姓名</th><th>学号</th>{rating_th}
{mid_th}<th>状态</th><th>操作</th></tr></thead>
<tbody>{''.join(parts)}</tbody></table></div>{empty}"""


def _in_range(row, date_from: str, date_to: str) -> bool:
    ts = (row.get("submitted_at") or row.get("voided_at") or "")[:10]
    if date_from and ts < date_from:
        return False
    if date_to and ts > date_to:
        return False
    return True


def _month_chart(rows) -> str:
    from collections import Counter
    counter = Counter()
    for r in rows:
        ts = (r.get("submitted_at") or r.get("voided_at") or "")[:7]
        if ts:
            counter[ts] += 1
    if not counter:
        return "<div class='hint'>暂无数据</div>"
    peak = max(counter.values())
    bars = "".join(
        f"<div class='mbar'><div class='mfill' style='height:{round(n * 100 / peak)}%'></div>"
        f"<div class='mlabel'>{m}</div><div class='mcount'>{n}</div></div>"
        for m, n in sorted(counter.items())[-8:])
    return f"<div class='chart'>{bars}</div>"


def _stats(rows, status_tab: str) -> str:
    total = len(rows)
    approved = sum(1 for r in rows if r["status"] == "approved")
    rejected = sum(1 for r in rows if r["status"] == "rejected")
    return (f"<div class='stat-strip'>共 <b>{total}</b> 条"
            f"　·　通过 <b>{approved}</b>　·　驳回 <b>{rejected}</b></div>")


def export_xlsx(kind: str, status_tab: str, date_from: str = "",
                date_to: str = "") -> tuple[bytes, str]:
    """导出当前分类的审批记录为 xlsx。"""
    from io import BytesIO

    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    if kind == "leave":
        ws.title = "请假单审批"
        ws.append(["凭证号", "请假单编号", "申请人", "学号", "日期", "起始节", "结束节",
                   "课程号", "课程名称", "任课教师", "事由", "状态", "审批人", "审批时间"])
        for r in [x for x in leaves.list_export_rows(_db(), status_tab)
                  if _in_range(x, date_from, date_to)]:
            status = ("已作废" if r["app_status"] == "voided"
                      else STATUS_LABEL.get(r["status"], r["status"]))
            ws.append([r["voucher"], r["slip_no"], r["name"], r["student_id"],
                       r["course_date"], r["period_start"], r["period_end"],
                       r["course_code"], r["course_name"], r["teacher"], r["reason"],
                       status, r.get("approved_by") or "",
                       (r.get("approved_at") or "")[:19]])
        name = f"请假单审批-{dict(STATUS_TABS).get(status_tab, status_tab)}.xlsx"
    else:
        label = config.CERT_LABEL.get(kind, kind)
        ws.title = label[:28]
        ws.append(["凭证号", "类型", "姓名", "学号", "提交时间", "状态",
                   "开具时间", "绩效评级", "作废原因"])
        for r in [x for x in _cert_rows(kind, status_tab)
                  if _in_range(x, date_from, date_to)]:
            ws.append([r["voucher"], label, r["name"], r["student_id"],
                       r["submitted_at"], STATUS_LABEL.get(r["status"], r["status"]),
                       r["issued_at"] or "", r["rating"] or "", r["void_reason"] or ""])
        name = f"{label}-{dict(STATUS_TABS).get(status_tab, status_tab)}.xlsx"
    buf = BytesIO()
    wb.save(buf)
    return buf.getvalue(), name


def _recent7(rows, applied_key: str, approved_key: str):
    """最近 7 天的申请数 / 通过数。"""
    from datetime import date, timedelta

    today = date.today()
    days = [(today - timedelta(days=i)).isoformat() for i in range(6, -1, -1)]
    applied = {d: 0 for d in days}
    approved = {d: 0 for d in days}
    for r in rows:
        a = (r.get(applied_key) or "")[:10]
        if a in applied:
            applied[a] += 1
        b = (r.get(approved_key) or "")[:10]
        if b in approved:
            approved[b] += 1
    return days, applied, approved


def _recent_pair(rows, kind: str):
    if kind in (config.CERT_WORK, config.CERT_VOLUNTEER):
        return _recent7(rows, "submitted_at", "issued_at")
    return _recent7(rows, "submitted_at", "approved_at")


def _chart_7d(rows, kind: str) -> str:
    if kind == config.CERT_WORK or kind == config.CERT_VOLUNTEER:
        days, applied, approved = _recent7(rows, "submitted_at", "issued_at")
    else:
        days, applied, approved = _recent7(rows, "submitted_at", "approved_at")
    peak = max([*applied.values(), *approved.values(), 1])
    cols = []
    for d in days:
        h1 = round(applied[d] * 100 / peak)
        h2 = round(approved[d] * 100 / peak)
        cols.append(f"""<div class="day">
  <div class="pairs">
    <div class="b applied" style="height:{h1}%" title="申请 {applied[d]}"></div>
    <div class="b approved" style="height:{h2}%" title="通过 {approved[d]}"></div>
  </div>
  <div class="dlabel">{d[5:]}</div>
  <div class="dcount">{applied[d]}/{approved[d]}</div>
</div>""")
    return f"""
<div class="chart-head">近 7 天申请 / 通过</div>
<div class="chart7">{"".join(cols)}</div>
<div class="legend"><span><i class="dot applied"></i>申请</span>
<span><i class="dot approved"></i>通过</span></div>"""


def review_page(account, tab: str = "leave", status_tab: str = "submitted",
                date_from: str = "", date_to: str = "", q: str = "") -> bytes:
    tabs = [("leave", "请假单审批"), ("volunteer", "志愿服务证明审批"),
            ("work", "工作证明审批")]
    if tab not in ("leave", "volunteer", "work"):
        tab = "leave"
    if status_tab not in ("submitted", "done", "voided", "all"):
        status_tab = "submitted"
    nav = "".join(
        f"<a class='seg{' on' if key == tab else ''}'"
        f" href='/review/certs?type={key}&status={status_tab}'>{label}</a>"
        for key, label in tabs)
    status_opts = "".join(
        f"<option value='{key}'{' selected' if key == status_tab else ''}>{label}</option>"
        for key, label in STATUS_TABS)

    if tab == "leave":
        all_rows = leaves.list_apps(_db(), "all")
        rows = leaves.list_apps(_db(), status_tab)
        kind = ""
    else:
        kind = config.CERT_VOLUNTEER if tab == "volunteer" else config.CERT_WORK
        all_rows = _cert_rows(kind, "all")
        rows = _cert_rows(kind, status_tab)
    rows = [r for r in rows if _in_range(r, date_from, date_to)]
    if q:
        key = q.strip()
        rows = [r for r in rows
                if key in (r.get("voucher") or "")
                or key in (r.get("name") or "")
                or key in (r.get("student_id") or "")]
    batch_bar = ""
    if status_tab == "submitted":
        if tab == "leave":
            batch_bar = ('<button class="small approve" onclick="batchLeave()">'
                         '批量通过</button>')
        elif tab == "volunteer":
            batch_bar = ('<button class="small approve" onclick="batchApprove(\'volunteer\')">'
                         '批量通过</button>')
        else:
            ratings = "".join(f"<option value='{r}'>{r}</option>"
                              for r in certificates.RATINGS)
            batch_bar = (f"<select id='batchRating' class='tiny'>"
                         f"<option value=''>批量评级</option>{ratings}</select>"
                         f"<button class='small approve' onclick=\"batchApprove('work')\">"
                         f"批量通过</button>")
    batch_bar = f'<div class="tab-tools">{batch_bar}</div>' if batch_bar else ""
    content = (_leave_table(rows, status_tab) if tab == "leave"
               else _cert_table(rows, kind, status_tab))
    stats = _stats(rows, status_tab)
    chart = _chart_7d(all_rows, kind or "leave")
    days, applied, approved = _recent_pair(all_rows, kind or "leave")
    today = days[-1] if days else ""
    today_box = (f'<div class="today-nums"><div>当日申请 <b>{applied.get(today, 0)}</b></div>'
                 f'<div>当日通过 <b>{approved.get(today, 0)}</b></div></div>')
    export_url = (f"/review/certs/export.xlsx?type={tab}&status={status_tab}"
                  f"&from={date_from}&to={date_to}")
    import json as _json
    cert_data = {}
    for r in (rows if tab != "leave" else []):
        try:
            payload = _json.loads(r["payload"] or "{}")
        except Exception:  # noqa: BLE001
            payload = {}
        cert_data[r["id"]] = {
            "name": r["name"], "student_id": r["student_id"],
            "submitted_at": r["submitted_at"], "voucher": r["voucher"],
            "positions": payload.get("positions") or [],
            "ratings": certificates.RATINGS,
        }
    cert_data_json = _json.dumps(cert_data, ensure_ascii=False)
    return _shell("证明审批", f"""
<div style="max-width:1400px">
  <div class="seg-bar">{nav}</div>
  <div class="review-main">
    <div class="card">
      <div class="card-head">
        <div class="head-left">
          <div>{stats}</div>
          <form class="range-form" method="get" action="/review/certs">
            <input type="hidden" name="type" value="{tab}">
            <input type="hidden" name="status" value="{status_tab}">
            <input type="date" name="from" value="{date_from}">
            <span class="hint">至</span>
            <input type="date" name="to" value="{date_to}">
            <input name="q" value="{q}" placeholder="凭证号/姓名/学号">
            <button class="btnlink small" type="submit">按时间筛选</button>
            <a class="btnlink small ghost" href="{export_url}">导出 excel 表格</a>
          </form>
        </div>
        <div class="head-right">
          <select class="status-sel" onchange="location.href='/review/certs?type={tab}&status='+this.value">
            {status_opts}
          </select>
        </div>
      </div>
      {batch_bar}
      {content}
    </div>
    <div class="card chart-side">{chart}{today_box}</div>
  </div>
</div>
<style>
.seg-bar{{display:flex;gap:8px;margin:4px 0 12px;flex-wrap:wrap}}
.seg{{padding:8px 16px;border-radius:999px;background:#fff;
border:1px solid var(--line);text-decoration:none;color:var(--text-2);font-size:13.5px;
box-shadow:var(--shadow-1);transition:background .15s var(--ease),border-color .15s var(--ease)}}
.seg:hover{{background:#f7f8fa}}
.seg.on{{background:var(--accent-tint);color:var(--accent-ink);
border-color:rgba(139,30,45,.22);font-weight:600;box-shadow:none}}
.review-main{{display:grid;grid-template-columns:minmax(0,1fr) 300px;gap:18px;
align-items:start}}
@media(max-width:1100px){{.review-main{{grid-template-columns:1fr}}}}
.card-head{{display:flex;justify-content:space-between;align-items:flex-start;gap:12px;
flex-wrap:wrap;margin-bottom:10px}}
.head-left{{display:flex;flex-direction:column;gap:8px}}
.range-form{{display:flex;gap:8px;align-items:center;flex-wrap:wrap}}
.range-form input{{width:auto;min-height:38px;padding:7px 11px;border-radius:10px;
font-size:13px;border:1px solid var(--line);background:#fff}}
.status-sel{{width:auto;min-height:38px;padding:7px 12px;border-radius:10px;
font-size:13px;border:1px solid var(--line);background:#fff}}
.chart-side{{padding:20px 20px 18px}}
.today-nums{{display:flex;gap:16px;margin-top:14px;padding-top:12px;
border-top:1px solid var(--line-2);font-size:13px;color:var(--muted)}}
.today-nums b{{font-size:18px;color:var(--accent);margin-left:4px;
font-variant-numeric:tabular-nums}}
.chart-head{{font-size:13px;color:#6e6e73;margin-bottom:10px}}
.chart7{{display:flex;gap:8px;align-items:flex-end;height:180px}}
.day{{flex:1 1 0;display:flex;flex-direction:column;justify-content:flex-end;height:100%}}
.pairs{{display:flex;gap:3px;align-items:flex-end;height:100%}}
.b{{flex:1 1 0;border-radius:4px 4px 0 0;min-height:2px}}
.b.applied{{background:rgba(0,0,0,.22)}}
.b.approved{{background:rgba(139,30,45,.8)}}
.dlabel{{font-size:10px;color:var(--muted-2);text-align:center;margin-top:6px;
white-space:nowrap;letter-spacing:-.01em;font-variant-numeric:tabular-nums}}
.dcount{{font-size:10px;color:var(--text-2);text-align:center;
font-variant-numeric:tabular-nums}}
.legend{{display:flex;gap:12px;font-size:12px;color:#6e6e73;margin-top:10px}}
.legend .dot{{width:8px;height:8px;border-radius:50%;display:inline-block;margin-right:4px}}
.dot.applied{{background:rgba(0,0,0,.22)}}
.dot.approved{{background:rgba(139,30,45,.8)}}
.tab-tools{{margin-bottom:10px;display:flex;gap:10px;align-items:center;flex-wrap:wrap}}
.tab-tools select{{width:auto;min-width:150px;min-height:38px;padding:7px 12px;
border-radius:10px;font-size:13px;border:1px solid var(--line);background:#fff}}
</style>
<div id="certModal" style="display:none;position:fixed;inset:0;z-index:60;
background:rgba(0,0,0,.5);align-items:center;justify-content:center;padding:20px">
  <div style="background:#fff;border-radius:16px;width:min(720px,94vw);max-height:88vh;
  overflow:auto;padding:22px;position:relative">
    <button type="button" onclick="document.getElementById('certModal').style.display='none';document.body.classList.remove('modal-open')"
      style="position:absolute;right:14px;top:12px;background:#fff;color:#1c1c1e;border:0;
      font-size:14px;cursor:pointer">关闭</button>
    <div id="certModalBody"></div>
  </div>
</div>
<script>
const CERT_DATA = {cert_data_json};
function certDetail(id){{
  const d = CERT_DATA[id]; if (!d) return;
  const rows = d.positions.map((p, i) =>
    `<tr><td>${{i + 1}}</td><td>${{p.start_ym}}</td><td>${{p.end_ym}}</td>` +
    `<td>${{p.campus}}</td><td>${{p.dept_full}}</td><td>${{p.position}}</td></tr>`).join('');
  document.getElementById('certModalBody').innerHTML = `
    <h2 style="margin:0 0 12px">工作证明申请</h2>
    <div class="kv">
      <dt>姓名</dt><dd>${{d.name}}</dd>
      <dt>学号</dt><dd>${{d.student_id}}</dd>
      <dt>提交时间</dt><dd>${{d.submitted_at}}</dd>
      <dt>凭证号</dt><dd class="mono">${{d.voucher}}</dd>
    </div>
    <h2 style="margin:18px 0 8px">任职经历</h2>
    <div class="table-wrap"><table><thead><tr><th>#</th><th>起始</th><th>截止</th>
      <th>校区</th><th>部门</th><th>职位</th></tr></thead><tbody>${{rows}}</tbody></table></div>
    <div style="margin-top:18px;display:flex;gap:10px;align-items:center;flex-wrap:wrap">
      <select id="modalRating" style="width:auto;min-width:140px">
        <option value="">选择绩效评级</option>${{d.ratings.map(r => `<option>${{r}}</option>`).join('')}}
      </select>
      <button class="small approve" onclick="modalApprove(${{id}})">审批通过</button>
      <button class="small reject" onclick="modalReject(${{id}})">打回</button>
    </div>`;
  document.getElementById('certModal').style.display = 'flex';
  document.body.classList.add('modal-open');
}}
async function modalApprove(id){{
  const rating = document.getElementById('modalRating').value;
  if (!rating) {{ alert('请先选择绩效评级'); return; }}
  const res = await post('/api/cert/' + id + '/approve', {{rating}});
  if (!res.ok) {{ alert(res.error || '操作失败'); return; }}
  location.reload();
}}
async function modalReject(id){{
  const reason = prompt('打回理由'); if (!reason) return;
  const res = await post('/api/cert/' + id + '/reject', {{reason}});
  if (!res.ok) {{ alert(res.error || '操作失败'); return; }}
  location.reload();
}}
async function post(url, body){{
  const r = await fetch(url, {{method:'POST', headers:{{'Content-Type':'application/json'}},
    body: JSON.stringify(body || {{}})}});
  const j = await r.json().catch(()=>({{ok:false, error:'操作失败'}}));
  return {{ok: r.ok && j.ok !== false, error: j.error}};
}}
function closeModal(){{
  document.getElementById('certModal').style.display = 'none';
  document.body.classList.remove('modal-open');
}}
function esc(s){{
  return String(s === null || s === undefined ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
}}
async function leaveDetail(id){{
  const r = await fetch('/api/review/leave/app/' + id);
  const d = await r.json().catch(() => ({{ok:false, error:'加载失败'}}));
  if (!r.ok || d.ok === false) {{ alert(d.error || '加载失败'); return; }}
  const a = d.app;
  const items = d.items.map((it, i) => {{
    let ops = '';
    if (it.status === 'pending') {{
      ops = `<button class="small approve" onclick="leaveItemAct(${{id}},${{it.id}},'approve')">通过</button>` +
            `<button class="small reject" onclick="leaveItemAct(${{id}},${{it.id}},'reject')">驳回</button>`;
    }} else if (it.status === 'approved') {{
      ops = `<a class="btnlink small ghost" href="/review/leave/item/${{it.id}}/pdf">下载</a>`;
    }} else {{
      ops = `<span class="hint">${{esc(it.reject_reason || '')}}</span>`;
    }}
    return `<tr><td>${{i + 1}}</td>` +
      `<td>${{esc(it.course_date)}}<br><span class="hint">第${{esc(it.period_start)}}-${{esc(it.period_end)}}节</span></td>` +
      `<td>${{esc(it.course_code)}}<br><span class="hint">${{esc(it.course_name)}}</span></td>` +
      `<td>${{esc(it.teacher)}}</td><td class="mono">${{esc(it.slip_no)}}</td>` +
      `<td>${{esc(it.status_label)}}</td>` +
      `<td class="ops">${{ops}}</td></tr>`;
  }}).join('');
  let appOps = '';
  if (a.status === 'submitted') {{
    appOps += `<button class="small approve" onclick="leaveAppAct(${{id}},'approve')">全部通过</button>` +
              `<button class="small reject" onclick="leaveAppAct(${{id}},'reject')">整单驳回</button>`;
  }}
  if (a.status !== 'voided' && a.n_approved) {{
    appOps += `<a class="btnlink small ghost" href="/review/leave/app/${{id}}/pdf">下载 PDF</a>`;
  }}
  if (a.status === 'voided') {{
    appOps += `<button class="small approve" onclick="leaveReissue(${{id}})">重开一张</button>`;
  }} else {{
    appOps += `<button class="small reject" onclick="leaveVoid(${{id}})">作废</button>`;
  }}
  const logs = d.logs.map(l =>
    `<tr><td class="small">${{esc(l.at)}}</td><td class="small">${{esc(l.kind)}}</td>` +
    `<td class="small">${{esc(l.detail)}}</td></tr>`).join('') ||
    `<tr><td colspan="3" class="hint">暂无记录</td></tr>`;
  document.getElementById('certModalBody').innerHTML = `
    <h2 style="margin:0 0 12px">请假单审批</h2>
    <div class="kv">
      <dt>申请人</dt><dd>${{esc(a.name)}}</dd>
      <dt>学号</dt><dd>${{esc(a.student_id)}}</dd>
      <dt>学院</dt><dd>${{esc(a.college)}}</dd>
      <dt>凭证号</dt><dd class="mono">${{esc(a.voucher)}}</dd>
      <dt>提交时间</dt><dd>${{esc(a.submitted_at)}}</dd>
      <dt>事由</dt><dd>${{esc(a.reason)}}</dd>
      <dt>状态</dt><dd>${{esc(a.status_label)}}</dd>
      <dt>被查看</dt><dd>${{a.views}} 次</dd>
    </div>
    <h2 style="margin:18px 0 8px">请假条目</h2>
    <div class="table-wrap"><table><thead><tr><th>#</th><th>时间</th><th>课程</th>
      <th>教师</th><th>请假单编号</th><th>状态</th><th>操作</th></tr></thead>
      <tbody>${{items}}</tbody></table></div>
    <div style="margin-top:16px;display:flex;gap:10px;align-items:center;flex-wrap:wrap">
      ${{appOps}}</div>
    <h2 style="margin:18px 0 8px">操作与访问记录</h2>
    <div class="table-wrap"><table><thead><tr><th>时间</th><th>类型</th><th>内容</th></tr></thead>
      <tbody>${{logs}}</tbody></table></div>`;
  document.getElementById('certModal').style.display = 'flex';
  document.body.classList.add('modal-open');
}}
async function leaveAppAct(id, action){{
  const body = {{}};
  if (action === 'reject') {{
    const reason = prompt('驳回理由'); if (!reason) return; body.reason = reason;
  }} else if (!confirm('将该申请的全部待审条目一次通过？')) {{
    return;
  }}
  const res = await post('/api/review/leave/app/' + id + '/' + action, body);
  if (!res.ok) {{ alert(res.error || '操作失败'); return; }}
  closeModal();
  location.reload();
}}
async function leaveItemAct(appId, itemId, action){{
  const body = {{}};
  if (action === 'reject') {{
    const reason = prompt('驳回理由'); if (!reason) return; body.reason = reason;
  }}
  const res = await post('/api/review/leave/item/' + itemId + '/' + action, body);
  if (!res.ok) {{ alert(res.error || '操作失败'); return; }}
  leaveDetail(appId);
}}
async function leaveVoid(id){{
  const reason = prompt('作废原因'); if (!reason) return;
  const res = await post('/api/review/leave/app/' + id + '/void', {{reason}});
  if (!res.ok) {{ alert(res.error || '操作失败'); return; }}
  closeModal();
  location.reload();
}}
async function leaveReissue(id){{
  if (!confirm('按原内容重新开一张请假单？')) return;
  const res = await post('/api/review/leave/app/' + id + '/reissue', {{}});
  if (!res.ok) {{ alert(res.error || '操作失败'); return; }}
  alert('已重开，新的凭证号见「待审核」');
  closeModal();
  location.reload();
}}
async function batchLeave(){{
  const picks = [...document.querySelectorAll('.leave-pick:checked')].map(c => c.value);
  if (!picks.length) {{ alert('请先勾选要通过的申请'); return; }}
  if (!confirm('批量通过 ' + picks.length + ' 张请假单？')) return;
  for (const id of picks) {{
    const res = await post('/api/review/leave/app/' + id + '/approve', {{}});
    if (!res.ok) alert('第 ' + id + ' 条失败：' + (res.error || '未知错误'));
  }}
  location.reload();
}}
async function certAct(id, action, kind){{
  const body = {{}};
  if (action === 'reject') {{
    const reason = prompt('驳回理由'); if (!reason) return; body.reason = reason;
  }} else if (kind === 'work') {{
    const sel = document.getElementById('rating-' + id);
    if (!sel || !sel.value) {{ alert('请先选择绩效评级'); return; }}
    body.rating = sel.value;
  }}
  const res = await post('/api/cert/' + id + '/' + action, body);
  if (!res.ok) {{ alert(res.error || '操作失败'); return; }}
  location.reload();
}}
async function voidAct(id){{
  const reason = prompt('作废原因'); if (!reason) return;
  const res = await post('/api/cert/' + id + '/void', {{reason}});
  if (!res.ok) {{ alert(res.error || '操作失败'); return; }}
  location.reload();
}}
async function reissueAct(id){{
  if (!confirm('按原内容重新开具一张证明？')) return;
  const res = await post('/api/cert/' + id + '/reissue', {{}});
  if (!res.ok) {{ alert(res.error || '操作失败'); return; }}
  alert('已重开，新的凭证号见「待审核」');
  location.reload();
}}
async function batchApprove(kind){{
  const ratingEl = document.getElementById('batchRating');
  const rating = ratingEl ? ratingEl.value : '';
  const picks = [...document.querySelectorAll('.pick:checked')].map(c => c.value);
  if (!picks.length) {{ alert('请先勾选要审批的记录'); return; }}
  if (kind === 'work' && !rating) {{ alert('请先选择批量评级'); return; }}
  for (const id of picks) {{
    const body = kind === 'work' ? {{rating}} : {{}};
    const res = await post('/api/cert/' + id + '/approve', body);
    if (!res.ok) alert('第 ' + id + ' 条失败：' + (res.error || '未知错误'));
  }}
  location.reload();
}}
</script>""", account, active="review-certs")


def handle(h, path: str, method: str) -> bool:
    if method == "GET":
        return _get(h, path)
    if method == "POST":
        return _post(h, path)
    return False


def _get(h, path: str) -> bool:
    account = web_v2.current_account(h)

    if path == "/api/pinyin":
        from urllib.parse import parse_qs, urlparse
        q = parse_qs(urlparse(h.path).query)
        name = (q.get("name") or [""])[0]
        h.json({"ok": True, "name_en": pinyin_tool.english_name(name)})
        return True

    if path == "/cert/volunteer/apply":
        # 已登录：直接进带侧边栏的填报页；游客：先验证邮箱
        if account:
            h.html(volunteer_form_page(account))
            return True
        h.html(volunteer_verify_page())
        return True

    if path == "/cert/volunteer/form":
        if account:
            h.redirect("/cert/volunteer/apply")
            return True
        email = _guest_email(h)
        if not email:
            h.redirect("/cert/volunteer/apply")
            return True
        h.html(volunteer_form_page(email=email))
        return True

    if path == "/cert/work/apply":
        if not account:
            h.redirect("/login")
            return True
        h.html(work_form_page(account))
        return True

    if path == "/cert/result":
        from urllib.parse import parse_qs, urlparse
        q = parse_qs(urlparse(h.path).query)
        voucher = (q.get("voucher") or [""])[0]
        row = certificates.get_by_voucher(_db(), voucher)
        if not row:
            h.html(_shell("未找到", "<div class='card'>凭证号不存在。</div>"), 404)
            return True
        h.html(result_page(row))
        return True

    if path.startswith("/cert/pdf/"):
        voucher = path.rsplit("/", 1)[-1]
        row = certificates.get_by_voucher(_db(), voucher)
        if not row or row["status"] != "approved" or not row["pdf_path"]:
            h.html(_shell("不可下载", "<div class='card'>该证明尚未通过审批。</div>"), 404)
            return True
        from pathlib import Path
        p = Path(row["pdf_path"])
        if not p.exists():
            h.html(_shell("文件缺失", "<div class='card'>PDF 不存在，请联系管理员。</div>"), 404)
            return True
        h.send(200, p.read_bytes(), "application/pdf", {
            "Content-Disposition": f'attachment; filename="cert-{row["id"]}.pdf"',
            "Cache-Control": "no-store"})
        return True

    if path.startswith("/api/review/leave/app/"):
        if not account or not accounts.has_permission(account, "cert.approve"):
            h.fail("没有审批权限", 403)
            return True
        try:
            app_id = int(path.strip("/").split("/")[4])
        except (IndexError, ValueError):
            h.fail("接口不存在", 404)
            return True
        app = leaves.detail(_db(), app_id)
        if not app:
            h.fail("申请不存在", 404)
            return True
        h.json({"ok": True, "app": app, "items": app["items"], "logs": app["logs"]})
        return True

    if path.startswith("/review/leave/app/") and path.endswith("/pdf"):
        if not account or not accounts.has_permission(account, "cert.approve"):
            h.redirect("/login")
            return True
        try:
            app_id = int(path.strip("/").split("/")[3])
        except (IndexError, ValueError):
            h.html(_shell("无可用单据", "<div class='card'>申请不存在。</div>"), 404)
            return True
        p, _pages = leaves.ensure_pdf(_db(), app_id)
        if not p:
            h.html(_shell("无可用单据", "<div class='card'>"
                                     "该申请没有已通过的条目，或已被作废。</div>"), 404)
            return True
        leaves.log_query(_db(), app_id, f"download ({account['email']})",
                         h.client_ip(), action="download")
        h.send(200, p.read_bytes(), "application/pdf", {
            "Content-Disposition": f'attachment; filename="leave-{app_id}.pdf"',
            "Cache-Control": "no-store"})
        return True

    if path.startswith("/review/leave/item/") and path.endswith("/pdf"):
        if not account or not accounts.has_permission(account, "cert.approve"):
            h.redirect("/login")
            return True
        try:
            item_id = int(path.strip("/").split("/")[3])
        except (IndexError, ValueError):
            h.html(_shell("无可用单据", "<div class='card'>条目不存在。</div>"), 404)
            return True
        with _db().connect() as conn:
            item = conn.execute("SELECT application_id, slip_no FROM item WHERE id=?",
                                (item_id,)).fetchone()
        p = leaves.ensure_item_pdf(_db(), item_id)
        if not p or not item:
            h.html(_shell("无可用单据", "<div class='card'>"
                                     "该条目未通过或已被作废。</div>"), 404)
            return True
        leaves.log_query(_db(), item["application_id"],
                         f"download slip {item['slip_no']} ({account['email']})",
                         h.client_ip(), action="download")
        h.send(200, p.read_bytes(), "application/pdf", {
            "Content-Disposition": f'attachment; filename="{item["slip_no"]}.pdf"',
            "Cache-Control": "no-store"})
        return True

    if path == "/review/certs/export.xlsx":
        if not account or not accounts.has_permission(account, "cert.approve"):
            h.redirect("/login")
            return True
        from urllib.parse import parse_qs, urlparse
        qs = parse_qs(urlparse(h.path).query)
        tab = (qs.get("type") or ["leave"])[0]
        status_tab = (qs.get("status") or ["submitted"])[0]
        data, filename = export_xlsx(tab, status_tab,
                                     (qs.get("from") or [""])[0],
                                     (qs.get("to") or [""])[0])
        from urllib.parse import quote
        ascii_name = "".join(ch if ch.isascii() and (ch.isalnum() or ch in "._-")
                             else "_" for ch in filename)
        h.send(200, data, "application/vnd.openxmlformats-officedocument"
                          ".spreadsheetml.sheet", {
            "Content-Disposition": (f"attachment; filename=\"{ascii_name}\";"
                                    f" filename*=UTF-8''{quote(filename)}"),
            "Cache-Control": "no-store"})
        return True

    if path == "/review/certs":
        if not account or not accounts.has_permission(account, "cert.approve"):
            h.redirect("/login")
            return True
        from urllib.parse import parse_qs, urlparse
        qs = parse_qs(urlparse(h.path).query)
        tab = (qs.get("type") or ["leave"])[0]
        status_tab = (qs.get("status") or ["submitted"])[0]
        date_from = (qs.get("from") or [""])[0]
        date_to = (qs.get("to") or [""])[0]
        q = (qs.get("q") or [""])[0]
        h.html(review_page(account, tab, status_tab, date_from, date_to, q))
        return True

    return False


def _post(h, path: str) -> bool:
    ip = h.client_ip()

    if path == "/api/cert/volunteer":
        data = web_v2._body(h)
        account = web_v2.current_account(h)
        email = (data.get("email") or "").strip().lower()
        if account:
            email = account["email"]
        elif not email:
            h.fail("请先验证学校邮箱")
            return True
        else:
            sess = web_v2._signer.loads(web_v2._cookie(h, "vs"))
            eh = hmac.new(web_v2._key, email.encode(), hashlib.sha256).hexdigest()
            if not sess or sess.get("e") != eh:
                h.fail("请先验证学校邮箱（验证码）", 401)
                return True
        try:
            out = certificates.create(
                _db(), _codec(), config.CERT_VOLUNTEER, data,
                applicant_id=account["id"] if account else None,
                email=email, ip=ip, ua=h.headers.get("User-Agent", ""))
        except Exception as exc:  # ValidationError 或内部错误
            if type(exc).__name__ == "ValidationError":
                h.fail(str(exc))
            else:
                print("CERT CREATE FAIL", repr(exc), flush=True)
                h.fail("提交失败，请稍后再试", 500)
            return True
        h.json({"ok": True, "id": out["id"], "voucher": out["voucher"]})
        return True

    if path == "/api/cert/work":
        account = web_v2.current_account(h)
        if not account:
            h.fail("请先登录", 401)
            return True
        data = web_v2._body(h)
        try:
            out = certificates.create(
                _db(), _codec(), config.CERT_WORK, data,
                applicant_id=account["id"], email=account["email"],
                ip=ip, ua=h.headers.get("User-Agent", ""))
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "ValidationError":
                h.fail(str(exc))
            else:
                print("CERT CREATE FAIL", repr(exc), flush=True)
                h.fail("提交失败，请稍后再试", 500)
            return True
        h.json({"ok": True, "id": out["id"], "voucher": out["voucher"],
                "serial": out["serial"]})
        return True

    if path.startswith("/api/review/leave/"):
        parts = path.strip("/").split("/")   # api review leave <app|item> <id> <action>
        if (len(parts) != 6 or parts[3] not in ("app", "item")
                or not parts[4].isdigit()):
            h.fail("接口不存在", 404)
            return True
        account = web_v2.current_account(h)
        if not account or not accounts.has_permission(account, "cert.approve"):
            h.fail("没有审批权限", 403)
            return True
        target, target_id, action = parts[3], int(parts[4]), parts[5]
        data = web_v2._body(h)
        actor = account["display_name"] or account["email"]
        try:
            if target == "item":
                if action == "approve":
                    result = leaves.approve_item(_db(), target_id, actor, ip)
                elif action == "reject":
                    result = leaves.reject_item(_db(), target_id, actor,
                                                data.get("reason", ""), ip)
                else:
                    h.fail("未知操作", 404)
                    return True
                accounts.audit_db(_db(), account["email"], f"leave.{action}",
                                  f"item:{target_id}", data.get("reason", ""), ip)
            else:
                if action == "approve":
                    result = leaves.approve_app(_db(), target_id, actor, ip)
                elif action == "reject":
                    result = leaves.reject_app(_db(), target_id, actor,
                                               data.get("reason", ""), ip)
                elif action == "void":
                    result = leaves.void_app(_db(), target_id, actor,
                                             data.get("reason", ""), ip)
                elif action == "reissue":
                    result = leaves.reissue_app(_db(), _codec(), target_id, actor, ip)
                else:
                    h.fail("未知操作", 404)
                    return True
                accounts.audit_db(_db(), account["email"], f"leave.{action}",
                                  f"app:{target_id}", data.get("reason", ""), ip)
        except ValidationError as exc:
            h.fail(str(exc))
            return True
        except Exception as exc:  # noqa: BLE001
            print("LEAVE REVIEW FAIL", repr(exc), flush=True)
            h.fail("操作失败", 500)
            return True
        h.json({"ok": True, **result})
        return True

    if path.startswith("/api/cert/"):
        parts = path.strip("/").split("/")     # api cert <id> <action>
        if len(parts) != 4:
            h.fail("接口不存在", 404)
            return True
        account = web_v2.current_account(h)
        if not account or not accounts.has_permission(account, "cert.approve"):
            h.fail("没有审批权限", 403)
            return True
        cert_id = int(parts[2]) if parts[2].isdigit() else 0
        action = parts[3]
        data = web_v2._body(h)
        result = {}
        try:
            if action == "approve":
                certificates.approve(_db(), _codec(), cert_id, account["email"], ip,
                                     rating=(data.get("rating") or "").strip())
            elif action == "reject":
                certificates.reject(_db(), cert_id, account["email"],
                                    data.get("reason", ""), ip)
            elif action == "void":
                certificates.void(_db(), cert_id, account["email"],
                                  data.get("reason", ""), ip)
            elif action == "reissue":
                result = certificates.reissue(_db(), _codec(), cert_id,
                                              account["email"], ip)
            else:
                h.fail("未知操作", 404)
                return True
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "ValidationError":
                h.fail(str(exc))
            else:
                print("CERT REVIEW FAIL", repr(exc), flush=True)
                h.fail("操作失败", 500)
            return True
        h.json({"ok": True, **result})
        return True

    return False
