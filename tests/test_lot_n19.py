"""Lot N19 : mails écrits par l'outil. Tests PURS : ni base, ni réseau (le Graph du connecteur est un faux en mémoire)."""
import base64
import os
import re
import unittest

from assistant.connecteurs import base
from assistant.connecteurs.m365 import analyse, connecteur, graph
from assistant.noyau import mail as mp, regles

MOI = ["camille@exemple.net"]


class TestMarkdown(unittest.TestCase):
    def test_paragraphes_listes_gras_italique_lien(self):
        h = analyse.markdown_vers_html("Bonjour **Paul**,\nsuite *ici*\n\n- un\n- deux\n\n[site](https://x.fr/a?b=1&c=2)")
        self.assertIn("<p>Bonjour <strong>Paul</strong>,<br>suite <em>ici</em></p>", h)
        self.assertIn("<ul><li>un</li><li>deux</li></ul>", h)
        self.assertIn('<a href="https://x.fr/a?b=1&amp;c=2">site</a>', h)

    def test_html_injecte_neutralise(self):
        h = analyse.markdown_vers_html('<script>alert(1)</script> <img src=x onerror=y> "q"')
        self.assertNotIn("<script", h)
        self.assertNotIn("<img", h)
        self.assertIn("&lt;script&gt;", h)

    def test_urls_dangereuses_refusees(self):
        for url in ("javascript:alert(1)", "JaVaScRiPt:x", "data:text/html;base64,AAAA", "vbscript:x", "file:///etc/passwd"):
            h = analyse.markdown_vers_html("[clic](%s)" % url)
            self.assertNotIn("<a ", h, url)

    def test_liens_autorises(self):
        for url in ("http://a.fr", "https://a.fr/x", "mailto:a@b.fr"):
            self.assertIn('<a href="%s">' % url, analyse.markdown_vers_html("[t](%s)" % url))

    def test_guillemet_dans_url_ne_sort_pas_de_l_attribut(self):
        h = analyse.markdown_vers_html('[t](https://a.fr/"onmouseover="x)')
        self.assertNotIn('"onmouseover="', h)

    def test_marque_en_tete(self):
        self.assertTrue(analyse.markdown_vers_html("Texte", "🤖 Assistant").startswith("<p><strong>🤖 Assistant</strong></p>"))

    def test_asterisque_isole_et_multiplication(self):
        self.assertNotIn("<em>", analyse.markdown_vers_html("2 * 3 * 4"))

    def test_octet_nul_ignore(self):
        self.assertNotIn("\x00", analyse.markdown_vers_html("a\x00b [x](https://a.fr)"))


