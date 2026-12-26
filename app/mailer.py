"""邮件发送：腾讯云 SES（API / SMTP）与本地开发模式。

- MAIL_MODE=dev   ：只写 data/dev_mail.log（开发）
- MAIL_MODE=smtp  ：走 SMTP（163、企业邮箱等）
- MAIL_MODE=ses   ：走腾讯云 SES API（个人实名账号的唯一选择）
"""

from __future__ import annotations

import os
import smtplib
import ssl
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr
from pathlib import Path


def mode() -> str:
    return os.environ.get("MAIL_MODE", "dev").strip().lower()


def is_dev() -> bool:
    return mode() == "dev"


def smtp_config() -> dict:
    return {
        "host": os.environ.get("SMTP_HOST", "smtp.qcloudmail.com"),
        "port": int(os.environ.get("SMTP_PORT", "465")),
        "user": os.environ.get("SMTP_USER", ""),
        "password": os.environ.get("SMTP_PASS", ""),
        "sender": os.environ.get("SMTP_FROM", ""),
        "name": os.environ.get("SMTP_FROM_NAME", "校园学生事务中心"),
    }


def _log_dev(to: str, code: str, purpose: str) -> None:
    log = Path(os.environ.get("DATA_DIR", ".")) / "dev_mail.log"
    with log.open("a", encoding="utf-8") as f:
        f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}\t{to}\t{code}\t{purpose}\n")
    print(f"[MAIL:dev] to={to} code={code} purpose={purpose}", flush=True)


def _send_smtp(to: str, subject: str, text: str) -> None:
    cfg = smtp_config()
    if not cfg["user"] or not cfg["password"]:
        raise RuntimeError("SMTP 未配置（SMTP_USER / SMTP_PASS）")
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = formataddr((cfg["name"], cfg["sender"] or cfg["user"]))
    msg["To"] = to
    msg.set_content(text)
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(cfg["host"], cfg["port"], context=ctx, timeout=10) as s:
        s.login(cfg["user"], cfg["password"])
        s.send_message(msg)


def _send_ses(to: str, subject: str, text: str,
              template_id: str = "", template_data: dict | None = None) -> None:
    from . import ses_api

    ses_api.send(to, subject, text, template_id=template_id,
                 template_data=template_data)


def _dispatch(to: str, subject: str, text: str,
              template_id: str = "", template_data: dict | None = None) -> None:
    m = mode()
    if m == "ses":
        _send_ses(to, subject, text, template_id, template_data)
    else:
        _send_smtp(to, subject, text)


def send_code(email: str, code: str, purpose: str = "apply") -> None:
    if purpose == "admin":
        subject = "校园学生事务中心管理后台登录验证码"
        tip = "用于登录管理后台"
    elif purpose == "login":
        subject = "校园学生事务中心工作平台登录验证码"
        tip = "用于登录内部工作平台"
    else:
        subject = "校园学生事务中心请假条验证码"
        tip = "用于申请事假证明"

    if is_dev():
        _log_dev(email, code, purpose)
        return

    text = (f"您的验证码是 {code}，10 分钟内有效（{tip}）。\n\n"
            f"如非本人操作，请忽略本邮件。\n")
    template_id = os.environ.get("SES_TEMPLATE_ID", "").strip()
    _dispatch(email, subject, text,
              template_id=template_id, template_data={"code": code})


def send_notice(email: str, subject: str, body: str) -> None:
    """审批结果等通知邮件（非验证码）。"""
    if is_dev():
        log = Path(os.environ.get("DATA_DIR", ".")) / "dev_mail.log"
        flat = (body or "").replace("\r", "").replace("\n", "\\n")
        with log.open("a", encoding="utf-8") as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}\t{email}\t-\tnotice\t"
                    f"{subject}\t{flat}\n")
        print(f"[MAIL:dev] notice to={email} subject={subject}", flush=True)
        return

    # 通知类邮件目前走正文（Simple）；若被要求模板，再补 SES_NOTICE_TEMPLATE_ID
    _dispatch(email, subject, body)


# ---------------------------------------------------------------- 账号审批结果

ACCOUNT_RESULT_SUBJECT = "<校园办公>账号审批结果"
ACCOUNT_RESULT_SIGNATURE = "CampusDesk 校园办公平台服务组"


def account_result_text(name: str, approved: bool, reason: str = "") -> str:
    """账号审批结果通知正文（按要求逐字使用固定格式）。"""
    who = (name or "").strip()
    salutation = f"{who}同学：" if who else "同学："
    if approved:
        line = ("你的办公系统内部账号申请已经审批通过，请使用学校邮箱登录，"
                "初始密码为ChangeMe2026!，首次登录时请务必修改密码并妥善保存。")
    else:
        line = (f"你的办公系统内部账号申请暂未通过，驳回理由为{reason.strip()}，"
                "请重新验证学校邮箱并填写表单。感谢你的理解与配合。")
    return f"{salutation}\n{line}\n\n{ACCOUNT_RESULT_SIGNATURE}\n"


def send_account_result(email: str, name: str, approved: bool,
                        reason: str = "") -> None:
    """内部账号申请审批结果邮件（通过 / 不通过）。"""
    send_notice(email, ACCOUNT_RESULT_SUBJECT,
                account_result_text(name, approved, reason))
