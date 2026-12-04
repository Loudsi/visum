"""Tests purs du lot N9 (rattachement historique, inventaire) : ni base, ni réseau, ni disque."""
import unittest
from unittest import mock

from assistant import historique as h
from assistant.connecteurs.m365 import analyse, connecteur, graph
from assistant.noyau import inventaire as inv
from assistant.noyau import schema

NOW = "2026-10-16T10:00:00Z"
MOI = {"mail": "camille@exemple.fr", "adresses": ["camille@exemple.fr"], "compte_id": "aad-titulaire", "nom": "Camille Lemaire"}


class TestFenetre(unittest.TestCase):
    def test_debut_120_jours(self):
        self.assertEqual(h.debut_fenetre(NOW, 120), "2026-06-18T10:00:00Z")

    def test_dans_fenetre(self):
        d = h.debut_fenetre(NOW, 120)
        self.assertTrue(h.dans_fenetre("2026-06-18T10:00:00Z", d))
        self.assertFalse(h.dans_fenetre("2026-06-18T09:59:59Z", d))
        self.assertFalse(h.dans_fenetre(None, d))

    def test_filtrer(self):
        g, e = h.filtrer_fenetre([{"recu_le": "2026-10-01T00:00:00Z"}, {"recu_le": "2026-01-01T00:00:00Z"}], "2026-06-18T10:00:00Z")
        self.assertEqual((len(g), len(e)), (1, 1))

    def test_chat_hors_fenetre_saute_mais_apercu_inconnu_lu(self):
        d = h.debut_fenetre(NOW, 120)
        self.assertFalse(h.chat_dans_fenetre("2026-01-01T00:00:00Z", d))
        self.assertTrue(h.chat_dans_fenetre(None, d))


class TestReprise(unittest.TestCase):
    D = "2026-06-18T10:00:00Z"

    def test_sans_reprendre_on_repart_du_haut(self):
        self.assertEqual(h.decision_reprise({"etat": "fait", "debut": self.D}, False, self.D)["action"], "faire")

    def test_fait_couvrant_est_saute(self):
        self.assertEqual(h.decision_reprise({"etat": "fait", "debut": self.D, "plus_ancien": "x"}, True, self.D)["action"], "sauter")

    def test_fait_sur_fenetre_plus_courte_reprend_sous_le_plus_ancien(self):
        d = h.decision_reprise({"etat": "fait", "debut": "2026-08-01T00:00:00Z", "plus_ancien": "2026-08-02T00:00:00.5Z"}, True, self.D)
        self.assertEqual((d["action"], d["avant"]), ("reprendre", "2026-08-02T00:00:00.5Z"))

    def test_en_cours_reprend(self):
        d = h.decision_reprise({"etat": "en_cours", "plus_ancien": "2026-09-01T00:00:00Z"}, True, self.D)
        self.assertEqual((d["action"], d["avant"]), ("reprendre", "2026-09-01T00:00:00Z"))

    def test_illisible_saute_et_aucun_curseur_fait(self):
        self.assertEqual(h.decision_reprise({"etat": "illisible"}, True, self.D)["action"], "sauter")
        self.assertEqual(h.decision_reprise(None, True, self.D)["action"], "faire")

    def test_page_terminee(self):
        self.assertTrue(h.page_terminee("2026-10-01T00:00:00Z", self.D, None, None))
        self.assertTrue(h.page_terminee("2026-01-01T00:00:00Z", self.D, "lien", None))
        self.assertFalse(h.page_terminee("2026-10-01T00:00:00Z", self.D, "lien", None))

    def test_budget_et_erreurs(self):
        self.assertFalse(h.budget_epuise(1000, None))
        self.assertTrue(h.budget_epuise(60, 60))
        self.assertEqual(h.conduite_erreur(403, False, 0), "illisible")
        self.assertEqual(h.conduite_erreur(429, False, 0), "retenter_429")
        self.assertEqual(h.conduite_erreur(429, True, 0), "limite")
        self.assertEqual(h.conduite_erreur(500, False, 0), "source_en_echec")
        self.assertEqual(h.conduite_erreur(500, False, h.ECHECS_MAX - 1), "arret")


class TestSelection(unittest.TestCase):
    CANAL = {"ref": "19:abc", "titre": "Équipe projet", "membres": [
        {"nom": "Dominique Lemaire", "mail": "Dominique@x.fr", "compte_id": "aad-b"}, {"nom": "Camille Lemaire", "mail": None, "compte_id": "aad-titulaire"}]}

    def test_chat_concerne_par_identite_seulement(self):
        self.assertTrue(h.chat_concerne(self.CANAL, {"aad": {"aad-b"}}))
        self.assertTrue(h.chat_concerne(self.CANAL, {"mail": {"dominique@x.fr"}}))
        self.assertFalse(h.chat_concerne(self.CANAL, {"aad": {"autre"}, "mail": {"lemaire@y.fr"}}))

    def test_chat_correspond(self):
        self.assertTrue(h.chat_correspond(self.CANAL, "19:abc"))
        self.assertTrue(h.chat_correspond(self.CANAL, "équipe PROJET"))
        self.assertFalse(h.chat_correspond(self.CANAL, "lemaire"))

    def test_ordre_recent_d_abord(self):
        r = h.ordonner_sources([{"apercu": "2026-01-01"}, {"apercu": "2026-09-01"}, {"apercu": None}])
        self.assertEqual([c["apercu"] for c in r], ["2026-09-01", "2026-01-01", None])


