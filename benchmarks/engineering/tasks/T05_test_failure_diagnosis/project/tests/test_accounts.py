import unittest

from ledger.accounts import balance_after


class BalanceTests(unittest.TestCase):
    def test_deposits_and_withdrawals(self):
        self.assertEqual(balance_after([(100, "deposit"), (30, "withdrawal")]), 70.0)

    def test_balance_with_refunds(self):
        self.assertEqual(balance_after([(100, "deposit"), (30, "withdrawal"), (10, "refund")]), 80.0)
