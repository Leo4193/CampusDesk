"""志愿服务项目库（超级管理员维护）。

志愿者证明的项目名称必须从这里选，保证中英文标准、且都是审批过的活动。
"""

from __future__ import annotations

from datetime import datetime

from . import config


def _now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def validate(name_cn: str, name_en: str, year=None) -> tuple[str, str]:
    cn = (name_cn or "").strip()
    en = (name_en or "").strip()
    if not cn:
        raise ValueError("中文名称不能为空")
    if not en:
        raise ValueError("英文名称不能为空")
    if len(cn) > config.PROJECT_NAME_MAX:
        raise ValueError(f"中文名称不能超过 {config.PROJECT_NAME_MAX} 字")
    if len(en) > config.PROJECT_NAME_EN_MAX:
        raise ValueError(f"英文名称不能超过 {config.PROJECT_NAME_EN_MAX} 字符")
    if year not in (None, ""):
        try:
            y = int(year)
        except ValueError:
            raise ValueError("年份必须是数字")
        if not (2000 <= y <= 2100):
            raise ValueError("年份应在 2000–2100 之间")
        year = y
    else:
        year = None
    return cn, en, year


def list_projects(db, active_only: bool = True):
    sql = "SELECT * FROM service_project"
    if active_only:
        sql += " WHERE active=1"
    sql += " ORDER BY active DESC, id DESC"
    with db.connect() as conn:
        return conn.execute(sql).fetchall()


def get_project(db, project_id: int):
    with db.connect() as conn:
        return conn.execute("SELECT * FROM service_project WHERE id=?",
                            (project_id,)).fetchone()


def create_project(db, actor_email: str, name_cn: str, name_en: str,
                   year=None) -> int:
    cn, en, year = validate(name_cn, name_en, year)
    with db.connect() as conn:
        exists = conn.execute(
            "SELECT id FROM service_project WHERE name_cn=? AND"
            " COALESCE(year,0)=COALESCE(?,0)", (cn, year)).fetchone()
    if exists:
        raise ValueError("同年份下已存在同名项目")
    now = _now()
    with db.tx() as conn:
        cur = conn.execute(
            "INSERT INTO service_project(name_cn, name_en, year, active, created_by,"
            " created_at, updated_at) VALUES(?,?,?,1,?,?,?)",
            (cn, en, year, actor_email, now, now))
        pid = int(cur.lastrowid)
        from .accounts import audit
        audit(conn, actor_email, "project.create", f"project:{pid}", cn)
    return pid


def update_project(db, actor_email: str, project_id: int, name_cn: str,
                   name_en: str, active: bool = True, year=None) -> None:
    cn, en, year = validate(name_cn, name_en, year)
    with db.tx() as conn:
        cur = conn.execute(
            "UPDATE service_project SET name_cn=?, name_en=?, year=?, active=?,"
            " updated_at=? WHERE id=?",
            (cn, en, year, 1 if active else 0, _now(), project_id))
        if not cur.rowcount:
            raise ValueError("项目不存在")
        from .accounts import audit
        audit(conn, actor_email, "project.update", f"project:{project_id}",
              f"{cn} / {'启用' if active else '停用'}")


def deactivate(db, actor_email: str, project_id: int) -> None:
    with db.tx() as conn:
        cur = conn.execute(
            "UPDATE service_project SET active=0, updated_at=? WHERE id=?",
            (_now(), project_id))
        if not cur.rowcount:
            raise ValueError("项目不存在")
        from .accounts import audit
        audit(conn, actor_email, "project.deactivate", f"project:{project_id}", "")
