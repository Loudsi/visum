"""Tests purs d' : images collées dans Teams (contenus hébergés du HTML) et images du corps d'un mail (pièces
« inline » référencées par cid:), repères « [image N] » dans le texte, signalement et téléchargement à la demande.
Graph est simulé (aucun réseau, aucun fichier écrit), aucune base."""
import unittest
from unittest import mock

from assistant import services_etat
from assistant.connecteurs.m365 import analyse as a
from assistant.connecteurs.m365 import connecteur, graph

MOI = {"mail": "camille@exemple.fr", "adresses": ["camille@exemple.fr"], "compte_id": "aad-titulaire", "nom": "Camille"}


def img_hosted(iid, avant=""):
    """Balise <img> d'une image collée Teams (contenu hébergé), comme le HTML du message les porte."""
    return ('%s<img usemap="#m" src="https://graph.microsoft.com/v1.0/chats/19:abc@thread.v2/messages/1664/'
            'hostedContents/%s/$value" width="447">' % (avant, iid))


def msg_chat(contenu, **kw):
    base = {"id": "m5116", "messageType": "message", "createdDateTime": "2026-11-03T13:26:12.9Z",
            "from": {"user": {"id": "aad-ysidore", "displayName": "Ysidore Plantagel"}},
            "body": {"contentType": "html", "content": contenu}}
    base.update(kw)
    return base


def piece_mail(i=1, cid=None, inline=False, type_="application/pdf"):
    sous_type = type_.split("/")[-1].replace("jpeg", "jpg")
    return {"id": "att%d" % i, "name": "att%d.%s" % (i, sous_type),
            "contentType": type_, "size": 100 * i, "isInline": inline, "contentId": cid}


def mail_brut(**kw):
    base = {"id": "AAMk", "receivedDateTime": "2026-11-03T14:00:00Z", "subject": "la capture",
            "from": {"emailAddress": {"name": "Anne Orsel", "address": "anne@exemple.fr"}},
            "body": {"contentType": "html", "content": "<p>voici</p>"},
            "conversationId": "conv1", "hasAttachments": False}
    base.update(kw)
    return base


class TestImagesHebergeesTeams(unittest.TestCase):
    def test_deux_images_dans_l_ordre(self):
        marque, images = a.marquer_images_hebergees("<p>voilà</p>%s%s" % (img_hosted("idA"), img_hosted("idB")))
        self.assertIn("[image 1]", marque)
        self.assertIn("[image 2]", marque)
        self.assertNotIn("<img", marque)
        self.assertEqual([i["id"] for i in images], ["idA", "idB"])
        self.assertEqual([i["nom"] for i in images], ["image-1", "image-2"])

    def test_meme_image_deux_fois_une_seule_piece(self):
        marque, images = a.marquer_images_hebergees("%s du texte %s" % (img_hosted("idA"), img_hosted("idA")))
        self.assertEqual(marque.count("[image 1]"), 2)
        self.assertEqual(len(images), 1)

    def test_image_externe_pas_une_image_collee(self):
        marque, images = a.marquer_images_hebergees('<p>x <img src="https://exemple.fr/logo.png"> y</p>')
        self.assertNotIn("[image", marque)
        self.assertEqual(images, [])

    def test_html_vide_ou_sans_image(self):
        self.assertEqual(a.marquer_images_hebergees(""), ("", []))
        self.assertEqual(a.marquer_images_hebergees("<p>ok</p>"), ("<p>ok</p>", []))

    def test_message_chat_complet_cas_5116(self):
        m = a.analyser_message_chat(msg_chat("<p>est-ce que tu as ces éléments-là :</p>%s" % img_hosted("idA")),
                                    "19:abc@thread.v2", MOI)
        self.assertEqual(m["corps_texte"], "est-ce que tu as ces éléments-là : [image 1]")
        self.assertEqual(m["images"], [{"id": "idA", "nom": "image-1", "type": None, "taille": None}])
        self.assertEqual(m["pieces"], [])
        self.assertTrue(m["a_pieces"])

    def test_message_chat_corps_texte_sans_image(self):
        m = a.analyser_message_chat(
            msg_chat("voir la capture", **{"body": {"contentType": "text", "content": "voir la capture"}}),
            "19:abc@thread.v2", MOI)
        self.assertEqual(m["corps_texte"], "voir la capture")
        self.assertEqual(m["images"], [])
        self.assertFalse(m["a_pieces"])

    def test_message_chat_sans_image_inchange(self):
        m = a.analyser_message_chat(msg_chat("<p>Bonjour&nbsp;&amp; merci</p>"), "19:abc@thread.v2", MOI)
        self.assertEqual(m["corps_texte"], "Bonjour & merci")
        self.assertEqual(m["images"], [])
        self.assertFalse(m["a_pieces"])


