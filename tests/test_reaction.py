"""Tests purs des réactions Teams : validation, appel Graph (poster remplacé), règles de contrôle."""
import unittest
from unittest import mock

from assistant import services_envoi as se
from assistant import services_reaction as sx
from assistant import services_preflight as sp
from assistant.connecteurs.m365 import analyse, connecteur, graph
from assistant.noyau import regles, schema


class TestValiderReaction(unittest.TestCase):
    v = staticmethod(analyse.valider_reaction)

    def test_emoji_valides(self):
        for e in ("👍", "✅", "❤️", "👍🏽", "👨‍👩‍👧", "🇫🇷", "1️⃣"):
            self.assertEqual(self.v(" %s " % e), e, e)

    def test_noms_graph(self):
        # Graph refuse les noms, on envoie toujours un emoji
        self.assertEqual(self.v("Like"), "👍")
        self.assertEqual(self.v("surprised"), "😮")
        for nom in analyse.REACTIONS_GRAPH:
            self.assertFalse(self.v(nom).isascii(), nom)
            self.assertEqual(self.v(self.v(nom)), self.v(nom), nom)       # l'emoji produit est lui-même valable

    def test_refus(self):
        for mauvais in ("", "  ", None, "ok", "👍x", "a👍", "👍 👍", "1", ":)", "🎉" * 9, "\n", "👍\n👍", "é", "like!"):
            with self.assertRaises(ValueError, msg=repr(mauvais)):
                self.v(mauvais)

    def test_huit_caracteres_au_plus(self):
        self.assertEqual(self.v("🎉" * 8), "🎉" * 8)
        with self.assertRaises(ValueError):
            self.v("🎉" * 9)


@unittest.skipIf(len(schema.MIGRATIONS) == 1, "squashed public schema")
class TestMigration4(unittest.TestCase):
    def test_texte(self):
        m = schema.MIGRATIONS[4]
        self.assertIn("ADD COLUMN type TEXT NOT NULL DEFAULT 'message'", m)
        self.assertIn("type='message'", m)
        self.assertEqual(sorted(schema.MIGRATIONS)[:4], [1, 2, 3, 4])


def autorisation(chat, action="reaction"):
    """Autorisation issue d'un pre-flight confirmé, pour les essais du connecteur."""
    return sp.autorisation_envoi({"id": 1, "action": action, "etat": "confirme", "expire_le": "2999-01-01T00:00:00Z"},
                                 chat, "2026-10-16T10:00:00Z")


class TestReagir(unittest.TestCase):
    def appeler(self, retirer=False, chat="48:notes", mid="1792147841937", statut=204):
        with mock.patch.object(graph, "poster", return_value=(statut, {})) as p:
            r = connecteur.reagir(chat, mid, "👍", retirer=retirer, autorisation=autorisation(chat))
        return r, p.call_args

    def test_chemin_sans_me_et_corps(self):
        r, appel = self.appeler()
        self.assertEqual(r, {"http": 204})
        self.assertEqual(appel.args[0], "/chats/48:notes/messages/1792147841937/setReaction")
        self.assertEqual(appel.args[1], {"reactionType": "👍"})

    def test_retirer(self):
        _, appel = self.appeler(retirer=True)
        self.assertTrue(appel.args[0].endswith("/unsetReaction"))

    def test_identifiants_encodes(self):
        _, appel = self.appeler(chat="19:ab cd@unq.gbl.spaces", mid="a/b=c")
        self.assertEqual(appel.args[0], "/chats/19:ab%20cd@unq.gbl.spaces/messages/a%2Fb%3Dc/setReaction")

    def test_reaction_invalide_rien_n_est_poste(self):
        with mock.patch.object(graph, "poster") as p:
            with self.assertRaises(connecteur.ErreurConnecteur):
                connecteur.reagir("c", "m", "pas un emoji", autorisation=autorisation("c"))
        p.assert_not_called()

    def test_5xx_incertain_jamais_rejoue(self):
        appels = []

        def ouvrir(methode, url, entetes, corps):
            appels.append(url)
            return 503, {}, b""
        with mock.patch.object(graph.auth, "jeton_acces", return_value="j"):
            with self.assertRaises(graph.ErreurEnvoiIncertain):
                graph.poster("/chats/c/messages/m/setReaction", {"reactionType": "like"},
                             dormir=lambda s: None, ouvrir=ouvrir)
        self.assertEqual(len(appels), 1)

    def test_204_sans_corps(self):
        with mock.patch.object(graph.auth, "jeton_acces", return_value="j"):
            statut, r = graph.poster("/x", {}, ouvrir=lambda *a: (204, {}, b""))
        self.assertEqual((statut, r), (204, {}))

    def test_incertain_n_est_pas_un_echec_certain(self):
        self.assertFalse(se.echec_certain(graph.ErreurEnvoiIncertain("x", statut=503)))
        self.assertTrue(se.echec_certain(graph.ErreurGraph("x", statut=404)))


