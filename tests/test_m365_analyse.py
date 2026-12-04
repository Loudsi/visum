"""Tests purs des analyseurs M365 : réponses Graph figées fabriquées à la main, aucun réseau, aucune écriture."""
import unittest
from datetime import datetime, timezone

from assistant.connecteurs.m365 import analyse as a
from assistant.noyau import temps


def setUpModule():      # ces cas sont écrits pour Paris, quel que soit le fuseau du poste
    temps.configurer("Europe/Paris")


def tearDownModule():
    temps.configurer(None)


MOI = {"mail": "camille@exemple.fr", "adresses": ["camille@exemple.fr", "camille.upn@exemple.fr"],
       "compte_id": "aad-titulaire", "nom": "Camille Kervadec"}


def msg_chat(**kw):
    base = {"id": "m1", "createdDateTime": "2026-10-16T09:59:04.123Z", "messageType": "message",
            "from": {"user": {"id": "aad-autre", "displayName": "Anne Orsel"}},
            "body": {"contentType": "html", "content": "<p>Bonjour&nbsp;&amp; merci</p>"}}
    base.update(kw)
    return base


class TestTemps(unittest.TestCase):
    def test_utc_avec_fraction(self):
        self.assertEqual(a.vers_utc_iso("2026-10-16T09:59:04.1234567Z"), "2026-10-16T09:59:04Z")

    def test_naif_sept_decimales_en_utc(self):
        self.assertEqual(a.vers_utc_iso({"dateTime": "2026-10-09T09:00:00.0000000", "timeZone": "UTC"}),
                         "2026-10-09T09:00:00Z")

    def test_paris_ete_et_hiver(self):
        self.assertEqual(a.vers_utc_iso({"dateTime": "2026-10-09T09:00:00", "timeZone": "Europe/Paris"}),
                         "2026-10-09T07:00:00Z")
        self.assertEqual(a.vers_utc_iso({"dateTime": "2026-12-09T09:00:00", "timeZone": "Romance Standard Time"}),
                         "2026-12-09T08:00:00Z")

    def test_decalage_explicite(self):
        self.assertEqual(a.vers_utc_iso("2026-10-16T11:00:00+02:00"), "2026-10-16T09:00:00Z")

    def test_vide_ou_illisible(self):
        self.assertIsNone(a.vers_utc_iso(None))
        self.assertIsNone(a.vers_utc_iso("hier"))

    def test_epoch_garde_la_sous_seconde(self):
        self.assertGreater(a.epoch("2026-10-16T09:59:04.500Z"), a.epoch("2026-10-16T09:59:04Z"))

    def test_fenetre_agenda_minuit_paris_en_utc(self):
        maintenant = datetime(2026, 10, 16, 12, 0, tzinfo=timezone.utc)  # 14h Paris (UTC+2)
        self.assertEqual(a.fenetre_agenda(14, maintenant), ("2026-10-15T22:00:00Z", "2026-10-29T23:00:00Z"))  # bascule à l heure d hiver le 25/10


