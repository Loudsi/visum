"""Tests du lot N15 (recherche sémantique) : PURS. Aucun modèle chargé, aucune base, aucun socket, aucun processus réel."""
import json
import unittest
from array import array

from assistant import embeddings as emb
from assistant.noyau import recherche as rch
from assistant.noyau import schema


class TestDocuments(unittest.TestCase):
    def test_message_objet_et_corps(self):
        d = rch.doc_message({"id": 7, "objet": "Migration", "corps_texte": "Le cluster Kubernetes passe en v2."})
        self.assertEqual((d["table"], d["id"]), ("message", 7))
        self.assertEqual(d["texte"], "Migration Le cluster Kubernetes passe en v2.")
        self.assertEqual(d["hash"], rch.hash_texte(d["texte"]))

    def test_trop_court_non_indexe(self):
        self.assertIsNone(rch.doc_message({"id": 1, "objet": "ok", "corps_texte": " .. "}))
        self.assertIsNone(rch.doc_message({"id": 1, "objet": None, "corps_texte": None}))

    def test_troncature_et_espaces(self):
        d = rch.doc_message({"id": 1, "objet": "", "corps_texte": "mot   " * 1000})
        self.assertLessEqual(len(d["texte"]), rch.MAX_CHARS)
        self.assertNotIn("  ", d["texte"])

    def test_hash_stable_et_sensible(self):
        self.assertEqual(rch.hash_texte("a"), rch.hash_texte("a"))
        self.assertNotEqual(rch.hash_texte("a"), rch.hash_texte("b"))
        self.assertEqual(len(rch.hash_texte("a")), 64)

    def test_personne_agregee(self):
        d = rch.doc_personne({"id": 3, "nom": "Karim Nadi", "fonction": "architecte", "organisation": "Exemple",
                              "faits": [("langue", "fr")], "notes": ["parle de Kubernetes"], "sujets": ["Famille (frère)"],
                              "relations": ["frère de Camille"], "confiance": "haute"})
        for morceau in ("Karim Nadi", "architecte", "Exemple", "langue : fr", "Kubernetes", "Famille", "frère de Camille", "confiance haute"):
            self.assertIn(morceau, d["texte"])
        self.assertEqual(d["table"], "personne")

    def test_personne_identite_d_abord(self):
        d = rch.doc_personne({"id": 1, "nom": "B M", "fonction": "Directeur", "organisation": "Exemple",
                              "faits": [("style_ton", "direct"), ("lien_titulaire", "Père de Camille")],
                              "relations": [rch.texte_relation("parent_de", "Camille", True)]})
        self.assertLess(d["texte"].index("Père de Camille"), d["texte"].index("Directeur"))
        self.assertLess(d["texte"].index("Directeur"), d["texte"].index("style ton"))
        self.assertEqual(rch.texte_relation("manager_de", "X", False), "managé par X")
        self.assertEqual(rch.texte_relation("autre_type", "X", True), "autre type X")

    def test_autres_types(self):
        self.assertEqual(rch.doc_sujet({"id": 1, "libelle": "Famille", "mots_cles": "parents frère"})["texte"], "Famille parents frère")
        self.assertEqual(rch.doc_dossier({"id": 1, "titre": "Dossier CIR", "sujet_libelle": None})["table"], "dossier")
        self.assertEqual(rch.doc_decision({"id": 1, "texte": "Toujours vouvoyer"})["table"], "decision")
        self.assertEqual(rch.doc_lecon({"id": 1, "texte": "Vérifier avant d'affirmer"})["table"], "lecon")
        self.assertEqual(rch.doc_note({"id": 1, "texte": "Aime les réponses brèves"})["table"], "note")
        self.assertEqual(rch.doc_evenement({"id": 1, "sujet": "Comité de pilotage", "organisateur_nom": "A. B."})["texte"],
                         "Comité de pilotage A. B.")

    def test_prefixes_de_tache(self):
        self.assertEqual(rch.prefixe("multilingual-e5-small", "document"), "passage: ")
        self.assertEqual(rch.prefixe("multilingual-e5-small", "requete"), "query: ")
        self.assertEqual(rch.prefixe("paraphrase-multilingual-MiniLM-L12-v2", "requete"), "")
        with self.assertRaises(ValueError):
            rch.prefixe("multilingual-e5-small", "autre")


