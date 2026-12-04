"""Tests purs de la collecte : décisions seulement (ni base, ni réseau, ni disque)."""
import unittest
from datetime import datetime, timezone

from assistant import collecte, sauvegarde


class TestNature(unittest.TestCase):
    def test_machines(self):
        self.assertEqual(collecte.nature_auteur("Microsoft Teams", "noreply@email.teams.microsoft.com"), "machine")
        self.assertEqual(collecte.nature_auteur("Jira", "jira@x.fr")[:1], "h")
        self.assertEqual(collecte.nature_auteur("GitHub", "notifications@github.com"), "machine")
        self.assertEqual(collecte.nature_auteur("Do Not Reply", "do-not-reply@sncf.fr"), "machine")

    def test_application_teams_sans_identifiant(self):
        self.assertEqual(collecte.nature_auteur("Bot interne", None, None), "machine")

    def test_humain(self):
        self.assertEqual(collecte.nature_auteur("Jean Kervadec", "jean.kervadec@exemple.fr"), "humain")
        self.assertEqual(collecte.nature_auteur("Jean Kervadec", None, "aad-1"), "humain")


class TestSujetACadrer(unittest.TestCase):
    def test_urgence_aucune_jamais(self):
        self.assertFalse(collecte.est_sujet_a_cadrer("aucune", "humain", True, True))

    def test_humain_inconnu(self):
        self.assertTrue(collecte.est_sujet_a_cadrer("point", "humain", True, False))

    def test_canal_sans_rattachement(self):
        self.assertTrue(collecte.est_sujet_a_cadrer("immediate", "humain", False, True))

    def test_connu_et_rattache(self):
        self.assertFalse(collecte.est_sujet_a_cadrer("immediate", "humain", False, False))

    def test_machine_jamais(self):
        self.assertFalse(collecte.est_sujet_a_cadrer("immediate", "machine", True, True))


class TestTypes(unittest.TestCase):
    def test_type_pour_urgence(self):
        self.assertEqual(collecte.type_pour_urgence("conversation_mail"), "mail")
        self.assertEqual(collecte.type_pour_urgence("chat_1a1"), "chat")

    def test_type_evenement(self):
        self.assertEqual(collecte.type_evenement(True, "modifie"), "agenda_annule")
        self.assertEqual(collecte.type_evenement(False, "nouveau"), "agenda_nouveau")
        self.assertEqual(collecte.type_evenement(False, "modifie"), "agenda_modifie")


class TestConversation(unittest.TestCase):
    NOW = "2026-10-16T10:00:00Z"

    def test_chats_chauds(self):
        canaux = [
            {"ref_externe": "a", "type": "chat_1a1", "chaud_jusqu_a": "2026-10-16T10:05:00Z"},
            {"ref_externe": "b", "type": "chat_groupe", "chaud_jusqu_a": "2026-10-16T09:59:59Z"},
            {"ref_externe": "c", "type": "conversation_mail", "chaud_jusqu_a": "2026-10-16T10:30:00Z"},
            {"ref_externe": "d", "type": "chat_1a1", "chaud_jusqu_a": None},
        ]
        self.assertEqual(collecte.chats_chauds(canaux, self.NOW), ["a"])

    def test_continuer_boucle(self):
        self.assertTrue(collecte.continuer_boucle(0, ["a"], 15))
        self.assertFalse(collecte.continuer_boucle(0, [], 15))
        self.assertFalse(collecte.continuer_boucle(0, ["a"], 15, en_creneau=False))
        self.assertFalse(collecte.continuer_boucle(271, ["a"], 15))      # le tour suivant dépasserait 285 s
        self.assertTrue(collecte.continuer_boucle(269, ["a"], 15))
        self.assertEqual(collecte.DUREE_BOUCLE_MAX_S, 285)


class TestSigne(unittest.TestCase):
    def test_premier_signe(self):
        self.assertTrue(collecte.doit_signer(None, "2026-10-16T10:00:00Z", 0))

    def test_pas_avant_dix_minutes(self):
        self.assertFalse(collecte.doit_signer("2026-10-16T09:55:00Z", "2026-10-16T10:00:00Z", 0))
        self.assertTrue(collecte.doit_signer("2026-10-16T09:49:59Z", "2026-10-16T10:00:00Z", 0))

    def test_trois_echecs_arretent(self):
        self.assertFalse(collecte.doit_signer("2026-10-16T08:00:00Z", "2026-10-16T10:00:00Z", 3))
        self.assertTrue(collecte.doit_signer("2026-10-16T08:00:00Z", "2026-10-16T10:00:00Z", 2))

    def test_echecs_en_tete(self):
        self.assertEqual(collecte.echecs_en_tete(["ECHEC : x", "ECHEC : y", None, "ECHEC : z"]), 2)
        self.assertEqual(collecte.echecs_en_tete([None, "ECHEC : x"]), 0)
        self.assertEqual(collecte.echecs_en_tete(["avertissements : a"]), 0)

    def test_motif_principal(self):
        self.assertEqual(collecte.motif_principal(["point", "urgent", "sante"]), "urgent")
        self.assertEqual(collecte.motif_principal(["sante", "sujet_a_cadrer"]), "sujet_a_cadrer")


class TestSauvegarde(unittest.TestCase):
    def test_nom(self):
        self.assertEqual(sauvegarde.nom_sauvegarde(datetime(2026, 10, 17, 1, 30, tzinfo=timezone.utc)),
                         "assistant-20261017-0130.db")

    def test_rotation_garde_les_cinq_dernieres(self):
        noms = ["assistant-2026101%d-0130.db" % d for d in range(1, 8)] + ["autre.txt", "assistant-20261018-0130.db.tmp"]
        self.assertEqual(sauvegarde.a_supprimer(noms), ["assistant-20261011-0130.db", "assistant-20261012-0130.db"])
        self.assertEqual(sauvegarde.a_supprimer(noms[:3]), [])


if __name__ == "__main__":
    unittest.main()
