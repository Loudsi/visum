"""Tests purs du style de Camille (assistant/noyau/style.py) : pas de base, pas de réseau."""
import unittest

from assistant.noyau import style as s


def L(id, statut="valide", **kw):
    base = {"id": id, "personne_id": None, "groupe_id": None, "canal_type": None, "canal_id": None, "sujet_id": None,
            "tutoiement": "inconnu", "registre": "inconnu", "longueur": "inconnu", "emojis": "inconnu",
            "ouverture": None, "cloture": None, "langue": None, "notes": None, "exemples": None,
            "confiance": "moyenne", "statut": statut, "valide_au": None}
    base.update(kw)
    return base


CTX = {"personne_id": 3, "groupes": [7], "canal_id": 11, "canal_type": "chat_1a1", "sujet_id": 5}


class TestResolution(unittest.TestCase):
    def test_aucune_ligne(self):
        r = s.resoudre_style([], CTX)
        self.assertEqual(r["validation"], "aucun")
        self.assertEqual(r["style"]["tutoiement"], "inconnu")
        self.assertEqual(r["lignes_utilisees"], [])

    def test_ligne_hors_contexte_ignoree(self):
        r = s.resoudre_style([L(1, personne_id=99, tutoiement="tu")], CTX)
        self.assertEqual(r["validation"], "aucun")

    def test_personne_avant_groupe_avant_aucune(self):
        lignes = [L(1, tutoiement="vous"), L(2, groupe_id=7, tutoiement="variable"), L(3, personne_id=3, tutoiement="tu")]
        self.assertEqual(s.resoudre_style(lignes, CTX)["style"]["tutoiement"], "tu")
        self.assertEqual(s.resoudre_style(lignes[:2], CTX)["style"]["tutoiement"], "variable")

    def test_sujet_precis_avant_tous_puis_canal(self):
        lignes = [L(1, personne_id=3, registre="cordial"), L(2, personne_id=3, sujet_id=5, registre="technique"),
                  L(3, personne_id=3, canal_id=11, registre="familier")]
        # sujet précis prime sur canal précis (ordre : personne, sujet, canal)
        self.assertEqual(s.resoudre_style(lignes, CTX)["style"]["registre"], "technique")
        self.assertEqual(s.resoudre_style([lignes[0], lignes[2]], CTX)["style"]["registre"], "familier")

    def test_canal_precis_avant_type_avant_tous(self):
        lignes = [L(1, registre="formel"), L(2, canal_type="chat_1a1", registre="cordial"),
                  L(3, canal_id=11, registre="familier")]
        self.assertEqual(s.resoudre_style(lignes, CTX)["style"]["registre"], "familier")
        self.assertEqual(s.resoudre_style(lignes[:2], CTX)["style"]["registre"], "cordial")
        autre = dict(CTX, canal_type="conversation_mail", canal_id=12)
        self.assertEqual(s.resoudre_style(lignes, autre)["style"]["registre"], "formel")

    def test_fusion_champ_par_champ_inconnu_complete(self):
        lignes = [L(1, personne_id=3, tutoiement="tu", registre="inconnu", exemples='["Salut Jean"]'),
                  L(2, registre="formel", tutoiement="vous", longueur="courte", confiance="haute")]
        r = s.resoudre_style(lignes, CTX)
        self.assertEqual((r["style"]["tutoiement"], r["style"]["registre"], r["style"]["longueur"]),
                         ("tu", "formel", "courte"))
        self.assertEqual(r["style"]["exemples"], ["Salut Jean"])
        self.assertEqual(r["champs_source"]["registre"], 2)
        self.assertEqual(r["lignes_utilisees"], [1, 2])
        self.assertEqual(r["style"]["confiance"], "moyenne")      # la plus faible des lignes qui contribuent

    def test_ligne_sans_apport_non_utilisee(self):
        r = s.resoudre_style([L(1, personne_id=3, tutoiement="tu"), L(2, tutoiement="vous")], CTX)
        self.assertEqual(r["lignes_utilisees"], [1])

    def test_valide_avant_propose_sans_melange(self):
        lignes = [L(1, "propose", personne_id=3, sujet_id=5, tutoiement="tu", registre="familier"),
                  L(2, "valide", tutoiement="vous")]
        r = s.resoudre_style(lignes, CTX)
        self.assertEqual(r["validation"], "valide")
        self.assertEqual(r["style"]["tutoiement"], "vous")
        self.assertEqual(r["style"]["registre"], "inconnu")       # le registre proposé n'entre pas dans un style validé
        self.assertTrue(any("#1" in e and "ignorée" in e for e in r["explication"]))

    def test_propose_seule_marquee_non_validee(self):
        r = s.resoudre_style([L(1, "propose", personne_id=3, tutoiement="tu")], CTX)
        self.assertEqual(r["validation"], "non_validee")
        self.assertEqual(r["style"]["tutoiement"], "tu")

    def test_refusee_et_close_ignorees(self):
        r = s.resoudre_style([L(1, "refuse", personne_id=3, tutoiement="tu"),
                              L(2, "valide", personne_id=3, tutoiement="vous", valide_au="2026-10-01T00:00:00Z")], CTX)
        self.assertEqual(r["validation"], "aucun")

    def test_egalite_la_plus_recente(self):
        r = s.resoudre_style([L(1, personne_id=3, registre="formel"), L(2, personne_id=3, registre="familier")], CTX)
        self.assertEqual(r["style"]["registre"], "familier")

    def test_ligne_personne_et_canal_exige_les_deux(self):
        ligne = L(1, personne_id=3, canal_id=99, tutoiement="tu")
        self.assertEqual(s.resoudre_style([ligne], CTX)["validation"], "aucun")

    def test_groupes_absents_du_contexte(self):
        self.assertEqual(s.resoudre_style([L(1, groupe_id=7, tutoiement="tu")], {"personne_id": 3})["validation"], "aucun")

    def test_explication_dit_les_champs_manquants(self):
        r = s.resoudre_style([L(1, personne_id=3, tutoiement="tu")], CTX)
        self.assertTrue(any(e.startswith("champ registre") for e in r["explication"]))


