"""SQLite 表结构与基础访问层。"""

from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
PRAGMA journal_mode=WAL;
PRAGMA foreign_keys=ON;

CREATE TABLE IF NOT EXISTS counter (
  name  TEXT PRIMARY KEY,
  value INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);

CREATE TABLE IF NOT EXISTS application (
  id           INTEGER PRIMARY KEY,
  voucher      TEXT UNIQUE NOT NULL,
  voucher_seq  INTEGER NOT NULL,
  name         TEXT NOT NULL,
  student_id   TEXT NOT NULL,
  college      TEXT NOT NULL,
  reason       TEXT NOT NULL,
  email_hmac   TEXT,
  email_enc    TEXT,
  notified_at  TEXT,
  is_retro     INTEGER NOT NULL DEFAULT 0,
  status       TEXT NOT NULL DEFAULT 'submitted',
  ip           TEXT,
  ua           TEXT,
  submitted_at TEXT NOT NULL,
  voided_at    TEXT,
  void_reason  TEXT
);

CREATE TABLE IF NOT EXISTS item (
  id             INTEGER PRIMARY KEY,
  application_id INTEGER NOT NULL REFERENCES application(id),
  seq            INTEGER NOT NULL,
  course_date    TEXT NOT NULL,
  period_start   INTEGER NOT NULL,
  period_end     INTEGER NOT NULL,
  course_code    TEXT NOT NULL,
  course_name    TEXT NOT NULL,
  teacher        TEXT NOT NULL,
  slip_no        TEXT UNIQUE NOT NULL,
  status         TEXT NOT NULL DEFAULT 'pending',
  reject_reason  TEXT,
  approved_by    TEXT,
  approved_at    TEXT,
  is_retro       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS document (
  id          INTEGER PRIMARY KEY,
  application_id INTEGER NOT NULL REFERENCES application(id),
  pdf_path    TEXT NOT NULL,
  pdf_sha256  TEXT NOT NULL,
  page_count  INTEGER NOT NULL,
  created_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS query_log (
  id             INTEGER PRIMARY KEY,
  application_id INTEGER,
  action         TEXT NOT NULL,
  ip             TEXT,
  ua             TEXT,
  result         TEXT,
  at             TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS verify_code (
  id         INTEGER PRIMARY KEY,
  email_hmac TEXT NOT NULL,
  code_hmac  TEXT NOT NULL,
  purpose    TEXT NOT NULL DEFAULT 'apply',
  expires_at TEXT NOT NULL,
  attempts   INTEGER NOT NULL DEFAULT 0,
  used       INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  ip         TEXT
);

CREATE TABLE IF NOT EXISTS admin (
  id            INTEGER PRIMARY KEY,
  username      TEXT UNIQUE NOT NULL,
  password_hash TEXT NOT NULL,
  totp_secret   TEXT,
  display_name  TEXT,
  email         TEXT,
  must_change   INTEGER NOT NULL DEFAULT 0,
  active        INTEGER NOT NULL DEFAULT 1,
  last_login_at TEXT
);

CREATE TABLE IF NOT EXISTS approval_log (
  id        INTEGER PRIMARY KEY,
  item_id   INTEGER NOT NULL,
  admin     TEXT NOT NULL,
  action    TEXT NOT NULL,
  reason    TEXT,
  at        TEXT NOT NULL,
  ip        TEXT
);

-- ================================================================ v2 内部办公系统
-- 说明：账号沿用 admin 表（改名 account 的语义），新增列由 _migrate 补齐，
--      避免两套账号表并行迁移。

-- 人事清查轮次
CREATE TABLE IF NOT EXISTS census (
  id         INTEGER PRIMARY KEY,
  round_no   INTEGER UNIQUE NOT NULL,
  started_at TEXT NOT NULL,
  started_by TEXT NOT NULL,
  closed_at  TEXT
);

-- 问卷提交（每轮每人一条有效提交）
CREATE TABLE IF NOT EXISTS census_submission (
  id           INTEGER PRIMARY KEY,
  round_no     INTEGER NOT NULL,
  student_id   TEXT NOT NULL,
  email        TEXT NOT NULL,
  payload      TEXT NOT NULL,
  status       TEXT NOT NULL DEFAULT 'pending',   -- pending|approved|rejected|withdrawn
  submitted_at TEXT NOT NULL,
  reviewed_at  TEXT,
  reviewed_by  TEXT,
  review_note  TEXT,
  account_id   INTEGER
);
CREATE INDEX IF NOT EXISTS idx_census_round ON census_submission(round_no, status);
CREATE INDEX IF NOT EXISTS idx_census_sid ON census_submission(student_id);

-- 证明（志愿服务证明 / 工作证明；请假单仍走 application/item）
CREATE TABLE IF NOT EXISTS certificate (
  id            INTEGER PRIMARY KEY,
  kind          TEXT NOT NULL,                    -- volunteer|work
  voucher       TEXT UNIQUE,                      -- 凭证号（CDSK 流水）
  serial_no     TEXT,                             -- 工作证明 17 位编号
  applicant_id  INTEGER,
  student_id    TEXT NOT NULL,
  name          TEXT NOT NULL,
  email         TEXT,
  payload       TEXT NOT NULL,                    -- JSON 字段
  status        TEXT NOT NULL DEFAULT 'submitted',
  reject_reason TEXT,
  issued_by     TEXT,
  issued_at     TEXT,
  pdf_path      TEXT,
  ip            TEXT,
  ua            TEXT,
  submitted_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_cert_applicant ON certificate(applicant_id, kind);
CREATE INDEX IF NOT EXISTS idx_cert_status ON certificate(status);

-- 报销活动
CREATE TABLE IF NOT EXISTS activity (
  id          INTEGER PRIMARY KEY,
  code        TEXT UNIQUE NOT NULL,               -- YYMMDD + 3 位顺序码
  name        TEXT NOT NULL,
  dept_code   TEXT NOT NULL,
  start_date  TEXT NOT NULL,
  end_date    TEXT NOT NULL,
  plan_path   TEXT,
  plan_name   TEXT,
  status      TEXT NOT NULL DEFAULT 'draft',      -- draft|archived
  created_by  TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  archived_at TEXT,
  archived_by TEXT
);

-- 活动策划案（可多份）
CREATE TABLE IF NOT EXISTS activity_plan (
  id          INTEGER PRIMARY KEY,
  activity_id INTEGER NOT NULL REFERENCES activity(id),
  path        TEXT NOT NULL,
  name        TEXT NOT NULL,
  created_at  TEXT NOT NULL,
  created_by  TEXT
);

-- 单项报销
CREATE TABLE IF NOT EXISTS expense (
  id             INTEGER PRIMARY KEY,
  activity_id    INTEGER NOT NULL REFERENCES activity(id),
  category       TEXT NOT NULL,
  amount_cents   INTEGER NOT NULL,
  summary        TEXT NOT NULL,
  invoice_no     TEXT,
  invoice_code   TEXT,
  invoice_type   TEXT,
  applicant_id   INTEGER,
  applicant_name TEXT NOT NULL,
  student_id     TEXT NOT NULL,
  status         TEXT NOT NULL DEFAULT 'editing', -- editing|submitted|rejected|approved|voided
  reject_reason  TEXT,
  reject_stage   TEXT,                            -- dept|chair
  sort_key       INTEGER NOT NULL DEFAULT 0,
  submitted_at   TEXT,
  dept_at        TEXT, dept_by TEXT,
  chair_at       TEXT, chair_by TEXT,
  voided_at      TEXT, voided_by TEXT,
  created_at     TEXT NOT NULL,
  updated_at     TEXT
);
CREATE INDEX IF NOT EXISTS idx_expense_activity ON expense(activity_id, status);

-- 报销附件
CREATE TABLE IF NOT EXISTS expense_file (
  id          INTEGER PRIMARY KEY,
  expense_id  INTEGER NOT NULL REFERENCES expense(id),
  kind        TEXT NOT NULL,                      -- order|payment|invoice|note
  path        TEXT NOT NULL,
  name        TEXT NOT NULL,
  mime        TEXT,
  size        INTEGER NOT NULL,
  sha256      TEXT,
  uploaded_at TEXT NOT NULL
);

-- 志愿服务项目库（超级管理员维护，志愿者证明从这里选）
CREATE TABLE IF NOT EXISTS service_project (
  id         INTEGER PRIMARY KEY,
  name_cn    TEXT NOT NULL,
  name_en    TEXT NOT NULL,
  year       INTEGER,
  active     INTEGER NOT NULL DEFAULT 1,
  created_by TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_project_cn ON service_project(name_cn);

-- 活动附件：策划案（可多份）/ 人员清单 / 活动通知（后两者各一份，重传即替换）
CREATE TABLE IF NOT EXISTS activity_file (
  id          INTEGER PRIMARY KEY,
  activity_id INTEGER NOT NULL REFERENCES activity(id),
  kind        TEXT NOT NULL,                 -- plan | roster | notice
  path        TEXT NOT NULL,
  name        TEXT NOT NULL,
  size        INTEGER,
  created_at  TEXT NOT NULL,
  created_by  TEXT
);
CREATE INDEX IF NOT EXISTS idx_activity_file ON activity_file(activity_id, kind);

-- 部门例会纪要：超级管理员先「发布工作」，各部门管理员再上传富文本纪要
CREATE TABLE IF NOT EXISTS minutes_task (
  id           INTEGER PRIMARY KEY,
  title        TEXT NOT NULL,
  week_no      INTEGER NOT NULL DEFAULT 0,      -- 教学周（1–20）
  note         TEXT,
  due_at       TEXT,                            -- 截止日期 YYYY-MM-DD
  published_by TEXT NOT NULL,
  published_at TEXT NOT NULL,
  closed_at    TEXT,                            -- 非空 = 已结束，只能查看
  closed_by    TEXT
);
CREATE INDEX IF NOT EXISTS idx_minutes_task_at ON minutes_task(published_at);

CREATE TABLE IF NOT EXISTS minutes (
  id           INTEGER PRIMARY KEY,
  task_id      INTEGER NOT NULL REFERENCES minutes_task(id),
  dept_code    TEXT NOT NULL,
  dept_full    TEXT NOT NULL,
  content_html TEXT NOT NULL,                   -- 已清洗的富文本（旧版文字纪要）
  plain_len    INTEGER NOT NULL DEFAULT 0,      -- 去掉标签后的字数
  file_path    TEXT,                            -- v3.21：上传的 Word 文件（新的提交方式）
  file_name    TEXT,
  file_size    INTEGER,
  author_email TEXT NOT NULL,                   -- 最后一次保存的人
  author_name  TEXT,
  submitted_at TEXT NOT NULL,                   -- 首次提交
  updated_at   TEXT NOT NULL,                   -- 最后修改
  UNIQUE(task_id, dept_code)
);
CREATE INDEX IF NOT EXISTS idx_minutes_dept ON minutes(dept_code);

-- 通用审计流水
CREATE TABLE IF NOT EXISTS audit_log (
  id     INTEGER PRIMARY KEY,
  actor  TEXT,
  action TEXT NOT NULL,
  target TEXT,
  detail TEXT,
  ip     TEXT,
  at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_audit_at ON audit_log(at);

-- 个人信息变更申请（部门/任职/组别等敏感字段需审批）
CREATE TABLE IF NOT EXISTS profile_request (
  id          INTEGER PRIMARY KEY,
  account_id  INTEGER NOT NULL,
  fields      TEXT NOT NULL,                   -- JSON: {字段: 新值}
  reason      TEXT,
  status      TEXT NOT NULL DEFAULT 'pending', -- pending|approved|rejected
  created_at  TEXT NOT NULL,
  reviewed_at TEXT,
  reviewed_by TEXT,
  review_note TEXT
);
CREATE INDEX IF NOT EXISTS idx_profile_req_status ON profile_request(status);

-- 部门云盘：每个部门一个根目录（parent_id 为空），支持多层文件夹
CREATE TABLE IF NOT EXISTS drive_item (
  id          INTEGER PRIMARY KEY,
  dept_code   TEXT NOT NULL,
  parent_id   INTEGER REFERENCES drive_item(id),   -- 空 = 部门根目录
  kind        TEXT NOT NULL,                       -- folder | file
  name        TEXT NOT NULL,
  size        INTEGER NOT NULL DEFAULT 0,
  mime        TEXT,
  stored_path TEXT,                                -- 文件落盘路径；文件夹为空
  created_by  TEXT NOT NULL,
  created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_drive_dept ON drive_item(dept_code, parent_id);

-- 工作日历：学期设置（主席团维护开学日）
CREATE TABLE IF NOT EXISTS work_term (
  id          INTEGER PRIMARY KEY,
  school_year TEXT NOT NULL,                    -- 2026-2027
  season      TEXT NOT NULL,                    -- spring | autumn
  start_date  TEXT NOT NULL,                    -- 第 1 教学周周一 YYYY-MM-DD
  updated_by  TEXT NOT NULL,
  updated_at  TEXT NOT NULL,
  UNIQUE(school_year, season)
);

-- 工作日历：工作条目（parent_id 为空 = 主工作，否则是子工作）
CREATE TABLE IF NOT EXISTS work_item (
  id          INTEGER PRIMARY KEY,
  term_id     INTEGER NOT NULL REFERENCES work_term(id),
  parent_id   INTEGER REFERENCES work_item(id),
  kind        TEXT NOT NULL DEFAULT 'daily',    -- daily 日常工作 | event 综合活动
  title       TEXT NOT NULL,
  owner       TEXT,                             -- 默认工作对象（负责部门或人）
  visibility  TEXT NOT NULL DEFAULT 'all',      -- all | admin
  start_week  INTEGER NOT NULL,                 -- 起始周（0 = 预备周 1）
  end_week    INTEGER NOT NULL,                 -- 结束周
  weeks       TEXT,                             -- JSON 数组：具体哪几周进行
  host_dept   TEXT,                             -- 主办部门
  note        TEXT,
  created_by  TEXT NOT NULL,
  created_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_work_item_term ON work_item(term_id, parent_id);

-- 工作日历：工作关联的云盘文件（必须先上传再引用）
CREATE TABLE IF NOT EXISTS work_file (
  id         INTEGER PRIMARY KEY,
  work_id    INTEGER NOT NULL REFERENCES work_item(id),
  drive_id   INTEGER NOT NULL REFERENCES drive_item(id),
  added_by   TEXT NOT NULL,
  added_at   TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_work_file_work ON work_file(work_id);

-- 工作日历：工作涉及的部门（主办 + 参与）
CREATE TABLE IF NOT EXISTS work_dept (
  id        INTEGER PRIMARY KEY,
  work_id   INTEGER NOT NULL REFERENCES work_item(id),
  dept_code TEXT NOT NULL,
  role      TEXT NOT NULL DEFAULT 'part'        -- host 主办 | part 参与
);
CREATE INDEX IF NOT EXISTS idx_work_dept_work ON work_dept(work_id, dept_code);

-- 工作日历：主席团通知（dept_code 为空 = 全部部门）
CREATE TABLE IF NOT EXISTS work_notice (
  id         INTEGER PRIMARY KEY,
  term_id    INTEGER NOT NULL REFERENCES work_term(id),
  dept_code  TEXT NOT NULL DEFAULT '',
  body       TEXT NOT NULL,
  created_by TEXT NOT NULL,
  created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_work_notice_term ON work_notice(term_id);

-- 工作日历：主页桌面上固定展示的工作（主席团自选，最多 10 条）
CREATE TABLE IF NOT EXISTS work_pin (
  id         INTEGER PRIMARY KEY,
  account_id INTEGER NOT NULL,
  work_id    INTEGER NOT NULL REFERENCES work_item(id),
  created_at TEXT NOT NULL,
  UNIQUE(account_id, work_id)
);
CREATE INDEX IF NOT EXISTS idx_work_pin_account ON work_pin(account_id);
"""


class _Conn(sqlite3.Connection):
    """`with db.connect() as conn:` 结束时真正关闭连接。

    标准库的 Connection 上下文管理器只提交事务、不关连接，在 Windows 上会一直占用
    数据库文件（测试里删不掉临时目录、备份时 .backup 也可能被挡）。
    """

    def __exit__(self, exc_type, exc, tb):
        try:
            if exc_type is None:
                self.commit()
            else:
                self.rollback()
        finally:
            self.close()
        return False


class DB:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.executescript(SCHEMA)
            self._migrate(conn)

    @staticmethod
    def _migrate(conn: sqlite3.Connection) -> None:
        def cols(table: str) -> set[str]:
            return {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}

        if "display_name" not in cols("admin"):
            conn.execute("ALTER TABLE admin ADD COLUMN display_name TEXT")
        if "email" not in cols("admin"):
            conn.execute("ALTER TABLE admin ADD COLUMN email TEXT")
        # v3.17 补「教学周」：老库里的 minutes_task 建表时还没有这一列
        if "week_no" not in cols("minutes_task"):
            conn.execute("ALTER TABLE minutes_task ADD COLUMN week_no INTEGER"
                         " NOT NULL DEFAULT 0")
        # v3.21：部门纪要改成上传 Word 文档，老库补三列（旧数据仍走文字导出）
        if "file_path" not in cols("minutes"):
            conn.execute("ALTER TABLE minutes ADD COLUMN file_path TEXT")
            conn.execute("ALTER TABLE minutes ADD COLUMN file_name TEXT")
            conn.execute("ALTER TABLE minutes ADD COLUMN file_size INTEGER")
        try:
            empty = conn.execute("SELECT COUNT(*) FROM activity_plan").fetchone()[0]
            if empty == 0:
                conn.execute(
                    "INSERT INTO activity_plan(activity_id, path, name, created_at, created_by)"
                    " SELECT id, plan_path, plan_name, created_at, created_by FROM activity"
                    " WHERE plan_path IS NOT NULL AND plan_path<>''")
        except Exception:  # noqa: BLE001
            pass
        # v3.18：策划案/人员清单/活动通知统一进 activity_file
        try:
            conn.execute(
                "INSERT INTO activity_file(activity_id, kind, path, name, size,"
                " created_at, created_by)"
                " SELECT p.activity_id, 'plan', p.path, p.name, NULL, p.created_at,"
                " p.created_by FROM activity_plan p"
                " WHERE NOT EXISTS (SELECT 1 FROM activity_file f"
                "   WHERE f.activity_id = p.activity_id AND f.path = p.path)")
            conn.execute(
                "INSERT INTO activity_file(activity_id, kind, path, name, size,"
                " created_at, created_by)"
                " SELECT a.id, 'plan', a.plan_path, COALESCE(a.plan_name, '策划案'), NULL,"
                " COALESCE(a.created_at, ''), a.created_by FROM activity a"
                " WHERE a.plan_path IS NOT NULL AND a.plan_path<>''"
                " AND NOT EXISTS (SELECT 1 FROM activity_file f"
                "   WHERE f.activity_id = a.id AND f.path = a.plan_path)")
        except Exception:  # noqa: BLE001
            pass
        # v3.25：工作日历支持多部门与按周多选
        try:
            work_cols = cols("work_item")
            for name, ddl in (("weeks", "TEXT"), ("host_dept", "TEXT")):
                if name not in work_cols:
                    conn.execute(f"ALTER TABLE work_item ADD COLUMN {name} {ddl}")
            conn.execute(
                "INSERT INTO work_dept(work_id, dept_code, role)"
                " SELECT w.id, w.host_dept, 'host' FROM work_item w"
                " WHERE w.host_dept IS NOT NULL AND w.host_dept<>''"
                " AND NOT EXISTS (SELECT 1 FROM work_dept d WHERE d.work_id = w.id)")
        except Exception:  # noqa: BLE001
            pass
        if "purpose" not in cols("verify_code"):
            conn.execute("ALTER TABLE verify_code ADD COLUMN purpose TEXT NOT NULL DEFAULT 'apply'")
        if "must_change" not in cols("admin"):
            conn.execute("ALTER TABLE admin ADD COLUMN must_change INTEGER NOT NULL DEFAULT 0")
        app_cols = cols("application")
        if "email_enc" not in app_cols:
            conn.execute("ALTER TABLE application ADD COLUMN email_enc TEXT")
        if "notified_at" not in app_cols:
            conn.execute("ALTER TABLE application ADD COLUMN notified_at TEXT")

        # ---- v2：admin 表升格为账号表 ------------------------------------
        admin_cols = cols("admin")
        new_admin_columns = [
            ("student_id", "TEXT"),
            ("role", "TEXT NOT NULL DEFAULT 'member'"),
            ("password_changed_at", "TEXT"),
            ("gender", "TEXT"),
            ("grade", "TEXT"),
            ("college", "TEXT"),
            ("major", "TEXT"),
            ("politics", "TEXT"),
            ("dept_code", "TEXT"),
            ("dept_full", "TEXT"),
            ("dept_short", "TEXT"),
            ("position", "TEXT"),
            ("group_name", "TEXT"),
            ("phone", "TEXT"),
            ("birthday", "TEXT"),
            ("card_no", "TEXT"),
            ("email_verified_at", "TEXT"),
            ("verified_round", "INTEGER NOT NULL DEFAULT 0"),
            ("census_round", "INTEGER NOT NULL DEFAULT 0"),
            ("created_at", "TEXT"),
        ]
        for name, ddl in new_admin_columns:
            if name not in admin_cols:
                conn.execute(f"ALTER TABLE admin ADD COLUMN {name} {ddl}")

        # 内置 admin 账号升格为 root；其余老账号默认 member
        conn.execute("UPDATE admin SET role='root' WHERE username='admin' AND role<>'root'")
        # 老账号从邮箱回填学号
        conn.execute(
            "UPDATE admin SET student_id=substr(email,1,7)"
            " WHERE (student_id IS NULL OR student_id='')"
            " AND email LIKE '_______@example.edu.cn'"
        )
        conn.execute(
            "UPDATE admin SET created_at=COALESCE(created_at, last_login_at, '2026-10-29 00:00:00')"
            " WHERE created_at IS NULL"
        )

        # 志愿服务项目：补年份列
        proj_cols = cols("service_project")
        if "year" not in proj_cols:
            conn.execute("ALTER TABLE service_project ADD COLUMN year INTEGER")
        # 旧版本按名字唯一，改为「名字+年份」由应用层校验
        try:
            conn.execute("DROP INDEX IF EXISTS idx_project_cn")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_project_cn"
                         " ON service_project(name_cn)")
        except Exception:  # noqa: BLE001
            pass

        # ---- v2.1：证明与报销的字段扩展 --------------------------------
        cert_cols = cols("certificate")
        for name, ddl in [
            ("rating", "TEXT"),                 # 工作证明的绩效评级（审核时填）
            ("project_id", "INTEGER"),          # 志愿证明对应的服务项目
            ("voided_at", "TEXT"),              # 作废时间
            ("void_reason", "TEXT"),            # 作废原因
            ("reissued_from", "INTEGER"),       # 由哪张证明重开而来
        ]:
            if name not in cert_cols:
                conn.execute(f"ALTER TABLE certificate ADD COLUMN {name} {ddl}")

        exp_cols = cols("expense")
        for name, ddl in [
            ("item_name", "TEXT"),              # 购买内容
            ("unit_price_cents", "INTEGER"),    # 单价
            ("quantity", "INTEGER"),            # 数量
            ("remit_method", "TEXT"),           # 转卡 / 汇款
            ("public_transfer", "TEXT"),        # 是 / 否
            ("refilled_from", "INTEGER"),       # 由哪条作废项复制而来
        ]:
            if name not in exp_cols:
                conn.execute(f"ALTER TABLE expense ADD COLUMN {name} {ddl}")
        # 老数据：把已有总额回填成 单价=总额、数量=1，保证导出/汇总不空
        conn.execute(
            "UPDATE expense SET unit_price_cents=amount_cents, quantity=1"
            " WHERE unit_price_cents IS NULL")
        conn.execute(
            "UPDATE expense SET remit_method=CASE WHEN category IN"
            " ('stage','print','meal') THEN '汇款' ELSE '转卡' END"
            " WHERE remit_method IS NULL")
        conn.execute(
            "UPDATE expense SET public_transfer=CASE WHEN category IN"
            " ('stage','print','meal') THEN '是' ELSE '否' END"
            " WHERE public_transfer IS NULL")
        conn.execute(
            "UPDATE expense SET item_name=summary WHERE item_name IS NULL")

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.path, timeout=10, isolation_level=None,
                               factory=_Conn)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def tx(self):
        conn = self.connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    # -- 计数器 --------------------------------------------------------
    @staticmethod
    def next_counter(conn: sqlite3.Connection, name: str) -> int:
        conn.execute(
            "INSERT INTO counter(name, value) VALUES(?, 0) ON CONFLICT(name) DO NOTHING",
            (name,),
        )
        conn.execute("UPDATE counter SET value = value + 1 WHERE name = ?", (name,))
        row = conn.execute("SELECT value FROM counter WHERE name = ?", (name,)).fetchone()
        return int(row["value"])
