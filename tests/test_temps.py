import unittest

from assistant.noyau import temps


def setUpModule():      # ces cas sont écrits pour Paris, quel que soit le fuseau du poste
    temps.configurer("Europe/Paris")


def tearDownModule():
    temps.configurer(None)


class TestTemps(unittest.TestCase):
    def test_analyser_formes(self):
        ref = temps.analyser("2026-10-16T09:59:04Z")
        self.assertEqual(temps.analyser("2026-10-16T09:59:04+00:00"), ref)
        self.assertEqual(temps.analyser("2026-10-16T09:59:04"), ref)           # naïf = UTC
        self.assertEqual(temps.analyser("2026-10-16T09:59:04.1234567Z"), ref.replace(microsecond=123456))
        self.assertEqual(temps.analyser("2026-10-16T11:59:04+02:00"), ref)

    def test_depuis_graph(self):
        self.assertEqual(temps.depuis_graph("2026-10-16T09:59:04.1234567Z"), "2026-10-16T09:59:04Z")
        self.assertEqual(temps.depuis_graph("2026-10-16T09:59:04.0000000"), "2026-10-16T09:59:04Z")

    def test_paris_ete(self):
        self.assertEqual(temps.paris_court("2026-10-16T09:40:00Z"), "11:40")
        self.assertEqual(temps.paris_iso("2026-10-16T09:42:10Z"), "2026-10-16T11:42+02:00")

    def test_changement_heure_automne_2026(self):
        # Le 25/10/2026 à 01:00 UTC, Paris passe de UTC+2 à UTC+1.
        avant = temps.vers_paris("2026-10-25T00:59:00Z")
        apres = temps.vers_paris("2026-10-25T01:00:00Z")
        self.assertEqual(avant.utcoffset().total_seconds(), 7200)
        self.assertEqual(apres.utcoffset().total_seconds(), 3600)
        self.assertEqual(temps.paris_court("2026-10-25T00:59:00Z"), "02:59")
        self.assertEqual(temps.paris_court("2026-10-25T01:00:00Z"), "02:00")
        self.assertEqual(temps.paris_iso("2026-10-25T12:00:00Z"), "2026-10-25T13:00+01:00")

    def test_vers_utc_iso_aller_retour(self):
        p = temps.vers_paris("2026-10-16T09:59:04Z")
        self.assertEqual(temps.vers_utc_iso(p), "2026-10-16T09:59:04Z")

    def test_en_creneau_bornes(self):
        # vendredi 16/10/2026, Paris = UTC+2
        self.assertFalse(temps.en_creneau("2026-10-16T05:59:00Z"))   # 07h59
        self.assertTrue(temps.en_creneau("2026-10-16T06:00:00Z"))    # 08h00
        self.assertTrue(temps.en_creneau("2026-10-16T17:59:00Z"))    # 19h59
        self.assertFalse(temps.en_creneau("2026-10-16T18:00:00Z"))   # 20h00

    def test_en_creneau_weekend(self):
        self.assertFalse(temps.en_creneau("2026-10-17T10:00:00Z"))   # samedi
        self.assertFalse(temps.en_creneau("2026-10-18T10:00:00Z"))   # dimanche

    def test_en_creneau_apres_changement_heure(self):
        # lundi 26/10 : Paris = UTC+1, donc 08h00 = 07:00 UTC
        self.assertFalse(temps.en_creneau("2026-10-26T06:59:00Z"))
        self.assertTrue(temps.en_creneau("2026-10-26T07:00:00Z"))

    def test_point_du_jour(self):
        self.assertEqual(temps.point_du_jour("2026-10-16T06:00:00Z"), "8h")
        self.assertEqual(temps.point_du_jour("2026-10-16T06:04:00Z"), "8h")
        self.assertEqual(temps.point_du_jour("2026-10-16T06:05:00Z"), "8h")    # passe de :05
        self.assertEqual(temps.point_du_jour("2026-10-16T06:10:00Z"), "8h")    # passe de :10
        self.assertEqual(temps.point_du_jour("2026-10-16T06:11:59Z"), "8h")
        self.assertIsNone(temps.point_du_jour("2026-10-16T06:12:00Z"))
        self.assertIsNone(temps.point_du_jour("2026-10-16T06:05:00Z", tolerance_min=5))
        self.assertIsNone(temps.point_du_jour("2026-10-16T05:59:00Z"))
        self.assertEqual(temps.point_du_jour("2026-10-16T11:02:00Z"), "13h")
        self.assertEqual(temps.point_du_jour("2026-10-16T15:00:00Z"), "17h")
        self.assertIsNone(temps.point_du_jour("2026-10-17T06:00:00Z"))   # samedi
        # après le changement d'heure
        self.assertEqual(temps.point_du_jour("2026-10-26T07:01:00Z"), "8h")

    def test_jours_ouvres(self):
        # vendredi 16/10 12:00 Paris + 2 jours ouvrés = mardi 20/10 12:00 Paris = 10:00Z
        self.assertEqual(temps.ajouter_jours_ouvres("2026-10-16T10:00:00Z", 2), "2026-10-20T10:00:00Z")
        # traversée du changement d'heure : jeudi 22/10 12:00 Paris (10:00Z) + 3 j ouvrés = mardi 27/10 12:00 Paris (11:00Z)
        self.assertEqual(temps.ajouter_jours_ouvres("2026-10-22T10:00:00Z", 3), "2026-10-27T11:00:00Z")


if __name__ == "__main__":
    unittest.main()
