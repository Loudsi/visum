"""Tests purs des fonctions de mise en forme des services de lecture (pas de base, pas de réseau)."""
import unittest

from assistant import services_etat as e
from assistant import services_memoire as m
from assistant.erreurs import ErreurUsage
from assistant.noyau import temps


def setUpModule():      # ces cas sont écrits pour Paris, quel que soit le fuseau du poste
    temps.configurer("Europe/Paris")


def tearDownModule():
    temps.configurer(None)


class TestTri(unittest.TestCase):
    def test_urgence_puis_anciennete(self):
        msgs = [
            {"id": 1, "urgence": "aucune", "recu_le": "2026-10-16T07:00:00Z"},
            {"id": 2, "urgence": "immediate", "recu_le": "2026-10-16T09:00:00Z"},
            {"id": 3, "urgence": "point", "recu_le": "2026-10-16T06:00:00Z"},
            {"id": 4, "urgence": "immediate", "recu_le": "2026-10-16T08:00:00Z"},
        ]
        self.assertEqual([x["id"] for x in e.trier_a_traiter(msgs)], [4, 2, 3, 1])


class TestFormes(unittest.TestCase):
    def test_bornes_jour_paris_ete_et_hiver(self):
        # 16/10/2026 : UTC+2 -> minuit Paris = 22h UTC la veille
        self.assertEqual(e.bornes_jour_paris("2026-10-16T09:00:00Z"), ("2026-10-15T22:00:00Z", "2026-10-16T22:00:00Z"))
        # 15/12/2026 : UTC+1
        self.assertEqual(e.bornes_jour_paris("2026-12-15T09:00:00Z"), ("2026-12-14T23:00:00Z", "2026-12-15T23:00:00Z"))

    def test_bornes_jour_paris_apres_minuit_local(self):
        # 23h30 UTC le 15 = 01h30 Paris le 16
        self.assertEqual(e.bornes_jour_paris("2026-10-15T23:30:00Z")[0], "2026-10-15T22:00:00Z")

    def test_requete_fts_echappe(self):
        self.assertEqual(e.requete_fts('Quillon "incubateur" AND (x)'), '"Quillon" "incubateur" "AND" "x"')
        with self.assertRaises(ErreurUsage):
            e.requete_fts("  ** ")

    def test_resume_message_heure_paris(self):
        r = e.resume_message({"id": 7, "recu_le": "2026-10-16T09:40:00Z", "corps_texte": "a\n\n b", "de_titulaire": 0,
                              "auteur_nom": "Jean", "statut": "nouveau", "urgence": "point", "a_pieces": 1},
                             {"titre": "Canal", "type": "chat_groupe"})
        self.assertEqual(r["recu_paris"], "2026-10-16T11:40+02:00")
        self.assertEqual(r["apercu"], "a b")
        self.assertTrue(r["pieces"])
        self.assertEqual(r["canal"], "Canal")

    def test_octets_et_permissions(self):
        self.assertEqual(e.formater_octets(500), "500 o")
        self.assertEqual(e.formater_octets(2048), "2.0 Ko")
        self.assertEqual(e.permissions_octal(0o100600), "600")


class TestMemoire(unittest.TestCase):
    def test_apercu_tronque(self):
        self.assertEqual(m.apercu("x" * 400, 10), "xxxxxxxxx…")
        self.assertEqual(m.apercu(None), "")

    def test_parse_portee(self):
        self.assertEqual(m.parse_portee("personne:3"), ("personne", 3))
        self.assertEqual(m.parse_portee(" dossier # 12 "), ("dossier", 12))
        for mauvais in ("3", "table:3", "personne:x", ""):
            with self.assertRaises(ErreurUsage):
                m.parse_portee(mauvais)

    def test_parse_instant(self):
        self.assertEqual(m.parse_instant("2026-10-20"), "2026-10-20T07:00:00Z")       # 9h Paris, été
        self.assertEqual(m.parse_instant("2026-12-01"), "2026-12-01T08:00:00Z")       # 9h Paris, hiver
        self.assertEqual(m.parse_instant("2026-10-20T10:00:00Z"), "2026-10-20T10:00:00Z")
        with self.assertRaises(ErreurUsage):
            m.parse_instant("demain")

    def test_cle_lien(self):
        self.assertEqual(m.cle_lien("tracker", None), "ticket")
        self.assertEqual(m.cle_lien("bridge", "fil"), "fil")


if __name__ == "__main__":
    unittest.main()
