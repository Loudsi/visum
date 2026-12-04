"""Lot N20 : Teams chaque minute, mails + agenda à 5 min, recul sur 429. Tests purs."""
import configparser
import unittest
from unittest import mock

from assistant import collecte, services_collecte
from assistant.connecteurs.m365 import connecteur, graph


class TestGenreEtCurseurs(unittest.TestCase):
    def test_genre(self):
        self.assertEqual(collecte.genre_passe({"seulement_teams": True}), "teams")
        self.assertEqual(collecte.genre_passe({"seulement_notes": True}), "notes")
        self.assertEqual(collecte.genre_passe({"sans_teams": True}), "mails")
        self.assertEqual(collecte.genre_passe({}), "complete")
        self.assertEqual(collecte.genre_passe(None), "complete")

    def test_etiquette(self):
        self.assertEqual(collecte.etiquette_passe("m365", "teams"), "m365:teams")
        self.assertEqual(collecte.etiquette_passe("m365", "notes"), "m365:teams")
        self.assertEqual(collecte.etiquette_passe("m365", "mails"), "m365")

    def test_fusion_ne_touche_que_les_sections_ecrites(self):
        en_base = {"v": 1, "mails_vus": ["m2"], "chats": {"c": ["d1", "i1"]}, "agenda": {"e": "s2"}, "limites_signalees": ["a"]}
        lu_au_depart = {"v": 1, "mails_vus": ["m1"], "chats": {"c": ["d0", "i0"]}, "agenda": {"e": "s1"}, "limites_signalees": ["b"]}
        # la passe Teams a démarré avec les anciens mails_vus : ils ne doivent pas écraser ceux d'une passe mails plus rapide
        nouveau = dict(lu_au_depart, chats={"c": ["d2", "i2"]})
        r = collecte.fusion_curseurs(en_base, nouveau, collecte.SECTIONS_CURSEURS["teams"])
        self.assertEqual(r["chats"], {"c": ["d2", "i2"]})
        self.assertEqual(r["mails_vus"], ["m2"])
        self.assertEqual(r["agenda"], {"e": "s2"})
        self.assertEqual(sorted(r["limites_signalees"]), ["a", "b"])

    def test_fusion_mails_ne_touche_pas_teams(self):
        en_base = {"mails_vus": ["m1"], "chats": {"c": ["d9", "i9"]}, "notes": {"48:notes": ["d", "i"]}}
        nouveau = {"mails_vus": ["m1", "m2"], "chats": {"c": ["vieux", "i"]}, "notes": {}}
        r = collecte.fusion_curseurs(en_base, nouveau, collecte.SECTIONS_CURSEURS["mails"])
        self.assertEqual(r["mails_vus"], ["m1", "m2"])
        self.assertEqual(r["chats"], {"c": ["d9", "i9"]})
        self.assertEqual(r["notes"], {"48:notes": ["d", "i"]})

    def test_fusion_sans_section_reussie_garde_l_existant(self):
        r = collecte.fusion_curseurs({"chats": {"c": 1}}, {"v": 1}, ("chats",))
        self.assertEqual(r["chats"], {"c": 1})


class TestRecul(unittest.TestCase):
    def test_recul_double_et_plafonne(self):
        self.assertEqual(collecte.recul_apres_429(0, None), (120, 120))
        self.assertEqual(collecte.recul_apres_429(120, None), (240, 240))
        self.assertEqual(collecte.recul_apres_429(480, None), (900, 900))
        self.assertEqual(collecte.recul_apres_429(900, None), (900, 900))

    def test_pause_jamais_sous_le_retry_after(self):
        self.assertEqual(collecte.recul_apres_429(0, 300), (120, 300))
        self.assertEqual(collecte.recul_apres_429(0, 30.2), (120, 120))

    def test_pause_en_cours(self):
        self.assertEqual(collecte.pause_en_cours(None, "2026-10-19T12:00:00Z"), 0)
        self.assertEqual(collecte.pause_en_cours("", "2026-10-19T12:00:00Z"), 0)
        self.assertEqual(collecte.pause_en_cours("2026-10-19T12:02:00Z", "2026-10-19T12:00:00Z"), 121)
        self.assertEqual(collecte.pause_en_cours("2026-10-19T12:02:00Z", "2026-10-19T12:02:00Z"), 0)
        self.assertEqual(collecte.pause_en_cours("2026-10-19T12:02:00Z", "2026-10-19T12:05:00Z"), 0)

    def test_sante_teams_exige_cinq_echecs(self):
        echecs = ["ECHEC : x"] * 4 + [None]
        self.assertEqual(collecte.echecs_sante("teams", echecs), 0)
        self.assertEqual(collecte.echecs_sante("mails", echecs), 4)
        self.assertEqual(collecte.echecs_sante("teams", ["ECHEC : x"] * 5 + [None]), 5)


