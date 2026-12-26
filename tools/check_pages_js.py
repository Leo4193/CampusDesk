"""把整站页面里的内联 <script> 抽出来交给 node --check，防止模板手抖。

背景（2026-11-09 线上 bug）：游客「开具志愿服务证明」页的脚本写在**非 f-string**
的字符串里，却按 f-string 的习惯写了 `{{ }}`；双花括号被原样输出到页面，
浏览器报 SyntaxError，于是「发送验证码」点了没反应。

用法：
    python tools/check_pages_js.py                # 自动找 node
    python tools/check_pages_js.py <node路径>
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from http.client import HTTPConnection
from pathlib import Path
from urllib.parse import urlencode

ROOT = Path(__file__).resolve().parent.parent
PORT = 18107
KEY_HEX = "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff"
sys.path.insert(0, str(ROOT))


def node_exe() -> str:
    cand = sys.argv[1] if len(sys.argv) > 1 else shutil.which("node")
    if cand:
        return cand
    raise SystemExit("找不到 node，可在命令行传入路径")


def req(method, path, payload=None, form=None, cookies=None):
    conn = HTTPConnection("127.0.0.1", PORT, timeout=20)
    headers = {}
    body = None
    if form is not None:
        body = urlencode(form).encode()
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    elif payload is not None:
        body = json.dumps(payload).encode()
        headers["Content-Type"] = "application/json"
    if cookies:
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in cookies.items())
    conn.request(method, path, body=body, headers=headers)
    resp = conn.getresponse()
    raw = resp.read()
    jar = {}
    for k, v in resp.getheaders():
        if k.lower() == "set-cookie":
            pair = v.split(";")[0]
            name, val = pair.split("=", 1)
            jar[name] = val
    conn.close()
    return resp.status, raw, jar, resp.getheader("Location")


def seed(data: Path) -> int:
    """造演示数据，返回例会纪要工作的 id。"""
    from tools.seed_demo import seed as demo_seed

    demo_seed(data)
    from app.db import DB

    db = DB(data / "app.db")
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO application(voucher, voucher_seq, name, student_id, college,"
            " reason, status, submitted_at)"
            " VALUES('CDSKJSCK001',1,'张三','9000001','电子与信息工程学院','事假',"
            "'submitted','2026-11-09 09:00:00')")
        app_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO item(application_id, seq, course_date, period_start,"
            " period_end, course_code, course_name, teacher, slip_no)"
            " VALUES(?,1,'2026-11-10',1,2,'102001','高等数学','王老师','20261110001')",
            (app_id,))
        conn.execute(
            "INSERT INTO certificate(kind, voucher, applicant_id, student_id, name,"
            " email, payload, status, submitted_at)"
            " VALUES('volunteer','CDSKJSCK002',1,'9000001','张三',"
            "'9000001@example.edu.cn',?, 'submitted','2026-11-09 09:30:00')",
            (json.dumps({"name": "张三", "student_id": "9000001",
                         "service_date": "2026-11-01", "project_id": 1,
                         "activity_name": "迎新志愿", "name_en": "Zhang San"},
                        ensure_ascii=False),))
        # 一期部门例会纪要工作 + 综合已提交
        cur = conn.execute(
            "INSERT INTO minutes_task(title, week_no, note, due_at, published_by,"
            " published_at) VALUES('2026 年 11 月第一次部门例会纪要', 8,"
            "'招新复盘与期末总结','2026-11-20',"
            "'9000019@example.edu.cn','2026-11-09 10:00:00')")
        task_id = int(cur.lastrowid)
        conn.execute(
            "INSERT INTO minutes(task_id, dept_code, dept_full, content_html, plain_len,"
            " author_email, author_name, submitted_at, updated_at)"
            " VALUES(?, 'office', '综合事务部',"
            " '<h2>会议信息</h2><p>时间：11 月 18 日</p><ul><li>招新复盘</li></ul>', 20,"
            " '9000002@example.edu.cn', '李负责人',"
            " '2026-11-09 10:30:00', '2026-11-09 10:30:00')", (task_id,))
    return task_id


def scripts_of(html: str) -> list[str]:
    """只取可执行脚本；`type="application/json"` 的数据块跳过。"""
    return re.findall(r"<script>(.*?)</script>", html, re.S)


def main() -> int:
    node = node_exe()
    data = Path(tempfile.mkdtemp(prefix="campusdesk-pages-"))
    task_id = seed(data)

    env = dict(os.environ)
    env.update({"DATA_DIR": str(data), "PORT": str(PORT), "MAIL_MODE": "dev",
                "APP_KEY": KEY_HEX, "PYTHONPATH": str(ROOT),
                "PYTHONIOENCODING": "utf-8"})
    proc = subprocess.Popen([sys.executable, "-m", "app.server"], cwd=str(ROOT),
                            env=env, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)
    tmp = Path(tempfile.mkdtemp(prefix="campusdesk-js-"))
    failures = 0
    try:
        for _ in range(80):
            try:
                if req("GET", "/health")[0] == 200:
                    break
            except OSError:
                time.sleep(0.2)

        chair = req("POST", "/api/login",
                    form={"email": "9000019@example.edu.cn",
                          "password": "ChairPass123!"})[2]
        member = req("POST", "/api/login",
                     form={"email": "9000001@example.edu.cn",
                           "password": "MemberPass123!"})[2]
        head = req("POST", "/api/login",
                   form={"email": "9000002@example.edu.cn",
                         "password": "HeadPass1234!"})[2]
        chair = {"acc": chair["acc"]}
        member = {"acc": member["acc"]}
        head = {"acc": head["acc"]}

        # 游客邮箱验证 → vs 会话（志愿证明填报页需要）
        req("POST", "/api/code", payload={"email": "9000005@example.edu.cn"})
        log = data / "dev_mail.log"
        for _ in range(40):
            if log.exists() and log.read_text(encoding="utf-8").strip():
                break
            time.sleep(0.1)
        code = log.read_text(encoding="utf-8").strip().splitlines()[-1].split("\t")[2]
        guest = req("POST", "/api/verify",
                    payload={"email": "9000005@example.edu.cn", "code": code})[2]
        guest = {"vs": guest["vs"]}

        from app.db import DB as _DB

        with _DB(data / "app.db").connect() as _conn:
            activity_code = _conn.execute(
                "SELECT code FROM activity ORDER BY id LIMIT 1").fetchone()["code"]

        pages = [
            ("/", None),
            ("/apply", None),
            ("/apply", member),
            ("/query", None),
            ("/login", None),
            ("/cert/volunteer/apply", None),
            ("/cert/volunteer/apply", member),
            ("/cert/volunteer/form", guest),
            ("/cert/work/apply", member),
            ("/cert/result?voucher=CDSKJSCK002", None),
            ("/home", chair),
            ("/my", member),
            ("/profile", chair),
            ("/profile", member),
            ("/review/certs", chair),
            ("/review/certs?type=volunteer", chair),
            ("/review/certs?type=work", chair),
            ("/review/certs?type=leave&status=done", chair),
            ("/review/certs?type=leave&status=voided", chair),
            ("/review/projects", chair),
            ("/review/minutes", chair),
            (f"/review/minutes/{task_id}", chair),
            (f"/review/minutes/{task_id}/dept/office", chair),
            ("/minutes", head),
            (f"/minutes/{task_id}", head),
            ("/volunteer-stats", chair),
            ("/census", member),
            ("/census/admin", chair),
            ("/census/people", chair),
            ("/expenses", member),
            (f"/expenses/{activity_code}", chair),
            ("/drive", member),
            ("/drive", chair),
            ("/drive/office", member),
            ("/drive/office", chair),
            ("/drive/office/calendar", member),
            ("/drive/office/calendar", chair),
        ]
        for path, cookies in pages:
            status, raw, _jar, loc = req("GET", path, cookies=cookies)
            label = f"{path:44s} {'(登录)' if cookies else '(游客)'}"
            if status != 200:
                print(f"{label} {status} -> {loc}")
                failures += 1
                continue
            html = raw.decode("utf-8", "ignore")
            bad = []
            for i, js in enumerate(scripts_of(html)):
                f = tmp / f"p{abs(hash(path + str(i)))}.js"
                f.write_text(js, encoding="utf-8")
                r = subprocess.run([node, "--check", str(f)],
                                   capture_output=True, text=True)
                if r.returncode:
                    bad.append(i)
                    print(f"{label} script{i} FAIL")
                    print((r.stdout + r.stderr)[:1200])
            print(f"{label} 200 scripts={len(scripts_of(html))}"
                  f"{' FAIL' if bad else ' ok'}")
            failures += len(bad)
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            proc.kill()
    print("全部通过" if not failures else f"失败 {failures} 项")
    return 0 if not failures else 1


if __name__ == "__main__":
    raise SystemExit(main())
