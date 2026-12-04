"""Tests purs du lot N10 : agenda. Ni base, ni réseau, ni disque (le SQL se prouve sur une copie de la base)."""
import contextlib
import io
import unittest
from unittest import mock

from assistant import cli, services_agenda as sa, services_preflight as sp
from assistant.connecteurs import base
from assistant.connecteurs.m365 import analyse, connecteur, graph
from assistant.erreurs import ErreurUsage
from assistant.noyau import agenda as ag
from assistant.noyau import preflight as pfl
from assistant.noyau import regles, schema
from assistant.noyau import temps


def setUpModule():      # ces cas sont écrits pour Paris, quel que soit le fuseau du poste
    temps.configurer("Europe/Paris")


def tearDownModule():
    temps.configurer(None)


NOW = "2026-10-16T08:00:00Z"


def evt(id_, debut, fin, **kw):
    e = {"id": id_, "ref_evenement": "G%d" % id_, "ical_uid": "U%d" % id_, "sujet": "Réunion %d" % id_, "debut": debut,
         "fin": fin, "annule": 0, "reponse_titulaire": "accepted", "montre_comme": "busy", "toute_journee": 0,
         "est_organisateur": 0, "bloc": 0, "type_evenement": "singleInstance", "vu_le": None}
    e.update(kw)
    return e


@unittest.skipIf(len(schema.MIGRATIONS) == 1, "squashed public schema")
class TestMigration10(unittest.TestCase):
    m = schema.MIGRATIONS.get(10, "")

    def test_numerotation(self):
        self.assertEqual(sorted(schema.MIGRATIONS), list(range(1, max(schema.MIGRATIONS) + 1)))   # continue, sans trou

    def test_decision_versionnee(self):
        self.assertIn("CREATE TABLE reunion_decision", self.m)
        for d in ag.DECISIONS:
            self.assertIn("'%s'" % d, self.m)
        self.assertIn("OR parole_id IS NOT NULL", self.m)
        from assistant.noyau import depot
        self.assertIn("reunion_decision", depot.TABLES_VERSIONNEES)

    def test_evenement_et_lien(self):
        for col in ("est_organisateur", "montre_comme", "toute_journee", "signature_agenda", "vu_le"):
            self.assertIn("ALTER TABLE evenement ADD COLUMN " + col, self.m)
        self.assertIn("ALTER TABLE evenement_participant ADD COLUMN role", self.m)
        self.assertIn("CREATE TABLE agenda_lien", self.m)
        self.assertIn("statut IN ('propose','confirme')", self.m)

    def test_envoi_reconstruit_avec_agenda(self):
        self.assertIn("type IN ('message','reaction','agenda')", self.m)
        self.assertIn("DROP TABLE envoi;", self.m)
        self.assertIn("ALTER TABLE envoi_neuf RENAME TO envoi", self.m)
        for idx in ("envoi_graph", "envoi_reel_unique", "envoi_agenda_en_cours"):
            self.assertIn("INDEX " + idx, self.m)
        self.assertIn("WHERE simule=0 AND proposition_id IS NOT NULL AND type='message'", self.m)

    def test_migrations_anciennes_intactes(self):
        self.assertIn("'message','reaction'", schema.MIGRATIONS[4])
        self.assertNotIn("agenda'", schema.MIGRATIONS[4].split("CHECK")[1])


class TestAnalyseEvenement(unittest.TestCase):
    RAW = {"id": "E1", "iCalUId": "U1", "subject": "Point", "start": {"dateTime": "2026-10-16T14:00:00.0000000", "timeZone": "UTC"},
           "end": {"dateTime": "2026-10-16T15:00:00.0000000", "timeZone": "UTC"}, "isOrganizer": False,
           "responseStatus": {"response": "notResponded", "time": "0001-01-01T00:00:00Z"}, "showAs": "tentative",
           "type": "occurrence", "organizer": {"emailAddress": {"name": "Noé", "address": "noe@x.fr"}},
           "attendees": [{"type": "required", "status": {"response": "accepted"}, "emailAddress": {"name": "A", "address": "a@x.fr"}},
                         {"type": "optional", "status": {"response": "none"}, "emailAddress": {"name": "B", "address": "b@x.fr"}},
                         {"type": "resource", "status": {"response": "accepted"}, "emailAddress": {"name": "Salle"}}]}

    def test_champs_agenda(self):
        e = analyse.analyser_evenement(self.RAW)
        self.assertEqual(e["reponse_titulaire"], "notResponded")
        self.assertFalse(e["est_organisateur"])
        self.assertEqual((e["montre_comme"], e["type_evenement"]), ("tentative", "occurrence"))
        self.assertEqual([p["role"] for p in e["participants"]], ["requis", "facultatif", "ressource"])
        self.assertEqual([p["nom"] for p in e["participants_requis"]], ["A"])
        self.assertEqual([p["nom"] for p in e["participants_facultatifs"]], ["B"])
        self.assertEqual(e["participants"][0]["reponse"], "accepted")

    def test_reponse_inconnue_ou_absente(self):
        self.assertIsNone(analyse.analyser_evenement(dict(self.RAW, responseStatus={"response": "bizarre"}))["reponse_titulaire"])
        brut = {k: v for k, v in self.RAW.items() if k != "responseStatus"}
        self.assertIsNone(analyse.analyser_evenement(brut)["reponse_titulaire"])

    def test_signature_inchangee_signature_agenda_sensible(self):
        a = analyse.analyser_evenement(self.RAW)
        b = analyse.analyser_evenement(dict(self.RAW, responseStatus={"response": "accepted"}))
        self.assertEqual(a["signature"], b["signature"])           # les réveils ne bougent pas
        self.assertNotEqual(a["signature_agenda"], b["signature_agenda"])
        c = analyse.analyser_evenement(dict(self.RAW, showAs="free"))
        self.assertNotEqual(a["signature_agenda"], c["signature_agenda"])
        self.assertEqual(a["signature_agenda"], analyse.analyser_evenement(self.RAW)["signature_agenda"])

    def test_organisateur(self):
        e = analyse.analyser_evenement(dict(self.RAW, isOrganizer=True, responseStatus={"response": "organizer"}))
        self.assertTrue(e["est_organisateur"])
        self.assertEqual(e["reponse_titulaire"], "organizer")


