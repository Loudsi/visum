"""Tests purs d' : pagination de la lecture d'un chat (`_lire_brut`) et alerte santé d'un chat illisible.
Le chat de notes rendait un `@odata.nextLink` fantôme (page 1 déjà complète) dont la page suivante répondait HTTP 500 :
la passe échouait, le curseur n'avançait jamais. Graph est simulé (aucun réseau), aucune base."""
import unittest
from unittest import mock

from assistant import collecte
from assistant.connecteurs.m365 import connecteur, graph
from assistant.noyau import regles

CURSEUR = "2026-10-20T08:00:00Z"


def msg(i, le):
    return {"id": str(i), "messageType": "message", "createdDateTime": le}


def neufs(n, jour=3):
    """n messages postérieurs au curseur, du plus récent au plus ancien (ordre de Graph)."""
    return [msg(i, "2026-11-%02dT%02d:%02d:00Z" % (jour, 9 + i // 60, 59 - i % 60)) for i in range(n)]


class GraphSimule:
    """Rend les réponses dans l'ordre ; une exception dans la liste est levée à son tour. Note les chemins demandés."""
    def __init__(self, *reponses):
        self.reponses, self.chemins = list(reponses), []

    def __call__(self, chemin, *a, **k):
        self.chemins.append(chemin)
        r = self.reponses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def lire(sim, apres=CURSEUR, top=20, avertissements=None):
    with mock.patch.object(graph, "obtenir", sim):
        return connecteur._lire_brut("48:notes", apres, top, avertissements)


class TestPagination(unittest.TestCase):
    def test_page_incomplete_nextlink_fantome_non_suivi(self):
        # le cas du 03/11 : 3 messages, tous neufs, un nextLink dont la page répond 500
        sim = GraphSimule({"value": neufs(3), "@odata.nextLink": "https://graph/suite"},
                          graph.ErreurGraph("Graph HTTP 500", statut=500))
        av = []
        brut = lire(sim, avertissements=av)
        self.assertEqual(len(sim.chemins), 1)                     # la page suivante n'est jamais demandée
        self.assertEqual([m["id"] for m in brut], ["2", "1", "0"])  # du plus ancien au plus récent
        self.assertEqual(av, [])

    def test_page_pleine_vraie_suite_suivie(self):
        p1, p2 = neufs(25)[:20], neufs(25)[20:]
        sim = GraphSimule({"value": p1, "@odata.nextLink": "https://graph/suite"}, {"value": p2})
        brut = lire(sim)
        self.assertEqual(sim.chemins[1], "https://graph/suite")
        self.assertEqual(len(brut), 25)

    def test_page_pleine_suite_en_500_fin_de_lecture(self):
        p1 = neufs(20)
        sim = GraphSimule({"value": p1, "@odata.nextLink": "https://graph/suite"},
                          graph.ErreurGraph("Graph HTTP 500", statut=500))
        av = []
        brut = lire(sim, avertissements=av)                       # pas d'exception : on garde la page 1
        self.assertEqual(len(brut), 20)
        self.assertEqual(len(av), 1)
        self.assertIn("48:notes", av[0])
        self.assertIn("500", av[0])

    def test_suite_hors_5xx_reste_une_erreur(self):
        sim = GraphSimule({"value": neufs(20), "@odata.nextLink": "https://graph/suite"},
                          graph.ErreurGraph("Graph HTTP 403", statut=403))
        with self.assertRaises(graph.ErreurGraph):
            lire(sim, avertissements=[])

    def test_500_en_page_1_reste_une_erreur(self):
        # page 1 : 500 avec $select, puis 500 sur l'appel nu -> erreur, comme avant
        sim = GraphSimule(graph.ErreurGraph("Graph HTTP 500", statut=500), graph.ErreurGraph("Graph HTTP 500", statut=500))
        with self.assertRaises(graph.ErreurGraph):
            lire(sim, avertissements=[])

    def test_sans_curseur_pas_de_pagination(self):
        sim = GraphSimule({"value": neufs(20), "@odata.nextLink": "https://graph/suite"})
        self.assertEqual(len(lire(sim, apres=None)), 20)
        self.assertEqual(len(sim.chemins), 1)

    def test_page_qui_atteint_le_curseur_non_suivie(self):
        p1 = neufs(19) + [msg(99, "2026-10-19T08:00:00Z")]        # pleine, mais le plus ancien est déjà connu
        sim = GraphSimule({"value": p1, "@odata.nextLink": "https://graph/suite"})
        self.assertEqual(len(lire(sim)), 19)
        self.assertEqual(len(sim.chemins), 1)


class TestNotesIllisible(unittest.TestCase):
    def test_section_notes_en_echec_porte_le_marqueur(self):
        sim = GraphSimule(graph.ErreurGraph("Graph HTTP 500", statut=500), graph.ErreurGraph("Graph HTTP 500", statut=500))
        sortie = {"messages": [], "canaux": [], "avertissements": [], "curseurs": {}}
        with mock.patch.object(graph, "obtenir", sim):
            with self.assertRaises(graph.ErreurGraph) as ctx:
                connecteur._collecter_notes({"notes": {}}, {"chats_notes": ["48:notes"]}, {}, sortie)
        self.assertEqual(ctx.exception.statut, 500)
        self.assertEqual(collecte.chats_illisibles_dans("notes : " + str(ctx.exception)), {"48:notes"})


class TestSanteChatIllisible(unittest.TestCase):
    def av(self, *refs):
        return "avertissements : " + " | ".join("notes : chat illisible %s : Graph HTTP 500" % r for r in refs)

    def test_seuil_atteint(self):
        statuts = [self.av("48:notes")] * collecte.SEUIL_CHAT_ILLISIBLE + [None]
        self.assertEqual(collecte.chats_illisibles_persistants(statuts), ["48:notes"])

    def test_sous_le_seuil(self):
        statuts = [self.av("48:notes")] * (collecte.SEUIL_CHAT_ILLISIBLE - 1) + [None, self.av("48:notes")]
        self.assertEqual(collecte.chats_illisibles_persistants(statuts), [])

    def test_le_meme_chat_a_chaque_passe(self):
        n = collecte.SEUIL_CHAT_ILLISIBLE
        statuts = [self.av("48:notes", "19:abc")] + [self.av("48:notes")] * (n - 1)
        self.assertEqual(collecte.chats_illisibles_persistants(statuts), ["48:notes"])

    def test_echec_global_compte_aussi(self):
        statuts = ["ECHEC : ErreurGraph: chat illisible 48:notes : Graph HTTP 500"] * collecte.SEUIL_CHAT_ILLISIBLE
        self.assertEqual(collecte.chats_illisibles_persistants(statuts), ["48:notes"])

    def test_marqueur_en_tete_du_texte_de_passe(self):
        avs = ["chats : réactions du chat x non relues (%s)" % ("z" * 200)] * 6 + ["notes : chat illisible 48:notes : 500"]
        self.assertIn("chat illisible 48:notes", collecte.texte_avertissements(avs))

    def test_alerte_sante_une_fois_par_jour(self):
        etat = {"maintenant": "2026-11-03T10:00:00Z", "messages_nouveaux": [], "sante": {"chats_illisibles": ["48:notes"]}}
        r = regles.planifier(etat)["reveils"]
        self.assertEqual([x["motif"] for x in r], ["sante"])
        self.assertIn("48:notes", r[0]["detail"])
        etat["sante"]["derniere_alerte_sante"] = "2026-11-03T08:00:00Z"
        self.assertEqual(regles.planifier(etat)["reveils"], [])


if __name__ == "__main__":
    unittest.main()
