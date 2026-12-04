"""HTTP Microsoft Graph : appels, pagination, erreurs lisibles, reprise modérée.

- `obtenir(chemin_ou_url, en_tetes=None)` -> JSON ; `pages(url, max_pages)` -> (éléments, reste_une_page_suivante) ;
  `poster(chemin, corps)` -> (statut, JSON).
- Reprise : GET : 429 et 5xx (502/503/504), au plus `TENTATIVES` essais, attente = `Retry-After` (plafonnée) sinon
  recul exponentiel court. POST/PATCH (écritures) : JAMAIS rejoués sur 5xx ni sur délai dépassé (un message a pu partir :
  `ErreurEnvoiIncertain`) ; seulement sur 429 (`Retry-After`, rien n'a été traité). Une 401 renouvelle le jeton UNE fois
  puis réessaie. Les 4xx autres ne se rejouent pas.
- Les erreurs deviennent `ErreurGraph` (statut + code Graph + message), jamais avec un jeton.
- Les URL de requête sont écrites telles quelles (`$expand=lastMessagePreview,members&$top=50`) : l'encodage
  de `$` et des virgules a cassé des appels sur ce tenant (cf. piège du `$select` sur `/me/chats`).
"""
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

from . import auth
from ..base import ErreurConnecteur, ErreurEnvoiIncertain  # noqa: F401 (réexportée)

RACINE = "https://graph.microsoft.com/v1.0"
TENTATIVES = 3
ATTENTE_MAX = 20.0  # secondes, plafond d'un Retry-After
ATTENTE_429_LECTURE_MAX = 10.0  # une lecture ne patiente que pour un Retry-After court, UNE fois ; sinon on cède

# Mesure des appels du processus : nombre d'appels HTTP, par statut, 429 et plus long Retry-After vu.
STATS = {"appels": 0, "par_statut": {}, "retry_after_max": 0.0, "attente_s": 0.0}


def reinitialiser_statistiques():
    STATS.update({"appels": 0, "par_statut": {}, "retry_after_max": 0.0, "attente_s": 0.0})


def statistiques():
    """Copie des compteurs d'appels depuis la dernière réinitialisation (pur, aucun contenu de message)."""
    return {"appels": STATS["appels"], "par_statut": dict(STATS["par_statut"]), "http_429": STATS["par_statut"].get(429, 0),
            "retry_after_max_s": STATS["retry_after_max"], "attente_s": round(STATS["attente_s"], 1)}


def lire_retry_after(entetes):
    """Secondes demandées par l'en-tête de reprise (nombre), ou None (pur)."""
    try:
        return float(entetes.get("Retry-After") or entetes.get("retry-after"))
    except (TypeError, ValueError, AttributeError):
        return None
DELAI = 30


class ErreurGraph(ErreurConnecteur):
    """Réponse d'erreur de Graph (ou réseau). `statut` = HTTP (None si réseau), `code` = code Graph."""


def message_erreur(statut, payload):
    err = (payload or {}).get("error")
    if isinstance(err, dict):
        return "Graph HTTP %d : %s : %s" % (statut, err.get("code", "erreur"), (err.get("message") or "")[:200])
    return "Graph HTTP %d" % statut


def _url(chemin):
    return chemin if chemin.startswith("http") else RACINE + chemin


def urllib_quote(valeur):
    """Une valeur de filtre OData dans une URL (tout encodé sauf le quote simple, que Graph attend tel quel)."""
    return urllib.parse.quote(valeur, safe="'")


def quoter(identifiant):
    """Un id Graph dans un chemin (`19:...@unq.gbl.spaces`, ids de mails en base64 avec `=`, `-`, `_`)."""
    return urllib.parse.quote(identifiant, safe=":@")


def _ouvrir(methode, url, entetes, corps):
    """(statut, entêtes de réponse, octets). Remplaçable en test."""
    req = urllib.request.Request(url, data=corps, method=methode, headers=entetes)
    try:
        with urllib.request.urlopen(req, timeout=DELAI) as r:
            return r.status, dict(r.headers), r.read()
    except urllib.error.HTTPError as e:
        return e.code, dict(e.headers or {}), e.read()
    except urllib.error.URLError as e:
        err = ErreurGraph("réseau : %s" % e.reason)
        # connexion refusée / résolution DNS en échec : la requête n'a pas pu partir
        err.avant_envoi = isinstance(e.reason, (ConnectionRefusedError, socket.gaierror))
        raise err
    except (TimeoutError, socket.timeout):
        raise ErreurGraph("réseau : délai dépassé")


