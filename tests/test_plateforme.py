"""adaptateur système (chemins, verrou, protection), système simulé par paramètre. Ni base, ni réseau, ni processus."""
import os
import stat
import sys
import tempfile
import unittest
from unittest import mock

from assistant import config, embeddings as emb, plateforme as pf
from assistant.connecteurs.m365 import auth
from assistant.noyau import mail as mp

ENV_WIN = {"APPDATA": r"C:\Users\steph\AppData\Roaming", "LOCALAPPDATA": r"C:\Users\steph\AppData\Local",
           "USERPROFILE": r"C:\Users\steph", "USERNAME": "steph"}


class TestSysteme(unittest.TestCase):
    def test_reconnaissance(self):
        self.assertEqual(pf.systeme("linux"), "linux")
        self.assertEqual(pf.systeme("darwin"), "macos")
        self.assertEqual(pf.systeme("win32"), "windows")
        self.assertEqual(pf.systeme("freebsd13"), "linux")      # autre POSIX : comportement Linux
        self.assertEqual(pf.systeme("windows"), "windows")


class TestChemins(unittest.TestCase):
    def test_linux_et_mac_inchanges(self):
        for s in ("linux", "macos"):
            d = pf.dossiers(s, env={}, home="/home/u")
            self.assertEqual(d, {"conf": "/home/u/.config/assistant", "etat": "/home/u/.local/state/assistant",
                                 "conf_m365": "/home/u/.config/m365", "etat_m365": "/home/u/.local/state/m365"})
            self.assertEqual(pf.chemin_config(s, {}, "/home/u"), "/home/u/.config/assistant/assistant.ini")
            self.assertEqual(pf.chemin_base(s, {}, "/home/u"), "/home/u/.local/state/assistant/assistant.db")
            self.assertEqual(pf.chemin_ecritures_log(s, {}, "/home/u"), "/home/u/.local/state/m365/ecritures.log")
            self.assertEqual(pf.dossier_pieces(s, {}, "/home/u"), "/home/u/.local/state/assistant/pieces")
            self.assertEqual(pf.base_ini_defaut(s), "~/.local/state/assistant/assistant.db")

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux only")
    def test_linux_reel_identique_aux_anciennes_constantes(self):
        """Sur ce poste (Linux) : les valeurs d', à l'octet près."""
        self.assertEqual(pf.systeme(), "linux")
        self.assertEqual(config.CHEMIN, os.path.expanduser("~/.config/assistant/assistant.ini"))
        self.assertEqual(config.DEFAUTS["base"]["chemin"], "~/.local/state/assistant/assistant.db")
        self.assertEqual(config.DEFAUTS["recherche"]["actif"], "1")
        self.assertEqual(auth.DOSSIER_CONF, os.path.expanduser("~/.config/m365"))
        self.assertEqual(auth.FICHIER_JETON, os.path.expanduser("~/.config/m365/token.json"))
        self.assertEqual(auth.FICHIER_VERROU, os.path.expanduser("~/.config/m365/token.lock"))
        self.assertEqual(pf.chemin_ecritures_log(), os.path.expanduser("~/.local/state/m365/ecritures.log"))
        self.assertEqual(pf.dossier_pieces(), os.path.expanduser("~/.local/state/assistant/pieces"))
        from assistant.noyau import depot
        self.assertEqual(depot.CHEMIN_DEFAUT, os.path.expanduser("~/.local/state/assistant/assistant.db"))

    def test_windows(self):
        d = pf.dossiers("windows", env=ENV_WIN)
        self.assertEqual(d["conf"], r"C:\Users\steph\AppData\Roaming\assistant")
        self.assertEqual(d["conf_m365"], r"C:\Users\steph\AppData\Roaming\m365")
        self.assertEqual(d["etat"], r"C:\Users\steph\AppData\Local\assistant")
        self.assertEqual(d["etat_m365"], r"C:\Users\steph\AppData\Local\m365")
        self.assertEqual(pf.chemin_config("windows", ENV_WIN), r"C:\Users\steph\AppData\Roaming\assistant\assistant.ini")
        self.assertEqual(pf.chemin_base("windows", ENV_WIN), r"C:\Users\steph\AppData\Local\assistant\assistant.db")
        self.assertEqual(pf.chemin_ecritures_log("windows", ENV_WIN), r"C:\Users\steph\AppData\Local\m365\ecritures.log")
        self.assertEqual(pf.dossier_pieces("windows", ENV_WIN), r"C:\Users\steph\AppData\Local\assistant\pieces")
        self.assertEqual(pf.base_ini_defaut("windows", ENV_WIN), r"C:\Users\steph\AppData\Local\assistant\assistant.db")

    def test_windows_sans_variables_appdata(self):
        d = pf.dossiers("windows", env={"USERPROFILE": r"D:\u"})
        self.assertEqual(d["conf"], r"D:\u\AppData\Roaming\assistant")
        self.assertEqual(d["etat_m365"], r"D:\u\AppData\Local\m365")

    def test_windows_pourcent_double_pour_configparser(self):
        env = dict(ENV_WIN, LOCALAPPDATA=r"C:\Users\100%\AppData\Local")
        v = pf.base_ini_defaut("windows", env)
        c = config.configparser.ConfigParser()
        c.read_dict({"base": {"chemin": v}})
        self.assertEqual(c.get("base", "chemin"), r"C:\Users\100%\AppData\Local\assistant\assistant.db")

    def test_defauts_de_config_par_systeme(self):
        w = config.defauts("windows", ENV_WIN)
        self.assertEqual(w["recherche"]["actif"], "0")             # pas de recherche sémantique sous Windows
        self.assertEqual(w["base"]["chemin"], r"C:\Users\steph\AppData\Local\assistant\assistant.db")
        for s in ("linux", "macos"):
            self.assertEqual(config.defauts(s)["recherche"]["actif"], "1")
            self.assertEqual(config.defauts(s), config.defauts("linux"))