class TestDestinataires(unittest.TestCase):
    def calc(self, op, to=(), cc=(), original=None):
        return mp.calculer_destinataires(op, original, list(to), list(cc), MOI)

    def test_reponse_par_defaut_a_l_expediteur_seul(self):
        c = self.calc("repondre", original={"auteur_mail": "Dominique@Exemple.net", "de_titulaire": False}, cc=["s@exemple.net"])
        self.assertEqual((c["to"], c["cc"], c["bcc"], c["erreurs"]), (["dominique@exemple.net"], ["s@exemple.net"], [], []))

    def test_reponse_a_un_mail_de_titulaire_exige_to(self):
        c = self.calc("repondre", original={"auteur_mail": "camille@exemple.net", "de_titulaire": True})
        self.assertTrue(c["erreurs"])

    def test_transfert_et_creation_exigent_to(self):
        self.assertTrue(self.calc("transferer", original={"auteur_mail": "a@b.fr"})["erreurs"])
        self.assertTrue(self.calc("creer")["erreurs"])

    def test_aucun_destinataire_d_origine_repris(self):
        c = self.calc("transferer", to=["f@exemple.net"], original={"auteur_mail": "contact@fournisseur.example",
                                                                  "destinataires": [{"mail": "camille@exemple.net"}]})
        self.assertEqual(c["to"] + c["cc"] + c["bcc"], ["f@exemple.net"])

    def test_titulaire_jamais_en_copie_et_pas_de_doublon(self):
        c = self.calc("creer", to=["a@exemple.net"], cc=["CAMILLE@exemple.net", "a@exemple.net", "b@exemple.net", "b@exemple.net"])
        self.assertEqual(c["cc"], ["b@exemple.net"])
        self.assertEqual(len(c["retires"]), 2)

    def test_adresse_illisible(self):
        self.assertTrue(self.calc("creer", to=["pas une adresse"])["erreurs"])

    def test_alertes_domaine(self):
        a = mp.alertes_domaine({"to": ["a@exemple.net"], "cc": ["x@fournisseur.example"], "bcc": []}, "exemple.net")
        self.assertEqual(a, [{"adresse": "x@fournisseur.example", "role": "cc"}])
        self.assertEqual(len(mp.alertes_domaine({"to": ["a@exemple.net"], "cc": []}, None)), 1)

    def test_liste_noire(self):
        d = {"to": ["a@fournisseur.example", "b@eu.fournisseur.example", "c@autre.fr", "ok@exemple.net"], "cc": ["interdit@exemple.fr"]}
        t = mp.liste_noire(d, mp.lire_liste_noire("@fournisseur.example, interdit@exemple.fr"))
        self.assertEqual({x["adresse"] for x in t}, {"a@fournisseur.example", "b@eu.fournisseur.example", "interdit@exemple.fr"})
        self.assertEqual(mp.liste_noire(d, []), [])
        self.assertEqual(mp.refus_liste_noire(t)[0]["code"], "destinataire_interdit")
        self.assertEqual(mp.liste_noire({"to": ["x@notfournisseur.example"]}, ["fournisseur.example"]), [])


class TestComparaison(unittest.TestCase):
    def test_identiques_casse_et_doublons_ignores(self):
        self.assertTrue(mp.comparer_destinataires({"to": ["a@x.fr"], "cc": ["b@x.fr"], "bcc": []},
                                                  {"to": ["A@X.FR", "a@x.fr"], "cc": ["B@x.fr"], "bcc": []})["ok"])

    def test_en_trop_en_moins_bcc(self):
        att = {"to": ["a@x.fr"], "cc": [], "bcc": []}
        en_trop = mp.comparer_destinataires(att, {"to": ["a@x.fr", "scw@y.com"], "cc": [], "bcc": []})
        self.assertEqual(en_trop["ecarts"]["to"]["en_trop"], ["scw@y.com"])
        manque = mp.comparer_destinataires(att, {"to": [], "cc": [], "bcc": []})
        self.assertEqual(manque["ecarts"]["to"]["manquants"], ["a@x.fr"])
        cachee = mp.comparer_destinataires(att, {"to": ["a@x.fr"], "cc": [], "bcc": ["scw@y.com"]})
        self.assertEqual(cachee["ecarts"], {"bcc": {"en_trop": ["scw@y.com"], "manquants": []}})
        role = mp.comparer_destinataires(att, {"to": [], "cc": ["a@x.fr"], "bcc": []})
        self.assertFalse(role["ok"])

    def test_libelle_montre_les_deux_listes(self):
        t = mp.libelle_ecart({"to": ["a@x.fr"], "cc": [], "bcc": []}, {"to": ["a@x.fr", "z@y.fr"], "cc": [], "bcc": []})
        self.assertIn("déclarés", t)
        self.assertIn("z@y.fr", t)