class TestIndexation(unittest.TestCase):
    D = [{"table": "message", "id": i, "texte": "t%d" % i, "hash": "h%d" % i} for i in range(1, 5)]

    def test_decision(self):
        self.assertEqual(rch.decision_indexation(None, "a"), "nouveau")
        self.assertEqual(rch.decision_indexation("a", "b"), "modifie")
        self.assertEqual(rch.decision_indexation("a", "a"), "inchange")

    def test_plan_modifies_d_abord_et_orphelins(self):
        existants = {("message", 1): "h1", ("message", 2): "AUTRE", ("message", 9): "h9"}
        a_faire, comptes, orph = rch.plan_indexation(self.D, existants)
        self.assertEqual([d["id"] for d in a_faire], [2, 3, 4])
        self.assertEqual(comptes, {"nouveau": 2, "modifie": 1, "inchange": 1})
        self.assertEqual(orph, [("message", 9)])

    def test_lots_et_budget(self):
        self.assertEqual([len(x) for x in rch.decouper_lots(list(range(10)), 4)], [4, 4, 2])
        self.assertEqual(rch.decouper_lots([], 4), [])
        self.assertEqual(rch.decouper_lots([1, 2], 0), [[1], [2]])
        self.assertEqual(rch.budget_restant(20, 5), 15)
        self.assertEqual(rch.budget_restant(20, 30), 0)
        self.assertEqual(rch.budget_restant(None, 30), float("inf"))

    def test_budget_de_passe(self):
        self.assertEqual(rch.budget_passe(True, False, 20, 100), 20)
        self.assertEqual(rch.budget_passe(True, False, 20, 7), 7)
        self.assertEqual(rch.budget_passe(False, False, 20, 100), 0)         # hors créneau : rien
        self.assertEqual(rch.budget_passe(False, True, 20, 100), 5)          # hors créneau, chat de notes : petit budget
        self.assertEqual(rch.budget_passe(True, False, 20, -3), 0)


class TestVecteurs(unittest.TestCase):
    def test_normalisation(self):
        v = rch.normaliser([3.0, 4.0])
        self.assertAlmostEqual(rch.produit_scalaire(v, v), 1.0, places=6)
        self.assertEqual(list(rch.normaliser([0.0, 0.0])), [0.0, 0.0])

    def test_cosinus(self):
        a, b, c = rch.normaliser([1, 0]), rch.normaliser([1, 1]), rch.normaliser([0, 1])
        self.assertAlmostEqual(rch.produit_scalaire(a, b), 2 ** -0.5, places=5)
        self.assertAlmostEqual(rch.produit_scalaire(a, c), 0.0, places=6)

    def test_octets_aller_retour(self):
        v = rch.normaliser([1, 2, 3])
        self.assertEqual(list(rch.depuis_octets(rch.vers_octets(v))), list(v))
        self.assertEqual(len(rch.vers_octets(v)), 12)

    def test_classer(self):
        cands = [("a", rch.vers_octets(rch.normaliser([1, 0]))), ("b", rch.vers_octets(rch.normaliser([1, 1]))),
                 ("c", rch.vers_octets(rch.normaliser([0, 1])))]
        r = rch.classer(rch.normaliser([1, 0.1]), cands, 2)
        self.assertEqual([c for _, c in r], ["a", "b"])

    def test_rrf(self):
        f = rch.fusion_rrf([["a", "b", "c"], ["c", "a"]])
        self.assertEqual([c for c, _ in f], ["a", "c", "b"])
        self.assertAlmostEqual(dict(f)["a"], 1 / 61 + 1 / 62, places=9)
        self.assertEqual(rch.fusion_rrf([]), [])
        self.assertEqual([c for c, _ in rch.fusion_rrf([["x"], ["y"]])], ["x", "y"])      # égalité : premier classement

    def test_requete_lexicale(self):
        self.assertEqual(rch.requete_lexicale("migration Kubernetes"), '"migration" OR "Kubernetes"')
        self.assertEqual(rch.requete_lexicale("le un de"), "")
        self.assertEqual(rch.requete_lexicale("avec Kubernetes kubernetes"), '"Kubernetes"')


