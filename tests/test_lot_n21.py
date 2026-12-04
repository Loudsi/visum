"""Lot N21 : pièces de plus de 3 Mo par session d'envoi Graph. Tests purs (faux Graph, aucun réseau)."""
import unittest
from unittest import mock

from assistant.connecteurs import base
from assistant.connecteurs.m365 import analyse, connecteur, graph
from assistant.noyau import mail as mp

MO = 1024 * 1024


class TestDecoupage(unittest.TestCase):
    def test_seuil_session(self):
        self.assertFalse(mp.par_session(3 * MO))
        self.assertTrue(mp.par_session(3 * MO + 1))

    def test_morceaux_couvrent_tout_sans_trou(self):
        for taille in (1, mp.MORCEAU - 1, mp.MORCEAU, mp.MORCEAU + 1, 9 * MO, 150 * MO):
            plages = mp.morceaux(taille)
            self.assertEqual(plages[0][0], 0)
            self.assertEqual(plages[-1][1], taille - 1)
            for (_, f), (d, _) in zip(plages, plages[1:]):
                self.assertEqual(d, f + 1)
            for d, f in plages:
                self.assertLessEqual(f - d + 1, mp.MORCEAU)

    def test_morceau_multiple_de_320_kio(self):
        self.assertEqual(mp.MORCEAU % 327680, 0)
        self.assertLess(mp.MORCEAU, 4 * MO)
        for d, f in mp.morceaux(9 * MO)[:-1]:
            self.assertEqual((f - d + 1) % 327680, 0)

    def test_vide(self):
        self.assertEqual(mp.morceaux(0), [])

    def test_limites(self):
        self.assertEqual(mp.PIECE_MAX, 150 * MO)
        self.assertEqual(mp.controler_total_pieces([100 * MO, 40 * MO]), [])
        self.assertTrue(mp.controler_total_pieces([100 * MO, 51 * MO]))
        self.assertEqual(mp.controler_piece({"nom": "a.zip", "taille": 9 * MO, "existe": True, "est_fichier": True,
                                             "est_lien": False, "reel": "/tmp/a.zip", "chemin": "/tmp/a.zip"},
                                            "/home/x", ()), [])

    def test_avertissement_au_dela_de_20_mo(self):
        self.assertIsNone(mp.avertissement_total([10 * MO, 10 * MO]))
        self.assertIn("21 Mo", mp.avertissement_total([21 * MO]))
        self.assertIn("PIÈCES", mp.avertissement_total([21 * MO]))


class TestCorps(unittest.TestCase):
    def test_session(self):
        c = analyse.corps_session_piece("a.zip", 9 * MO, "application/zip")
        self.assertEqual(c["AttachmentItem"], {"attachmentType": "file", "name": "a.zip", "size": 9 * MO,
                                               "contentType": "application/zip"})

    def test_entetes_morceau_sans_jeton(self):
        e = analyse.entetes_morceau(0, 99, 1000)
        self.assertEqual(e["Content-Range"], "bytes 0-99/1000")
        self.assertEqual(e["Content-Length"], "100")
        self.assertNotIn("Authorization", e)


class FauxGraph:
    """Enregistre les appels de `_joindre` ; la session rend une uploadUrl, le dernier morceau 201."""

    def __init__(self, total):
        self.total, self.posts, self.puts = total, [], []

    def poster(self, chemin, corps, **kw):
        self.posts.append((chemin, corps))
        return 200, {"uploadUrl": "https://upload.exemple/s1"} if chemin.endswith("createUploadSession") else {}

    def televerser_morceau(self, url, octets, debut, fin, total, **kw):
        self.puts.append((url, debut, fin, total, fin - debut + 1))
        return (201 if fin == total - 1 else 200), {}


class TestJoindre(unittest.TestCase):
    def joindre(self, taille):
        faux = FauxGraph(taille)
        piece = {"nom": "archive.zip", "mime": "application/zip", "contenu": b"x" * taille}
        with mock.patch.object(connecteur, "graph", faux):
            statut = connecteur._joindre("BID", piece)
        return faux, statut

    def test_petite_piece_un_seul_post(self):
        faux, _ = self.joindre(3 * MO)
        self.assertEqual([c for c, _ in faux.posts], ["/me/messages/BID/attachments"])
        self.assertEqual(faux.puts, [])

    def test_grosse_piece_par_session(self):
        faux, statut = self.joindre(9 * MO)
        self.assertEqual([c for c, _ in faux.posts], ["/me/messages/BID/attachments/createUploadSession"])
        self.assertEqual(statut, 201)
        self.assertEqual(faux.puts[0][1], 0)
        self.assertEqual(faux.puts[-1][2], 9 * MO - 1)
        self.assertEqual(sum(p[4] for p in faux.puts), 9 * MO)
        self.assertTrue(all(p[0] == "https://upload.exemple/s1" for p in faux.puts))

    def test_session_sans_url_est_un_echec(self):
        faux = FauxGraph(4 * MO)
        faux.poster = lambda chemin, corps, **kw: (200, {})
        with mock.patch.object(connecteur, "graph", faux):
            with self.assertRaises(base.ErreurConnecteur):
                connecteur._joindre("BID", {"nom": "a", "mime": None, "contenu": b"x" * (4 * MO)})


class TestTeleverserMorceau(unittest.TestCase):
    def test_put_sans_jeton_et_plage(self):
        vus = []

        def ouvrir(methode, url, entetes, corps):
            vus.append((methode, url, entetes, len(corps)))
            return 200, {}, b"{}"
        graph.televerser_morceau("https://u/x", b"a" * 100, 10, 59, 100, ouvrir=ouvrir)
        m, url, entetes, n = vus[0]
        self.assertEqual((m, url, n), ("PUT", "https://u/x", 50))
        self.assertEqual(entetes["Content-Range"], "bytes 10-59/100")
        self.assertNotIn("Authorization", entetes)

    def test_echec_leve_sans_reprise(self):
        appels = []

        def ouvrir(*a):
            appels.append(a)
            return 500, {}, b"{}"
        with self.assertRaises(graph.ErreurGraph):
            graph.televerser_morceau("https://u/x", b"a" * 10, 0, 9, 10, ouvrir=ouvrir)
        self.assertEqual(len(appels), 1)


if __name__ == "__main__":
    unittest.main()
