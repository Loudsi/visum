"""HTTP de l'API Gmail REST : appels, erreurs lisibles, reprise modérée (bibliothèque standard).

- lecture (GET) : 429 / 5xx rejoués au plus `TENTATIVES` fois ;
- écriture (POST, DELETE) : JAMAIS rejouée. Délai dépassé, coupure ou 5xx = `ErreurEnvoiIncertain` ;
- une 401 renouvelle le jeton UNE fois (rien n'a été traité) ;
- jamais de jeton dans un message.
"""
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from . import auth
from ..base import ErreurConnecteur, ErreurEnvoiIncertain

RACINE = "https://gmail.googleapis.com/gmail/v1/users/me"
TENTATIVES = 3
ATTENTE_MAX = 10.0
DELAI = 30

STATS = {"appels": 0, "par_statut": {}, "retry_after_max": 0.0, "attente_s": 0.0}


class ErreurGmail(ErreurConnecteur):
    """Réponse d'erreur de Gmail (ou réseau). `statut` = HTTP (None si réseau)."""


def reinitialiser_statistiques():
    STATS.update({"appels": 0, "par_statut": {}, "retry_after_max": 0.0, "attente_s": 0.0})


def statistiques():
    return {"appels": STATS["appels"], "par_statut": dict(STATS["par_statut"]), "http_429": STATS["par_statut"].get(429, 0),
            "retry_after_max_s": STATS["retry_after_max"], "attente_s": round(STATS["attente_s"], 1)}


def quoter(identifiant):
    return urllib.parse.quote(str(identifiant), safe="")


def _ouvrir(methode, url, entetes, corps):
    """(statut, entêtes, octets). Remplacé par un double dans les tests."""
    req = urllib.request.Request(url, data=corps, method=methode, headers=entetes)
    try:
        with urllib.request.urlopen(req, timeout=DELAI) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()
    except urllib.error.URLError as e:
        err = ErreurGmail("réseau : %s" % e.reason)
        err.avant_envoi = isinstance(e.reason, (ConnectionRefusedError, socket.gaierror))
        raise err
    except (TimeoutError, socket.timeout, ConnectionError):
        raise ErreurGmail("réseau : délai dépassé ou connexion coupée")


def _erreur(statut, reponse, service="Gmail"):
    err = reponse.get("error") if isinstance(reponse, dict) else None
    texte = (err.get("message") or "")[:200] if isinstance(err, dict) else ""
    return "%s HTTP %d%s" % (service, statut, " : " + texte if texte else "")


def _limite(statut, reponse):
    """Google limite aussi par un 403 « rateLimitExceeded » : compté comme un 429."""
    if statut == 403 and isinstance(reponse, dict):
        raisons = [e.get("reason") for e in (reponse.get("error") or {}).get("errors") or []]
        if {"rateLimitExceeded", "userRateLimitExceeded"} & set(raisons):
            return 429
    return statut


def appeler(methode, chemin, params=None, corps=None, dormir=time.sleep, racine=RACINE, service="Gmail"):
    """JSON de la réponse (2xx). Lève ErreurGmail, ou ErreurEnvoiIncertain pour une écriture dont on ne sait rien."""
    url = racine + chemin + ("?" + urllib.parse.urlencode(params, doseq=True) if params else "")
    donnees = json.dumps(corps).encode() if corps is not None else None
    lecture, renouvele, essai = methode == "GET", False, 0
    while True:
        entetes = {"Authorization": "Bearer " + auth.jeton_acces(), "Accept": "application/json"}
        if donnees is not None:
            entetes["Content-Type"] = "application/json"
        try:
            statut, rep_entetes, brut = _ouvrir(methode, url, entetes, donnees)
        except ErreurGmail as e:
            if not lecture and not getattr(e, "avant_envoi", False):
                raise ErreurEnvoiIncertain("envoi incertain (%s) : vérifier dans %s avant de réessayer" % (e, service)) from e
            raise
        try:
            reponse = json.loads(brut.decode() or "{}") if brut else {}
        except ValueError:
            reponse = None
        if statut == 401 and not renouvele:
            renouvele = True
            auth.jeton_acces(forcer=True)
            continue
        statut = _limite(statut, reponse)
        STATS["appels"] += 1
        STATS["par_statut"][statut] = STATS["par_statut"].get(statut, 0) + 1
        if lecture and statut in (429, 500, 502, 503, 504):
            try:
                demande = float(rep_entetes.get("Retry-After"))
                STATS["retry_after_max"] = max(STATS["retry_after_max"], demande)
            except (TypeError, ValueError):
                demande = 1.5 * (2 ** essai)
            if essai < TENTATIVES - 1 and demande <= ATTENTE_MAX:
                essai += 1
                STATS["attente_s"] += demande
                dormir(demande)
                continue
        if not lecture and statut >= 500:
            raise ErreurEnvoiIncertain("envoi incertain (HTTP %d) : vérifier dans %s avant de réessayer" % (statut, service),
                                       statut=statut)
        if statut >= 300:
            raise ErreurGmail(_erreur(statut, reponse, service), statut=statut)
        if reponse is None:
            if not lecture:
                raise ErreurEnvoiIncertain("réponse illisible à une écriture : vérifier dans %s" % service)
            raise ErreurGmail("réponse non JSON", statut=statut)
        return statut, reponse


def obtenir(chemin, racine=RACINE, service="Gmail", **params):
    return appeler("GET", chemin, params=params or None, racine=racine, service=service)[1]
