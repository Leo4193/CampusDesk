"""人事清查的页面与接口。"""

from __future__ import annotations

import hashlib
import hmac
import json
import urllib.parse

from . import accounts, census, config, web_v2
from .seal import open_seal


def _db():
    return web_v2._db


def _shell(title, body, account=None, **kw):
    return web_v2._shell(title, body, account, **kw)


def _esc(s) -> str:
    return web_v2._esc(s)


def _req(label: str) -> str:
    # 必填星号由全局脚本按 required 自动加，这里只输出 label
    return f"<label>{label}</label>"


def _options(items, selected="") -> str:
    return "".join(
        f"<option{' selected' if it == selected else ''}>{_esc(it)}</option>"
        for it in items)


def _option_pairs(pairs, selected="") -> str:
    return "".join(
        f"<option value='{_esc(v)}'{' selected' if v == selected else ''}>{_esc(label)}</option>"
        for v, label in pairs)


# ---------------------------------------------------------------- 视图

CENSUS_LABELS = [
    ("name", "姓名"), ("student_id", "学号"), ("gender", "性别"), ("grade", "年级"),
    ("college", "学院"), ("major", "专业"), ("politics", "政治面貌"),
    ("phone", "手机号"), ("birthday", "生日"), ("dept_full", "部门"),
    ("position", "任职"), ("group_name", "组别"),
]


def _done_view(round_no: int, submission) -> str:
    """我的人事清查问卷：只读展示本轮填报内容 + 撤回重填。"""
    import json

    if not submission:
        return f"""
<div style="max-width:760px;margin:0 auto">
  <div class="card"><h2>第 {round_no} 轮问卷已提交</h2>
  <div class="hint">审核通过后账号信息会更新。找不到提交记录时可联系主席团。</div></div>
</div>"""
    try:
        payload = json.loads(submission["payload"] or "{}")
    except Exception:  # noqa: BLE001
        payload = {}
    status = {"pending": "待审核", "approved": "已通过",
              "rejected": "已驳回"}.get(submission["status"], submission["status"])
    rows = "".join(
        f"<dt>{label}</dt><dd>{_esc(payload.get(key, '—') or '—')}</dd>"
        for key, label in CENSUS_LABELS)
    reject = (f"<div class='warn flash' data-kind='error'>驳回理由：{_esc(submission['reject_reason'])}</div>"
              if submission["reject_reason"] else "")
    can_withdraw = submission["status"] == "pending"
    return f"""
<div style="max-width:760px;margin:0 auto">
  <div class="card">
    <h2>第 {round_no} 轮人事清查问卷</h2>
    <div class="hint">状态：{status}　·　提交于 {_esc(submission['submitted_at'])}</div>
    {reject}
    <div class="kv" style="margin-top:16px">{rows}</div>
    <div style="margin-top:18px;display:flex;gap:10px;flex-wrap:wrap">
      {f"<button class='ghost' onclick='withdraw({submission['id']})'>撤回并重填</button>" if can_withdraw else ""}
      <a class="btnlink ghost" href="/home">返回工作台</a>
    </div>
  </div>
</div>
<script>
async function withdraw(id){{
  if (!confirm('撤回后需要重新填写问卷，确定？')) return;
  const r = await fetch('/api/census/' + id + '/withdraw', {{method:'POST',
    headers:{{'Content-Type':'application/json'}}, body: '{{}}'}});
  const j = await r.json().catch(()=>({{ok:false,error:'操作失败'}}));
  if (!r.ok || j.ok === false) {{ alert(j.error || '操作失败'); return; }}
  location.reload();
}}
</script>"""


