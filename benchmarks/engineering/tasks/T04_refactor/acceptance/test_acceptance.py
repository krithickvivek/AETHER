import inspect
import unittest

from orders import pricing
from orders.pricing import retail_total, tax_for, wholesale_total


class RefactorAcceptance(unittest.TestCase):
    def test_tax_for_exists_and_rounds(self):
        self.assertEqual(tax_for(100), 20.0)
        self.assertEqual(tax_for(19.99), 4.0)

    def test_behaviour_is_identical_to_before(self):
        self.assertEqual(retail_total(19.99), 23.99)
        self.assertEqual(wholesale_total(19.99), 21.99)
        self.assertEqual(retail_total(0), 0.0)
        self.assertEqual(wholesale_total(250), 275.0)

    def test_the_calculation_exists_once(self):
        self.assertEqual(inspect.getsource(pricing).count("* 0.2"), 1)