class TestCorpsGraph(unittest.TestCase):
    def test_corps_reponse(self):
        self.assertEqual(analyse.corps_reponse(), {"comment": "", "sendResponse": True})
        self.assertEqual(analyse.corps_reponse("  Désolé  ", False), {"comment": "Désolé", "sendResponse": False})

    def test_chemins(self):
        self.assertEqual(analyse.chemin_reponse("accepter"), "accept")
        self.assertEqual(analyse.chemin_reponse("decliner"), "decline")
        self.assertEqual(analyse.chemin_reponse("provisoire"), "tentativelyAccept")
        with self.assertRaises(ValueError):
            analyse.chemin_reponse("oui")

    def test_creation_bloc_marque_utc_sans_invite(self):
        c = analyse.corps_creation("RV Quillon", "2026-10-20T12:00:00Z", "2026-10-20T13:00:00Z", corps="note", lieu="Teams")
        self.assertEqual(c["subject"], "[Bloc assistant] RV Quillon")
        self.assertEqual(c["start"], {"dateTime": "2026-10-20T12:00:00", "timeZone": "UTC"})
        self.assertEqual(c["showAs"], "busy")
        self.assertNotIn("attendees", c)
        self.assertEqual(c["body"], {"contentType": "text", "content": "note"})
        self.assertEqual(c["location"], {"displayName": "Teams"})

    def test_marque_une_seule_fois(self):
        self.assertEqual(analyse.sujet_de_bloc("[Bloc assistant] déjà"), "[Bloc assistant] déjà")
        self.assertTrue(analyse.est_bloc(analyse.sujet_de_bloc("x")))
        self.assertFalse(analyse.est_bloc("Réunion"))

    def test_creation_refus(self):
        with self.assertRaises(ValueError):
            analyse.corps_creation("x", "2026-10-20T13:00:00Z", "2026-10-20T12:00:00Z")
        with self.assertRaises(ValueError):
            analyse.corps_creation("x", "2026-10-20T12:00:00Z", "2026-10-20T13:00:00Z", montre_comme="invisible")

    def test_modification(self):
        c = analyse.corps_modification({"debut": "2026-10-20T14:00:00Z", "fin": "2026-10-20T15:00:00Z", "sujet": "Autre"})
        self.assertEqual(set(c), {"start", "end", "subject"})
        self.assertEqual(c["subject"], "[Bloc assistant] Autre")
        for mauvais in ({}, {"organisateur": "x"}, {"debut": "2026-10-20T14:00:00Z", "fin": "2026-10-20T13:00:00Z"}):
            with self.assertRaises(ValueError):
                analyse.corps_modification(mauvais)


def autorisation(event_id=None, action="agenda"):
    return sp.autorisation_envoi({"id": 3, "action": action, "etat": "confirme", "expire_le": "2999-01-01T00:00:00Z"},
                                 base.canal_agenda_ref(event_id), NOW)


class TestEcrituresConnecteur(unittest.TestCase):
    def test_repondre(self):
        with mock.patch.object(graph, "poster", return_value=(202, {})) as p:
            r = connecteur.repondre_evenement("AAA=", "decliner", "Pas dispo", False, autorisation=autorisation("AAA="))
        self.assertEqual(r, {"http": 202})
        self.assertEqual(p.call_args.args[0], "/me/events/AAA%3D/decline")
        self.assertEqual(p.call_args.args[1], {"comment": "Pas dispo", "sendResponse": False})

    def test_repondre_chemins(self):
        for rep, suffixe in (("accepter", "accept"), ("provisoire", "tentativelyAccept")):
            with mock.patch.object(graph, "poster", return_value=(202, {})) as p:
                connecteur.repondre_evenement("E", rep, autorisation=autorisation("E"))
            self.assertTrue(p.call_args.args[0].endswith("/" + suffixe))

    def test_creer(self):
        with mock.patch.object(graph, "poster", return_value=(201, {"id": "NEW"})) as p:
            r = connecteur.creer_evenement("RV", "2026-10-20T12:00:00Z", "2026-10-20T13:00:00Z", autorisation=autorisation())
        self.assertEqual(r, {"ref_evenement": "NEW", "http": 201})
        self.assertEqual(p.call_args.args[0], "/me/events")
        self.assertEqual(p.call_args.args[1]["subject"], "[Bloc assistant] RV")

    def test_modifier_patch(self):
        with mock.patch.object(graph, "modifier", return_value=(200, {})) as p:
            connecteur.modifier_evenement("E1", {"fin": "2026-10-20T14:00:00Z"}, autorisation=autorisation("E1"))
        self.assertEqual(p.call_args.args[0], "/me/events/E1")
        self.assertEqual(p.call_args.args[1], {"end": {"dateTime": "2026-10-20T14:00:00", "timeZone": "UTC"}})

    def test_supprimer_delete(self):
        with mock.patch.object(graph, "supprimer", return_value=(204, {})) as p:
            r = connecteur.supprimer_evenement("E1", autorisation=autorisation("E1"))
        self.assertEqual(r, {"http": 204})
        self.assertEqual(p.call_args.args[0], "/me/events/E1")

    def test_jamais_sans_autorisation(self):
        appels = (mock.patch.object(graph, "poster"), mock.patch.object(graph, "modifier"), mock.patch.object(graph, "supprimer"))
        mocks = [a.start() for a in appels]
        self.addCleanup(lambda: [a.stop() for a in appels])
        for f, args in ((connecteur.repondre_evenement, ("E", "accepter")),
                        (connecteur.creer_evenement, ("x", "2026-10-20T12:00:00Z", "2026-10-20T13:00:00Z")),
                        (connecteur.modifier_evenement, ("E", {"sujet": "x"})), (connecteur.supprimer_evenement, ("E",))):
            for faux in (None, "oui", object()):
                with self.assertRaises(base.ErreurAutorisation):
                    f(*args, autorisation=faux)
        for m in mocks:
            m.assert_not_called()

    def test_autorisation_d_un_autre_evenement_ou_d_une_autre_action(self):
        with mock.patch.object(graph, "supprimer") as p:
            with self.assertRaises(base.ErreurAutorisation):
                connecteur.supprimer_evenement("E2", autorisation=autorisation("E1"))
            with self.assertRaises(base.ErreurAutorisation):
                connecteur.supprimer_evenement("E1", autorisation=autorisation("E1", action="message"))
        p.assert_not_called()

    def test_reponse_invalide_rien_n_est_poste(self):
        with mock.patch.object(graph, "poster") as p:
            with self.assertRaises(connecteur.ErreurConnecteur):
                connecteur.repondre_evenement("E", "peut-etre", autorisation=autorisation("E"))
        p.assert_not_called()

    def test_ecritures_declarees(self):
        for n in ("repondre_evenement", "creer_evenement", "modifier_evenement", "supprimer_evenement"):
            self.assertIn(n, base.FONCTIONS_ECRITURE)


