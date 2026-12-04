"""Tests purs d' : créer une réunion avec des invités et un lien Teams (`agenda reunion`).

Ni base, ni réseau, ni disque. Demande du titulaire : « j'aimerais même être capable d'inviter du
monde ». Une opération DISTINCTE du bloc : participants explicites, lien Teams, objet sans marque, pre-flight, engagement.
"""
import contextlib
import io
import unittest

from assistant import cli, services_agenda as sa
from assistant.connecteurs.m365 import analyse
from assistant.erreurs import ErreurUsage
from assistant.noyau import agenda as ag
from assistant.noyau import preflight as pfl
from assistant.noyau import temps


def setUpModule():      # ces cas sont écrits pour Paris, quel que soit le fuseau du poste
    temps.configurer("Europe/Paris")


def tearDownModule():
    temps.configurer(None)


SACHA = {"adresse": "sacha.morvan@exemple.fr", "role": "requis"}
LEA = {"adresse": "lea@partenaire.com", "role": "facultatif"}
DEBUT, FIN = "2026-11-06T13:00:00Z", "2026-11-06T14:00:00Z"


class TestInvites(unittest.TestCase):
    def test_normalises_tries_sans_doublon(self):
        r = ag.invites_reunion([" Sacha.Morvan@Exemple.fr ", "b@exemple.fr"], ["lea@partenaire.com"], moi=())
        self.assertEqual(r["erreurs"], [])
        self.assertEqual(r["invites"], [{"adresse": "b@exemple.fr", "role": "requis"},
                                        {"adresse": "sacha.morvan@exemple.fr", "role": "requis"},
                                        {"adresse": "lea@partenaire.com", "role": "facultatif"}])
        # l'ordre des options ne change rien (l'empreinte non plus)
        r2 = ag.invites_reunion(["b@exemple.fr", "sacha.morvan@exemple.fr"], ["lea@partenaire.com"])
        self.assertEqual(r["invites"], r2["invites"])

    def test_requis_l_emporte_sur_facultatif(self):
        r = ag.invites_reunion(["a@x.fr"], ["a@x.fr"])
        self.assertEqual(r["invites"], [{"adresse": "a@x.fr", "role": "requis"}])
        self.assertTrue(r["retires"])

    def test_titulaire_jamais_invite(self):
        r = ag.invites_reunion(["camille@exemple.fr", "a@exemple.fr"], [], moi=["Camille@exemple.fr"])
        self.assertEqual([i["adresse"] for i in r["invites"]], ["a@exemple.fr"])
        self.assertTrue(any("titulaire" in x for x in r["retires"]))

    def test_au_moins_un_invite_et_adresses_lisibles(self):
        self.assertTrue(ag.invites_reunion([], [])["erreurs"])
        self.assertTrue(ag.invites_reunion(["camille@exemple.fr"], [], moi=["camille@exemple.fr"])["erreurs"])
        self.assertTrue(ag.invites_reunion(["pas une adresse"], [])["erreurs"])

    def test_hors_domaine(self):
        invites = [SACHA, LEA]
        self.assertEqual(ag.invites_hors_domaine(invites, {"exemple.fr"}), [LEA])
        self.assertEqual(ag.invites_hors_domaine(invites, set()), invites)       # domaine inconnu : tous signalés
        self.assertEqual(ag.domaines_de(["Camille@Exemple.fr", "l@alias.fr", "x"]), {"exemple.fr", "alias.fr"})

    def test_comparer(self):
        self.assertTrue(ag.comparer_invites([SACHA, LEA], [LEA, SACHA])["ok"])
        c = ag.comparer_invites([SACHA], [SACHA, LEA])
        self.assertFalse(c["ok"])
        self.assertEqual(c["en_trop"], [LEA])
        c = ag.comparer_invites([SACHA, LEA], [SACHA, dict(LEA, role="requis")])
        self.assertFalse(c["ok"])       # un rôle changé est un écart


