import unittest

from datetime import date

from app.codes import VoucherCodec, is_retro, slip_no

KEY = bytes.fromhex("00112233445566778899aabbccddeeff00112233445566778899aabbccddeeff")


class TestVoucher(unittest.TestCase):
    def setUp(self):
        self.codec = VoucherCodec(KEY)

    def test_bijection(self):
        seen = {}
        for n in range(0, 20000):
            c = self.codec.permute(n)
            self.assertNotIn(c, seen, f"collision at {n}")
            seen[c] = n
        for n in range(0, 20000):
            self.assertEqual(self.codec.unpermute(self.codec.permute(n)), n)

    def test_roundtrip_large(self):
        for n in (1, 9999, 10000, 12345678, 99999999):
            self.assertEqual(self.codec.unpermute(self.codec.permute(n)), n)

    def test_not_sequential(self):
        codes = [self.codec.permute(n) for n in range(1, 6)]
        self.assertNotEqual(codes, sorted(codes))
        self.assertGreater(max(codes) - min(codes), 1000)

    def test_voucher_format_and_check(self):
        v = self.codec.make(42)
        self.assertRegex(v, r"^CDSK\d{9}$")
        self.assertEqual(self.codec.check(v), 42)

    def test_bad_check_digit(self):
        v = self.codec.make(42)
        bad = v[:-1] + str((int(v[-1]) + 1) % 10)
        self.assertIsNone(self.codec.check(bad))

    def test_bad_prefix_or_length(self):
        for v in ("XDSK123456789", "CDSK12345678", "CDSK1234567890", "1234567890123"):
            self.assertIsNone(self.codec.check(v))

    def test_wrong_key_cannot_verify(self):
        other = VoucherCodec(bytes.fromhex("ff" * 32))
        v = self.codec.make(7)
        self.assertIsNone(other.check(v))

    def test_lowercase_and_spaces(self):
        v = self.codec.make(9)
        self.assertEqual(self.codec.check(v.lower()), 9)
        self.assertEqual(self.codec.check(" " + v[:4] + " " + v[4:] + " "), 9)


class TestSlipNo(unittest.TestCase):
    def test_format(self):
        self.assertEqual(slip_no(date(2026, 10, 10), 1), "2026101000001")
        self.assertEqual(slip_no(date(2026, 10, 10), 12345), "2026101012345")

    def test_range(self):
        with self.assertRaises(ValueError):
            slip_no(date(2026, 10, 10), 0)
        with self.assertRaises(ValueError):
            slip_no(date(2026, 10, 10), 100000)


class TestRetro(unittest.TestCase):
    def test_retro(self):
        self.assertTrue(is_retro("2026-10-01", date(2026, 10, 10)))
        self.assertFalse(is_retro("2026-10-11", date(2026, 10, 10)))
        self.assertFalse(is_retro("2026-10-10", date(2026, 10, 10)))


if __name__ == "__main__":
    unittest.main()