def attente_reprise(statut, entetes, essai, methode="GET"):
    """Secondes à attendre avant de rejouer, ou None si on ne rejoue pas ce statut. Une écriture (hors GET) ne se
    rejoue que sur 429 : sur 5xx le message a pu partir."""
    if statut not in ((429, 500, 502, 503, 504) if methode == "GET" else (429,)):
        return None
    ra = lire_retry_after(entetes)
    return min(ra if ra is not None else 1.5 * (2 ** essai), ATTENTE_MAX)


def appeler(methode, chemin, corps=None, en_tetes=None, dormir=time.sleep, ouvrir=None):
    """(statut, JSON) ; ne lève PAS sur 4xx/5xx (voir `obtenir` / `poster` pour lever)."""
    ouvrir = ouvrir or _ouvrir
    url = _url(chemin)
    donnees = json.dumps(corps).encode() if corps is not None else None
    renouvele = False
    essai = 0
    while True:
        entetes = {"Authorization": "Bearer " + auth.jeton_acces(),
                   "Accept": "application/json"}
        if donnees is not None:
            entetes["Content-Type"] = "application/json"
        entetes.update(en_tetes or {})
        try:
            statut, rep_entetes, brut = ouvrir(methode, url, entetes, donnees)
        except ErreurGraph as e:
            if methode != "GET" and not getattr(e, "avant_envoi", False):
                raise ErreurEnvoiIncertain("envoi incertain (%s) : vérifier côté Microsoft 365 avant de réessayer"
                                           % e) from e
            raise
        if statut == 401 and not renouvele:
            renouvele = True
            auth.jeton_acces(forcer=True)
            continue
        STATS["appels"] += 1
        STATS["par_statut"][statut] = STATS["par_statut"].get(statut, 0) + 1
        ra = lire_retry_after(rep_entetes) if statut == 429 else None
        if ra is not None:
            STATS["retry_after_max"] = max(STATS["retry_after_max"], ra)
        pause = attente_reprise(statut, rep_entetes, essai, methode)
        if statut == 429 and methode == "GET" and pause is not None and (essai >= 1 or pause > ATTENTE_429_LECTURE_MAX):
            pause = None        # une lecture n'insiste pas sous limitation (la passe recule, voir collecte)
        if pause is not None and essai < TENTATIVES - 1:
            essai += 1
            STATS["attente_s"] += pause
            dormir(pause)
            continue
        try:
            return statut, (json.loads(brut.decode() or "{}") if brut else {})
        except ValueError:
            return statut, {"error": {"code": "nonJSON", "message": "réponse non JSON"}}


def obtenir(chemin, en_tetes=None, **kw):
    statut, r = appeler("GET", chemin, en_tetes=en_tetes, **kw)
    if statut != 200:
        err = (r.get("error") or {}) if isinstance(r, dict) else {}
        raise ErreurGraph(message_erreur(statut, r), statut=statut,
                          code=err.get("code") if isinstance(err, dict) else None)
    return r


def pages(chemin, max_pages=30, en_tetes=None, **kw):
    """Suit `@odata.nextLink`. Rend (éléments, tronque) ; `tronque` vrai si `max_pages` atteint avec une suite."""
    url, elements, n = chemin, [], 0
    while url and n < max_pages:
        r = obtenir(url, en_tetes=en_tetes, **kw)
        elements += r.get("value", [])
        url = r.get("@odata.nextLink")
        n += 1
    return elements, bool(url)


def ecrire(methode, chemin, corps=None, **kw):
    """ÉCRITURE (POST, PATCH, DELETE). (statut, JSON) ; lève ErreurGraph si statut >= 300. JAMAIS rejouée sur 5xx ni délai
    dépassé (`ErreurEnvoiIncertain`) ; seulement sur 429 (voir `appeler`)."""
    statut, r = appeler(methode, chemin, corps=corps, **kw)
    if statut >= 500:
        raise ErreurEnvoiIncertain("envoi incertain (HTTP %d) : vérifier côté Microsoft 365 avant de réessayer" % statut,
                                   statut=statut)
    if statut >= 300:
        err = (r.get("error") or {}) if isinstance(r, dict) else {}
        raise ErreurGraph(message_erreur(statut, r), statut=statut,
                          code=err.get("code") if isinstance(err, dict) else None)
    return statut, r


