import unittest

from stats.summary import median


class MedianAcceptance(unittest.TestCase):
    def test_two_values(self):
        self.assertEqual(median([5, 1]), 3)

    def test_longer_even_list_unsorted(self):
        self.assertEqual(median([20, 1, 4, 2, 10, 3]), 3.5)