class TestImagesEnLigneMail(unittest.TestCase):
    def test_image_inline_referencee_marquee_et_piece(self):
        raw = mail_brut(body={"contentType": "html",
                              "content": '<p>la voici <img src="cid:img1@exemple.fr" style="width:1px"></p>'},
                        attachments=[piece_mail(1, cid="img1@exemple.fr", inline=True, type_="image/png"),
                                     piece_mail(2)])
        m = a.analyser_mail(raw, MOI)
        self.assertEqual(m["corps_texte"], "la voici [image 1]")
        self.assertEqual([p["id"] for p in m["pieces"]], ["att2"])          # la pièce « inline » n'est pas une pièce jointe
        self.assertEqual([i["id"] for i in m["images"]], ["att1"])
        self.assertEqual(m["images"][0]["type"], "image/png")
        self.assertEqual(m["images"][0]["taille"], 100)
        self.assertTrue(m["a_pieces"])

    def test_inline_sans_cid_dans_le_corps_ignorée(self):
        raw = mail_brut(body={"contentType": "html", "content": "<p>signature</p>"},
                        attachments=[piece_mail(1, cid="logo@x", inline=True, type_="image/png")])
        m = a.analyser_mail(raw, MOI)
        self.assertEqual(m["corps_texte"], "signature")
        self.assertEqual(m["images"], [])
        self.assertFalse(m["a_pieces"])

    def test_cid_sans_piece_inline_reste_invisible(self):
        raw = mail_brut(body={"contentType": "html", "content": '<p>x <img src="cid:inconnu@x"> y</p>'},
                        attachments=[piece_mail(1)])
        m = a.analyser_mail(raw, MOI)
        self.assertEqual(m["corps_texte"], "x y")
        self.assertEqual(m["images"], [])

    def test_contentid_entre_chevrons_reconnu(self):
        raw = mail_brut(body={"contentType": "html", "content": '<p>a <img src="cid:img9@x"> b</p>'},
                        attachments=[piece_mail(9, cid="<img9@x>", inline=True, type_="image/jpeg")])
        m = a.analyser_mail(raw, MOI)
        self.assertEqual(m["corps_texte"], "a [image 1] b")
        self.assertEqual([i["id"] for i in m["images"]], ["att9"])
        self.assertEqual(m["images"][0]["nom"], "att9.jpg")

    def test_pieces_donnees_a_part_comme_a_la_collecte(self):
        raw = mail_brut(body={"contentType": "html", "content": '<p>z <img src="cid:i2@x"></p>'},
                        hasAttachments=True)
        m = a.analyser_mail(raw, MOI, attachments=[piece_mail(2, cid="i2@x", inline=True, type_="image/png"),
                                                   piece_mail(3)])
        self.assertEqual(m["corps_texte"], "z [image 1]")
        self.assertEqual([p["id"] for p in m["pieces"]], ["att3"])
        self.assertEqual([i["id"] for i in m["images"]], ["att2"])
        self.assertTrue(m["a_pieces"])

    def test_sans_pieces_listees_comme_avant(self):
        m = a.analyser_mail(mail_brut(hasAttachments=True), MOI)
        self.assertEqual(m["pieces"], [])
        self.assertEqual(m["images"], [])
        self.assertTrue(m["a_pieces"])                                   # hasAttachments, pièces non listées

    def test_pieces_a_lister_cid_malgre_has_attachments_faux(self):
        # la doc Graph : hasAttachments ne compte PAS les pièces « inline » — un mail dont la seule pièce est une image
        # du corps affiche hasAttachments: false ; le cid: du corps doit déclencher le listage (reprise de recette)
        avec_cid = {"hasAttachments": False, "body": {"contentType": "html",
                                                      "content": '<p>x <img src="cid:i@x"> y</p>'}}
        self.assertTrue(a.pieces_a_lister(avec_cid))
        self.assertTrue(a.pieces_a_lister(mail_brut(hasAttachments=True)))          # pièce jointe : comme avant
        self.assertFalse(a.pieces_a_lister(mail_brut(hasAttachments=False)))        # ni pièce ni image
        texte_cid = {"hasAttachments": False, "body": {"contentType": "text", "content": "voir cid:i@x"}}
        self.assertFalse(a.pieces_a_lister(texte_cid))                # un mot « cid: » sans balise : rien à lister

    def test_lire_mail_liste_les_pieces_malgre_has_attachments_faux(self):
        mail = mail_brut(hasAttachments=False,
                         body={"contentType": "html", "content": '<p>seule une image <img src="cid:i@x"></p>'})
        pieces = [piece_mail(1, cid="i@x", inline=True, type_="image/png")]
        with mock.patch.object(connecteur, "moi", return_value=MOI), \
                mock.patch.object(graph, "obtenir", side_effect=[mail, {"value": pieces}]):
            m = connecteur.lire_mail("AAMk")
        self.assertEqual([i["id"] for i in m["images"]], ["att1"])
        self.assertEqual(m["corps_texte"], "seule une image [image 1]")

    def test_collecte_mails_liste_malgre_has_attachments_faux(self):
        mail = mail_brut(id="M1", hasAttachments=False,
                         body={"contentType": "html", "content": '<p>x <img src="cid:i@x"></p>'})
        pieces = [piece_mail(1, cid="i@x", inline=True, type_="image/png")]
        sortie = {"canaux": [], "messages": [], "avertissements": [], "curseurs": {}}
        with mock.patch.object(connecteur, "moi", return_value=MOI), \
                mock.patch.object(graph, "obtenir", side_effect=[{"value": [mail]}, {"value": pieces}]):
            connecteur._collecter_mails({}, {}, MOI, sortie)
        self.assertEqual([i["id"] for i in sortie["messages"][0]["images"]], ["att1"])
        self.assertEqual(sortie["messages"][0]["corps_texte"], "x [image 1]")


