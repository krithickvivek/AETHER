import unittest

from inventory.report import stock_report
from inventory.store import Store


class ReorderAcceptance(unittest.TestCase):
    def test_default_level_is_zero_so_only_empty_items_are_low(self):
        store = Store()
        store.add("pen", 1)
        store.add("ink", 0)
        self.assertEqual(store.low_stock(), ["ink"])

    def test_low_stock_is_sorted_by_name(self):
        store = Store()
        store.add("zip", 1, reorder_level=3)
        store.add("axe", 2, reorder_level=2)
        self.assertEqual(store.low_stock(), ["axe", "zip"])

    def test_report_marks_only_low_items(self):
        store = Store()
        store.add("pen", 5, reorder_level=5)
        store.add("ink", 9, reorder_level=2)
        self.assertEqual(stock_report(store), "ink: 9\npen: 5 (LOW)")

    def test_adding_more_stock_keeps_the_original_level(self):
        store = Store()
        store.add("pen", 1, reorder_level=4)
        store.add("pen", 1)
        self.assertEqual(store.items["pen"].reorder_level, 4)
        self.assertEqual(store.low_stock(), ["pen"])
