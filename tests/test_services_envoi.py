import os
import tempfile
import unittest

from assistant import services_envoi as se
from assistant.noyau import regles


def mode(envoi="proposition", marque="ninja", mandat_id=None):
    return {"envoi": envoi, "marque": marque, "texte_marque": None, "regle_mode_id": 4, "mandat_id": mandat_id,
            "explication": []}


class TestHtml(unittest.TestCase):
    def test_marquee_gras_ligne_vide_puis_texte(self):
        h = se.html_message("Bonjour\n- un\n- deux", "marquee")
        self.assertTrue(h.startswith("<b>\U0001F916 Assistant</b><br><br>Bonjour<ul>"))     # pas de <br> avant une liste
        self.assertIn("<ul><li>un</li><li>deux</li></ul>", h)

    def test_marque_jamais_deux_fois(self):
        marque = regles.marquer_texte("Salut", "marquee")
        h = se.html_message(marque, "marquee")
        self.assertEqual(h.count("Assistant"), 1)

    def test_ninja_inchange_et_echappe(self):
        h = se.html_message("a <b>x</b> & b", "ninja")
        self.assertNotIn("Assistant", h)
        self.assertIn("&lt;b&gt;x&lt;/b&gt; &amp; b", h)

    def test_texte_marque_personnalise(self):
        self.assertTrue(se.html_message("Hop", "marquee", "[bot]").startswith("<b>[bot]</b><br><br>"))


class TestTexte(unittest.TestCase):
    def test_disclaimer_detecte(self):
        self.assertTrue(se.avertissements_texte("En tant qu'assistant, je ne peux pas."))
        self.assertTrue(se.avertissements_texte("Je suis un assistant IA."))
        self.assertEqual(se.avertissements_texte("Bonjour Gaspard,\n\nJe regarde ça demain."), [])

    def test_bloc_compact_long(self):
        self.assertTrue(se.avertissements_texte("mot " * 120))
        self.assertEqual(se.avertissements_texte("mot " * 60 + "\n\n" + "mot " * 60), [])


class TestCible(unittest.TestCase):
    def test_types(self):
        self.assertEqual(se.type_cible("conversation_mail", False), "mail")
        self.assertEqual(se.type_cible("chat_1a1", False), "chat")
        self.assertEqual(se.type_cible("notes", False), "chat")
        self.assertEqual(se.type_cible("chat_groupe", False), "canal_groupe")
        self.assertEqual(se.type_cible("chat_1a1", True), "canal_groupe")
        self.assertIsNone(se.type_cible("agenda", False))
        self.assertIsNone(se.type_cible("canal_equipe", False))

    def test_pieces(self):
        self.assertEqual(se.nb_pieces_non_lues(0, []), 0)
        self.assertEqual(se.nb_pieces_non_lues(1, []), 1)
        self.assertEqual(se.nb_pieces_non_lues(1, [{"lue_le": "2026-10-16T09:00:00Z"}, {"lue_le": None}]), 1)
        self.assertEqual(se.nb_pieces_non_lues(1, [{"lue_le": "2026-10-16T09:00:00Z"}]), 0)

    def test_membres_sans_adresse_sont_inattendus(self):
        vus = se.membres_vus_depuis_connecteur([{"nom": "A", "mail": "a@x.fr"}, {"nom": "Inconnu", "mail": None}])
        self.assertEqual(vus, ["a@x.fr", "Inconnu (sans adresse)"])


class TestControles(unittest.TestCase):
    canal = {"systeme": "m365", "type": "chat_1a1"}

    def test_marque_manuelle_refusee_en_ninja(self):
        r = se.controles_locaux(self.canal, "\U0001F916 Assistant\nSalut", mode(marque="ninja"))
        self.assertEqual([x["code"] for x in r], ["marque_manuelle"])

    def test_marque_manuelle_tolerée_en_marquee(self):
        self.assertEqual(se.controles_locaux(self.canal, "\U0001F916 Assistant\nSalut", mode(marque="marquee")), [])

    def test_canal_non_envoyable(self):
        r = se.controles_locaux({"systeme": "m365", "type": "agenda"}, "x", mode())
        self.assertEqual(r[0]["code"], "canal_non_gere")