class TestJamaisRejoue(unittest.TestCase):
    def appeler(self, methode, statut):
        appels = []

        def ouvrir(m, url, entetes, corps):
            appels.append((m, url))
            return statut, {}, b""
        with mock.patch.object(graph.auth, "jeton_acces", return_value="j"):
            try:
                graph.appeler(methode, "/me/events/E", {"x": 1} if methode != "DELETE" else None, dormir=lambda s: None, ouvrir=ouvrir)
            except Exception as e:      # noqa
                return appels, e
        return appels, None

    def test_5xx_incertain_une_seule_fois(self):
        for methode in ("POST", "PATCH", "DELETE"):
            with mock.patch.object(graph, "appeler", side_effect=lambda *a, **k: (503, {})) as ap:
                with self.assertRaises(graph.ErreurEnvoiIncertain, msg=methode):
                    graph.ecrire(methode, "/me/events/E", {})
            self.assertEqual(ap.call_count, 1)

    def test_attente_reprise_ecritures_429_seulement(self):
        for methode in ("POST", "PATCH", "DELETE"):
            self.assertIsNone(graph.attente_reprise(503, {}, 0, methode))
            self.assertIsNotNone(graph.attente_reprise(429, {"Retry-After": "2"}, 0, methode))

    def test_delai_depasse_incertain(self):
        def ouvrir(m, url, entetes, corps):
            raise graph.ErreurGraph("réseau : délai dépassé")
        for methode in ("PATCH", "DELETE"):
            with mock.patch.object(graph.auth, "jeton_acces", return_value="j"):
                with self.assertRaises(graph.ErreurEnvoiIncertain):
                    graph.appeler(methode, "/me/events/E", None, ouvrir=ouvrir)

    def test_http_503_jamais_rejoue_au_niveau_appeler(self):
        for methode in ("PATCH", "DELETE"):
            appels, _ = self.appeler(methode, 503)
            self.assertEqual(len(appels), 1, methode)

    def test_4xx_leve_graph(self):
        with mock.patch.object(graph, "appeler", return_value=(404, {"error": {"code": "ErrorItemNotFound", "message": "x"}})):
            with self.assertRaises(graph.ErreurGraph):
                graph.supprimer("/me/events/E")


class TestHeures(unittest.TestCase):
    def test_parse_heure_paris_ete_et_hiver(self):
        self.assertEqual(ag.parse_heure("2026-10-20T14:00"), "2026-10-20T12:00:00Z")      # CEST
        self.assertEqual(ag.parse_heure("2026-11-20 14:00"), "2026-11-20T13:00:00Z")      # CET
        self.assertEqual(ag.parse_heure("2026-10-20T14:00Z"), "2026-10-20T14:00:00Z")
        self.assertEqual(ag.parse_heure("2026-10-20T14:00+02:00"), "2026-10-20T12:00:00Z")
        with self.assertRaises(ValueError):
            ag.parse_heure("demain 14h")

    def test_fenetre_jours_changement_d_heure(self):
        # fin d'heure d'été : dimanche 25/10/2026 dure 25 h ; minuit Paris = 22:00Z avant, 23:00Z après
        debut, fin = ag.fenetre_jours("2026-10-24T10:00:00Z", 2)
        self.assertEqual(debut, "2026-10-23T22:00:00Z")
        self.assertEqual(fin, "2026-10-25T23:00:00Z")

    def test_fenetre_dates(self):
        self.assertEqual(ag.fenetre_dates("2026-10-25", "2026-10-25"), ("2026-10-24T22:00:00Z", "2026-10-25T23:00:00Z"))
        with self.assertRaises(ValueError):
            ag.fenetre_dates("2026-10-26", "2026-10-25")


