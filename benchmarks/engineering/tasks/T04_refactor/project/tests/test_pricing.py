import unittest

from orders.pricing import retail_total, wholesale_total


class TotalTests(unittest.TestCase):
    def test_retail(self):
        self.assertEqual(retail_total(100), 120.0)

    def test_wholesale(self):
        self.assertEqual(wholesale_total(100), 110.0)
