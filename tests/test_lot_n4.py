"""Lot N4 : une lecture ne change jamais l'état. Tests purs (aucune base) : clé de point et garde statique des
fonctions de lecture contre les écritures cachées. La preuve sur données réelles est l'empreinte de base
(voir le README, section Utiliser)."""
import inspect
import unittest

from assistant import services_envoi as se
from assistant import services_etat as sa
from assistant import services_regles as sr
from assistant.noyau import temps


def setUpModule():      # ces cas sont écrits pour Paris, quel que soit le fuseau du poste
    temps.configurer("Europe/Paris")


def tearDownModule():
    temps.configurer(None)


ECRITURES = ("depot.modifier", "depot.inserer", "depot.lier", "depot.ajouter_etat", "depot.transaction", "depot.poser_",
             "expirer_echus", "expirer_mandats_echus", "_poser_curseur", "clore_point", "con.execute(\"INSERT",
             "con.execute(\"UPDATE", "con.execute(\"DELETE")

LECTURES = [sa.etat, sa.reveil_lister, sa.a_traiter, sa.message_voir, sa.message_chercher, sa.contexte_message,
            sa.contexte_personne, sa.contexte_dossier, sa.mode_message, sa._messages_resumes,
            sr.cmd_mode_voir, sr.cmd_mode_matrice, sr.cmd_mandat_lister, sr.cmd_mandat_suggestions,
            sr.cmd_urgence_lister, sr.cmd_auto_etat, sr.cmd_phase_voir, sr.cmd_parole_lister,
            se.cmd_candidats]


class TestLecturePure(unittest.TestCase):
    def test_pas_d_ecriture_dans_les_lectures(self):
        for f in LECTURES:
            src = inspect.getsource(f)
            for motif in ECRITURES:
                self.assertNotIn(motif, src, "%s contient %r" % (f.__name__, motif))

    def test_cle_de_point_est_le_jour_de_paris(self):
        # 22:30 UTC le 15/10 = 00:30 Paris le 16/10 (heure d'été)
        self.assertEqual(sa.cle_point("17h", "2026-10-15T22:30:00Z"), "2026-10-16 17h")
        self.assertEqual(sa.cle_point("8h", "2026-10-16T06:05:00Z"), "2026-10-16 8h")
        self.assertNotEqual(sa.cle_point("8h", "2026-10-16T06:05:00Z"), sa.cle_point("13h", "2026-10-16T06:05:00Z"))


if __name__ == "__main__":
    unittest.main()
