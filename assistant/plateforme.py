"""Adaptateur système : l'assistant tourne sous Linux (le poste d'origine), macOS et Windows, avec un seul code.

- `systeme()` : linux | macos | windows (d'après `sys.platform`, ou simulé par paramètre dans les tests) ;
- chemins par défaut : Linux et macOS gardent exactement ceux d'avant (`~/.config/assistant`, `~/.local/state/assistant`,
  `~/.config/m365`, `~/.local/state/m365`) ; Windows : configuration sous `%APPDATA%`, état (base, journaux, pièces,
  sauvegardes) sous `%LOCALAPPDATA%`. Les variables d'environnement de l'application (`ASSISTANT_CONF`, `ASSISTANT_DB`,
  `ASSISTANT_ECRITURES_LOG`, `ASSISTANT_PIECES`) gardent la priorité : elles sont lues par les appelants, avant ces défauts ;
- `Verrou` : verrou exclusif sur un fichier, bloquant ou non (fcntl sous POSIX, msvcrt sous Windows) ;
- `proteger` : chmod 600 (fichier) / 700 (dossier) sous POSIX ; rien sous Windows, où `chmod` ne protège rien : l'ACL
  réservée à l'utilisateur est posée sur les dossiers par `plateforme/windows/installer.ps1`, et `alertes_protection`
  (lue par `assistant etat`) dit si elle manque.

Pur, sauf `Verrou`, `proteger` et le lancement d'`icacls` (injectable).
"""
import ntpath
import os
import posixpath
import re
import subprocess
import sys
import time

LINUX, MACOS, WINDOWS = "linux", "macos", "windows"
SYSTEMES = (LINUX, MACOS, WINDOWS)


def systeme(nom=None):
    """linux | macos | windows. `nom` : un des trois (simulation), ou une valeur de `sys.platform` ; None : le système réel."""
    p = sys.platform if nom is None else nom
    if p in SYSTEMES:
        return p
    if p.startswith("win"):
        return WINDOWS
    if p == "darwin":
        return MACOS
    return LINUX


def _chemins(s):
    return ntpath if s == WINDOWS else posixpath


def dossiers(nom=None, env=None, home=None):
    """{"conf", "etat", "conf_m365", "etat_m365"} du système. `env` (défaut os.environ) et `home` simulables."""
    s = systeme(nom)
    env = os.environ if env is None else env
    j = _chemins(s).join
    if s == WINDOWS:
        h = home or env.get("USERPROFILE") or os.path.expanduser("~")
        roaming = env.get("APPDATA") or j(h, "AppData", "Roaming")
        local = env.get("LOCALAPPDATA") or j(h, "AppData", "Local")
        return {"conf": j(roaming, "assistant"), "etat": j(local, "assistant"),
                "conf_m365": j(roaming, "m365"), "etat_m365": j(local, "m365")}
    h = home or os.path.expanduser("~")
    return {"conf": j(h, ".config", "assistant"), "etat": j(h, ".local", "state", "assistant"),
            "conf_m365": j(h, ".config", "m365"), "etat_m365": j(h, ".local", "state", "m365")}


def chemin_config(nom=None, env=None, home=None):
    """assistant.ini (sans secret)."""
    s = systeme(nom)
    return _chemins(s).join(dossiers(s, env, home)["conf"], "assistant.ini")


def chemin_base(nom=None, env=None, home=None):
    s = systeme(nom)
    return _chemins(s).join(dossiers(s, env, home)["etat"], "assistant.db")


def base_ini_defaut(nom=None, env=None, home=None):
    """Valeur par défaut de `[base] chemin` (configparser, interpolation `%`) : sous POSIX la chaîne d'avant, inchangée
    (`~` développé par la CLI) ; sous Windows le chemin absolu, `%` doublés."""
    s = systeme(nom)
    if s != WINDOWS:
        return "~/.local/state/assistant/assistant.db"
    return chemin_base(s, env, home).replace("%", "%%")


def dossier_m365(nom=None, env=None, home=None):
    """Configuration Microsoft 365 : app.env (TENANT_ID, CLIENT_ID), token.json, token.lock."""
    return dossiers(nom, env, home)["conf_m365"]


def chemin_ecritures_log(nom=None, env=None, home=None):
    """Journal des écritures M365 (partagé avec l'ancien m365.py)."""
    s = systeme(nom)
    return _chemins(s).join(dossiers(s, env, home)["etat_m365"], "ecritures.log")


def dossier_pieces(nom=None, env=None, home=None):
    s = systeme(nom)
    return _chemins(s).join(dossiers(s, env, home)["etat"], "pieces")


# ---------------------------------------------------------------- protection
def proteger(chemin, nom=None):
    """chmod 700 (dossier) / 600 (fichier) sous POSIX ; rien sous Windows (ACL posée à l'installation). Rend True si appliqué."""
    if systeme(nom) == WINDOWS:
        return False
    os.chmod(chemin, 0o700 if os.path.isdir(chemin) else 0o600)
    return True


def alerte_permissions_posix(mode, dossier=False):
    """Texte d'alerte si d'autres que le titulaire ont un droit (bits groupe / autres), sinon None. Pur."""
    if mode & 0o077:
        return "permissions %s, attendu %s" % (oct(mode & 0o777)[2:].zfill(3), "700" if dossier else "600")
    return None


