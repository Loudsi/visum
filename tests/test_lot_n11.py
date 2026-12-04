"""Tests purs du lot N11 (membres de chat rattachés, repli de l'interlocuteur d'un 1-à-1) : ni base, ni réseau."""
import unittest

from assistant.noyau import inventaire as inv
from assistant.noyau import membres

TITULAIRE = 1


def msg(i, canal, emetteur, auteur=None, type_="chat_1a1"):
    return {"id": i, "canal_id": canal, "canal_type": type_, "auteur_personne_id": auteur, "emetteur": emetteur,
            "de_titulaire": int(emetteur == "titulaire"), "recu_le": "2026-10-%02dT10:00:00Z" % (i % 28 + 1), "sujet_id": None,
            "dossier_id": None}


class TestRepli(unittest.TestCase):
    def test_auteur_unique(self):
        self.assertEqual(membres.decider_repli([7, 7, None], TITULAIRE), ("ok", 7))

    def test_titulaire_et_inconnu_ignores(self):
        self.assertEqual(membres.decider_repli([TITULAIRE, None], TITULAIRE), ("refus", "aucun_auteur_autrui"))

    def test_plusieurs_auteurs(self):
        self.assertEqual(membres.decider_repli([7, 8], TITULAIRE), ("refus", "plusieurs_auteurs"))

    def test_plusieurs_membres_libres(self):
        self.assertEqual(membres.decider_repli([7], TITULAIRE, (), 2), ("refus", "plusieurs_membres_libres"))

    def test_auteur_deja_rattache_a_un_autre_membre(self):
        self.assertEqual(membres.decider_repli([7], TITULAIRE, {7}), ("refus", "auteur_deja_membre"))


class TestInventaireRepli(unittest.TestCase):
    def test_membre_non_rattache_compte_par_repli(self):
        ms = [msg(1, 10, "titulaire"), msg(2, 10, "titulaire"), msg(3, 10, "autrui", 7)]
        reste = {}
        r = inv.agreger(ms, {}, {10: []}, TITULAIRE, {10: 1}, reste)
        self.assertEqual(r[7]["envoye"]["chat_1a1"], 2)
        self.assertEqual(r[7]["recu"]["chat_1a1"], 1)
        self.assertEqual(reste, {})

    def test_membre_rattache_prime_sur_le_repli(self):
        ms = [msg(1, 10, "titulaire"), msg(3, 10, "autrui", 7)]
        r = inv.agreger(ms, {}, {10: [TITULAIRE, 9]}, TITULAIRE, {}, {})
        self.assertEqual(r[9]["envoye"]["chat_1a1"], 1)
        self.assertEqual(r[7]["envoye"]["chat_1a1"], 0)

    def test_plusieurs_auteurs_non_rattache(self):
        ms = [msg(1, 10, "titulaire"), msg(3, 10, "autrui", 7), msg(4, 10, "autrui", 8)]
        reste = {}
        r = inv.agreger(ms, {}, {}, TITULAIRE, {}, reste)
        self.assertEqual(r[7]["envoye"]["chat_1a1"], 0)
        self.assertEqual(reste, {10: {"messages": 1, "raison": "plusieurs_auteurs"}})

    def test_aucun_auteur_non_rattache(self):
        reste = {}
        inv.agreger([msg(1, 10, "titulaire")], {}, {10: [TITULAIRE]}, TITULAIRE, {}, reste)
        self.assertEqual(reste[10]["raison"], "aucun_auteur_autrui")

    def test_homonyme_de_titulaire_pas_confondu(self):
        # Dominique Lemaire (personne 5) écrit : c'est un `autrui`, pas Camille ; ses messages et ceux de Camille restent distincts
        ms = [msg(1, 10, "titulaire"), msg(2, 10, "autrui", 5)]
        r = inv.agreger(ms, {}, {10: []}, TITULAIRE, {10: 1}, {})
        self.assertEqual((r[5]["envoye"]["chat_1a1"], r[5]["recu"]["chat_1a1"]), (1, 1))
        self.assertNotIn(TITULAIRE, r)

    def test_groupe_inchange(self):
        ms = [msg(1, 20, "titulaire", type_="chat_groupe")]
        r = inv.agreger(ms, {}, {20: [TITULAIRE, 3, 4]}, TITULAIRE)
        self.assertEqual((r[3]["envoye_groupes"], r[4]["envoye_groupes"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
