"""Tests purs des correctifs de la relecture critique (envoi unique, POST sans rejeu, paroles liées, rattachement,
curseurs). Ni base, ni réseau : `ouvrir` et le jeton sont remplacés."""
import unittest
from unittest import mock

from assistant import collecte, paroles, services_envoi as se
from assistant.connecteurs.m365 import graph
from assistant.erreurs import ErreurExterne


class FauxOuvrir:
    def __init__(self, *reponses):
        self.reponses, self.appels = list(reponses), []

    def __call__(self, methode, url, entetes, corps):
        self.appels.append(methode)
        r = self.reponses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def rep(statut, corps=b"{}", entetes=None):
    return statut, entetes or {}, corps


class TestGraphPost(unittest.TestCase):
    def appeler(self, methode, *reponses):
        ouvrir = FauxOuvrir(*reponses)
        with mock.patch.object(graph.auth, "jeton_acces", return_value="jeton"):
            try:
                r = graph.appeler(methode, "/x", corps={"a": 1} if methode != "GET" else None,
                                  dormir=lambda s: None, ouvrir=ouvrir)
            except Exception as e:
                return e, ouvrir.appels
        return r, ouvrir.appels

    def test_post_5xx_jamais_rejoue(self):
        for statut in (500, 502, 503, 504):
            r, appels = self.appeler("POST", rep(statut), rep(200))
            self.assertEqual(appels, ["POST"])
            self.assertEqual(r[0], statut)

    def test_get_5xx_rejoue(self):
        r, appels = self.appeler("GET", rep(503), rep(200))
        self.assertEqual(appels, ["GET", "GET"])
        self.assertEqual(r[0], 200)

    def test_post_429_rejoue_avec_retry_after(self):
        r, appels = self.appeler("POST", rep(429, entetes={"Retry-After": "1"}), rep(201))
        self.assertEqual(appels, ["POST", "POST"])
        self.assertEqual(r[0], 201)

    def test_patch_5xx_jamais_rejoue(self):
        r, appels = self.appeler("PATCH", rep(503), rep(204))
        self.assertEqual(appels, ["PATCH"])

    def test_post_401_renouvelle_une_fois(self):
        ouvrir = FauxOuvrir(rep(401), rep(200))
        with mock.patch.object(graph.auth, "jeton_acces", return_value="j") as j:
            graph.appeler("POST", "/x", corps={}, dormir=lambda s: None, ouvrir=ouvrir)
        self.assertEqual(ouvrir.appels, ["POST", "POST"])
        self.assertTrue(any(c.kwargs.get("forcer") for c in j.call_args_list))

    def test_timeout_post_incertain(self):
        r, appels = self.appeler("POST", graph.ErreurGraph("réseau : délai dépassé"), rep(200))
        self.assertIsInstance(r, graph.ErreurEnvoiIncertain)
        self.assertIn("incertain", str(r))
        self.assertEqual(appels, ["POST"])

    def test_echec_avant_envoi_reste_certain(self):
        e = graph.ErreurGraph("réseau : refusé")
        e.avant_envoi = True
        r, _ = self.appeler("POST", e)
        self.assertNotIsInstance(r, graph.ErreurEnvoiIncertain)
        self.assertIsInstance(r, graph.ErreurGraph)

    def test_timeout_get_reste_erreur_graph(self):
        r, _ = self.appeler("GET", graph.ErreurGraph("réseau : délai dépassé"))
        self.assertNotIsInstance(r, graph.ErreurEnvoiIncertain)

    def test_poster_5xx_leve_incertain(self):
        with mock.patch.object(graph, "appeler", return_value=(503, {})):
            with self.assertRaises(graph.ErreurEnvoiIncertain):
                graph.poster("/x", {})

    def test_poster_4xx_erreur_certaine(self):
        with mock.patch.object(graph, "appeler", return_value=(403, {"error": {"code": "Forbidden"}})):
            with self.assertRaises(graph.ErreurGraph) as c:
                graph.poster("/x", {})
        self.assertNotIsInstance(c.exception, graph.ErreurEnvoiIncertain)
        self.assertEqual(c.exception.statut, 403)


class TestEchecEnvoi(unittest.TestCase):
    def test_classement(self):
        self.assertFalse(se.echec_certain(graph.ErreurEnvoiIncertain("x")))
        self.assertFalse(se.echec_certain(graph.ErreurGraph("5xx", statut=502)))
        self.assertFalse(se.echec_certain(RuntimeError("inconnu")))
        self.assertTrue(se.echec_certain(graph.ErreurGraph("refus", statut=403)))
        self.assertTrue(se.echec_certain(graph.ErreurGraph("réseau avant envoi")))
        self.assertTrue(se.echec_certain(ErreurExterne("HTTP 400")))

    def test_refus_reservation(self):
        r = se.refus_reservation({"id": 4, "ref_message": None, "http": None, "le": "t"})
        self.assertEqual(r["code"], "envoi_deja_reserve")
        self.assertIn("INCERTAIN", r["raison"])
        r = se.refus_reservation({"id": 4, "ref_message": "g", "http": 201, "le": "t"})
        self.assertIn("déjà été envoyée", r["raison"])
        self.assertNotIn("INCERTAIN", r["raison"])