class TestDestinatairesMail(unittest.TestCase):
    def test_to_cc_normalises(self):
        raw = {"toRecipients": [{"emailAddress": {"name": "A", "address": "A@x.fr"}}, {"emailAddress": {"address": "A@x.fr"}}],
               "ccRecipients": [{"emailAddress": {"name": "B", "address": "b@x.fr"}}]}
        self.assertEqual(analyse.destinataires_mail(raw), [{"nom": "A", "mail": "a@x.fr", "role": "to"},
                                                           {"nom": "B", "mail": "b@x.fr", "role": "cc"}])

    def test_mail_normalise_porte_les_destinataires(self):
        raw = {"id": "m1", "from": {"emailAddress": {"name": "Camille", "address": "camille@exemple.fr"}}, "receivedDateTime": NOW,
               "toRecipients": [{"emailAddress": {"name": "A", "address": "a@x.fr"}}]}
        m = analyse.analyser_mail(raw, MOI)
        self.assertTrue(m["de_titulaire"])
        self.assertEqual(m["destinataires"][0]["mail"], "a@x.fr")

    @unittest.skipIf(len(schema.MIGRATIONS) == 1, "squashed public schema")
    def test_migration_9(self):
        sql = schema.MIGRATIONS[9]
        self.assertIn("message_destinataire", sql)
        self.assertIn("'to','cc'", sql)


def _mail(i, date, brouillon=False):
    return {"id": "m%d" % i, "receivedDateTime": date, "sentDateTime": date, "subject": "s", "isDraft": brouillon,
            "from": {"emailAddress": {"name": "X", "address": "x@ext.fr"}}, "body": {"contentType": "text", "content": "c"},
            "toRecipients": [], "ccRecipients": []}


class TestPagesConnecteur(unittest.TestCase):
    def test_page_mails_s_arrete_a_la_fenetre_et_ecarte_les_brouillons(self):
        page = {"value": [_mail(1, "2026-10-10T00:00:00Z"), _mail(2, "2026-10-09T00:00:00Z", True),
                          _mail(3, "2026-01-01T00:00:00Z")], "@odata.nextLink": "https://suite"}
        with mock.patch.object(graph, "obtenir", return_value=page), mock.patch.object(connecteur, "moi", return_value=MOI):
            r = connecteur.page_mails("recus", debut_iso="2026-06-18T10:00:00Z")
        self.assertEqual([m["ref_message"] for m in r["messages"]], ["m1"])
        self.assertTrue(r["fini"])
        self.assertIsNone(r["suite"])

    def test_reprise_avec_filtre_puis_repli_si_400(self):
        appels = []

        def obtenir(chemin, *a, **k):
            appels.append(chemin)
            if "$filter" in chemin:
                raise graph.ErreurGraph("filtre refusé", statut=400)
            if chemin.startswith("https://suite"):
                return {"value": [_mail(2, "2026-09-01T00:00:00Z")]}
            return {"value": [_mail(1, "2026-10-01T00:00:00Z")], "@odata.nextLink": "https://suite"}
        with mock.patch.object(graph, "obtenir", side_effect=obtenir), mock.patch.object(connecteur, "moi", return_value=MOI):
            r = connecteur.page_mails("envoyes", avant_raw="2026-09-15T00:00:00Z", debut_iso="2026-06-18T10:00:00Z")
        self.assertTrue(any("$filter" in a and "sentDateTime%20le%20" in a for a in appels))
        self.assertEqual([m["ref_message"] for m in r["messages"]], ["m2"])


def msg(i, canal_id, type_, auteur, emetteur, date="2026-10-01T10:00:00Z", **kw):
    d = {"id": i, "canal_id": canal_id, "canal_type": type_, "auteur_personne_id": auteur, "emetteur": emetteur,
         "de_titulaire": 1 if emetteur in ("titulaire", "assistant", "assistant_presume") else 0, "recu_le": date,
         "sujet_id": None, "dossier_id": None}
    d.update(kw)
    return d