class TestTexte(unittest.TestCase):
    def test_texte_simple_entites_et_balises(self):
        self.assertEqual(a.texte_simple("<p>a&nbsp;&amp;&nbsp;b &lt;c&gt; &quot;d&quot; &#39;e&#39; &eacute;</p><br>"),
                         "a & b <c> \"d\" 'e' é")

    def test_texte_simple_ignore_style_et_script(self):
        self.assertEqual(a.texte_simple("<style>p{color:red}</style><p>ok</p><script>x()</script>"), "ok")

    def test_texte_simple_vide(self):
        self.assertEqual(a.texte_simple(None), "")

    def test_texte_vers_html_echappe_et_liste(self):
        # ni ligne vide ni <br> en trop collés à la liste (le <ul> est un bloc)
        self.assertEqual(a.texte_vers_html("a <b> & c\n\n- un\n- deux\nfin"),
                         "a &lt;b&gt; &amp; c<ul><li>un</li><li>deux</li></ul>fin<br>")

    def test_texte_vers_html_gras_italique_liens(self):
        h = a.texte_vers_html("**1. But**\nvoir *ça* et [le site](https://exemple.fr/x)\n- **un** point\n- [mail](mailto:a@b.fr)")
        self.assertIn("<strong>1. But</strong><br>", h)
        self.assertIn("<em>ça</em>", h)
        self.assertIn('<a href="https://exemple.fr/x">le site</a>', h)
        self.assertIn("<li><strong>un</strong> point</li>", h)
        self.assertIn('<li><a href="mailto:a@b.fr">mail</a></li>', h)
        self.assertNotIn("**", h)

    def test_texte_vers_html_lien_dangereux_et_html_libre(self):
        h = a.texte_vers_html("[x](javascript:alert(1)) **<img src=x onerror=alert(1)>**")
        self.assertNotIn("<a ", h)
        self.assertNotIn("<img", h)
        self.assertIn("&lt;img", h)

    def test_texte_vers_html_paragraphes_et_liste_sans_double_espace(self):
        self.assertEqual(a.texte_vers_html("Intro\n\nSuite\n\n- a\n- b\n\nFin"),
                         "Intro<br><br>Suite<ul><li>a</li><li>b</li></ul>Fin<br>")

    def test_texte_vers_html_titre(self):
        # les titres deviennent <h1>..<h3> (avant : du texte) ; un dièse collé reste du texte
        self.assertEqual(a.texte_vers_html("# Titre\n\nSuite"), "<h1>Titre</h1>Suite<br>")
        self.assertEqual(a.texte_vers_html("#tag"), "#tag<br>")

    def test_emoji_seul_rendu_par_son_alt(self):
        # message 4836 du 22/10 : corps Graph exact, versé vide avant le correctif
        html = '<p><emoji id="salute" alt="🫡" title="Saluting face"></emoji></p>'
        self.assertEqual(a.texte_simple(html), "🫡")
        self.assertEqual(a._corps({"contentType": "html", "content": html}), "🫡")

    def test_emoji_dans_une_phrase_et_variantes(self):
        self.assertEqual(a.texte_simple('<p>Merci <emoji id="x" alt="🙏" title="p"></emoji> à toi</p>'), "Merci 🙏 à toi")
        self.assertEqual(a.texte_simple("<p><emoji alt='👍'></emoji><emoji alt=\"👍\"/></p>"), "👍👍")
        self.assertEqual(a.texte_simple('<EMOJI ALT="🎉"></EMOJI>'), "🎉")
        self.assertEqual(a.texte_simple('<p><emoji title="Cool"></emoji></p>'), "[Cool]")      # sans alt : le titre
        self.assertEqual(a.texte_simple('<p>a <emoji id="x"></emoji> b</p>'), "a b")             # ni alt ni titre : rien

    def test_emoji_n_ouvre_pas_de_html(self):
        # l'alt est du TEXTE : décodé une fois, comme tout le corps (le texte est échappé à la sortie), jamais une balise
        self.assertEqual(a.texte_simple('<emoji alt="&lt;b&gt;"></emoji>'), "<b>")

    def test_texte_sans_emoji_inchange(self):
        self.assertEqual(a.texte_simple("<p>ok&nbsp;&amp;</p>"), "ok &")

    def test_texte_vers_html_aucun_html_libre(self):
        self.assertNotIn("<script>", a.texte_vers_html("<script>alert(1)</script>"))

    def test_corps_tronque_a_20000(self):
        m = a.analyser_message_chat(msg_chat(body={"contentType": "html", "content": "<p>" + "x" * 30000 + "</p>"}), "c")
        self.assertEqual(len(m["corps_texte"]), 20000)

    def test_corps_texte_brut_garde_les_chevrons(self):
        m = a.analyser_message_chat(msg_chat(body={"contentType": "text", "content": "1 < 2\n  et 3 > 2"}), "c")
        self.assertEqual(m["corps_texte"], "1 < 2 et 3 > 2")

    def test_corps_ecriture(self):
        self.assertEqual(a.corps_message_chat("<b>x</b>", html=True)["body"],
                         {"contentType": "html", "content": "<b>x</b>"})
        self.assertEqual(a.corps_message_chat("a<b", html=False)["body"]["content"], "a&lt;b<br>")
        c = a.corps_mail("Sujet", "Texte", "camille@exemple.fr")
        self.assertEqual(c["message"]["toRecipients"], [{"emailAddress": {"address": "camille@exemple.fr"}}])
        self.assertEqual(c["message"]["body"]["contentType"], "Text")
        self.assertTrue(c["saveToSentItems"])