class TestParolesLiees(unittest.TestCase):
    P = {"canal_fil": 10, "canal_msg": 120}

    def codes(self, r):
        return [x["code"] for x in r]

    def test_posterieure_au_fil_de_titulaire(self):
        self.assertEqual(paroles.refus_liaison_decision(self.P, "10", 100, False), [])

    def test_anterieure_ou_egale(self):
        self.assertEqual(self.codes(paroles.refus_liaison_decision(self.P, "10", 120, False)), ["parole_anterieure"])
        self.assertEqual(self.codes(paroles.refus_liaison_decision(self.P, "10", 150, False)), ["parole_anterieure"])

    def test_hors_fil(self):
        self.assertEqual(self.codes(paroles.refus_liaison_decision({"canal_fil": 7, "canal_msg": 999}, "10", 100, False)),
                         ["parole_hors_fil"])

    def test_deja_utilisee(self):
        self.assertEqual(self.codes(paroles.refus_liaison_decision(self.P, "10", 100, True)), ["parole_deja_utilisee"])

    def test_sans_question_bridge_toute_parole_verifiee_non_reutilisee(self):
        self.assertEqual(paroles.refus_liaison_decision({"canal_fil": 7, "canal_msg": 1}, "10", None, False), [])
        self.assertEqual(self.codes(paroles.refus_liaison_decision(self.P, "10", None, True)),
                         ["parole_deja_utilisee"])

    def test_surcharge(self):
        self.assertEqual(paroles.refus_liaison_surcharge(self.P, "10", False), [])
        self.assertEqual(self.codes(paroles.refus_liaison_surcharge({"canal_fil": 7, "canal_msg": 1}, "10", True)),
                         ["parole_hors_fil", "parole_deja_utilisee"])


class TestSurchargeGarde(unittest.TestCase):
    def test_ninja_interdit_dans_canal_garde(self):
        for t in ("terme_interdit", "membres_exacts"):
            choisie, refus, pid = se.surcharge_marque(None, None, {"marque": "ninja", "parole": "fil 10 msg 49"},
                                                      "marquee", {t})
            self.assertEqual([r["code"] for r in refus], ["marque_imposee"])
            self.assertIsNone(pid)

    def test_marquee_toujours_libre_dans_canal_garde(self):
        self.assertEqual(se.surcharge_marque(None, None, {"marque": "marquee"}, "ninja", {"membres_exacts"}),
                         ("marquee", [], None))


class TestRattachementAuteur(unittest.TestCase):
    d = staticmethod(collecte.decider_rattachement)

    def test_identite_prime(self):
        self.assertEqual(self.d("conversation_mail", 5, False, set()), ("identite", 5))
        self.assertEqual(self.d("chat_1a1", 5, True, {9}), ("identite", 5))

    def test_mail_jamais_par_nom(self):
        self.assertEqual(self.d("conversation_mail", None, False, {9}), ("creer", None))
        self.assertEqual(self.d(None, None, False, {9}), ("creer", None))

    def test_teams_nom_exact_unique(self):
        self.assertEqual(self.d("chat_groupe", None, False, {9}), ("nom", 9))

    def test_teams_aad_connu_ou_ambigu_ou_inconnu(self):
        self.assertEqual(self.d("chat_1a1", None, True, {9}), ("creer", None))
        self.assertEqual(self.d("chat_1a1", None, False, {9, 10}), ("creer", None))
        self.assertEqual(self.d("chat_1a1", None, False, set()), ("creer", None))


class TestCurseursApresErreurs(unittest.TestCase):
    anciens = {"chats": {"c1": ["d0", "m0"]}, "mails_vus": ["a"], "agenda": {"e1": "s0"}}
    nouveaux = {"chats": {"c1": ["d1", "m1"], "c2": ["d2", "m2"]}, "mails_vus": ["b", "a"],
                "agenda": {"e1": "s1", "e2": "s2"}}

    def test_chat_en_erreur_garde_l_ancien(self):
        r = collecte.curseurs_apres_erreurs(self.anciens, self.nouveaux, {"c1"}, set(), set())
        self.assertEqual(r["chats"], {"c1": ["d0", "m0"], "c2": ["d2", "m2"]})

    def test_chat_nouveau_en_erreur_disparait(self):
        r = collecte.curseurs_apres_erreurs(self.anciens, self.nouveaux, {"c2"}, set(), set())
        self.assertEqual(r["chats"], {"c1": ["d1", "m1"]})

    def test_mail_et_evenement(self):
        r = collecte.curseurs_apres_erreurs(self.anciens, self.nouveaux, set(), {"b"}, {"e1", "e2"})
        self.assertEqual(r["mails_vus"], ["a"])
        self.assertEqual(r["agenda"], {"e1": "s0"})

    def test_aucune_erreur_inchange_et_sans_effet_de_bord(self):
        r = collecte.curseurs_apres_erreurs(self.anciens, self.nouveaux, set(), set(), set())
        self.assertEqual(r, self.nouveaux)
        collecte.curseurs_apres_erreurs(self.anciens, self.nouveaux, {"c1"}, {"b"}, {"e1"})
        self.assertEqual(self.nouveaux["chats"]["c1"], ["d1", "m1"])


if __name__ == "__main__":
    unittest.main()
