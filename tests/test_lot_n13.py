"""Tests du lot N13 (fusion de personnes) : règles pures de `noyau/fusion.py` et couverture du schéma.
Le test de couverture construit le schéma en mémoire (instantané, aucun fichier ni serveur) pour y lire les clés étrangères."""
import unittest

from assistant import services_fusion
from assistant.noyau import depot, fusion

G, A = 5, 9
PG = {"id": G, "slug": "dominique-lemaire", "nom": "Dominique Lemaire", "nature": "humain", "est_titulaire": 0, "categorie": None}
PA = {"id": A, "slug": "dominique-externe", "nom": "Dominique M.", "nature": "humain", "est_titulaire": 0, "categorie": "famille"}


def plan(**tables):
    return fusion.planifier_fusion(PG, PA, {t: {"garde": g, "absorbe": a} for t, (g, a) in tables.items()})


def actions(p, table, action):
    return [x["id"] for x in p["actions"] if x["table"] == table and x["action"] == action]


class TestRefus(unittest.TestCase):
    def codes(self, g, a, **kw):
        return [r["code"] for r in fusion.verifier_fusion(g, a, **kw)]

    def test_ok(self):
        self.assertEqual(self.codes(PG, PA), [])

    def test_meme_personne(self):
        self.assertEqual(self.codes(PG, PG), ["meme_personne"])

    def test_titulaire_des_deux_cotes(self):
        self.assertIn("titulaire", self.codes(dict(PG, est_titulaire=1), PA))
        self.assertIn("titulaire", self.codes(PG, dict(PA, est_titulaire=1)))

    def test_deja_fusionnee(self):
        self.assertIn("deja_fusionnee", self.codes(PG, dict(PA, fusionnee_dans_id=3, archive_le="x")))
        self.assertIn("deja_fusionnee", self.codes(dict(PG, fusionnee_dans_id=3, archive_le="x"), PA))

    def test_nature(self):
        machine = dict(PA, nature="machine")
        self.assertEqual(self.codes(PG, machine), ["nature_differente"])
        self.assertEqual(self.codes(PG, machine, forcer_nature=True), [])


class TestVersionnees(unittest.TestCase):
    def test_fait_en_conflit_ferme_sinon_reporte(self):
        g = [{"id": 1, "attribut": "fonction", "valeur": "DG", "valide_au": None}]
        a = [{"id": 2, "attribut": "fonction", "valeur": "retraité", "valide_au": None},
             {"id": 3, "attribut": "ville", "valeur": "Lyon", "valide_au": None},
             {"id": 4, "attribut": "fonction", "valeur": "ancien", "valide_au": "2026-01-01"}]
        p = plan(fait_personne=(g, a))
        self.assertEqual(actions(p, "fait_personne", "fermer"), [2])
        self.assertEqual(actions(p, "fait_personne", "reporter"), [3, 4])
        self.assertIn("fusion", p["conflits"][0]["raison"])

    def test_identite_doublon_exact_ferme_casse_ignoree(self):
        g = [{"id": 1, "systeme": "graph", "type": "mail", "valeur": "B@x.fr", "valide_au": None}]
        a = [{"id": 2, "systeme": "graph", "type": "mail", "valeur": "b@x.fr", "valide_au": None},
             {"id": 3, "systeme": "graph", "type": "mail", "valeur": "autre@x.fr", "valide_au": None}]
        p = plan(identite=(g, a))
        self.assertEqual((actions(p, "identite", "fermer"), actions(p, "identite", "reporter")), ([2], [3]))

    def test_confiance(self):
        def c(i, niveau, au=None):
            return {"id": i, "niveau": niveau, "valide_au": au}
        p = plan(confiance=([c(1, "haute")], [c(2, "a_qualifier")]))
        self.assertEqual((actions(p, "confiance", "fermer"), actions(p, "confiance", "reporter")), ([2], []))
        p = plan(confiance=([c(1, "a_qualifier")], [c(2, "moyenne")]))
        self.assertEqual((actions(p, "confiance", "fermer"), actions(p, "confiance", "reporter")), ([1], [2]))
        p = plan(confiance=([c(1, "a_qualifier")], [c(2, "a_qualifier")]))
        self.assertEqual(actions(p, "confiance", "fermer"), [2])
        p = plan(confiance=([], [c(2, "a_qualifier")]))
        self.assertEqual(actions(p, "confiance", "reporter"), [2])

    def test_relation_auto_et_doublon(self):
        def r(i, de, vers, type_="pere", au=None):
            return {"id": i, "de_personne_id": de, "vers_personne_id": vers, "type": type_, "valide_au": au}
        g = [r(1, G, 1)]
        a = [r(2, A, 1), r(3, A, G, "meme"), r(4, 7, A, "client"), r(5, A, 8, "collegue")]
        p = plan(relation=(g, a))
        self.assertEqual(actions(p, "relation", "fermer"), [2, 3])     # doublon de (G, 1) ; auto-relation
        self.assertEqual(actions(p, "relation", "reporter"), [4, 5])
        col = {x["id"]: x["colonne"] for x in p["actions"] if x["table"] == "relation"}
        self.assertEqual((col[4], col[5]), ("vers_personne_id", "de_personne_id"))
        self.assertTrue(next(x for x in p["actions"] if x["id"] == 3)["reste"])

    def test_style_perimetre(self):
        def s(i, statut, sujet=None, au=None):
            return {"id": i, "groupe_id": None, "canal_type": None, "canal_id": None, "sujet_id": sujet, "statut": statut,
                    "valide_au": au}
        p = plan(style_titulaire=([s(1, "valide"), s(2, "propose", 4)], [s(3, "valide"), s(4, "propose"), s(5, "propose", 4),
                                                                      s(6, "refuse"), s(7, "valide", 9)]))
        self.assertEqual(actions(p, "style_titulaire", "fermer"), [3, 5])
        self.assertEqual(actions(p, "style_titulaire", "reporter"), [4, 6, 7])


