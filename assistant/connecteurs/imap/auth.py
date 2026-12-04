"""Configuration et secrets du connecteur IMAP / SMTP (`~/.config/imap/app.env`).

Règle absolue : les mots de passe (`IMAP_PASSWORD`, `SMTP_PASSWORD`) ne sont JAMAIS renvoyés par `droits()`,
jamais journalisés et jamais inclus dans un message d'erreur.
"""
import os

from ... import plateforme as pf
from ..base import ErreurConnecteur

DOSSIER_CONF = os.path.join(pf.dossiers().get("conf_imap") or os.path.join(os.path.dirname(pf.dossiers()["conf_m365"]), "imap"))
FICHIER_ENV = os.path.join(DOSSIER_CONF, "app.env")


class ErreurAuth(ErreurConnecteur):
    """Configuration ou authentification IMAP/SMTP absente ou refusée."""


def fichier_env():
    return os.environ.get("VISUM_IMAP_ENV") or os.environ.get("IMAP_ENV") or FICHIER_ENV


def lire_env(chemin=None):
    """Lit `app.env` (format CLE=VALEUR, commentaires `#`). Lève `ErreurAuth` si absent."""
    ch = chemin or fichier_env()
    if not os.path.isfile(ch):
        raise ErreurAuth("fichier IMAP/SMTP absent : %s (créer avec IMAP_HOST, IMAP_USER, IMAP_PASSWORD, SMTP_HOST)" % ch)
    vals = {}
    with open(ch, encoding="utf-8") as f:
        for ligne in f:
            s = ligne.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            k = k.strip().upper()
            v = v.strip().strip('"').strip("'")
            if k:
                vals[k] = v
    return vals


def parametres(chemin=None):
    """Paramètres normalisés (inclut les mots de passe en mémoire pour la connexion ; NE JAMAIS afficher)."""
    raw = lire_env(chemin)
    imap_host = raw.get("IMAP_HOST", "").strip()
    imap_user = raw.get("IMAP_USER", "").strip()
    imap_pass = raw.get("IMAP_PASSWORD", "")
    if not imap_host or not imap_user or not imap_pass:
        raise ErreurAuth("IMAP_HOST, IMAP_USER et IMAP_PASSWORD sont obligatoires dans %s" % (chemin or fichier_env()))
    smtp_host = raw.get("SMTP_HOST", "").strip() or imap_host
    smtp_user = raw.get("SMTP_USER", "").strip() or imap_user
    smtp_pass = raw.get("SMTP_PASSWORD", "") or imap_pass
    imap_ssl = raw.get("IMAP_SSL", "1").strip().lower()
    smtp_ssl = raw.get("SMTP_SSL", "1").strip().lower()
    try:
        imap_port = int(raw.get("IMAP_PORT") or (143 if imap_ssl == "starttls" else 993))
        smtp_port = int(raw.get("SMTP_PORT") or (587 if smtp_ssl == "starttls" else 465))
    except ValueError as e:
        raise ErreurAuth("port IMAP/SMTP invalide dans %s" % (chemin or fichier_env())) from e
    return {
        "imap_host": imap_host,
        "imap_port": imap_port,
        "imap_user": imap_user,
        "imap_password": imap_pass,
        "imap_ssl": imap_ssl,
        "imap_folder": raw.get("IMAP_FOLDER", "INBOX").strip() or "INBOX",
        "imap_drafts": raw.get("IMAP_DRAFTS_FOLDER", "Drafts").strip() or "Drafts",
        "imap_sent": raw.get("IMAP_SENT_FOLDER", "").strip(),
        "smtp_host": smtp_host,
        "smtp_port": smtp_port,
        "smtp_user": smtp_user,
        "smtp_password": smtp_pass,
        "smtp_ssl": smtp_ssl,
        "adresse": (raw.get("FROM_EMAIL") or imap_user).strip().lower(),
        "envoi": (raw.get("ENVOI") or "brouillon").strip().lower(),
    }


def envoi_direct(chemin=None):
    """Vrai uniquement si `ENVOI=direct` dans `app.env` (défaut sûr : brouillon)."""
    try:
        return parametres(chemin)["envoi"] == "direct"
    except ErreurAuth:
        return False


def droits(chemin=None):
    """Contrat `connecteurs/base.py` : état de la configuration sans jamais exposer aucun secret."""
    ch = chemin or fichier_env()
    try:
        p = parametres(ch)
    except ErreurAuth as e:
        return {"valide": False, "expire_le": None, "scopes": [], "erreur": str(e)}
    scopes = ["imap:read", "imap:drafts"]
    if p["envoi"] == "direct":
        scopes.append("smtp:send")
    return {
        "valide": True,
        "expire_le": None,
        "scopes": scopes,
        "erreur": None,
        "compte": p["adresse"],
        "envoi": p["envoi"],
    }