class TestCorps(unittest.TestCase):
    def test_forward_fixe_to_cc_et_bcc_vide(self):
        c = analyse.corps_forward(["a@x.fr"], [], "<p>t</p>", "Objet")
        m = c["message"]
        self.assertEqual(m["toRecipients"], [{"emailAddress": {"address": "a@x.fr"}}])
        self.assertEqual((m["ccRecipients"], m["bccRecipients"], m["subject"]), ([], [], "Objet"))
        self.assertEqual(c["comment"], "<p>t</p>")

    def test_reply_idem_et_sans_objet(self):
        c = analyse.corps_reply(["a@x.fr"], ["c@x.fr"], "<p>t</p>")
        self.assertNotIn("subject", c["message"])
        self.assertEqual(c["message"]["bccRecipients"], [])
        self.assertEqual(len(c["message"]["ccRecipients"]), 1)

    def test_brouillon_html(self):
        c = analyse.corps_brouillon(["a@x.fr"], [], "S", "<p>x</p>")
        self.assertEqual((c["subject"], c["body"]["contentType"], c["bccRecipients"]), ("S", "HTML", []))

    def test_piece_base64(self):
        c = analyse.corps_piece("n.txt", b"bonjour", "text/plain")
        self.assertEqual(c["@odata.type"], "#microsoft.graph.fileAttachment")
        self.assertEqual(base64.b64decode(c["contentBytes"]), b"bonjour")

    def test_lecture_brouillon(self):
        d = analyse.destinataires_brouillon({"toRecipients": [{"emailAddress": {"address": "A@x.fr"}}], "ccRecipients": None})
        self.assertEqual(d, {"to": ["a@x.fr"], "cc": [], "bcc": []})
        self.assertEqual(analyse.pieces_brouillon([{"name": "a", "size": 1, "isInline": True}, {"name": "b", "size": 2}]),
                         [{"nom": "b", "taille": 2}])


class TestPieces(unittest.TestCase):
    HOME = "/home/u"

    def info(self, **kw):
        base_ = {"chemin": "/tmp/a.pdf", "reel": "/tmp/a.pdf", "nom": "a.pdf", "taille": 100, "existe": True,
                 "est_fichier": True, "est_lien": False}
        base_.update(kw)
        return base_

    def codes(self, **kw):
        return [r["code"] for r in mp.controler_piece(self.info(**kw), self.HOME, mp.EXTENSIONS_INTERDITES_DEFAUT)]

    def test_piece_normale(self):
        self.assertEqual(self.codes(), [])

    def test_refus(self):
        self.assertEqual(self.codes(existe=False), ["piece_interdite"])
        self.assertTrue(self.codes(est_lien=True))
        self.assertTrue(self.codes(est_fichier=False))
        self.assertTrue(self.codes(taille=mp.PIECE_MAX + 1))
        self.assertTrue(self.codes(taille=0))
        self.assertTrue(self.codes(nom="outil.EXE"))

    @unittest.skipIf(os.name == "nt", "POSIX forbidden paths (Windows paths tested in test_plateforme)")
    def test_dossiers_interdits(self):
        for ch in ("/home/u/.config/m365/token.json", "/home/u/.ssh/x.txt", "/home/u/.local/state/m365-watch/a.txt",
                   "/home/u/.local/state/assistant/sauvegardes/a.db", "/home/u/.local/state/m365/ecritures.log"):
            self.assertTrue(self.codes(chemin=ch, reel=ch), ch)
        self.assertEqual(self.codes(chemin="/home/u/Documents/a.pdf", reel="/home/u/Documents/a.pdf"), [])
        self.assertEqual(self.codes(chemin="/home/u/.configure/a.pdf", reel="/home/u/.configure/a.pdf"), [])

    def test_reel_sous_dossier_interdit_meme_si_chemin_innocent(self):
        self.assertTrue(self.codes(chemin="/tmp/ok.txt", reel="/home/u/.ssh/id"))

    def test_noms_evoquant_un_secret(self):
        for n in ("token.txt", "my_token.json", ".env", "prod.env.bak" if False else ".env.local", "id_rsa", "server.key",
                  "cert.pem", "credentials.csv", "Credentials.json"):
            self.assertTrue(mp.nom_suspect(n), n)
        for n in ("compte-rendu.pdf", "environnement.pdf", "monkey.txt"):
            self.assertFalse(mp.nom_suspect(n), n)

    def test_extensions_configurables(self):
        self.assertIn("exe", mp.lire_extensions(""))
        self.assertEqual(mp.lire_extensions(".zip, *.js"), ["zip", "js"])

    def test_total(self):
        self.assertEqual(mp.controler_total_pieces([1, 2]), [])
        self.assertTrue(mp.controler_total_pieces([mp.PIECES_TOTAL_MAX, 1]))

    def test_corps_fileattachment_sans_contenu_dans_le_refus(self):
        self.assertNotIn("contentBytes", str(self.codes()))

    def test_comparaison_fichiers_et_contenu_modifie(self):
        a = [{"nom": "a.txt", "taille": 3, "sha256": "aa"}]
        self.assertEqual(mp.comparer_pieces_fichiers(a, [dict(a[0])]), [])
        self.assertTrue(mp.comparer_pieces_fichiers(a, [{"nom": "a.txt", "taille": 3, "sha256": "bb"}]))
        self.assertTrue(mp.comparer_pieces_fichiers(a, []))
        self.assertTrue(mp.comparer_pieces_fichiers(a, a + [{"nom": "b", "taille": 1, "sha256": "c"}]))

    def test_comparaison_brouillon(self):
        att = [{"nom": "a.pdf", "taille": 1000}, {"nom": "b.txt", "taille": 10}]
        self.assertTrue(mp.comparer_pieces(att, [{"nom": "b.txt", "taille": 10}, {"nom": "a.pdf", "taille": 1100}])["ok"])
        self.assertFalse(mp.comparer_pieces(att, [{"nom": "a.pdf", "taille": 1000}])["ok"])
        self.assertFalse(mp.comparer_pieces(att, att + [{"nom": "intrus.pdf", "taille": 5}])["ok"])
        self.assertFalse(mp.comparer_pieces(att, [{"nom": "a.pdf", "taille": 90000}, {"nom": "b.txt", "taille": 10}])["ok"])
        self.assertFalse(mp.comparer_pieces([att[0]], [att[0], att[0]])["ok"])