class TestConflits(unittest.TestCase):
    def test_chevauchement_partiel(self):
        a = evt(1, "2026-10-16T14:00:00Z", "2026-10-16T14:45:00Z")
        b = evt(2, "2026-10-16T14:30:00Z", "2026-10-16T15:30:00Z")
        c = ag.conflits([b, a])
        self.assertEqual(len(c), 1)
        self.assertEqual((c[0]["a"]["id"], c[0]["b"]["id"], c[0]["minutes"]), (1, 2, 15))
        self.assertEqual((c[0]["debut"], c[0]["fin"]), ("2026-10-16T14:30:00Z", "2026-10-16T14:45:00Z"))

    def test_qui_se_touchent_sans_conflit(self):
        a = evt(1, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z")
        b = evt(2, "2026-10-16T15:00:00Z", "2026-10-16T16:00:00Z")
        self.assertEqual(ag.conflits([a, b]), [])

    def test_inclus_et_trois(self):
        a = evt(1, "2026-10-16T09:00:00Z", "2026-10-16T12:00:00Z")
        b = evt(2, "2026-10-16T10:00:00Z", "2026-10-16T11:00:00Z")
        c = evt(3, "2026-10-16T10:30:00Z", "2026-10-16T13:00:00Z")
        self.assertEqual([(x["a"]["id"], x["b"]["id"]) for x in ag.conflits([a, b, c])], [(1, 2), (1, 3), (2, 3)])

    def test_annule_decline_free_exclus(self):
        base_ = evt(1, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z")
        for autre in (dict(annule=1), dict(reponse_titulaire="declined"), dict(montre_comme="free"),
                      dict(montre_comme="workingElsewhere")):
            self.assertEqual(ag.conflits([base_, evt(2, "2026-10-16T14:30:00Z", "2026-10-16T15:30:00Z", **autre)]), [], autre)

    def test_sans_reponse_et_provisoire_comptent(self):
        base_ = evt(1, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z")
        for rep in ("notResponded", "tentativelyAccepted", "organizer", None):
            self.assertEqual(len(ag.conflits([base_, evt(2, "2026-10-16T14:30:00Z", "2026-10-16T15:30:00Z",
                                                        reponse_titulaire=rep, montre_comme="tentative")])), 1, rep)

    def test_tout_jour_libre_ne_compte_pas_mais_absence_oui(self):
        jour_libre = evt(1, "2026-10-16T00:00:00Z", "2026-10-17T00:00:00Z", toute_journee=1, montre_comme="free")
        jour_absent = evt(2, "2026-10-16T00:00:00Z", "2026-10-17T00:00:00Z", toute_journee=1, montre_comme="oof")
        reunion = evt(3, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z")
        self.assertEqual(ag.conflits([jour_libre, reunion]), [])
        self.assertEqual([(c["a"]["id"], c["b"]["id"]) for c in ag.conflits([jour_absent, reunion])], [(2, 3)])

    def test_tout_jour_bornes_graph_minuit_utc_ou_minuit_paris(self):
        reunion_tot = evt(3, "2026-10-15T23:30:00Z", "2026-10-16T00:30:00Z")        # 01:30 Paris le 16 : dans le jour du 16
        for debut, fin in (("2026-10-16T00:00:00Z", "2026-10-17T00:00:00Z"), ("2026-10-15T22:00:00Z", "2026-10-16T22:00:00Z")):
            j = evt(1, debut, fin, toute_journee=1, montre_comme="oof")
            self.assertEqual(len(ag.conflits([j, reunion_tot])), 1, debut)

    def test_changement_d_heure_journee_de_25h(self):
        # 25/10/2026 : minuit Paris 24/10 22:00Z -> 25/10 23:00Z. Réunion à 23:30 Paris (22:30Z) le 25 : dans la journée.
        j = evt(1, "2026-10-24T22:00:00Z", "2026-10-25T23:00:00Z", toute_journee=1, montre_comme="oof")
        tard = evt(2, "2026-10-25T22:30:00Z", "2026-10-25T23:00:00Z")
        apres = evt(3, "2026-10-25T23:00:00Z", "2026-10-26T00:00:00Z")              # 00:00-01:00 Paris le 26 : hors journée
        c = ag.conflits([j, tard, apres])
        self.assertEqual([(x["a"]["id"], x["b"]["id"]) for x in c], [(1, 2)])
        self.assertEqual(c[0]["minutes"], 30)

    def test_deux_reunions_meme_heure_locale_de_part_et_d_autre_du_changement(self):
        # 14:00 Paris le 24/10 (12:00Z) et le 26/10 (13:00Z) : jamais en conflit, et la même heure murale n'est pas confondue
        a = evt(1, "2026-10-24T12:00:00Z", "2026-10-24T13:00:00Z")
        b = evt(2, "2026-10-26T13:00:00Z", "2026-10-26T14:00:00Z")
        self.assertEqual(ag.conflits([a, b]), [])

    def test_bloc_relie_a_son_invitation_pas_un_conflit(self):
        bloc = evt(1, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z", bloc=1, est_organisateur=1)
        inv = evt(2, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z", reponse_titulaire="notResponded")
        self.assertEqual(len(ag.conflits([bloc, inv])), 1)
        self.assertEqual(ag.conflits([bloc, inv], liens=[(1, 2)]), [])

    def test_vivants(self):
        ancre = "2026-10-16T09:00:00Z"
        a = evt(1, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z", vu_le="2026-10-16T09:00:00Z")
        b = evt(2, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z", vu_le="2026-10-16T08:00:00Z")      # supprimé depuis
        c = evt(3, "2026-10-15T14:00:00Z", "2026-10-15T15:00:00Z", vu_le="2026-10-15T09:00:00Z")      # hier : plus relu
        d = evt(4, "2026-10-16T16:00:00Z", "2026-10-16T17:00:00Z", vu_le=None)                         # jamais revu depuis
        self.assertEqual([e["id"] for e in ag.evenements_vivants([a, b, c, d], ancre)], [1, 3])
        self.assertEqual(len(ag.evenements_vivants([a, b, c, d], None)), 4)

    def test_chevauchements_avec_et_virtuel(self):
        autres = [evt(2, "2026-10-16T14:30:00Z", "2026-10-16T15:30:00Z"), evt(3, "2026-10-16T17:00:00Z", "2026-10-16T18:00:00Z")]
        cand = evt(1, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z")
        self.assertEqual([(x["evenement"]["id"], x["minutes"]) for x in ag.chevauchements_avec(cand, autres)], [(2, 30)])
        v = sa._virtuel(cand, {"debut": "2026-10-16T17:30:00Z", "fin": "2026-10-16T17:45:00Z", "sujet": True})
        self.assertEqual([x["evenement"]["id"] for x in ag.chevauchements_avec(v, autres)], [3])
        ignore = sa._virtuel(cand, {"debut": True})            # drapeau de `preflight ouvrir --champs` : ignoré
        self.assertEqual(ignore["debut"], cand["debut"])


class TestDecisions(unittest.TestCase):
    def dec(self, id_, cle, decision, source="dit_titulaire", valide_au=None):
        return {"id": id_, "cle": cle, "decision": decision, "source": source, "valide_au": valide_au, "raison": "r"}

    def test_cle(self):
        e = evt(1, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z")
        self.assertEqual(ag.cle_decision(e), "serie:U1")
        occ = dict(e, type_evenement="occurrence")
        self.assertEqual(ag.cle_decision(occ), "evt:G1")
        self.assertEqual(ag.cle_decision(occ, serie=True), "serie:U1")
        with self.assertRaises(ValueError):
            ag.cle_decision(dict(occ, ical_uid=None), serie=True)

    def test_courante_occurrence_avant_serie_et_fermees_ignorees(self):
        e = evt(1, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z")
        ds = [self.dec(1, "serie:U1", "je_decline"), self.dec(2, "evt:G1", "j_y_vais"),
              self.dec(3, "evt:G1", "a_decider", valide_au="2026-10-16T08:00:00Z")]
        self.assertEqual(ag.decision_courante(e, ds)["id"], 2)
        self.assertEqual(ag.decision_courante(e, ds[:1])["id"], 1)
        self.assertIsNone(ag.decision_courante(e, [ds[2]]))
        self.assertIsNone(ag.decision_courante(evt(9, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z"), ds))

    def test_contradiction_seulement_decision_dite_par_titulaire(self):
        d = self.dec(1, "serie:U1", "j_y_vais")
        self.assertIsNone(ag.contradiction("repondre", "accepter", d))
        self.assertIsNone(ag.contradiction("repondre", "provisoire", d))
        self.assertIn("la contredit", ag.contradiction("repondre", "decliner", d))
        self.assertIn("aucune réponse ne doit partir",
                      ag.contradiction("repondre", "decliner", self.dec(2, "x", "je_n_y_vais_pas_sans_repondre")))
        self.assertIsNone(ag.contradiction("repondre", "decliner", self.dec(3, "x", "je_decline")))
        self.assertIsNotNone(ag.contradiction("repondre", "accepter", self.dec(3, "x", "je_decline")))
        self.assertIsNotNone(ag.contradiction("repondre", "accepter", self.dec(4, "x", "a_decider")))
        self.assertIsNotNone(ag.contradiction("repondre", "accepter", self.dec(5, "x", "provisoire")))
        self.assertIsNone(ag.contradiction("repondre", "decliner", self.dec(6, "x", "j_y_vais", source="assistant")))
        self.assertIsNone(ag.contradiction("repondre", "decliner", None))
        self.assertIsNone(ag.contradiction("supprimer", None, d))

    def test_engagement(self):
        oui = lambda *a, **k: ag.engagement_requis(*a, **k)["requis"]
        self.assertEqual(oui("repondre", "accepter"), "oui")
        self.assertEqual(oui("repondre", "provisoire"), "oui")
        self.assertEqual(oui("repondre", "decliner"), "non")
        self.assertEqual(oui("creer"), "oui")
        raison = lambda m: ag.engagement_requis("creer", champs={"montre_comme": m} if m else None)["raison"]
        self.assertIn("shown as free", raison("free"))
        self.assertIn("shown as busy", raison("busy"))
        self.assertIn("shown as busy", raison("oof"))
        self.assertIn("shown as tentative", raison("tentative"))
        self.assertIn("shown as busy", raison(None))
        self.assertEqual(oui("supprimer"), "non")
        self.assertEqual(oui("modifier", champs={"debut": True}), "oui")
        self.assertEqual(oui("modifier", champs={"sujet": True}), "non")
        # décliner alors que la décision dite par Camille est d'y aller : engage
        self.assertEqual(oui("repondre", "decliner", self.dec(1, "x", "j_y_vais")), "oui")
        self.assertEqual(oui("repondre", "decliner", self.dec(1, "x", "j_y_vais", source="assistant")), "non")
        self.assertEqual(oui("repondre", "decliner", self.dec(1, "x", "je_decline")), "non")
        with self.assertRaises(ValueError):
            oui("inconnue")


class TestPersonnes(unittest.TestCase):
    def test_etiquettes(self):
        self.assertEqual(ag.etiquettes_personne("direction", {}), ["direction"])
        self.assertEqual(ag.etiquettes_personne(None, {"posture_direction": "x"}), ["direction"])
        self.assertEqual(ag.etiquettes_personne(None, {"fonction": "Directeur des opérations"}), ["direction (d'après la fonction)"])
        self.assertEqual(ag.etiquettes_personne("direction", {"lien_titulaire": "**Client, travaille chez Boréal**"}),
                         ["direction", "client"])
        self.assertEqual(ag.etiquettes_personne("externe", {"lien_titulaire": "Conseil Conseilia"}), ["externe"])
        self.assertEqual(ag.etiquettes_personne(None, {"resume": "a un client important"}), [])    # attributs restreints
        self.assertEqual(ag.etiquettes_personne("operations", {}), [])

    def test_importantes_hors_titulaire(self):
        ps = [{"nom": "A", "etiquettes": ["client"], "est_titulaire": False}, {"nom": "B", "etiquettes": ["externe"]},
              {"nom": "Camille", "etiquettes": ["direction"], "est_titulaire": True}]
        self.assertEqual([p["nom"] for p in ag.importantes(ps)], ["A"])


class TestTexteEtMode(unittest.TestCase):
    def test_texte_canonique_stable_et_lie_le_commentaire(self):
        t1 = ag.texte_operation("repondre", "G1", "decliner", "Je suis pris", True)
        self.assertEqual(t1, ag.texte_operation("repondre", "G1", "decliner", "  Je suis pris ", True))
        self.assertNotEqual(t1, ag.texte_operation("repondre", "G1", "decliner", "Je suis pris.", True))
        self.assertNotEqual(t1, ag.texte_operation("repondre", "G1", "decliner", "Je suis pris", False))
        self.assertNotEqual(t1, ag.texte_operation("repondre", "G1", "accepter", "Je suis pris", True))
        self.assertNotEqual(t1, ag.texte_operation("repondre", "G2", "decliner", "Je suis pris", True))
        self.assertNotEqual(pfl.hash_texte(t1), pfl.hash_texte(ag.texte_operation("repondre", "G1", "decliner", "Autre", True)))
        self.assertEqual(ag.lire_texte_operation(t1)["commentaire"], "Je suis pris")
        self.assertIsNone(ag.lire_texte_operation("Bonjour"))
        with self.assertRaises(ValueError):
            ag.texte_operation("repondre", "G1", "peut-etre")

    def test_texte_creation_lie_les_horaires(self):
        c = {"sujet": "[Bloc assistant] RV", "debut": "2026-10-20T12:00:00Z", "fin": "2026-10-20T13:00:00Z"}
        a = ag.texte_operation("creer", None, champs=c)
        b = ag.texte_operation("creer", None, champs=dict(c, fin="2026-10-20T13:30:00Z"))
        self.assertNotEqual(pfl.hash_texte(a), pfl.hash_texte(b))
        self.assertEqual(a, ag.texte_operation("creer", None, champs=dict(reversed(list(c.items())), corps=None)))

    def test_cle_reservation(self):
        self.assertEqual(ag.cle_reservation("supprimer", "G1", "x"), "supprimer:G1")
        k = ag.cle_reservation("creer", None, "agenda:{}")
        self.assertTrue(k.startswith("creer:") and k != ag.cle_reservation("creer", None, "agenda:{x}"))

    def test_mode_defaut_codé(self):
        base_ = {"envoi": "proposition", "marque": "ninja", "regle_mode_id": None, "mandat_id": None, "explication": []}
        self.assertEqual(ag.mode_agenda(base_, "oui")["envoi"], "jamais")
        self.assertEqual(ag.mode_agenda(base_, "non")["envoi"], "proposition")
        regle = dict(base_, envoi="auto", regle_mode_id=12, mandat_id=3)
        self.assertEqual(ag.mode_agenda(regle, "oui")["envoi"], "auto")       # une règle de mandat prime
        self.assertTrue(ag.mode_agenda(base_, "oui")["explication"])


class TestAlertes(unittest.TestCase):
    EV = evt(1, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z", reponse_titulaire="notResponded")
    CONF = {"evenement": evt(2, "2026-10-16T14:00:00Z", "2026-10-16T14:45:00Z", sujet="Présentation"), "minutes": 45}

    def codes(self, *a, **k):
        al, dem = ag.alertes(*a, **k)
        return {x["code"]: x["gravite"] for x in al}, dem

    def eng(self, *a, **k):
        return ag.engagement_requis(*a, **k)

    def test_accepter_engage_cree_conflit_et_demande_la_decision(self):
        pres = [{"nom": "Boréal", "etiquettes": ["direction", "client"], "est_titulaire": False}]
        codes, dem = self.codes("repondre", "accepter", self.EV, pres, [self.CONF], [], None, self.eng("repondre", "accepter"))
        self.assertEqual(codes["engagement"], "attention")
        self.assertEqual(codes["conflit_engage"], "attention")
        self.assertEqual(codes["personnes_importantes"], "attention")
        self.assertEqual(len(dem), 1)
        self.assertNotIn("decision_contraire", codes)

    def test_decliner_leve_le_conflit_sans_engagement(self):
        codes, dem = self.codes("repondre", "decliner", self.EV, [], [], [self.CONF], None, self.eng("repondre", "decliner"))
        self.assertNotIn("engagement", codes)
        self.assertEqual(codes["conflit_leve"], "info")
        self.assertEqual(dem, [])

    def test_decision_contraire_bloque(self):
        d = {"id": 4, "cle": "serie:U1", "decision": "je_n_y_vais_pas_sans_repondre", "source": "dit_titulaire", "raison": "client",
             "valide_au": None}
        codes, _ = self.codes("repondre", "decliner", self.EV, [], [], [self.CONF], d, self.eng("repondre", "decliner", d))
        self.assertEqual(codes["decision_contraire"], "bloquant")

    def test_decision_assistant_informative(self):
        d = {"id": 4, "cle": "serie:U1", "decision": "je_decline", "source": "assistant", "raison": None, "valide_au": None}
        codes, _ = self.codes("repondre", "accepter", self.EV, [], [], [], d, self.eng("repondre", "accepter", d))
        self.assertEqual(codes["decision_en_cours"], "info")
        self.assertNotIn("decision_contraire", codes)

    def test_decision_de_titulaire_evite_la_question(self):
        d = {"id": 4, "cle": "serie:U1", "decision": "j_y_vais", "source": "dit_titulaire", "raison": "x", "valide_au": None}
        _, dem = self.codes("repondre", "accepter", self.EV, [], [self.CONF], [], d, self.eng("repondre", "accepter", d))
        self.assertEqual(dem, [])

    def test_blocs_et_organisateur(self):
        codes, _ = self.codes("supprimer", None, evt(5, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z"), [], [], [], None,
                              self.eng("supprimer"))
        self.assertEqual(codes["pas_un_bloc"], "bloquant")
        bloc = evt(5, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z", bloc=1, est_organisateur=1)
        codes, _ = self.codes("supprimer", None, bloc, [], [], [], None, self.eng("supprimer"),
                              autres_liens=[{"id": 9, "sujet": "Offre", "reponse_titulaire": "notResponded"}])
        self.assertNotIn("pas_un_bloc", codes)
        self.assertEqual(codes["bloc_lie_a_invitation"], "info")
        codes, _ = self.codes("repondre", "accepter", dict(self.EV, est_organisateur=1), [], [], [], None, self.eng("repondre", "accepter"))
        self.assertEqual(codes["titulaire_organisateur"], "bloquant")
        codes, _ = self.codes("repondre", "accepter", dict(self.EV, annule=1), [], [], [], None, self.eng("repondre", "accepter"))
        self.assertEqual(codes["evenement_annule"], "bloquant")

    def test_bloquantes_en_tete(self):
        al, _ = ag.alertes("repondre", "accepter", dict(self.EV, annule=1), [], [self.CONF], [], None, self.eng("repondre", "accepter"))
        self.assertEqual(al[0]["gravite"], "bloquant")


class TestBlocs(unittest.TestCase):
    def test_a_proposer_au_retrait(self):
        bloc = evt(1, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z", bloc=1)
        inv = evt(2, "2026-10-16T14:00:00Z", "2026-10-16T15:00:00Z", reponse_titulaire="accepted")
        ok, rem = ag.bloc_a_proposer_au_retrait({"retrait_propose_le": None, "retire_le": None}, inv, bloc)
        self.assertTrue(ok)
        self.assertIn("doublon", rem)
        ok, rem = ag.bloc_a_proposer_au_retrait({"retrait_propose_le": None}, dict(inv, reponse_titulaire="notResponded"), bloc)
        self.assertTrue(ok)
        self.assertIn("pas encore acceptée", rem)
        self.assertFalse(ag.bloc_a_proposer_au_retrait({"retrait_propose_le": "2026-10-16T09:00:00Z"}, inv, bloc)[0])
        self.assertFalse(ag.bloc_a_proposer_au_retrait({"retire_le": "2026-10-16T09:00:00Z"}, inv, bloc)[0])
        self.assertFalse(ag.bloc_a_proposer_au_retrait({}, dict(inv, annule=1), bloc)[0])


class TestControlerAgenda(unittest.TestCase):
    def demande(self, envoi="proposition", **kw):
        d = {"mode": {"envoi": envoi, "regle_mode_id": None, "mandat_id": None}, "auto_suspendu": False, "parole": None,
             "mandat": None, "maintenant": NOW}
        d.update(kw)
        return d

    def codes(self, d):
        return [r["code"] for r in regles.controler_agenda(d)]

    def test_jamais(self):
        self.assertEqual(self.codes(self.demande("jamais", parole={"statut_verif": "verifiee"})), ["mode_jamais"])

    def test_proposition_exige_la_parole(self):
        self.assertEqual(self.codes(self.demande()), ["parole_absente"])
        self.assertEqual(self.codes(self.demande(parole={"statut_verif": "non_verifiee"})), ["parole_non_verifiee"])
        self.assertEqual(self.codes(self.demande(parole={"statut_verif": "verifiee"})), [])

    def test_auto_exige_mandat_actif_et_parole(self):
        self.assertIn("mandat_inactif", self.codes(self.demande("auto")))
        m = {"etat": "actif", "parole_id": 1, "parole_statut": "verifiee", "expire_le": None}
        self.assertEqual(self.codes(self.demande("auto", mandat=m)), [])
        self.assertIn("mandat_inactif", self.codes(self.demande("auto", mandat=dict(m, expire_le="2026-10-16T07:00:00Z"))))
        self.assertIn("mandat_parole_non_verifiee", self.codes(self.demande("auto", mandat=dict(m, parole_statut="introuvable"))))

    def test_interrupteur_coupe_l_auto_sauf_parole_de_titulaire(self):
        m = {"etat": "actif", "parole_id": 1, "parole_statut": "verifiee"}
        self.assertEqual(self.codes(self.demande("auto", mandat=m, auto_suspendu=True)), ["auto_suspendu"])
        self.assertEqual(self.codes(self.demande("auto", mandat=m, auto_suspendu=True, parole={"statut_verif": "verifiee"})), [])


class TestPreflightEvenement(unittest.TestCase):
    def pf(self, **kw):
        d = {"id": 1, "action": "agenda", "canal_id": 4, "destinataires": [], "message_id": None, "evenement_id": 7,
             "etat": "confirme", "expire_le": "2999-01-01T00:00:00Z", "envoi_id": None, "texte_sha256": "abc",
             "engagement": "non"}
        d.update(kw)
        return d

    def dem(self, **kw):
        d = {"action": "agenda", "canal_id": 4, "texte_sha256": "abc", "destinataires_ids": [], "ignorer_ids": [],
             "message_id": None, "evenement_id": 7, "mandat_engagement": False}
        d.update(kw)
        return d

    def test_ok(self):
        self.assertEqual(pfl.verifier_consommation(self.pf(), self.dem(), NOW), [])

    def test_autre_evenement(self):
        codes = [r["code"] for r in pfl.verifier_consommation(self.pf(), self.dem(evenement_id=8), NOW)]
        self.assertEqual(codes, ["preflight_evenement_different"])

    def test_texte_different_et_deja_utilise(self):
        codes = [r["code"] for r in pfl.verifier_consommation(self.pf(), self.dem(texte_sha256="zzz"), NOW)]
        self.assertEqual(codes, ["preflight_texte_different"])
        codes = [r["code"] for r in pfl.verifier_consommation(self.pf(etat="consomme", envoi_id=2), self.dem(), NOW)]
        self.assertIn("preflight_deja_utilise", codes)

    def test_messages_inchanges(self):
        p = {"id": 1, "action": "message", "canal_id": 4, "destinataires": [], "message_id": None, "etat": "confirme",
             "expire_le": "2999-01-01T00:00:00Z", "envoi_id": None, "texte_sha256": "abc", "engagement": "non"}
        d = {"action": "message", "canal_id": 4, "texte_sha256": "abc", "destinataires_ids": [], "ignorer_ids": []}
        self.assertEqual(pfl.verifier_consommation(p, d, NOW), [])

    def test_action_agenda_acceptee_par_la_declaration(self):
        self.assertIn("agenda", pfl.ACTIONS)


class TestCommandes(unittest.TestCase):
    def test_arbre_de_commandes_imbrique(self):
        cmds = cli.charger_commandes()
        for nom in ("agenda lister", "agenda conflits", "agenda en-attente", "agenda decision", "agenda decisions",
                    "agenda bloc lier", "agenda blocs", "agenda bloc retirer", "agenda repondre", "agenda creer",
                    "agenda modifier", "agenda supprimer", "agenda confirmer"):
            self.assertIn(nom, cmds)
        p = cli.construire_parseur(cmds)
        ns = p.parse_args(["agenda", "bloc", "lier", "3", "5", "--raison", "doublon"])
        self.assertEqual((ns._nom, ns.bloc, ns.invitation, ns.raison), ("agenda bloc lier", "3", "5", "doublon"))
        ns = p.parse_args(["agenda", "repondre", "8", "--reponse", "decliner", "--preflight", "PF-3", "--simuler", "--json"])
        self.assertEqual((ns._nom, ns.reponse, ns.preflight, ns.simuler, ns.json), ("agenda repondre", "decliner", "PF-3", True, True))
        ns = p.parse_args(["canal", "lister"])                       # les commandes à deux mots restent intactes
        self.assertEqual(ns._nom, "canal lister")
        ns = p.parse_args(["etat"])
        self.assertEqual(ns._nom, "etat")

    def test_decision_exige_une_decision_valide(self):
        p = cli.construire_parseur(cli.charger_commandes())
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            p.parse_args(["agenda", "decision", "3", "--decision", "peut-etre"])
        ns = p.parse_args(["agenda", "decision", "3", "--decision", "je_decline", "--parole", "fil 10 msg 41"])
        self.assertEqual(ns.decision, "je_decline")

    def test_champs_creation(self):
        c = sa._champs({"sujet": "RV Quillon", "debut": "2026-10-20T14:00", "fin": "2026-10-20T15:00"}, "creer")
        self.assertEqual(c, {"sujet": "[Bloc assistant] RV Quillon", "debut": "2026-10-20T12:00:00Z",
                             "fin": "2026-10-20T13:00:00Z", "montre_comme": "busy"})
        with self.assertRaises(ErreurUsage):
            sa._champs({"sujet": "x"}, "creer")
        with self.assertRaises(ErreurUsage):
            sa._champs({"sujet": "x", "debut": "2026-10-20T15:00", "fin": "2026-10-20T14:00"}, "creer")
        with self.assertRaises(ErreurUsage):
            sa._champs({}, "modifier")
        with self.assertRaises(ErreurUsage):
            sa._champs({"debut": "bientôt"}, "modifier")

    def test_corps_graph_de_simulation(self):
        c = sa._requete_prevue("repondre", "decliner", "Non merci", False, {})
        self.assertEqual(c, {"methode": "POST", "chemin": "/me/events/{id}/decline",
                             "corps": {"comment": "Non merci", "sendResponse": False}})
        self.assertEqual(sa._requete_prevue("supprimer", None, None, True, {})["methode"], "DELETE")

    def test_envoi_agenda_incertain_jamais_rejoue(self):
        from assistant import services_envoi as se
        self.assertFalse(se.echec_certain(graph.ErreurEnvoiIncertain("x")))
        self.assertFalse(se.echec_certain(connecteur.ErreurConnecteur("5xx", statut=502)))
        self.assertTrue(se.echec_certain(graph.ErreurGraph("404", statut=404)))
        r = sa.refus_incertain({"id": 4, "operation": "creer"})
        self.assertEqual(r["code"], "agenda_incertain")


if __name__ == "__main__":
    unittest.main()