class TestAutres(unittest.TestCase):
    def test_regle_mode_meme_perimetre_jamais_dupliquee(self):
        base = {"mandat_id": 1, "canal_id": None, "canal_type": None, "groupe_id": None, "sujet_id": None,
                "envoi": "auto", "marque": "ninja", "texte_marque": None, "defaut_systeme": 0}
        p = plan(regle_mode=([dict(base, id=1)], [dict(base, id=2), dict(base, id=3, envoi="jamais"),
                                                  dict(base, id=4, sujet_id=8)]))
        self.assertEqual(actions(p, "regle_mode", "ignorer"), [2, 3])
        self.assertEqual(actions(p, "regle_mode", "reporter"), [4])
        self.assertIn("identique", p["conflits"][0]["raison"])
        self.assertIn("prévaut", p["conflits"][1]["raison"])

    def test_uniques_laissees_sur_l_absorbee(self):
        p = plan(dossier_personne=([{"id": 1, "dossier_id": 3}], [{"id": 2, "dossier_id": 3}, {"id": 4, "dossier_id": 5}]),
                 journal_personne=([{"id": 1, "journal_id": 3}], [{"id": 2, "journal_id": 3}]))
        self.assertEqual(actions(p, "dossier_personne", "ignorer"), [2])
        self.assertEqual(actions(p, "dossier_personne", "reporter"), [4])
        self.assertEqual(actions(p, "journal_personne", "ignorer"), [2])

    def test_simples_toujours_reportes(self):
        p = plan(message=([], [{"id": 1}, {"id": 2}]), canal_membre=([], [{"id": 3}]), journal=([], [{"id": 4}]))
        self.assertEqual(p["comptes"]["message.auteur_personne_id"], {"reporter": 2})
        self.assertEqual(p["conflits"], [])

    def test_alias_nom_et_slug_de_l_absorbee(self):
        p = plan(personne_alias=([{"id": 1, "alias_normalise": "dominique m"}], [{"id": 2, "alias_normalise": "dominique externe"}]))
        self.assertEqual([a["alias"] for a in p["alias_a_ajouter"]], ["dominique-externe"])   # « Dominique M. » existe déjà
        self.assertEqual({a["origine"] for a in p["alias_a_ajouter"]}, {"import"})
        self.assertEqual(p["categorie"], "famille")

    def test_regrouper(self):
        p = plan(message=([], [{"id": 1}]), fait_personne=([{"id": 1, "attribut": "a", "valeur": "x", "valide_au": None}],
                                                           [{"id": 2, "attribut": "a", "valeur": "y", "valide_au": None}]))
        r = fusion.regrouper(p["actions"])
        self.assertEqual(r["message.auteur_personne_id"], {"reporter": [1]})
        self.assertEqual(r["fait_personne.personne_id"]["fermer"][0]["id"], 2)


class TestDoublons(unittest.TestCase):
    P = [{"id": i, "slug": s, "nom": n, "nature": "humain", "est_titulaire": 0} for i, s, n in (
        (1, "ticket-center", "Ticket Center"), (2, "dsi-ticket-center", "DSI Ticket Center (Exemple)"),
        (3, "marie-durand", "Marie Durand"), (4, "marie-durand-2", "Marie Durand"), (5, "paul-x", "Paul X"),
        (6, "paul-y", "Paul Y"), (7, "titulaire", "Camille"), (8, "titulaire-2", "Camille"))]

    def test_candidats(self):
        P = [dict(p, est_titulaire=1 if p["id"] == 7 else 0) for p in self.P]
        r = fusion.candidats_doublons(P, [{"personne_id": 5, "alias_normalise": "p x"}, {"personne_id": 6, "alias_normalise": "p x"}],
                                      [{"personne_id": 1, "type": "mail", "valeur": "A@x.fr"},
                                       {"personne_id": 6, "type": "mail", "valeur": "a@x.fr"}])
        paires = {(c["a"]["id"], c["b"]["id"]): c["raisons"] for c in r}
        self.assertIn((1, 2), paires)
        self.assertIn((3, 4), paires)
        self.assertEqual(len(paires[(3, 4)]), 2)            # même nom + slug proche
        self.assertIn((5, 6), paires)                       # alias partagé
        self.assertIn((1, 6), paires)                       # même adresse
        self.assertFalse(any(7 in k for k in paires))       # Camille jamais proposé


if __name__ == "__main__":
    unittest.main()
