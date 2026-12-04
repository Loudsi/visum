"""Adaptateur des embeddings (lot N15) : `embarquer(textes, genre)` -> vecteurs normalisés (array('f')).

Le programme principal reste stdlib seulement. L'inférence tourne dans un PROCESSUS ENFANT ÉPHÉMÈRE lancé avec le python
du venv de la recherche (`embeddings_travailleur.py`, JSON lignes sur stdin / stdout), sous `nice`, 2 threads, et se
termine à la fermeture de `Moteur`. Aucun service permanent, aucun port. Le lanceur est injectable (tests : un faux
processus ; autre moteur : un autre lanceur respectant le même protocole).
Si le venv ou le modèle manquent : `NonInstalle` (« recherche non installée : `assistant recherche installer` »).
Linux et macOS seulement. Sous Windows (pas de `nice`, pas de `select` sur un tube, venv sans `bin/`), la
recherche est coupée par défaut (`[recherche] actif = 0`), `recherche installer` refuse et le moteur se dit non installé.
"""
import json
import os
import select
import subprocess
import sys
import time

from . import plateforme
from .noyau import recherche as rch

MESSAGE_NON_INSTALLE = "recherche non installée : `assistant recherche installer`"
TRAVAILLEUR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "embeddings_travailleur.py")
FICHIER_MODELE, FICHIER_TOKENIZER = "model_quantized.onnx", "tokenizer.json"


def refus_systeme(systeme=None):
    """Raison du refus de la recherche sémantique sur ce système (simulable), ou None s'il est pris en charge."""
    if plateforme.systeme(systeme) == plateforme.WINDOWS:
        return ("recherche sémantique non prise en charge sous Windows (Linux et macOS seulement) : "
                "la recherche par mots exacts reste disponible")
    return None


def exiger_systeme_pris_en_charge(systeme=None):
    """ErreurUsage sous Windows (avant toute création de venv ou tout téléchargement)."""
    raison = refus_systeme(systeme)
    if raison:
        from .erreurs import ErreurUsage
        raise ErreurUsage(raison)


class ErreurMoteur(Exception):
    """Le moteur n'a pas répondu : l'indexation est reportée, jamais bloquante."""


class NonInstalle(ErreurMoteur):
    pass


class Reglages:
    """Réglages du moteur (section [recherche] de assistant.ini, avec défauts)."""

    def __init__(self, conf=None, systeme=None):
        self.systeme = plateforme.systeme(systeme)

        def lire(cle, defaut):
            try:
                return conf.get("recherche", cle)
            except Exception:                                     # noqa: BLE001 : pas de config => défauts
                return defaut
        self.venv = os.path.expanduser(lire("venv", "~/.local/share/assistant/venv"))
        self.dossier_modeles = os.path.expanduser(lire("modeles", "~/.local/share/assistant/modeles"))
        self.modele = lire("modele", rch.MODELE_DEFAUT)
        self.threads = int(lire("threads", "2"))
        self.nice = int(lire("nice", "15"))
        self.lot = int(lire("lot", "8"))
        self.pause_ms = int(lire("pause_ms", "100"))
        self.budget_passe_s = float(lire("budget_passe_s", "20"))
        self.timeout_s = float(lire("timeout_s", "120"))
        self.actif = lire("actif", "0" if refus_systeme(self.systeme) else "1") not in ("0", "non", "false")

    @property
    def python(self):
        return os.path.join(self.venv, "bin", "python")

    @property
    def dossier_modele(self):
        return os.path.join(self.dossier_modeles, self.modele)


def verifier_installation(r):
    """Liste de ce qui manque (vide = installé). Pur sur le disque, aucun chargement de modèle."""
    raison = refus_systeme(getattr(r, "systeme", None))
    if raison:
        return [raison]
    manque = []
    if not os.path.exists(r.python):
        manque.append("venv (%s)" % r.venv)
    for f in (FICHIER_MODELE, FICHIER_TOKENIZER):
        if not os.path.exists(os.path.join(r.dossier_modele, f)):
            manque.append("modèle (%s)" % os.path.join(r.dossier_modele, f))
    return manque


def commande_travailleur(r):
    return ["nice", "-n", str(r.nice), r.python, "-I", TRAVAILLEUR, "--modele", r.dossier_modele,
            "--threads", str(r.threads)]


# ---------------------------------------------------------------- protocole (pur)
def ligne_lot(textes):
    return json.dumps({"textes": list(textes)}, ensure_ascii=False) + "\n"


