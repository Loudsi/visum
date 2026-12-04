"""Tests purs de l'essai du réveil tiré : classement d'une échéance et bilan (ni base, ni réseau)."""
import unittest

from assistant.noyau import tire
from assistant.noyau import temps


def setUpModule():      # ces cas sont écrits pour Paris, quel que soit le fuseau du poste
    temps.configurer("Europe/Paris")


def tearDownModule():
    temps.configurer(None)


DEBUT = "2026-10-30T07:00:00Z"   # 8h Paris


def rv(i, le, pris=None, ok=1, motif="message_entrant"):
    return {"id": i, "le": le, "motif": motif, "notify_ok": ok, "pris_en_compte_le": pris}


class TestClasser(unittest.TestCase):
    def test_rien(self):
        self.assertEqual(tire.classer([], [], DEBUT, "2026-10-30T07:10:00Z")["issue"], "rien")

    def test_vu_par_signe(self):
        r = tire.classer([rv(1, "2026-10-30T07:03:00Z", pris="2026-10-30T07:04:30Z")], [], DEBUT, "2026-10-30T07:10:00Z")
        self.assertEqual(r["issue"], "vu_par_signe")
        self.assertEqual(r["reveils"][0]["vu_apres_s"], 90)

    def test_rate_par_signe_avec_retard(self):
        r = tire.classer([rv(1, "2026-10-30T07:02:00Z", ok=0)], [], DEBUT, "2026-10-30T07:10:00Z")
        self.assertEqual(r["issue"], "rate_par_signe")
        self.assertEqual((r["reveils"][0]["age_s"], r["reveils"][0]["signe_ok"]), (480, 0))

    def test_trop_jeune_attend_l_echeance_suivante(self):
        r = tire.classer([rv(1, "2026-10-30T07:09:00Z")], [], DEBUT, "2026-10-30T07:10:00Z")
        self.assertEqual((r["issue"], r["en_attente"]), ("rien", [1]))

    def test_pris_en_compte_meme_jeune_est_vu(self):
        r = tire.classer([rv(1, "2026-10-30T07:09:30Z", pris="2026-10-30T07:09:50Z")], [], DEBUT, "2026-10-30T07:10:00Z")
        self.assertEqual(r["issue"], "vu_par_signe")

    def test_deja_classe_et_trop_ancien_ignores(self):
        r = tire.classer([rv(1, "2026-10-30T07:02:00Z"), rv(2, "2026-10-30T06:00:00Z")], [1], DEBUT, "2026-10-30T07:10:00Z")
        self.assertEqual((r["issue"], r["reveils"]), ("rien", []))

    def test_pris_apres_l_echeance_reste_rate(self):
        r = tire.classer([rv(1, "2026-10-30T07:02:00Z", pris="2026-10-30T07:11:00Z")], [], DEBUT, "2026-10-30T07:10:00Z")
        self.assertEqual(r["issue"], "rate_par_signe")

    def test_le_plus_grave_l_emporte(self):
        r = tire.classer([rv(1, "2026-10-30T07:02:00Z", pris="2026-10-30T07:03:00Z"), rv(2, "2026-10-30T07:04:00Z")],
                         [], DEBUT, "2026-10-30T07:10:00Z")
        self.assertEqual(r["issue"], "rate_par_signe")

    def test_debut_fenetre(self):
        self.assertEqual(tire.debut_fenetre([], "2026-10-30T07:10:00Z"), "2026-10-30T06:55:00Z")
        self.assertEqual(tire.debut_fenetre([{"le": "2026-10-30T07:00:00Z"}, {"le": "2026-10-30T09:00:00Z"}],
                                            "2026-10-30T10:00:00Z"), "2026-10-30T06:45:00Z")


class TestBilan(unittest.TestCase):
    def test_comptes_ratés_délai_et_trou(self):
        e = [{"le": "2026-10-30T07:00:00Z", "issue": "rien", "reveils": []},
             {"le": "2026-10-30T07:10:00Z", "issue": "vu_par_signe",
              "reveils": [{"id": 1, "motif": "urgent", "issue": "vu_par_signe", "age_s": 300, "signe_ok": 1, "vu_apres_s": 60}]},
             {"le": "2026-10-30T07:50:00Z", "issue": "rate_par_signe",   # 40 min après la précédente : un trou
              "reveils": [{"id": 2, "motif": "titulaire", "issue": "rate_par_signe", "age_s": 400, "signe_ok": 0, "vu_apres_s": None}]}]
        b = tire.bilan(e)
        self.assertEqual(b["par_issue"], {"rien": 1, "vu_par_signe": 1, "rate_par_signe": 1})
        self.assertEqual((b["reveils_vus_par_signe"], b["reveils_rates_par_signe"]), (1, 1))
        self.assertEqual(b["rates"][0]["retard_s"], 400)
        self.assertEqual(b["delai_signe_s"], {"mediane": 60, "max": 60})
        self.assertEqual([t["minutes"] for t in b["trous"]], [40])

    def test_pas_de_trou_entre_deux_jours_ni_hors_creneau(self):
        e = [{"le": "2026-10-30T18:50:00Z", "issue": "rien", "reveils": []},    # 19h50 Paris
             {"le": "2026-11-02T07:00:00Z", "issue": "rien", "reveils": []}]    # lundi 8h
        self.assertEqual(tire.bilan(e)["trous"], [])


if __name__ == "__main__":
    unittest.main()