class TestChat(unittest.TestCase):
    def test_message_d_autrui(self):
        m = a.analyser_message_chat(msg_chat(), "chat1", MOI)
        self.assertEqual((m["canal_ref"], m["ref_message"], m["auteur_nom"], m["auteur_compte_id"]),
                         ("chat1", "m1", "Anne Orsel", "aad-autre"))
        self.assertFalse(m["de_titulaire"])
        self.assertEqual(m["recu_le"], "2026-10-16T09:59:04Z")
        self.assertEqual(m["corps_texte"], "Bonjour & merci")
        self.assertEqual((m["a_pieces"], m["pieces"]), (False, []))

    def test_message_de_titulaire_par_identite(self):
        m = a.analyser_message_chat(msg_chat(**{"from": {"user": {"id": "aad-titulaire", "displayName": "Autre Nom"}}}),
                                    "chat1", MOI)
        self.assertTrue(m["de_titulaire"])

    def test_homonyme_n_est_pas_titulaire(self):
        m = a.analyser_message_chat(msg_chat(**{"from": {"user": {"id": "aad-x", "displayName": "Camille Kervadec"}}}),
                                    "chat1", MOI)
        self.assertFalse(m["de_titulaire"])

    def test_sans_identite_jamais_de_titulaire(self):
        self.assertFalse(a.analyser_message_chat(msg_chat(), "c", None)["de_titulaire"])

    def test_message_systeme_ignore(self):
        self.assertIsNone(a.analyser_message_chat(msg_chat(messageType="systemEventMessage"), "c", MOI))

    def test_message_supprime_ignore(self):
        self.assertIsNone(a.analyser_message_chat(msg_chat(deletedDateTime="2026-10-16T10:00:00Z"), "c", MOI))
        self.assertIsNone(a.analyser_message_chat(msg_chat(isDeleted=True), "c", MOI))

    def test_apercu_sans_from(self):
        m = a.analyser_message_chat(msg_chat(**{"from": None}), "c", MOI)
        self.assertIsNone(m["auteur_nom"])
        self.assertFalse(m["de_titulaire"])

    def test_auteur_application(self):
        m = a.analyser_message_chat(msg_chat(**{"from": {"application": {"displayName": "Bot"}}}), "c", MOI)
        self.assertEqual(m["auteur_nom"], "Bot")

    def test_reponse_et_pieces(self):
        m = a.analyser_message_chat(msg_chat(replyToId="m0", attachments=[
            {"id": "p1", "name": "plan.pdf", "contentType": "reference"},
            {"id": "p2", "name": None, "contentType": "messageReference"}]), "c", MOI)
        self.assertEqual(m["repond_a_ref"], "m0")
        self.assertTrue(m["a_pieces"])
        self.assertEqual(m["pieces"], [{"id": "p1", "nom": "plan.pdf", "type": "reference", "taille": None}])


class TestCanal(unittest.TestCase):
    MEMBRES = [{"displayName": "Camille Kervadec", "email": "camille@exemple.fr", "userId": "aad-titulaire"},
               {"displayName": "Anne Orsel", "email": "anne@exemple.fr", "userId": "aad-anne"},
               {"displayName": "Paul Durand", "email": "paul@exemple.fr", "userId": "aad-paul"}]

    def test_un_a_un_titre_autre_membre(self):
        c = a.analyser_canal({"id": "19:x", "chatType": "oneOnOne", "topic": None, "members": self.MEMBRES[:2]}, MOI)
        self.assertEqual((c["type"], c["titre"]), ("chat_1a1", "Anne Orsel"))
        self.assertEqual(c["membres"][1], {"nom": "Anne Orsel", "mail": "anne@exemple.fr", "compte_id": "aad-anne"})

    def test_groupe_sans_sujet(self):
        c = a.analyser_canal({"id": "19:y", "chatType": "group", "members": self.MEMBRES}, MOI)
        self.assertEqual((c["type"], c["titre"]), ("chat_groupe", "Anne Orsel & Paul Durand"))

    def test_reunion_avec_sujet(self):
        c = a.analyser_canal({"id": "19:meeting_z", "chatType": "meeting", "topic": "Point projet",
                              "members": self.MEMBRES}, MOI)
        self.assertEqual((c["type"], c["titre"], c["type_graph"]), ("chat_groupe", "Point projet", "meeting"))

    def test_notes(self):
        c = a.analyser_canal({"id": "48:notes", "chatType": "unknownFutureValue", "members": []}, MOI)
        self.assertEqual((c["type"], c["titre"]), ("notes", None))

    def test_membre_sans_mail(self):
        c = a.analyser_canal({"id": "19:x", "chatType": "group", "members": [{"displayName": "Invité", "userId": "u"}]})
        self.assertIsNone(c["membres"][0]["mail"])


