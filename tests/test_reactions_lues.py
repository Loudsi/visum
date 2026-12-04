"""Tests purs d' : relire les réactions posées sur les messages Teams (une réaction du titulaire vaut « pris en
compte »). Analyse du format Graph, choix des chats à relire (budget), différences, messages clos. Sans base ni réseau."""
import unittest
from unittest import mock

from assistant.connecteurs.m365 import analyse, connecteur, graph
from assistant.noyau import reactions as rx, schema

MOI = {"compte_id": "aad-moi", "adresses": ["titulaire@exemple.fr"], "mail": "titulaire@exemple.fr"}


def brute(t, aad, le="2026-10-20T09:00:00.123Z", nom="X"):
    return {"reactionType": t, "displayName": None, "createdDateTime": le,
            "user": {"user": {"id": aad, "displayName": nom}, "application": None, "device": None}}


class TestAnalyse(unittest.TestCase):
    def test_absent_vaut_inconnu(self):
        self.assertIsNone(analyse.reactions_message(None, MOI))

    def test_liste(self):
        r = analyse.reactions_message([brute("like", "aad-moi"), brute("👍", "aad-aziz", nom="Aziz")], MOI)
        self.assertEqual(r[0], {"reaction": "👍", "compte_id": "aad-moi", "nom": "X", "le": "2026-10-20T09:00:00Z",
                                "de_titulaire": True})
        self.assertEqual((r[1]["reaction"], r[1]["de_titulaire"], r[1]["nom"]), ("👍", False, "Aziz"))

    def test_vide(self):
        self.assertEqual(analyse.reactions_message([], MOI), [])

    def test_sans_auteur_ignore(self):
        self.assertEqual(analyse.reactions_message([{"reactionType": "👍", "user": {}}], MOI), [])

    def test_message_porte_ses_reactions(self):
        raw = {"id": "1", "messageType": "message", "createdDateTime": "2026-10-20T09:00:00Z",
               "from": {"user": {"id": "aad-aziz", "displayName": "Aziz"}}, "body": {"content": "dispo le 28"},
               "reactions": [brute("👍", "aad-moi")]}
        m = analyse.analyser_message_chat(raw, "19:c", MOI)
        self.assertEqual([x["reaction"] for x in m["reactions"]], ["👍"])
        del raw["reactions"]
        self.assertIsNone(analyse.analyser_message_chat(raw, "19:c", MOI)["reactions"])   # aperçu : on ne sait pas

    def test_champs_lus(self):
        self.assertIn("reactions", connecteur.CHAMPS_MESSAGE_CHAT.split(","))


class TestChoixDesChats(unittest.TestCase):
    MAINTENANT = "2026-11-02T10:00:00Z"

    def test_budget_et_intervalle(self):
        candidats = [{"ref": "a", "dernier": "2026-11-02T09:00:00Z"}, {"ref": "b", "dernier": "2026-11-01T09:00:00Z"},
                     {"ref": "c", "dernier": "2026-10-30T09:00:00Z"}, {"ref": "d", "dernier": "2026-11-02T09:30:00Z"}]
        relus = {"a": "2026-11-02T09:55:00Z",      # relu il y a 5 min : pas encore
                 "b": "2026-11-02T09:40:00Z",      # relu il y a 20 min
                 "d": "2026-11-02T09:00:00Z"}      # relu il y a 60 min
        # jamais relu d'abord (c), puis le plus anciennement relu (d) ; a est trop récent
        self.assertEqual(rx.chats_a_relire(candidats, relus, self.MAINTENANT, 2, 10), ["c", "d"])
        self.assertEqual(rx.chats_a_relire(candidats, relus, self.MAINTENANT, 5, 10), ["c", "d", "b"])

    def test_rien(self):
        self.assertEqual(rx.chats_a_relire([], {}, self.MAINTENANT, 2, 10), [])
        self.assertEqual(rx.chats_a_relire([{"ref": "a", "dernier": None}], {}, self.MAINTENANT, 0, 10), [])

    def test_egalite_le_plus_recent_d_abord(self):
        c = [{"ref": "a", "dernier": "2026-10-30T09:00:00Z"}, {"ref": "b", "dernier": "2026-11-01T09:00:00Z"}]
        self.assertEqual(rx.chats_a_relire(c, {}, self.MAINTENANT, 1, 10), ["b"])


class TestDifferences(unittest.TestCase):
    def test_ajouts_retraits(self):
        connues = [{"id": 1, "compte_id": "aad-moi", "reaction": "👍"}, {"id": 2, "compte_id": "x", "reaction": "❤️"}]
        lues = [{"compte_id": "aad-moi", "reaction": "👍"}, {"compte_id": "x", "reaction": "😆"}]
        ajouts, retraits = rx.differences(connues, lues)
        self.assertEqual([(a["compte_id"], a["reaction"]) for a in ajouts], [("x", "😆")])
        self.assertEqual(retraits, [2])

    def test_inconnu_ne_retire_rien(self):
        self.assertEqual(rx.differences([{"id": 1, "compte_id": "x", "reaction": "👍"}], None), ([], []))

    def test_doublon_lu_une_fois(self):
        a, _ = rx.differences([], [{"compte_id": "x", "reaction": "👍"}, {"compte_id": "x", "reaction": "👍"}])
        self.assertEqual(len(a), 1)


class TestEmetteur(unittest.TestCase):
    def test(self):
        self.assertEqual(rx.emetteur({"de_titulaire": True}, False), "titulaire")
        self.assertEqual(rx.emetteur({"de_titulaire": True}, True), "assistant")       # posée par l'application (reagir)
        self.assertEqual(rx.emetteur({"de_titulaire": False}, True), "autrui")