class TestEngagementEtTexte(unittest.TestCase):
    CHAMPS = {"sujet": "Onboarding Projet Exemple", "debut": DEBUT, "fin": FIN, "montre_comme": "busy", "teams": True,
              "invites": [SACHA]}

    def test_reunion_engage_toujours(self):
        e = ag.engagement_requis("reunion", champs=self.CHAMPS)
        self.assertEqual(e["requis"], "oui")
        self.assertIn("1", e["raison"])
        self.assertEqual(ag.engagement_requis("reunion")["requis"], "oui")     # même sans champs (déclaration)

    def test_texte_canonique_lie_invites_objet_horaires_corps_teams(self):
        t = ag.texte_operation("reunion", None, champs=self.CHAMPS)
        h = pfl.hash_texte(t)
        for variante in (dict(self.CHAMPS, invites=[SACHA, LEA]), dict(self.CHAMPS, invites=[dict(SACHA, role="facultatif")]),
                         dict(self.CHAMPS, sujet="Onboarding PE"), dict(self.CHAMPS, fin="2026-11-06T14:30:00Z"),
                         dict(self.CHAMPS, corps="Ordre du jour"), dict(self.CHAMPS, teams=False)):
            self.assertNotEqual(h, pfl.hash_texte(ag.texte_operation("reunion", None, champs=variante)), variante)
        # l'ordre des invités ne change pas l'empreinte
        a = ag.texte_operation("reunion", None, champs=dict(self.CHAMPS, invites=[SACHA, LEA]))
        b = ag.texte_operation("reunion", None, champs=dict(self.CHAMPS, invites=[LEA, SACHA]))
        self.assertEqual(a, b)
        lu = ag.lire_texte_operation(t)
        self.assertEqual(lu["operation"], "reunion")
        self.assertEqual(lu["champs"]["invites"], [SACHA])

    def test_texte_reunion_sans_invite_refuse(self):
        with self.assertRaises(ValueError):
            ag.texte_operation("reunion", None, champs=dict(self.CHAMPS, invites=[]))

    def test_cle_reservation_distincte_du_bloc(self):
        t = ag.texte_operation("reunion", None, champs=self.CHAMPS)
        self.assertTrue(ag.cle_reservation("reunion", None, t).startswith("reunion:"))

    def test_operation_en_base(self):
        # la table `envoi` n'accepte que repondre|creer|modifier|supprimer|transferer : une réunion est une création
        self.assertEqual(ag.operation_envoi("reunion"), "creer")
        self.assertEqual(ag.operation_envoi("supprimer"), "supprimer")

    def test_mode_defaut_jamais_comme_le_bloc(self):
        base_ = {"envoi": "proposition", "marque": "ninja", "regle_mode_id": None, "mandat_id": None, "explication": []}
        self.assertEqual(ag.mode_agenda(base_, ag.engagement_requis("reunion")["requis"])["envoi"], "jamais")


class TestAlertesReunion(unittest.TestCase):
    def test_hors_domaine_attention_pas_bloquant_et_convocation(self):
        eng = ag.engagement_requis("reunion", champs={"invites": [SACHA, LEA]})
        al, _ = ag.alertes("reunion", None, None, [], [], [], None, eng, invites=[SACHA, LEA], hors_domaine=[LEA],
                           teams=True)
        codes = {x["code"]: x["gravite"] for x in al}
        self.assertEqual(codes["engagement"], "attention")
        self.assertEqual(codes["invites_hors_domaine"], "attention")
        self.assertEqual(codes["convocation"], "attention")
        self.assertNotIn("bloquant", codes.values())
        texte = next(x["texte"] for x in al if x["code"] == "invites_hors_domaine")
        self.assertIn("lea@partenaire.com", texte)

    def test_sans_teams_signale(self):
        eng = ag.engagement_requis("reunion")
        al, _ = ag.alertes("reunion", None, None, [], [], [], None, eng, invites=[SACHA], hors_domaine=[], teams=False)
        self.assertIn("sans_lien_teams", {x["code"] for x in al})


class TestCorpsGraph(unittest.TestCase):
    def test_reunion_teams_invites_objet_sans_marque(self):
        c = analyse.corps_reunion("Onboarding Projet Exemple", DEBUT, FIN, [SACHA, LEA], corps="Ordre du jour :\n- accès",
                                  lieu=None)
        self.assertEqual(c["subject"], "Onboarding Projet Exemple")
        self.assertNotIn(analyse.MARQUE_BLOC, c["subject"])
        self.assertEqual(c["attendees"], [
            {"emailAddress": {"address": "sacha.morvan@exemple.fr"}, "type": "required"},
            {"emailAddress": {"address": "lea@partenaire.com"}, "type": "optional"}])
        self.assertIs(c["isOnlineMeeting"], True)
        self.assertEqual(c["onlineMeetingProvider"], "teamsForBusiness")
        self.assertEqual(c["start"], {"dateTime": "2026-11-06T13:00:00", "timeZone": "UTC"})
        self.assertEqual(c["body"]["contentType"], "html")
        self.assertIn("<li>accès</li>", c["body"]["content"])
        self.assertIs(c["responseRequested"], True)
        self.assertEqual(c["showAs"], "busy")

    def test_sans_teams_et_lieu(self):
        c = analyse.corps_reunion("RV", DEBUT, FIN, [SACHA], lieu="Salle 3", teams=False)
        self.assertNotIn("isOnlineMeeting", c)
        self.assertNotIn("onlineMeetingProvider", c)
        self.assertEqual(c["location"], {"displayName": "Salle 3"})
        self.assertNotIn("body", c)

    def test_refus(self):
        for args in (("RV", DEBUT, FIN, []), ("RV", FIN, DEBUT, [SACHA]), ("[Bloc assistant] RV", DEBUT, FIN, [SACHA]),
                     ("RV", DEBUT, FIN, [dict(SACHA, role="cc")]), ("RV", DEBUT, FIN, [dict(SACHA, adresse="x")])):
            with self.assertRaises(ValueError):
                analyse.corps_reunion(*args)

    def test_lien_teams(self):
        self.assertEqual(analyse.lien_teams({"onlineMeeting": {"joinUrl": "https://teams.microsoft.com/l/x"}}),
                         "https://teams.microsoft.com/l/x")
        self.assertIsNone(analyse.lien_teams({"onlineMeeting": None}))
        self.assertIsNone(analyse.lien_teams(None))


