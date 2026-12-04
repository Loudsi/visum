"""Lot N8 : qui a écrit un message (fonctions pures, instantanées)."""
import unittest

from assistant import collecte
from assistant.noyau import emetteur as em, schema

LOG = ("2026-10-16 10:00:00Z\tteams\tGaspard Quillon\tfil 10 msg 41\t120 car.\n"
       "2026-10-16 11:00:00Z\tteams-canal-auto\tCanal automatique - questions de test\tfil 10 msg 42\t50 car.\n"
       "2026-10-16 12:00:00Z\tteams-notes\t48:notes (Camille)\tnotes 1\t10 car.\n"
       "2026-10-16 13:00:00Z\tmail\tquillon\tx\t1 car.\n"
       "ligne illisible\n")


def msg(**k):
    base = {"ref_message": "g1", "corps_texte": "Bonjour", "recu_le": "2026-10-16T10:01:00Z", "de_titulaire": True}
    base.update(k)
    return base


class TestDecider(unittest.TestCase):
    def setUp(self):
        self.log = em.lire_ecritures(LOG)

    def test_lecture_du_journal(self):
        self.assertEqual([e["type"] for e in self.log], ["teams", "teams-canal-auto"])

    def test_id_d_envoi(self):
        self.assertEqual(collecte.decider_emetteur(msg(), {"g1"}), "assistant")
        self.assertEqual(collecte.decider_emetteur(msg(de_titulaire=False), {"g1"}), "assistant")

    def test_marque(self):
        self.assertEqual(collecte.decider_emetteur(msg(corps_texte="  🤖 Assistant\nSalut"), set()), "assistant")

    def test_marque_citee_par_un_tiers(self):
        self.assertEqual(collecte.decider_emetteur(msg(corps_texte="🤖 Assistant x", de_titulaire=False), set()), "autrui")

    def test_presume_dans_la_fenetre(self):
        d = collecte.decider_emetteur(msg(), set(), ecritures=self.log, titre_canal="GASPARD QUILLON")
        self.assertEqual(d, "assistant_presume")

    def test_hors_fenetre(self):
        m = msg(recu_le="2026-10-16T10:03:01Z")
        self.assertEqual(collecte.decider_emetteur(m, set(), ecritures=self.log, titre_canal="GASPARD QUILLON"), "titulaire")
        m = msg(recu_le="2026-10-16T10:03:00Z")
        self.assertEqual(collecte.decider_emetteur(m, set(), ecritures=self.log, titre_canal="GASPARD QUILLON"),
                         "assistant_presume")

    def test_autre_canal(self):
        self.assertEqual(collecte.decider_emetteur(msg(), set(), ecritures=self.log, titre_canal="MATHIEU VALMONT"), "titulaire")
        self.assertEqual(collecte.decider_emetteur(msg(), set(), ecritures=self.log, titre_canal=None), "titulaire")

    def test_canal_automatique(self):
        m = msg(recu_le="2026-10-16T11:02:00Z")
        t = "Canal automatique - questions de test"
        self.assertEqual(collecte.decider_emetteur(m, set(), ecritures=self.log, titre_canal=t), "assistant_presume")

    def test_autrui(self):
        self.assertEqual(collecte.decider_emetteur(msg(de_titulaire=False), set(), ecritures=self.log,
                                                   titre_canal="GASPARD QUILLON"), "autrui")

    def test_titulaire(self):
        self.assertEqual(collecte.decider_emetteur(msg(), set()), "titulaire")

    def test_notes_et_mail_hors_critere(self):
        # ni teams-notes ni mail ne rendent un message présumé
        m = msg(recu_le="2026-10-16T12:00:30Z")
        self.assertEqual(collecte.decider_emetteur(m, set(), ecritures=self.log, titre_canal="48:notes Camille"), "titulaire")


class TestAffichage(unittest.TestCase):
    def test_etiquettes(self):
        self.assertEqual(em.auteur_affiche({"emetteur": "assistant", "auteur_nom": "Camille Lemaire", "de_titulaire": 1}), "[agent]")
        self.assertEqual(em.auteur_affiche({"emetteur": "assistant_presume", "de_titulaire": 1}), "[agent]")
        self.assertEqual(em.auteur_affiche({"emetteur": "titulaire", "de_titulaire": 1}), "Le titulaire")
        self.assertEqual(em.auteur_affiche({"emetteur": None, "de_titulaire": 1}), "Le titulaire")
        self.assertEqual(em.auteur_affiche({"emetteur": "autrui", "auteur_nom": "Jean"}), "Jean")

    def test_est_de_titulaire(self):
        self.assertFalse(em.est_de_titulaire({"emetteur": "assistant_presume", "de_titulaire": 1}))
        self.assertTrue(em.est_de_titulaire({"emetteur": None, "de_titulaire": 1}))
        self.assertTrue(em.est_de_titulaire({"emetteur": "titulaire", "de_titulaire": 0}))


@unittest.skipIf(len(schema.MIGRATIONS) == 1, "squashed public schema")
class TestMigration(unittest.TestCase):
    def test_migration_8(self):
        sql = schema.MIGRATIONS[8]
        self.assertIn("ADD COLUMN emetteur", sql)
        for v in [v for v in em.VALEURS if v != "titulaire"]:     # sa valeur d'origine est renommée par la migration 20
            self.assertIn("'%s'" % v, sql)
        self.assertGreaterEqual(sorted(schema.MIGRATIONS)[-1], 8)


if __name__ == "__main__":
    unittest.main()
