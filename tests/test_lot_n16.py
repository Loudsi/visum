"""Lot N16 (suite d') : document « personne » complet, masquage des secrets, déclassement des automates. Tests PURS :
ni base (même en mémoire), ni modèle, ni réseau."""
import unittest

from assistant.noyau import recherche as rch

M = rch.MASQUE


class TestDocumentPersonne(unittest.TestCase):
    COMPLET = {"id": 7, "nom": "Dominique Lemaire", "nature": "humain", "alias": ["Dominique", "Papa"], "fonction": "retraité",
               "organisation": "Lemaire SARL",
               "faits": [("entite", "Famille Lemaire"), ("lien_titulaire", "père de Camille"), ("fonction", "retraité"),
                         ("style_ton", "tendre, tutoiement"), ("recrutement", "rien sans Camille"), ("consigne", "ne jamais engager"),
                         ("contexte", "vit dans le sud"), ("responsable", "Camille")],
               "sujets": [("Famille (sujets privés de Camille)", "famille", "père"), "Vacances"],
               "notes": ["Appeler le dimanche"], "relations": [rch.texte_relation("parent_de", "Camille Lemaire", True)],
               "groupes": ["Famille proche"], "dossiers": ["Succession maison"], "confiance": "haute"}

    def test_tous_les_elements_dans_l_ordre(self):
        t = rch.doc_personne(self.COMPLET)["texte"]
        ordre = ["Dominique Lemaire", "alias : Dominique, Papa", "père de Camille", "retraité", "Lemaire SARL", "entité Famille Lemaire",
                 "consigne : ne jamais engager", "tendre, tutoiement", "recrutement : rien sans Camille",
                 "famille", "rôle père", "Appeler le dimanche", "parent (père, mère, famille) de Camille Lemaire",
                 "Famille proche", "Succession maison", "confiance haute"]
        pos = [t.index(x) for x in ordre]
        self.assertEqual(pos, sorted(pos), t)
        self.assertIn("[famille]", t)

    def test_faits_prioritaires_avant_les_autres_et_valeurs_gardees(self):
        t = rch.doc_personne(self.COMPLET)["texte"]
        self.assertLess(t.index("contexte : vit dans le sud"), t.index("consigne : ne jamais engager"))
        self.assertLess(t.index("consigne : ne jamais engager"), t.index("responsable : Camille"))
        self.assertIn("recrutement : rien sans Camille", t)

    def test_chaque_changement_change_le_hash(self):
        base = rch.doc_personne(self.COMPLET)["hash"]
        variantes = [("faits", self.COMPLET["faits"] + [("langue", "fr")]), ("sujets", self.COMPLET["sujets"] + ["Autre"]),
                     ("notes", ["Autre note"]), ("relations", ["manager de X"]), ("groupes", []), ("dossiers", []),
                     ("confiance", "moyenne"), ("alias", ["Ben"]), ("sujets", [("Famille (sujets privés de Camille)", "famille", "mère")])]
        for cle, val in variantes:
            self.assertNotEqual(rch.doc_personne(dict(self.COMPLET, **{cle: val}))["hash"], base, cle)
        self.assertEqual(rch.doc_personne(dict(self.COMPLET))["hash"], base)

    def test_lien_sujet_seul_change_le_texte(self):
        sans = dict(self.COMPLET, sujets=None)
        avec = dict(sans, sujets=[("Famille", "famille", None)])
        self.assertNotEqual(rch.doc_personne(sans)["hash"], rch.doc_personne(avec)["hash"])
        self.assertIn("famille", rch.doc_personne(avec)["texte"])

    def test_borne_de_taille_et_ordre_d_importance(self):
        gros = dict(self.COMPLET, faits=self.COMPLET["faits"] + [("blabla%d" % i, "x" * 400) for i in range(20)],
                    notes=["n" * 500] * 10, sujets=["s" * 500] * 10)
        d = rch.doc_personne(gros)
        self.assertLessEqual(len(d["texte"]), rch.MAX_CHARS_PERSONNE)
        self.assertTrue(d["texte"].startswith("Dominique Lemaire"))
        self.assertIn("père de Camille", d["texte"])
        self.assertIn("recrutement : rien sans Camille", d["texte"])
        self.assertIn("parent (père, mère, famille) de Camille Lemaire", d["texte"])      # relations : pas chassées par les notes
        self.assertIn("confiance haute", d["texte"])

    def test_nature_non_humaine_et_identite_minimale(self):
        t = rch.doc_personne({"id": 1, "nom": "Newsletter Truc", "nature": "liste"})["texte"]
        self.assertIn("nature liste", t)
        self.assertIsNone(rch.doc_personne({"id": 2, "nom": "Zz"}))


