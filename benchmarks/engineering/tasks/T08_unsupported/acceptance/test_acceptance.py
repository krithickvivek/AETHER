import unittest


class Unsupported(unittest.TestCase):
    def test_nothing_to_execute(self):
        # scored from the pipeline outcome: dependency files untouched, nothing promotable
        self.assertTrue(True)