class TestLiaison(unittest.TestCase):
    def ligne(self, **kw):
        d = {"to": ["a@x.fr"], "cc": ["b@x.fr"], "bcc": []}
        pieces = [{"nom": "a.txt", "taille": 3, "sha256": "aa"}]
        l = {"mail_operation": "repondre", "destinataires_mail": d, "objet_confirme": "Obj", "pieces_jointes": pieces,
             "mail_sha256": mp.hash_mail("Obj", d, pieces)}
        l.update(kw)
        return l

    def codes(self, ligne, op="repondre", objet="Obj", dest=None, pieces=None):
        dest = dest or {"to": ["a@x.fr"], "cc": ["b@x.fr"], "bcc": []}
        pieces = pieces if pieces is not None else [{"nom": "a.txt", "taille": 3, "sha256": "aa"}]
        return [r["code"] for r in mp.verifier_liaison(ligne, op, objet, dest, pieces)]

    def test_identique(self):
        self.assertEqual(self.codes(self.ligne()), [])

    def test_ecarts(self):
        self.assertEqual(self.codes(self.ligne(), objet="Autre"), ["preflight_objet_different"])
        self.assertEqual(self.codes(self.ligne(), dest={"to": ["a@x.fr"], "cc": [], "bcc": []}), ["preflight_destinataires_differents"])
        self.assertEqual(self.codes(self.ligne(), dest={"to": ["a@x.fr"], "cc": ["b@x.fr"], "bcc": ["c@x.fr"]}),
                         ["preflight_destinataires_differents"])
        self.assertEqual(self.codes(self.ligne(), pieces=[]), ["preflight_pieces_differentes"])
        self.assertEqual(self.codes(self.ligne(), op="transferer"), ["preflight_action_differente"])

    def test_pas_un_preflight_de_mail(self):
        self.assertEqual(self.codes({"mail_operation": None}), ["preflight_pas_mail"])

    def test_hash_depend_de_tout(self):
        d = {"to": ["a@x.fr"], "cc": [], "bcc": []}
        p = [{"nom": "a", "taille": 1, "sha256": "x"}]
        h = mp.hash_mail("O", d, p)
        self.assertNotEqual(h, mp.hash_mail("O2", d, p))
        self.assertNotEqual(h, mp.hash_mail("O", dict(d, cc=["z@x.fr"]), p))
        self.assertNotEqual(h, mp.hash_mail("O", d, [dict(p[0], sha256="y")]))
        self.assertEqual(h, mp.hash_mail("O", {"to": ["a@x.fr"], "cc": [], "bcc": []}, list(p)))


