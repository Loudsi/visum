"""Lot N23 : `piece lire` lit les fichiers partagés dans un chat Teams. Tests purs (faux Graph, dossier temporaire)."""
import base64
import os
import stat
import tempfile
import unittest
from unittest import mock

from assistant.connecteurs import base
from assistant.connecteurs.m365 import analyse, connecteur, graph


def lire_fichier(chemin):
    with open(chemin, "rb") as f:
        return f.read()


class TestPur(unittest.TestCase):
    def test_voie(self):
        self.assertEqual(analyse.voie_piece("conversation_mail"), "mail")
        for t in ("chat_1a1", "chat_groupe", "notes", "canal_equipe", None):
            self.assertEqual(analyse.voie_piece(t), "chat")

    def test_id_partage_exemple_de_la_documentation(self):
        url = "https://onedrive.live.com/redir?resid=1231244193912!12&authKey=!1243234"
        self.assertEqual(analyse.id_partage(url),
                         "u!aHR0cHM6Ly9vbmVkcml2ZS5saXZlLmNvbS9yZWRpcj9yZXNpZD0xMjMxMjQ0MTkzOTEyITEyJmF1dGhLZXk9ITEyNDMyMzQ")

    def test_id_partage_sans_remplissage_ni_plus_ni_barre(self):
        for url in ("https://x.sharepoint.com/:w:/r/a?e=1", "https://x.sharepoint.com/personal/é/a>b?c=d~e", "https://x/?" + "?" * 7):
            i = analyse.id_partage(url)
            self.assertTrue(i.startswith("u!"))
            self.assertTrue(set(i[2:]) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_"))
            b64 = i[2:].replace("-", "+").replace("_", "/")
            self.assertEqual(base64.b64decode(b64 + "=" * (-len(b64) % 4)).decode("utf-8"), url)

    def test_piece_du_message(self):
        att = [{"id": "A", "name": "a.docx"}, {"id": "B", "name": "b.pptx"}]
        self.assertEqual(analyse.piece_du_message(att, "B")["name"], "b.pptx")
        self.assertEqual(analyse.piece_du_message(att, "Z", "a.docx")["id"], "A")        # repli sur le nom
        self.assertIsNone(analyse.piece_du_message(att, "Z", "inconnu"))
        self.assertIsNone(analyse.piece_du_message(None, "A"))

    def test_lien_fichier(self):
        self.assertEqual(analyse.lien_fichier_de_piece({"contentUrl": "https://x.sharepoint.com/f"}), "https://x.sharepoint.com/f")
        self.assertIsNone(analyse.lien_fichier_de_piece({"contentUrl": "http://x/f"}))
        self.assertIsNone(analyse.lien_fichier_de_piece({"contentUrl": "file:///etc/passwd"}))
        self.assertIsNone(analyse.lien_fichier_de_piece({}))

    def test_url_telechargement(self):
        ok = {"@microsoft.graph.downloadUrl": "https://dl.exemple/x", "name": "a"}
        self.assertEqual(analyse.url_telechargement(ok), "https://dl.exemple/x")
        self.assertIsNone(analyse.url_telechargement(dict(ok, folder={"childCount": 3})))
        self.assertIsNone(analyse.url_telechargement({"@microsoft.graph.downloadUrl": "http://dl/x"}))
        self.assertIsNone(analyse.url_telechargement({}))


class FauxGraph:
    ErreurGraph = graph.ErreurGraph
    quoter = staticmethod(graph.quoter)

    def __init__(self, message, item, octets=b"contenu", erreur_partage=None):
        self.message, self.item, self.octets, self.erreur_partage = message, item, octets, erreur_partage
        self.appels = []

    def obtenir(self, chemin, **kw):
        self.appels.append(chemin)
        if chemin.startswith("/shares/"):
            if self.erreur_partage:
                raise self.erreur_partage
            return self.item
        return self.message

    def telecharger_octets(self, url, max_octets, **kw):
        self.appels.append("GET " + url)
        return self.octets


MSG = {"attachments": [{"id": "GUID1", "name": "DC.docx", "contentType": "reference",
                        "contentUrl": "https://exemple-my.sharepoint.com/personal/y/DC.docx"}]}
ITEM = {"name": "DC_2026.docx", "size": 7, "@microsoft.graph.downloadUrl": "https://dl.exemple/x"}


class TestTelechargement(unittest.TestCase):
    def lire(self, faux, dossier, piece_id="GUID1"):
        with mock.patch.object(connecteur, "graph", faux):
            return connecteur.telecharger_piece_chat("19:chat@unq.gbl.spaces", "MSGID", piece_id, dossier, "DC.docx")

    def test_voie_complete_lecture_seule(self):
        with tempfile.TemporaryDirectory() as d:
            faux = FauxGraph(MSG, ITEM)
            chemin = self.lire(faux, os.path.join(d, "pieces"))
            self.assertEqual(lire_fichier(chemin), b"contenu")
            self.assertEqual(os.path.basename(chemin), "DC_2026.docx")
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(os.stat(chemin).st_mode), 0o600)
                self.assertEqual(stat.S_IMODE(os.stat(os.path.dirname(chemin)).st_mode), 0o700)
        self.assertTrue(faux.appels[0].startswith("/me/chats/"))
        self.assertTrue(faux.appels[1].startswith("/shares/u!"))
        self.assertEqual(faux.appels[2], "GET https://dl.exemple/x")
        self.assertEqual(len(faux.appels), 3)                              # trois lectures, aucune écriture

    def test_jamais_ecrase(self):
        with tempfile.TemporaryDirectory() as d:
            a = self.lire(FauxGraph(MSG, ITEM), d)
            b = self.lire(FauxGraph(MSG, ITEM, b"autre"), d)
            self.assertNotEqual(a, b)
            self.assertEqual(lire_fichier(a), b"contenu")
            self.assertIn("(2)", os.path.basename(b))

    def test_nom_dangereux_reste_dans_le_dossier(self):
        with tempfile.TemporaryDirectory() as d:
            chemin = self.lire(FauxGraph(MSG, dict(ITEM, name="../../etc/.passwd")), d)
            self.assertEqual(os.path.dirname(os.path.realpath(chemin)), os.path.realpath(d))

    def test_fichier_non_partage_est_dit_clairement(self):
        with tempfile.TemporaryDirectory() as d:
            faux = FauxGraph(MSG, ITEM, erreur_partage=graph.ErreurGraph("403", statut=403))
            with self.assertRaises(base.ErreurConnecteur) as cm:
                self.lire(faux, d)
            self.assertIn("pas partagé avec le titulaire", str(cm.exception))
            self.assertIn("aucun contournement", str(cm.exception))
            self.assertEqual(os.listdir(d), [])

    def test_autre_erreur_remontee_telle_quelle(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(graph.ErreurGraph):
                self.lire(FauxGraph(MSG, ITEM, erreur_partage=graph.ErreurGraph("500", statut=500)), d)

    def test_piece_absente_du_message(self):
        with tempfile.TemporaryDirectory() as d:
            with self.assertRaises(base.ErreurConnecteur):
                self.lire(FauxGraph({"attachments": []}, ITEM), d, "GUID1")

    def test_piece_sans_lien(self):
        with tempfile.TemporaryDirectory() as d:
            msg = {"attachments": [{"id": "GUID1", "name": "DC.docx", "contentType": "reference"}]}
            with self.assertRaises(base.ErreurConnecteur):
                self.lire(FauxGraph(msg, ITEM), d)

    def test_dossier_ou_trop_gros_refuses_avant_telechargement(self):
        with tempfile.TemporaryDirectory() as d:
            for item in (dict(ITEM, folder={"childCount": 1}), dict(ITEM, size=connecteur.PIECE_LECTURE_MAX + 1)):
                faux = FauxGraph(MSG, item)
                with self.assertRaises(base.ErreurConnecteur):
                    self.lire(faux, d)
                self.assertFalse(any(a.startswith("GET ") for a in faux.appels))


class TestTelechargerOctets(unittest.TestCase):
    def test_sans_jeton_et_limite(self):
        vus = []

        def ouvrir(methode, url, entetes, corps):
            vus.append((methode, entetes))
            return 200, {}, b"12345"
        self.assertEqual(graph.telecharger_octets("https://dl/x", 10, ouvrir=ouvrir), b"12345")
        self.assertEqual(vus[0][0], "GET")
        self.assertNotIn("Authorization", vus[0][1])
        with self.assertRaises(graph.ErreurGraph):
            graph.telecharger_octets("https://dl/x", 3, ouvrir=ouvrir)

    def test_statut_non_200(self):
        with self.assertRaises(graph.ErreurGraph) as cm:
            graph.telecharger_octets("https://dl/x", 10, ouvrir=lambda *a: (403, {}, b""))
        self.assertEqual(cm.exception.statut, 403)


if __name__ == "__main__":
    unittest.main()