class TestDemandeEtRefus(unittest.TestCase):
    def demande(self, **kw):
        base = dict(mode=mode(), auto_suspendu=False, cible="chat", proposition=None, parole=None, mandat=None,
                    mail_titulaire=False, membres_vus=None, membres_attendus=[], termes=[], texte="Bonjour",
                    pieces_non_lues=0, maintenant="2026-10-16T10:00:00Z")
        base.update(kw)
        return se.assembler_demande(**base)

    def codes(self, d):
        return sorted(r["code"] for r in regles.controler_envoi(d))

    def test_proposition_absente(self):
        self.assertEqual(self.codes(self.demande()), ["proposition_absente"])

    def test_tous_les_refus_ensemble(self):
        d = self.demande(mode=mode("jamais"), cible="canal_groupe", membres_vus=["a@x.fr", "intrus@x.fr"],
                         membres_attendus=["a@x.fr"], termes=["secret"], texte="un secret", pieces_non_lues=2)
        c = self.codes(d)
        for attendu in ("mode_jamais", "membre_inattendu", "terme_interdit", "pieces_non_lues"):
            self.assertIn(attendu, c)

    def test_proposition_validee_sur_parole_verifiee(self):
        d = self.demande(proposition={"etat": "decidee", "parole_id": 3, "reponse": "valide_tel_quel"},
                         parole={"statut_verif": "verifiee"})
        self.assertEqual(self.codes(d), [])

    def test_auto_suspendu_et_mandat_sans_parole(self):
        d = self.demande(mode=mode("auto", "marquee", 2), auto_suspendu=True,
                         mandat={"etat": "actif", "parole_id": None})
        self.assertEqual(self.codes(d), ["auto_suspendu", "mandat_sans_parole"])

    def test_mandat_expire(self):
        d = self.demande(mode=mode("auto", "marquee", 2),
                         mandat={"etat": "actif", "parole_id": 1, "expire_le": "2026-10-01T00:00:00Z",
                                 "parole_statut": "verifiee"})
        self.assertEqual(self.codes(d), ["mandat_inactif"])

    def test_mail_hors_titulaire(self):
        d = self.demande(cible="mail", proposition={"etat": "decidee", "reponse": "valide_tel_quel"},
                         parole={"statut_verif": "verifiee"})
        self.assertEqual(self.codes(d), ["mail_hors_titulaire"])


class TestSurchargeMarque(unittest.TestCase):
    def test_sans_option_ou_identique(self):
        self.assertEqual(se.surcharge_marque(None, None, {}, "marquee"), (None, [], None))
        self.assertEqual(se.surcharge_marque(None, None, {"marque": "ninja"}, "ninja"), (None, [], None))

    def test_vers_marquee_libre(self):
        self.assertEqual(se.surcharge_marque(None, None, {"marque": "marquee"}, "ninja"), ("marquee", [], None))

    def test_vers_ninja_exige_la_parole(self):
        choisie, refus, pid = se.surcharge_marque(None, None, {"marque": "ninja"}, "marquee")
        self.assertEqual(choisie, "ninja")
        self.assertEqual([r["code"] for r in refus], ["parole_absente"])
        self.assertIn("surcharge", refus[0]["raison"])
        self.assertIsNone(pid)


class TestRedaction(unittest.TestCase):
    def test_ligne_journal_format_ancien_sans_contenu(self):
        l = se.ligne_journal("2026-10-16T09:59:04Z", "teams-chat", "Canal\tx", "fil 10 msg 41", "bonjour")
        self.assertEqual(l, "2026-10-16 09:59:04Z\tteams-chat\tCanal x\tfil 10 msg 41\t7 car.\n")
        self.assertNotIn("bonjour", l)

    def test_question(self):
        m = {"id": 12, "auteur_nom": "Gaspard Quillon", "recu_le": "2026-10-16T09:40:00Z", "corps_texte": "Tu peux ?"}
        t = se.composer_question(5, m, "Chat Quillon", "Gaspard Quillon", "Oui, demain.", mode(), "non",
                                 "relation à qualifier")
        self.assertIn("Proposition #5", t)
        self.assertIn("Jugement : auto NON, car relation à qualifier", t)
        self.assertIn("Oui, demain.", t)
        self.assertIn("proposition / ninja", t)

    def test_compte_rendu(self):
        m = {"id": 2, "titre": "Canal auto"}
        t = se.composer_compte_rendu(9, m, "Canal", "Hugo", {"corps_texte": "Coût ?"}, "Réponse", "2026-10-16T10:00:00Z")
        self.assertIn("Envoi automatique #9", t)
        self.assertIn("mandat revoquer 2", t)

    def test_apercu_tronque(self):
        self.assertEqual(len(se.apercu("a " * 300, 50)), 50)

    def test_journal_ecriture_reel_dans_dossier_temporaire(self):
        with tempfile.TemporaryDirectory() as d:
            os.environ["ASSISTANT_ECRITURES_LOG"] = os.path.join(d, "x", "log")
            try:
                self.assertTrue(se._chemin_journal().startswith(d))
            finally:
                del os.environ["ASSISTANT_ECRITURES_LOG"]


if __name__ == "__main__":
    unittest.main()