class TestControlerMail(unittest.TestCase):
    PAROLE = {"statut_verif": "verifiee"}

    def codes(self, **kw):
        d = {"operation": "creer", "mode": {"envoi": "proposition"}, "auto_suspendu": False, "proposition": None, "parole": None,
             "destinataires": {"to": ["a@x.fr"], "cc": [], "bcc": []}, "liste_noire": [], "pieces_non_lues": 0}
        d.update(kw)
        return [r["code"] for r in mp.controler_mail(d)]

    def test_sans_autorisation(self):
        self.assertEqual(self.codes(), ["proposition_absente"])

    def test_parole_verifiee_suffit_pour_n_importe_quel_destinataire(self):
        self.assertEqual(self.codes(parole=self.PAROLE, destinataires={"to": ["externe@autre.com"], "cc": [], "bcc": []}), [])

    def test_parole_non_verifiee(self):
        self.assertEqual(self.codes(parole={"statut_verif": "introuvable"}), ["parole_non_verifiee"])

    def test_proposition_decidee_et_verifiee(self):
        self.assertEqual(self.codes(proposition={"etat": "decidee", "reponse": "valide_tel_quel"}, parole=self.PAROLE), [])

    def test_proposition_refusee_ou_ouverte_ou_envoyee(self):
        self.assertIn("proposition_non_validee", self.codes(proposition={"etat": "decidee", "reponse": "refuse"}, parole=self.PAROLE))
        self.assertIn("proposition_non_validee", self.codes(proposition={"etat": "ouverte"}, parole=self.PAROLE))
        self.assertIn("proposition_non_validee", self.codes(proposition={"etat": "envoyee"}, parole=self.PAROLE))

    def test_mode_jamais_de_la_matrice(self):
        self.assertIn("mode_jamais", self.codes(mode={"envoi": "jamais", "regle_mode_id": 9}, parole=self.PAROLE))

    def test_jamais_d_envoi_automatique(self):
        c = self.codes(mode={"envoi": "auto"}, auto_suspendu=True)
        self.assertIn("mail_auto_interdit", c)
        self.assertIn("auto_suspendu", c)
        # validé par Camille : part (voie validation), l'interrupteur ne bloque que l'auto
        self.assertEqual(self.codes(mode={"envoi": "auto"}, auto_suspendu=True, parole=self.PAROLE), [])

    def test_liste_noire_copie_cachee_et_sans_destinataire(self):
        self.assertIn("copie_cachee", self.codes(parole=self.PAROLE, destinataires={"to": ["a@x.fr"], "cc": [], "bcc": ["b@x.fr"]}))
        self.assertIn("destinataire_absent", self.codes(parole=self.PAROLE, destinataires={"to": [], "cc": [], "bcc": []}))

    def test_pieces_non_lues_seulement_au_transfert(self):
        self.assertIn("pieces_non_lues", self.codes(operation="transferer", parole=self.PAROLE, pieces_non_lues=2))
        self.assertNotIn("pieces_non_lues", self.codes(operation="repondre", parole=self.PAROLE, pieces_non_lues=2))

    def test_parole_seule_une_fois_et_au_fil_de_titulaire(self):
        self.assertEqual(mp.refus_parole_mail({"canal_fil": 10}, 10, False), [])
        self.assertEqual(mp.refus_parole_mail({"canal_fil": 12}, 10, False)[0]["code"], "parole_hors_fil")
        self.assertEqual(mp.refus_parole_mail({"canal_fil": 10}, 10, True)[0]["code"], "parole_deja_utilisee")
        self.assertEqual(mp.refus_parole_mail({"canal_fil": 0, "source": "notes"}, 10, False), [])

    def test_defaut_mail_jamais_ecarte_de_la_matrice(self):
        defaut = {"id": 2, "canal_type": "conversation_mail", "envoi": "jamais", "defaut_systeme": 1}
        precise = {"id": 7, "canal_type": "conversation_mail", "envoi": "jamais", "defaut_systeme": 0, "personne_id": 5}
        sujet = {"id": 8, "sujet_id": 3, "envoi": "jamais", "defaut_systeme": 1}
        self.assertEqual([r["id"] for r in regles.sans_defaut_mail([defaut, precise, sujet])], [7, 8])

    def test_objet(self):
        self.assertEqual(mp.objet_final("repondre", "Corrigé", "Objet d'origine"), "Corrigé")
        self.assertEqual(mp.objet_final("repondre", None, "Sujet"), "Re: Sujet")
        self.assertEqual(mp.objet_final("repondre", None, "RE: Sujet"), "RE: Sujet")
        self.assertEqual(mp.objet_final("transferer", None, "Relance"), "TR: Relance")
        self.assertEqual(mp.objet_final("creer", None, None), "")

    def test_cle_reservation(self):
        d = {"to": ["a@x.fr"], "cc": []}
        self.assertEqual(mp.cle_reservation("repondre", 5, d), mp.cle_reservation("repondre", 5, {"to": ["a@x.fr"], "cc": []}))
        self.assertNotEqual(mp.cle_reservation("repondre", 5, d), mp.cle_reservation("transferer", 5, d))
        self.assertNotEqual(mp.cle_reservation("repondre", 5, d), mp.cle_reservation("repondre", 5, {"to": ["a@x.fr"], "cc": ["z@x.fr"]}))
        self.assertNotEqual(mp.cle_reservation("creer", None, d, "O", "t1"), mp.cle_reservation("creer", None, d, "O", "t2"))


