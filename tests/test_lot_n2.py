"""Tests purs du lot N2 : rattachement des identités, résolution floue d'une personne, bornes du point."""
import unittest

from assistant import collecte, services_memoire as mem
from assistant.noyau import temps


def setUpModule():      # ces cas sont écrits pour Paris, quel que soit le fuseau du poste
    temps.configurer("Europe/Paris")


def tearDownModule():
    temps.configurer(None)


class TestRattachementIdentites(unittest.TestCase):
    d = staticmethod(collecte.decider_rattachement)
    INT = "exemple.fr"

    def test_domaine_de(self):
        self.assertEqual(collecte.domaine_de("A.B@Exemple.FR"), "exemple.fr")
        self.assertIsNone(collecte.domaine_de(None))
        self.assertIsNone(collecte.domaine_de("pas-une-adresse"))

    def test_mail_interne_nom_unique_sans_mail(self):
        self.assertEqual(self.d("conversation_mail", None, False, {9}, "s.d@exemple.fr", self.INT, {9}), ("nom", 9))
        self.assertEqual(self.d(None, None, False, {9}, "s.d@EXEMPLE.fr", self.INT, {9}), ("nom", 9))

    def test_mail_externe_jamais_par_nom(self):
        self.assertEqual(self.d("conversation_mail", None, False, {9}, "s.d@autre.fr", self.INT, {9}), ("creer", None))
        self.assertEqual(self.d("conversation_mail", None, False, {9}, "s.d@sub.exemple.fr", self.INT, {9}), ("creer", None))

    def test_mail_domaine_inconnu_ou_adresse_absente(self):
        self.assertEqual(self.d("conversation_mail", None, False, {9}, "s.d@exemple.fr", None, {9}), ("creer", None))
        self.assertEqual(self.d("conversation_mail", None, False, {9}, None, self.INT, {9}), ("creer", None))

    def test_mail_personne_deja_avec_mail_ou_ambigu(self):
        self.assertEqual(self.d("conversation_mail", None, False, {9}, "s.d@exemple.fr", self.INT, set()), ("creer", None))
        self.assertEqual(self.d("conversation_mail", None, False, {9, 10}, "s.d@exemple.fr", self.INT, {9, 10}),
                         ("creer", None))
        self.assertEqual(self.d("conversation_mail", None, False, set(), "s.d@exemple.fr", self.INT, set()),
                         ("creer", None))

    def test_identite_prime_toujours(self):
        self.assertEqual(self.d("conversation_mail", 5, False, {9}, "x@exemple.fr", self.INT, {9}), ("identite", 5))

    def test_teams_inchange(self):
        self.assertEqual(self.d("chat_1a1", None, False, {9}), ("nom", 9))
        self.assertEqual(self.d("chat_1a1", None, True, {9}), ("creer", None))


class TestResolutionPersonne(unittest.TestCase):
    d = staticmethod(mem.decider_resolution)

    def test_unique(self):
        self.assertEqual(self.d([(1, 0.85), (2, 0.5)]), ("unique", 1))

    def test_ambigu_trie_par_score(self):
        self.assertEqual(self.d([(1, 0.8), (2, 1.0), (3, 0.3)]), ("ambigu", [2, 1]))

    def test_aucun(self):
        self.assertEqual(self.d([(1, 0.79), (2, 0.1)]), ("aucun", []))
        self.assertEqual(self.d([]), ("aucun", []))

    def test_seuil_inclus(self):
        self.assertEqual(self.d([(4, 0.8)]), ("unique", 4))


class TestProximiteCleCourte(unittest.TestCase):
    def test_une_lettre_phonetique_ne_colle_pas(self):
        from assistant.noyau import noms
        self.assertLess(noms.proximite("zzzz", "DEL MONTE Rosa"), 0.8)
        self.assertGreaterEqual(noms.proximite("Ferrere", "Ferrère"), 0.8)


class TestBornePoint(unittest.TestCase):
    def test_curseur_prime(self):
        self.assertEqual(temps.borne_depuis_point("2026-10-16T06:00:00Z", "2026-10-16T11:30:00Z"), "2026-10-16T06:00:00Z")

    def test_premier_point_veille_minuit_paris(self):
        # 16/10 13h30 Paris (UTC+2) -> veille 15/10 00:00 Paris = 14/10 22:00 UTC
        self.assertEqual(temps.borne_depuis_point(None, "2026-10-16T11:30:00Z"), "2026-10-14T22:00:00Z")

    def test_premier_point_base_recente(self):
        self.assertEqual(temps.borne_depuis_point(None, "2026-10-16T11:30:00Z", "2026-10-15T12:00:00Z"),
                         "2026-10-15T12:00:00Z")
        self.assertEqual(temps.borne_depuis_point(None, "2026-10-16T11:30:00Z", "2025-01-01T00:00:00Z"),
                         "2026-10-14T22:00:00Z")

    def test_point_courant(self):
        self.assertEqual(temps.point_courant("2026-10-16T05:00:00Z"), "8h")    # 7h Paris : rien de sonné -> 8h
        self.assertEqual(temps.point_courant("2026-10-16T06:10:00Z"), "8h")
        self.assertEqual(temps.point_courant("2026-10-16T11:30:00Z"), "13h")
        self.assertEqual(temps.point_courant("2026-10-16T18:00:00Z"), "17h")   # 20h Paris


if __name__ == "__main__":
    unittest.main()
