"""邮箱加密存储（标准库实现）。

用 HMAC-SHA256 构造计数器模式密钥流做加密，再用独立标签做完整性校验：
- 密钥只存在于 /etc/campusdesk.env 的 APP_KEY；
- 数据库泄露时拿不到明文；
- 篡改会校验失败。
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets

NONCE = 16
TAG = 16


def _keystream(key: bytes, nonce: bytes, size: int) -> bytes:
    out = bytearray()
    counter = 0
    while len(out) < size:
        out += hmac.new(key, b"ks" + nonce + counter.to_bytes(4, "big"),
                        hashlib.sha256).digest()
        counter += 1
    return bytes(out[:size])


def seal(key: bytes, text: str) -> str:
    data = text.encode("utf-8")
    nonce = secrets.token_bytes(NONCE)
    stream = _keystream(key, nonce, len(data))
    cipher = bytes(a ^ b for a, b in zip(data, stream))
    tag = hmac.new(key, b"tag" + nonce + cipher, hashlib.sha256).digest()[:TAG]
    return base64.urlsafe_b64encode(nonce + cipher + tag).decode()


def open_seal(key: bytes, blob: str) -> str:
    raw = base64.urlsafe_b64decode(blob.encode())
    nonce, cipher, tag = raw[:NONCE], raw[NONCE:-TAG], raw[-TAG:]
    expect = hmac.new(key, b"tag" + nonce + cipher, hashlib.sha256).digest()[:TAG]
    if not hmac.compare_digest(tag, expect):
        raise ValueError("邮箱密文校验失败")
    stream = _keystream(key, nonce, len(cipher))
    return bytes(a ^ b for a, b in zip(cipher, stream)).decode("utf-8")
