"""本地演示：建库 → 提交一条申请 → 取号 → 出 PDF。"""

from __future__ import annotations

import hashlib
import os
from datetime import date, timedelta
from pathlib import Path

from app.codes import VoucherCodec
from app.db import DB
from app.render import Layout, build_pdf, cn_date
from app.service import create_application

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "assets"
DATA = ROOT / "data"
DATA.mkdir(parents=True, exist_ok=True)

KEY = bytes.fromhex(
    os.environ.get("APP_KEY", "00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff")
)


def main() -> None:
    db_path = DATA / "demo.db"
    if db_path.exists():
        db_path.unlink()
    db = DB(db_path)
    codec = VoucherCodec(KEY)

    today = date.today()
    retro_day = today - timedelta(days=2)

    app = create_application(
        db, codec,
        name="张三", student_id="9000017", college="电子与信息工程学院",
        reason="参加校运会彩排",
        email="9000017@example.edu.cn",
        items=[
            {"course_date": (today + timedelta(days=1)).isoformat(),
             "period_start": 5, "period_end": 6,
             "course_code": "192002", "course_name": "高等数学（上）",
             "teacher": "王五"},
            {"course_date": retro_day.isoformat(),
             "period_start": 1, "period_end": 2,
             "course_code": "192003", "course_name": "大学物理",
             "teacher": "赵六"},
        ],
        ip="127.0.0.1", ua="demo",
    )

    seq = codec.check(app["voucher"])
    print("凭证号:", app["voucher"], "→ 反解序号:", seq)
    print("单号:", [i["slip_no"] for i in app["items"]])
    print("含补开:", app["is_retro"])

    # 模拟审批通过
    with db.tx() as conn:
        conn.execute(
            "UPDATE item SET status='approved', approved_by=?, approved_at=? "
            "WHERE application_id=?", ("李老师", "2026-10-29 16:00:00", app["id"]))
        conn.execute(
            "UPDATE application SET status='approved' WHERE id=?", (app["id"],))

    row = dict(db.connect().execute(
        "SELECT * FROM application WHERE id=?", (app["id"],)).fetchone())
    items = [dict(r) for r in db.connect().execute(
        "SELECT * FROM item WHERE application_id=? ORDER BY seq", (app["id"],))]

    rec = {
        **row,
        "issuer": "李老师",
        "issue_date_cn": cn_date(row["submitted_at"][:10]),
    }
    layout = Layout(ASSETS / "base.jpg")
    pdf_bytes, pages = build_pdf(layout, rec, items)
    out = DATA / "demo.pdf"
    out.write_bytes(pdf_bytes)
    print(f"PDF: {out}  {len(pdf_bytes) / 1024:.0f} KB  {pages} 页")

    # 同时导出第一页 PNG，方便肉眼检查
    from app.render import render_page
    first = {**rec, **items[0], "course_date_cn": cn_date(items[0]["course_date"])}
    png = DATA / "demo-page1.png"
    render_page(layout, first).save(png)
    print("PNG:", png)


if __name__ == "__main__":
    main()