def _verified_email(h) -> str:
    """读取 /api/verify 签发的 ``vs`` Cookie 中被验证过的学校邮箱。"""
    sess = web_v2._signer.loads(web_v2._cookie(h, "vs"))
    if not sess or not sess.get("m"):
        return ""
    try:
        email = accounts.normalize_email(open_seal(web_v2._key, sess["m"]))
    except Exception:  # noqa: BLE001
        return ""
    eh = hmac.new(web_v2._key, email.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(str(sess.get("e") or ""), eh):
        return ""
    return email


def _register_state(email: str) -> dict:
    """注册邮箱当前所处状态：pending / rejected / account / none。"""
    email = accounts.normalize_email(email)
    sid = accounts.student_id_from_email(email) or ""
    with _db().connect() as conn:
        account = accounts.find_by_email(conn, email)
        if account is None and sid:
            account = accounts.find_by_student_id(conn, sid)
        row = conn.execute(
            "SELECT * FROM census_submission WHERE lower(email)=? OR student_id=?"
            " ORDER BY id DESC LIMIT 1", (email, sid)).fetchone()
    if account is not None or (row is not None and row["status"] == "approved"):
        state = "account"
    elif row is not None and row["status"] == "pending":
        state = "pending"
    elif row is not None and row["status"] == "rejected":
        state = "rejected"
    else:
        state = "none"
    return {"state": state, "submission": row, "account": account}


def register_submitted_page(email: str, submission) -> bytes:
    """注册问卷提交后的「已提交」反馈页。"""
    try:
        payload = json.loads(submission["payload"] or "{}")
    except Exception:  # noqa: BLE001
        payload = {}
    return _shell("已提交", f"""
<div style="max-width:760px;margin:0 auto">
  <div class="card">
    <h2>已提交</h2>
    <div class="hint">你的内部账号注册申请已提交，请等待超级管理员审核。</div>
    <div class="kv" style="margin-top:16px">
      <dt>姓名</dt><dd>{_esc(payload.get('name', ''))}</dd>
      <dt>学号</dt><dd>{_esc(submission['student_id'])}</dd>
      <dt>学校邮箱</dt><dd>{_esc(email)}</dd>
      <dt>提交时间</dt><dd>{_esc(submission['submitted_at'])}</dd>
      <dt>状态</dt><dd><span class="pill">待审批</span></dd>
    </div>
    <div class="hint">审批结果会通过邮件发送到你的学校邮箱，请留意查收（含垃圾箱）。</div>
    <div style="margin-top:18px"><a class="btnlink ghost" href="/">返回首页</a></div>
  </div>
</div>""")


def register_exists_page(email: str) -> bytes:
    """邮箱已经注册过内部账号时的引导页。"""
    return _shell("你已拥有内部账号", f"""
<div style="max-width:760px;margin:0 auto">
  <div class="card">
    <h2>你已拥有内部账号</h2>
    <div class="hint">该学校邮箱（{_esc(email)}）已经注册了内部账号，请直接使用学校邮箱登录。</div>
    <div style="margin-top:18px;display:flex;gap:10px;flex-wrap:wrap">
      <a class="btnlink" href="/login">去登录</a>
      <a class="btnlink ghost" href="/">返回首页</a>
    </div>
  </div>
</div>""")


def _register_view(h) -> bytes:
    """注册页的完整状态机：未验证 → 验证 → 待审批 / 已开通 / 被驳回重填。"""
    rnd = census.current_round(_db())
    email = _verified_email(h)
    if not email:
        return form_page(None, rnd, register=True)
    state = _register_state(email)
    if state["state"] == "pending":
        return register_submitted_page(email, state["submission"])
    if state["state"] == "account":
        return register_exists_page(email)
    if state["state"] == "rejected":
        submission = state["submission"]
        try:
            payload = json.loads(submission["payload"] or "{}")
        except Exception:  # noqa: BLE001
            payload = {}
        reason = (submission["review_note"] or "").strip()
        msg = (f"你的办公系统内部账号申请暂未通过，驳回理由为{reason}。"
               "请修改后重新填写表单。")
        return form_page(None, rnd, register=True, verified_email=email,
                         prefill=payload, err=msg)
    return form_page(None, rnd, register=True, verified_email=email)


def form_page(account=None, round_no: int = 0, err: str = "", done: bool = False,
              submission=None, active: str = "", register: bool = False,
              verified_email: str = "", prefill: dict | None = None) -> bytes:
    if round_no <= 0 and not register:
        return _shell("人事清查", """
<div style="max-width:720px;margin:0 auto">
  <div class="card"><h2>当前没有进行中的人事清查</h2>
  <div class="hint">请等待主席团发起本轮清查后再填写。</div>
  <div class="hint"><a href="/home">返回工作台</a></div></div>
</div>""", account)

    if done:
        return _shell("我的人事清查问卷", _done_view(round_no, submission),
                      account, active="census")
    err_html = f"<div class='warn flash' data-kind='error' style='margin-bottom:14px'>{_esc(err)}</div>" if err else ""
    email_block = ""
    if account is None and verified_email:
        email_block = f"""
  <div class="card" id="authCard">
    <h2>已验证本人在校邮箱</h2>
    <div class="hint">已验证：{_esc(verified_email)}　<a href="/register/switch">换一个邮箱</a></div>
  </div>"""
    elif account is None:
        email_block = """
  <div class="card" id="authCard">
    <h2>第一步：验证本人在校邮箱</h2>
    <div class="row">
      <div><label>学号</label>
        <div class="mail-input">
          <input id="email" inputmode="numeric" maxlength="7" placeholder="9000021" autocomplete="off">
          <span class="suffix">@example.edu.cn</span>
        </div></div>
      <div style="flex:0 0 130px;align-self:flex-end">
        <button class="ghost" type="button" id="sendBtn">发送验证码</button></div>
    </div>
    <div class="row">
      <div><label>验证码</label><input id="code" inputmode="numeric" maxlength="6" placeholder="6 位数字"></div>
      <div style="flex:0 0 130px;align-self:flex-end"><button type="button" id="verifyBtn">验证</button></div>
    </div>
    <div class="hint" id="authMsg">提交前必须验证本人学校邮箱；验证码 10 分钟内有效。</div>
  </div>"""

    prefill = prefill or {}

    def _val(key: str, default: str = "") -> str:
        if account is not None:
            if key == "name":
                return account["display_name"] or ""
            value = account[key] if key in account.keys() else ""
            return "" if value is None else str(value)
        value = prefill.get(key, default)
        return "" if value is None else str(value)

    grade_default = (_val("grade") if account is not None
                     else _val("grade", "2024级"))
    back_link = ('/' if register else '/home')
    back_text = "返回首页" if register else "返回工作台"
    title = "注册" if register else "人事清查"
    head = ("""<div class="card"><h2>新成员注册</h2>
    <div class="hint">注册即填写人事清查问卷：提交后由超级管理员审核，
    通过后自动开通账号。初始密码 <b>ChangeMe2026!</b>，首次登录必须修改。<br>
    任职选「部门负责人（执委）」注册为<b>管理员</b>（可审批本部门报销项），
    其余任职注册为<b>一般人员</b>。审批结果会通过邮件发送到你的学校邮箱。</div></div>"""
            if register else f"""<div class="card">
    <h2>第 {round_no} 轮人事清查</h2>
    <div class="hint">本轮所有成员都需重新填写，内容全部必填（部门负责人可不填组别）。</div>
  </div>""")
    return _shell(title, f"""
<div style="max-width:760px;margin:0 auto">
  <div style="margin-bottom:14px"><a href="{back_link}" class="small" style="text-decoration:none">← {back_text}</a></div>
  {head}
  {err_html}
  {email_block}
  <form class="card" id="form">
    <h2>{"填写注册信息" if register else ("填写问卷" if account else "第二步：填写问卷")}</h2>
    <div class="row">
      <div><label>姓名</label><input name="name" required maxlength="20"
        value="{_esc(_val('name'))}"></div>
      <div><label>学号</label><input name="student_id" required pattern="\\d{{7}}" maxlength="7"
        value="{_esc(_val('student_id'))}"></div>
    </div>
    <div class="row">
      <div><label>性别</label><select name="gender" required>
        <option value="">请选择</option>{_options(config.GENDERS, _val('gender'))}
      </select></div>
      <div><label>年级</label><select name="grade" required><option value="">请选择</option>{_options(config.GRADES, grade_default)}</select></div>
    </div>
    <div class="row">
      <div><label>所属学院</label><select name="college" required>
        <option value="">请选择</option>{_options(config.COLLEGES, _val('college'))}
      </select></div>
      <div><label>专业</label><input name="major" required maxlength="30"
        value="{_esc(_val('major'))}"></div>
    </div>
    <div class="row">
      <div><label>政治面貌</label><select name="politics" required>
        <option value="">请选择</option>{_options(config.POLITICS, _val('politics'))}
      </select></div>
      <div><label>生日</label><input type="date" name="birthday" required
        value="{_esc(_val('birthday'))}"></div>
    </div>
    <div class="row">
      <div><label>部门</label><select name="dept_full" required>
        <option value="">请选择</option>
        {_option_pairs([(d['full'], f"{d['full']}（{d['short']}）") for d in config.DEPARTMENTS],
                       _val('dept_full'))}
      </select></div>
      <div><label>任职</label><select name="position" required id="position">
        <option value="">请选择</option>{_options(config.POSITIONS, _val('position'))}
      </select></div>
    </div>
    <div class="row">
      <div id="groupWrap"><label>组别</label><input name="group_name" maxlength="20"
        value="{_esc(_val('group_name'))}"></div>
      <div><label>联系方式（手机号）</label><input name="phone" required maxlength="11"
        value="{_esc(_val('phone'))}"></div>
    </div>
    <div class="hint">任职选择「部门负责人（执委）」时不需要填组别。</div>
    <div style="margin-top:16px"><button type="submit">提交问卷</button></div>
  </form>
</div>
<script>
const EXEC = {json.dumps(config.POSITION_EXECUTIVE, ensure_ascii=False)};
function syncGroup(){{
  const wrap = document.getElementById('groupWrap');
  wrap.style.display = document.getElementById('position').value === EXEC ? 'none' : '';
}}
document.getElementById('position').onchange = syncGroup;
syncGroup();

let verified = {str(account is not None or bool(verified_email)).lower()};
const REGISTER = {json.dumps(bool(register))};
const VERIFIED_EMAIL = {json.dumps(verified_email)};
const authMsg = document.getElementById('authMsg');
async function post(url, data){{
  const r = await fetch(url, {{method:'POST',headers:{{'Content-Type':'application/json'}},
    body: JSON.stringify(data)}});
  const j = await r.json().catch(()=>({{ok:false,error:'服务异常'}}));
  if(!r.ok || j.ok===false) throw new Error(j.error||'请求失败');
  return j;
}}
const sendBtn = document.getElementById('sendBtn');
if (sendBtn) sendBtn.onclick = async (e) => {{
  e.target.disabled = true;
  try {{
    await post('/api/code', {{email: document.getElementById('email').value.trim()+'@example.edu.cn'}});
    authMsg.className='hint ok'; authMsg.textContent='验证码已发送，请检查收件箱（含垃圾箱）。';
  }} catch(err) {{ authMsg.className='hint err'; authMsg.textContent=err.message; }}
  finally {{ setTimeout(()=>e.target.disabled=false, 30000); }}
}};
const verifyBtn = document.getElementById('verifyBtn');
if (verifyBtn) verifyBtn.onclick = async (e) => {{
  e.target.disabled = true;
  try {{
    const j = await post('/api/verify', {{email: document.getElementById('email').value.trim()+'@example.edu.cn',
      code: document.getElementById('code').value.trim(),
      next: REGISTER ? 'register' : ''}});
    if (j.redirect) {{ location.href = j.redirect; return; }}
    verified = true;
    authMsg.className='hint ok'; authMsg.textContent='邮箱已验证，请填写下方问卷。';
  }} catch(err) {{ authMsg.className='hint err'; authMsg.textContent=err.message; }}
  finally {{ e.target.disabled=false; }}
}};
document.getElementById('form').onsubmit = async (e) => {{
  e.preventDefault();
  if(!verified) {{ alert('请先验证学校邮箱'); return; }}
  const payload = Object.fromEntries(new FormData(e.target).entries());
  if(!{str(account is not None).lower()}) payload.email = VERIFIED_EMAIL || document.getElementById('email').value.trim()+'@example.edu.cn';
  try {{
    await post('/api/census/submit', payload);
    if (REGISTER) {{ location.href = '/register/submitted'; return; }}
    location.reload();
  }} catch(err) {{ alert(err.message); }}
}};
</script>""")


def admin_page(rounds, pending, account, can_start: bool = True) -> bytes:
    round_rows = "".join(
        f"<tr><td>第 {r['round_no']} 轮</td><td>{_esc(r['started_by'])}</td>"
        f"<td>{_esc(r['started_at'])}</td></tr>" for r in rounds) or \
        "<tr><td colspan='3' class='hint'>还没有发起过清查</td></tr>"

    items = "".join(
        f"""<tr>
<td>第 {r['round_no']} 轮</td>
<td><a href="/census/admin/{r['id']}">{_esc(_payload_field(r, 'name'))}</a></td>
<td>{_esc(r['student_id'])}</td>
<td>{_esc(_payload_field(r, 'dept_short'))}</td>
<td>{_esc(_payload_field(r, 'position'))}</td>
<td>{_esc(r['submitted_at'])}</td>
<td>
  <a class="small" href="/census/admin/{r['id']}">审核</a>
  <button class="small approve" onclick="act({r['id']},'approve')">快速通过</button>
  <button class="small reject" onclick="act({r['id']},'reject')">不通过</button>
</td></tr>""" for r in pending) or \
        "<tr><td colspan='7' class='hint'>没有待审的问卷</td></tr>"

    return _shell("人事清查管理", f"""
<div style="max-width:1000px;margin:0 auto">
  {f'''<div class="card">
    <h2>发起新一轮清查</h2>
    <div class="hint">发起后所有人都需要在「人事清查」页重新填写问卷；存量账号不受影响。</div>
    <form method="post" action="/api/census/start" style="margin-top:12px">
      <button type="submit">发起清查</button>
    </form>
  </div>''' if can_start else ""}
  <div class="card">
    <h2>历史轮次</h2>
    <table><thead><tr><th>轮次</th><th>发起人</th><th>发起时间</th></tr></thead>
    <tbody>{round_rows}</tbody></table>
  </div>
  <div class="card">
    <h2>待审问卷（{len(pending)}）</h2>
    <div class="table-wrap"><table>
      <thead><tr><th>轮次</th><th>姓名</th><th>学号</th><th>部门</th><th>任职</th><th>提交时间</th><th>操作</th></tr></thead>
      <tbody>{items}</tbody></table></div>
    <div class="hint">通过时会按问卷内容新建或更新账号；人事清查审批仅超级管理员可操作。</div>
  </div>
</div>
<script>
async function act(id, action){{
  let note = '';
  if (action === 'reject') {{
    note = prompt('不通过的原因');
    if (!note) return;
  }}
  const r = await fetch('/api/census/' + id + '/' + action, {{method:'POST',
    headers:{{'Content-Type':'application/json'}}, body: JSON.stringify({{note}})}});
  const j = await r.json();
  if (!r.ok || j.ok === false) {{ alert(j.error || '操作失败'); return; }}
  location.reload();
}}
</script>""", account, active="census-admin")


def _payload_field(row, key: str) -> str:
    try:
        return json.loads(row["payload"]).get(key, "")
    except Exception:  # noqa: BLE001
        return ""


def review_detail_page(row, account, err: str = "") -> bytes:
    payload = {}
    try:
        payload = json.loads(row["payload"])
    except Exception:  # noqa: BLE001
        pass
    err_html = f"<div class='warn flash' data-kind='error' style='margin-bottom:14px'>{_esc(err)}</div>" if err else ""
    depts = "".join(
        f"<option value='{_esc(d['full'])}'"
        f"{' selected' if d['full'] == payload.get('dept_full') else ''}>"
        f"{_esc(d['full'])}（{_esc(d['short'])}）</option>"
        for d in config.DEPARTMENTS)
    positions = "".join(
        f"<option value='{_esc(p)}'"
        f"{' selected' if p == payload.get('position') else ''}>{_esc(p)}</option>"
        for p in config.POSITIONS)
    return _shell("问卷详情", f"""
<div style="max-width:760px;margin:0 auto">
  <div style="margin-bottom:14px"><a href="/census/admin" class="small" style="text-decoration:none">← 返回列表</a></div>
  {err_html}
  <div class="card">
    <h2>{_esc(payload.get('name', ''))}（{_esc(row['student_id'])}）</h2>
    <div class="kv">
      <dt>邮箱</dt><dd>{_esc(row['email'])}</dd>
      <dt>性别 / 生日</dt><dd>{_esc(payload.get('gender', ''))} · {_esc(payload.get('birthday', ''))}</dd>
      <dt>年级 / 学院</dt><dd>{_esc(payload.get('grade', ''))} · {_esc(payload.get('college', ''))}</dd>
      <dt>专业</dt><dd>{_esc(payload.get('major', ''))}</dd>
      <dt>政治面貌</dt><dd>{_esc(payload.get('politics', ''))}</dd>
      <dt>电话</dt><dd>{_esc(payload.get('phone', ''))}</dd>
      <dt>提交时间</dt><dd>{_esc(row['submitted_at'])}</dd>
    </div>
  </div>
  <div class="card">
    <h2>审核（可在通过前修改）</h2>
    <form id="reviewForm">
      <label>部门</label><select name="dept_full">{depts}</select>
      <label>任职</label><select name="position" id="position">{positions}</select>
      <label>组别</label><input name="group_name" value="{_esc(payload.get('group_name', ''))}">
      <label>审核备注（不通过时必填理由）</label><input name="note" maxlength="100">
      <div style="margin-top:16px;display:flex;gap:10px">
        <button type="button" class="approve" onclick="submitReview('approve')">通过</button>
        <button type="button" class="reject" onclick="submitReview('reject')">不通过</button>
      </div>
    </form>
    <div class="hint">通过时会以这里的内容为准；不通过必须填写理由。</div>
  </div>
</div>
<script>
async function submitReview(action){{
  const f = new FormData(document.getElementById('reviewForm'));
  const body = {{
    note: f.get('note') || '',
    edits: action === 'approve' ? {{
      dept_full: f.get('dept_full'), position: f.get('position'),
      group_name: f.get('group_name'),
    }} : null,
  }};
  if (action === 'reject' && !body.note) {{ alert('请填写不通过的原因'); return; }}
  const r = await fetch('/api/census/{row['id']}/' + action, {{method:'POST',
    headers:{{'Content-Type':'application/json'}}, body: JSON.stringify(body)}});
  const j = await r.json().catch(()=>({{ok:false,error:'操作失败'}}));
  if (!r.ok || j.ok === false) {{ alert(j.error || '操作失败'); return; }}
  location.href = '/census/admin';
}}
</script>""", account, active="census-admin")


# ---------------------------------------------------------------- 路由

ROLE_LABEL = {"member": "一般人员", "head": "管理员",
              "presidium": "超级管理员", "root": "系统管理员"}


def people_page(infos: list[dict], q: str = "", account=None) -> bytes:
    rows = []
    for item in infos:
        p = item["payload"]
        text = " ".join(str(p.get(k, "")) for k in
                        ("name", "student_id", "dept_full", "position", "group_name"))
        if q and q not in text:
            continue
        if item["active"]:
            state = "<span style='color:#1b7f3b'>在会</span>"
        else:
            state = "<span style='color:#b3261e'>离任</span>"
        dept_text = ("—" if p.get("position") == config.POSITION_PRESIDIUM
                     else p.get("dept_full", ""))
        rows.append(
            "<tr>"
            f"<td>{_esc(p.get('name', ''))}</td>"
            f"<td class='mono'>{_esc(item['student_id'])}</td>"
            f"<td>{_esc(p.get('gender', ''))}</td>"
            f"<td>{_esc(p.get('grade', ''))}</td>"
            f"<td>{_esc(p.get('college', ''))}</td>"
            f"<td>{_esc(p.get('major', ''))}</td>"
            f"<td>{_esc(dept_text)}</td>"
            f"<td>{_esc(p.get('position', ''))}</td>"
            f"<td>{_esc(p.get('group_name', '') or '—')}</td>"
            f"<td>{state}</td>"
            f"<td>{('<a class="small" href="/census/people/%d/edit">编辑</a>'
                     % item['account_id']) if item['account_id'] else '—'}</td>"
            "</tr>")
    table = ("<div class='table-wrap'><table><thead><tr>"
             "<th>姓名</th><th>学号</th><th>性别</th><th>年级</th><th>学院</th>"
             "<th>专业</th><th>部门</th><th>任职</th><th>组别</th>"
             "<th>状态</th><th>操作</th></tr></thead>"
             f"<tbody>{''.join(rows)}</tbody></table></div>"
             if rows else "<div class='hint'>没有匹配的记录。</div>")
    return _shell("人员信息统计", f"""
<div class="card">
  <div class="page-head" style="margin-top:0">
    <h2 style="margin:0">人员信息统计（{len(infos)} 人）</h2>
    <div style="display:flex;gap:8px;align-items:center">
      <form method="get" action="/census/people" style="display:flex;gap:8px">
        <input name="q" value="{_esc(q)}" placeholder="姓名/学号/部门" style="width:200px">
        <button type="submit" class="ghost">筛选</button>
      </form>
      <a class="btnlink small" style="text-decoration:none"
         href="/census/people/export.xlsx">导出（在会）</a>
    </div>
  </div>
  <div class="hint">这里包含所有通过过人事清查的成员，已退会/停用的账号也会保留。</div>
  {table}
</div>""", account, active="census-people")


