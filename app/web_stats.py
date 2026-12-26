"""统计页面：志愿服务统计（后续报销统计也放这里）。"""

from __future__ import annotations

import json
from collections import Counter, defaultdict
from datetime import datetime

from . import accounts, config, web_v2


def _db():
    return web_v2._db


def _esc(s) -> str:
    return web_v2._esc(s)


def _shell(title, body, account=None, **kw):
    return web_v2._shell(title, body, account, **kw)


def _bar(value: int, total: int, label: str, extra: str = "") -> str:
    pct = 0 if not total else round(value * 100 / total)
    return f"""
<div class="bar-row">
  <div class="bar-label">{_esc(label)}</div>
  <div class="bar-track"><div class="bar-fill" style="width:{pct}%"></div></div>
  <div class="bar-value">{value}{extra}</div>
</div>"""


def volunteer_stats_page(account) -> bytes:
    with _db().connect() as conn:
        rows = conn.execute(
            "SELECT * FROM certificate WHERE kind=? ORDER BY id DESC",
            (config.CERT_VOLUNTEER,)).fetchall()

    status_counter = Counter(r["status"] for r in rows)
    total = len(rows)
    approved = status_counter.get("approved", 0)
    rejected = status_counter.get("rejected", 0)
    pending = status_counter.get("submitted", 0)
    rate = 0 if not (approved + rejected) else round(approved * 100 / (approved + rejected))

    project_counter = Counter()
    month_counter = Counter()
    for r in rows:
        try:
            payload = json.loads(r["payload"] or "{}")
        except Exception:  # noqa: BLE001
            payload = {}
        project_counter[payload.get("activity_name", "（未命名）")] += 1
        month_counter[(r["submitted_at"] or "")[:7]] += 1

    top_projects = project_counter.most_common(8)
    months = sorted(month_counter.items())[-6:]

    # 审批耗时（小时）：有 issued_at 的
    hours = []
    for r in rows:
        if r["issued_at"] and r["submitted_at"]:
            try:
                a = datetime.strptime(r["submitted_at"], "%Y-%m-%d %H:%M:%S")
                b = datetime.strptime(r["issued_at"], "%Y-%m-%d %H:%M:%S")
                hours.append((b - a).total_seconds() / 3600)
            except ValueError:
                pass
    avg_hours = round(sum(hours) / len(hours), 1) if hours else 0

    max_project = max([n for _, n in top_projects], default=1)
    max_month = max([n for _, n in months], default=1)

    project_bars = "".join(
        _bar(n, max_project, name, " 份") for name, n in top_projects) or \
        "<div class='hint'>还没有数据</div>"
    month_bars = "".join(
        _bar(n, max_month, f"{m} 月", " 份") for m, n in months) or \
        "<div class='hint'>还没有数据</div>"

    return _shell("志愿服务统计", f"""
<div style="max-width:1000px">
  <div class="stat-grid">
    <div class="stat"><div class="n">{total}</div><div class="l">申请总数</div></div>
    <div class="stat"><div class="n">{approved}</div><div class="l">已通过</div></div>
    <div class="stat"><div class="n">{pending}</div><div class="l">待审批</div></div>
    <div class="stat"><div class="n">{rate}%</div><div class="l">通过率</div></div>
    <div class="stat"><div class="n">{avg_hours}h</div><div class="l">平均审批耗时</div></div>
  </div>

  <div class="card">
    <h2>按服务项目</h2>
    {project_bars}
  </div>

  <div class="card">
    <h2>每月申请量</h2>
    {month_bars}
  </div>
</div>
<style>
.stat-grid{{display:grid;grid-template-columns:repeat(5,1fr);gap:12px;margin-bottom:16px}}
@media(max-width:800px){{.stat-grid{{grid-template-columns:repeat(2,1fr)}}}}
.stat{{background:rgba(255,255,255,.72);border:1px solid rgba(0,0,0,.05);
border-radius:16px;padding:18px;text-align:center;backdrop-filter:blur(14px)}}
.stat .n{{font-size:26px;font-weight:600;letter-spacing:-.02em}}
.stat .l{{font-size:12.5px;color:#6e6e73;margin-top:4px}}
.bar-row{{display:grid;grid-template-columns:160px 1fr 60px;gap:12px;align-items:center;
padding:6px 0}}
@media(max-width:700px){{.bar-row{{grid-template-columns:110px 1fr 50px}}}}
.bar-label{{font-size:13px;color:#3a3a3c;overflow:hidden;text-overflow:ellipsis;
white-space:nowrap}}
.bar-track{{height:10px;border-radius:999px;background:rgba(0,0,0,.06);overflow:hidden}}
.bar-fill{{height:100%;border-radius:999px;
background:linear-gradient(90deg,rgba(139,30,45,.55),rgba(139,30,45,.85))}}
.bar-value{{font-size:12.5px;color:#6e6e73;text-align:right}}
</style>""", account, active="vol-stats")