class TestVoieTeams(unittest.TestCase):
    def conf(self, notes="48:notes", hors="1"):
        c = configparser.ConfigParser()
        c.read_dict({"collecte": {"notes_hors_creneau": hors, "chats_notes": notes}})
        return c

    def test_dans_le_creneau_ou_force(self):
        self.assertEqual(services_collecte.voie_teams(self.conf(), True, False, 7), "teams")
        self.assertEqual(services_collecte.voie_teams(self.conf(), False, True, 7), "teams")

    def test_hors_creneau_notes_une_minute_sur_cinq(self):
        self.assertEqual(services_collecte.voie_teams(self.conf(), False, False, 10), "notes")
        self.assertEqual(services_collecte.voie_teams(self.conf(), False, False, 11), "rien")

    def test_hors_creneau_sans_chat_de_notes(self):
        self.assertEqual(services_collecte.voie_teams(self.conf(notes=""), False, False, 10), "rien")
        self.assertEqual(services_collecte.voie_teams(self.conf(hors="0"), False, False, 10), "rien")


class TestGraph429(unittest.TestCase):
    def appeler(self, *reponses, methode="GET"):
        appels = []
        suite = list(reponses)

        def ouvrir(m, url, entetes, corps):
            appels.append(m)
            return suite.pop(0)
        pauses = []
        graph.reinitialiser_statistiques()
        with mock.patch.object(graph.auth, "jeton_acces", return_value="j"):
            r = graph.appeler(methode, "/x", dormir=pauses.append, ouvrir=ouvrir)
        return r, appels, pauses

    def test_lecture_429_court_rejoue_une_seule_fois(self):
        r, appels, pauses = self.appeler((429, {"Retry-After": "2"}, b"{}"), (429, {"Retry-After": "2"}, b"{}"),
                                         (200, {}, b"{}"))
        self.assertEqual(appels, ["GET", "GET"])        # n'insiste pas : 2 appels, pas 3
        self.assertEqual(r[0], 429)
        self.assertEqual(pauses, [2.0])

    def test_lecture_429_long_ne_patiente_pas(self):
        r, appels, pauses = self.appeler((429, {"Retry-After": "60"}, b"{}"), (200, {}, b"{}"))
        self.assertEqual(appels, ["GET"])
        self.assertEqual(pauses, [])
        self.assertEqual(graph.statistiques()["retry_after_max_s"], 60.0)

    def test_ecriture_429_rejouee_comme_avant(self):
        r, appels, _ = self.appeler((429, {"Retry-After": "1"}, b"{}"), (201, {}, b"{}"), methode="POST")
        self.assertEqual(appels, ["POST", "POST"])
        self.assertEqual(r[0], 201)

    def test_statistiques_comptent_les_appels(self):
        self.appeler((429, {"Retry-After": "1"}, b"{}"), (200, {}, b"{}"))
        s = graph.statistiques()
        self.assertEqual((s["appels"], s["http_429"], s["par_statut"]), (2, 1, {429: 1, 200: 1}))


class TestSectionsConnecteur(unittest.TestCase):
    """`collecter` ne lit que les sections de son genre (aucun appel Graph réel : tout est remplacé)."""

    def lancer(self, options):
        lues = []

        def faux(nom):
            return lambda *a, **k: lues.append(nom) or False
        with mock.patch.object(connecteur, "moi", return_value={}), \
                mock.patch.object(connecteur, "_collecter_mails", faux("mails")), \
                mock.patch.object(connecteur, "_collecter_agenda", faux("agenda")), \
                mock.patch.object(connecteur, "_collecter_chats", faux("chats")), \
                mock.patch.object(connecteur, "_collecter_notes", faux("notes")):
            connecteur.collecter({"v": 1}, options)
        return lues

    def test_teams(self):
        self.assertEqual(self.lancer({"seulement_teams": True, "chats_notes": ["48:notes"]}), ["chats", "notes"])
        self.assertEqual(self.lancer({"seulement_teams": True}), ["chats"])

    def test_mails_et_agenda(self):
        self.assertEqual(self.lancer({"sans_teams": True, "chats_notes": ["48:notes"]}), ["mails", "agenda"])

    def test_notes_seules(self):
        self.assertEqual(self.lancer({"seulement_notes": True, "chats_notes": ["48:notes"]}), ["notes"])


if __name__ == "__main__":
    unittest.main()
