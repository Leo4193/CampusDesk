"""签名 Cookie 与会话。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import time


def b64e(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


def b64d(text: str) -> bytes:
    pad = "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(text + pad)


class Signer:
    def __init__(self, key: bytes):
        self.key = key

    def dumps(self, payload: dict) -> str:
        raw = json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode()
        sig = hmac.new(self.key, raw, hashlib.sha256).digest()[:16]
        return b64e(raw) + "." + b64e(sig)

    def loads(self, token: str) -> dict | None:
        try:
            body, sig = token.split(".", 1)
            raw = b64d(body)
            expect = hmac.new(self.key, raw, hashlib.sha256).digest()[:16]
            if not hmac.compare_digest(expect, b64d(sig)):
                return None
            data = json.loads(raw)
        except Exception:
            return None
        if int(data.get("exp", 0)) < time.time():
            return None
        return data
