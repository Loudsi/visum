"""Tests purs du connecteur IMAP / SMTP (zéro réseau : faux serveurs IMAP/SMTP en mémoire)."""
import email.message
import json
import os
import tempfile
import unittest

from assistant.connecteurs import base, registre
from assistant.connecteurs.imap import analyse, auth, connecteur


def _faire_mail(expediteur, dest, objet, texte, mid="<m1@exemple.test>", irt=None, refs=None, piece=None):
    em = email.message.EmailMessage()
    em["From"] = expediteur
    em["To"] = dest
    em["Subject"] = objet
    em["Date"] = "Fri, 04 Dec 2026 09:30:00 +0000"
    em["Message-ID"] = mid
    if irt:
        em["In-Reply-To"] = irt
    if refs:
        em["References"] = refs
    em.set_content(texte)
    if piece:
        nom, contenu = piece
        em.add_attachment(contenu, maintype="application", subtype="pdf", filename=nom)
    return em.as_bytes()


class FauxIMAP:
    def __init__(self, boites):
        self.boites = {k: dict(v) for k, v in boites.items()}
        self.courant = None
        self.appends = []

    def select(self, dossier, readonly=True):
        if dossier not in self.boites:
            return "NO", [b"missing"]
        self.courant = dossier
        return "OK", [str(len(self.boites[dossier])).encode()]

    def uid(self, cmd, *args):
        boite = self.boites.get(self.courant, {})
        cmd_u = cmd.upper()
        if cmd_u == "SEARCH":
            crit = args[-1]
            if crit == "ALL":
                uids = sorted(boite.keys(), key=int)
            elif crit.startswith('HEADER Message-ID "'):
                cible = crit.split('"', 2)[1]
                uids = [u for u, raw in boite.items() if ("Message-ID: <%s>" % cible).encode() in raw]
            elif crit.startswith('TEXT "'):
                cible = crit.split('"', 2)[1].lower().encode()
                uids = [u for u, raw in boite.items() if cible in raw.lower()]
            else:
                uids = []
            return "OK", [" ".join(uids).encode()]
        if cmd_u == "FETCH":
            uid = str(args[0])
            if uid not in boite:
                return "NO", []
            return "OK", [(b"1 (RFC822)", boite[uid])]
        return "NO", []

    def append(self, dossier, flags, date_time, octets):
        self.appends.append((dossier, flags, octets))
        self.boites.setdefault(dossier, {})[str(len(self.boites.get(dossier, {})) + 1)] = octets
        return "OK", [b"APPENDED"]

    def logout(self):
        return "BYE", []


class FauxSMTP:
    def __init__(self):
        self.envoyes = []

    def sendmail(self, expediteur, destinataires, octets):
        self.envoyes.append((expediteur, list(destinataires), octets))
        return {}

    def quit(self):
        return (221, b"Bye")


