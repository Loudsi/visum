"""Tests purs d' : `piece lire` lit un mail joint à un mail (pièce `itemAttachment` de type message, rendue en
`.eml` par `GET …/attachments/{id}/$value`), analyse du `.eml`, décision selon la nature de la pièce, refus clairs.
Graph est simulé (aucun réseau), l'écriture du fichier est simulée, aucune base."""
import unittest
from unittest import mock

from assistant.connecteurs.base import ErreurConnecteur
from assistant.connecteurs.m365 import analyse as a
from assistant.connecteurs.m365 import connecteur, graph

FICHIER = {"@odata.type": "#microsoft.graph.fileAttachment", "id": "p1", "name": "a.pdf", "contentBytes": "aGVsbG8="}
MESSAGE = {"@odata.type": "#microsoft.graph.itemAttachment", "id": "p2", "name": "Compte rendu d'entretien", "size": 900}
MESSAGE_EXPAND = dict(MESSAGE, item={"@odata.type": "#microsoft.graph.message", "subject": "CR"})
EVENEMENT = dict(MESSAGE, item={"@odata.type": "#microsoft.graph.event"})
CONTACT = dict(MESSAGE, item={"@odata.type": "#microsoft.graph.contact"})
REFERENCE = {"@odata.type": "#microsoft.graph.referenceAttachment", "id": "p3", "name": "lien"}

EML = (b"From: =?utf-8?q?=C3=89loi_Test?= <eloi@exemple.fr>\r\n"
       b"To: camille@exemple.fr\r\nDate: Tue, 03 Nov 2026 14:30:00 +0100\r\n"
       b"Subject: =?utf-8?q?Compte_rendu_d=27entretien?=\r\nMIME-Version: 1.0\r\n"
       b"Content-Type: multipart/mixed; boundary=XX\r\n\r\n"
       b"--XX\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Transfer-Encoding: 8bit\r\n\r\n"
       b"Bonjour,\r\nLe candidat est solide.\r\n"
       b"--XX\r\nContent-Type: application/pdf; name=\"grille.pdf\"\r\nContent-Disposition: attachment; filename=\"grille.pdf\"\r\n"
       b"Content-Transfer-Encoding: base64\r\n\r\naGVsbG8gd29ybGQ=\r\n--XX--\r\n")

EML_HTML = (b"From: a@exemple.fr\r\nSubject: s\r\nContent-Type: text/html; charset=utf-8\r\n\r\n"
            b"<html><style>p{}</style><body><p>Salut&nbsp;toi</p></body></html>")


class NatureTest(unittest.TestCase):
    def test_natures(self):
        self.assertEqual(a.nature_piece_mail(FICHIER), "fichier")
        self.assertEqual(a.nature_piece_mail(MESSAGE_EXPAND), "message")
        self.assertEqual(a.nature_piece_mail(dict(MESSAGE, item={"@odata.type": "#microsoft.graph.eventMessage"})), "message")
        self.assertEqual(a.nature_piece_mail(EVENEMENT), "element")
        self.assertEqual(a.nature_piece_mail(CONTACT), "element")
        self.assertEqual(a.nature_piece_mail(MESSAGE), "element")       # type de l'élément inconnu : refus prudent
        self.assertEqual(a.nature_piece_mail(REFERENCE), "reference")

    def test_refus_disent_le_cas(self):
        self.assertIn("référence cloud", a.refus_piece_mail("reference", REFERENCE))
        r = a.refus_piece_mail("element", EVENEMENT)
        self.assertIn("élément joint", r)
        self.assertIn("event", r)
        self.assertNotIn("référence cloud", r)
        self.assertIn("indéterminé", a.refus_piece_mail("element", MESSAGE))


