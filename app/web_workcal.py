"""工作日历：页面与接口（挂在部门云盘里）。

- `/drive/<dept>/calendar`：横向甘特图（学期切换、18 周刻度、工作条）；
- `/api/calendar/term`：设置开学日（主席团）；
- `/api/calendar/work`、`/work/update`、`/work/delete`：工作与子工作的增删改；
- `/api/calendar/work/file`、`/work/unfile`：批量关联/移除云盘文件；
- `/api/calendar/files`：给文件选择器用的云盘文件列表；
- `/api/calendar/notice`、`/notice/delete`：主席团通知（可定向投送部门）。
"""

from __future__ import annotations

import json
import traceback
from datetime import date
from urllib.parse import parse_qs, urlparse

from . import accounts, config, drive, web_v2, workcal
from .service import ValidationError


def _db():
    return web_v2._db


def _esc(s) -> str:
    return web_v2._esc(s)


def _shell(title, body, account=None, **kw):
    return web_v2._shell(title, body, account, **kw)


def _js(text) -> str:
    return _esc(json.dumps(str(text), ensure_ascii=False))


# ---------------------------------------------------------------- 页面

def _segments(weeks: list[int]) -> list[tuple[int, int]]:
    """把 [1,2,3,5,6] 拆成 [(1,3),(5,6)]，日常工作按段画条。"""
    runs: list[list[int]] = []
    for w in sorted(weeks):
        if runs and w == runs[-1][1] + 1:
            runs[-1][1] = w
        else:
            runs.append([w, w])
    return [(a, b) for a, b in runs]


def _bar(it: dict, *, child: bool = False, mini: bool = False) -> str:
    cls = "gbar"
    if child:
        cls += " child"
    if it["kind"] == "event":
        cls += " event"
    if it["visibility"] == workcal.VIS_ADMIN:
        cls += " admin-only"
    label = _esc(it["title"])
    meta_bits = []
    if it["owner"]:
        meta_bits.append(_esc(it["owner"]))
    if it["files"]:
        meta_bits.append(f"📎{len(it['files'])}")
    if it.get("children"):
        meta_bits.append(f"子{len(it['children'])}")
    meta = (f"<span class='gb-meta'>{' · '.join(meta_bits)}</span>"
            if meta_bits and not mini else "")
    parts = []
    for start, end in _segments(it["weeks"]):
        left = start / workcal.TOTAL_WEEKS * 100
        width = (end - start + 1) / workcal.TOTAL_WEEKS * 100
        style = f"left:{left:.4f}%;width:{width:.4f}%"
        title = f"{it['title']}（{workcal.week_label(start)}"
        if end != start:
            title += f"–{workcal.week_label(end)}"
        title += "）"
        parts.append(
            f"<button type='button' class='{cls}' style=\"{style}\""
            f" onclick=\"openWork({it['id']});event.stopPropagation()\""
            f" title=\"{_esc(title)}\">"
            f"<span class='gb-title'>{label}</span>{meta}</button>")
    return "".join(parts)


def _rows(roots: list[dict]) -> str:
    """只画主工作；子工作在点开主工作后的悬浮窗里以迷你甘特图展示。"""
    if not roots:
        return ("<div class='gempty'>这个学期还没有工作安排。"
                "点右上角「新建工作」开始排期。</div>")
    out = []
    for it in roots:
        kids = it.get("children", [])
        badge = f"<span class='wn-k'>子工作 {len(kids)}</span>" if kids else ""
        out.append(
            f"<div class='wrow'>"
            f"<div class='wname' onclick=\"openWork({it['id']})\">"
            f"<span class='wn-t'>{_esc(it['title'])}{badge}</span>"
            f"<span class='wn-d'>{_esc('、'.join(d['short'] for d in it['depts']))}</span>"
            f"</div>"
            f"<div class='wtrack'>{_bar(it)}</div></div>")
    return "".join(out)


def _week_head(weeks: list[dict], today_row: int | None) -> str:
    cells = []
    for w in weeks:
        cls = "gw"
        if w["teaching"] is None:
            cls += " prep"
        if today_row is not None and w["index"] == today_row:
            cls += " now"
        cells.append(f"<div class='{cls}'><b>{_esc(w['label'])}</b>"
                     f"<span>{_esc(w['range_text'] or '—')}</span></div>")
    return "".join(cells)


def _today_row(weeks: list[dict]) -> int | None:
    today = date.today()
    for w in weeks:
        if w["monday"] and w["monday"] <= today <= w["sunday"]:
            return w["index"]
    return None


def calendar_page(account, dept, *, school_year: str, season: str) -> bytes:
    db = _db()
    term = workcal.get_term(db, school_year, season)
    weeks = workcal.week_rows(term)
    # 工作数据跨学期共享：即使该学期还没设置开学日（无 work_term 记录），
    # 也要把已有工作全部列出来，切换学期不会让内容消失。
    term_id = int(term["id"]) if term else 0
    roots = workcal.list_items(db, term_id, account, dept["code"], season)
    today_row = _today_row(weeks)
    options = workcal.term_options()
    # 允许通过 URL 直接打开任意学期（如 ?term=2026-2027:spring），
    # 此时把它补进下拉框，避免选中项回落到第一个选项。
    if not any(o["school_year"] == school_year and o["season"] == season
               for o in options):
        options = [{"school_year": school_year, "season": season,
                    "label": workcal.term_label(school_year, season),
                    "short": workcal.term_short(school_year, season),
                    "is_current": False}] + options
    current_key = f"{school_year}:{season}"
    label = workcal.term_label(school_year, season)
    notices = workcal.list_notices(db, term_id, dept["code"])

    depts = drive.accessible_depts(account)
    dept_links = "".join(
        f"<a class=\"{'on' if d['code'] == dept['code'] else ''}\""
        f" href=\"/drive/{_esc(d['code'])}\">"
        f"<span class='dshort'>{_esc(d['short'])}</span>"
        f"<span class='dfull'>{_esc(d['full'])}</span></a>"
        for d in depts)

    term_opts = "".join(
        f"<option value='{o['school_year']}:{o['season']}'"
        f"{' selected' if (o['school_year'], o['season']) == (school_year, season) else ''}>"
        f"{_esc(o['label'])}{'（当前）' if o['is_current'] else ''}</option>"
        for o in options)

    can_set_term = accounts.has_permission(account, "calendar.term")
    can_create = accounts.has_permission(account, "calendar.work.create")
    can_notice = accounts.has_permission(account, "calendar.notice")

    all_items: list[dict] = []
    for it in roots:
        all_items.append(it)
        all_items.extend(it.get("children", []))
    payload = {
        "dept": dept["code"],
        "deptShort": dept["short"],
        "term": current_key,
        "schoolYear": school_year,
        "season": season,
        "termLabel": label,
        "termShort": workcal.term_short(school_year, season),
        "canCreate": can_create,
        "canDelete": accounts.has_permission(account, "calendar.work.delete"),
        "canSetTerm": can_set_term,
        "canNotice": can_notice,
        "weeks": [{"i": w["index"], "label": w["label"], "short": w["short"],
                   "range": w["range_text"]} for w in weeks],
        "items": [
            {"id": it["id"], "title": it["title"], "owner": it["owner"],
             "kind": it["kind"], "visibility": it["visibility"],
             "weeks": it["weeks"], "note": it["note"], "parent": it["parent_id"],
             "editable": it["editable"], "by": it["created_by"],
             "host": it["host"],
             "depts": [{"code": d["code"], "short": d["short"], "role": d["role"]}
                       for d in it["depts"]],
             "files": [{"link": f["link_id"], "id": f["id"], "name": f["name"]}
                       for f in it["files"]],
             "children": [c["id"] for c in it.get("children", [])]}
            for it in all_items
        ],
        "deptOptions": [{"code": d["code"], "short": d["short"],
                         "full": d["full"]} for d in config.DEPARTMENTS],
    }
    data_json = json.dumps(payload, ensure_ascii=False).replace("</", "<\\/")

    notice_rows = "".join(
        f"<div class='nt'><span class='nt-body'>{_esc(n['body'])}</span>"
        f"<span class='nt-meta'>{_esc(n['dept_short'])} · {_esc(n['created_by'])}"
        f" · {_esc(n['created_at'][5:16])}</span>"
        + (f"<button type='button' class='nt-del'"
           f" onclick=\"delNotice({n['id']})\">删除</button>" if can_notice else "")
        + "</div>"
        for n in notices) or "<div class='nt nt-empty'>暂无通知</div>"

    notice_bar = f"""
    <div class="notice-bar{' empty' if not notices else ''}">
      <span class="nb-label">主席团通知</span>
      <div class="nb-scroll">{notice_rows}</div>
    </div>"""

    body = _CAL_PAGE
    for key, value in (
        ("__DEPT_LINKS__", dept_links),
        ("__DEPT_SHORT__", _esc(dept["short"])),
        ("__DEPT_CODE__", _esc(dept["code"])),
        ("__TERM_OPTS__", term_opts),
        ("__TERM_SHORT__", _esc(workcal.term_short(school_year, season))),
        ("__WEEK_HEAD__", _week_head(weeks, today_row)),
        ("__ROWS__", _rows(roots)),
        ("__NOTICE_BAR__", notice_bar),
        ("__DATA__", data_json),
        ("__SET_TERM_DISPLAY__", "" if can_set_term else "display:none"),
        ("__CREATE_DISPLAY__", "" if can_create else "display:none"),
        ("__NOTICE_DISPLAY__", "" if can_notice else "display:none"),
    ):
        body = body.replace(key, value)
    return _shell(f"工作日历 · {dept['short']}", body, account, active="calendar")


