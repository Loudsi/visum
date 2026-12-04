import unittest

from assistant.noyau import regles, temps


def setUpModule():      # ces cas sont écrits pour Paris, quel que soit le fuseau du poste
    temps.configurer("Europe/Paris")


def tearDownModule():
    temps.configurer(None)


class TestExpirationParis(unittest.TestCase):
    def test_sans_fuseau_est_paris_ete(self):
        self.assertEqual(temps.saisie_vers_utc_iso("2026-10-16T16:00"), "2026-10-16T14:00:00Z")

    def test_sans_fuseau_est_paris_hiver(self):
        self.assertEqual(temps.saisie_vers_utc_iso("2026-12-01T16:00"), "2026-12-01T15:00:00Z")

    def test_avec_fuseau_ou_z_inchange(self):
        self.assertEqual(temps.saisie_vers_utc_iso("2026-10-16T16:00:00Z"), "2026-10-16T16:00:00Z")
        self.assertEqual(temps.saisie_vers_utc_iso("2026-10-16T16:00:00+02:00"), "2026-10-16T14:00:00Z")

    def test_illisible(self):
        with self.assertRaises(ValueError):
            temps.saisie_vers_utc_iso("demain")


class TestRegleChangement(unittest.TestCase):
    def regle(self, motif):
        return [{"id": 1, "type": "changement", "motif": motif, "effet": "reveil_immediat"}]

    def msg(self, typ):
        return {"type": typ, "objet": "Weekly", "corps_texte": "x", "auteur_personne_id": 3}

    def test_agenda_annule_ne_vise_que_les_annulations(self):
        r = self.regle("agenda annule")
        self.assertEqual(regles.evaluer_urgence(self.msg("agenda_annule"), r, [])["urgence"], "immediate")
        self.assertEqual(regles.evaluer_urgence(self.msg("agenda_modifie"), r, [])["urgence"], "aucune")

    def test_modifie_ne_vise_que_les_modifications(self):
        r = self.regle("agenda modifié")
        self.assertEqual(regles.evaluer_urgence(self.msg("agenda_modifie"), r, [])["urgence"], "immediate")
        self.assertEqual(regles.evaluer_urgence(self.msg("agenda_annule"), r, [])["urgence"], "aucune")

    def test_motif_general_vise_les_deux(self):
        r = self.regle("*")
        for t in ("agenda_annule", "agenda_modifie"):
            self.assertEqual(regles.evaluer_urgence(self.msg(t), r, [])["urgence"], "immediate")


if __name__ == "__main__":
    unittest.main()