class TestService(unittest.TestCase):
    def test_champs_reunion(self):
        c = sa._champs({"sujet": "Onboarding PE", "debut": "2026-11-06T14:00", "fin": "2026-11-06T15:00"}, "reunion",
                       invites=[SACHA])
        self.assertEqual(c, {"sujet": "Onboarding PE", "debut": DEBUT, "fin": FIN, "montre_comme": "busy", "teams": True,
                             "invites": [SACHA]})
        c = sa._champs({"sujet": "x", "debut": "2026-11-06T14:00", "fin": "2026-11-06T15:00", "sans_teams": True,
                        "lieu": "Salle"}, "reunion", invites=[SACHA])
        self.assertIs(c["teams"], False)

    def test_champs_reunion_refus(self):
        ok = {"sujet": "x", "debut": "2026-11-06T14:00", "fin": "2026-11-06T15:00"}
        for args, invites in ((ok, []), (dict(ok, sujet="[Bloc assistant] x"), [SACHA]), (dict(ok, journee="2026-11-06"), [SACHA]),
                              (dict(ok, prive=True), [SACHA]), ({"sujet": "x"}, [SACHA]),
                              (dict(ok, fin="2026-11-06T13:00"), [SACHA])):
            with self.assertRaises(ErreurUsage, msg=args):
                sa._champs(args, "reunion", invites=invites)

    def test_bloc_inchange(self):
        c = sa._champs({"sujet": "RV", "debut": "2026-10-20T14:00", "fin": "2026-10-20T15:00"}, "creer")
        self.assertEqual(c["sujet"], "[Bloc assistant] RV")
        self.assertNotIn("invites", c)
        with self.assertRaises(ErreurUsage):        # un bloc n'a jamais d'invité
            sa._champs({"sujet": "RV", "debut": "2026-10-20T14:00", "fin": "2026-10-20T15:00"}, "creer", invites=[SACHA])

    def test_corps_graph_de_simulation(self):
        champs = sa._champs({"sujet": "Onboarding", "debut": "2026-11-06T14:00", "fin": "2026-11-06T15:00"}, "reunion",
                            invites=[SACHA])
        c = sa._requete_prevue("reunion", None, None, True, champs)
        self.assertEqual((c["methode"], c["chemin"]), ("POST", "/me/events"))
        self.assertEqual(c["corps"]["attendees"][0]["emailAddress"]["address"], SACHA["adresse"])
        self.assertTrue(c["corps"]["isOnlineMeeting"])

    def test_rendu_lisible(self):
        champs = {"sujet": "Onboarding", "debut": DEBUT, "fin": FIN, "montre_comme": "busy", "teams": True,
                  "invites": [SACHA, LEA], "corps": "Bonjour"}
        r = sa.rendu_reunion(champs, {"sacha.morvan@exemple.fr": {"nom": "Sacha Morvan", "personne_id": 7}}, {"exemple.fr"})
        self.assertEqual(r["objet"], "Onboarding")
        self.assertEqual(r["horaire_paris"], "2026-11-06T14:00+01:00 -> 2026-11-06T15:00+01:00")
        self.assertEqual(r["participants"][0], {"adresse": "sacha.morvan@exemple.fr", "role": "requis",
                                                "nom": "Sacha Morvan", "hors_domaine": False})
        self.assertTrue(r["participants"][1]["hors_domaine"])
        self.assertEqual(r["corps"], "Bonjour")
        self.assertIn("Teams", r["lien_teams"])


