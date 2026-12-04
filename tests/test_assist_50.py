"""Tests purs d' : un mail déplacé dans Outlook reçoit un nouvel id Graph mais garde son
internetMessageId ; il ne doit plus être recréé en doublon (id mis à jour sur le message existant, aucun réveil),
les homonymes légitimes (mail envoyé à soi-même : un exemplaire dans Envoyés, un dans la Boîte de réception)
restent deux messages, et un id Graph périmé (404) se dit par une phrase claire. Aucune base, aucun réseau."""
import unittest

from assistant import collecte, services_mail
from assistant.connecteurs.m365 import analyse as a
from assistant.connecteurs.m365 import graph


def ligne(id, iid=None, gid=None, recu="2026-10-30T18:41:07Z", statut="clos", canal=531, conv="AAQkADQz"):
    """Ligne de `message` telle que les décisions d' la lisent."""
    return {"id": id, "internet_message_id": iid, "ref_message": gid, "recu_le": recu, "statut": statut,
            "canal_id": canal, "ref_conversation": conv}


class TestMailDeplace(unittest.TestCase):
    """`collecte.decider_mail_deplace` : nouveau / déplacé / homonyme légitime."""

    def test_inconnu(self):
        self.assertEqual(collecte.decider_mail_deplace([], "AAMk-b", 531, "AAQkADQz", "2026-10-30T18:41:07Z"),
                         ("nouveau", None))

    def test_deplace_meme_canal(self):
        ex = [ligne(5046, iid="x@outlook", gid="AQMk-a")]
        self.assertEqual(collecte.decider_mail_deplace(ex, "AAMk-b", 531, "AAQkADQz", "2026-10-30T18:41:07Z"),
                         ("deplace", 5046))

    def test_deplace_autre_canal_meme_conversation(self):
        ex = [ligne(5046, iid="x@outlook", gid="AQMk-a", canal=531, conv="conv-1")]
        self.assertEqual(collecte.decider_mail_deplace(ex, "AAMk-b", 999, "conv-1", "2026-10-30T18:41:07Z"),
                         ("deplace", 5046))

    def test_homonyme_recu_le_different(self):
        """Mail envoyé à soi-même : l'exemplaire Envoyés et celui de la Boîte de réception diffèrent de quelques
        secondes — jamais fusionnés (mesuré sur la base réelle : paires 302/303, 4692/4693, 4743/4744)."""
        ex = [ligne(4743, iid="x@outlook", gid="AQMk-a", recu="2026-10-20T12:44:20Z")]
        self.assertEqual(collecte.decider_mail_deplace(ex, "AQMk-b", 1233, "AAQkADQz", "2026-10-20T12:44:26Z"),
                         ("homonyme", None))

    def test_homonyme_quand_l_ancien_revient_dans_la_passe(self):
        """Les deux exemplaires d'un envoi à soi-même figurent dans la même passe : l'ancien id y revient, on ne
        déplace pas."""
        ex = [ligne(100, iid="x@outlook", gid="AQMk-a")]
        self.assertEqual(collecte.decider_mail_deplace(ex, "AQMk-b", 531, "AAQkADQz", "2026-10-30T18:41:07Z",
                                                       ids_passes={"AQMk-a"}),
                         ("homonyme", None))

    def test_homonyme_deux_messages_en_base(self):
        ex = [ligne(5046, iid="x@outlook", gid="AQMk-a"), ligne(5106, iid="x@outlook", gid="AAMk-b")]
        self.assertEqual(collecte.decider_mail_deplace(ex, "AAMk-c", 531, "AAQkADQz", "2026-10-30T18:41:07Z"),
                         ("homonyme", None))

    def test_ignore_pas_candidat(self):
        """Un doublon déjà clôt « ignore » par le nettoyage ne compte plus : un NOUVEAU déplacement se reconnait."""
        ex = [ligne(5046, iid="x@outlook", gid="AAMk-b"), ligne(5106, iid="x@outlook", gid="AAMk-b2", statut="ignore")]
        self.assertEqual(collecte.decider_mail_deplace(ex, "AAMk-c", 531, "AAQkADQz", "2026-10-30T18:41:07Z"),
                         ("deplace", 5046))

    def test_sans_conversation_et_canal_different(self):
        ex = [ligne(100, iid="x@outlook", gid="AQMk-a", canal=7, conv=None)]
        self.assertEqual(collecte.decider_mail_deplace(ex, "AQMk-b", 8, None, "2026-10-30T18:41:07Z"),
                         ("homonyme", None))

    def test_deja_connu_rien_a_deplacer(self):
        ex = [ligne(5046, iid="x@outlook", gid="AQMk-a")]
        self.assertEqual(collecte.decider_mail_deplace(ex, "AQMk-a", 531, "AAQkADQz", "2026-10-30T18:41:07Z"),
                         ("nouveau", None))

    def test_raison_tracee(self):
        """La trace décidée pour message_statut, exactement."""
        self.assertEqual(collecte.RAISON_ID_MAJ, "id Graph mis à jour : mail déplacé")