def bon(**kw):
    p = {"personne": "Jean Kervadec", "tutoiement": "tu", "registre": "familier", "confiance": "moyenne"}
    p.update(kw)
    return p


class TestValidation(unittest.TestCase):
    def test_ok(self):
        self.assertEqual(s.valider_proposition(bon(exemples=["Salut Jean"], canal_type="chat_1a1")), (True, []))

    def test_personne_obligatoire(self):
        self.assertFalse(s.valider_proposition(bon(personne=""))[0])
        p = bon()
        del p["personne"]
        self.assertFalse(s.valider_proposition(p)[0])

    def test_enums_et_champs_inconnus(self):
        ok, err = s.valider_proposition(bon(tutoiement="toi", truc=1, confiance="certaine"))
        self.assertFalse(ok)
        self.assertEqual(len(err), 3)

    def test_canal_et_type_exclusifs(self):
        self.assertFalse(s.valider_proposition(bon(canal="Projet", canal_type="chat_groupe"))[0])
        self.assertFalse(s.valider_proposition(bon(canal_type="sms"))[0])

    def test_exemples(self):
        self.assertFalse(s.valider_proposition(bon(exemples="Salut"))[0])
        self.assertFalse(s.valider_proposition(bon(exemples=["ok", ""]))[0])
        self.assertFalse(s.valider_proposition(bon(exemples=["x"] * 11))[0])
        self.assertFalse(s.valider_proposition(bon(exemples=["x" * 300]))[0])

    def test_rien_d_informatif(self):
        ok, err = s.valider_proposition({"personne": "x", "tutoiement": "inconnu", "notes": "  "})
        self.assertFalse(ok)
        self.assertIn("aucun champ de style", err[0])

    def test_longueurs_et_non_objet(self):
        self.assertFalse(s.valider_proposition(bon(notes="x" * 601))[0])
        self.assertFalse(s.valider_proposition("texte")[0])


class TestServicesPurs(unittest.TestCase):
    def test_normaliser_et_comparer(self):
        from assistant import services_style as ss
        v = ss.normaliser_valeurs({"tutoiement": "tu", "ouverture": " Salut ", "exemples": ["a"], "notes": "  "})
        self.assertEqual((v["registre"], v["ouverture"], v["notes"], v["confiance"]), ("inconnu", "Salut", None, "faible"))
        self.assertEqual(v["exemples"], '["a"]')
        ligne = dict(v, id=1)
        self.assertTrue(ss.memes_valeurs(ligne, ss.normaliser_valeurs({"tutoiement": "tu", "ouverture": "Salut",
                                                                        "exemples": ["a"]})))
        self.assertFalse(ss.memes_valeurs(ligne, ss.normaliser_valeurs({"tutoiement": "vous", "ouverture": "Salut",
                                                                         "exemples": ["a"]})))

    def test_tutoiement_depuis_fait(self):
        from assistant import services_style as ss
        self.assertEqual(ss.tutoiement_depuis_fait("tutoiement"), "tu")
        self.assertEqual(ss.tutoiement_depuis_fait("vouvoiement"), "vous")
        self.assertEqual(ss.tutoiement_depuis_fait("tutoiement puis vouvoiement"), "variable")
        self.assertEqual(ss.tutoiement_depuis_fait("à confirmer"), "inconnu")

    def test_corrections(self):
        from assistant import services_style as ss
        from assistant.erreurs import ErreurUsage
        self.assertEqual(ss.parse_corrections(["registre=formel", "exemples=a | b"]),
                         {"registre": "formel", "exemples": ["a", "b"]})
        self.assertEqual(ss.parse_corrections(['exemples=["x"]']), {"exemples": ["x"]})
        for mauvais in (["registre"], ["couleur=bleu"], ["exemples=[x"]):
            with self.assertRaises(ErreurUsage):
                ss.parse_corrections(mauvais)

    def test_texte_a_valider_court_avec_exemples(self):
        from assistant import services_style as ss
        l = dict(L(4, "propose"), perimetre_canal="chat_1a1", tutoiement="tu", registre="familier",
                 exemples='["Salut Jean, ça roule ?"]', ouverture="Salut Jean")
        t = ss.texte_a_valider("Jean Kervadec", "tous sujets", [l])
        self.assertIn("#4", t)
        self.assertIn("« Salut Jean, ça roule ? »", t)
        self.assertLess(len(t), 400)


if __name__ == "__main__":
    unittest.main()
