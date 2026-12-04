"""`assistant connexion` (device code) avec un faux client HTTP. Aucun appel réel, ni base, ni processus."""
import json
import os
import tempfile
import unittest
from unittest import mock

from assistant import services_connexion as sc
from assistant.connecteurs.m365 import connexion as flux
from assistant.connecteurs.m365 import auth
from assistant.connecteurs.m365.auth import ErreurAuth

ENV = {"TENANT_ID": "tenant-t", "CLIENT_ID": "client-c"}
JETON_SECRET = "eyJ-ACCES-SECRET"
REFRESH_SECRET = "0.REFRESH-SECRET"
DC = {"device_code": "DEVICE-SECRET", "user_code": "ABCD-1234", "verification_uri": "https://microsoft.com/devicelogin",
      "expires_in": 900, "interval": 5, "message": "To sign in, use a web browser…"}
OK = {"access_token": JETON_SECRET, "refresh_token": REFRESH_SECRET, "expires_in": 3600,
      "scope": "https://graph.microsoft.com/Mail.Read https://graph.microsoft.com/Calendars.ReadWrite"}


class FauxHttp:
    """Réponses rejouées dans l'ordre ; garde les appels (url, données)."""

    def __init__(self, *reponses):
        self.reponses = list(reponses)
        self.appels = []

    def __call__(self, url, donnees):
        self.appels.append((url, dict(donnees)))
        return self.reponses.pop(0)


class Horloge:
    def __init__(self):
        self.t = 1000.0
        self.pauses = []

    def __call__(self):
        return self.t

    def dormir(self, s):
        self.pauses.append(s)
        self.t += s


def lancer(http, ecrit=None):
    h, lignes = Horloge(), []
    ecrit = [] if ecrit is None else ecrit
    jeton = flux.connecter(ENV, poster=http, afficher=lignes.append, dormir=h.dormir, horloge=h,
                         ecrire=ecrit.append)
    return jeton, lignes, h, ecrit


class TestScopes(unittest.TestCase):
    def test_liste_demandee_fixe(self):
        attendus = set(auth.SCOPES_DEFAUT.split()) | {"Calendars.ReadWrite", "Mail.ReadWrite"}
        self.assertEqual(set(auth.SCOPES_CONNEXION.split()), attendus)
        self.assertEqual(len(auth.SCOPES_CONNEXION.split()), len(attendus))       # sans doublon
        self.assertEqual(len(attendus), len(auth.SCOPES_DEFAUT.split()) + 2)       # rien de plus
        self.assertIn("offline_access", attendus)                                 # sans lui : pas de refresh token

    def test_scopes_envoyes_a_microsoft(self):
        http = FauxHttp((200, DC), (200, OK))
        lancer(http)
        self.assertEqual(http.appels[0][0], "https://login.microsoftonline.com/tenant-t/oauth2/v2.0/devicecode")
        self.assertEqual(http.appels[0][1], {"client_id": "client-c", "scope": auth.SCOPES_CONNEXION})