def person_edit_page(target, payload: dict, account=None, err: str = "") -> bytes:
    err_html = f"<div class='warn flash' data-kind='error' style='margin-bottom:14px'>{_esc(err)}</div>" if err else ""
    genders = _options(config.GENDERS, payload.get("gender", ""))
    grades = _options(config.GRADES, payload.get("grade", ""))
    colleges = _options(config.COLLEGES, payload.get("college", ""))
    politics = _options(config.POLITICS, payload.get("politics", ""))
    depts = _option_pairs([(d["full"], f"{d['full']}（{d['short']}）")
                           for d in config.DEPARTMENTS], payload.get("dept_full", ""))
    positions = _options(config.POSITIONS_ADMIN, payload.get("position", ""))
    return _shell("修改人员信息", f"""
<div style="max-width:760px;margin:0 auto">
  <div style="margin-bottom:14px"><a href="/census/people" class="small"
    style="text-decoration:none">← 返回人员信息统计</a></div>
  {err_html}
  <form class="card" id="personForm">
    <h2>修改人员信息</h2>
    <div class="hint">学号与登录邮箱不可在这里修改；银行卡号与密码不在本表单内。</div>
    <div class="row">
      <div>{_req("姓名")}<input name="name" required maxlength="20"
        value="{_esc(payload.get('name', ''))}"></div>
      <div><label>学号（不可改）</label>
        <input value="{_esc(target['student_id'])}" disabled></div>
    </div>
    <div class="row">
      <div>{_req("性别")}<select name="gender" required>{genders}</select></div>
      <div>{_req("年级")}<select name="grade" required>{grades}</select></div>
    </div>
    <div class="row">
      <div>{_req("所属学院")}<select name="college" required>{colleges}</select></div>
      <div>{_req("专业")}<input name="major" required maxlength="30"
        value="{_esc(payload.get('major', ''))}"></div>
    </div>
    <div class="row">
      <div>{_req("政治面貌")}<select name="politics" required>{politics}</select></div>
      <div>{_req("生日")}<input type="date" name="birthday" required
        value="{_esc(payload.get('birthday', ''))}"></div>
    </div>
    <div class="row">
      <div id="deptWrap">{_req("部门")}<select name="dept_full" id="deptSelect"
        required>{depts}</select></div>
      <div>{_req("任职")}<select name="position" required id="position">{positions}</select></div>
    </div>
    <div class="row">
      <div><label>组别</label><input name="group_name" maxlength="20"
        value="{_esc(payload.get('group_name', '') or '')}"></div>
      <div>{_req("手机号")}<input name="phone" required maxlength="11"
        value="{_esc(payload.get('phone', ''))}"></div>
    </div>
    <div class="row">
      <div><label>状态</label>
        <select name="status">
          <option value="在会"{" selected" if target["active"] else ""}>在会</option>
          <option value="离任"{" selected" if not target["active"] else ""}>离任</option>
        </select></div>
      <div></div>
    </div>
    <div style="margin-top:18px;display:flex;gap:10px;align-items:center;flex-wrap:wrap">
      <button type="submit">保存修改</button>
      <button type="button" class="ghost" onclick="resetPw()">重置密码为初始口令</button>
      <span class="hint" style="margin:0">重置后对方下次登录须修改密码</span>
    </div>
  </form>
</div>
<script>
const PRES = {json.dumps(config.POSITION_PRESIDIUM, ensure_ascii=False)};
function syncDept(){{
  const isPres = document.getElementById('position').value === PRES;
  document.getElementById('deptWrap').style.display = isPres ? 'none' : '';
  document.getElementById('deptSelect').disabled = isPres;
}}
document.getElementById('position').addEventListener('change', syncDept);
syncDept();
async function post(url, data){{
  const r = await fetch(url, {{method:'POST', headers:{{'Content-Type':'application/json'}},
    body: JSON.stringify(data)}});
  const j = await r.json().catch(()=>({{ok:false,error:'服务异常'}}));
  if(!r.ok || j.ok===false) throw new Error(j.error||'请求失败');
  return j;
}}
document.getElementById('personForm').addEventListener('submit', async (e) => {{
  e.preventDefault();
  const f = new FormData(e.target);
  const body = Object.fromEntries(f.entries());
  try {{
    await post('/api/census/people/{target['id']}', body);
    alert('已保存');
    location.href = '/census/people';
  }} catch (err) {{ alert(err.message); }}
}});
async function resetPw(){{
  if (!confirm('确定把该账号密码重置为初始口令？')) return;
  try {{
    const j = await post('/api/census/people/{target['id']}/reset_password', {{}});
    alert('已重置为：' + j.password + '（对方下次登录须修改）');
  }} catch (err) {{ alert(err.message); }}
}}
</script>""", account, active="census-people")