class TestMasquage(unittest.TestCase):
    def verifie(self, texte, attendu):
        self.assertEqual(rch.masquer_secrets(texte), attendu)

    def test_etiquettes_avec_separateur(self):
        for etiq in ("mot de passe", "Mot de passe", "password", "passwd", "pwd", "mdp", "MDP", "pass", "token", "secret", "api key",
                     "api_key", "apikey", "clé API", "cle api"):
            for sep in (" : ", ": ", "=", " = "):
                self.verifie("%s%sTr0ub4dor&3 merci" % (etiq, sep), "%s%s%s merci" % (etiq, sep, M))

    def test_est_et_espace(self):
        self.verifie("le mot de passe est Sup3rSecret", "le mot de passe est %s" % M)
        self.verifie("password is: abc123", "password is: %s" % M)
        self.verifie("mdp Abc12345", "mdp %s" % M)
        self.verifie("Mot de passe temporaire : T3mp!", "Mot de passe temporaire : %s" % M)

    def test_ponctuation_et_guillemets_conserves(self):
        self.verifie("mdp : 'abc123'.", "mdp : '%s'." % M)
        self.verifie("Le mot de passe (Abc123) ok", "Le mot de passe (%s) ok" % M)
        self.verifie("**mdp** : zzz", "**mdp** : %s" % M)

    def test_etiquette_conservee_valeur_masquee_une_seule_fois(self):
        self.verifie("mdp : %s" % M, "mdp : %s" % M)
        t = "identifiant : jkervadec mot de passe : Abc123!x"
        self.assertEqual(rch.masquer_secrets(rch.masquer_secrets(t)), rch.masquer_secrets(t))

    def test_identifiant_conserve(self):
        self.verifie("identifiant : jkervadec mot de passe : Abc123!x", "identifiant : jkervadec mot de passe : %s" % M)
        self.verifie("login: bob / Zz9!kQ2w", "login: bob / %s" % M)
        self.verifie("identifiant : jkervadec / Pass1234!", "identifiant : jkervadec / %s" % M)
        self.verifie("user: bob, merci", "user: bob, merci")
        self.verifie("login: bob / merci", "login: bob / merci")

    def test_mot_ordinaire_apres_etiquette_sans_separateur(self):
        self.verifie("le mot de passe de la box change", "le mot de passe de la box change")
        self.verifie("pass the salt", "pass the salt")
        self.verifie("mot de passe est le même", "mot de passe est le même")
        self.verifie("sans mot de passe", "sans mot de passe")

    def test_faux_positif_assume(self):
        self.assertIn(M, rch.masquer_secrets("secret professionnel"))

    def test_bearer(self):
        self.verifie("Authorization: Bearer abcdefghij1234", "Authorization: Bearer %s" % M)
        self.verifie("bearer abcdefghij1234", "bearer %s" % M)

    def test_jetons_reconnaissables(self):
        for j in ("eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0.abcdef-ghi", "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxIn0", "sk-abcdefghijklmnopqrstuvwx",
                  "gh" + "p_abcdefghijklmnopqrstuvwxyz0123", "AK" + "IAABCDEFGHIJKLMNOP", "xoxb-1234567890-abcdefghij", "xoxa-1234567890-abcdefghij",
                  "xoxp-1234567890-abcdefghij"):
            self.verifie("voici %s fin" % j, "voici %s fin" % M)

    def test_suites_longues(self):
        self.verifie("clé a3f9c2b1d4e5f60718293a4b5c6d7e8f9a0b1c2d ok", "clé %s ok" % M)
        self.verifie("x Abcdef0123456789ABCDEFghijkl0123456789ab y", "x %s y" % M)
        self.verifie("court a3f9c2b1d4e5f607 ok", "court a3f9c2b1d4e5f607 ok")
        self.verifie("slug reunion-comite-pilotage-budget-annuel-2026 ok", "slug reunion-comite-pilotage-budget-annuel-2026 ok")

    def test_urls_et_chemins_de_fichiers_intacts(self):
        for t in ("voir https://sp.exemple.com/files/Abcdef0123456789ABCDEF0123456789abcdef ok",
                  "/home/u/Abcdef0123456789ABCDEF0123456789abcdef.pdf", "https://x.fr/a3f9c2b1d4e5f60718293a4b5c6d7e8f9a0b1c2d"):
            self.verifie(t, t)

    def test_chaine_de_connexion(self):
        self.verifie("postgres://admin:Hunter22@db.exemple.com:5432/x", "postgres://admin:%s@db.exemple.com:5432/x" % M)
        self.verifie("https://u:pw@h/p", "https://u:%s@h/p" % M)
        self.verifie("https://exemple.com:8080/chemin", "https://exemple.com:8080/chemin")

    def test_texte_ordinaire_inchange(self):
        for t in ("Bonjour, on se voit demain à 10h pour le comité.", "", "Réunion famille dimanche", None):
            self.verifie(t, t)

    def test_plusieurs_secrets_dans_un_texte(self):
        t = "login: bob / Zz9!kQ2w et token: abcdef puis mdp=zzz"
        r = rch.masquer_secrets(t)
        for fuite in ("Zz9!kQ2w", "abcdef", "zzz"):
            self.assertNotIn(fuite, r)
        self.assertIn("login: bob", r)