_ACE = re.compile(r"^(?P<qui>.+?):(?P<droits>(?:\([^()]*\))+)$")


def analyser_icacls(texte, chemin, utilisateur):
    """Problèmes de l'ACL d'un DOSSIER d'après la sortie d'`icacls <chemin>` (pur) : liste vide = réservé à l'utilisateur.

    Attendu (installer.ps1) : héritage retiré, une seule entrée, l'utilisateur courant. Un fichier dans ce dossier hérite
    normalement (« (I) ») : cette analyse est faite pour les dossiers, pas pour leurs fichiers."""
    entrees = []
    premier = True
    for ligne in (texte or "").splitlines():
        s = ligne.strip()
        if not s:
            continue
        if premier:
            premier = False
            if chemin and s.lower().startswith(chemin.lower()):
                s = s[len(chemin):].strip()
        m = _ACE.match(s)
        if m:
            entrees.append((m.group("qui").strip(), m.group("droits")))
    if not entrees:
        return ["ACL illisible (sortie d'icacls inattendue)"]
    u = (utilisateur or "").lower()

    def est_utilisateur(qui):
        q = qui.lower()
        return bool(u) and (q == u or q.endswith("\\" + u))

    problemes = []
    autres = sorted({qui for qui, _ in entrees if not est_utilisateur(qui)})
    if autres:
        problemes.append("autres comptes autorisés : %s" % ", ".join(autres))
    if any("(I)" in droits for _, droits in entrees):
        problemes.append("héritage non retiré")
    return problemes


def _lancer_icacls(chemin):
    r = subprocess.run(["icacls", chemin], capture_output=True, timeout=20)
    brut = r.stdout or b""
    try:
        return r.returncode, brut.decode("oem")          # icacls écrit dans la page de code OEM de la console
    except (LookupError, UnicodeDecodeError):
        return r.returncode, brut.decode("utf-8", errors="replace")


def alertes_protection(chemins, nom=None, env=None, lanceur=None):
    """[(chemin, problème)] pour des DOSSIERS : sous POSIX les bits de mode, sous Windows l'ACL (icacls). Les chemins
    absents sont ignorés. `lanceur(chemin) -> (code, texte)` injectable (tests : aucun processus)."""
    s = systeme(nom)
    env = os.environ if env is None else env
    sortie = []
    for chemin in chemins:
        if not chemin or not os.path.isdir(chemin):
            continue
        if s != WINDOWS:
            a = alerte_permissions_posix(os.stat(chemin).st_mode, dossier=True)
            if a:
                sortie.append((chemin, a))
            continue
        try:
            code, texte = (lanceur or _lancer_icacls)(chemin)
        except (OSError, subprocess.SubprocessError) as e:
            sortie.append((chemin, "ACL non vérifiable (%s)" % type(e).__name__))
            continue
        if code != 0:
            sortie.append((chemin, "ACL non vérifiable (icacls : code %s)" % code))
            continue
        for p in analyser_icacls(texte, chemin, env.get("USERNAME")):
            sortie.append((chemin, p))
    return sortie


# ---------------------------------------------------------------- verrou
def mecanisme_verrou(nom=None):
    return "msvcrt" if systeme(nom) == WINDOWS else "fcntl"


class Verrou:
    """Verrou exclusif sur un fichier (créé au besoin, protégé) : `with Verrou(chemin) as pris:`.

    - non bloquant (défaut) : `pris` vaut False si un autre processus le tient ; bloquant : attend ;
    - `chemin` vide : rien n'est verrouillé, `pris` vaut True (base en mémoire) ;
    - fcntl.flock sous POSIX (comme avant), msvcrt.locking sur le premier octet sous Windows."""

    def __init__(self, chemin, bloquant=False, nom=None, pause_s=1.0):
        self.chemin = chemin
        self.bloquant = bloquant
        self.systeme = systeme(nom)
        self.mecanisme = mecanisme_verrou(self.systeme)
        self.pause_s = pause_s
        self.f = None

    def __enter__(self):
        if not self.chemin:
            return True
        self.f = open(self.chemin, "a+b")
        proteger(self.chemin, self.systeme)
        try:
            self._prendre()
        except OSError:
            self.f.close()
            self.f = None
            return False
        return True

    def __exit__(self, *a):
        if self.f:
            try:
                self._rendre()
            finally:
                self.f.close()
                self.f = None
        return False

    def _prendre(self):
        if self.mecanisme == "fcntl":
            import fcntl
            fcntl.flock(self.f, fcntl.LOCK_EX if self.bloquant else fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        import msvcrt
        self.f.seek(0)
        if not self.bloquant:
            msvcrt.locking(self.f.fileno(), msvcrt.LK_NBLCK, 1)
            return
        while True:                       # LK_LOCK abandonne après 10 essais (10 s) : on recommence jusqu'à l'obtenir
            try:
                msvcrt.locking(self.f.fileno(), msvcrt.LK_LOCK, 1)
                return
            except OSError:
                time.sleep(self.pause_s)

    def _rendre(self):
        if self.mecanisme == "fcntl":
            import fcntl
            fcntl.flock(self.f, fcntl.LOCK_UN)
            return
        import msvcrt
        self.f.seek(0)
        msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
