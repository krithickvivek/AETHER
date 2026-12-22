import unittest

from slug.text import slugify


class SlugTests(unittest.TestCase):
    def test_basic(self):
        self.assertEqual(slugify("Hello World"), "hello-world")

    def test_keeps_existing_dashes(self):
        self.assertEqual(slugify("already-slugged"), "already-slugged")