class TestPrioriteEnvironnement(unittest.TestCase):
    def test_assistant_conf_prime(self):
        with tempfile.TemporaryDirectory() as d:
            ini = os.path.join(d, "a.ini")
            with open(ini, "w") as f:
                f.write("[collecte]\nheure_debut = 7\n")
            with mock.patch.dict(os.environ, {"ASSISTANT_CONF": ini}):
                self.assertEqual(config.charger().get("collecte", "heure_debut"), "7")

    def test_journal_ecritures_et_pieces(self):
        from assistant import collecte, services_envoi, services_etat
        with mock.patch.dict(os.environ, {"ASSISTANT_ECRITURES_LOG": "/x/e.log", "ASSISTANT_PIECES": "/x/p"}):
            self.assertEqual(services_envoi._chemin_journal(), "/x/e.log")
            self.assertEqual(services_etat.chemin_ecritures(), "/x/e.log")
            self.assertEqual(services_etat.chemin_pieces(), "/x/p")
        env = {k: v for k, v in os.environ.items() if k not in ("ASSISTANT_ECRITURES_LOG", "ASSISTANT_PIECES")}
        with mock.patch.dict(os.environ, env, clear=True):
            self.assertEqual(services_envoi._chemin_journal(), pf.chemin_ecritures_log())
            self.assertEqual(services_etat.chemin_ecritures(), pf.chemin_ecritures_log())
            self.assertEqual(services_etat.chemin_pieces(), pf.dossier_pieces())
        self.assertEqual(collecte.lire_journal_ecritures("/chemin/inexistant/e.log"), [])


class TestVerrou(unittest.TestCase):
    def test_choix_du_mecanisme(self):
        self.assertEqual(pf.mecanisme_verrou("linux"), "fcntl")
        self.assertEqual(pf.mecanisme_verrou("macos"), "fcntl")
        self.assertEqual(pf.mecanisme_verrou("windows"), "msvcrt")
        self.assertEqual(pf.Verrou("x", nom="windows").mecanisme, "msvcrt")

    def test_sans_chemin(self):
        with pf.Verrou(None) as pris:
            self.assertTrue(pris)

    def test_exclusif_non_bloquant(self):
        with tempfile.TemporaryDirectory() as d:
            ch = os.path.join(d, "x.lock")
            with pf.Verrou(ch) as a:
                self.assertTrue(a)
                if os.name != "nt":
                    self.assertEqual(stat.S_IMODE(os.stat(ch).st_mode), 0o600)
                with pf.Verrou(ch) as b:
                    self.assertFalse(b)
            with pf.Verrou(ch, bloquant=True) as c:      # libéré : le bloquant passe tout de suite
                self.assertTrue(c)

    def test_verrous_de_collecte_et_historique(self):
        from assistant import historique, services_collecte

        class Con:
            def __init__(self, f):
                self.f = f

            def execute(self, _):
                return [(0, "main", self.f)]
        with tempfile.TemporaryDirectory() as d:
            con = Con(os.path.join(d, "a.db"))
            with services_collecte._Verrou(con, "teams") as a:
                self.assertTrue(a)
                self.assertTrue(os.path.exists(os.path.join(d, "a.db.teams.lock")))
                with services_collecte._Verrou(con, "teams") as b:
                    self.assertFalse(b)
                with services_collecte._Verrou(con, "collecte") as c:
                    self.assertTrue(c)
            with historique._Verrou(con) as h:
                self.assertTrue(h)
                with historique._Verrou(con) as h2:
                    self.assertFalse(h2)