class TestTelechargementImage(unittest.TestCase):
    def test_extension_image(self):
        self.assertEqual(a.extension_image("image/png"), ".png")
        self.assertEqual(a.extension_image("image/jpeg"), ".jpg")
        self.assertEqual(a.extension_image("IMAGE/TIFF"), ".tif")
        self.assertIsNone(a.extension_image("application/octet-stream"))
        self.assertIsNone(a.extension_image(None))

    def test_chemin_et_nom_de_l_image_chat(self):
        ecrits = []
        with mock.patch.object(graph, "lire_octets", return_value=(b"\x89PNG", "image/png")) as lr, \
                mock.patch.object(connecteur, "_ecrire_fichier_sur",
                                  side_effect=lambda dossier, nom, octets: ecrits.append((dossier, nom, octets))
                                  or "/tmp/x"):
            chemin = connecteur.telecharger_image_chat("19:abc@thread.v2", "m5116", "aWQwPSF-id", "/tmp/p", "image-1")
        self.assertEqual(chemin, "/tmp/x")
        self.assertEqual(lr.call_args[0][0],
                         "/chats/19:abc@thread.v2/messages/m5116/hostedContents/aWQwPSF-id/$value")
        self.assertEqual(ecrits[0][1], "image-1.png")                    # extension venue du type MIME de la réponse
        self.assertEqual(ecrits[0][2], b"\x89PNG")

    def test_chemin_quand_le_chat_doit_etre_quote(self):
        with mock.patch.object(graph, "lire_octets", return_value=(b"x", None)) as lr, \
                mock.patch.object(connecteur, "_ecrire_fichier_sur", return_value="/tmp/y"):
            connecteur.telecharger_image_chat("19:a b@thread.v2", "m1", "id-1", "/tmp/p", "capture")
        self.assertEqual(lr.call_args[0][0],
                         "/chats/19:a%20b@thread.v2/messages/m1/hostedContents/id-1/$value")

    def test_lire_octets_authentifie(self):
        def ouvrir(methode, url, entetes, corps):
            self.assertIn("Bearer ", entetes["Authorization"])
            self.assertEqual(url, graph.RACINE + "/chats/c/messages/m/hostedContents/i/$value")
            return 200, {"Content-Type": "image/png"}, b"octets"
        with mock.patch.object(graph.auth, "jeton_acces", return_value="JETON-TEST"):
            octets, ctype = graph.lire_octets("/chats/c/messages/m/hostedContents/i/$value", 100, ouvrir=ouvrir)
        self.assertEqual((octets, ctype), (b"octets", "image/png"))

    def test_lire_octets_refuse_et_borne(self):
        with mock.patch.object(graph.auth, "jeton_acces", return_value="JETON-TEST"):
            with self.assertRaises(graph.ErreurGraph):
                graph.lire_octets("/x/$value", 10, ouvrir=lambda *a: (403, {}, b""))
            with self.assertRaises(graph.ErreurGraph):
                graph.lire_octets("/x/$value", 3, ouvrir=lambda *a: (200, {}, b"1234"))


class TestSignalement(unittest.TestCase):
    def test_aucune_image(self):
        self.assertIsNone(services_etat.ligne_images([]))
        self.assertIsNone(services_etat.ligne_images(None))

    def test_une_puis_deux_images(self):
        self.assertEqual(services_etat.ligne_images([{"id": 812}]),
                         "1 image : `assistant piece lire 812`")
        self.assertEqual(services_etat.ligne_images([{"id": 812}, {"id": 813}]),
                         "2 images : `assistant piece lire 812`, `assistant piece lire 813`")


if __name__ == "__main__":
    unittest.main()