class TestAutomates(unittest.TestCase):
    def test_classer_facteur(self):
        cands = [(("message", 1), rch.vers_octets(rch.normaliser([1.0, 0.0]))), (("message", 2), rch.vers_octets(rch.normaliser([0.9, 0.3])))]
        q = rch.normaliser([1.0, 0.0])
        sans = rch.classer(q, cands, 2)
        self.assertEqual([c for _, c in sans], [("message", 1), ("message", 2)])
        avec = rch.classer(q, cands, 2, lambda cle: rch.FACTEUR_AUTOMATE if cle == ("message", 1) else 1.0)
        self.assertEqual([c for _, c in avec], [("message", 2), ("message", 1)])
        self.assertAlmostEqual(dict((c, s) for s, c in avec)[("message", 1)], 0.5, places=5)

    def test_deprioriser_lexical(self):
        cles = [("message", 1), ("message", 2), ("message", 3)]
        self.assertEqual(rch.deprioriser(cles, {("message", 1)}), [("message", 2), ("message", 3), ("message", 1)])
        self.assertEqual(rch.deprioriser(cles, set()), cles)


class TestLexicalFiches(unittest.TestCase):
    DOCS = [(("personne", 1), "Jérôme Lemaire père de Camille. sujets : Famille [famille]. relations : parent (père, mère, famille) de Camille"),
            (("personne", 2), "Marco Bellini Directeur Canada. consigne : recrutement : rien sans Camille"),
            (("personne", 3), "Marie Kervadec architecte Kubernetes"),
            (("sujet", 9), "Famille (sujets privés de Camille)")]

    def test_mots_utiles(self):
        self.assertEqual(rch.mots_utiles("le recrutement au Canada de Paul"), ["recrutement", "Canada", "Paul"])
        self.assertEqual(rch.mots_utiles("a b c"), [])
        self.assertEqual(rch.requete_lexicale("migration Kubernetes"), '"migration" OR "Kubernetes"')

    def test_un_mot_exact_remonte_la_fiche(self):
        r = rch.classer_lexical(rch.mots_utiles("recrutement Canada"), self.DOCS, 10)
        self.assertEqual(r[0], ("personne", 2))
        self.assertNotIn(("personne", 3), r)

    def test_famille_ordre_et_accents_racines(self):
        r = rch.classer_lexical(["famille"], self.DOCS, 10)
        self.assertEqual(set(r), {("personne", 1), ("sujet", 9)})
        self.assertEqual(rch.classer_lexical(["familial"], self.DOCS, 10)[0] in {("personne", 1), ("sujet", 9)}, True)
        self.assertEqual(rch.classer_lexical(["Jerome"], self.DOCS, 10), [("personne", 1)])

    def test_limite_et_vide(self):
        self.assertEqual(len(rch.classer_lexical(["famille"], self.DOCS, 1)), 1)
        self.assertEqual(rch.classer_lexical([], self.DOCS, 5), [])
        self.assertEqual(rch.classer_lexical(["zzzzzz"], self.DOCS, 5), [])
        self.assertEqual(rch.classer_lexical(["famille"], [], 5), [])


if __name__ == "__main__":
    unittest.main()