class AnalyseEmlTest(unittest.TestCase):
    def test_multipart(self):
        r = a.analyser_eml(EML)
        self.assertEqual(r["objet"], "Compte rendu d'entretien")
        self.assertIn("Éloi Test", r["expediteur"])
        self.assertIn("eloi@exemple.fr", r["expediteur"])
        self.assertEqual(r["date"], "2026-11-03T13:30:00Z")
        self.assertIn("Le candidat est solide.", r["texte"])
        self.assertEqual([p["nom"] for p in r["pieces"]], ["grille.pdf"])
        self.assertEqual(r["pieces"][0]["type"], "application/pdf")
        self.assertEqual(r["pieces"][0]["taille"], len(b"hello world"))

    def test_html_seul(self):
        r = a.analyser_eml(EML_HTML)
        self.assertEqual(r["texte"], "Salut toi")
        self.assertEqual(r["pieces"], [])

    def test_vide_ou_illisible_ne_leve_pas(self):
        r = a.analyser_eml(b"")
        self.assertEqual((r["texte"], r["pieces"], r["objet"]), ("", [], None))

    def test_corps_tronque(self):
        gros = b"Subject: s\r\nContent-Type: text/plain\r\n\r\n" + b"x" * (a.CORPS_MAX + 50)
        self.assertEqual(len(a.analyser_eml(gros)["texte"]), a.CORPS_MAX)


class TelechargementTest(unittest.TestCase):
    def appel(self, *reponses, octets=EML):
        ecrit = {}

        def ecrire(dossier, nom, contenu):
            ecrit.update(nom=nom, contenu=contenu)
            return "/d/" + nom
        with mock.patch.object(graph, "obtenir", side_effect=list(reponses)) as ob, \
                mock.patch.object(graph, "lire_octets", return_value=(octets, "message/rfc822")) as lo, \
                mock.patch.object(connecteur, "_ecrire_fichier_sur", side_effect=ecrire):
            res = connecteur.telecharger_piece_detail("m", "p", "/d")
        return res, ecrit, ob, lo

    def test_mail_joint_en_eml_avec_texte(self):
        (chemin, joint), ecrit, ob, lo = self.appel(MESSAGE, MESSAGE_EXPAND)
        self.assertEqual(chemin, "/d/Compte rendu d'entretien.eml")
        self.assertEqual(ecrit["contenu"], EML)
        self.assertIn("/attachments/p/$value", lo.call_args[0][0])
        self.assertIn("$expand=microsoft.graph.itemattachment/item", ob.call_args_list[1][0][0])
        self.assertEqual(joint["objet"], "Compte rendu d'entretien")
        self.assertIn("Le candidat est solide.", joint["texte"])

    def test_extension_eml_non_doublee(self):
        r = dict(MESSAGE, name="mail.EML")
        _, ecrit, _, _ = self.appel(r, dict(r, item=MESSAGE_EXPAND["item"]))
        self.assertEqual(ecrit["nom"], "mail.EML")

    def test_fichier_inchange_un_seul_appel(self):
        (chemin, joint), ecrit, ob, lo = self.appel(FICHIER)
        self.assertEqual((chemin, joint, ecrit["nom"], ecrit["contenu"]), ("/d/a.pdf", None, "a.pdf", b"hello"))
        self.assertEqual(ob.call_count, 1)
        lo.assert_not_called()

    def test_evenement_et_contact_refuses_sans_telechargement(self):
        for item in (EVENEMENT, CONTACT):
            with self.assertRaises(ErreurConnecteur) as c:
                self.appel(MESSAGE, item)
            self.assertIn("élément joint", str(c.exception))

    def test_reference_refusee(self):
        with self.assertRaises(ErreurConnecteur) as c:
            self.appel(REFERENCE)
        self.assertIn("référence cloud", str(c.exception))

    def test_telecharger_piece_rend_le_chemin(self):
        with mock.patch.object(connecteur, "telecharger_piece_detail", return_value=("/d/x.eml", {"objet": "s"})):
            self.assertEqual(connecteur.telecharger_piece("m", "p", "/d"), "/d/x.eml")


if __name__ == "__main__":
    unittest.main()
