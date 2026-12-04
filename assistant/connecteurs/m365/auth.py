"""Authentification Microsoft 365 : configuration, jeton disque, renouvellement.

- configuration : `~/.config/m365/app.env` (TENANT_ID, CLIENT_ID), aucun secret d'application ; sous Windows
  `%APPDATA%\\m365\\` (`plateforme.dossier_m365`) ;
- jeton : `token.json` dans ce dossier (0600 sous POSIX ; ACL du dossier sous Windows), écrit de façon atomique
  (fichier temporaire + `os.replace`) ;
  mêmes champs que l'ancien `m365/m365.py` (`access_token`, `refresh_token`, `expires_at`, `scope`), donc
  les deux outils partagent le même jeton ;
- renouvellement par refresh token, sous verrou (`token.lock`, `plateforme.Verrou`) pour que deux processus (collecte et
  commande de l'agent) ne renouvellent pas en même temps ; le jeton est relu après avoir pris le verrou.

Jamais de jeton dans un message d'erreur, un log ou une valeur rendue. `droits()` ne lit que `scope` et
`expires_at`.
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

DOSSIER_CONF = plateforme.dossier_m365()
FICHIER_ENV = os.path.join(DOSSIER_CONF, "app.env")
FICHIER_JETON = os.path.join(DOSSIER_CONF, "token.json")
FICHIER_VERROU = os.path.join(DOSSIER_CONF, "token.lock")
MARGE_EXPIRATION = 120  # secondes : on renouvelle un peu avant
SCOPES_DEFAUT = ("openid profile offline_access email User.Read Calendars.Read Mail.Read Chat.Read "
                 "ChannelMessage.Read.All Channel.ReadBasic.All Team.ReadBasic.All Files.Read.All Sites.Read.All "
                 "Contacts.Read People.Read Tasks.Read Presence.Read Notes.Read Mail.Send Chat.ReadWrite "
                 "User.ReadBasic.All")
# ce que demande une connexion neuve (`assistant connexion`) : la liste fixe ci-dessus et les deux droits
# d'écriture dont l'application se sert (agenda, brouillons et mails) ; RIEN de plus : le tenant interdit le consentement
# utilisateur, un scope hors du consentement de l'administrateur bloquerait la connexion
SCOPES_CONNEXION = SCOPES_DEFAUT + " Calendars.ReadWrite Mail.ReadWrite"


class ErreurAuth(ErreurConnecteur):
    """Configuration absente, jeton absent/mort, renouvellement refusé : un login du titulaire peut être nécessaire."""


def charger_env(chemin=None):
    chemin = chemin or FICHIER_ENV
    if not os.path.exists(chemin):
        raise ErreurAuth("configuration absente : %s" % chemin)
    env = {}
    with open(chemin, encoding="utf-8") as f:
        for ligne in f:
            ligne = ligne.strip()
            if ligne and not ligne.startswith("#") and "=" in ligne:
                k, v = ligne.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    for k in ("TENANT_ID", "CLIENT_ID"):
        if not env.get(k):
            raise ErreurAuth("%s manquant dans %s" % (k, chemin))
    return env


def jeton_expire(jeton, maintenant=None):
    maintenant = time.time() if maintenant is None else maintenant
    return maintenant >= jeton.get("expires_at", 0) - MARGE_EXPIRATION


def lire_jeton(chemin=None):
    chemin = chemin or FICHIER_JETON
    if not os.path.exists(chemin):
        raise ErreurAuth("non connecté : jeton absent (%s) ; un login du titulaire est nécessaire" % chemin)
    try:
        with open(chemin, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        raise ErreurAuth("jeton illisible (%s)" % chemin)


def ecrire_jeton(jeton, chemin=None):
    chemin = chemin or FICHIER_JETON
    dossier = os.path.dirname(chemin)
    os.makedirs(dossier, mode=0o700, exist_ok=True)
    ancien = os.umask(0o077)
    try:
        tmp = chemin + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(jeton, f)
        plateforme.proteger(tmp)
        os.replace(tmp, chemin)
    finally:
        os.umask(ancien)


def jeton_depuis_reponse(r, ancien=None):
    """Jeton disque à partir d'une réponse OAuth ; garde l'ancien refresh token / scope si absents."""
    ancien = ancien or {}
    return {
        "access_token": r["access_token"],
        "refresh_token": r.get("refresh_token") or ancien.get("refresh_token"),
        "expires_at": time.time() + int(r.get("expires_in", 3600)),
        "scope": r.get("scope") or ancien.get("scope", ""),
    }


def _poster_oauth(url, donnees):
    """(statut, json). N'écrit jamais les données (elles contiennent le refresh token)."""
    corps = urllib.parse.urlencode(donnees).encode()
    req = urllib.request.Request(url, data=corps, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            brut, statut = r.read(), r.status
    except urllib.error.HTTPError as e:
        brut, statut = e.read(), e.code
    except urllib.error.URLError as e:
        raise ErreurAuth("réseau : %s" % e.reason)
    try:
        return statut, json.loads(brut.decode() or "{}")
    except ValueError:
        return statut, {"error": "réponse non JSON (HTTP %d)" % statut}


def message_erreur_oauth(payload):
    """Texte lisible d'une erreur OAuth, sans jamais citer de jeton."""
    err = payload.get("error")
    if isinstance(err, dict):
        return "%s : %s" % (err.get("code", "erreur"), err.get("message", ""))
    desc = (payload.get("error_description") or "").split("\r\n")[0].split("\n")[0]
    return "%s (%s)" % (err, desc) if desc else str(err)


def renouveler(jeton, poster=_poster_oauth):
    env = charger_env()
    if not jeton.get("refresh_token"):
        raise ErreurAuth("jeton expiré sans refresh token ; un login du titulaire est nécessaire")
    url = "https://login.microsoftonline.com/%s/oauth2/v2.0/token" % env["TENANT_ID"]
    statut, r = poster(url, {
        "grant_type": "refresh_token", "client_id": env["CLIENT_ID"],
        "refresh_token": jeton["refresh_token"], "scope": jeton.get("scope") or SCOPES_DEFAUT})
    if statut != 200:
        raise ErreurAuth("renouvellement refusé (%s) ; un login du titulaire est peut-être nécessaire"
                         % message_erreur_oauth(r), statut=statut)
    return jeton_depuis_reponse(r, jeton)


def jeton_acces(forcer=False):
    """Le jeton d'accès valable (renouvelé si besoin). `forcer` : renouveler même s'il paraît valable (après un 401)."""
    jeton = lire_jeton()
    if not forcer and not jeton_expire(jeton):
        return jeton["access_token"]
    os.makedirs(DOSSIER_CONF, mode=0o700, exist_ok=True)
    with plateforme.Verrou(FICHIER_VERROU, bloquant=True):
        actuel = lire_jeton()
        # un autre processus a peut-être renouvelé pendant l'attente du verrou
        if actuel.get("access_token") != jeton.get("access_token") and not jeton_expire(actuel):
            return actuel["access_token"]
        nouveau = renouveler(actuel)
        ecrire_jeton(nouveau)
        return nouveau["access_token"]


def _iso_utc(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _scope_court(s):
    """'https://graph.microsoft.com/Mail.Read' -> 'Mail.Read'."""
    return s.rsplit("/", 1)[-1]


def droits(chemin=None, maintenant=None):
    """{"valide","expire_le","scopes","erreur"} d'après le jeton disque. Ne rend ni ne journalise le jeton.

    `valide` : le jeton se lit ET (l'accès n'est pas expiré OU un refresh token permet de le renouveler).
    `expire_le` : expiration du jeton d'ACCÈS (UTC ISO) ; il se renouvelle seul tant que `valide`.
    `scopes` : champ `scope` du jeton, noms courts, triés (c'est la vérité des droits, pas la constante du code).
    """
    try:
        jeton = lire_jeton(chemin)
    except ErreurAuth as e:
        return {"valide": False, "expire_le": None, "scopes": [], "erreur": str(e)}
    scopes = sorted({_scope_court(s) for s in (jeton.get("scope") or "").split()})
    exp = jeton.get("expires_at")
    expire_le = _iso_utc(exp) if isinstance(exp, (int, float)) else None
    renouvelable = bool(jeton.get("refresh_token"))
    valide = bool(jeton.get("access_token")) and (not jeton_expire(jeton, maintenant) or renouvelable)
    erreur = None
    if not valide:
        erreur = "jeton expiré sans refresh token" if jeton.get("access_token") else "jeton vide"
    return {"valide": valide, "expire_le": expire_le, "scopes": scopes, "erreur": erreur}
