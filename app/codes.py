"""编号与凭证号。

- 请假单编号：YYYYMMDD + 5 位日序（按申请日期分组，事务内原子递增）
- 凭证号：CDSK + 8 位（Feistel 置换后的序号）+ 1 位校验位
"""

from __future__ import annotations

import hashlib
import hmac
from datetime import date

ALPHABET_DIGITS = 10
FEISTEL_ROUNDS = 8
HALF_MOD = 10_000


def _hmac_int(key: bytes, msg: bytes, mod: int) -> int:
    digest = hmac.new(key, msg, hashlib.sha256).digest()
    return int.from_bytes(digest[:8], "big") % mod


class VoucherCodec:
    """8 位数字的密钥置换 + 校验位。

    置换是双射：1..10^8-1 与自身一一对应，保证不同序号不会撞码；
    没有密钥就无法从凭证号反推序号，也无法枚举。
    """

    def __init__(self, key: bytes):
        if len(key) < 16:
            raise ValueError("key too short")
        self.key = key

    # -- Feistel -------------------------------------------------------
    def _round(self, i: int, half: int) -> int:
        return _hmac_int(self.key, b"F%d:%d" % (i, half), HALF_MOD)

    def permute(self, n: int) -> int:
        if not 0 <= n < 100_000_000:
            raise ValueError("sequence out of range")
        left, right = divmod(n, HALF_MOD)
        for i in range(FEISTEL_ROUNDS):
            left, right = right, (left + self._round(i, right)) % HALF_MOD
        return left * HALF_MOD + right

    def unpermute(self, code: int) -> int:
        if not 0 <= code < 100_000_000:
            raise ValueError("code out of range")
        left, right = divmod(code, HALF_MOD)
        for i in reversed(range(FEISTEL_ROUNDS)):
            left, right = (right - self._round(i, left)) % HALF_MOD, left
        return left * HALF_MOD + right

    # -- 校验位 --------------------------------------------------------
    def _weights(self) -> list[int]:
        raw = hmac.new(self.key, b"W", hashlib.sha256).digest()
        return [1 + b % 9 for b in raw[:8]]

    def check_digit(self, code8: str) -> str:
        if len(code8) != 8 or not code8.isdigit():
            raise ValueError("need 8 digits")
        offset = hmac.new(self.key, b"S", hashlib.sha256).digest()[0] % 10
        total = sum(w * int(d) for w, d in zip(self._weights(), code8))
        return str((total + offset) % 10)

    # -- 对外 ----------------------------------------------------------
    def make(self, seq: int) -> str:
        code8 = f"{self.permute(seq):08d}"
        return f"CDSK{code8}{self.check_digit(code8)}"

    def check(self, voucher: str) -> int | None:
        """格式/校验位正确时返回序号，否则 None。"""
        v = voucher.strip().upper().replace(" ", "")
        if len(v) != 13 or not v.startswith("CDSK"):
            return None
        code8, cd = v[4:12], v[12]
        if not code8.isdigit() or cd != self.check_digit(code8):
            return None
        return self.unpermute(int(code8))


def slip_no(day: date, seq: int) -> str:
    if not 1 <= seq <= 99_999:
        raise ValueError("daily slip sequence exhausted")
    return f"{day:%Y%m%d}{seq:05d}"


def is_retro(course_date: str, applied: date) -> bool:
    y, m, d = (int(x) for x in course_date.split("-"))
    return date(y, m, d) < applied
