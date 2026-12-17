import unittest

from slug.text import slugify


class SlugAcceptance(unittest.TestCase):
    def test_punctuation_is_dropped(self):
        self.assertEqual(slugify("  Hello,   World! "), "hello-world")

    def test_ampersands_and_digits(self):
        self.assertEqual(slugify("Rock & Roll 2"), "rock-roll-2")

    def test_existing_dashes_survive(self):
        self.assertEqual(slugify("already-slugged"), "already-slugged")