class TestInventaire(unittest.TestCase):
    TITULAIRE, DOMINIQUE, NOEL = 1, 5, 7

    def lignes(self):
        messages = [
            msg(1, 10, "chat_1a1", self.DOMINIQUE, "autrui", "2026-09-01T08:00:00Z"),
            msg(2, 10, "chat_1a1", self.TITULAIRE, "titulaire", "2026-09-01T08:05:00Z"),
            msg(3, 10, "chat_1a1", self.TITULAIRE, "assistant", "2026-09-02T08:05:00Z"),            # agent : ne compte pas
            msg(4, 10, "chat_1a1", self.TITULAIRE, "assistant_presume", "2026-09-03T08:05:00Z"),   # idem
            msg(5, 11, "chat_groupe", self.DOMINIQUE, "autrui", "2026-09-04T08:00:00Z"),
            msg(6, 11, "chat_groupe", self.TITULAIRE, "titulaire", "2026-09-05T08:00:00Z"),
            msg(7, 12, "conversation_mail", self.NOEL, "autrui", "2026-08-01T08:00:00Z"),
            msg(8, 13, "conversation_mail", self.TITULAIRE, "titulaire", "2026-08-02T08:00:00Z"),
            msg(9, 14, "notes", self.TITULAIRE, "titulaire"), msg(10, 15, "agenda", self.NOEL, "autrui"),
        ]
        return inv.agreger(messages, {8: [self.NOEL, self.DOMINIQUE, self.TITULAIRE]},
                           {10: [self.TITULAIRE, self.DOMINIQUE], 11: [self.TITULAIRE, self.DOMINIQUE, self.NOEL]}, self.TITULAIRE)

    def test_volumes_dans_les_deux_sens(self):
        b = self.lignes()[self.DOMINIQUE]
        self.assertEqual(b["recu"], {"mail": 0, "chat_1a1": 1, "groupe": 1})
        self.assertEqual(b["envoye"], {"mail": 1, "chat_1a1": 1})        # 1 message de Camille en 1-à-1 + 1 mail où il est destinataire
        self.assertEqual(b["envoye_groupes"], 1)
        self.assertEqual((b["premier"], b["dernier"]), ("2026-08-02T08:00:00Z", "2026-09-05T08:00:00Z"))

    def test_agents_et_notes_et_agenda_hors_compte(self):
        m = self.lignes()[self.NOEL]
        self.assertEqual(m["recu"]["mail"], 1)
        self.assertEqual(m["envoye"]["mail"], 1)
        self.assertEqual(m["envoye_groupes"], 1)
        self.assertEqual(m["recu"]["chat_1a1"], 0)

    def test_titulaire_n_est_jamais_un_interlocuteur(self):
        self.assertNotIn(self.TITULAIRE, self.lignes())

    def test_homonyme_non_confondu_avec_titulaire(self):
        # Dominique Lemaire porte le même nom de famille : seul l'émetteur décide. Un message « autrui » dont l'auteur affiché
        # est « Camille Lemaire » (nom copié) n'est PAS de Camille ; un message de Camille ne part jamais sur Dominique seul.
        messages = [msg(1, 10, "chat_1a1", self.DOMINIQUE, "autrui", auteur_nom="Camille Lemaire"),
                    msg(2, 10, "chat_1a1", self.TITULAIRE, "titulaire", auteur_nom="Dominique Lemaire")]
        r = inv.agreger(messages, {}, {10: [self.TITULAIRE, self.DOMINIQUE]}, self.TITULAIRE)
        self.assertEqual(r[self.DOMINIQUE]["recu"]["chat_1a1"], 1)
        self.assertEqual(r[self.DOMINIQUE]["envoye"]["chat_1a1"], 1)
        self.assertEqual(inv.qui(messages[0]), "autrui")
        self.assertEqual(inv.qui(messages[1]), "titulaire")

    def test_repli_de_titulaire_tant_que_emetteur_inconnu(self):
        self.assertEqual(inv.qui({"emetteur": None, "de_titulaire": 1}), "titulaire")
        self.assertEqual(inv.qui({"emetteur": None, "de_titulaire": 0}), "autrui")

    def test_statuts_filtre_tri_resume(self):
        a = {"nom": "Zoé", "volume": 5, "dernier_iso": "2026-01-01", "recu_total": 3, "envoye_total": 2,
             "statuts": inv.statuts(False, "a_qualifier", "aucun", False, False)}
        b = {"nom": "Alex", "volume": 9, "dernier_iso": "2026-02-01", "recu_total": 9, "envoye_total": 0,
             "statuts": inv.statuts(True, "haute", "valide", True, True)}
        self.assertEqual(a["statuts"], list(inv.STATUTS))
        self.assertEqual(b["statuts"], [])
        self.assertEqual([x["nom"] for x in inv.trier([a, b], "volume")], ["Alex", "Zoé"])
        self.assertEqual([x["nom"] for x in inv.trier([a, b], "nom")], ["Alex", "Zoé"])
        self.assertEqual([x["nom"] for x in inv.trier([a, b], "recent")], ["Alex", "Zoé"])
        self.assertEqual(inv.filtrer([a, b], "sans_fiche", 0), [a])
        self.assertEqual(inv.filtrer([a, b], None, 6), [b])
        r = inv.resume([a, b])
        self.assertEqual((r["interlocuteurs"], r["jamais_presente"], r["ont_ecrit_au_titulaire"], r["titulaire_leur_a_ecrit"]), (2, 1, 2, 1))


if __name__ == "__main__":
    unittest.main()
