import unittest

from inventory.store import Store


class StoreTests(unittest.TestCase):
    def test_add_accumulates(self):
        store = Store()
        store.add("pen", 2)
        store.add("pen", 3)
        self.assertEqual(store.items["pen"].quantity, 5)

    def test_remove_more_than_stocked_is_refused(self):
        store = Store()
        store.add("pen", 1)
        with self.assertRaises(ValueError):
            store.remove("pen", 2)
