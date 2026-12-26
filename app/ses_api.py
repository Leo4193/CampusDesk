"""腾讯云 SES API 发信（TC3-HMAC-SHA256 签名，仅用标准库）。

个人实名账号不支持 SMTP，只能走 API；API 需要 SecretId/SecretKey。
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import urllib.request
from datetime import datetime, timezone

HOST = "ses.tencentcloudapi.com"
SERVICE = "ses"
VERSION = "2020-10-02"


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sign(key: bytes, msg: str) -> bytes:
    return _hmac(key, msg)


def _request(action: str, payload: dict) -> dict:
    secret_id = os.environ.get("TENCENT_SECRET_ID", "")
    secret_key = os.environ.get("TENCENT_SECRET_KEY", "")
    region = os.environ.get("SES_REGION", "ap-guangzhou")
    if not secret_id or not secret_key:
        raise RuntimeError("缺少 TENCENT_SECRET_ID / TENCENT_SECRET_KEY")

    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    timestamp = int(datetime.now(timezone.utc).timestamp())
    date = datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%d")

    content_type = "application/json; charset=utf-8"
    canonical_request = "\n".join([
        "POST", "/", "",
        f"content-type:{content_type}\nhost:{HOST}\n",
        "content-type;host",
        hashlib.sha256(body.encode("utf-8")).hexdigest(),
    ])
    credential_scope = f"{date}/{SERVICE}/tc3_request"
    string_to_sign = "\n".join([
        "TC3-HMAC-SHA256",
        str(timestamp),
        credential_scope,
        hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])

    k_date = _sign(("TC3" + secret_key).encode("utf-8"), date)
    k_service = _sign(k_date, SERVICE)
    k_signing = _sign(k_service, "tc3_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"),
                         hashlib.sha256).hexdigest()

    authorization = (f"TC3-HMAC-SHA256 Credential={secret_id}/{credential_scope}, "
                     f"SignedHeaders=content-type;host, Signature={signature}")

    req = urllib.request.Request(
        f"https://{HOST}/", data=body.encode("utf-8"), method="POST",
        headers={
            "Authorization": authorization,
            "Content-Type": content_type,
            "Host": HOST,
            "X-TC-Action": action,
            "X-TC-Version": VERSION,
            "X-TC-Timestamp": str(timestamp),
            "X-TC-Region": region,
        })
    with urllib.request.urlopen(req, timeout=15) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    result = data.get("Response", {})
    if "Error" in result:
        raise RuntimeError(f"SES API 错误：{result['Error'].get('Code')} "
                           f"{result['Error'].get('Message')}")
    return result


def send(to: str, subject: str, text: str, template_id: str = "",
         template_data: dict | None = None) -> str:
    sender = os.environ.get("SES_FROM") or os.environ.get("SMTP_FROM", "")
    if not sender:
        raise RuntimeError("缺少 SES_FROM")

    payload: dict = {
        "FromEmailAddress": sender,
        "Destination": [to],
        "Subject": subject,
    }
    if template_id:
        payload["Template"] = {
            "TemplateID": int(template_id),
            "TemplateData": json.dumps(template_data or {}, ensure_ascii=False),
        }
    else:
        payload["Simple"] = {"Text": text}

    result = _request("SendEmail", payload)
    return result.get("MessageId", "")
