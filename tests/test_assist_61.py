"""Tests purs d' : un mail ANCIEN déplacé de dossier n'est jamais revu par la collecte, son id Graph ne sera
donc jamais remis à jour par elle — sa pièce reste illisible. Les chemins de lecture le retrouvent par son
`internet_messageId` (un `GET /me/messages?$filter=…` en lecture seule) : le filtre échappe les apostrophes (littéral
OData, comme `lire_conversation`), et 0 ou plusieurs résultats ne se devinent pas. Aucune base, aucun réseau."""
import unittest

from assistant import services_mail
from assistant.connecteurs.m365 import analyse as a
from assistant.erreurs import ErreurExterne


class TestFiltreInternetMessageId(unittest.TestCase):
    """`analyse.filtre_internet_message_id` : le littéral OData du filtre Graph (apostrophe doublée)."""

    def test_filtre_simple(self):
        self.assertEqual(a.filtre_internet_message_id("<CAD=Lmv_7Zk=x@outlook.com>"),
                         "internetMessageId eq '<CAD=Lmv_7Zk=x@outlook.com>'")

    def test_apostrophe_doubee(self):
        """Une apostrophe dans l'id : doublée, sinon le littéral OData est cassé."""
        self.assertEqual(a.filtre_internet_message_id("l'agenda@x"), "internetMessageId eq 'l''agenda@x'")

    def test_vide_refuse(self):
        for vide in (None, "", "   "):
            with self.assertRaises(ValueError):
                a.filtre_internet_message_id(vide)


class TestMailRetrouve(unittest.TestCase):
    """`analyse.mail_retrouve` : l'UNIQUE mail rendu par le filtre, ou une erreur claire — jamais de devinette."""

    def test_aucun_resultat(self):
        with self.assertRaises(ValueError) as cm:
            a.mail_retrouve([])
        self.assertIn("aucun mail", str(cm.exception))

    def test_un_seul(self):
        self.assertEqual(a.mail_retrouve([{"id": "AAMk-nouveau", "isDraft": False}]),
                         {"id": "AAMk-nouveau", "isDraft": False})

    def test_plusieurs_resultats(self):
        """Un envoi à soi-même garde deux exemplaires (reçu, envoyé) sous le même internet message id : aucun choisi."""
        with self.assertRaises(ValueError) as cm:
            a.mail_retrouve([{"id": "a"}, {"id": "b"}])
        self.assertIn("2 mails", str(cm.exception))


class TestRafraichirIdGraph(unittest.TestCase):
    """`services_mail.rafraichir_ref_message` : sans internet message id en base, l'erreur est claire et venue avant
    tout appel Graph (le test passe con et ctx à None : rien ne doit y être touché)."""

    def test_sans_internet_message_id(self):
        with self.assertRaises(ErreurExterne) as cm:
            services_mail.rafraichir_ref_message(None, None, {"id": 4821, "internet_message_id": None})
        self.assertIn("internet message id", str(cm.exception))


if __name__ == "__main__":
    unittest.main()