def demande(envoi="proposition", **kw):
    d = {"mode": {"envoi": envoi, "regle_mode_id": 4}, "auto_suspendu": False, "parole": None, "mandat": None,
         "type_cible": "chat", "chat_individuel": True, "membres_vus": ["camille@x.fr"],
         "membres_attendus": ["camille@x.fr"], "maintenant": "2026-10-16T10:00:00Z"}
    d.update(kw)
    return d


VERIFIEE = {"statut_verif": "verifiee"}
MANDAT = {"id": 1, "etat": "actif", "parole_id": 5, "parole_statut": "verifiee", "expire_le": None}


def codes(d):
    return [r["code"] for r in regles.controler_reaction(d)]


class TestControlerReaction(unittest.TestCase):
    def test_jamais_refuse_meme_avec_parole(self):
        self.assertIn("mode_jamais", codes(demande("jamais", parole=VERIFIEE)))

    def test_proposition_exige_parole_verifiee(self):
        self.assertIn("parole_absente", codes(demande("proposition")))
        self.assertIn("parole_non_verifiee", codes(demande("proposition", parole={"statut_verif": "auteur_faux"})))
        self.assertEqual(codes(demande("proposition", parole=VERIFIEE)), [])

    def test_auto_exige_mandat_actif_a_parole_verifiee(self):
        self.assertIn("mandat_inactif", codes(demande("auto")))
        self.assertIn("mandat_inactif", codes(demande("auto", mandat=dict(MANDAT, etat="propose"))))
        self.assertIn("mandat_inactif", codes(demande("auto", mandat=dict(MANDAT, expire_le="2026-10-16T09:00:00Z"))))
        self.assertIn("mandat_parole_non_verifiee", codes(demande("auto", mandat=dict(MANDAT, parole_statut="introuvable"))))
        self.assertIn("mandat_sans_parole", codes(demande("auto", mandat=dict(MANDAT, parole_id=None))))
        self.assertEqual(codes(demande("auto", mandat=MANDAT)), [])

    def test_interrupteur_bloque_l_auto(self):
        self.assertIn("auto_suspendu", codes(demande("auto", mandat=MANDAT, auto_suspendu=True)))

    def test_interrupteur_cede_a_la_parole_verifiee_de_titulaire(self):
        self.assertEqual(codes(demande("auto", mandat=MANDAT, auto_suspendu=True, parole=VERIFIEE)), [])
        self.assertIn("auto_suspendu", codes(demande("auto", auto_suspendu=True, parole={"statut_verif": "x"})))

    def test_membres_comme_un_envoi(self):
        self.assertIn("membre_inattendu", codes(demande("auto", mandat=MANDAT, membres_vus=["a@x.fr", "b@x.fr", "c@x.fr"])))
        self.assertIn("membre_inattendu", codes(demande("auto", mandat=MANDAT, membres_vus=None)))
        self.assertIn("membre_inattendu", codes(demande("auto", mandat=MANDAT, type_cible="canal_groupe",
                                                        chat_individuel=False, membres_vus=["z@x.fr", "camille@x.fr"])))

    def test_mail_et_agenda_refuses(self):
        self.assertIn("canal_non_gere", codes(demande("auto", mandat=MANDAT, type_cible="mail")))
        self.assertIn("canal_non_gere", codes(demande("auto", mandat=MANDAT, type_cible=None)))

    def test_tous_les_refus_ensemble(self):
        self.assertGreaterEqual(len(codes(demande("auto", type_cible="mail"))), 3)

    def test_controler_envoi_inchange(self):
        d = {"mode": {"envoi": "proposition"}, "type_cible": "chat", "chat_individuel": True, "membres_vus": ["a", "b", "c"],
             "membres_attendus": ["a"], "texte": "x"}
        c = [r["code"] for r in regles.controler_envoi(d)]
        self.assertIn("proposition_absente", c)
        self.assertIn("membre_inattendu", c)


class TestLocaux(unittest.TestCase):
    def test_controles(self):
        ok = {"systeme": "m365", "type": "notes"}
        self.assertEqual(sx.controles_locaux_reaction(ok, {"ref_message": "1"}), [])
        self.assertEqual([r["code"] for r in sx.controles_locaux_reaction(ok, {"ref_message": None})],
                         ["message_sans_id_graph"])
        for t in ("conversation_mail", "evenement_agenda", "canal_equipe"):
            self.assertEqual([r["code"] for r in sx.controles_locaux_reaction(
                {"systeme": "m365", "type": t}, {"ref_message": "1"})], ["canal_non_gere"])

    def test_journal_sans_contenu(self):
        l = se.ligne_journal("2026-10-16T10:00:00Z", "teams-reaction", "Notes", "mandat 1 (notes 9)", "👍")
        self.assertEqual(l, "2026-10-16 10:00:00Z\tteams-reaction\tNotes\tmandat 1 (notes 9)\t1 car.\n")


if __name__ == "__main__":
    unittest.main()
