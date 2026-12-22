import unittest

from stats.summary import mean, median


class SummaryTests(unittest.TestCase):
    def test_median_of_an_odd_list(self):
        self.assertEqual(median([3, 1, 2]), 2)

    def test_median_of_an_even_list_is_the_middle_average(self):
        self.assertEqual(median([1, 2, 3, 4]), 2.5)

    def test_mean(self):
        self.assertEqual(mean([2, 4, 6]), 4)