class TestMail(unittest.TestCase):
    BASE = {"id": "AAMk=", "conversationId": "conv1", "internetMessageId": "<abc@x>",
            "receivedDateTime": "2026-10-16T08:01:02Z", "subject": "Devis",
            "from": {"emailAddress": {"name": "Anne", "address": "Anne@Exemple.fr"}},
            "toRecipients": [{"emailAddress": {"name": "Camille", "address": "camille@exemple.fr"}}],
            "ccRecipients": [], "body": {"contentType": "html", "content": "<div>Voir <b>PJ</b></div>"},
            "bodyPreview": "Voir PJ", "hasAttachments": False}

    def test_mail_sans_pieces(self):
        m = a.analyser_mail(self.BASE, MOI)
        self.assertEqual((m["canal_ref"], m["ref_conversation"], m["internet_message_id"]),
                         ("conv1", "conv1", "<abc@x>"))
        self.assertEqual((m["auteur_nom"], m["auteur_mail"], m["de_titulaire"]), ("Anne", "anne@exemple.fr", False))
        self.assertEqual((m["objet"], m["corps_texte"], m["recu_le"]), ("Devis", "Voir PJ", "2026-10-16T08:01:02Z"))
        self.assertEqual((m["a_pieces"], m["pieces"]), (False, []))

    def test_mail_avec_pieces_non_developpees(self):
        m = a.analyser_mail(dict(self.BASE, hasAttachments=True), MOI)
        self.assertEqual((m["a_pieces"], m["pieces"]), (True, []))

    def test_mail_pieces_developpees_sans_inline(self):
        m = a.analyser_mail(dict(self.BASE, hasAttachments=True, attachments=[
            {"id": "p1", "name": "devis.pdf", "contentType": "application/pdf", "size": 1234, "isInline": False},
            {"id": "p2", "name": "logo.png", "contentType": "image/png", "size": 10, "isInline": True}]), MOI)
        self.assertEqual(m["pieces"], [{"id": "p1", "nom": "devis.pdf", "type": "application/pdf", "taille": 1234}])
        self.assertTrue(m["a_pieces"])

    def test_from_vide(self):
        m = a.analyser_mail(dict(self.BASE, **{"from": None}), MOI)
        self.assertEqual((m["auteur_nom"], m["auteur_mail"], m["de_titulaire"]), (None, None, False))

    def test_mail_de_titulaire_par_adresse_upn_ou_mail(self):
        for adr in ("CAMILLE@exemple.fr", "camille.upn@exemple.fr"):
            m = a.analyser_mail(dict(self.BASE, **{"from": {"emailAddress": {"name": "Kervadec", "address": adr}}}), MOI)
            self.assertTrue(m["de_titulaire"], adr)

    def test_corps_absent_utilise_apercu(self):
        raw = {k: v for k, v in self.BASE.items() if k != "body"}
        self.assertEqual(a.analyser_mail(raw, MOI)["corps_texte"], "Voir PJ")

    def test_canal_mail_membres_dedoublonnes(self):
        raw = dict(self.BASE, ccRecipients=[{"emailAddress": {"name": "Anne", "address": "anne@exemple.fr"}},
                                            {"emailAddress": {"name": "Paul", "address": "paul@exemple.fr"}}])
        c = a.canal_mail(raw)
        self.assertEqual((c["ref"], c["type"], c["titre"]), ("conv1", "conversation_mail", "Devis"))
        self.assertEqual([m["mail"] for m in c["membres"]], ["Anne@Exemple.fr", "camille@exemple.fr", "paul@exemple.fr"])