class TestProtection(unittest.TestCase):
    @unittest.skipIf(os.name == "nt", "POSIX chmod bits")
    def test_proteger_posix_et_windows(self):
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "f")
            open(f, "w").close()
            os.chmod(f, 0o644)
            self.assertFalse(pf.proteger(f, "windows"))
            self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o644)
            self.assertTrue(pf.proteger(f, "linux"))
            self.assertEqual(stat.S_IMODE(os.stat(f).st_mode), 0o600)
            sous = os.path.join(d, "s")
            os.mkdir(sous, 0o755)
            pf.proteger(sous, "macos")
            self.assertEqual(stat.S_IMODE(os.stat(sous).st_mode), 0o700)

    def test_alerte_posix(self):
        self.assertIsNone(pf.alerte_permissions_posix(0o100600))
        self.assertEqual(pf.alerte_permissions_posix(0o100644), "permissions 644, attendu 600")
        self.assertEqual(pf.alerte_permissions_posix(0o40755, dossier=True), "permissions 755, attendu 700")

    ICACLS_OK = ("C:\\Users\\steph\\AppData\\Local\\assistant DESKTOP-1\\steph:(OI)(CI)(F)\n\n"
                 "Successfully processed 1 files; Failed processing 0 files\n")
    ICACLS_HERITE = ("C:\\Users\\steph\\AppData\\Local\\assistant NT AUTHORITY\\SYSTEM:(I)(OI)(CI)(F)\n"
                     "                                       BUILTIN\\Administrators:(I)(OI)(CI)(F)\n"
                     "                                       DESKTOP-1\\steph:(I)(OI)(CI)(F)\n\n"
                     "1 fichiers correctement traités ; échec du traitement de 0 fichiers\n")

    def test_analyser_icacls(self):
        ch = r"C:\Users\steph\AppData\Local\assistant"
        self.assertEqual(pf.analyser_icacls(self.ICACLS_OK, ch, "steph"), [])
        self.assertEqual(pf.analyser_icacls(self.ICACLS_OK, ch, "STEPH"), [])
        p = pf.analyser_icacls(self.ICACLS_HERITE, ch, "steph")
        self.assertEqual(p, ["autres comptes autorisés : BUILTIN\\Administrators, NT AUTHORITY\\SYSTEM",
                             "héritage non retiré"])
        self.assertEqual(pf.analyser_icacls("", ch, "steph"), ["ACL illisible (sortie d'icacls inattendue)"])
        self.assertTrue(pf.analyser_icacls(self.ICACLS_OK, ch, ""))      # utilisateur inconnu : jamais « bon »
        aad = "C:\\x AzureAD\\UlrichT:(OI)(CI)(F)\n"
        self.assertEqual(pf.analyser_icacls(aad, "C:\\x", "UlrichT"), [])

    def test_alertes_protection_windows_sans_processus(self):
        with tempfile.TemporaryDirectory() as d:
            appels = []

            def lanceur(ch):
                appels.append(ch)
                return 0, self.ICACLS_HERITE.replace("C:\\Users\\steph\\AppData\\Local\\assistant", ch)
            a = pf.alertes_protection([d, os.path.join(d, "absent")], "windows", {"USERNAME": "steph"}, lanceur)
            self.assertEqual(appels, [d])                          # un dossier absent n'est pas examiné
            self.assertEqual([x[1] for x in a], ["autres comptes autorisés : BUILTIN\\Administrators, NT AUTHORITY\\SYSTEM",
                                                 "héritage non retiré"])
            self.assertEqual(pf.alertes_protection([d], "windows", {"USERNAME": "steph"}, lambda ch: (5, "")),
                             [(d, "ACL non vérifiable (icacls : code 5)")])

            def absent(ch):
                raise FileNotFoundError("icacls")
            self.assertEqual(pf.alertes_protection([d], "windows", {}, absent), [(d, "ACL non vérifiable (FileNotFoundError)")])

    @unittest.skipIf(os.name == "nt", "POSIX chmod bits")
    def test_alertes_protection_posix(self):
        with tempfile.TemporaryDirectory() as d:
            os.chmod(d, 0o700)
            self.assertEqual(pf.alertes_protection([d], "linux"), [])
            os.chmod(d, 0o750)
            self.assertEqual(pf.alertes_protection([d], "linux"), [(d, "permissions 750, attendu 700")])