class TestCommandes(unittest.TestCase):
    def test_commande_reunion(self):
        cmds = cli.charger_commandes()
        self.assertIn("agenda reunion", cmds)
        p = cli.construire_parseur(cmds)
        ns = p.parse_args(["agenda", "reunion", "--sujet", "Onboarding", "--debut", "2026-11-06T14:00", "--fin",
                           "2026-11-06T15:00", "--invite", "Sacha Morvan", "--invite", "a@x.fr", "--facultatif", "b@x.fr",
                           "--preflight", "PF-9", "--parole", "fil 10 msg 41", "--simuler"])
        self.assertEqual((ns._nom, ns.invite, ns.facultatif, ns.sans_teams, ns.preflight),
                         ("agenda reunion", ["Sacha Morvan", "a@x.fr"], ["b@x.fr"], False, "PF-9"))
        ns = p.parse_args(["preflight", "ouvrir", "--action", "agenda", "--operation", "reunion", "--invite", "a@x.fr",
                           "--debut", "2026-11-06T14:00", "--fin", "2026-11-06T15:00", "--engagement", "oui"])
        self.assertEqual((ns.operation, ns.invite), ("reunion", ["a@x.fr"]))
        ns = p.parse_args(["agenda", "confirmer", "PF-9", "--sujet", "x", "--invite", "a@x.fr", "--sans-teams"])
        self.assertEqual((ns.invite, ns.sans_teams), (["a@x.fr"], True))
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            p.parse_args(["agenda", "creer", "--sujet", "x", "--invite", "a@x.fr"])      # le bloc reste sans invité


class TestConnecteur(unittest.TestCase):
    RAW = {"id": "NEW", "iCalUId": "U-NEW", "subject": "Onboarding", "start": {"dateTime": "2026-11-06T13:00:00.0000000",
                                                                              "timeZone": "UTC"},
           "end": {"dateTime": "2026-11-06T14:00:00.0000000", "timeZone": "UTC"}, "isOrganizer": True,
           "responseStatus": {"response": "organizer"}, "showAs": "busy", "type": "singleInstance",
           "organizer": {"emailAddress": {"name": "Titulaire", "address": "camille@exemple.fr"}},
           "attendees": [{"emailAddress": {"name": "Sacha", "address": "sacha.morvan@exemple.fr"}, "type": "required",
                          "status": {"response": "none"}}],
           "onlineMeeting": {"joinUrl": "https://teams.microsoft.com/l/meetup-join/x"}}

    def autorisation(self, action="agenda", ref=None):
        from assistant import services_preflight as sp
        from assistant.connecteurs import base
        return sp.autorisation_envoi({"id": 3, "action": action, "etat": "confirme", "expire_le": "2999-01-01T00:00:00Z"},
                                     ref or base.canal_agenda_ref(), "2026-11-03T08:00:00Z")

    def test_creer_reunion(self):
        from unittest import mock
        from assistant.connecteurs.m365 import connecteur, graph
        with mock.patch.object(graph, "poster", return_value=(201, self.RAW)) as p:
            r = connecteur.creer_reunion("Onboarding", DEBUT, FIN, [SACHA], corps="Bonjour", autorisation=self.autorisation())
        self.assertEqual(p.call_count, 1)        # un seul appel, jamais rejoué
        self.assertEqual(p.call_args.args[0], "/me/events")
        envoye = p.call_args.args[1]
        self.assertEqual(envoye["subject"], "Onboarding")
        self.assertTrue(envoye["isOnlineMeeting"])
        self.assertEqual(envoye["attendees"][0]["emailAddress"]["address"], SACHA["adresse"])
        self.assertEqual((r["ref_evenement"], r["http"], r["lien_teams"]),
                         ("NEW", 201, "https://teams.microsoft.com/l/meetup-join/x"))
        self.assertEqual(r["evenement"]["ref_evenement"], "NEW")      # versé en base comme une lecture
        self.assertEqual(r["evenement"]["debut"], DEBUT)

    def test_jamais_sans_autorisation_ni_invite(self):
        from unittest import mock
        from assistant.connecteurs import base
        from assistant.connecteurs.m365 import connecteur, graph
        with mock.patch.object(graph, "poster") as p:
            for faux in (None, "oui", self.autorisation(action="message"), self.autorisation(ref=base.canal_agenda_ref("E1"))):
                with self.assertRaises(base.ErreurAutorisation):
                    connecteur.creer_reunion("RV", DEBUT, FIN, [SACHA], autorisation=faux)
            with self.assertRaises(connecteur.ErreurConnecteur):
                connecteur.creer_reunion("RV", DEBUT, FIN, [], autorisation=self.autorisation())
        p.assert_not_called()
        self.assertIn("creer_reunion", base.FONCTIONS_ECRITURE)

    def test_reponse_sans_corps_ne_casse_pas(self):
        from unittest import mock
        from assistant.connecteurs.m365 import connecteur, graph
        with mock.patch.object(graph, "poster", return_value=(201, None)):
            r = connecteur.creer_reunion("RV", DEBUT, FIN, [SACHA], autorisation=self.autorisation())
        self.assertEqual(r, {"ref_evenement": None, "http": 201, "lien_teams": None, "evenement": None})


if __name__ == "__main__":
    unittest.main()