class TestAgenda(unittest.TestCase):
    EV = {"id": "ev1", "iCalUId": "uid1", "subject": "Point", "isCancelled": False, "isAllDay": False,
          "isOnlineMeeting": True, "lastModifiedDateTime": "2026-10-14T12:00:00.5Z",
          "start": {"dateTime": "2026-10-20T08:00:00.0000000", "timeZone": "UTC"},
          "end": {"dateTime": "2026-10-20T09:00:00.0000000", "timeZone": "UTC"},
          "organizer": {"emailAddress": {"name": "Anne", "address": "anne@exemple.fr"}},
          "attendees": [{"emailAddress": {"name": "Paul", "address": "paul@exemple.fr"}, "status": {"response": "accepted"}},
                        {"emailAddress": {"name": "X"}, "status": {}}]}

    def test_evenement(self):
        e = a.analyser_evenement(self.EV)
        self.assertEqual((e["ref_evenement"], e["ical_uid"], e["sujet"]), ("ev1", "uid1", "Point"))
        self.assertEqual((e["debut"], e["fin"]), ("2026-10-20T08:00:00Z", "2026-10-20T09:00:00Z"))
        self.assertEqual((e["organisateur_nom"], e["organisateur_mail"]), ("Anne", "anne@exemple.fr"))
        self.assertEqual((e["en_ligne"], e["annule"], e["toute_journee"]), (True, False, False))
        self.assertEqual(e["modifie_source_le"], "2026-10-14T12:00:00Z")
        self.assertEqual(e["participants"][0], {"nom": "Paul", "mail": "paul@exemple.fr", "reponse": "accepted", "role": "requis"})
        self.assertEqual(e["participants"][1], {"nom": "X", "mail": None, "reponse": None, "role": "requis"})

    def test_evenement_annule(self):
        e = a.analyser_evenement(dict(self.EV, isCancelled=True))
        self.assertTrue(e["annule"])

    def test_signature_stable_et_sensible(self):
        s = a.signature_evenement(self.EV)
        self.assertEqual(s, a.signature_evenement(dict(self.EV)))
        self.assertEqual(len(s), 16)
        self.assertNotEqual(s, a.signature_evenement(dict(self.EV, isCancelled=True)))
        self.assertNotEqual(s, a.signature_evenement(dict(self.EV, subject="Autre")))
        self.assertNotEqual(s, a.signature_evenement(
            dict(self.EV, start={"dateTime": "2026-10-20T09:00:00.0000000", "timeZone": "UTC"})))
        self.assertNotEqual(s, a.signature_evenement(dict(self.EV, lastModifiedDateTime="2026-10-15T12:00:00Z")))

    def test_evenement_tout_jour_paris(self):
        e = a.analyser_evenement(dict(self.EV, isAllDay=True,
                                      start={"dateTime": "2026-10-20T00:00:00.0000000", "timeZone": "Europe/Paris"},
                                      end={"dateTime": "2026-10-21T00:00:00.0000000", "timeZone": "Europe/Paris"}))
        self.assertTrue(e["toute_journee"])
        self.assertEqual((e["debut"], e["fin"]), ("2026-10-19T22:00:00Z", "2026-10-20T22:00:00Z"))

    def test_evenement_sans_sujet_ni_participants(self):
        e = a.analyser_evenement({"id": "e2", "start": self.EV["start"], "end": self.EV["end"]})
        self.assertEqual((e["sujet"], e["participants"], e["organisateur_mail"]), (None, [], None))


class TestCurseurs(unittest.TestCase):
    def test_curseur_chat_apres(self):
        self.assertEqual(a.curseur_chat_apres(["d0", "m0"], "d1", "m1", False), ["d1", "m1"])
        self.assertEqual(a.curseur_chat_apres(["d0", "m0"], "d1", "m1", True), ["d0", "m0"])   # échec : n'avance pas
        self.assertIsNone(a.curseur_chat_apres(None, "d1", "m1", True))                         # chat jamais vu

    def test_chat_a_bouge(self):
        self.assertTrue(a.chat_a_bouge("2026-10-16T09:59:04.5Z", None))
        self.assertTrue(a.chat_a_bouge("2026-10-16T09:59:04.5Z", ["2026-10-16T09:59:04Z", "m"]))
        self.assertFalse(a.chat_a_bouge("2026-10-16T09:59:04.5Z", ["2026-10-16T09:59:04.5Z", "m"]))
        self.assertFalse(a.chat_a_bouge("2026-10-16T09:00:00Z", ["2026-10-16T09:59:04Z", "m"]))

    def test_fusion_mails_vus(self):
        self.assertEqual(a.fusion_mails_vus(["c", "b"], ["b", "a"]), ["c", "b", "a"])
        self.assertEqual(a.fusion_mails_vus(["c"], None, maxi=1), ["c"])

    def test_identite_moi(self):
        m = a.identite_moi({"id": "i", "displayName": "L", "mail": "A@x.fr", "userPrincipalName": "u@x.fr"})
        self.assertEqual((m["mail"], m["adresses"], m["compte_id"]), ("a@x.fr", ["a@x.fr", "u@x.fr"], "i"))


if __name__ == "__main__":
    unittest.main()
