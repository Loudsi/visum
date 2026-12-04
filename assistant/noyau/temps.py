"""Temps (pur) : UTC <-> fuseau du titulaire, fenêtres ouvrées, points du jour.

Aucune horloge ici : l'heure courante est toujours un argument. Stockage et échanges en UTC ISO
(« 2026-10-16T09:59:04Z »), toute sortie vers l'humain en heure locale.

Fuseau : réglage `[general] fuseau` (nom IANA, ex. « Europe/Paris »), posé par `configurer` ; vide = fuseau du
système, sans base `tzdata` nécessaire (Windows). Les noms `*paris*` restent comme alias des noms `*local*`.
"""
import os
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

UTC_FORMAT = "%Y-%m-%dT%H:%M:%SZ"
POINTS = (8, 13, 17)
_ZONE = None        # ZoneInfo du réglage ; None = fuseau du système


def configurer(nom=None):
    """Pose le fuseau (nom IANA ; vide ou None = fuseau du système). ValueError si le nom est inconnu."""
    global _ZONE
    nom = (nom or "").strip()
    if not nom:
        _ZONE = None
        return
    try:
        _ZONE = ZoneInfo(nom)
    except Exception:
        raise ValueError("fuseau inconnu « %s » (nom IANA attendu, ex. Europe/Paris ; sous Windows : paquet tzdata)" % nom)


def nom_fuseau():
    """Nom IANA du fuseau en service ; pour le fuseau système, lu dans TZ ou /etc/localtime, None s'il ne se lit pas."""
    if _ZONE is not None:
        return _ZONE.key
    tz = os.environ.get("TZ", "").lstrip(":")
    chemin = tz or os.path.realpath("/etc/localtime")
    if "zoneinfo/" in chemin:
        return chemin.split("zoneinfo/", 1)[1]
    return tz if "/" in tz or tz == "UTC" else None


def localiser(naif):
    """Heure murale (naïve) du fuseau en service -> datetime aware."""
    return naif.replace(tzinfo=_ZONE) if _ZONE is not None else naif.astimezone()


def analyser(iso):
    """ISO (fractions éventuelles, « Z », +00:00 ou naïf = UTC) -> datetime aware UTC."""
    if isinstance(iso, datetime):
        dt = iso
    else:
        s = str(iso).strip()
        s = re.sub(r"(\.\d{6})\d+", r"\1", s)   # Graph rend 7 chiffres de fraction
        if s.endswith(("Z", "z")):
            s = s[:-1] + "+00:00"
        dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def saisie_vers_utc_iso(texte):
    """Heure saisie par un humain/agent : SANS fuseau = heure locale (comme `agenda --debut`) ; avec fuseau ou « Z » = telle
    quelle. -> UTC ISO. ValueError si illisible."""
    s = str(texte).strip()
    dt = datetime.fromisoformat(re.sub(r"(\.\d{6})\d+", r"\1", s[:-1] + "+00:00" if s.endswith(("Z", "z")) else s))
    if dt.tzinfo is None:
        dt = localiser(dt)
    return dt.astimezone(timezone.utc).strftime(UTC_FORMAT)


def vers_utc_iso(dt):
    return analyser(dt).strftime(UTC_FORMAT)


def vers_local(iso_ou_dt):
    return analyser(iso_ou_dt).astimezone(_ZONE)     # None = fuseau du système, décalage de l'instant donné


def heure_courte(iso):
    return vers_local(iso).strftime("%H:%M")


def heure_locale(iso):
    d = vers_local(iso)
    z = d.strftime("%z")
    return d.strftime("%Y-%m-%dT%H:%M") + z[:3] + ":" + z[3:]


def avec_cles_locales(objet):
    """Copie d'une sortie où chaque clé `*_paris` figure aussi sous son nom générique (`recu_paris` -> `recu_local`,
    `heure_paris` -> `heure_locale`) ; l'ancienne clé reste."""
    if isinstance(objet, dict):
        rendu = {k: avec_cles_locales(v) for k, v in objet.items()}
        for cle, valeur in list(rendu.items()):
            if isinstance(cle, str) and cle.endswith("_paris"):
                racine = cle[:-len("_paris")]
                suffixe = "_locale" if racine.split("_")[-1] in ("heure", "date") else "_local"
                rendu.setdefault(racine + suffixe, valeur)
        return rendu
    if isinstance(objet, (list, tuple)):
        return [avec_cles_locales(v) for v in objet]
    return objet


def en_creneau(dt_utc, debut=8, fin=20, jours_ouvres_seulement=True):
    """Dans le créneau horaire local `[debut, fin)` (et jour ouvré lun-ven si `jours_ouvres_seulement=True`)."""
    p = vers_local(dt_utc)
    if jours_ouvres_seulement and p.weekday() >= 5:
        return False
    return debut <= p.hour < fin


def point_du_jour(dt_utc, tolerance_min=12):
    """'8h'|'13h'|'17h' si l'heure locale vient de sonner (moins de tolerance_min minutes : la passe de :05 ou :10
    doit encore l'émettre, `points_emis` évite les doublons), jour ouvré, sinon None."""
    p = vers_local(dt_utc)
    if p.weekday() >= 5:
        return None
    for h in POINTS:
        ecart = (p.hour - h) * 60 + p.minute + p.second / 60
        if 0 <= ecart < tolerance_min:
            return f"{h}h"
    return None


def depuis_graph(s):
    """« 2026-10-16T09:59:04.1234567Z » ou naïf (UTC) -> UTC ISO."""
    return vers_utc_iso(analyser(s))


def jour_local(iso):
    """Date locale (AAAA-MM-JJ) d'un instant : pour « une fois par jour »."""
    return vers_local(iso).strftime("%Y-%m-%d")


def ajouter_jours_ouvres(iso, jours):
    """Ajoute des jours ouvrés (lun-ven) en heure locale, en gardant l'heure murale ; rend UTC ISO."""
    d = vers_local(iso).replace(tzinfo=None)
    reste = jours
    while reste > 0:
        d = d + timedelta(days=1)
        if d.weekday() < 5:
            reste -= 1
    return vers_utc_iso(localiser(d))


def point_courant(maintenant_iso):
    """Le plus récent des points 8h/13h/17h déjà sonné aujourd'hui (heure locale), sinon '8h'."""
    h = vers_local(maintenant_iso).hour
    sonnes = [p for p in POINTS if p <= h]
    return f"{sonnes[-1] if sonnes else POINTS[0]}h"


def borne_depuis_point(precedent, maintenant_iso, creation_base=None):
    """Borne (UTC ISO) de « arrivé depuis le point précédent » : le curseur `point_precedent` s'il existe ; sinon la
    veille 00:00 locales, ou la création de la base si elle est plus récente. Jamais « le début des temps »."""
    if precedent:
        return vers_utc_iso(precedent)
    veille = vers_local(maintenant_iso).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
    borne = vers_utc_iso(localiser(veille))
    if creation_base and vers_utc_iso(creation_base) > borne:
        borne = vers_utc_iso(creation_base)
    return borne


# Alias de rétrocompatibilité : anciens noms, même fuseau configurable.
vers_paris, paris_court, paris_iso, jour_paris = vers_local, heure_courte, heure_locale, jour_local