def handle(h, path: str, method: str) -> bool:
    if method == "GET":
        return _get(h, path)
    if method == "POST":
        return _post(h, path)
    return False


def _get(h, path: str) -> bool:
    account = web_v2.current_account(h)
    if path in ("/register", "/register/submitted", "/register/status"):
        if account:
            h.redirect("/home")
            return True
        h.html(_register_view(h))
        return True

    if path == "/register/switch":
        h.redirect("/register", {"Set-Cookie":
            "vs=; Path=/; HttpOnly; SameSite=Lax; Max-Age=0" + h.cookie_secure()})
        return True

    if path == "/census":
        round_no = census.current_round(_db())
        done = bool(account and round_no and
                    not census.needs_census(account, round_no))
        submission = None
        if done and account:
            with _db().connect() as conn:
                submission = conn.execute(
                    "SELECT * FROM census_submission WHERE student_id=?"
                    " AND round_no=? ORDER BY id DESC LIMIT 1",
                    (account["student_id"], round_no)).fetchone()
        h.html(form_page(account, round_no, done=done, submission=submission,
                         active="census"))
        return True

    if path == "/census/people":
        if not account or not accounts.has_permission(account, "census.people"):
            h.redirect("/login")
            return True
        qs = urllib.parse.parse_qs(urllib.parse.urlsplit(h.path).query)
        q = (qs.get("q") or [""])[0].strip()
        h.html(people_page(census.approved_people(_db()), q, account))
        return True

    if path == "/census/people/export.xlsx":
        if not account or not accounts.has_permission(account, "census.people"):
            h.redirect("/login")
            return True
        from . import exports as exports_mod

        data = exports_mod.people_xlsx(census.export_rows(_db()))
        stamp = __import__("datetime").datetime.now().strftime("%Y%m%d")
        h.send(200, data,
               "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
               {"Content-Disposition": f"attachment; filename*=UTF-8''"
                                        f"{__import__('urllib.parse', fromlist=['quote']).quote(f'人事清查-在会人员-{stamp}.xlsx')}"})
        return True

    if path.startswith("/census/people/") and path.endswith("/edit"):
        if not account or not accounts.has_permission(account, "census.people"):
            h.redirect("/login")
            return True
        token = path.strip("/").split("/")[2]
        with _db().connect() as conn:
            target = (accounts.find_by_id(conn, int(token))
                      if token.isdigit() else None)
        if not target:
            h.html(_shell("未找到", "<div class='card'>账号不存在。</div>", account,
                          active="census-people"), 404)
            return True
        payload = census.person_payload(_db(), target)
        h.html(person_edit_page(dict(target), payload, account))
        return True

    if path == "/census/admin":
        # 审核人（部门负责人）也要能进；只有主席团/root 能看到「发起清查」
        if not account or not accounts.has_permission(account, "census.review"):
            h.redirect("/login")
            return True
        rounds = census.list_rounds(_db())
        pending = census.pending_submissions(_db(), account)
        can_start = accounts.has_permission(account, "census.start")
        h.html(admin_page(rounds, pending, account, can_start=can_start))
        return True

    if path.startswith("/census/admin/"):
        if not account or not accounts.has_permission(account, "census.review"):
            h.redirect("/login")
            return True
        token = path.rsplit("/", 1)[-1]
        row = census.get_submission(_db(), int(token)) if token.isdigit() else None
        if not row:
            h.html(_shell("未找到", "<div class='card'>问卷不存在。</div>"), 404)
            return True
        h.html(review_detail_page(row, account))
        return True
    return False