class TestPairesDoublons(unittest.TestCase):
    """`services_mail.paires_doublons` : le nettoyage des doublons existants (à sec par défaut)."""

    def test_une_paire_deplacee(self):
        r = services_mail.paires_doublons([ligne(5046, iid="i1", gid="AQMk-a"),
                                           ligne(5106, iid="i1", gid="AAMk-b")])
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["internet_message_id"], "i1")
        self.assertEqual(r[0]["garde"], 5046)          # le plus ancien est gardé
        self.assertEqual(r[0]["doublons"], [5106])
        self.assertEqual(r[0]["nouvel_id"], "AAMk-b")  # l'id Graph le plus récent lui revient
        self.assertTrue(r[0]["deplacable"])

    def test_deux_deplacements_successifs(self):
        r = services_mail.paires_doublons([ligne(100, iid="i1", gid="AQMk-a"),
                                           ligne(200, iid="i1", gid="AAMk-b"),
                                           ligne(300, iid="i1", gid="AAMk-c")])
        self.assertEqual(r[0]["garde"], 100)
        self.assertEqual(r[0]["doublons"], [200, 300])
        self.assertEqual(r[0]["nouvel_id"], "AAMk-c")
        self.assertTrue(r[0]["deplacable"])

    def test_envoye_a_soi_meme_liste_mais_jamais_applique(self):
        r = services_mail.paires_doublons([ligne(302, iid="i2", gid="AQMk-a", recu="2026-10-15T09:25:17Z"),
                                           ligne(303, iid="i2", gid="AQMk-b", recu="2026-10-15T09:25:19Z")])
        self.assertEqual(len(r), 1)
        self.assertFalse(r[0]["deplacable"])

    def test_canal_different_sans_conversation_jamais_applique(self):
        r = services_mail.paires_doublons([ligne(100, iid="i3", gid="a", canal=7, conv=None),
                                           ligne(101, iid="i3", gid="b", canal=8, conv=None)])
        self.assertFalse(r[0]["deplacable"])

    def test_ignore_exclu_du_nettoyage(self):
        """Un doublon déjà clôt par le nettoyage ne se re-traite pas au rejeu."""
        r = services_mail.paires_doublons([ligne(5046, iid="i1", gid="AAMk-b"),
                                           ligne(5106, iid="i1", gid="AAMk-a", statut="ignore")])
        self.assertEqual(r, [])

    def test_sans_doublon_rien(self):
        self.assertEqual(services_mail.paires_doublons([ligne(1, iid="i1", gid="a"),
                                                        ligne(2, iid="i2", gid="b")]), [])

    def test_sans_internet_message_id_ignore(self):
        self.assertEqual(services_mail.paires_doublons([ligne(1), ligne(2, gid="b")]), [])

    def test_tri_par_plus_ancien(self):
        r = services_mail.paires_doublons([ligne(10, iid="i2", gid="a", recu="2026-11-02T16:39:08Z"),
                                           ligne(11, iid="i2", gid="b", recu="2026-11-02T16:39:08Z"),
                                           ligne(20, iid="i1", gid="c", recu="2026-10-30T18:41:07Z"),
                                           ligne(21, iid="i1", gid="d", recu="2026-10-30T18:41:07Z")])
        self.assertEqual([x["internet_message_id"] for x in r], ["i1", "i2"])


class TestIdGraphPerime(unittest.TestCase):
    """`analyse.id_graph_perime` : reconnaître un id Graph qui ne répond plus (mail déplacé), sans nouvelle
    recherche Graph."""

    def test_404_erroritemnotfound(self):
        e = graph.ErreurGraph("Graph HTTP 404 : ErrorItemNotFound : …", statut=404, code="ErrorItemNotFound")
        self.assertTrue(a.id_graph_perime(e))

    def test_code_seul_sans_statut(self):
        self.assertTrue(a.id_graph_perime(graph.ErreurGraph("…", code="ErrorItemNotFound")))

    def test_403_nest_pas_un_id_perime(self):
        self.assertFalse(a.id_graph_perime(graph.ErreurGraph("…", statut=403, code="ErrorAccessDenied")))

    def test_autre_exception(self):
        self.assertFalse(a.id_graph_perime(ValueError("404")))
        self.assertFalse(a.id_graph_perime(None))

    def test_la_phrase_decidee(self):
        self.assertEqual(a.ID_GRAPH_PERIME,
                         "mail introuvable sous cet id Graph : il a sans doute changé de dossier ; "
                         "la prochaine collecte remettra l'id à jour")


if __name__ == "__main__":
    unittest.main()