class TestConnexion(unittest.TestCase):
    def test_succes_apres_attente(self):
        http = FauxHttp((200, DC), (400, {"error": "authorization_pending"}), (200, OK))
        jeton, lignes, h, ecrit = lancer(http)
        self.assertEqual(http.appels[1][0], "https://login.microsoftonline.com/tenant-t/oauth2/v2.0/token")
        self.assertEqual(http.appels[1][1], {"grant_type": "urn:ietf:params:oauth:grant-type:device_code",
                                             "client_id": "client-c", "device_code": "DEVICE-SECRET"})
        self.assertEqual(h.pauses, [5, 5])
        self.assertEqual(len(ecrit), 1)
        self.assertEqual(ecrit[0]["access_token"], JETON_SECRET)                  # format d'auth.py
        self.assertEqual(ecrit[0]["refresh_token"], REFRESH_SECRET)
        self.assertEqual(set(ecrit[0]), {"access_token", "refresh_token", "expires_at", "scope"})
        texte = "\n".join(lignes)
        self.assertIn("https://microsoft.com/devicelogin", texte)
        self.assertIn("ABCD-1234", texte)
        for secret in (JETON_SECRET, REFRESH_SECRET, "DEVICE-SECRET"):
            self.assertNotIn(secret, texte)

    def test_slow_down_allonge_l_intervalle(self):
        http = FauxHttp((200, DC), (400, {"error": "slow_down"}), (200, OK))
        _, _, h, _ = lancer(http)
        self.assertEqual(h.pauses, [5, 10])

    def test_refus_au_devicecode_rend_le_code_aadsts(self):
        refus = {"error": "invalid_client", "error_codes": [7000218],
                 "error_description": "AADSTS7000218: The request body must contain the following parameter: "
                                      "'client_assertion' or 'client_secret'.\r\nTrace ID: x\r\nCorrelation ID: y"}
        with self.assertRaises(ErreurAuth) as e:
            lancer(FauxHttp((400, refus)))
        m = str(e.exception)
        self.assertIn("AADSTS7000218", m)
        self.assertIn("client_assertion", m)
        self.assertNotIn("Trace ID", m)

    def test_refus_pendant_l_attente(self):
        refus = {"error": "authorization_declined", "error_codes": [70000],
                 "error_description": "AADSTS70000: The user denied the authorization request."}
        ecrit = []
        with self.assertRaises(ErreurAuth) as e:
            lancer(FauxHttp((200, DC), (400, {"error": "authorization_pending"}), (400, refus)), ecrit)
        self.assertIn("AADSTS70000", str(e.exception))
        self.assertIn("denied", str(e.exception))
        self.assertEqual(ecrit, [])                                              # rien d'écrit

    def test_code_aadsts_lu_dans_error_codes(self):
        self.assertEqual(flux.erreur_microsoft({"error": "invalid_grant", "error_codes": [50126]}),
                         "AADSTS50126 (invalid_grant)")
        self.assertEqual(flux.erreur_microsoft({"error": "expired_token", "error_description": "AADSTS70020: expired."}),
                         "AADSTS70020 (expired_token) : expired.")

    def test_delai_depasse(self):
        dc = dict(DC, expires_in=12)
        reponses = [(200, dc)] + [(400, {"error": "authorization_pending"})] * 10
        with self.assertRaises(ErreurAuth) as e:
            lancer(FauxHttp(*reponses))
        self.assertIn("délai", str(e.exception))

    def test_reponse_sans_jeton(self):
        with self.assertRaises(ErreurAuth):
            lancer(FauxHttp((200, DC), (200, {"token_type": "Bearer"})))


class TestCommande(unittest.TestCase):
    def test_commande_enregistree(self):
        noms = [c["nom"] for c in sc.COMMANDES]
        self.assertEqual(noms, ["connexion"])
        self.assertIn("--etat", [a[0] for a in sc.COMMANDES[0]["args"]])

    def test_etat_rend_droits(self):
        with tempfile.TemporaryDirectory() as d:
            ch = os.path.join(d, "token.json")
            with open(ch, "w") as f:
                json.dump({"access_token": JETON_SECRET, "refresh_token": REFRESH_SECRET, "expires_at": 1,
                           "scope": "Mail.Read offline_access"}, f)
            with mock.patch.object(auth, "FICHIER_JETON", ch):
                r = sc.cmd_connexion(None, {"etat": True}, None)
            self.assertEqual(r, auth.droits(ch))
        self.assertTrue(r["valide"])
        self.assertNotIn(JETON_SECRET, json.dumps(r))

    def test_commande_complete_avec_faux_client(self):
        with tempfile.TemporaryDirectory() as d:
            env = os.path.join(d, "app.env")
            with open(env, "w") as f:
                f.write("TENANT_ID=tenant-t\nCLIENT_ID=client-c\n")
            ch = os.path.join(d, "m365", "token.json")
            http, h, lignes = FauxHttp((200, DC), (200, OK)), Horloge(), []
            with mock.patch.multiple(auth, FICHIER_ENV=env, FICHIER_JETON=ch):
                r = sc.cmd_connexion(None, {}, None, poster=http, afficher=lignes.append, dormir=h.dormir, horloge=h)
            self.assertTrue(r["connecte"])
            self.assertEqual(r["jeton"], ch)
            self.assertTrue(r["droits"]["valide"])
            if os.name != "nt":
                self.assertEqual(oct(os.stat(ch).st_mode & 0o777), "0o600")
            with open(ch) as f:
                self.assertEqual(json.load(f)["access_token"], JETON_SECRET)
            self.assertNotIn(JETON_SECRET, json.dumps(r) + "\n".join(lignes))
            self.assertNotIn(REFRESH_SECRET, json.dumps(r) + "\n".join(lignes))

    def test_configuration_absente(self):
        with tempfile.TemporaryDirectory() as d:
            with mock.patch.object(auth, "FICHIER_ENV", os.path.join(d, "absent", "app.env")):
                with self.assertRaises(ErreurAuth) as e:
                    sc.cmd_connexion(None, {}, None, poster=lambda *a: self.fail("aucun appel sans app.env"))
        self.assertIn("app.env", str(e.exception))


if __name__ == "__main__":
    unittest.main()