def _post(h, path: str) -> bool:
    ip = h.client_ip()

    if path == "/api/census/submit":
        data = web_v2._body(h)
        account = web_v2.current_account(h)
        email = (data.get("email") or "").strip().lower()
        if account:
            email = account["email"]
        else:
            sess = web_v2._signer.loads(web_v2._cookie(h, "vs"))
            if not sess or not email:
                h.fail("请先验证学校邮箱", 401)
                return True
            import hashlib
            import hmac
            eh = hmac.new(web_v2._key, email.encode(), hashlib.sha256).hexdigest()
            if sess.get("e") != eh:
                h.fail("邮箱与验证时不一致", 400)
                return True
        try:
            out = census.submit(_db(), data, email, ip, allow_open=(account is None))
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "ValidationError":
                h.fail(str(exc))
            else:
                print("CENSUS SUBMIT FAIL", repr(exc), flush=True)
                h.fail("提交失败", 500)
            return True
        if account:
            census.mark_census_done(_db(), account["id"], out["round_no"])
        h.json({"ok": True, "id": out["id"], "round_no": out["round_no"]})
        return True

    if path.startswith("/api/census/people/"):
        account = web_v2.current_account(h)
        if not account or not accounts.has_permission(account, "census.people"):
            h.fail("没有权限", 403)
            return True
        parts = path.strip("/").split("/")
        token = parts[3] if len(parts) > 3 else ""
        with _db().connect() as conn:
            target = (accounts.find_by_id(conn, int(token))
                      if token.isdigit() else None)
        if not target:
            h.fail("账号不存在", 404)
            return True
        if path.endswith("/reset_password"):
            pw = accounts.reset_to_initial_password(_db(), target["id"])
            accounts.audit_db(_db(), account["email"], "account.password.reset",
                              f"account:{target['id']}", "", ip)
            h.json({"ok": True, "password": pw})
            return True
        data = web_v2._body(h)
        try:
            census.update_person(_db(), target, data, account, ip)
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "ValidationError":
                h.fail(str(exc))
            else:
                print("CENSUS PERSON UPDATE FAIL", repr(exc), flush=True)
                h.fail("保存失败", 500)
            return True
        h.json({"ok": True})
        return True

    if path == "/api/census/start":
        account = web_v2.current_account(h)
        if not account or not accounts.has_permission(account, "census.start"):
            h.fail("没有权限", 403)
            return True
        n = census.start_round(_db(), account["email"], ip)
        h.redirect("/census/admin")
        return True

    if path.startswith("/api/census/"):
        parts = path.strip("/").split("/")   # api census <id> <action>
        if len(parts) != 4:
            h.fail("接口不存在", 404)
            return True
        sub_id = int(parts[2]) if parts[2].isdigit() else 0
        action = parts[3]
        account = web_v2.current_account(h)

        if action == "withdraw":
            row = census.get_submission(_db(), sub_id)
            if not row:
                h.fail("提交记录不存在", 404)
                return True
            allowed = bool(account and account["email"] == row["email"])
            if not allowed:
                import hashlib
                import hmac
                sess = web_v2._signer.loads(web_v2._cookie(h, "vs"))
                eh = hmac.new(web_v2._key, row["email"].encode(), hashlib.sha256).hexdigest()
                allowed = bool(sess and sess.get("e") == eh)
            if not allowed:
                h.fail("只能撤回自己的提交", 403)
                return True
            try:
                census.withdraw(_db(), sub_id, row["student_id"], h.client_ip())
            except Exception as exc:  # noqa: BLE001
                if type(exc).__name__ == "ValidationError":
                    h.fail(str(exc))
                else:
                    h.fail("操作失败", 500)
                return True
            h.json({"ok": True})
            return True

        if not account or not accounts.has_permission(account, "census.review"):
            h.fail("没有权限", 403)
            return True
        data = web_v2._body(h)
        try:
            if action == "approve":
                census.review(_db(), sub_id, account, "approve",
                              edits=data.get("edits") or None,
                              note=data.get("note", ""), ip=ip)
            elif action == "reject":
                census.review(_db(), sub_id, account, "reject",
                              note=data.get("note", ""), ip=ip)
            else:
                h.fail("未知操作", 404)
                return True
        except Exception as exc:  # noqa: BLE001
            if type(exc).__name__ == "ValidationError":
                h.fail(str(exc))
            else:
                print("CENSUS REVIEW FAIL", repr(exc), flush=True)
                h.fail("操作失败", 500)
            return True
        h.json({"ok": True})
        return True

    return False
