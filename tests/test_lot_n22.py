"""Lot N22 : agenda au-delà de la fenêtre de 14 jours de la collecte, lecture à la demande. Tests purs."""
import unittest
from unittest import mock

from assistant.connecteurs.m365 import connecteur, graph
from assistant.noyau import agenda as ag
from assistant.noyau import temps


def setUpModule():      # ces cas sont écrits pour Paris, quel que soit le fuseau du poste
    temps.configurer("Europe/Paris")


def tearDownModule():
    temps.configurer(None)


MAINTENANT = "2026-10-21T12:00:00Z"        # mercredi 21/10, 14h Paris : la fenêtre finit le 04/11 à minuit Paris


class TestFenetre(unittest.TestCase):
    def test_hors_fenetre(self):
        fin = ag.fenetre_jours(MAINTENANT, 14)[1]
        self.assertFalse(ag.hors_fenetre_collecte("2026-11-03T10:00:00Z", MAINTENANT))
        self.assertTrue(ag.hors_fenetre_collecte(fin, MAINTENANT))
        self.assertTrue(ag.hors_fenetre_collecte("2026-11-16T13:00:00Z", MAINTENANT))        # le cas réel du 16/11
        self.assertFalse(ag.hors_fenetre_collecte(None, MAINTENANT))

    def test_a_relire(self):
        self.assertTrue(ag.a_relire(None, MAINTENANT))                                  # absent de la base
        dans = {"debut": "2026-10-25T09:00:00Z", "vu_le": "2026-10-01T00:00:00Z"}
        self.assertFalse(ag.a_relire(dans, MAINTENANT))                                  # c'est la collecte qui s'en charge
        loin_frais = {"debut": "2026-11-16T13:00:00Z", "vu_le": "2026-10-21T11:58:00Z"}
        self.assertFalse(ag.a_relire(loin_frais, MAINTENANT))                            # lu il y a 2 min
        loin_perime = {"debut": "2026-11-16T13:00:00Z", "vu_le": "2026-10-21T11:50:00Z"}
        self.assertTrue(ag.a_relire(loin_perime, MAINTENANT))                            # lu il y a 10 min
        self.assertTrue(ag.a_relire({"debut": "2026-11-16T13:00:00Z", "vu_le": None}, MAINTENANT))

    def test_jour_de(self):
        debut, fin = ag.jour_de("2026-11-16T13:00:00Z")      # 14h Paris le 16/11 (hiver : UTC+1)
        self.assertEqual((debut, fin), ("2026-11-15T23:00:00Z", "2026-11-16T23:00:00Z"))


class TestVivants(unittest.TestCase):
    ANCRE = "2026-10-21T12:00:00Z"
    FIN = "2026-11-03T23:00:00Z"

    def evs(self):
        return [{"id": 1, "debut": "2026-10-22T09:00:00Z", "vu_le": "2026-10-21T11:59:00Z"},     # lu à la dernière collecte
                {"id": 2, "debut": "2026-10-23T09:00:00Z", "vu_le": "2026-10-20T08:00:00Z"},     # plus relu : disparu
                {"id": 3, "debut": "2026-11-16T13:00:00Z", "vu_le": "2026-10-19T08:00:00Z"}]     # lointain, lu à la demande

    def test_sans_fenetre_le_lointain_est_tenu_pour_disparu(self):
        self.assertEqual([e["id"] for e in ag.evenements_vivants(self.evs(), self.ANCRE)], [1])

    def test_avec_fenetre_le_lointain_est_conserve(self):
        self.assertEqual([e["id"] for e in ag.evenements_vivants(self.evs(), self.ANCRE, self.FIN)], [1, 3])


class FauxGraph:
    def __init__(self, reponses):
        self.reponses, self.appels = reponses, []

    def obtenir(self, chemin, en_tetes=None, **kw):
        self.appels.append(chemin)
        r = self.reponses[chemin.split("?")[0]]
        if isinstance(r, Exception):
            raise r
        return r

    def pages(self, chemin, max_pages=30, en_tetes=None, **kw):
        self.appels.append(chemin)
        return self.reponses[chemin.split("?")[0]], False

    quoter = staticmethod(graph.quoter)
    urllib_quote = staticmethod(graph.urllib_quote)
    ErreurGraph = graph.ErreurGraph


def brut(gid, uid="UID1"):
    return {"id": gid, "iCalUId": uid, "subject": "Préparation show EHC", "isCancelled": False,
            "start": {"dateTime": "2026-11-16T13:00:00.0000000", "timeZone": "UTC"},
            "end": {"dateTime": "2026-11-16T14:00:00.0000000", "timeZone": "UTC"},
            "lastModifiedDateTime": "2026-10-20T10:00:00Z", "attendees": [], "organizer": {"emailAddress": {"name": "S", "address": "s@x.fr"}}}


class TestConnecteur(unittest.TestCase):
    def test_lecture_par_id(self):
        faux = FauxGraph({"/me/events/GID": brut("GID")})
        with mock.patch.object(connecteur, "graph", faux):
            evs = connecteur.lire_evenement("GID")
        self.assertEqual([e["ref_evenement"] for e in evs], ["GID"])
        self.assertEqual(evs[0]["changement"], "inchange")
        self.assertEqual(len(faux.appels), 1)

    def test_repli_sur_ical_uid(self):
        faux = FauxGraph({"/me/events/UID1": graph.ErreurGraph("404", statut=404), "/me/events": [brut("GID", "UID1")]})
        with mock.patch.object(connecteur, "graph", faux):
            evs = connecteur.lire_evenement("UID1")
        self.assertEqual([e["ref_evenement"] for e in evs], ["GID"])
        self.assertIn("iCalUId%20eq%20'UID1'", faux.appels[1])

    def test_autre_erreur_remontee(self):
        faux = FauxGraph({"/me/events/GID": graph.ErreurGraph("403", statut=403)})
        with mock.patch.object(connecteur, "graph", faux):
            with self.assertRaises(graph.ErreurGraph):
                connecteur.lire_evenement("GID")

    def test_lire_agenda_fenetre(self):
        faux = FauxGraph({"/me/calendarView": [brut("A"), brut("B")]})
        with mock.patch.object(connecteur, "graph", faux):
            evs, tronque = connecteur.lire_agenda("2026-11-15T23:00:00Z", "2026-11-16T23:00:00Z")
        self.assertEqual(len(evs), 2)
        self.assertFalse(tronque)
        self.assertIn("startDateTime=2026-11-15T23:00:00Z&endDateTime=2026-11-16T23:00:00Z", faux.appels[0])

    def test_quote_dans_le_filtre(self):
        self.assertEqual(graph.urllib_quote("A'B C"), "A'B%20C")


if __name__ == "__main__":
    unittest.main()