class TestPiecesWindowsEtMac(unittest.TestCase):
    def test_dossiers_interdits_linux_inchanges(self):
        self.assertEqual(mp.DOSSIERS_INTERDITS, (".config", ".ssh", ".gnupg", ".local/state/m365", ".local/state/assistant"))
        self.assertEqual(mp.sous_dossier_interdit("/home/u/.config/m365/token.json", "/home/u", "linux"), ".config")
        self.assertIsNone(mp.sous_dossier_interdit("/home/u/.CONFIG/m365/token.json", "/home/u", "linux"))

    def test_mac_insensible_a_la_casse(self):
        self.assertEqual(mp.sous_dossier_interdit("/Users/u/.Config/m365/token.json", "/Users/u", "macos"), ".config")
        self.assertEqual(mp.sous_dossier_interdit("/Users/u/.local/state/M365-watch/a", "/Users/u", "macos"),
                         ".local/state/m365")
        self.assertIsNone(mp.sous_dossier_interdit("/Users/u/Documents/a.pdf", "/Users/u", "macos"))

    def test_windows(self):
        h = r"C:\Users\steph"
        for ch, attendu in ((r"C:\Users\steph\AppData\Roaming\m365\token.json", "AppData/Roaming"),
                            (r"c:\users\STEPH\appdata\roaming\assistant\assistant.ini", "AppData/Roaming"),
                            (r"C:\Users\steph\AppData\Local\assistant\assistant.db", "AppData/Local/assistant"),
                            (r"C:\Users\steph\AppData\Local\m365-watch\x.log", "AppData/Local/m365"),
                            (r"C:\Users\steph\AppData\Local\m365\ecritures.log", "AppData/Local/m365"),
                            (r"C:\Users\steph\.ssh\id_ed25519", ".ssh"),
                            ("C:/Users/steph/AppData/Local/assistant/sauvegardes/a.db", "AppData/Local/assistant")):
            self.assertEqual(mp.sous_dossier_interdit(ch, h, "windows"), attendu, ch)
        for ch in (r"C:\Users\steph\Documents\devis.pdf", r"C:\Users\steph\AppData\Local\Temp\a.pdf",
                   r"C:\Users\steph\AppData\Local\assistantX\a.pdf"):
            self.assertIsNone(mp.sous_dossier_interdit(ch, h, "windows"), ch)

    def test_refus_de_piece_windows(self):
        info = {"chemin": r"C:\Users\steph\AppData\Roaming\m365\app.txt", "reel": r"C:\Users\steph\AppData\Roaming\m365\app.txt",
                "nom": "app.txt", "taille": 10, "existe": True, "est_fichier": True, "est_lien": False}
        r = mp.controler_piece(info, r"C:\Users\steph", mp.EXTENSIONS_INTERDITES_DEFAUT, systeme="windows")
        self.assertEqual(len(r), 1)
        self.assertIn("AppData/Roaming", r[0]["raison"])


class TestRechercheSousWindows(unittest.TestCase):
    def test_installer_refuse_sous_windows(self):
        from assistant import recherche_installation as inst
        from assistant.erreurs import ErreurUsage
        r = emb.Reglages(None, systeme="windows")
        with self.assertRaises(ErreurUsage) as e:
            inst.installer(r, a_sec=True, executeur=lambda *a, **k: self.fail("rien ne doit être lancé"))
        self.assertIn("Windows", str(e.exception))
        self.assertIsNone(emb.refus_systeme("linux"))
        self.assertIsNone(emb.refus_systeme("macos"))

    def test_reglages_windows(self):
        self.assertFalse(emb.Reglages(None, systeme="windows").actif)        # actif vaut 0 par défaut
        self.assertTrue(emb.Reglages(None, systeme="linux").actif)
        manque = emb.verifier_installation(emb.Reglages(None, systeme="windows"))
        self.assertEqual(manque[0], emb.refus_systeme("windows"))            # le moteur dit pourquoi, sans rien lancer


if __name__ == "__main__":
    unittest.main()
