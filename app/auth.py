"""管理员认证：口令哈希、TOTP。"""

from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
import urllib.parse

PBKDF2_ROUNDS = 200_000


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    dk = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, PBKDF2_ROUNDS)
    return f"pbkdf2${PBKDF2_ROUNDS}${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, rounds, salt_hex, hash_hex = stored.split("$")
        if algo != "pbkdf2":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode(),
                                 bytes.fromhex(salt_hex), int(rounds))
        return hmac.compare_digest(dk.hex(), hash_hex)
    except Exception:
        return False


def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _hotp(secret: bytes, counter: int, digits: int = 6) -> str:
    digest = hmac.new(secret, struct.pack(">Q", counter), hashlib.sha1).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % (10 ** digits)).zfill(digits)


def totp_now(secret_b32: str, step: int = 30) -> str:
    pad = "=" * (-len(secret_b32) % 8)
    secret = base64.b32decode(secret_b32 + pad)
    return _hotp(secret, int(time.time()) // step)


def verify_totp(secret_b32: str, code: str, window: int = 1, step: int = 30) -> bool:
    if not secret_b32:
        return False
    pad = "=" * (-len(secret_b32) % 8)
    try:
        secret = base64.b32decode(secret_b32 + pad)
    except Exception:
        return False
    code = (code or "").strip()
    counter = int(time.time()) // step
    for drift in range(-window, window + 1):
        if hmac.compare_digest(_hotp(secret, counter + drift), code):
            return True
    return False


def otpauth_uri(username: str, secret: str, issuer: str = "校园学生事务中心") -> str:
    label = urllib.parse.quote(f"{issuer}:{username}")
    params = urllib.parse.urlencode({"secret": secret, "issuer": issuer, "digits": 6,
                                     "period": 30})
    return f"otpauth://totp/{label}?{params}"
