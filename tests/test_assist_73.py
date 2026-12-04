"""connecteur Gmail. Aucun réseau (l'API est un double en mémoire, `urlopen` est interdit) ; le parcours
passe par la CLI sur une base SQLite temporaire, avec une parole déjà vérifiée (aucun appel à Bridge)."""
import base64
import contextlib
import email
import io
import json
import os
import pathlib
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.parse
from email import policy
from unittest import mock

from assistant import cli, collecte, config
from assistant.connecteurs import base, registre
from assistant.connecteurs.gmail import analyse, api, auth, connecteur, connexion
from assistant.noyau import depot
from assistant.noyau.preflight import comparer_journal_envois

RACINE = pathlib.Path(__file__).resolve().parents[1]
MOI = "camille.essai@gmail.com"
PAUL = "paul@exemple.test"
COMMANDES = cli.charger_commandes()
PARSEUR = cli.construire_parseur(COMMANDES)       # construit une fois : 140 commandes à chaque appel coûtent cher
_modele = []


def base_neuve(chemin):
    """Une base à jour, migrée une seule fois puis copiée (quelques dizaines de ms au lieu d'une seconde)."""
    if not _modele:
        with tempfile.TemporaryDirectory() as d:
            depot.ouvrir(os.path.join(d, "m.db")).close()
            _modele.append(pathlib.Path(d, "m.db").read_bytes())
    pathlib.Path(chemin).write_bytes(_modele[0])


def b64(octets):
    return base64.urlsafe_b64encode(octets).decode()


def partie(type_, texte=None, nom=None, piece_id="0", attachment=None, taille=None, **entetes):
    corps = {"size": taille if taille is not None else len(texte or b"")}
    if attachment:
        corps["attachmentId"] = attachment
    else:
        corps["data"] = b64(texte or b"")
    return {"partId": piece_id, "mimeType": type_, "filename": nom or "", "body": corps,
            "headers": [{"name": k.replace("_", "-"), "value": v} for k, v in entetes.items()]}


def message(mid, objet="Devis", de="Paul Essai <%s>" % PAUL, a=MOI, texte="Bonjour Camille", fil="t1",
            libelles=("INBOX",), quand=1_795_000_000_000, pieces=()):
    h = {"From": de, "To": a, "Subject": objet, "Message-ID": "<%s@exemple.test>" % mid}
    feuilles = [partie("text/plain", texte.encode(), piece_id="0", Content_Type='text/plain; charset="utf-8"')]
    feuilles += list(pieces)
    return {"id": mid, "threadId": fil, "labelIds": list(libelles), "internalDate": str(quand),
            "payload": {"mimeType": "multipart/mixed", "parts": feuilles,
                        "headers": [{"name": k, "value": v} for k, v in h.items()]}}