class FauxProcessus:
    """Processus enfant simulé : répond par des vecteurs figés, ou échoue."""

    def __init__(self, reponses):
        self.reponses, self.ecrit, self.ferme = list(reponses), [], False

    def ecrire(self, ligne):
        self.ecrit.append(json.loads(ligne))

    def lire(self, timeout):
        r = self.reponses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def fermer(self):
        self.ferme = True


class TestMoteur(unittest.TestCase):
    def reglages(self):
        return emb.Reglages(None)

    def test_parsing_reponse(self):
        v = emb.analyser_reponse('{"vecteurs": [[3, 4], [0, 2]]}', 2)
        self.assertAlmostEqual(v[0][0], 0.6, places=5)
        self.assertAlmostEqual(v[1][1], 1.0, places=5)

    def test_reponses_invalides(self):
        for ligne in ("pas du json", "[]", '{"erreur": "boum"}', '{"vecteurs": []}', '{"vecteurs": [[1],[1,2]]}',
                      '{"vecteurs": [["a"]]}', '{"vecteurs": [[1]]}'):
            with self.assertRaises(emb.ErreurMoteur, msg=ligne):
                emb.analyser_reponse(ligne, 2)

    def test_prefixes_envoyes_et_fermeture(self):
        faux = FauxProcessus(['{"pret": true, "dim": 2}', '{"vecteurs": [[1, 0]]}', '{"vecteurs": [[0, 1]]}'])
        with emb.Moteur(self.reglages(), lanceur=lambda c, e: faux, verifier=False) as m:
            m.embarquer(["bonjour"], "document")
            m.embarquer(["famille"], "requete")
        self.assertEqual(faux.ecrit[0]["textes"], ["passage: bonjour"])
        self.assertEqual(faux.ecrit[1]["textes"], ["query: famille"])
        self.assertTrue(faux.ferme)

    def test_commande_nice_et_threads(self):
        r = emb.Reglages(None)
        c = emb.commande_travailleur(r)
        self.assertEqual(c[:3], ["nice", "-n", "15"])
        self.assertIn("-I", c)
        self.assertEqual(c[c.index("--threads") + 1], "2")

    def test_echec_du_moteur_leve_erreur_moteur(self):
        faux = FauxProcessus(['{"pret": true, "dim": 2}', emb.ErreurMoteur("délai")])
        with self.assertRaises(emb.ErreurMoteur):
            with emb.Moteur(self.reglages(), lanceur=lambda c, e: faux, verifier=False) as m:
                m.embarquer(["x"], "document")
        self.assertTrue(faux.ferme)

    def test_demarrage_refuse(self):
        faux = FauxProcessus(['{"erreur": "ImportError: onnxruntime"}'])
        with self.assertRaises(emb.ErreurMoteur):
            emb.Moteur(self.reglages(), lanceur=lambda c, e: faux, verifier=False).__enter__()

    def test_non_installe(self):
        r = emb.Reglages(None)
        r.systeme = "linux"
        r.venv, r.dossier_modeles = "/inexistant/venv", "/inexistant/modeles"
        manque = emb.verifier_installation(r)
        self.assertEqual(len(manque), 3)
        with self.assertRaises(emb.NonInstalle) as c:
            emb.Moteur(r).__enter__()
        self.assertIn("assistant recherche installer", str(c.exception))

    def test_texte_vide_sans_appel(self):
        self.assertEqual(emb.Moteur(self.reglages(), verifier=False).embarquer([], "document"), [])


@unittest.skipIf(len(schema.MIGRATIONS) == 1, "squashed public schema")
class TestMigration(unittest.TestCase):
    def test_migration_13(self):
        sql = schema.MIGRATIONS[13]
        for mot in ("CREATE TABLE embedding", "hash_texte", "vecteur BLOB", "embedding_etat",
                    "UNIQUE INDEX embedding_u ON embedding (objet_table, objet_id, modele)"):
            self.assertIn(mot, sql)
        self.assertEqual(sorted(schema.MIGRATIONS), list(range(1, max(schema.MIGRATIONS) + 1)))


if __name__ == "__main__":
    unittest.main()
