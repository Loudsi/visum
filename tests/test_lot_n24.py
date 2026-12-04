"""Lot N24 : `agenda creer` privé (--prive) et sur la journée entière (--journee). Tests purs."""
import unittest

from assistant import services_agenda as sa
from assistant.connecteurs.m365 import analyse
from assistant.erreurs import ErreurUsage
from assistant.noyau import agenda as ag
from assistant.noyau import temps


def setUpModule():      # ces cas sont écrits pour Paris, quel que soit le fuseau du poste
    temps.configurer("Europe/Paris")


def tearDownModule():
    temps.configurer(None)


class TestPlageJournee(unittest.TestCase):
    def test_un_jour_ete(self):
        # 27/10/2026 : heure d'hiver (UTC+1) -> minuit Paris = 23:00Z la veille
        self.assertEqual(ag.plage_journee("2026-10-27"), ("2026-10-26T23:00:00Z", "2026-10-27T23:00:00Z"))

    def test_plage_fin_exclusive(self):
        self.assertEqual(ag.plage_journee("2026-10-27..2026-10-29"), ("2026-10-26T23:00:00Z", "2026-10-29T23:00:00Z"))

    def test_changement_d_heure(self):
        # 25/10/2026 : fin de l'heure d'été (journée de 25 h) ; minuit du 25 = 22:00Z, minuit du 26 = 23:00Z
        self.assertEqual(ag.plage_journee("2026-10-25"), ("2026-10-24T22:00:00Z", "2026-10-25T23:00:00Z"))

    def test_refus(self):
        for mauvais in ("", "demain", "2026-13-01", "2026-02-30", "2026-10-29..2026-10-27", "2026-10-27..", "27/10/2026",
                        "2026-01-01..2028-01-01"):
            with self.assertRaises(ValueError, msg=mauvais):
                ag.plage_journee(mauvais)


class TestCorpsGraph(unittest.TestCase):
    DEBUT, FIN = "2026-10-26T23:00:00Z", "2026-10-27T23:00:00Z"

    def test_prive(self):
        c = analyse.corps_creation("Mathieu en congés", "2026-10-27T08:00:00Z", "2026-10-27T09:00:00Z", prive=True)
        self.assertEqual(c["sensitivity"], "private")
        self.assertNotIn("isAllDay", c)
        self.assertEqual(c["start"]["timeZone"], "UTC")

    def test_ni_prive_ni_journee_corps_inchange(self):
        c = analyse.corps_creation("Bloc", "2026-10-27T08:00:00Z", "2026-10-27T09:00:00Z")
        self.assertNotIn("sensitivity", c)
        self.assertNotIn("isAllDay", c)

    def test_journee_entiere(self):
        c = analyse.corps_creation("Mathieu en congés, retour le 28/10", self.DEBUT, self.FIN, prive=True, journee=True)
        self.assertTrue(c["isAllDay"])
        self.assertEqual(c["start"], {"dateTime": "2026-10-27T00:00:00", "timeZone": "Romance Standard Time"})
        self.assertEqual(c["end"], {"dateTime": "2026-10-28T00:00:00", "timeZone": "Romance Standard Time"})
        self.assertEqual(c["sensitivity"], "private")
        self.assertTrue(c["subject"].startswith(analyse.MARQUE_BLOC))

    def test_plusieurs_jours(self):
        debut, fin = ag.plage_journee("2026-10-27..2026-10-29")
        c = analyse.corps_creation("Congés", debut, fin, journee=True)
        self.assertEqual((c["start"]["dateTime"], c["end"]["dateTime"]), ("2026-10-27T00:00:00", "2026-10-30T00:00:00"))

    def test_journee_exige_minuit(self):
        with self.assertRaises(ValueError):
            analyse.corps_creation("x", "2026-10-27T08:00:00Z", "2026-10-28T08:00:00Z", journee=True)

    def test_modification_prive_et_journee(self):
        c = analyse.corps_modification({"prive": True})
        self.assertEqual(c, {"sensitivity": "private"})
        c = analyse.corps_modification({"debut": self.DEBUT, "fin": self.FIN, "journee": True})
        self.assertTrue(c["isAllDay"])
        self.assertEqual(c["start"]["dateTime"], "2026-10-27T00:00:00")

    def test_modification_vide_toujours_refusee(self):
        with self.assertRaises(ValueError):
            analyse.corps_modification({})


class TestChampsEtTexteCanonique(unittest.TestCase):
    def test_creer_journee_privee(self):
        champs = sa._champs({"sujet": "Mathieu en congés", "journee": "2026-10-27", "prive": True}, "creer")
        self.assertEqual((champs["debut"], champs["fin"]), ("2026-10-26T23:00:00Z", "2026-10-27T23:00:00Z"))
        self.assertTrue(champs["journee"])
        self.assertTrue(champs["prive"])

    def test_journee_remplace_debut_et_fin(self):
        with self.assertRaises(ErreurUsage):
            sa._champs({"sujet": "x", "journee": "2026-10-27", "debut": "2026-10-27T09:00"}, "creer")

    def test_creer_sans_horaire_toujours_refuse(self):
        with self.assertRaises(ErreurUsage):
            sa._champs({"sujet": "x"}, "creer")

    def test_journee_illisible(self):
        with self.assertRaises(ErreurUsage):
            sa._champs({"sujet": "x", "journee": "demain"}, "creer")

    def test_creer_ordinaire_inchange(self):
        champs = sa._champs({"sujet": "x", "debut": "2026-10-27T09:00", "fin": "2026-10-27T10:00"}, "creer")
        self.assertNotIn("prive", champs)
        self.assertNotIn("journee", champs)

    def test_modifier_prive_seul_suffit(self):
        self.assertEqual(sa._champs({"prive": True}, "modifier"), {"prive": True})

    def test_texte_canonique_lie_prive_et_journee(self):
        base = {"sujet": "x", "debut": "2026-10-26T23:00:00Z", "fin": "2026-10-27T23:00:00Z"}
        t0 = ag.texte_operation("creer", None, champs=base)
        t1 = ag.texte_operation("creer", None, champs=dict(base, prive=True))
        t2 = ag.texte_operation("creer", None, champs=dict(base, prive=True, journee=True))
        self.assertEqual(len({t0, t1, t2}), 3)           # changer l'un des deux change l'empreinte
        self.assertIn('"prive":true', t1)
        self.assertIn('"journee":true', t2)

    def test_engagement_de_creer_inchange(self):
        eng = ag.engagement_requis("creer", champs={"prive": True, "journee": True})
        self.assertEqual(eng["requis"], "oui")

    def test_conflit_traite_comme_une_journee(self):
        v = sa._virtuel(None, {"debut": "2026-10-26T23:00:00Z", "fin": "2026-10-27T23:00:00Z", "journee": True})
        self.assertEqual(v["toute_journee"], 1)
        self.assertEqual(sa._virtuel(None, {"debut": "2026-10-27T08:00:00Z"})["toute_journee"], 0)

    def test_corps_simule_porte_les_champs(self):
        champs = sa._champs({"sujet": "x", "journee": "2026-10-27", "prive": True}, "creer")
        c = sa._requete_prevue("creer", None, None, True, champs)
        self.assertEqual(c["methode"], "POST")
        self.assertTrue(c["corps"]["isAllDay"])
        self.assertEqual(c["corps"]["sensitivity"], "private")


if __name__ == "__main__":
    unittest.main()