def televerser_morceau(url, octets, debut, fin, total, ouvrir=None, entetes_fn=None):
    """ÉCRITURE : `PUT` d'un morceau de pièce vers l'`uploadUrl` d'une session d'envoi. Aucun jeton dans l'en-tête
    (l'URL est déjà autorisée), AUCUNE reprise : un échec est rendu tel quel (le brouillon est alors supprimé par l'appelant).
    Rend (statut, JSON) ; lève ErreurGraph hors 200 / 201 / 202."""
    from . import analyse
    ouvrir = ouvrir or _ouvrir
    entetes = (entetes_fn or analyse.entetes_morceau)(debut, fin, total)
    statut, _, brut = ouvrir("PUT", url, entetes, octets[debut:fin + 1])
    STATS["appels"] += 1
    STATS["par_statut"][statut] = STATS["par_statut"].get(statut, 0) + 1
    try:
        reponse = json.loads(brut.decode() or "{}") if brut else {}
    except ValueError:
        reponse = {}
    if statut not in (200, 201, 202):
        raise ErreurGraph(message_erreur(statut, reponse), statut=statut)
    return statut, reponse


def telecharger_octets(url, max_octets, ouvrir=None):
    """LECTURE : `GET` d'une URL de téléchargement PRÉ-AUTHENTIFIÉE (driveItem) ; aucun jeton dans l'en-tête, aucune
    reprise. Rend les octets ; lève ErreurGraph si le statut n'est pas 200 ou si le fichier dépasse `max_octets`."""
    ouvrir = ouvrir or _ouvrir
    statut, entetes, brut = ouvrir("GET", url, {"Accept": "*/*"}, None)
    STATS["appels"] += 1
    STATS["par_statut"][statut] = STATS["par_statut"].get(statut, 0) + 1
    if statut != 200:
        raise ErreurGraph("téléchargement du fichier refusé (HTTP %d)" % statut, statut=statut)
    if len(brut or b"") > max_octets:
        raise ErreurGraph("fichier de %d octets : au-delà de la limite de lecture (%d)" % (len(brut), max_octets))
    return brut or b""


def lire_octets(chemin, max_octets, ouvrir=None):
    """LECTURE : `GET` authentifié d'un contenu BRUT de Graph (image collée Teams :
    `…/hostedContents/{id}/$value` rend des octets, pas du JSON). Aucune reprise (comme `telecharger_octets`), le jeton
    du titulaire est envoyé (droits `Chat.Read` déjà accordés). Rend (octets, Content-Type de la réponse) ; lève
    ErreurGraph si le statut n'est pas 200 ou si le contenu dépasse `max_octets`."""
    ouvrir = ouvrir or _ouvrir
    entetes = {"Authorization": "Bearer " + auth.jeton_acces(), "Accept": "*/*"}
    statut, rep, brut = ouvrir("GET", _url(chemin), entetes, None)
    STATS["appels"] += 1
    STATS["par_statut"][statut] = STATS["par_statut"].get(statut, 0) + 1
    if statut != 200:
        raise ErreurGraph("lecture du contenu refusée (HTTP %d)" % statut, statut=statut)
    if len(brut or b"") > max_octets:
        raise ErreurGraph("contenu de %d octets : au-delà de la limite de lecture (%d)" % (len(brut), max_octets))
    return brut or b"", rep.get("Content-Type") or rep.get("content-type")


def poster(chemin, corps, **kw):
    """ÉCRITURE. (statut, JSON) ; lève ErreurGraph si statut >= 300."""
    return ecrire("POST", chemin, corps, **kw)


def modifier(chemin, corps, **kw):
    """ÉCRITURE : PATCH (lot N10, événements d'agenda). Mêmes garanties que `poster`."""
    return ecrire("PATCH", chemin, corps, **kw)


def supprimer(chemin, **kw):
    """ÉCRITURE : DELETE (lot N10, événements d'agenda). Mêmes garanties que `poster`."""
    return ecrire("DELETE", chemin, None, **kw)
