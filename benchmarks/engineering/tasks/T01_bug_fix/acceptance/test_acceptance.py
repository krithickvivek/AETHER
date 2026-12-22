import unittest

from stats.summary import mean, median


class MedianAcceptance(unittest.TestCase):
    def test_two_values(self):
        self.assertEqual(median([5, 1]), 3)

    def test_single_value(self):
        self.assertEqual(median([7]), 7)

    def test_longer_even_list_unsorted(self):
        self.assertEqual(median([20, 1, 4, 2, 10, 3]), 3.5)

    def test_input_is_not_modified(self):
        data = [3, 1, 2, 4]
        median(data)
        self.assertEqual(data, [3, 1, 2, 4])

    def test_mean_is_unchanged(self):
        self.assertEqual(mean([1, 2]), 1.5)