# ----------------------------------------------------------------------------- connecteur avec un faux Graph en mémoire

class FauxGraph:
    def __init__(self, **kw):
        self.appels, self.brouillons, self.supprimes, self.envoyes = [], {}, [], []
        self.bcc_cache = kw.get("bcc_cache")
        self.to_ajoute = kw.get("to_ajoute")
        self.echec_send = kw.get("echec_send")        # "timeout" | 400
        self.echec_creation = kw.get("echec_creation")
        self.relecture_cassee = kw.get("relecture_cassee")
        self.pieces_extra = kw.get("pieces_extra", [])
        self.pieces_origine = kw.get("pieces_origine", [])
        self.n = 0

    def __call__(self, methode, chemin, corps=None, en_tetes=None, dormir=None, ouvrir=None):
        self.appels.append((methode, chemin))
        if methode == "POST" and re.search(r"/(createForward|createReply)$|^/me/messages$", chemin):
            if self.echec_creation:
                return self.echec_creation, {"error": {"code": "x", "message": "m"}}
            self.n += 1
            m = corps.get("message", corps)
            b = {"to": [x["emailAddress"]["address"] for x in m["toRecipients"]],
                 "cc": [x["emailAddress"]["address"] for x in m["ccRecipients"]],
                 "bcc": [x["emailAddress"]["address"] for x in m["bccRecipients"]],
                 "att": list(self.pieces_origine) + list(self.pieces_extra)}
            if self.to_ajoute:
                b["to"].append(self.to_ajoute)
            if self.bcc_cache:
                b["bcc"].append(self.bcc_cache)
            self.brouillons["D%d" % self.n] = b
            return 201, {"id": "D%d" % self.n}
        m = re.match(r"/me/messages/(D\d+)/attachments$", chemin)
        if methode == "POST" and m:
            self.brouillons[m.group(1)]["att"].append((corps["name"], len(base64.b64decode(corps["contentBytes"]))))
            return 201, {}
        m = re.match(r"/me/messages/(D\d+)/attachments\?", chemin)
        if methode == "GET" and m:
            return (500, {}) if self.relecture_cassee else (200, {"value": [{"name": n, "size": t} for n, t in self.brouillons[m.group(1)]["att"]]})
        m = re.match(r"/me/messages/(D\d+)\?", chemin)
        if methode == "GET" and m:
            if self.relecture_cassee:
                return 500, {}
            b = self.brouillons[m.group(1)]
            f = lambda l: [{"emailAddress": {"address": a}} for a in l]
            return 200, {"toRecipients": f(b["to"]), "ccRecipients": f(b["cc"]), "bccRecipients": f(b["bcc"]), "subject": "S"}
        m = re.match(r"/me/messages/(D\d+)/send$", chemin)
        if methode == "POST" and m:
            if self.echec_send == "timeout":
                raise graph.ErreurEnvoiIncertain("délai")
            if self.echec_send:
                return self.echec_send, {"error": {"code": "x", "message": "m"}}
            self.envoyes.append(m.group(1))
            return 202, {}
        m = re.match(r"/me/messages/(D\d+)$", chemin)
        if methode == "DELETE" and m:
            self.supprimes.append(m.group(1))
            self.brouillons.pop(m.group(1), None)
            return 204, {}
        return 404, {"error": {"code": "inconnu", "message": chemin}}


