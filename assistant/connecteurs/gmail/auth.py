"""Authentification Google (OAuth 2.0, application « de bureau ») : configuration, jeton disque, renouvellement.

Tout vit HORS du dépôt, dans `~/.config/assistant/gmail/` (`ASSISTANT_GMAIL_DIR` pour un autre dossier) :
- `app.env` : CLIENT_ID et CLIENT_SECRET du client OAuth du titulaire ; `ENVOI=brouillon` (défaut) ou `direct` ;
- `token.json` (0600) : access_token, refresh_token, expires_at, scope ; écrit de façon atomique ;
- `token.lock` : un seul renouvellement à la fois.

Jamais de jeton ni de secret client dans un message d'erreur, un log ou une valeur rendue.
"""
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from ... import plateforme
from ..base import ErreurConnecteur

URL_JETON = "https://oauth2.googleapis.com/token"
# lecture + brouillons/envoi (`gmail.compose`) + agendas Google (`calendar`)
SCOPE_CALENDAR = "https://www.googleapis.com/auth/calendar"
SCOPES = (
    "https://www.googleapis.com/auth/gmail.readonly",
    "https://www.googleapis.com/auth/gmail.compose",
    SCOPE_CALENDAR,
)
MARGE_EXPIRATION = 120

DOSSIER = None      # remplaçable (tests) ; None : calculé à chaque appel


class ErreurAuth(ErreurConnecteur):
    """Configuration absente, jeton absent ou mort, renouvellement refusé : une connexion du titulaire est nécessaire."""


def dossier():
    return DOSSIER or os.environ.get("ASSISTANT_GMAIL_DIR") or os.path.join(plateforme.dossiers()["conf"], "gmail")


def fichier_env():
    return os.path.join(dossier(), "app.env")


def fichier_jeton():
    return os.path.join(dossier(), "token.json")


