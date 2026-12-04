"""Client Google Calendar API v3 (stdlib seule) pour le connecteur Google / Gmail.

Couvre tous les agendas accessibles du titulaire (agenda principal + agendas partagés, filtrables via `[gmail] agendas`),
normalise les événements au contrat Visum (`connecteurs/base.py`) et expose les écritures d'agenda gardées par pre-flight
(`creer_evenement`, `creer_reunion`, `modifier_evenement`, `supprimer_evenement`, `repondre_evenement`).
"""
import hashlib
import json
from datetime import datetime, timezone

from . import api, auth
from .. import base
from ..base import ErreurConnecteur, canal_agenda_ref
from ...noyau import temps, texte as mise_en_forme

RACINE = "https://www.googleapis.com/calendar/v3"
SERVICE = "Google Calendar"
MAX_EVENEMENTS = 500
PAGES_MAX = 10

_REPONSE_VERS_VISUM = {
    "accepted": "accepted",
    "declined": "declined",
    "tentative": "tentativelyAccepted",
    "needsAction": "notResponded",
}
_REPONSE_VERS_GOOGLE = {
    "accepter": "accepted",
    "decliner": "declined",
    "provisoire": "tentative",
}


# ---------------------------------------------------------------- références & filtres (purs)

def coder_ref(cal_id, ev_id, primaire=False):
    """Référence neutre `ref_evenement` : `ev_id` pour l'agenda principal, `<cal_id>::<ev_id>` pour un agenda partagé."""
    if primaire or cal_id == "primary":
        return str(ev_id)
    return "%s::%s" % (cal_id, ev_id)


def decoder_ref(ref):
    """(calendar_id, event_id) à partir d'une `ref_evenement`."""
    s = str(ref or "")
    if "::" in s:
        cal_id, ev_id = s.split("::", 1)
        return cal_id, ev_id
    return "primary", s


def nom_agenda(cal):
    """Nom affichable d'un agenda Google."""
    return (cal.get("summaryOverride") or cal.get("summary") or cal.get("id") or "primary").strip()


def filtrer_agendas(agendas, filtre="*"):
    """Filtre les agendas de `calendarList` selon `[gmail] agendas` (`*` = tous les non masqués ; sinon liste CSV)."""
    visibles = [c for c in (agendas or []) if not c.get("hidden") and not c.get("deleted") and c.get("id")]
    brut = (filtre or "*").strip()
    if not brut or brut == "*":
        return visibles
    cibles = [x.strip().casefold() for x in brut.split(",") if x.strip()]
    if not cibles or "*" in cibles:
        return visibles
    retenus = []
    for c in visibles:
        cid = str(c.get("id") or "").casefold()
        noms = {cid, nom_agenda(c).casefold(), (c.get("summary") or "").strip().casefold()}
        if c.get("primary"):
            noms.add("primary")
        if noms & set(cibles):
            retenus.append(c)
    return retenus


# ---------------------------------------------------------------- normalisation (pur)

def _vers_utc_iso(bloc, est_fin=False):
    """Bloc `{dateTime}` ou `{date}` de Google Calendar -> `(iso_utc, toute_journee)`."""
    if not isinstance(bloc, dict):
        return None, False
    dt = bloc.get("dateTime")
    if dt:
        try:
            d = datetime.fromisoformat(dt.replace("Z", "+00:00"))
            if d.tzinfo is None:
                d = d.replace(tzinfo=timezone.utc)
            return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), False
        except ValueError:
            return None, False
    jour = bloc.get("date")
    if jour:
        try:
            d = temps.localiser(datetime.strptime(jour[:10], "%Y-%m-%d"))
            return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"), True
        except ValueError:
            return None, True
    return None, False


def _utc_modifie(valeur):
    if not valeur:
        return None
    try:
        d = datetime.fromisoformat(str(valeur).replace("Z", "+00:00"))
        if d.tzinfo is None:
            d = d.replace(tzinfo=timezone.utc)
        return d.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        return str(valeur)