# ---------------------------------------------------------------- 接口

def _files_index(db, dept_code: str) -> list[dict]:
    """把某部门云盘的文件摊平成「路径/文件名」，供选择器搜索。"""
    out: list[dict] = []

    def walk(parent_id, prefix: str, depth: int) -> None:
        if depth > 6:
            return
        for it in drive.list_items(db, dept_code, parent_id):
            if it["kind"] == drive.FOLDER:
                walk(it["id"], f"{prefix}{it['name']}/", depth + 1)
            else:
                out.append({"id": it["id"], "name": it["name"],
                            "path": prefix, "size": it["size"]})

    walk(None, "", 0)
    return out


def _term_from(data) -> tuple[str, str]:
    key = data.get("term") or workcal.default_term_key()
    return workcal.parse_term_key(key)


def handle(h, path: str, method: str) -> bool:
    if method == "GET":
        return _get(h, path)
    if method == "POST":
        return _post(h, path)
    return False


def _get(h, path: str) -> bool:
    if not (path.startswith("/drive/") or path.startswith("/api/calendar/")):
        return False
    account = web_v2.current_account(h)
    if not account:
        if path.startswith("/drive"):
            h.redirect("/login")
            return True
        return False

    if path == "/drive/calendar" or path == "/drive/calendar/":
        # 快捷入口：跳到「我的部门」的工作日历（主席团取第一个部门）
        depts = drive.accessible_depts(account)
        if not depts:
            h.html(_shell("工作日历", "<div class='card'>你还没有分配部门，暂时看不到工作日历。</div>",
                          account), 200)
            return True
        h.redirect(f"/drive/{depts[0]['code']}/calendar")
        return True

    if path == "/api/calendar/files":
        q = parse_qs(urlparse(h.path).query)
        try:
            dept = drive.require_dept(account, (q.get("dept") or [""])[0])
        except ValidationError as exc:
            h.fail(str(exc), 400)
            return True
        kw = (q.get("q") or [""])[0].strip().lower()
        files = _files_index(_db(), dept["code"])
        if kw:
            files = [f for f in files if kw in (f["path"] + f["name"]).lower()]
        h.json({"ok": True, "files": files[:300]})
        return True

    if path.startswith("/drive/") and path.endswith("/calendar"):
        parts = [p for p in path.split("/") if p]
        if len(parts) != 3:
            return False
        try:
            dept = drive.require_dept(account, parts[1])
        except ValidationError as exc:
            h.html(_shell("无权访问", f"<div class='card'>{_esc(str(exc))}</div>",
                          account), 403)
            return True
        q = parse_qs(urlparse(h.path).query)
        raw = (q.get("term") or [""])[0] or workcal.default_term_key()
        try:
            school_year, season = workcal.parse_term_key(raw)
        except ValidationError:
            school_year, season = workcal.parse_term_key(workcal.default_term_key())
        h.html(calendar_page(account, dept, school_year=school_year, season=season))
        return True

    return False


def _post(h, path: str) -> bool:
    if not path.startswith("/api/calendar/"):
        return False
    account = web_v2.current_account(h)
    if not account:
        h.fail("请先登录", 401)
        return True
    db = _db()

    try:
        if path == "/api/calendar/term":
            data = web_v2._body(h)
            school_year, season = _term_from(data)
            start = workcal.parse_start(data.get("start_date", ""))
            workcal.set_term(db, account, school_year, season, start)
            h.json({"ok": True})
            return True

        if path == "/api/calendar/work":
            data = web_v2._body(h)
            school_year, season = _term_from(data)
            term_id = workcal.ensure_term(db, account, school_year, season)
            parent = data.get("parent")
            parent_id = int(parent) if str(parent or "").isdigit() else None
            item_id = workcal.create_item(
                db, account, term_id,
                kind=(data.get("kind") or "daily"),
                title=data.get("title", ""),
                owner=data.get("owner", ""),
                visibility=(data.get("visibility") or workcal.VIS_ALL),
                weeks=data.get("weeks"),
                start_week=data.get("start"),
                end_week=data.get("end"),
                note=data.get("note", ""),
                parent_id=parent_id,
                host_dept=(data.get("host_dept") or account["dept_code"] or ""),
                participants=data.get("participants") or [])
            h.json({"ok": True, "id": item_id})
            return True

        if path == "/api/calendar/work/update":
            data = web_v2._body(h)
            item_id = data.get("id")
            if not str(item_id).isdigit():
                h.fail("工作不存在")
                return True
            workcal.update_item(db, account, int(item_id),
                                title=data.get("title", ""),
                                owner=data.get("owner", ""),
                                visibility=(data.get("visibility") or workcal.VIS_ALL),
                                weeks=data.get("weeks"),
                                start_week=data.get("start"),
                                end_week=data.get("end"),
                                note=data.get("note", ""),
                                kind=(data.get("kind") or "daily"))
            h.json({"ok": True})
            return True

        if path == "/api/calendar/work/delete":
            data = web_v2._body(h)
            item_id = data.get("id")
            if not str(item_id).isdigit():
                h.fail("工作不存在")
                return True
            count = workcal.delete_item(db, account, int(item_id))
            h.json({"ok": True, "deleted": count})
            return True

        if path == "/api/calendar/work/file":
            data = web_v2._body(h)
            work_id = data.get("id")
            if not str(work_id).isdigit():
                h.fail("参数不正确")
                return True
            ids = data.get("drive_ids")
            if ids is None:
                ids = [data.get("drive_id")]
            if isinstance(ids, (str, int)):
                ids = [ids]
            added = workcal.attach_files(db, account, int(work_id), ids)
            h.json({"ok": True, "added": added})
            return True

        if path == "/api/calendar/work/unfile":
            data = web_v2._body(h)
            work_id, link_id = data.get("id"), data.get("link")
            if not str(work_id).isdigit() or not str(link_id).isdigit():
                h.fail("参数不正确")
                return True
            workcal.detach_file(db, account, int(work_id), int(link_id))
            h.json({"ok": True})
            return True

        if path == "/api/calendar/notice":
            data = web_v2._body(h)
            school_year, season = _term_from(data)
            term_id = workcal.ensure_term(db, account, school_year, season)
            notice_id = workcal.create_notice(db, account, term_id,
                                              data.get("body", ""),
                                              data.get("depts") or data.get("dept") or "")
            h.json({"ok": True, "id": notice_id})
            return True

        if path == "/api/calendar/notice/delete":
            data = web_v2._body(h)
            notice_id = data.get("id")
            if not str(notice_id).isdigit():
                h.fail("通知不存在")
                return True
            workcal.delete_notice(db, account, int(notice_id))
            h.json({"ok": True})
            return True
    except ValidationError as exc:
        h.fail(str(exc))
        return True
    except Exception as exc:  # noqa: BLE001
        traceback.print_exc()
        print("CALENDAR FAIL", repr(exc), flush=True)
        h.fail(f"操作失败：{type(exc).__name__}: {exc}", 500)
        return True

    h.fail("接口不存在", 404)
    return True