class FauxGmail:
    """Double de l'API REST : `api._ouvrir`. Garde la liste des appels et les brouillons."""

    def __init__(self):
        self.messages, self.pieces, self.brouillons, self.appels = {}, {}, {}, []
        self.envoyes, self.ajouter_bcc, self.statut_envoi = [], None, 200

    def ajouter(self, m):
        self.messages[m["id"]] = m

    def ecritures(self):
        return [(m, c) for m, c in self.appels if m != "GET"]

    def __call__(self, methode, url, entetes, corps):
        u = urllib.parse.urlsplit(url)
        chemin = u.path.split("/users/me", 1)[1]
        q = dict(urllib.parse.parse_qsl(u.query))
        self.appels.append((methode, chemin))
        statut, r = self._repondre(methode, chemin.strip("/").split("/"), q, json.loads(corps) if corps else None)
        return statut, {}, json.dumps(r).encode()

    def _repondre(self, methode, morceaux, q, corps):
        if morceaux == ["profile"]:
            return 200, {"emailAddress": MOI}
        if morceaux == ["messages"]:
            tous = sorted(self.messages.values(), key=lambda m: -int(m["internalDate"]))
            if q.get("q", "").startswith("rfc822msgid:"):
                tous = [m for m in tous if q["q"].split(":", 1)[1] == "%s@exemple.test" % m["id"]]
            debut, n = int(q.get("pageToken", 0)), int(q.get("maxResults", 100))
            r = {"messages": [{"id": m["id"]} for m in tous[debut:debut + n]]}
            if debut + n < len(tous):
                r["nextPageToken"] = str(debut + n)
            return 200, r
        if morceaux[0] == "messages" and len(morceaux) == 2:
            m = self.messages.get(morceaux[1])
            return (200, m) if m else (404, {"error": {"message": "Not Found"}})
        if morceaux[0] == "messages" and morceaux[2] == "attachments":
            return 200, {"data": b64(self.pieces[morceaux[3]])}
        if morceaux[0] == "threads":
            return 200, {"messages": [m for m in self.messages.values() if m["threadId"] == morceaux[1]]}
        if morceaux == ["drafts"] and methode == "POST":
            did = "d%d" % (len(self.brouillons) + 1)
            self.brouillons[did] = {"octets": analyse.b64_octets(corps["message"]["raw"]),
                                    "fil": corps["message"].get("threadId"), "supprime": False}
            return 200, {"id": did}
        if morceaux == ["drafts", "send"]:
            if self.statut_envoi != 200:
                return self.statut_envoi, {"error": {"message": "panne"}}
            self.envoyes.append(corps["id"])
            return 200, {"id": "envoye-%d" % len(self.envoyes), "threadId": "t1"}
        if morceaux[0] == "drafts" and methode == "DELETE":
            self.brouillons[morceaux[1]]["supprime"] = True
            return 204, {}
        if morceaux[0] == "drafts":
            octets = self.brouillons[morceaux[1]]["octets"]
            if self.ajouter_bcc:
                octets = b"Bcc: " + self.ajouter_bcc.encode() + b"\r\n" + octets
            return 200, {"id": morceaux[1], "message": {"raw": b64(octets)}}
        return 404, {"error": {"message": "inconnu"}}

    def brouillon(self, did):
        return email.message_from_bytes(self.brouillons[did]["octets"], policy=policy.default)


