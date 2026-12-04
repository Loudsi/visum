"""Flux device code Microsoft (passé dans le connecteur par) : lit `app.env`, demande les droits de
`auth.SCOPES_CONNEXION`, affiche l'adresse et le code sur stderr, attend la validation, écrit le jeton. N'affiche ni ne
rend JAMAIS un jeton ni le device_code. Client HTTP, affichage, horloge et attente injectables (tests sans réseau).
"""
import sys
import time

from . import auth
from .auth import ErreurAuth

URL_BASE = "https://login.microsoftonline.com/%s/oauth2/v2.0"
GRANT_DEVICE = "urn:ietf:params:oauth:grant-type:device_code"


def erreur_microsoft(payload):
    """« AADSTSnnnn (erreur) : message » d'une réponse OAuth refusée (première ligne seulement, sans Trace ID). Pur."""
    err = payload.get("error")
    if isinstance(err, dict):
        return "%s : %s" % (err.get("code", "erreur"), err.get("message", ""))
    desc = (payload.get("error_description") or "").split("\r\n")[0].split("\n")[0].strip()
    code = ""
    if desc.startswith("AADSTS") and ":" in desc:
        code, desc = desc.split(":", 1)
        desc = desc.strip()
    elif payload.get("error_codes"):
        code = "AADSTS%s" % payload["error_codes"][0]
    tete = ("%s (%s)" % (code, err)) if code else str(err or "erreur")
    return "%s : %s" % (tete, desc) if desc else tete


def _afficher_stderr(ligne):
    print(ligne, file=sys.stderr, flush=True)


def connecter(env, poster=None, afficher=_afficher_stderr, dormir=time.sleep, horloge=time.time, ecrire=None,
              scopes=None):
    """Flux device code complet ; rend le jeton écrit (dict au format d'auth.py, jamais affiché). Lève ErreurAuth."""
    poster = poster or auth._poster_oauth
    ecrire = ecrire or auth.ecrire_jeton
    base = URL_BASE % env["TENANT_ID"]
    statut, dc = poster(base + "/devicecode", {"client_id": env["CLIENT_ID"], "scope": scopes or auth.SCOPES_CONNEXION})
    if statut != 200 or not dc.get("device_code"):
        raise ErreurAuth("refus Microsoft : %s" % erreur_microsoft(dc), statut=statut)
    expire = int(dc.get("expires_in", 900))
    afficher("Ouvrir  : %s" % dc.get("verification_uri", "https://microsoft.com/devicelogin"))
    afficher("Code    : %s" % dc.get("user_code", ""))
    afficher("En attente de la validation (%d min au plus)…" % max(1, expire // 60))
    intervalle = int(dc.get("interval", 5))
    fin = horloge() + expire
    while horloge() < fin:
        dormir(intervalle)
        statut, r = poster(base + "/token", {"grant_type": GRANT_DEVICE, "client_id": env["CLIENT_ID"],
                                             "device_code": dc["device_code"]})
        if statut == 200:
            if not r.get("access_token"):
                raise ErreurAuth("réponse de Microsoft sans jeton d'accès : connexion non enregistrée")
            jeton = auth.jeton_depuis_reponse(r)
            ecrire(jeton)
            return jeton
        e = r.get("error")
        if e == "authorization_pending":
            continue
        if e == "slow_down":
            intervalle += 5
            continue
        raise ErreurAuth("refus Microsoft : %s" % erreur_microsoft(r), statut=statut)
    raise ErreurAuth("délai dépassé : code non validé à temps, relancer `assistant connexion`")


def cmd_connexion(etat=False, **injections):
    """Device code ; `etat` : droits du jeton disque (aucun appel réseau). `injections` : tests (faux client HTTP)."""
    if etat:
        return auth.droits()
    env = auth.charger_env()
    connecter(env, ecrire=lambda j: auth.ecrire_jeton(j), **injections)
    chemin = auth.FICHIER_JETON
    return {"connecte": True, "jeton": chemin, "droits": auth.droits(chemin)}