# ---------------------------------------------------------------- 模板

_CAL_PAGE = """
<div class="cal-head">
  <div class="crumbs">
    <a class="crumb-root" href="/drive">部门云盘</a>
    <span class="crumb-sep">/</span>
    <a class="crumb-item" href="/drive/__DEPT_CODE__">__DEPT_SHORT__</a>
    <span class="crumb-sep">/</span>
    <span class="crumb-item current">工作日历</span>
  </div>
  <div class="cal-actions">
    <select id="termSelect" onchange="switchTerm(this.value)">__TERM_OPTS__</select>
    <button type="button" class="btnlink small light" style="__NOTICE_DISPLAY__"
      onclick="openNotice()">发布通知</button>
    <button type="button" class="btnlink small light" style="__SET_TERM_DISPLAY__"
      onclick="openTerm()">设置开学日</button>
    <button type="button" class="btnlink small" style="__CREATE_DISPLAY__"
      onclick="openWorkForm(null, null)">新建工作</button>
  </div>
</div>

<div class="cal">
  <aside class="cal-side">
    <div class="dept-card">
      <div class="side-cap">部门</div>
      __DEPT_LINKS__
    </div>
    <a class="cal-btn" href="/drive/__DEPT_CODE__/calendar">📅 工作日历</a>
    <div class="cal-term-note">当前学期：__TERM_SHORT__</div>
  </aside>

  <section class="cal-main">
    __NOTICE_BAR__
    <div class="gwrap">
      <div class="gtable">
        <div class="wrow ghead">
          <div class="wname">工作</div>
          <div class="wtrack whead">__WEEK_HEAD__</div>
        </div>
        __ROWS__
      </div>
    </div>
    <div class="cal-foot">
      <span class="legend"><i class="lg daily"></i>日常工作</span>
      <span class="legend"><i class="lg event"></i>综合活动</span>
      <span class="legend"><i class="lg admin"></i>仅管理员可见</span>
      <span class="legend"><i class="lg child"></i>子工作</span>
      <span class="hint" style="margin:0">点工作条查看详情、子工作与文件；同一季节的学期（每年春季 / 每年秋季）共用同一套工作数据</span>
    </div>
  </section>
</div>

<div id="workModal" class="dmodal" style="display:none">
  <div class="wcard" id="wCard">
    <div class="wdlg-head">
      <b id="wTitle">工作</b>
      <span style="display:flex;gap:8px">
        <button type="button" class="btnlink small light" id="wEdit"
          onclick="editCurrent()">编辑</button>
        <button type="button" class="btnlink small reject" id="wDelete"
          onclick="deleteCurrent()">删除</button>
        <button type="button" class="btnlink small" onclick="closeWork()">关闭</button>
      </span>
    </div>
    <div class="wmain">
      <div class="wbody" id="wBody"></div>
      <aside class="wside" id="wSide" style="display:none">
        <div class="ws-head">
          <b>子工作详情</b>
          <button type="button" class="ws-close" onclick="closeSide()" title="关闭">×</button>
        </div>
        <div class="ws-body" id="wSideBody"></div>
      </aside>
    </div>
  </div>
</div>

<div id="formModal" class="dmodal" style="display:none">
  <div class="dmodal-card wide">
    <h2 style="margin:0 0 4px" id="fTitle">新建工作</h2>
    <div class="hint" style="margin:0 0 6px" id="fParentHint"></div>
    <div id="fError" class="dm-error" style="display:none"></div>
    <div class="fgrid">
      <label>类型</label>
      <div class="fseg">
        <label><input type="radio" name="fKind" value="daily" checked onchange="kindChanged()">日常工作</label>
        <label><input type="radio" name="fKind" value="event" onchange="kindChanged()">综合活动</label>
      </div>
      <label>工作名称</label>
      <input id="fName" maxlength="60" placeholder="例如：迎新晚会筹备">
      <label>主办部门</label>
      <select id="fHost" onchange="hostChanged()"></select>
      <label>参与部门</label>
      <div id="fParts" class="fchips"></div>
      <label>默认工作对象</label>
      <input id="fOwner" maxlength="40" placeholder="例如：综合 / 张三">
      <label>可见范围</label>
      <select id="fVis">
        <option value="all">全体可见</option>
        <option value="admin">仅管理员可见（部门负责人及以上）</option>
      </select>
      <label>工作周</label>
      <div id="fWeeksBox" class="fweeks-box"></div>
      <div id="fRangeBox" class="fweeks" style="display:none">
        <select id="fStart"></select><span>至</span><select id="fEnd"></select>
      </div>
      <label>说明</label>
      <textarea id="fNote" maxlength="300" placeholder="可选，简单描述这项工作的内容"></textarea>
      <label>工作文件</label>
      <div class="ffiles">
        <div id="fFiles" class="fchips"></div>
        <button type="button" class="btnlink small light" onclick="openPicker()">从部门云盘选择（可多选）</button>
        <div class="hint" style="margin:6px 0 0">需先在部门云盘上传文件，再在这里引用。</div>
      </div>
    </div>
    <div class="dmodal-ops">
      <button type="button" class="btnlink small light" onclick="closeForm()">取消</button>
      <button type="button" class="btnlink small" onclick="saveWork()">保存</button>
    </div>
  </div>
</div>

<div id="termModal" class="dmodal" style="display:none">
  <div class="dmodal-card">
    <h2 style="margin:0 0 6px">设置开学日</h2>
    <div class="hint" style="margin:0 0 14px">开学日 = 第 1 教学周第一天的周一，必须选周一。
      预备周（预备周 1、2）排在它前面，日期自动反推。设置后所有工作日历都会同步。</div>
    <div id="tError" class="dm-error" style="display:none"></div>
    <input id="tDate" type="date">
    <div class="dmodal-ops">
      <button type="button" class="btnlink small light" onclick="closeTerm()">取消</button>
      <button type="button" class="btnlink small" onclick="saveTerm()">保存</button>
    </div>
  </div>
</div>

<div id="noticeModal" class="dmodal" style="display:none">
  <div class="dmodal-card">
    <h2 style="margin:0 0 6px">发布通知</h2>
    <div class="hint" style="margin:0 0 12px">通知会以红字显示在各部门工作日历的顶部，
      可按部门定向投送，用于催办工作。</div>
    <div id="nError" class="dm-error" style="display:none"></div>
    <textarea id="nBody" maxlength="200" placeholder="例如：请各部门在本周五前完成迎新晚会节目征集"></textarea>
    <div class="hint" style="margin:10px 0 6px">投送范围（可多选，不选 = 全部部门）</div>
    <div id="nDepts" class="fchips"></div>
    <div class="dmodal-ops">
      <button type="button" class="btnlink small light" onclick="closeNotice()">取消</button>
      <button type="button" class="btnlink small" onclick="saveNotice()">发布</button>
    </div>
  </div>
</div>

<div id="pickModal" class="dmodal" style="display:none">
  <div class="dmodal-card wide">
    <h2 style="margin:0 0 6px">选择云盘文件</h2>
    <div class="hint" style="margin:0 0 10px">只能选 __DEPT_SHORT__ 云盘里已上传的文件，可多选。</div>
    <input id="pickSearch" placeholder="搜索文件名或路径" oninput="renderPicker()">
    <div id="pickList" class="picklist"></div>
    <div class="dmodal-ops">
      <button type="button" class="btnlink small light" onclick="closePicker()">取消</button>
      <button type="button" class="btnlink small" onclick="confirmPick()">添加</button>
    </div>
  </div>
</div>

<style>
.drive-side,.dept-card{background:#fff;border:1px solid var(--line);border-radius:14px;
padding:12px;box-shadow:var(--shadow-1)}
.dept-card{position:sticky;top:78px}
.side-cap{font-size:11.5px;color:var(--muted-2);letter-spacing:.07em;padding:4px 8px 8px}
.dshort{display:block;font-size:13.5px;font-weight:600}
.dfull{display:block;font-size:11px;color:var(--muted);margin-top:2px;line-height:1.3}
.dmodal{position:fixed;inset:0;z-index:80;background:rgba(17,18,22,.5);
align-items:center;justify-content:center;padding:20px;backdrop-filter:blur(4px)}
.dmodal-card{background:#fff;border-radius:16px;width:min(440px,94vw);padding:22px;
box-shadow:var(--shadow-pop)}
.dmodal-card.wide{width:min(600px,94vw)}
.dmodal-card input,.dmodal-card textarea{width:100%}
.dmodal-ops{display:flex;justify-content:flex-end;gap:10px;margin-top:18px}
.dm-error{font-size:12.5px;color:var(--danger);background:var(--danger-weak);
border-radius:8px;padding:8px 10px;margin:0 0 10px}
.cal-head{display:flex;justify-content:space-between;align-items:center;gap:14px;
flex-wrap:wrap;margin:2px 0 14px}
.cal-actions{display:flex;gap:10px;align-items:center;flex-wrap:wrap}
.cal-actions select{width:auto;min-width:230px;height:36px;min-height:36px;
padding:6px 32px 6px 12px;border-radius:10px;border:1px solid var(--line);
background:#fff;font-size:13px}
.cal-actions .btnlink{min-height:36px}
.cal{display:grid;grid-template-columns:220px minmax(0,1fr);gap:18px;align-items:start}
@media(max-width:980px){.cal{grid-template-columns:1fr}.cal-side{display:none}}
.cal-side{display:flex;flex-direction:column;gap:10px}
.dept-card a{display:block;padding:9px 10px;border-radius:9px;text-decoration:none;
color:var(--text)}
.dept-card a:hover{background:#f4f5f7}
.dept-card a.on{background:var(--accent-tint);color:var(--accent-ink)}
.dept-card a.on .dfull{color:rgba(120,37,49,.75)}
.cal-btn{display:block;padding:11px 12px;border-radius:12px;background:#fff;
border:1px solid var(--line);box-shadow:var(--shadow-1);text-decoration:none;
color:var(--text);font-size:13.5px;font-weight:600;text-align:center}
.cal-btn:hover{border-color:rgba(26,26,31,.14);color:var(--accent)}
.cal-term-note{font-size:12px;color:var(--muted);text-align:center;line-height:1.5}
.cal-main{min-width:0;background:#fff;border:1px solid var(--line);border-radius:14px;
box-shadow:var(--shadow-1);padding:14px}
.gwrap{overflow-x:auto}
.gtable{min-width:calc(180px + 18 * var(--gw, 76px))}
.wrow{display:grid;grid-template-columns:180px minmax(0,1fr);align-items:stretch;
border-bottom:1px solid var(--line-2)}
.wrow:last-child{border-bottom:0}
.wrow.ghead{border-bottom:1px solid var(--line);position:sticky;top:0;background:#fff;
z-index:3}
.wname{display:flex;flex-direction:column;justify-content:center;gap:2px;
padding:8px 10px 8px 2px;cursor:pointer;min-width:0}
.wn-t{font-size:12.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;
white-space:nowrap}
.wn-d{font-size:11px;color:var(--muted);overflow:hidden;text-overflow:ellipsis;
white-space:nowrap}
.wrow.is-child .wname{padding-left:18px}
.wrow.is-child .wn-t{font-weight:500;font-size:12px}
.ghead .wname{font-size:11.5px;color:var(--muted-2);letter-spacing:.07em;cursor:default}
.wtrack{position:relative;min-height:42px;
background-image:repeating-linear-gradient(to right,
  rgba(26,26,31,.05) 0 1px, transparent 1px calc(100% / 18))}
.ghead .wtrack{min-height:44px}
.whead{display:flex;align-items:stretch;background-image:none}
.gw{flex:1 1 0;min-width:var(--gw, 76px);display:flex;flex-direction:column;
align-items:center;justify-content:center;gap:2px;font-size:10.5px;color:var(--muted);
border-left:1px solid var(--line-2);padding:6px 2px;white-space:nowrap;overflow:visible}
.gw:first-child{border-left:0}
.gw b{font-size:11px;font-weight:600;color:var(--text-2);white-space:nowrap}
.gw span{font-size:10px;white-space:nowrap}
.gw.prep{background:rgba(143,42,56,.03)}
.gw.now b{color:var(--accent)}
.gbar{position:absolute;top:5px;bottom:5px;display:flex;flex-direction:column;
justify-content:center;gap:1px;padding:3px 8px;border-radius:8px;
border:1px solid rgba(47,58,82,.10);background:#eef1f7;color:#2f3a52;
text-align:left;font:inherit;font-size:11.5px;cursor:pointer;overflow:hidden;
transition:transform .12s var(--ease),box-shadow .12s var(--ease)}
.gbar:hover{transform:translateY(-1px);box-shadow:0 4px 12px rgba(24,24,28,.12);z-index:2}
.gbar.event{background:#f6ecee;color:#7a2733;border-color:rgba(143,42,56,.14)}
.gbar.child{background:#f4f6f9;border-left:3px solid rgba(47,58,82,.25)}
.gbar.child.event{border-left-color:var(--accent)}
.gbar.admin-only{border-style:dashed}
.gb-title{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600}
.gb-meta{font-size:10.5px;opacity:.72;overflow:hidden;text-overflow:ellipsis;
white-space:nowrap}
.gempty{padding:44px 20px;text-align:center;color:var(--muted);font-size:13px}
.cal-foot{display:flex;gap:16px;flex-wrap:wrap;align-items:center;margin-top:12px;
padding-top:10px;border-top:1px solid var(--line-2);font-size:12px;color:var(--muted)}
.legend{display:inline-flex;align-items:center;gap:6px}
.lg{width:14px;height:10px;border-radius:3px;display:inline-block;background:#eef1f7;
border:1px solid rgba(47,58,82,.12)}
.lg.event{background:#f6ecee;border-color:rgba(143,42,56,.16)}
.lg.admin{border-style:dashed}
.lg.child{background:#f4f6f9;border-left:3px solid rgba(47,58,82,.25)}
.wcard{background:#fff;border-radius:16px;width:min(1180px,97vw);max-height:92vh;
display:flex;flex-direction:column;overflow:hidden;box-shadow:var(--shadow-pop)}
.wdlg-head{display:flex;justify-content:space-between;align-items:center;gap:12px;
padding:12px 16px;border-bottom:1px solid var(--line);font-size:14px}
.wmain{display:grid;grid-template-columns:minmax(0,1fr);min-height:0;flex:1 1 auto}
.wcard.with-side .wmain{grid-template-columns:minmax(0,1fr) minmax(340px,420px)}
.wbody{padding:16px;overflow:auto;font-size:13.5px;line-height:1.7;min-height:0}
.wside{border-left:1px solid var(--line);background:#fafafb;display:flex;
flex-direction:column;min-height:0}
.ws-head{display:flex;justify-content:space-between;align-items:center;gap:10px;
padding:10px 14px;border-bottom:1px solid var(--line);font-size:13px;background:#fff}
.ws-close{border:0;background:transparent;font-size:18px;line-height:1;color:var(--muted);
cursor:pointer;padding:0 4px}
.ws-close:hover{color:var(--text)}
.ws-body{padding:14px;overflow:auto;font-size:13px;line-height:1.7;min-height:0}
.ws-body .wrow2 .k{flex:0 0 72px;font-size:12px}
.ws-ops{display:flex;flex-wrap:wrap;gap:8px;margin-top:12px;padding-top:12px;
border-top:1px solid var(--line-2)}
.ws-ops .btnlink{min-height:30px;padding:5px 11px;font-size:12px}
.wn-more{display:inline-block;margin-left:6px;padding:0 5px;border-radius:6px;
background:rgba(47,58,82,.07);color:var(--muted);font-size:9.5px;font-weight:500}
.ws-body .wsub{margin-top:12px;padding-top:10px}
.ws-body .mini{margin-bottom:6px}
@media(max-width:900px){.wcard.with-side .wmain{grid-template-columns:1fr}
.wside{border-left:0;border-top:1px solid var(--line);max-height:42vh}}
.wrow2{display:flex;gap:10px;margin-bottom:8px}
.wrow2 .k{flex:0 0 84px;color:var(--muted);font-size:12.5px}
.wrow2 .v{flex:1 1 auto;min-width:0;word-break:break-word}
.wsub{margin-top:14px;padding-top:12px;border-top:1px solid var(--line-2)}
.wsub h3{font-size:13px;margin:0 0 8px;display:flex;justify-content:space-between;
align-items:center}
.mini{border:1px solid var(--line);border-radius:10px;overflow:hidden;margin-bottom:8px}
.mini .wrow{grid-template-columns:150px minmax(0,1fr)}
.mini .wtrack{min-height:34px}
.mini .gbar{top:4px;bottom:4px;font-size:11px;padding:2px 6px}
.mini .mini-head{border-bottom:1px solid var(--line);background:#fafafb}
.mini .mhead{display:flex;align-items:stretch;min-height:26px}
.mini .mh{flex:1 1 0;min-width:0;display:flex;align-items:center;justify-content:center;
font-size:10.5px;color:var(--muted);border-left:1px solid var(--line-2);
white-space:nowrap;overflow:hidden}
.mini .mh:first-child{border-left:0}
.mini .wrow{grid-template-columns:150px minmax(0,1fr)}
.wfiles a{display:inline-flex;align-items:center;gap:5px;margin:0 6px 6px 0;
padding:4px 10px;border-radius:8px;background:#f2f3f6;color:var(--text);
text-decoration:none;font-size:12px}
.wfiles a:hover{background:#e9ebef}
.wfiles button{border:0;background:transparent;color:var(--danger);cursor:pointer;
font-size:11px;padding:0 2px}
.fgrid{display:grid;grid-template-columns:96px minmax(0,1fr);gap:10px 12px;
align-items:center;margin-top:12px}
.fgrid>label{font-size:12.5px;color:var(--muted)}
.fgrid input,.fgrid select,.fgrid textarea{width:100%}
.fseg{display:flex;gap:16px;font-size:13px}
.fseg label{display:inline-flex;align-items:center;gap:6px;color:var(--text)}
.fseg input{width:auto}
.fweeks{display:flex;align-items:center;gap:8px}
.fweeks select{flex:1 1 0}
.fweeks-box{display:flex;flex-wrap:wrap;gap:6px}
.wk{min-width:30px;padding:5px 6px;border-radius:7px;border:1px solid var(--line);
background:#fff;font-size:11.5px;cursor:pointer;color:var(--text-2);line-height:1.2}
.wk:hover{border-color:rgba(26,26,31,.16)}
.wk.on{background:var(--accent-tint);border-color:rgba(143,42,56,.28);
color:var(--accent-ink);font-weight:600}
.fchips{display:flex;flex-wrap:wrap;gap:6px;margin-bottom:2px}
.fchips .chip{display:inline-flex;align-items:center;gap:6px;padding:5px 11px;
border-radius:8px;background:#fff;border:1px solid var(--line);color:var(--text);
font-size:12px;cursor:pointer}
.fchips .chip:hover{border-color:rgba(26,26,31,.16)}
.fchips .chip.on{background:var(--accent-tint);color:var(--accent-ink)}
.fchips .chip.chip-lock{cursor:default;font-weight:600;opacity:.92}
.fchips .chip button{border:0;background:transparent;color:var(--danger);cursor:pointer}
.notice-bar{display:flex;align-items:center;gap:10px;margin:0 0 10px;padding:8px 12px;
border-radius:10px;background:rgba(168,67,58,.06);border:1px solid rgba(168,67,58,.14)}
.notice-bar.empty{background:#f7f8fa;border-color:var(--line)}
.nb-label{flex:0 0 auto;font-size:11.5px;font-weight:600;color:var(--danger);
letter-spacing:.02em;padding-right:10px;border-right:1px solid rgba(168,67,58,.18)}
.notice-bar.empty .nb-label{color:var(--muted-2);border-color:var(--line)}
.nb-scroll{flex:1 1 auto;min-width:0;display:flex;gap:18px;overflow-x:auto;
scrollbar-width:thin}
.nt{display:flex;align-items:baseline;gap:8px;white-space:nowrap;font-size:12.5px}
.nt-body{color:var(--danger);font-weight:500}
.notice-bar.empty .nt-body{color:var(--muted)}
.nt-meta{font-size:11px;color:rgba(168,67,58,.65)}
.notice-bar.empty .nt-meta{display:none}
.nt-del{border:0;background:transparent;color:var(--danger);cursor:pointer;
font-size:11px;opacity:.7;padding:0 2px}
.nt-del:hover{opacity:1}
.wn-k{display:inline-block;margin-left:6px;padding:1px 6px;border-radius:999px;
background:rgba(47,58,82,.08);color:var(--muted);font-size:10px;font-weight:500;
vertical-align:1px}
.picklist{max-height:46vh;overflow:auto;margin-top:10px;border:1px solid var(--line);
border-radius:10px}
.picklist .row{display:flex;align-items:center;gap:10px;padding:8px 12px;
border-bottom:1px solid var(--line-2);font-size:13px;cursor:pointer}
.picklist .row:last-child{border-bottom:0}
.picklist .row:hover{background:#f7f8fa}
.picklist .row.sel{background:var(--accent-tint)}
.picklist .p{color:var(--muted);font-size:11.5px}
.picklist .empty{padding:24px;text-align:center;color:var(--muted);font-size:13px}
</style>

<script type="application/json" id="calData">__DATA__</script>
<script>
const CAL = JSON.parse(document.getElementById('calData').textContent);

function switchTerm(v) {
  location.href = '/drive/' + CAL.dept + '/calendar?term=' + encodeURIComponent(v);
}
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, c => (
    {'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}
function itemById(id) { return CAL.items.find(x => x.id === id); }
function weekText(i) {
  const w = CAL.weeks[i];
  return w ? w.label : '';
}
function weeksText(list) {
  if (!list || !list.length) return '—';
  const runs = [];
  list.slice().sort((a, b) => a - b).forEach(w => {
    if (runs.length && w === runs[runs.length - 1][1] + 1) runs[runs.length - 1][1] = w;
    else runs.push([w, w]);
  });
  return runs.map(([a, b]) => a === b ? weekText(a) : (weekText(a) + '–' + weekText(b))).join('、');
}
function segments(list) {
  const runs = [];
  (list || []).slice().sort((a, b) => a - b).forEach(w => {
    if (runs.length && w === runs[runs.length - 1][1] + 1) runs[runs.length - 1][1] = w;
    else runs.push([w, w]);
  });
  return runs;
}
function miniGantt(children, parentWeeks) {
  // 只显示主工作覆盖的那几周，刻度与主工作的时间范围对齐
  const span = (parentWeeks && parentWeeks.length) ? parentWeeks : [0];
  const start = Math.min(...span);
  const end = Math.max(...span);
  const total = end - start + 1;
  const head = '<div class="wrow mini-head"><div class="wname"></div>' +
    '<div class="mhead">' +
    CAL.weeks.slice(start, end + 1).map(w =>
      '<div class="mh">' + esc(w.i < 2 ? ('预' + (w.i + 1)) : String(w.i - 1)) +
      '</div>').join('') +
    '</div></div>';
  const rows = children.map(c => {
    const bars = segments(c.weeks)
      .filter(([a, b]) => b >= start && a <= end)
      .map(([a, b]) => {
        const s = Math.max(a, start);
        const e = Math.min(b, end);
        const rangeText = (s === e) ? weekText(s) : (weekText(s) + '–' + weekText(e));
        return '<button type="button" class="gbar' + (c.kind === 'event' ? ' event' : '') +
          ' child" style="left:' + ((s - start) / total * 100).toFixed(4) +
          '%;width:' + ((e - s + 1) / total * 100).toFixed(4) + '%" onclick="openSide(' +
          c.id + ');event.stopPropagation()" title="' +
          esc(c.title + '（' + rangeText + '）') +
          '"><span class="gb-title">' + esc(c.title) + '</span></button>';
      }).join('');
    return '<div class="wrow"><div class="wname" onclick="openSide(' + c.id + ')">' +
      '<span class="wn-t">' + esc(c.title) + '<span class="wn-more">详情</span></span></div>' +
      '<div class="wtrack">' + bars + '</div></div>';
  }).join('');
  return '<div class="mini">' + head + rows + '</div>';
}

// —— 详情 ——
let currentId = null;
function openWork(id) {
  const it = itemById(id);
  if (!it) return;
  currentId = id;
  document.getElementById('wTitle').textContent = it.title;
  const kindText = it.kind === 'event' ? '综合活动' : '日常工作';
  const visText = it.visibility === 'admin' ? '仅管理员可见' : '全体可见';
  const host = it.depts.find(d => d.role === 'host');
  const parts = it.depts.filter(d => d.role === 'part');
  const rows = [
    ['类型', kindText],
    ['工作周', weeksText(it.weeks)],
    ['主办部门', host ? esc(host.short) : '—'],
    ['参与部门', parts.length ? parts.map(d => esc(d.short)).join('、') : '—'],
    ['工作对象', it.owner ? esc(it.owner) : '—'],
    ['可见范围', visText],
    ['说明', it.note ? esc(it.note).replace(/\\n/g, '<br>') : '—'],
    ['创建人', esc(it.by || '—')]
  ].map(([k, v]) => '<div class="wrow2"><div class="k">' + k + '</div><div class="v">' +
    v + '</div></div>').join('');

  const files = it.files.length ? it.files.map(f =>
    '<a href="/drive/file/' + f.id + '?download=1" download>' + esc(f.name) +
    (it.editable ? ' <button type="button" onclick="unfile(' + it.id + ',' + f.link +
      ',event)" title="移除">×</button>' : '') + '</a>').join('')
    : '<span class="hint">还没有关联文件</span>';

  const kids = (it.children || []).map(itemById).filter(Boolean);
  const kidBlock = kids.length
    ? miniGantt(kids, it.weeks)
    : '<div class="hint">还没有子工作</div>';

  document.getElementById('wBody').innerHTML = rows +
    '<div class="wsub"><h3>工作文件</h3><div class="wfiles">' + files + '</div>' +
    (it.editable ? '<button type="button" class="btnlink small light" onclick="openPicker(&quot;parent&quot;)">关联云盘文件</button>' : '') +
    '</div>' +
    '<div class="wsub"><h3><span>子工作</span>' +
    (it.editable && !it.parent && CAL.canCreate
      ? '<button type="button" class="btnlink small light" onclick="openWorkForm(' + it.id + ', null)">新建子工作</button>'
      : '') + '</h3>' + kidBlock + '</div>';

  document.getElementById('wEdit').style.display = it.editable ? '' : 'none';
  document.getElementById('wDelete').style.display =
    (it.editable && CAL.canDelete) ? '' : 'none';
  document.getElementById('workModal').style.display = 'flex';
  document.body.classList.add('modal-open');
  closeSide();          // 每次打开主详情时清空右侧面板
}

// —— 右侧子工作详情面板 ——
let sideId = null;
function closeSide() {
  sideId = null;
  document.getElementById('wSide').style.display = 'none';
  document.getElementById('wCard').classList.remove('with-side');
  document.getElementById('wSideBody').innerHTML = '';
}
function openSide(id) {
  const c = itemById(id);
  if (!c) return;
  sideId = id;
  document.getElementById('wSide').style.display = 'flex';
  document.getElementById('wCard').classList.add('with-side');
  renderSide();
}
function renderSide() {
  const c = sideId ? itemById(sideId) : null;
  if (!c) { closeSide(); return; }
  const kindText = c.kind === 'event' ? '综合活动' : '日常工作';
  const visText = c.visibility === 'admin' ? '仅管理员可见' : '全体可见';
  const host = c.depts.find(d => d.role === 'host');
  const parts = c.depts.filter(d => d.role === 'part');
  const rows = [
    ['类型', kindText],
    ['工作周', weeksText(c.weeks)],
    ['主办部门', host ? esc(host.short) : '—'],
    ['参与部门', parts.length ? parts.map(d => esc(d.short)).join('、') : '—'],
    ['工作对象', c.owner ? esc(c.owner) : '—'],
    ['可见范围', visText],
    ['说明', c.note ? esc(c.note).replace(/\\n/g, '<br>') : '—'],
    ['创建人', esc(c.by || '—')]
  ].map(([k, v]) => '<div class="wrow2"><div class="k">' + k + '</div><div class="v">' +
    v + '</div></div>').join('');
  const files = c.files.length ? c.files.map(f =>
    '<a href="/drive/file/' + f.id + '?download=1" download>' + esc(f.name) +
    (c.editable ? ' <button type="button" onclick="unfile(' + c.id + ',' + f.link +
      ',event)" title="移除">×</button>' : '') + '</a>').join('')
    : '<span class="hint">还没有关联文件</span>';
  const ops = c.editable
    ? '<div class="ws-ops">' +
      '<button type="button" class="btnlink small light" onclick="openWorkForm(null, ' + c.id + ')">编辑</button>' +
      '<button type="button" class="btnlink small light" onclick="openPicker(&quot;side&quot;)">关联云盘文件</button>' +
      (CAL.canDelete
        ? '<button type="button" class="btnlink small reject" onclick="deleteSide()">删除</button>'
        : '') +
      '</div>'
    : '<div class="hint">你没有编辑这项子工作的权限</div>';
  document.getElementById('wSideBody').innerHTML = rows +
    '<div class="wsub"><h3>工作文件</h3><div class="wfiles">' + files + '</div></div>' + ops;
}
function deleteSide() {
  const c = sideId ? itemById(sideId) : null;
  if (!c) return;
  askConfirm('确定删除「' + c.title + '」？', () => {
    fetch('/api/calendar/work/delete', {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id: c.id})})
      .then(async r => {
        const j = await r.json().catch(() => ({ok: false, error: '删除失败'}));
        if (!r.ok || j.ok === false) { alert(j.error || '删除失败'); return; }
        location.reload();
      });
  });
}
function closeWork() {
  document.getElementById('workModal').style.display = 'none';
  document.body.classList.remove('modal-open');
}

// —— 新建 / 编辑表单 ——
let formParent = null, formEditing = null, formFiles = [], formWeeks = [],
    formParts = [];
function kindOf() {
  return (document.querySelector('input[name=fKind]:checked') || {}).value || 'daily';
}
function fillWeekSelects() {
  const opts = CAL.weeks.map(w => '<option value="' + w.i + '">' + esc(w.label) +
    '</option>').join('');
  document.getElementById('fStart').innerHTML = opts;
  document.getElementById('fEnd').innerHTML = opts;
}
function weekChipText(w) {
  // 预备周显示「预备周1/2」，教学周只显示数字，节省按钮宽度
  return w.i < 2 ? ('预备周' + (w.i + 1)) : String(w.i - 1);
}
function renderWeekChips() {
  document.getElementById('fWeeksBox').innerHTML = CAL.weeks.map(w =>
    '<button type="button" class="wk' + (formWeeks.indexOf(w.i) >= 0 ? ' on' : '') +
    '" title="' + esc(w.label + (w.range ? '（' + w.range + '）' : '')) +
    '" onclick="toggleWeek(' + w.i + ')">' + esc(weekChipText(w)) + '</button>').join('');
}
function toggleWeek(i) {
  const at = formWeeks.indexOf(i);
  if (at >= 0) formWeeks.splice(at, 1); else formWeeks.push(i);
  renderWeekChips();
}
function renderParts() {
  const host = document.getElementById('fHost').value;
  // 主办部门始终包含在参与部门里，且不可取消
  if (formParts.indexOf(host) < 0) formParts.push(host);
  document.getElementById('fParts').innerHTML = CAL.deptOptions
    .map(d => {
      const on = formParts.indexOf(d.code) >= 0;
      const isHost = d.code === host;
      return '<button type="button" class="chip' + (on ? ' on' : '') +
        (isHost ? ' chip-lock' : '') + '"' +
        (isHost ? ' title="主办部门（必选）"'
                : ' onclick="togglePart(\\'' + d.code + '\\')"') +
        '>' + esc(d.short) + '</button>';
    }).join('');
}
function togglePart(code) {
  const host = document.getElementById('fHost').value;
  if (code === host) return;                    // 主办部门不可取消
  const at = formParts.indexOf(code);
  if (at >= 0) formParts.splice(at, 1); else formParts.push(code);
  renderParts();
}

function hostChanged() { renderParts(); }
function kindChanged() {
  const isEvent = kindOf() === 'event';
  document.getElementById('fWeeksBox').style.display = isEvent ? 'none' : 'flex';
  document.getElementById('fRangeBox').style.display = isEvent ? 'flex' : 'none';
}
function openWorkForm(parentId, editId) {
  formParent = parentId || null;
  formEditing = editId || null;
  const err = document.getElementById('fError');
  err.style.display = 'none';
  document.getElementById('fTitle').textContent =
    formEditing ? '编辑工作' : (formParent ? '新建子工作' : '新建工作');
  const p = formParent ? itemById(formParent) : null;
  document.getElementById('fParentHint').textContent = p ? ('属于：' + p.title) : '';
  const it = formEditing ? itemById(formEditing) : null;
  document.getElementById('fName').value = it ? it.title : '';
  document.getElementById('fOwner').value = it ? (it.owner || '') : '';
  document.getElementById('fNote').value = it ? (it.note || '') : '';
  document.getElementById('fVis').value = it ? it.visibility : 'all';
  document.querySelectorAll('input[name=fKind]').forEach(r => {
    r.checked = (it ? it.kind : 'daily') === r.value;
  });
  // 主办/参与部门
  const hostSel = document.getElementById('fHost');
  hostSel.innerHTML = CAL.deptOptions.map(d => '<option value="' + d.code + '">' +
    esc(d.short) + '（' + esc(d.full) + '）</option>').join('');
  const hostCode = it ? it.host : (p ? p.host : CAL.dept);
  hostSel.value = hostCode;
  hostSel.disabled = !!p || !!formEditing;      // 子工作沿用主工作部门
  formParts = it ? it.depts.map(d => d.code)
                 : (p ? p.depts.map(d => d.code) : [hostCode]);
  if (formParts.indexOf(hostCode) < 0) formParts.push(hostCode);
  renderParts();
  const lockCls = (p || formEditing) ? '.55' : '1';
  hostSel.style.opacity = lockCls;
  document.getElementById('fParts').style.opacity = lockCls;

  fillWeekSelects();
  formWeeks = it ? it.weeks.slice() : (p ? p.weeks.slice() : [0]);
  renderWeekChips();
  const start = it ? Math.min(...it.weeks) : (p ? Math.min(...p.weeks) : 0);
  const end = it ? Math.max(...it.weeks) : (p ? Math.max(...p.weeks) : 0);
  document.getElementById('fStart').value = String(start);
  document.getElementById('fEnd').value = String(end);
  kindChanged();

  formFiles = it ? it.files.slice() : [];
  renderFormFiles();
  closeWork();
  document.getElementById('formModal').style.display = 'flex';
  document.body.classList.add('modal-open');
  setTimeout(() => document.getElementById('fName').focus(), 40);
}
function closeForm() {
  document.getElementById('formModal').style.display = 'none';
  document.body.classList.remove('modal-open');
}
function renderFormFiles() {
  document.getElementById('fFiles').innerHTML = formFiles.map((f, i) =>
    '<span class="chip">' + esc(f.name) +
    ' <button type="button" onclick="removeFormFile(' + i + ')">×</button></span>').join('');
}
function removeFormFile(i) { formFiles.splice(i, 1); renderFormFiles(); }
function saveWork() {
  const err = document.getElementById('fError');
  const bad = (m) => { err.textContent = m; err.style.display = 'block'; };
  const title = (document.getElementById('fName').value || '').trim();
  if (!title) { bad('请填写工作名称'); return; }
  const kind = kindOf();
  let weeks = [];
  if (kind === 'event') {
    const start = Number(document.getElementById('fStart').value);
    const end = Number(document.getElementById('fEnd').value);
    if (end < start) { bad('结束周不能早于开始周'); return; }
    for (let i = start; i <= end; i++) weeks.push(i);
  } else {
    weeks = formWeeks.slice().sort((a, b) => a - b);
    if (!weeks.length) { bad('请选择工作周（至少一周）'); return; }
  }
  const payload = {
    term: CAL.term, title, kind, weeks,
    owner: document.getElementById('fOwner').value || '',
    visibility: document.getElementById('fVis').value,
    note: document.getElementById('fNote').value || ''
  };
  if (!formEditing && !formParent) {
    payload.host_dept = document.getElementById('fHost').value;
    payload.participants = formParts.filter(c => c !== payload.host_dept);
  }
  if (formEditing) { payload.id = formEditing; }
  if (formParent) { payload.parent = formParent; }
  const url = formEditing ? '/api/calendar/work/update' : '/api/calendar/work';
  fetch(url, {method: 'POST', headers: {'Content-Type': 'application/json'},
              body: JSON.stringify(payload)})
    .then(async r => {
      const j = await r.json().catch(() => ({ok: false, error: '保存失败'}));
      if (!r.ok || j.ok === false) { bad(j.error || '保存失败'); return; }
      const id = formEditing || j.id;
      const have = (itemById(id) ? itemById(id).files.map(f => f.id) : []);
      const want = formFiles.map(f => f.id).filter(fid => have.indexOf(fid) < 0);
      if (want.length) {
        await fetch('/api/calendar/work/file', {method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({id, drive_ids: want})});
      }
      location.reload();
    });
}
function editCurrent() { if (currentId) openWorkForm(null, currentId); }
function deleteCurrent() {
  if (!currentId) return;
  closeSide();
  const it = itemById(currentId);
  askConfirm('确定删除「' + it.title + '」？子工作和文件关联会一起删除。', () => {
    fetch('/api/calendar/work/delete', {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id: currentId})})
      .then(async r => {
        const j = await r.json().catch(() => ({ok: false, error: '删除失败'}));
        if (!r.ok || j.ok === false) { alert(j.error || '删除失败'); return; }
        location.reload();
      });
  });
}
function unfile(workId, linkId, ev) {
  if (ev) { ev.preventDefault(); ev.stopPropagation(); }
  fetch('/api/calendar/work/unfile', {method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({id: workId, link: linkId})})
    .then(async r => {
      const j = await r.json().catch(() => ({ok: false}));
      if (!r.ok || j.ok === false) { alert(j.error || '移除失败'); return; }
      const it = itemById(workId);
      if (it) it.files = it.files.filter(f => f.link !== linkId);
      if (sideId === workId) renderSide();
      else location.reload();
    });
}

// —— 文件选择（多选） ——
let pickFiles = [], pickChosen = {}, pickTarget = 'parent';
function openPicker(target) {
  pickTarget = target === 'side' ? 'side' : 'parent';
  pickChosen = {};
  document.getElementById('pickSearch').value = '';
  document.getElementById('pickList').innerHTML = '<div class="empty">加载中…</div>';
  document.getElementById('pickModal').style.display = 'flex';
  document.body.classList.add('modal-open');
  fetch('/api/calendar/files?dept=' + encodeURIComponent(CAL.dept))
    .then(r => r.json())
    .then(j => { pickFiles = (j && j.files) || []; renderPicker(); })
    .catch(() => { document.getElementById('pickList').innerHTML =
      '<div class="empty">读取失败</div>'; });
}
function closePicker() {
  document.getElementById('pickModal').style.display = 'none';
  document.body.classList.remove('modal-open');
}
function renderPicker() {
  const kw = (document.getElementById('pickSearch').value || '').trim().toLowerCase();
  const list = pickFiles.filter(f => !kw || (f.path + f.name).toLowerCase().includes(kw));
  const box = document.getElementById('pickList');
  if (!list.length) {
    box.innerHTML = '<div class="empty">没有匹配的文件，请先在部门云盘上传。</div>';
    return;
  }
  box.innerHTML = list.slice(0, 200).map(f =>
    '<div class="row' + (pickChosen[f.id] ? ' sel' : '') + '" onclick="togglePick(' + f.id + ')">' +
    '<span>' + esc(f.name) + '</span>' +
    (f.path ? '<span class="p">' + esc(f.path) + '</span>' : '') + '</div>').join('');
}
function togglePick(id) {
  if (pickChosen[id]) delete pickChosen[id]; else pickChosen[id] = true;
  renderPicker();
}
function confirmPick() {
  const ids = Object.keys(pickChosen).map(Number);
  if (!ids.length) { closePicker(); return; }
  if (pickTarget === 'side') {
    // 子工作详情面板：直接写库，然后刷新面板
    const target = sideId;
    fetch('/api/calendar/work/file', {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id: target, drive_ids: ids})})
      .then(async r => {
        const j = await r.json().catch(() => ({ok: false, error: '关联失败'}));
        if (!r.ok || j.ok === false) { alert(j.error || '关联失败'); return; }
        const it = itemById(target);
        if (it) {
          ids.forEach(fid => {
            const f = pickFiles.find(x => x.id === fid);
            if (f && !it.files.some(x => x.id === fid)) {
              it.files.push({link: -Date.now(), id: f.id, name: f.name});
            }
          });
        }
        renderSide();
        closePicker();
      });
    return;
  }
  ids.forEach(id => {
    const f = pickFiles.find(x => String(x.id) === String(id));
    if (f && !formFiles.some(x => x.id === f.id)) formFiles.push({id: f.id, name: f.name});
  });
  renderFormFiles();
  closePicker();
}

// —— 学期设置 ——
function openTerm() {
  document.getElementById('tError').style.display = 'none';
  document.getElementById('tDate').value = '';
  document.getElementById('termModal').style.display = 'flex';
  document.body.classList.add('modal-open');
}
function closeTerm() {
  document.getElementById('termModal').style.display = 'none';
  document.body.classList.remove('modal-open');
}
function saveTerm() {
  const err = document.getElementById('tError');
  const bad = (m) => { err.textContent = m; err.style.display = 'block'; };
  const d = document.getElementById('tDate').value;
  if (!d) { bad('请选择开学日'); return; }
  const dt = new Date(d + 'T00:00:00');
  if (dt.getDay() !== 1) { bad('开学日必须选周一'); return; }
  fetch('/api/calendar/term', {method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({term: CAL.term, start_date: d})})
    .then(async r => {
      const j = await r.json().catch(() => ({ok: false, error: '保存失败'}));
      if (!r.ok || j.ok === false) { bad(j.error || '保存失败'); return; }
      location.reload();
    });
}

// —— 通知 ——
let noticeDepts = [];
function renderNoticeDepts() {
  document.getElementById('nDepts').innerHTML = CAL.deptOptions.map(d =>
    '<button type="button" class="chip' + (noticeDepts.indexOf(d.code) >= 0 ? ' on' : '') +
    '" onclick="toggleNoticeDept(&quot;' + d.code + '&quot;)">' +
    esc(d.short) + '</button>').join('');
}
function toggleNoticeDept(code) {
  const at = noticeDepts.indexOf(code);
  if (at >= 0) noticeDepts.splice(at, 1); else noticeDepts.push(code);
  renderNoticeDepts();
}
function openNotice() {
  document.getElementById('noticeModal').style.display = 'flex';
  document.body.classList.add('modal-open');
  document.getElementById('nBody').value = '';
  document.getElementById('nError').style.display = 'none';
  noticeDepts = [];
  renderNoticeDepts();
}
function closeNotice() {
  document.getElementById('noticeModal').style.display = 'none';
  document.body.classList.remove('modal-open');
}
function saveNotice() {
  const err = document.getElementById('nError');
  const bad = (m) => { err.textContent = m; err.style.display = 'block'; };
  const body = (document.getElementById('nBody').value || '').trim();
  if (!body) { bad('请填写通知内容'); return; }
  fetch('/api/calendar/notice', {method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({term: CAL.term, body, depts: noticeDepts})})
    .then(async r => {
      const j = await r.json().catch(() => ({ok: false, error: '发布失败'}));
      if (!r.ok || j.ok === false) { bad(j.error || '发布失败'); return; }
      location.reload();
    });
}
function delNotice(id) {
  askConfirm('确定删除这条通知？', () => {
    fetch('/api/calendar/notice/delete', {method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({id})})
      .then(async r => {
        const j = await r.json().catch(() => ({ok: false}));
        if (!r.ok || j.ok === false) { alert(j.error || '删除失败'); return; }
        location.reload();
      });
  });
}

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') {
    if (sideId) { closeSide(); return; }
    closeWork(); closeForm(); closeTerm(); closePicker(); closeNotice();
  }
});
</script>
"""