def expense_stats_page(activity, rows, account) -> bytes:
    from . import accounts as _accounts

    ghosts = _accounts.ghost_ids(_db())
    rows = [r for r in rows if r["applicant_id"] not in ghosts]
    from . import expenses as expense_mod

    active = [r for r in rows if r["status"] != "voided"]
    total = sum(r["amount_cents"] for r in active)
    approved = sum(r["amount_cents"] for r in active if r["status"] == "approved")
    submit_ratio = 0 if not total else round(approved * 100 / total)

    person_total = defaultdict(int)
    cat_total = defaultdict(int)
    apply_days = Counter()
    approve_days = Counter()
    for r in active:
        person_total[r["applicant_name"] or "—"] += r["amount_cents"]
        cat_total[r["category"]] += r["amount_cents"]
        day = (r["created_at"] or "")[:10]
        if day:
            apply_days[day] += 1
        done = r["chair_at"] or r["dept_at"]
        if done:
            approve_days[done[:10]] += 1

    cat_name = {c["key"]: c["name"] for c in config.EXPENSE_CATEGORIES}
    person_rows = sorted(person_total.items(), key=lambda kv: -kv[1])[:10]
    max_person = max([v for _, v in person_rows], default=1)
    cat_rows = sorted(cat_total.items(), key=lambda kv: -kv[1])
    max_cat = max([v for _, v in cat_rows], default=1)
    days = sorted(set(apply_days) | set(approve_days))[-14:]
    max_day = max([apply_days[d] for d in days] + [approve_days[d] for d in days] + [1])

    return _shell("活动报销统计", f"""
<div style="max-width:1080px">
  <div style="margin-bottom:14px">
    <a class="btnlink small ghost" href="/expenses/{_esc(activity['code'])}">← 返回活动</a>
  </div>
  <div class="stat-grid">
    <div class="stat"><div class="n">￥{expense_mod.amount_text(total)}</div><div class="l">申请总额</div></div>
    <div class="stat"><div class="n">￥{expense_mod.amount_text(approved)}</div><div class="l">已通过金额</div></div>
    <div class="stat"><div class="n">{submit_ratio}%</div><div class="l">通过金额占比</div></div>
    <div class="stat"><div class="n">{len(active)}</div><div class="l">报销项数</div></div>
  </div>

  <div class="card">
    <h2>各经办人合计</h2>
    {''.join(_bar_money(v, max_person, k, expense_mod) for k, v in person_rows) or "<div class='hint'>暂无数据</div>"}
  </div>

  <div class="card">
    <h2>各报销类别合计</h2>
    {''.join(_bar_money(v, max_cat, cat_name.get(k, k), expense_mod) for k, v in cat_rows) or "<div class='hint'>暂无数据</div>"}
  </div>

  <div class="card">
    <h2>每日申请 / 审批数量（近 {len(days)} 天）</h2>
    {''.join(_dual_bar(d, apply_days[d], approve_days[d], max_day) for d in days) or "<div class='hint'>暂无数据</div>"}
  </div>
</div>
<style>
.stat-grid{{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin-bottom:16px}}
@media(max-width:800px){{.stat-grid{{grid-template-columns:repeat(2,1fr)}}}}
.stat{{background:rgba(255,255,255,.72);border:1px solid rgba(0,0,0,.05);
border-radius:16px;padding:18px;text-align:center;backdrop-filter:blur(14px)}}
.stat .n{{font-size:22px;font-weight:600;letter-spacing:-.01em;color:#8b1e2d}}
.stat .l{{font-size:12.5px;color:#6e6e73;margin-top:4px}}
.bar-row{{display:grid;grid-template-columns:170px 1fr 90px;gap:12px;align-items:center;padding:6px 0}}
.bar-label{{font-size:13px;color:#3a3a3c;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}}
.bar-track{{height:10px;border-radius:999px;background:rgba(0,0,0,.06);overflow:hidden}}
.bar-fill{{height:100%;border-radius:999px;
background:linear-gradient(90deg,rgba(139,30,45,.5),rgba(139,30,45,.85))}}
.bar-value{{font-size:12.5px;color:#6e6e73;text-align:right}}
.dual{{display:grid;grid-template-columns:110px 1fr 110px;gap:10px;align-items:center;padding:5px 0}}
.dual .t{{font-size:12.5px;color:#6e6e73}}
.dual .bars{{display:flex;flex-direction:column;gap:4px}}
.dual .bar{{height:8px;border-radius:999px}}
.dual .apply{{background:rgba(0,0,0,.18)}}
.dual .approve{{background:rgba(139,30,45,.75)}}
.dual .legend{{font-size:12px;color:#6e6e73;display:flex;gap:10px;margin-bottom:8px}}
.dot{{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:4px}}
</style>""", account, active="expenses")


def _bar_money(value: int, max_value: int, label: str, expense_mod) -> str:
    pct = 0 if not max_value else round(value * 100 / max_value)
    return f"""
<div class="bar-row">
  <div class="bar-label">{_esc(label)}</div>
  <div class="bar-track"><div class="bar-fill" style="width:{pct}%"></div></div>
  <div class="bar-value">￥{expense_mod.amount_text(value)}</div>
</div>"""


def _dual_bar(day: str, applied: int, approved: int, max_value: int) -> str:
    a = 0 if not max_value else round(applied * 100 / max_value)
    b = 0 if not max_value else round(approved * 100 / max_value)
    return f"""
<div class="dual">
  <div class="t">{_esc(day)}</div>
  <div class="bars">
    <div class="bar apply" style="width:{a}%"></div>
    <div class="bar approve" style="width:{b}%"></div>
  </div>
  <div class="bar-value">申请 {applied} / 通过 {approved}</div>
</div>"""


def handle(h, path: str, method: str) -> bool:
    if method != "GET":
        return False
    account = web_v2.current_account(h)
    if path == "/volunteer-stats":
        if not account or not accounts.has_permission(account, "cert.approve"):
            h.redirect("/login")
            return True
        h.html(volunteer_stats_page(account))
        return True
    return False