def _hash(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()[:16]


def analyser_evenement(raw, cal, adresses_titulaire=()):
    """Événement Google Calendar v3 -> dict `Evenement` du contrat Visum."""
    adresses = {a.strip().lower() for a in (adresses_titulaire or ()) if a}
    cal_id = cal.get("id") or "primary"
    primaire = bool(cal.get("primary")) or cal_id == "primary"
    ag_nom = nom_agenda(cal)
    ag_id = "primary" if primaire else cal_id

    debut, tj_d = _vers_utc_iso(raw.get("start"))
    fin, tj_f = _vers_utc_iso(raw.get("end"), est_fin=True)
    toute_journee = bool(tj_d or tj_f)

    orga = raw.get("organizer") or {}
    orga_mail = (orga.get("email") or "").strip().lower() or None
    orga_nom = (orga.get("displayName") or orga.get("email") or "").strip() or None
    est_orga = bool(orga.get("self")) or (bool(orga_mail) and orga_mail in adresses)

    participants = []
    req, fac = [], []
    rep_moi = "organizer" if est_orga else "none"
    for att in raw.get("attendees") or []:
        mail = (att.get("email") or "").strip().lower() or None
        nom = (att.get("displayName") or att.get("email") or "").strip() or None
        rep = _REPONSE_VERS_VISUM.get(att.get("responseStatus"), "none")
        if att.get("resource"):
            role = "ressource"
        elif att.get("optional"):
            role = "facultatif"
        else:
            role = "requis"
        p_dict = {"nom": nom, "mail": mail, "reponse": rep, "role": role}
        participants.append(p_dict)
        if role == "facultatif":
            fac.append(p_dict)
        elif role == "requis":
            req.append(p_dict)
        if att.get("self") or (mail and mail in adresses):
            if not est_orga:
                rep_moi = rep

    sujet = (raw.get("summary") or "").strip()
    annule = raw.get("status") == "cancelled"
    en_ligne = bool(raw.get("hangoutLink") or raw.get("conferenceData"))
    montre_comme = "free" if raw.get("transparency") == "transparent" else "busy"
    type_ev = "occurrence" if raw.get("recurringEventId") else "singleInstance"
    ref_ev = coder_ref(cal_id, raw.get("id"), primaire=primaire)

    sig = _hash([ref_ev, sujet, debut, fin, annule, en_ligne, orga_mail, ag_id])
    sig_agenda = _hash([rep_moi, est_orga, montre_comme, toute_journee, type_ev, ag_id, ag_nom,
                        [(x["mail"], x["reponse"], x["role"]) for x in participants]])

    return {
        "ref_evenement": ref_ev,
        "agenda_id": ag_id,
        "agenda_nom": ag_nom,
        "ical_uid": raw.get("iCalUID"),
        "sujet": sujet,
        "debut": debut,
        "fin": fin,
        "organisateur_nom": orga_nom,
        "organisateur_mail": orga_mail,
        "en_ligne": en_ligne,
        "annule": annule,
        "modifie_source_le": _utc_modifie(raw.get("updated")),
        "signature": sig,
        "participants": participants,
        "toute_journee": toute_journee,
        "reponse_titulaire": rep_moi,
        "est_organisateur": est_orga,
        "montre_comme": montre_comme,
        "type_evenement": type_ev,
        "participants_requis": req,
        "participants_facultatifs": fac,
        "signature_agenda": sig_agenda,
    }


def _corps_date(iso_utc, journee=False):
    if journee:
        return {"date": temps.heure_locale(iso_utc)[:10]}
    return {"dateTime": iso_utc, "timeZone": "UTC"}


def corps_creation(sujet, debut_utc, fin_utc, corps=None, lieu=None, montre_comme="busy", prive=False, journee=False):
    if not sujet or not debut_utc or not fin_utc:
        raise ValueError("sujet, debut et fin obligatoires")
    body = {
        "summary": sujet,
        "start": _corps_date(debut_utc, journee=journee),
        "end": _corps_date(fin_utc, journee=journee),
        "transparency": "transparent" if montre_comme == "free" else "opaque",
    }
    if corps:
        body["description"] = corps
    if lieu:
        body["location"] = lieu
    if prive:
        body["visibility"] = "private"
    return body


def corps_reunion(sujet, debut_utc, fin_utc, invites, corps=None, lieu=None, montre_comme="busy", teams=True):
    body = corps_creation(sujet, debut_utc, fin_utc, corps=corps, lieu=lieu, montre_comme=montre_comme)
    body["attendees"] = [
        {"email": i["adresse"], "optional": i.get("role") == "facultatif"}
        for i in (invites or [])
    ]
    return body


def corps_modification(champs):
    champs = champs or {}
    body = {}
    journee = bool(champs.get("journee"))
    if "sujet" in champs and champs["sujet"] is not None:
        body["summary"] = champs["sujet"]
    if "debut" in champs and champs["debut"] is not None:
        body["start"] = _corps_date(champs["debut"], journee=journee)
    if "fin" in champs and champs["fin"] is not None:
        body["end"] = _corps_date(champs["fin"], journee=journee)
    if "corps" in champs and champs["corps"] is not None:
        body["description"] = champs["corps"]
    if "lieu" in champs and champs["lieu"] is not None:
        body["location"] = champs["lieu"]
    if "montre_comme" in champs and champs["montre_comme"] is not None:
        body["transparency"] = "transparent" if champs["montre_comme"] == "free" else "opaque"
    if champs.get("prive"):
        body["visibility"] = "private"
    if not body:
        raise ValueError("aucun champ à modifier")
    return body


# ---------------------------------------------------------------- appels HTTP Google Calendar

def _exiger_scope_agenda():
    if not auth.a_scope_agenda():
        raise ErreurConnecteur(
            "scope Google Calendar absent du jeton : relancer `visum connexion` pour autoriser Google Calendar"
        )


def _get(chemin, **params):
    return api.obtenir(chemin, racine=RACINE, service=SERVICE, **params)


def _appeler(methode, chemin, params=None, corps=None):
    return api.appeler(methode, chemin, params=params, corps=corps, racine=RACINE, service=SERVICE)


def lister_agendas(filtre="*"):
    """Liste tous les agendas accessibles via `GET /users/me/calendarList`, puis applique `filtre`."""
    _exiger_scope_agenda()
    items, page = [], None
    for _ in range(PAGES_MAX):
        params = {"maxResults": 250}
        if page:
            params["pageToken"] = page
        r = _get("/users/me/calendarList", **params)
        items.extend(r.get("items") or [])
        page = r.get("nextPageToken")
        if not page:
            break
    return filtrer_agendas(items, filtre)


def resoudre_agenda(cible=None, agendas=None):
    """Résout `--agenda <nom_ou_id>` vers un `calendarId` Google (défaut `primary`)."""
    if not cible or str(cible).strip().casefold() == "primary":
        return "primary"
    q = str(cible).strip()
    qf = q.casefold()
    liste = lister_agendas("*") if agendas is None else list(agendas)
    for c in liste:
        if str(c.get("id") or "") == q or str(c.get("id") or "").casefold() == qf:
            return "primary" if c.get("primary") else c["id"]
    matches = [c for c in liste if nom_agenda(c).casefold() == qf or (c.get("summary") or "").strip().casefold() == qf]
    if len(matches) == 1:
        return "primary" if matches[0].get("primary") else matches[0]["id"]
    if len(matches) > 1:
        raise ErreurConnecteur("agenda « %s » ambigu (%d correspondances : %s) ; préciser son identifiant"
                               % (q, len(matches), ", ".join(c["id"] for c in matches)))
    connus = ", ".join("%s (%s)" % (nom_agenda(c), "primary" if c.get("primary") else c["id"]) for c in liste[:10])
    raise ErreurConnecteur("agenda Google « %s » introuvable (agendas disponibles : %s)" % (q, connus or "aucun"))


def collecter_agendas(debut_iso, fin_iso, filtre="*", adresses_titulaire=()):
    """Lit tous les agendas filtrés sur [debut_iso, fin_iso[. Rend `(evenements, tronque, avertissements)`."""
    agendas = lister_agendas(filtre)
    evenements, avertissements, tronque = [], [], False
    for cal in agendas:
        cal_id = cal["id"]
        page = None
        for _ in range(PAGES_MAX):
            params = {
                "timeMin": debut_iso,
                "timeMax": fin_iso,
                "singleEvents": "true",
                "orderBy": "startTime",
                "maxResults": 250,
            }
            if page:
                params["pageToken"] = page
            try:
                r = _get("/calendars/%s/events" % api.quoter(cal_id), **params)
            except auth.ErreurAuth:
                raise
            except ErreurConnecteur as e:
                avertissements.append("agenda « %s » illisible (%s)" % (nom_agenda(cal), e))
                break
            for raw in r.get("items") or []:
                if not raw.get("id"):
                    continue
                ev = analyser_evenement(raw, cal, adresses_titulaire)
                if ev.get("debut") and ev.get("fin"):
                    evenements.append(ev)
                if len(evenements) >= MAX_EVENEMENTS:
                    tronque = True
                    return evenements, tronque, avertissements
            page = r.get("nextPageToken")
            if not page:
                break
    return evenements, tronque, avertissements


def lire_agenda(debut_iso, fin_iso, filtre="*", adresses_titulaire=()):
    """Contrat `lire_agenda(debut_iso, fin_iso) -> (evenements, tronque)`."""
    evs, tronque, _ = collecter_agendas(debut_iso, fin_iso, filtre=filtre, adresses_titulaire=adresses_titulaire)
    return evs, tronque


def lire_evenement(ref, filtre="*", adresses_titulaire=()):
    """Lit un événement par `ref_evenement` (`id` ou `cal_id::ev_id`) ou `iCalUID`."""
    _exiger_scope_agenda()
    agendas = lister_agendas(filtre)
    par_id = {("primary" if c.get("primary") else c["id"]): c for c in agendas}
    for c in agendas:
        par_id[c["id"]] = c
    cal_id, ev_id = decoder_ref(ref)
    try:
        raw = _get("/calendars/%s/events/%s" % (api.quoter(cal_id), api.quoter(ev_id)))
        cal = par_id.get(cal_id) or {"id": cal_id, "summary": cal_id, "primary": cal_id == "primary"}
        return [analyser_evenement(raw, cal, adresses_titulaire)]
    except ErreurConnecteur as e:
        if e.statut != 404 or "::" in str(ref):
            raise
    trouves = []
    for cal in agendas:
        try:
            r = _get("/calendars/%s/events" % api.quoter(cal["id"]), iCalUID=str(ref), singleEvents="true")
        except ErreurConnecteur:
            continue
        for raw in r.get("items") or []:
            if raw.get("id"):
                trouves.append(analyser_evenement(raw, cal, adresses_titulaire))
    return trouves


# ---------------------------------------------------------------- écritures gardées par pre-flight

def creer_evenement(sujet, debut_utc, fin_utc, *, corps=None, lieu=None, montre_comme="busy", prive=False, journee=False,
                    agenda=None, autorisation=None):
    """ÉCRITURE : crée un événement / bloc sur l'agenda Google cible (défaut `primary`)."""
    base.exiger_autorisation(autorisation, "agenda", canal_agenda_ref())
    _exiger_scope_agenda()
    cal_id = resoudre_agenda(agenda)
    try:
        contenu = corps_creation(sujet, debut_utc, fin_utc, corps, lieu, montre_comme, prive, journee)
    except ValueError as e:
        raise ErreurConnecteur(str(e))
    statut, r = _appeler("POST", "/calendars/%s/events" % api.quoter(cal_id), corps=contenu)
    ev_id = r.get("id") if isinstance(r, dict) else None
    ref = coder_ref(cal_id, ev_id, primaire=(cal_id == "primary")) if ev_id else None
    return {"ref_evenement": ref, "http": statut, "agenda_id": cal_id}


def creer_reunion(sujet, debut_utc, fin_utc, invites, *, corps=None, lieu=None, montre_comme="busy", teams=True,
                  agenda=None, adresses_titulaire=(), autorisation=None):
    """ÉCRITURE : crée une réunion avec invités explicites sur l'agenda Google cible."""
    base.exiger_autorisation(autorisation, "agenda", canal_agenda_ref())
    _exiger_scope_agenda()
    cal_id = resoudre_agenda(agenda)
    try:
        contenu = corps_reunion(sujet, debut_utc, fin_utc, invites, corps, lieu, montre_comme, teams)
    except ValueError as e:
        raise ErreurConnecteur(str(e))
    statut, r = _appeler("POST", "/calendars/%s/events" % api.quoter(cal_id), params={"sendUpdates": "all"}, corps=contenu)
    r = r if isinstance(r, dict) else {}
    ev_id = r.get("id")
    ref = coder_ref(cal_id, ev_id, primaire=(cal_id == "primary")) if ev_id else None
    evenement = None
    if ev_id and r.get("start") and r.get("end"):
        try:
            cal = {"id": cal_id, "summary": cal_id, "primary": cal_id == "primary"}
            evenement = analyser_evenement(r, cal, adresses_titulaire)
            evenement["changement"] = "inchange"
        except (ValueError, TypeError, KeyError):
            evenement = None
    return {"ref_evenement": ref, "http": statut, "lien_teams": r.get("hangoutLink"), "evenement": evenement,
            "agenda_id": cal_id}


def modifier_evenement(event_id, champs, *, autorisation=None):
    """ÉCRITURE : `PATCH /calendars/{cal_id}/events/{ev_id}`."""
    base.exiger_autorisation(autorisation, "agenda", canal_agenda_ref(event_id))
    _exiger_scope_agenda()
    cal_id, ev_id = decoder_ref(event_id)
    if (champs or {}).get("agenda"):
        cal_id = resoudre_agenda(champs["agenda"])
    try:
        contenu = corps_modification(champs or {})
    except ValueError as e:
        raise ErreurConnecteur(str(e))
    statut, _ = _appeler("PATCH", "/calendars/%s/events/%s" % (api.quoter(cal_id), api.quoter(ev_id)), corps=contenu)
    return {"http": statut}


def supprimer_evenement(event_id, *, autorisation=None):
    """ÉCRITURE : `DELETE /calendars/{cal_id}/events/{ev_id}`."""
    base.exiger_autorisation(autorisation, "agenda", canal_agenda_ref(event_id))
    _exiger_scope_agenda()
    cal_id, ev_id = decoder_ref(event_id)
    statut, _ = _appeler("DELETE", "/calendars/%s/events/%s" % (api.quoter(cal_id), api.quoter(ev_id)))
    return {"http": statut}


def repondre_evenement(event_id, reponse, commentaire=None, envoyer_reponse=True, *, adresses_titulaire=(), autorisation=None):
    """ÉCRITURE : répond (RSVP) à une invitation Google Calendar via `PATCH` sur `attendees`."""
    base.exiger_autorisation(autorisation, "agenda", canal_agenda_ref(event_id))
    _exiger_scope_agenda()
    if reponse not in _REPONSE_VERS_GOOGLE:
        raise ErreurConnecteur("réponse inconnue « %s » (attendu : accepter|decliner|provisoire)" % reponse)
    cal_id, ev_id = decoder_ref(event_id)
    raw = _get("/calendars/%s/events/%s" % (api.quoter(cal_id), api.quoter(ev_id)))
    attendees = [dict(a) for a in (raw.get("attendees") or [])]
    adresses = {a.strip().lower() for a in (adresses_titulaire or ()) if a}
    trouve = False
    for a in attendees:
        mail = (a.get("email") or "").strip().lower()
        if a.get("self") or (mail and mail in adresses):
            a["responseStatus"] = _REPONSE_VERS_GOOGLE[reponse]
            if commentaire:
                a["comment"] = commentaire
            trouve = True
            break
    if not trouve:
        if adresses:
            entree = {"email": sorted(adresses)[0], "responseStatus": _REPONSE_VERS_GOOGLE[reponse]}
            if commentaire:
                entree["comment"] = commentaire
            attendees.append(entree)
        else:
            raise ErreurConnecteur("impossible de trouver le titulaire parmi les invités de cet événement")
    params = {"sendUpdates": "all" if envoyer_reponse else "none"}
    statut, _ = _appeler("PATCH", "/calendars/%s/events/%s" % (api.quoter(cal_id), api.quoter(ev_id)),
                         params=params, corps={"attendees": attendees})
    return {"http": statut}


def requete_agenda(operation, reponse, commentaire, envoyer_reponse, champs):
    """Requête simulée (`--simuler`) pour Google Calendar, sans aucun appel réseau."""
    champs = champs or {}
    cible = champs.get("agenda") or "primary"
    if operation == "repondre":
        if reponse not in _REPONSE_VERS_GOOGLE:
            raise ValueError("réponse inconnue « %s »" % reponse)
        return {
            "methode": "PATCH",
            "chemin": "/calendars/%s/events/{id}?sendUpdates=%s" % (cible, "all" if envoyer_reponse else "none"),
            "corps": {"responseStatus": _REPONSE_VERS_GOOGLE[reponse], "comment": commentaire},
        }
    if operation == "creer":
        return {
            "methode": "POST",
            "chemin": "/calendars/%s/events" % cible,
            "corps": corps_creation(champs["sujet"], champs["debut"], champs["fin"], champs.get("corps"),
                                    champs.get("lieu"), champs.get("montre_comme", "busy"),
                                    bool(champs.get("prive")), bool(champs.get("journee"))),
        }
    if operation == "reunion":
        return {
            "methode": "POST",
            "chemin": "/calendars/%s/events?sendUpdates=all" % cible,
            "corps": corps_reunion(champs["sujet"], champs["debut"], champs["fin"], champs["invites"],
                                   champs.get("corps"), champs.get("lieu"),
                                   champs.get("montre_comme", "busy"), bool(champs.get("teams"))),
        }
    if operation == "modifier":
        return {"methode": "PATCH", "chemin": "/calendars/%s/events/{id}" % cible, "corps": corps_modification(champs)}
    return {"methode": "DELETE", "chemin": "/calendars/%s/events/{id}" % cible, "corps": None}
