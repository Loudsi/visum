import unittest

from assistant.noyau import noms


class TestNoms(unittest.TestCase):
    def test_normaliser(self):
        self.assertEqual(noms.normaliser("  Mathieu  VALMONT-Müller "), "mathieu valmont muller")

    def test_slug(self):
        self.assertEqual(noms.slug("Victor Chevalier"), "victor-chevalier")

    def test_proximite_dictee(self):
        self.assertGreaterEqual(noms.proximite("Ferébre", "Hugo Ferrère"), 0.7)
        self.assertGreaterEqual(noms.proximite("Quillon", "Gaspard Quillon"), 0.9)
        self.assertGreaterEqual(noms.proximite("Mathieu Valmon", "Mathieu Valmont"), 0.8)

    def test_proximite_distinct(self):
        self.assertLess(noms.proximite("Baudin", "Rochefort"), 0.4)
        self.assertEqual(noms.proximite("", "x"), 0.0)

    def test_identique(self):
        self.assertEqual(noms.proximite("lea onur", "Lea Onur"), 1.0)


if __name__ == "__main__":
    unittest.main()