class TestConnecteurImap(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.env_path = os.path.join(self.tmp.name, "app.env")
        self._ecrire_env(envoi="brouillon")
        self.ancien_env = os.environ.get("VISUM_IMAP_ENV")
        os.environ["VISUM_IMAP_ENV"] = self.env_path
        self.m1 = _faire_mail(
            "Claire <claire@partenaire.test>", "camille@exemple.test",
            "Contrat Q4", "Bonjour, voici le contrat.",
            mid="<m1@partenaire.test>", piece=("contrat.pdf", b"%PDF-1.4 contenu"),
        )
        self.m2 = _faire_mail(
            "camille@exemple.test", "claire@partenaire.test",
            "Re: Contrat Q4", "Bien reçu, je relis demain.",
            mid="<m2@exemple.test>", irt="<m1@partenaire.test>", refs="<m1@partenaire.test>",
        )
        self.faux_imap = FauxIMAP({"INBOX": {"10": self.m1, "11": self.m2}, "Drafts": {}, "Sent": {}})
        self.faux_smtp = FauxSMTP()
        connecteur._fabriques["imap"] = lambda _p: self.faux_imap
        connecteur._fabriques["smtp"] = lambda _p: self.faux_smtp
        connecteur.reinitialiser_statistiques()

    def tearDown(self):
        connecteur._fabriques["imap"] = None
        connecteur._fabriques["smtp"] = None
        if self.ancien_env is None:
            os.environ.pop("VISUM_IMAP_ENV", None)
        else:
            os.environ["VISUM_IMAP_ENV"] = self.ancien_env
        self.tmp.cleanup()

    def _ecrire_env(self, envoi="brouillon"):
        with open(self.env_path, "w", encoding="utf-8") as f:
            f.write(
                "IMAP_HOST=imap.exemple.test\n"
                "IMAP_PORT=993\n"
                "IMAP_USER=camille@exemple.test\n"
                "IMAP_PASSWORD=SUPER-SECRET-IMAP-PASS\n"
                "SMTP_HOST=smtp.exemple.test\n"
                "SMTP_PORT=465\n"
                "IMAP_SENT_FOLDER=Sent\n"
                "ENVOI=%s\n" % envoi
            )

    def test_contrat_registre_et_droits_sans_fuite_secret(self):
        mod = registre.charger("imap")
        self.assertEqual(mod.NOM, "imap")
        self.assertEqual(base.manque_au_contrat(mod), [])
        d = connecteur.droits()
        self.assertTrue(d["valide"])
        self.assertEqual(d["envoi"], "brouillon")
        self.assertNotIn("SUPER-SECRET", json.dumps(d))
        cx = connecteur.connexion(etat=False)
        self.assertTrue(cx["connecte"])
        self.assertNotIn("SUPER-SECRET", json.dumps(cx))

    def test_collecter_fils_pieces_et_rejeu_idempotent(self):
        r1 = connecteur.collecter({})
        self.assertTrue(r1["premiere_passe"])
        self.assertEqual(len(r1["messages"]), 2)
        self.assertEqual(len(r1["canaux"]), 1)
        m_entrant = next(m for m in r1["messages"] if not m["de_titulaire"])
        m_sortant = next(m for m in r1["messages"] if m["de_titulaire"])
        self.assertEqual(m_entrant["ref_conversation"], m_sortant["ref_conversation"])
        self.assertTrue(m_entrant["a_pieces"])
        self.assertEqual(m_entrant["pieces"][0]["nom"], "contrat.pdf")

        # Deuxième passe avec curseur : 0 nouveau message
        r2 = connecteur.collecter(r1["curseurs"])
        self.assertFalse(r2["premiere_passe"])
        self.assertEqual(len(r2["messages"]), 0)

        # Téléchargement pièce
        dest = os.path.join(self.tmp.name, "pieces")
        ch = connecteur.telecharger_piece("INBOX:10", m_entrant["pieces"][0]["id"], dest)
        self.assertTrue(os.path.isfile(ch))
        with open(ch, "rb") as f:
            self.assertEqual(f.read(), b"%PDF-1.4 contenu")

    def test_creer_mail_brouillon_defaut_puis_envoi_direct_smtp(self):
        # Sans autorisation -> refus
        with self.assertRaises(base.ErreurAutorisation):
            connecteur.creer_mail(["claire@partenaire.test"], [], "Sujet", "<p>Bonjour</p>")

        auto = base.creer_autorisation("PF-1", "mail", "mail:creer")
        # Mode brouillon par défaut : envoyer=True refusé
        with self.assertRaises(base.ErreurConnecteur):
            connecteur.creer_mail(["claire@partenaire.test"], [], "Sujet", "<p>Bonjour</p>", autorisation=auto, envoyer=True)

        # Brouillon explicite -> APPEND dans Drafts, 0 SMTP
        br = connecteur.creer_mail(["claire@partenaire.test"], [], "Sujet", "<p>Bonjour</p>", autorisation=auto, envoyer=False)
        self.assertEqual(br["http"], 200)
        self.assertEqual(len(self.faux_smtp.envoyes), 0)
        self.assertEqual(len(self.faux_imap.appends), 1)
        self.assertEqual(self.faux_imap.appends[0][0], "Drafts")

        # Envoi direct activé -> SMTP + copie Sent
        self._ecrire_env(envoi="direct")
        env = connecteur.creer_mail(
            ["claire@partenaire.test"], ["marc@partenaire.test"], "Sujet direct", "<p>OK</p>",
            autorisation=auto,
            pieces=[{"nom": "note.txt", "mime": "text/plain", "contenu": b"hello"}],
            envoyer=True,
        )
        self.assertEqual(env["http"], 200)
        self.assertEqual(len(self.faux_smtp.envoyes), 1)
        self.assertEqual(self.faux_smtp.envoyes[0][1], ["claire@partenaire.test", "marc@partenaire.test"])
        self.assertEqual(env["verification"]["pieces"], [{"nom": "note.txt", "taille": 5}])
        self.assertEqual(self.faux_imap.appends[-1][0], "Sent")

    def test_repondre_transferer_et_rechercher(self):
        self._ecrire_env(envoi="direct")
        auto_rep = base.creer_autorisation("PF-2", "mail", "mail:repondre")
        connecteur.repondre_mail("INBOX:10", ["claire@partenaire.test"], [], "<p>Merci</p>", autorisation=auto_rep)
        raw_sent = self.faux_smtp.envoyes[-1][2]
        self.assertIn(b"In-Reply-To: <m1@partenaire.test>", raw_sent)

        # Transfert avec vérification stricte des pièces d'origine
        auto_tr = base.creer_autorisation("PF-3", "mail", "mail:transferer")
        with self.assertRaises(base.ErreurPiecesEcart):
            connecteur.transferer_mail("INBOX:10", ["marc@partenaire.test"], [], "<p>FYI</p>",
                                       autorisation=auto_tr, pieces_origine=[])
        r_tr = connecteur.transferer_mail(
            "INBOX:10", ["marc@partenaire.test"], [], "<p>FYI</p>",
            autorisation=auto_tr, pieces_origine=[{"nom": "contrat.pdf", "taille": 16}],
        )
        self.assertEqual(r_tr["http"], 200)

        # Recherche & retrouver_mail
        self.assertEqual(len(connecteur.chercher_mails("contrat")), 2)
        self.assertEqual(connecteur.retrouver_mail("<m1@partenaire.test>"), [{"id": "INBOX:10"}])

    def test_domaine_interne(self):
        self.assertIsNone(analyse.domaine_interne("user@fastmail.com"))
        self.assertIsNone(analyse.domaine_interne("user@proton.me"))
        self.assertEqual(analyse.domaine_interne("camille@exemple.test"), "exemple.test")


if __name__ == "__main__":
    unittest.main()