def analyser_reponse(ligne, attendu=None):
    """Ligne du travailleur -> liste d'array('f') normalisés. Lève ErreurMoteur sur toute anomalie."""
    try:
        d = json.loads(ligne)
    except (TypeError, ValueError):
        raise ErreurMoteur("réponse du moteur illisible")
    if not isinstance(d, dict):
        raise ErreurMoteur("réponse du moteur inattendue")
    if d.get("erreur"):
        raise ErreurMoteur("moteur : %s" % str(d["erreur"])[:300])
    vecs = d.get("vecteurs")
    if not isinstance(vecs, list) or (attendu is not None and len(vecs) != attendu):
        raise ErreurMoteur("nombre de vecteurs inattendu")
    try:
        sortie = [rch.normaliser(v) for v in vecs]
    except (TypeError, ValueError):
        raise ErreurMoteur("vecteurs non numériques")
    if not sortie or any(len(v) != len(sortie[0]) or len(v) == 0 for v in sortie):
        raise ErreurMoteur("dimensions incohérentes")
    return sortie


# ---------------------------------------------------------------- processus réel
class ProcessusReel:
    """Processus enfant avec lecture à délai (select + tampon)."""

    def __init__(self, commande, env=None):
        self.p = subprocess.Popen(commande, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  env=env)
        self.tampon = b""

    def ecrire(self, ligne):
        self.p.stdin.write(ligne.encode("utf-8"))
        self.p.stdin.flush()

    def lire(self, timeout):
        fin = time.monotonic() + timeout
        fd = self.p.stdout.fileno()
        while b"\n" not in self.tampon:
            reste = fin - time.monotonic()
            if reste <= 0:
                raise ErreurMoteur("moteur : délai dépassé (%ds)" % timeout)
            if not select.select([fd], [], [], reste)[0]:
                continue
            morceau = os.read(fd, 1 << 20)
            if not morceau:
                raise ErreurMoteur("moteur : processus terminé sans réponse")
            self.tampon += morceau
        ligne, _, self.tampon = self.tampon.partition(b"\n")
        return ligne.decode("utf-8")

    def fermer(self):
        try:
            self.p.stdin.close()
        except Exception:                                         # noqa: BLE001
            pass
        try:
            self.p.wait(timeout=10)
        except Exception:                                         # noqa: BLE001
            self.p.kill()
            self.p.wait()

    def rss_ko(self):
        try:
            with open("/proc/%d/status" % self.p.pid) as f:
                for l in f:
                    if l.startswith("VmHWM:"):
                        return int(l.split()[1])
        except OSError:
            pass
        return None


def lanceur_reel(commande, env):
    return ProcessusReel(commande, env)


class Moteur:
    """Processus enfant ouvert le temps d'un travail : `with Moteur(reglages) as m: m.embarquer(textes, 'document')`.
    `lanceur(commande, env)` injectable (tests) ; `verifier` False : pas de contrôle du disque (tests)."""

    def __init__(self, reglages, lanceur=None, verifier=True):
        self.r = reglages
        self.lanceur = lanceur or lanceur_reel
        self.verifier = verifier
        self.proc = None
        self.dim = None

    def __enter__(self):
        if self.verifier:
            manque = verifier_installation(self.r)
            if manque:
                raise NonInstalle("%s (manque : %s)" % (MESSAGE_NON_INSTALLE, "; ".join(manque)))
        env = dict(os.environ, OMP_NUM_THREADS=str(self.r.threads), PYTHONDONTWRITEBYTECODE="1")
        try:
            self.proc = self.lanceur(commande_travailleur(self.r), env)
            pret = json.loads(self.proc.lire(self.r.timeout_s))
        except ErreurMoteur:
            self.fermer()
            raise
        except (OSError, ValueError) as e:
            self.fermer()
            raise ErreurMoteur("moteur : lancement impossible (%s)" % type(e).__name__)
        if not pret.get("pret"):
            self.fermer()
            raise ErreurMoteur("moteur : %s" % str(pret.get("erreur") or "refus de démarrer")[:300])
        self.dim = pret.get("dim")
        return self

    def embarquer(self, textes, genre):
        """Vecteurs (array('f') normalisés) des textes ; le préfixe de tâche du modèle est posé ici."""
        if not textes:
            return []
        pre = rch.prefixe(self.r.modele, genre)
        try:
            self.proc.ecrire(ligne_lot([pre + t for t in textes]))
            return analyser_reponse(self.proc.lire(self.r.timeout_s), len(textes))
        except OSError as e:
            raise ErreurMoteur("moteur : écriture impossible (%s)" % type(e).__name__)

    def fermer(self):
        if self.proc is not None:
            self.proc.fermer()
            self.proc = None

    def __exit__(self, *a):
        self.fermer()


def embarquer(textes, genre, reglages=None, lanceur=None, verifier=True):
    """Une fois : ouvre le moteur, embarque, ferme. Pour plusieurs lots, utiliser `Moteur` (un seul démarrage)."""
    with Moteur(reglages or Reglages(), lanceur, verifier) as m:
        return m.embarquer(textes, genre)