def lire_env(chemin=None):
    """`app.env` -> dict (vide s'il n'existe pas)."""
    env = {}
    try:
        with open(chemin or fichier_env(), encoding="utf-8") as f:
            for ligne in f:
                ligne = ligne.strip()
                if ligne and not ligne.startswith("#") and "=" in ligne:
                    k, v = ligne.split("=", 1)
                    env[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return env


def charger_env(chemin=None):
    chemin = chemin or fichier_env()
    env = lire_env(chemin)
    for k in ("CLIENT_ID", "CLIENT_SECRET"):
        if not env.get(k):
            raise ErreurAuth("%s manquant dans %s (voir docs/CONNECTEUR_GMAIL.md)" % (k, chemin))
    return env


def envoi_direct():
    """Vrai SEULEMENT si `app.env` dit `ENVOI=direct`. Tout le reste (absent, faute de frappe) : mode brouillon."""
    try:
        return lire_env().get("ENVOI", "").strip().lower() == "direct"
    except (OSError, UnicodeError):
        return False


def jeton_expire(jeton, maintenant=None):
    maintenant = time.time() if maintenant is None else maintenant
    return maintenant >= jeton.get("expires_at", 0) - MARGE_EXPIRATION


def lire_jeton():
    chemin = fichier_jeton()
    if not os.path.exists(chemin):
        raise ErreurAuth("non connecté : jeton absent (%s) ; lancer `assistant connexion`" % chemin)
    try:
        with open(chemin, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        raise ErreurAuth("jeton illisible (%s)" % chemin)


def ecrire_jeton(jeton):
    os.makedirs(dossier(), mode=0o700, exist_ok=True)
    chemin = fichier_jeton()
    tmp = chemin + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(jeton, f)
    plateforme.proteger(tmp)
    os.replace(tmp, chemin)


def jeton_depuis_reponse(r, ancien=None):
    ancien = ancien or {}
    return {"access_token": r["access_token"], "refresh_token": r.get("refresh_token") or ancien.get("refresh_token"),
            "expires_at": time.time() + int(r.get("expires_in", 3600)), "scope": r.get("scope") or ancien.get("scope", "")}


def poster_oauth(url, donnees):
    """(statut, json). N'écrit jamais les données (elles portent le secret et le refresh token)."""
    req = urllib.request.Request(url, data=urllib.parse.urlencode(donnees).encode(), method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            brut, statut = r.read(), r.status
    except urllib.error.HTTPError as e:
        brut, statut = e.read(), e.code
    except urllib.error.URLError as e:
        raise ErreurAuth("réseau : %s" % e.reason)
    except TimeoutError:
        raise ErreurAuth("réseau : délai dépassé")
    try:
        return statut, json.loads(brut.decode() or "{}")
    except ValueError:
        return statut, {"error": "réponse non JSON (HTTP %d)" % statut}


def message_erreur_oauth(payload):
    desc = (payload.get("error_description") or "").split("\n")[0].strip()
    return "%s (%s)" % (payload.get("error"), desc) if desc else str(payload.get("error"))


def renouveler(jeton, poster=None):
    env = charger_env()
    if not jeton.get("refresh_token"):
        raise ErreurAuth("jeton expiré sans refresh token ; relancer `assistant connexion`")
    statut, r = (poster or poster_oauth)(URL_JETON, {
        "grant_type": "refresh_token", "client_id": env["CLIENT_ID"], "client_secret": env["CLIENT_SECRET"],
        "refresh_token": jeton["refresh_token"]})
    if statut != 200 or not r.get("access_token"):
        raise ErreurAuth("renouvellement refusé (%s) ; relancer `assistant connexion`" % message_erreur_oauth(r),
                         statut=statut)
    return jeton_depuis_reponse(r, jeton)


def jeton_acces(forcer=False):
    jeton = lire_jeton()
    if not forcer and not jeton_expire(jeton):
        return jeton["access_token"]
    with plateforme.Verrou(os.path.join(dossier(), "token.lock"), bloquant=True):
        actuel = lire_jeton()
        if actuel.get("access_token") != jeton.get("access_token") and not jeton_expire(actuel):
            return actuel["access_token"]       # un autre processus l'a renouvelé pendant l'attente
        nouveau = renouveler(actuel)
        ecrire_jeton(nouveau)
        return nouveau["access_token"]


def a_scope_agenda(jeton=None):
    """Vrai si le jeton porte le droit Google Calendar (`calendar` ou `calendar.events`)."""
    if jeton is None:
        try:
            jeton = lire_jeton()
        except ErreurAuth:
            return False
    bruts = (jeton.get("scope") or "").split()
    courts = {s.rsplit("/", 1)[-1] for s in bruts}
    return SCOPE_CALENDAR in bruts or bool({"calendar", "calendar.events"} & courts)


def droits(maintenant=None):
    """{"valide","expire_le","scopes","erreur","agenda_actif",...} d'après le jeton disque, sans jamais le rendre."""
    try:
        jeton = lire_jeton()
    except ErreurAuth as e:
        return {"valide": False, "expire_le": None, "scopes": [], "agenda_actif": False, "erreur": str(e)}
    scopes = sorted({s.rsplit("/", 1)[-1] for s in (jeton.get("scope") or "").split()})
    exp = jeton.get("expires_at")
    expire_le = datetime.fromtimestamp(exp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ") \
        if isinstance(exp, (int, float)) else None
    valide = bool(jeton.get("access_token")) and (not jeton_expire(jeton, maintenant) or bool(jeton.get("refresh_token")))
    agenda_ok = a_scope_agenda(jeton)
    res = {"valide": valide, "expire_le": expire_le, "scopes": scopes, "agenda_actif": agenda_ok,
           "erreur": None if valide else "jeton expiré sans refresh token"}
    if valide and not agenda_ok:
        res["avertissement"] = ("scope Google Calendar absent du jeton existant : mails actifs, "
                                "relancer `visum connexion` pour synchroniser les agendas Google")
    return res