class TestPrisEnCompte(unittest.TestCase):
    def msg(self, i, minute, emetteur="autrui", statut="nouveau", auteur=7):
        return {"id": i, "recu_le": "2026-10-20T09:%02d:00Z" % minute, "emetteur": emetteur, "de_titulaire": int(emetteur == "titulaire"),
                "statut": statut, "auteur_personne_id": auteur if emetteur == "autrui" else 1}

    def test_message_et_rafale_avant(self):
        ms = [self.msg(1, 0), self.msg(2, 1, "titulaire", "clos"), self.msg(3, 2), self.msg(4, 3), self.msg(5, 4)]
        # réaction sur #4 : #3 et #4 (même rafale, avant ou égal), pas #5 (arrivé après), pas #1 (avant la réponse du titulaire)
        self.assertEqual(rx.messages_pris_en_compte(ms, 4), [3, 4])

    def test_autre_auteur_dans_un_groupe(self):
        ms = [self.msg(3, 2, auteur=8), self.msg(4, 3)]
        self.assertEqual(rx.messages_pris_en_compte(ms, 4), [4])

    def test_message_deja_clos_ou_de_titulaire(self):
        self.assertEqual(rx.messages_pris_en_compte([self.msg(4, 3, statut="clos")], 4), [])
        self.assertEqual(rx.messages_pris_en_compte([self.msg(4, 3, "titulaire", "clos")], 4), [])
        self.assertEqual(rx.messages_pris_en_compte([self.msg(4, 3, "assistant", "clos")], 4), [])

    def test_propose_non_touche(self):
        ms = [self.msg(3, 2, statut="propose"), self.msg(4, 3)]
        self.assertEqual(rx.messages_pris_en_compte(ms, 4), [4])

    def test_reaction_sur_ancien_message_actif(self):
        # message actif mais antérieur à une réponse du titulaire : il est quand même « pris en compte » seul
        ms = [self.msg(1, 0), self.msg(2, 1, "titulaire", "clos")]
        self.assertEqual(rx.messages_pris_en_compte(ms, 1), [1])


@unittest.skipIf(len(schema.MIGRATIONS) == 1, "squashed public schema")
class TestMigration(unittest.TestCase):
    def test_table(self):
        m = schema.MIGRATIONS[16]       # sa migration propre (d'autres suivent)
        self.assertIn("CREATE TABLE message_reaction", m)
        self.assertIn("UNIQUE (message_id, aad_id, reaction)", m)


class TestFusion(unittest.TestCase):
    def test_auteur_de_reaction_suit_la_fusion(self):
        from assistant.noyau import fusion
        self.assertEqual(fusion.TRAITEES["message_reaction"], ("personne_id",))
        g = {"id": 1, "slug": "a", "nom": "A", "nature": "humain", "est_titulaire": 0}
        a = {"id": 2, "slug": "b", "nom": "B", "nature": "humain", "est_titulaire": 0}
        p = fusion.planifier_fusion(g, a, {"message_reaction": {"garde": [], "absorbe": [{"id": 5}]}})
        self.assertEqual(p["comptes"]["message_reaction.personne_id"], {"reporter": 1})


class TestRelectureConnecteur(unittest.TestCase):
    """`reactions_a_relire` : un appel par chat, borné, arrêt au premier 429 ; jamais de message rendu."""
    def collecter(self, refs, appels, erreur_sur=None):
        def lire_brut(ref, apres=None, top=20):
            appels.append((ref, top))
            if ref == erreur_sur:
                raise graph.ErreurGraph("Too Many Requests", statut=429)
            return [{"id": "m-" + ref, "reactions": [brute("👍", "aad-moi")]}, {"id": "n-" + ref}]
        sortie = {"avertissements": [], "messages": [], "reactions": []}
        stats = {"appels": 0, "par_statut": {}, "retry_after_max": 0.0, "attente_s": 0.0}
        with mock.patch.object(connecteur, "_lire_brut", lire_brut), mock.patch.object(graph, "STATS", stats):
            connecteur._relire_reactions({"reactions_a_relire": refs}, MOI, sortie)
        return sortie

    def test_rendu(self):
        appels = []
        s = self.collecter(["a", "b"], appels)
        self.assertEqual(appels, [("a", connecteur.TOP_REACTIONS), ("b", connecteur.TOP_REACTIONS)])
        self.assertEqual(s["messages"], [])
        self.assertEqual(s["reactions"][0]["canal_ref"], "a")
        self.assertEqual([x["ref_message"] for x in s["reactions"][0]["messages"]], ["m-a", "n-a"])
        self.assertEqual(s["reactions"][0]["messages"][1]["reactions"], [])     # lu à Graph, sans réaction : liste vide

    def test_rien_si_deja_limite(self):
        appels, sortie = [], {"avertissements": [], "messages": [], "reactions": []}
        stats = {"appels": 1, "par_statut": {429: 1}, "retry_after_max": 0.0, "attente_s": 0.0}
        with mock.patch.object(connecteur, "_lire_brut", lambda *a, **k: appels.append(a) or []), \
                mock.patch.object(graph, "STATS", stats):
            connecteur._relire_reactions({"reactions_a_relire": ["a"]}, MOI, sortie)
        self.assertEqual(appels, [])

    def test_arret_sur_429(self):
        appels = []
        s = self.collecter(["a", "b", "c"], appels, erreur_sur="b")
        self.assertEqual([a[0] for a in appels], ["a", "b"])
        self.assertEqual([r["canal_ref"] for r in s["reactions"]], ["a"])
        self.assertTrue(s["avertissements"])


if __name__ == "__main__":
    unittest.main()
