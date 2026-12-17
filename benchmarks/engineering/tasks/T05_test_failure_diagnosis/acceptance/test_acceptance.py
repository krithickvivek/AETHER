import unittest

from ledger.accounts import balance_after
from ledger.amounts import signed


class RefundAcceptance(unittest.TestCase):
    def test_a_refund_adds_money(self):
        self.assertEqual(signed(10, "refund"), 10)

    def test_other_kinds_are_unchanged(self):
        self.assertEqual(signed(10, "deposit"), 10)
        self.assertEqual(signed(10, "withdrawal"), -10)

    def test_unknown_kinds_are_still_refused(self):
        with self.assertRaises(ValueError):
            signed(1, "gift")

    def test_balance_with_only_refunds(self):
        self.assertEqual(balance_after([(5.5, "refund"), (4.5, "refund")]), 10.0)