class Banc(unittest.TestCase):
    """Dossier temporaire (configuration, jeton factice), double de l'API, aucun réseau."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.gmail = FauxGmail()
        interdit = mock.Mock(side_effect=AssertionError("aucun réseau dans les tests"))
        for correctif in (mock.patch.object(auth, "DOSSIER", str(self.tmp)),
                          mock.patch.object(api, "_ouvrir", self.gmail),
                          mock.patch("urllib.request.urlopen", interdit),
                          mock.patch.dict(connecteur._cache, {"moi": None}),
                          mock.patch.dict(os.environ, {"ASSISTANT_ECRITURES_LOG": str(self.tmp / "ecritures.log")})):
            correctif.start()
            self.addCleanup(correctif.stop)
        os.environ.pop("ASSISTANT_DB", None)
        auth.ecrire_jeton({"access_token": "jeton-factice", "refresh_token": "r", "expires_at": time.time() + 3600,
                           "scope": " ".join(auth.SCOPES)})

    def env(self, **valeurs):
        lignes = dict({"CLIENT_ID": "id-factice", "CLIENT_SECRET": "secret-factice"}, **valeurs)
        (self.tmp / "app.env").write_text("".join("%s=%s\n" % kv for kv in lignes.items()))


class Parcours(Banc):
    TEXTE = "Bonjour Paul,\n\nJe regarde et je reviens vers toi."

    def setUp(self):
        super().setUp()
        self.env()
        self.base = str(self.tmp / "essai.db")
        ini = self.tmp / "assistant.ini"
        ini.write_text("[connecteur]\nmodule = gmail\n[recherche]\nactif = 0\n[notification]\nmode = bridge\n"
                       "[bridge]\ncmd = /bin/true\nowner_channel = 10\n"
                       "owner_author = camille@bridge\n[base]\nchemin = %s\n" % self.base)
        correctif = mock.patch.dict(os.environ, {"ASSISTANT_CONF": str(ini)})
        correctif.start()
        self.addCleanup(config.charger, "/inexistant")      # rend le connecteur et le fuseau par défaut
        self.addCleanup(correctif.stop)
        base_neuve(self.base)
        correctif = mock.patch.object(cli, "construire_parseur", lambda commandes: PARSEUR)
        correctif.start()
        self.addCleanup(correctif.stop)
        self.gmail.ajouter(message("ancien", quand=1_794_000_000_000))
        self.cli("collecte", "amorcer")
        self.gmail.ajouter(message("m1", objet="Devis toiture", texte="Peux-tu confirmer la date ?"))
        self.cli("collecter", "--ombre", "--force")
        self.mid = self.ligne("SELECT id FROM message WHERE ref_message='m1'")["id"]

    def cli(self, *argv, code=0):
        sortie, erreurs = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(sortie), contextlib.redirect_stderr(erreurs):
            rendu = cli.main(["--json", "--base", self.base] + [str(a) for a in argv], commandes=COMMANDES)
        self.assertEqual(rendu, code, "%s\n%s\n%s" % (argv, sortie.getvalue(), erreurs.getvalue()))
        r = json.loads(sortie.getvalue())
        return r.get("donnees") if code == 0 else r

    def ligne(self, sql, *p):
        con = depot.ouvrir(self.base)
        try:
            return depot.un(con, sql, p)
        finally:
            con.close()

    def parole(self, msg=1):
        """Parole du titulaire déjà vérifiée en base (la vérification Bridge a ses propres tests)."""
        con = depot.ouvrir(self.base)
        try:
            if not depot.un(con, "SELECT 1 AS x FROM parole WHERE canal_fil=10 AND canal_msg=?", (msg,)):
                depot.inserer(con, "parole", {"canal_fil": 10, "canal_msg": msg, "auteur": "camille@bridge",
                                              "statut_verif": "verifiee", "dite_le": "2026-11-01T10:00:00Z",
                                              "citation": "oui"})
        finally:
            con.close()
        return "fil 10 msg %d" % msg

    def preflight(self, operation, *plus, texte=None, objet=None):
        r = self.cli("preflight", "ouvrir", "--action", "mail", "--mail-operation", operation, "--sujet", "devis",
                     "--engagement", "non", *plus)
        self.cli("preflight", "confirmer", r["reference"], "--texte", texte or self.TEXTE,
                 *(["--objet", objet] if objet else []))
        return r["reference"]

    def repondre(self, pf, *plus, code=0, texte=None):
        return self.cli("mail", "repondre", "--message", self.mid, "--texte", texte or self.TEXTE, "--preflight", pf,
                        *plus, code=code)

    def codes(self, r):
        return [x["code"] for x in r["refus_tous"]]

    def test_collecte_lecture_recherche(self):
        m = self.ligne("SELECT * FROM message WHERE id=?", self.mid)
        self.assertEqual((m["auteur_mail"], m["de_titulaire"], m["ref_conversation"], m["statut"]),
                         (PAUL, 0, "t1", "nouveau"))
        self.assertEqual(self.ligne("SELECT systeme, type FROM canal WHERE id=?", m["canal_id"]),
                         {"systeme": "gmail", "type": "conversation_mail"})
        self.assertEqual(self.ligne("SELECT statut FROM message WHERE ref_message='ancien'")["statut"], "clos")
        self.assertEqual(self.cli("collecter", "--ombre", "--force")["messages"]["inseres"], 0)
        self.assertEqual(self.cli("collecter", "--teams", "--ombre", "--force")["messages"]["inseres"], 0)
        fil = self.cli("mail", "fil", "--message", self.mid)["messages"]
        self.assertEqual([x["ref_message"] for x in fil], ["ancien", "m1"])
        trouves = self.cli("mail", "chercher", "toiture")["resultats"]
        self.assertIn(self.mid, [x["message_id"] for x in trouves])
        self.assertTrue(self.cli("connexion", "--etat")["valide"])
        self.assertEqual(self.gmail.ecritures(), [])

    def test_refus_sans_parole_ni_preflight(self):
        pf = self.preflight("repondre", "--message", self.mid)
        self.assertIn("proposition_absente", self.codes(self.repondre(pf, "--brouillon", code=3)))
        self.env(ENVOI="direct")
        self.assertIn("proposition_absente", self.codes(self.repondre(pf, code=3)))
        r = self.cli("mail", "repondre", "--message", self.mid, "--texte", self.TEXTE, "--parole", self.parole(),
                     "--brouillon", code=3)
        self.assertTrue([c for c in self.codes(r) if c.startswith("preflight")], r)
        r = self.repondre(pf, "--parole", self.parole(), code=3, texte="Un autre texte")
        self.assertTrue([c for c in self.codes(r) if c.startswith("preflight")], r)
        self.assertEqual(self.gmail.ecritures(), [])

    def test_mode_brouillon_par_defaut(self):
        pf = self.preflight("repondre", "--message", self.mid)
        self.assertIn("mode_brouillon", self.codes(self.repondre(pf, "--parole", self.parole(), code=3)))
        self.assertEqual(self.gmail.ecritures(), [])
        simule = self.repondre(pf, "--parole", self.parole(), "--brouillon", "--simuler")
        self.assertTrue(simule["autorise"], simule["refus"])
        self.assertEqual(self.gmail.ecritures(), [])
        r = self.repondre(pf, "--parole", self.parole(), "--brouillon")
        self.assertEqual((r["envoye"], r["brouillon_id"], self.gmail.envoyes), (False, "d1", []))
        m = self.gmail.brouillon("d1")
        self.assertEqual((str(m["To"]), m["Cc"], m["Bcc"], str(m["Subject"]), str(m["In-Reply-To"])),
                         (PAUL, None, None, "Re: Devis toiture", "<m1@exemple.test>"))
        self.assertEqual(self.gmail.brouillons["d1"]["fil"], "t1")
        self.assertIsNone(self.ligne("SELECT id FROM envoi"))
        self.assertEqual(self.ligne("SELECT statut FROM message WHERE id=?", self.mid)["statut"], "nouveau")
        journal = (self.tmp / "ecritures.log").read_text()
        self.assertIn("mail-brouillon", journal)
        self.assertEqual(comparer_journal_envois(journal.splitlines(), 0, "2026-01-01T00:00:00Z")["ecart"], 0)
        self.repondre(pf, "--parole", self.parole(), "--brouillon", code=3)       # un pre-flight ne sert qu'une fois
        self.assertEqual(list(self.gmail.brouillons), ["d1"])

    def test_envoi_direct_sur_parole(self):
        self.env(ENVOI="direct")
        pf = self.preflight("repondre", "--message", self.mid)
        r = self.repondre(pf, "--parole", self.parole())
        self.assertEqual((r["envoye"], self.gmail.envoyes), (True, ["d1"]))
        self.assertEqual(self.ligne("SELECT ref_message, http FROM envoi"), {"ref_message": "envoye-1", "http": 200})
        pf2 = self.preflight("repondre", "--message", self.mid, texte="Second message")
        r = self.repondre(pf2, "--parole", self.parole(), code=3, texte="Second message")
        self.assertIn("parole_deja_utilisee", self.codes(r))
        self.assertEqual(len(self.gmail.envoyes), 1)

    def test_brouillon_altere_aucun_envoi(self):
        self.env(ENVOI="direct")
        self.gmail.ajouter_bcc = "intrus@exemple.test"
        pf = self.preflight("repondre", "--message", self.mid)
        r = self.repondre(pf, "--parole", self.parole(), code=3)
        self.assertEqual(self.codes(r), ["destinataires_ecart"])
        self.assertEqual((self.gmail.envoyes, self.gmail.brouillons["d1"]["supprime"]), ([], True))
        self.assertIsNone(self.ligne("SELECT id FROM envoi"))
        self.gmail.ajouter_bcc = None
        self.assertTrue(self.repondre(pf, "--parole", self.parole())["envoye"])     # rien n'était parti

    def test_envoi_incertain_jamais_rejoue(self):
        self.env(ENVOI="direct")
        self.gmail.statut_envoi = 503
        pf = self.preflight("repondre", "--message", self.mid)
        self.repondre(pf, "--parole", self.parole(), code=4)
        self.assertEqual([c for c in self.gmail.ecritures() if c[1] == "/drafts/send"], [("POST", "/drafts/send")])
        self.assertFalse(self.gmail.brouillons["d1"]["supprime"])
        self.assertIsNone(self.ligne("SELECT http FROM envoi")["http"])
        self.gmail.statut_envoi = 200
        pf2 = self.preflight("repondre", "--message", self.mid)
        self.assertIn("mail_incertain", self.codes(self.repondre(pf2, "--parole", self.parole(2), code=3)))
        self.assertEqual(self.gmail.envoyes, [])

    def test_creation_avec_piece_et_transfert(self):
        piece = self.tmp / "note.txt"
        piece.write_bytes(b"contenu de la note")
        pf = self.preflight("creer", "--to", PAUL, "--joindre", str(piece), objet="Note")
        r = self.cli("mail", "creer", "--to", PAUL, "--objet", "Note", "--joindre", str(piece), "--texte", self.TEXTE,
                     "--preflight", pf, "--parole", self.parole(), "--brouillon")
        joint = list(self.gmail.brouillon(r["brouillon_id"]).iter_attachments())
        self.assertEqual([(p.get_filename(), p.get_payload(decode=True)) for p in joint],
                         [("note.txt", b"contenu de la note")])
        self.gmail.pieces["a1"] = b"PDF d'essai"
        self.gmail.ajouter(message("m2", objet="Plan", fil="t2", quand=1_795_100_000_000, texte="<voici> le plan",
                                   pieces=[partie("application/pdf", nom="plan.pdf", piece_id="1", attachment="a1",
                                                  taille=11)]))
        self.cli("collecter", "--ombre", "--force")
        mid = self.ligne("SELECT id FROM message WHERE ref_message='m2'")["id"]
        pid = self.ligne("SELECT id FROM piece WHERE message_id=?", mid)["id"]
        pf = self.preflight("transferer", "--message", mid, "--to", PAUL)
        args = ["mail", "transferer", "--message", mid, "--to", PAUL, "--texte", self.TEXTE, "--preflight", pf,
                "--parole", self.parole(2), "--brouillon"]
        self.assertIn("pieces_non_lues", self.codes(self.cli(*args, code=3)))
        with mock.patch("assistant.services_etat.chemin_pieces", return_value=str(self.tmp / "pieces")):
            chemin = self.cli("piece", "lire", pid)["chemin"]
        self.assertEqual(pathlib.Path(chemin).read_bytes(), b"PDF d'essai")
        r = self.cli(*args)
        m = self.gmail.brouillon(r["brouillon_id"])
        self.assertEqual((str(m["Subject"]), [p.get_filename() for p in m.iter_attachments()]), ("TR: Plan", ["plan.pdf"]))
        html = m.get_body(("html",)).get_content()
        self.assertIn("&lt;voici&gt; le plan", html)
        self.assertEqual(self.gmail.envoyes, [])

    def test_hors_champ_refus_clairs(self):
        r = self.cli("collecte", "historique", "--a-sec", code=4)
        self.assertIn("historique", r["erreur"]["raison"])
        self.assertEqual(self.gmail.ecritures(), [])


class Contrat(Banc):
    def test_enregistre_et_conforme(self):
        self.assertIn("gmail", registre.noms())
        module = registre.charger("gmail")
        self.assertEqual((module, module.NOM, base.manque_au_contrat(module)), (connecteur, "gmail", []))

    def test_ecritures_exigent_un_preflight(self):
        self.env(ENVOI="direct")
        for appel in (lambda: connecteur.creer_mail([PAUL], [], "s", "<p>x</p>"),
                      lambda: connecteur.repondre_mail("m1", [PAUL], [], "<p>x</p>"),
                      lambda: connecteur.transferer_mail("m1", [PAUL], [], "<p>x</p>"),
                      lambda: connecteur.envoyer_mail_titulaire("s", "x")):
            with self.assertRaises(base.ErreurAutorisation):
                appel()
        self.assertEqual(self.gmail.appels, [])

    def test_connecteur_ferme_l_envoi_meme_autorise(self):
        autorisation = base.creer_autorisation(1, "mail", "mail:creer")
        for valeurs in ({}, {"ENVOI": "oui"}, {"ENVOI": "brouillon"}):
            self.env(**valeurs)
            with self.assertRaisesRegex(base.ErreurConnecteur, "mode brouillon"):
                connecteur.creer_mail([PAUL], [], "s", "<p>x</p>", autorisation=autorisation)
        self.assertEqual(self.gmail.appels, [])

    def test_saut_de_ligne_dans_un_en_tete(self):
        with self.assertRaises(ValueError):
            analyse.construire_mime([PAUL], [], "s\r\nBcc: intrus@exemple.test", "<p>x</p>")

    def test_boite_grand_public_sans_domaine_interne(self):
        self.assertIsNone(connecteur.domaine_interne())
        self.assertIsNone(collecte._domaine_interne(connecteur))
        self.assertEqual(analyse.domaine_interne("camille@exemple.test"), "exemple.test")

    def test_html_et_image_du_corps(self):
        charge = {"parts": [partie("text/html", b'<style>a{}</style><p>Voici <img src="cid:i1"></p>'),
                            partie("image/png", b"png", nom="photo.png", piece_id="1", Content_ID="<i1>")]}
        texte, pieces, images = analyse.corps_et_pieces(charge)
        self.assertEqual((texte, pieces, [i["nom"] for i in images]), ("Voici [image 1]", [], ["photo.png"]))

    def test_onglet_promotions_sans_reveil(self):
        m = analyse.analyser_message(message("p", libelles=("INBOX", "CATEGORY_PROMOTIONS")), [MOI])
        self.assertEqual(m["classification"], "other")
        self.assertTrue(analyse.analyser_message(message("s", libelles=("SENT",)), [MOI])["de_titulaire"])

    def test_ecriture_coupee_incertaine_et_non_rejouee(self):
        appels = []

        def coupe(*a):
            appels.append(a)
            raise api.ErreurGmail("réseau : délai dépassé")
        with mock.patch.object(api, "_ouvrir", coupe), self.assertRaises(base.ErreurEnvoiIncertain):
            api.appeler("POST", "/drafts/send", corps={"id": "d"})
        self.assertEqual(len(appels), 1)

    def test_collecte_remonte_les_pages_jusqu_au_connu(self):
        for n in range(5):
            self.gmail.ajouter(message("n%d" % n, quand=1_795_000_000_000 + 1000 * n))
        r = connecteur.collecter({"mails_vus": ["n0"]}, {"top_mails": 2})
        self.assertEqual([m["ref_message"] for m in r["messages"]], ["n1", "n2", "n3", "n4"])
        self.assertFalse(r["premiere_passe"])


class Connexion(Banc):
    def test_pkce_et_jeton_jamais_rendu(self):
        self.env()
        os.unlink(auth.fichier_jeton())
        vu = {}

        def attendre(etat, afficher, preparer_url):
            vu["url"] = preparer_url("http://127.0.0.1:9/")
            return "http://127.0.0.1:9/?state=%s&code=c" % etat, "http://127.0.0.1:9/"

        def poster(url, donnees):
            vu["echange"] = donnees
            return 200, {"access_token": "SECRET-A", "refresh_token": "SECRET-R", "scope": " ".join(auth.SCOPES)}
        rendu = connexion.cmd_connexion(attendre=attendre, poster=poster)
        self.assertNotIn("SECRET", json.dumps(rendu))
        self.assertIn("code_challenge_method=S256", vu["url"])
        self.assertTrue(vu["echange"]["code_verifier"])
        self.assertEqual((rendu["connecte"], rendu["envoi"]), (True, "brouillon"))
        if os.name != "nt":
            self.assertEqual(os.stat(auth.fichier_jeton()).st_mode & 0o077, 0)

    def test_state_et_droits_manquants_refuses(self):
        with self.assertRaisesRegex(auth.ErreurAuth, "state"):
            connexion.code_de_retour("http://127.0.0.1/?state=autre&code=c", "attendu")
        with self.assertRaisesRegex(auth.ErreurAuth, "compose"):
            connexion.connecter({"CLIENT_ID": "i", "CLIENT_SECRET": "s"},
                                attendre=lambda e, a, p: ("http://x/?state=%s&code=c" % e, "http://x/"),
                                poster=lambda u, d: (200, {"access_token": "a", "scope": auth.SCOPES[0]}),
                                ecrire=self.fail)


class SansM365(unittest.TestCase):
    def test_collecte_preflight_envoi_paquet_m365_bloque(self):
        # processus à part : bloquer le paquet ici fausserait les imports des autres tests
        code = ("import sys, unittest; sys.modules['assistant.connecteurs.m365'] = None\n"
                "from tests import test_assist_73 as t\n"
                "noms = ['test_collecte_lecture_recherche', 'test_envoi_direct_sur_parole']\n"
                "r = unittest.TextTestRunner().run(unittest.TestSuite(t.Parcours(n) for n in noms))\n"
                "print(r.testsRun, r.wasSuccessful(),"
                " [m for m in sys.modules if m.startswith('assistant.connecteurs.m365.')])")
        p = subprocess.run([sys.executable, "-c", code], cwd=str(RACINE), capture_output=True, text=True, timeout=120)
        self.assertEqual((p.returncode, p.stdout.strip().split(" ", 1)[1]), (0, "True []"), p.stderr)


if __name__ == "__main__":
    unittest.main()