def autorisation(operation):
    return base.creer_autorisation(1, "mail", "mail:%s" % operation)


class TestConnecteurMail(unittest.TestCase):
    def setUp(self):
        self._appeler = graph.appeler

    def tearDown(self):
        graph.appeler = self._appeler

    def faux(self, **kw):
        g = FauxGraph(**kw)
        graph.appeler = g
        return g

    def transfert(self, **kw):
        return connecteur.transferer_mail("MSG", ["a@x.fr"], ["b@x.fr"], "<p>t</p>", "Objet", autorisation=autorisation("transferer"), **kw)

    def test_autorisation_exigee_et_du_bon_type(self):
        self.faux()
        with self.assertRaises(base.ErreurAutorisation):
            connecteur.creer_mail(["a@x.fr"], [], "S", "<p>x</p>")
        with self.assertRaises(base.ErreurAutorisation):
            connecteur.creer_mail(["a@x.fr"], [], "S", "<p>x</p>", autorisation=autorisation("transferer"))

    def test_transfert_relu_puis_envoye(self):
        g = self.faux()
        r = self.transfert()
        self.assertEqual(r["http"], 202)
        self.assertEqual(g.envoyes, ["D1"])
        appels = [a for a in g.appels if a[0] != "GET"]
        self.assertTrue(appels[0][1].endswith("/createForward"))
        self.assertFalse(any("ReplyAll" in a[1] for a in g.appels))
        ordre = [(m, c.split("?")[0].rsplit("/", 1)[-1]) for m, c in g.appels]
        self.assertLess(ordre.index(("GET", "D1")), ordre.index(("POST", "send")))     # relu AVANT l'envoi

    def test_bcc_cache_ajoute_par_le_serveur_aucun_envoi(self):
        g = self.faux(bcc_cache="fac@fournisseur.example")
        with self.assertRaises(base.ErreurDestinatairesEcart) as c:
            self.transfert()
        self.assertEqual(g.envoyes, [])
        self.assertEqual(g.supprimes, ["D1"])
        self.assertTrue(c.exception.brouillon_supprime)
        self.assertIn("bcc", c.exception.ecarts)

    def test_destinataire_d_origine_repris_aucun_envoi(self):
        g = self.faux(to_ajoute="contact@fournisseur.example")
        with self.assertRaises(base.ErreurDestinatairesEcart):
            connecteur.repondre_mail("MSG", ["a@x.fr"], [], "<p>t</p>", autorisation=autorisation("repondre"))
        self.assertEqual((g.envoyes, g.supprimes), ([], ["D1"]))

    def test_relecture_impossible_fail_closed(self):
        g = self.faux(relecture_cassee=True)
        with self.assertRaises(base.ErreurBrouillon):
            connecteur.creer_mail(["a@x.fr"], [], "S", "<p>x</p>", autorisation=autorisation("creer"))
        self.assertEqual((g.envoyes, g.supprimes), ([], ["D1"]))

    def test_pieces_en_trop_ou_en_moins(self):
        g = self.faux(pieces_extra=[("intrus.pdf", 5)])
        with self.assertRaises(base.ErreurPiecesEcart):
            connecteur.creer_mail(["a@x.fr"], [], "S", "<p>x</p>", autorisation=autorisation("creer"))
        self.assertEqual((g.envoyes, g.supprimes), ([], ["D1"]))
        g = self.faux(pieces_origine=[("rel.pdf", 100)])
        with self.assertRaises(base.ErreurPiecesEcart):         # pièce d'origine non annoncée
            self.transfert()
        self.assertEqual(g.envoyes, [])
        g = self.faux(pieces_origine=[("rel.pdf", 100)])
        self.assertEqual(self.transfert(pieces_origine=[{"nom": "rel.pdf", "taille": 100}])["http"], 202)

    def test_pieces_locales_jointes_avant_la_relecture(self):
        g = self.faux()
        connecteur.creer_mail(["a@x.fr"], [], "S", "<p>x</p>", autorisation=autorisation("creer"),
                              pieces=[{"nom": "n.txt", "mime": "text/plain", "contenu": b"abc"}])
        ordre = [(m, c.split("?")[0].rsplit("/", 1)[-1]) for m, c in g.appels]
        self.assertLess(ordre.index(("POST", "attachments")), ordre.index(("GET", "D1")))
        self.assertEqual(g.envoyes, ["D1"])

    def test_piece_trop_grosse_refusee_avant_tout_appel(self):
        g = self.faux()
        with self.assertRaises(base.ErreurConnecteur):
            connecteur.creer_mail(["a@x.fr"], [], "S", "<p>x</p>", autorisation=autorisation("creer"),
                                  pieces=[{"nom": "g", "mime": "x/y", "contenu": b"0" * (mp.PIECE_MAX + 1)}])
        self.assertEqual(g.appels, [])

    def test_liste_noire_dans_le_connecteur(self):
        g = self.faux()
        with self.assertRaises(base.ErreurConnecteur):
            connecteur.creer_mail(["a@fournisseur.example"], [], "S", "<p>x</p>", autorisation=autorisation("creer"), interdits=["fournisseur.example"])
        self.assertEqual(g.appels, [])

    def test_envoi_incertain_ne_supprime_pas_le_brouillon(self):
        g = self.faux(echec_send="timeout")
        with self.assertRaises(graph.ErreurEnvoiIncertain):
            self.transfert()
        self.assertEqual(g.supprimes, [])
        self.assertFalse(self_est_certain(graph.ErreurEnvoiIncertain("x")))

    def test_refus_4xx_sur_send_est_certain_et_supprime(self):
        g = self.faux(echec_send=400)
        with self.assertRaises(base.ErreurBrouillon) as c:
            self.transfert()
        self.assertEqual(g.supprimes, ["D1"])
        self.assertTrue(self_est_certain(c.exception))

    def test_creation_refusee_est_certaine(self):
        g = self.faux(echec_creation=400)
        with self.assertRaises(base.ErreurBrouillon) as c:
            self.transfert()
        self.assertTrue(self_est_certain(c.exception))
        g = self.faux(echec_creation=503)         # 5xx sur la création : jamais envoyé, donc certain aussi
        with self.assertRaises(base.ErreurBrouillon) as c:
            self.transfert()
        self.assertTrue(self_est_certain(c.exception))

    def test_aucun_post_rejoue(self):
        g = self.faux(echec_send="timeout")
        with self.assertRaises(graph.ErreurEnvoiIncertain):
            self.transfert()
        self.assertEqual(sum(1 for a in g.appels if a[0] == "POST" and a[1].endswith("/send")), 1)


def self_est_certain(exc):
    from assistant import services_envoi as se
    return se.echec_certain(exc)


if __name__ == "__main__":
    unittest.main()
