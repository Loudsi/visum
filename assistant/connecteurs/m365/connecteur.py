"""Connecteur Microsoft 365 : les fonctions du contrat (`connecteurs/base.py`).

Lecture : mails (`/me/messages`, tous dossiers), agenda (`calendarView`), chats Teams (une liste paginée avec
`lastMessagePreview`). Écriture : `envoyer_chat`, `envoyer_mail_titulaire`, `reagir` (appelées par `services` seulement).

PIÈGES DU TENANT (constatés, repris de l'ancien `m365/m365.py` et `m365-watch/watch.py`)
- `lastUpdatedDateTime` des chats est FAUX (un chat actif affichait juillet) : on lit `lastMessagePreview`
  via `$expand=lastMessagePreview,members&$top=50`, une liste paginée (~500 chats, 11 pages, ~8 s), 30 pages au plus.
- Un `$select` combiné sur `/me/chats` casse (BadRequest) : URL minimale, sans `$select`.
- Mails : `/me/messages` (tous dossiers), pas `/mailFolders/inbox` : les notifications Teams vivent hors de la boîte.
- `/me/todo` : sans `$select` (non utilisé ici, noté pour mémoire).
- Certains chats répondent 403 : ignorés, comptés dans `avertissements`, la collecte continue.
- Les canaux d'équipe (`/me/teams/.../channels/.../messages`) ne sont PAS couverts (403 sur ce tenant) : limite
  remontée une seule fois en `avertissements` (clé de curseur `limites_signalees`).
- le titulaire répond avant la sonde : l'aperçu ne garde que le DERNIER message d'un chat, qui peut être celui du titulaire
  et masquer celui d'autrui. Dès qu'un chat a bougé, on relit donc ses messages postérieurs au curseur.
- Transcriptions de réunions : désactivées par le tenant (403) ; non utilisées.

HEURES : l'agenda est demandé avec `Prefer: outlook.timezone="UTC"` (plutôt que Paris + conversion) : Graph rend
alors des heures sans fuseau mais en UTC, que `analyse.vers_utc_iso` étiquette `Z`. La fenêtre est calculée de
minuit local à +N jours, exprimée en UTC.

CURSEURS (dict JSON simple, stocké tel quel par l'orchestrateur, un seul jeu pour le connecteur) :

    {"v": 1,
     "mails_vus": [id, ...],                      # ids des mails déjà rendus, récents d'abord, 100 au plus
     "chats":     {chat_id: [date, message_id]},  # dernier message vu : `createdDateTime` BRUT de Graph (avec
                                                  # fraction) + id ; comparé par instant, pas par texte
     "agenda":    {event_id: signature},          # signature = `analyse.signature_evenement`
     "notes":     {chat_ref: [date, message_id]}, # chats de notes (« 48:notes »), curseur propre à chaque chat
     "limites_signalees": ["canaux_equipe"]}      # limites déjà remontées en avertissement

Une section absente du curseur (premier passage, ou échec au passage précédent) est « initiale » : tout est lu et
rendu, et `premiere_passe` vaut True (l'appelant n'émet alors aucun réveil pour ce passage).
"""
import base64
import os
import time

from . import analyse, auth, graph
from .. import base
from ..base import ErreurEnvoiIncertain, ErreurMembresEcart, ErreurConnecteur
from ...noyau import mail as mailpur
from .auth import droits  # noqa: F401  (ré-exporté : fait partie du contrat)

CHAMPS_MAIL = ("id,receivedDateTime,sentDateTime,subject,from,toRecipients,ccRecipients,bodyPreview,body,"
               "hasAttachments,conversationId,internetMessageId,isRead,inferenceClassification")
CHAMPS_MESSAGE_CHAT = ("id,createdDateTime,from,body,messageType,subject,replyToId,attachments,deletedDateTime,mentions,"
                       "reactions")
TOP_REACTIONS = 10      # derniers messages relus par chat pour leurs réactions (un appel)
CHAMPS_AGENDA = ("id,iCalUId,subject,start,end,lastModifiedDateTime,organizer,attendees,isCancelled,"
                 "isOnlineMeeting,isAllDay,responseStatus,isOrganizer,showAs,type")
PREFER_UTC = {"Prefer": 'outlook.timezone="UTC"'}
PAGES_CHATS_MAX = 30
LIMITE_CANAUX = ("limite connue : les canaux d'équipe Teams ne sont pas couverts (403 sur ce tenant) ; "
                 "seuls les chats le sont")

NOM = "m365"          # valeur de `canal.systeme`, `identite.systeme`, `lien.systeme`, `curseur.systeme`
LIBELLE = "Graph"     # le système distant, tel que les messages le nomment

# aides pures du contrat : le cœur les demande au connecteur actif, jamais à `analyse`
voie_piece = analyse.voie_piece
id_perime = analyse.id_graph_perime
MESSAGE_ID_PERIME = analyse.ID_GRAPH_PERIME
mail_retrouve = analyse.mail_retrouve

_cache = {"moi": None}


# ---- identité ---------------------------------------------------------------

def moi():
    """Identité du compte (`/me`), lue une fois par processus : {"mail","adresses","compte_id","nom"}."""
    if _cache["moi"] is None:
        r = graph.obtenir("/me?$select=id,displayName,mail,userPrincipalName")
        _cache["moi"] = analyse.identite_moi(r)
    return _cache["moi"]


# ---- lecture unitaire -------------------------------------------------------

MARQUE_ILLISIBLE = "chat illisible"   # marque d'un chat non lu (hors 403), comptée par la santé de la collecte


def _lire_brut(chat_ref, apres_iso=None, top=20, avertissements=None):
    """Messages Graph bruts d'un chat, du plus ancien au plus récent, postérieurs à `apres_iso` (instant strict).
    Avec `apres_iso`, suit les pages tant qu'elles ne contiennent que du neuf (5 pages au plus).
: une page plus courte que `$top` est la dernière (Graph rend parfois un `nextLink` fantôme, dont la page
    répond 500) ; un 5xx sur une page SUIVANTE clôt la lecture sur ce qui est déjà lu (avertissement dans
    `avertissements` si fourni). Une erreur sur la page 1, ou hors 5xx, est levée comme avant."""
    top = min(max(top, 1), 50)
    base = "/me/chats/%s/messages?$top=%d&$orderby=createdDateTime%%20desc" % (graph.quoter(chat_ref), top)
    try:
        r = graph.obtenir(base + "&$select=" + CHAMPS_MESSAGE_CHAT)
    except graph.ErreurGraph as e:
        if e.statut not in (400, 500):
            raise
        r = graph.obtenir(base)  # $select refusé (400) ou plante (500) sur ce chat : appel nu
    page = list(r.get("value", []))
    brut = list(page)
    suite, pages = r.get("@odata.nextLink"), 1
    seuil = analyse.epoch(apres_iso) if apres_iso else None
    while seuil is not None and suite and pages < 5 and len(page) >= top and \
            all(analyse.epoch(m.get("createdDateTime")) > seuil for m in brut[-1:]):
        try:
            r = graph.obtenir(suite)
        except graph.ErreurGraph as e:
            if not (e.statut or 0) >= 500:
                raise
            if avertissements is not None:
                avertissements.append("chat %s : page %d illisible (%s), lecture arrêtée sur les %d messages lus ; "
                                      "de plus anciens peuvent manquer" % (chat_ref[:14], pages + 1, e, len(brut)))
            break
        page = list(r.get("value", []))
        brut += page
        suite, pages = r.get("@odata.nextLink"), pages + 1
    if seuil is not None:
        brut = [m for m in brut if analyse.epoch(m.get("createdDateTime")) > seuil]
    brut.sort(key=lambda m: analyse.epoch(m.get("createdDateTime")))
    return brut


def lire_chat(chat_ref, apres_iso=None, top=20):
    """Messages d'un chat (hors messages système et supprimés), du plus ancien au plus récent, `de_titulaire` renseigné.
    `apres_iso` : ne rend que les messages strictement postérieurs (instant comparé avec la sous-seconde de Graph :
    un `recu_le` normalisé à la seconde peut donc faire revenir le dernier message, à dédoublonner par
    `ref_message`). Lève ErreurGraph (403 possible)."""
    identite = moi()
    msgs = (analyse.analyser_message_chat(m, chat_ref, identite) for m in _lire_brut(chat_ref, apres_iso, top))
    return [m for m in msgs if m]


def membres_chat(chat_ref):
    """Membres du chat, relus à Graph à chaque appel (garde-fou d'envoi) : [{"nom","mail","compte_id"}]."""
    elements, _ = graph.pages("/chats/%s/members" % graph.quoter(chat_ref), max_pages=5)
    return [analyse._membre_graph(m) for m in elements]


def lister_pieces_brutes(ref_message):
    """Pièces jointes BRUTES d'un mail, images « inline » comprises : dicts Graph
    `{"id","name","contentType","size","isInline","contentId"}`. Le contenu n'est pas lu."""
    chemin = "/me/messages/%s/attachments" % graph.quoter(ref_message)
    try:
        r = graph.obtenir(chemin + "?$select=id,name,contentType,size,isInline,contentId")
    except graph.ErreurGraph as e:
        if e.statut not in (400, 500):
            raise
        r = graph.obtenir(chemin)  # $select refusé : appel nu (rend aussi le contenu, plus lourd)
    return list(r.get("value", []))


def lister_pieces(ref_message):
    """Pièces jointes d'un MAIL (hors images « inline ») : [{"id","nom","type","taille"}]. Le contenu n'est pas lu."""
    return analyse.analyser_pieces(lister_pieces_brutes(ref_message))


def lire_mail(ref_message):
    """Un mail complet (corps en texte, pièces listées, images du corps marquées « [image N] ») -> Message.
    Pièces listées si `hasAttachments` OU un `cid:` dans le corps (hasAttachments ne compte pas les pièces « inline »)."""
    r = graph.obtenir("/me/messages/%s?$select=%s" % (graph.quoter(ref_message), CHAMPS_MAIL))
    if analyse.pieces_a_lister(r):
        return analyse.analyser_mail(r, moi(), attachments=lister_pieces_brutes(ref_message))
    return analyse.analyser_mail(r, moi())


def lire_conversation(ref_conversation, apres_iso=None, top=30):
    """Mails d'une conversation (lecture seule, lot N18 : « la discussion a bougé »), du plus ancien au plus récent, ceux
    reçus strictement après `apres_iso`. Les brouillons sont écartés. NON ÉPROUVÉ sur le tenant réel : le filtre
    `conversationId` est celui de la documentation Graph ; toute erreur remonte et l'appelant la traite en avertissement."""
    chemin = "/me/messages?$filter=%s&$top=%d&$select=%s" % (
        graph.quoter("conversationId eq '%s'" % str(ref_conversation).replace("'", "''")), min(max(top, 1), 50),
        CHAMPS_MAIL)
    r = graph.obtenir(chemin)
    identite = moi()
    msgs = [analyse.analyser_mail(m, identite) for m in r.get("value", []) if not m.get("isDraft")]
    if apres_iso:
        seuil = analyse.epoch(apres_iso)
        msgs = [m for m in msgs if analyse.epoch(m["recu_le"]) > seuil]
    return sorted(msgs, key=lambda m: analyse.epoch(m["recu_le"]))


def retrouver_mail(internet_message_id, top=10):
    """LECTURE SEULE : mails de Graph (brouillons écartés) portant cet `internetMessageId` — un mail déplacé
    change d'id Graph, jamais d'internet message id. `GET /me/messages?$filter=internetMessageId eq '…'` avec un
    `$select` minimal : l'appelant relit le mail retenu par `lire_mail`. -> dicts Graph bruts ; le choix 0/1/N reste à
    l'appelant (`analyse.mail_retrouve` : jamais de devinette)."""
    chemin = "/me/messages?$filter=%s&$top=%d&$select=id,internetMessageId,isDraft" % (
        graph.quoter(analyse.filtre_internet_message_id(internet_message_id)), min(max(top, 1), 50))
    r = graph.obtenir(chemin)
    return [m for m in r.get("value", []) if not m.get("isDraft")]


def _nom_sur(nom):
    nom = os.path.basename((nom or "").replace("\x00", "").replace("\\", "/")).strip().lstrip(".")
    return nom or "piece"


def telecharger_piece(ref_message, piece_id, dossier):
    """Télécharge UNE pièce jointe de mail dans `dossier` (créé en 0700, fichier en 0600, jamais écrasé) ; rend le chemin.
    Pièces « fichier » et mails joints (voir `telecharger_piece_detail`) ; pas les références cloud ni les
    autres éléments joints, pas les pièces de chat."""
    return telecharger_piece_detail(ref_message, piece_id, dossier)[0]


def telecharger_piece_detail(ref_message, piece_id, dossier):
    """LECTURE SEULE : comme `telecharger_piece`, rend (chemin, mail_joint). `mail_joint` est None pour un
    fichier ; pour un MAIL JOINT (`itemAttachment` de type message) c'est son analyse (`analyse.analyser_eml` : expéditeur,
    date, objet, texte, pièces imbriquées) et le fichier écrit est un `.eml`. Voie : `GET …/attachments/{id}/$value` rend le
    MIME d'un élément joint (documentation Graph, « Get attachment »). Le type de l'élément se lit avec
    `$expand=microsoft.graph.itemattachment/item` (seulement pour un élément joint : le chemin d'un fichier est inchangé).
    Un élément joint non message et une référence cloud sont refusés, chacun avec sa phrase. Aucun nouveau droit."""
    chemin = "/me/messages/%s/attachments/%s" % (graph.quoter(ref_message), graph.quoter(piece_id))
    r = graph.obtenir(chemin)
    if r.get("@odata.type") == "#microsoft.graph.itemAttachment":
        r = graph.obtenir(chemin + "?$expand=microsoft.graph.itemattachment/item")
    nature = analyse.nature_piece_mail(r)
    if nature == "fichier":
        return _ecrire_fichier_sur(dossier, r.get("name"), base64.b64decode(r.get("contentBytes", ""))), None
    if nature != "message":
        raise ErreurConnecteur(analyse.refus_piece_mail(nature, r))
    octets, _ = graph.lire_octets(chemin + "/$value", PIECE_LECTURE_MAX)
    nom = _nom_sur(r.get("name") or (r.get("item") or {}).get("subject"))
    if not nom.lower().endswith(".eml"):
        nom += ".eml"
    return _ecrire_fichier_sur(dossier, nom, octets), analyse.analyser_eml(octets)


def _ecrire_fichier_sur(dossier, nom, octets):
    """Écrit `octets` dans `dossier` (0700) sous un nom sûr, fichier en 0600, JAMAIS écrasé (« nom (2).ext ») ; rend le chemin."""
    os.makedirs(dossier, mode=0o700, exist_ok=True)
    nom = _nom_sur(nom)
    racine, ext = os.path.splitext(nom)
    chemin, n = os.path.join(dossier, nom), 1
    while True:
        try:
            fd = os.open(chemin, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            n += 1
            chemin = os.path.join(dossier, "%s (%d)%s" % (racine, n, ext))
    with os.fdopen(fd, "wb") as f:
        f.write(octets)
    return chemin


PIECE_LECTURE_MAX = 100 * 1024 * 1024       # octets : au-delà, un fichier de chat ne se lit pas


def telecharger_piece_chat(chat_ref, ref_message, piece_id, dossier, nom=None):
    """LECTURE SEULE : télécharge UNE pièce d'un message de chat Teams (fichier partagé, type `reference`) dans
    `dossier` (0700, fichier 0600, jamais écrasé) ; rend le chemin. Voie : message de chat -> `attachments[].contentUrl` ->
    `GET /shares/u!{lien}/driveItem` -> `@microsoft.graph.downloadUrl` pré-authentifiée -> octets. Aucune écriture, aucun
    contournement : un fichier non partagé avec le titulaire (403) est dit tel quel."""
    msg = graph.obtenir("/me/chats/%s/messages/%s" % (graph.quoter(chat_ref), graph.quoter(ref_message)))
    a = analyse.piece_du_message(msg.get("attachments"), piece_id, nom)
    if a is None:
        raise ErreurConnecteur("pièce introuvable dans le message de chat (supprimée ou modifiée ?)")
    lien = analyse.lien_fichier_de_piece(a)
    if lien is None:
        raise ErreurConnecteur("pièce « %s » (%s) sans lien de fichier : non téléchargeable" % (
            a.get("name"), a.get("contentType")))
    try:
        item = graph.obtenir("/shares/%s/driveItem" % analyse.id_partage(lien))
    except graph.ErreurGraph as e:
        if e.statut in (401, 403, 404):
            raise ErreurConnecteur("fichier non accessible (HTTP %s) : il n'est pas partagé avec le titulaire, ou le lien est périmé ; "
                                   "aucun contournement" % e.statut) from e
        raise
    url = analyse.url_telechargement(item)
    if url is None:
        raise ErreurConnecteur("le lien désigne un dossier ou un élément sans fichier téléchargeable")
    if (item.get("size") or 0) > PIECE_LECTURE_MAX:
        raise ErreurConnecteur("fichier de %d octets : au-delà de la limite de lecture (%d)" % (item["size"], PIECE_LECTURE_MAX))
    octets = graph.telecharger_octets(url, PIECE_LECTURE_MAX)
    return _ecrire_fichier_sur(dossier, item.get("name") or a.get("name"), octets)


def telecharger_image_chat(chat_ref, ref_message, contenu_id, dossier, nom=None):
    """LECTURE SEULE : télécharge une IMAGE COLLÉE d'un message de chat Teams (contenu hébergé) dans `dossier`
    (0700, fichier 0600, jamais écrasé) ; rend le chemin. Voie : `GET /chats/{chat}/messages/{message}/hostedContents/
    {id}/$value` (droits `Chat.Read` déjà accordés) ; `contenu_id` est l'id extrait du HTML du message, remis TEL QUEL
    dans le chemin (déjà codé comme l'adresse l'était). Le nom garde son extension, ou prend celle du type MIME de la
    réponse (`image/png` -> `.png` ; inconnu : sans extension)."""
    chemin = "/chats/%s/messages/%s/hostedContents/%s/$value" % (
        graph.quoter(chat_ref), graph.quoter(str(ref_message or "")), contenu_id or "")
    try:
        octets, content_type = graph.lire_octets(chemin, PIECE_LECTURE_MAX)
    except graph.ErreurGraph as e:
        if e.statut in (401, 403, 404):
            raise ErreurConnecteur("image non accessible (HTTP %s) : contenu hébergé supprimé ou illisible ; "
                                   "aucun contournement" % e.statut) from e
        raise
    nom = _nom_sur(nom)
    racine, ext = os.path.splitext(nom)
    return _ecrire_fichier_sur(dossier, racine + (ext or analyse.extension_image(content_type) or ""), octets)


# ---- historique (lot N9, LECTURE SEULE) --------------------------------------

CHAMPS_MAIL_HISTO = CHAMPS_MAIL + ",isDraft"
DOSSIERS_HISTO = {"recus": ("/me/messages", "receivedDateTime"),
                  "envoyes": ("/me/mailFolders/sentitems/messages", "sentDateTime")}
PAGES_CHATS_HISTO = 60
SAUT_PAGES_MAX = 400      # repli sans `$filter` : pages parcourues (sans rien écrire) pour retrouver le point de reprise


def lister_chats_historique():
    """Tous les chats du compte (membres inclus) pour le rattrapage : ([{"canal": Canal, "apercu": date UTC du dernier
    message ou None}], tronque). Le chat de notes n'y figure pas (hors `/me/chats`)."""
    identite = moi()
    elements, tronque = graph.pages("/me/chats?$expand=lastMessagePreview,members&$top=50", PAGES_CHATS_HISTO)
    return [{"canal": analyse.analyser_canal(c, identite),
             "apercu": analyse.vers_utc_iso((c.get("lastMessagePreview") or {}).get("createdDateTime"))}
            for c in elements], tronque


def _lire_page_historique(base, champ, avant_raw, suite):
    """(réponse Graph, brut des éléments à traiter). `suite` : nextLink de la page précédente. `avant_raw` : date BRUTE
    du plus ancien élément déjà lu (reprise) : `$filter champ le …` ; si Graph refuse le filtre (400), repli : on
    reparcourt les pages depuis le haut, sans rien traiter, jusqu'à passer sous cette date."""
    if suite:
        r = graph.obtenir(suite)
        return r
    if not avant_raw:
        return graph.obtenir(base)
    sep = "&" if "?" in base else "?"
    try:
        return graph.obtenir("%s%s$filter=%s%%20le%%20%s" % (base, sep, champ, avant_raw))
    except graph.ErreurGraph as e:
        if e.statut != 400:
            raise
    r = graph.obtenir(base)
    for _ in range(SAUT_PAGES_MAX):
        el = r.get("value", [])
        if not el or analyse.epoch(el[-1].get(champ)) <= analyse.epoch(avant_raw) or not r.get("@odata.nextLink"):
            return r
        r = graph.obtenir(r["@odata.nextLink"])
    return r


def page_messages_chat(chat_ref, suite=None, avant_raw=None, top=50):
    """Une page de messages d'un chat, du plus récent au plus ancien : {"messages":[Message] (système et supprimés
    écartés), "suite": nextLink|None, "plus_ancien": date BRUTE du dernier élément|None}. Lève ErreurGraph (403 possible)."""
    base = "/me/chats/%s/messages?$top=%d&$orderby=createdDateTime%%20desc" % (graph.quoter(chat_ref), min(max(top, 1), 50))
    r = _lire_page_historique(base, "createdDateTime", avant_raw, suite)
    brut = r.get("value", [])
    identite = moi()
    msgs = [m for m in (analyse.analyser_message_chat(b, chat_ref, identite) for b in brut) if m]
    return {"messages": msgs, "suite": r.get("@odata.nextLink"),
            "plus_ancien": brut[-1].get("createdDateTime") if brut else None}


def page_mails(dossier, suite=None, avant_raw=None, debut_iso=None, top=30):
    """Une page de mails (`dossier` : "recus" = tous dossiers, "envoyes" = éléments envoyés), du plus récent au plus
    ancien. Les brouillons sont écartés ; l'arrêt a lieu quand la date dépasse `debut_iso` (`fini` vrai, éléments
    antérieurs écartés). {"messages":[Message avec destinataires], "canaux":[Canal], "suite", "plus_ancien", "fini"}.
    Pièces non listées (un appel par mail serait trop lourd) : `a_pieces` seulement."""
    chemin, champ = DOSSIERS_HISTO[dossier]
    base = "%s?$top=%d&$orderby=%s%%20desc&$select=%s" % (chemin, min(max(top, 1), 50), champ, CHAMPS_MAIL_HISTO)
    r = _lire_page_historique(base, champ, avant_raw, suite)
    brut = r.get("value", [])
    identite, msgs, canaux, fini = moi(), [], {}, False
    seuil = analyse.epoch(debut_iso) if debut_iso else None
    for m in brut:
        if seuil is not None and analyse.epoch(m.get(champ)) < seuil:
            fini = True
            continue
        if m.get("isDraft"):
            continue
        msgs.append(analyse.analyser_mail(m, identite))
        c = analyse.canal_mail(m)
        canaux.setdefault(c["ref"], c)
    nxt = r.get("@odata.nextLink")
    return {"messages": msgs, "canaux": list(canaux.values()), "suite": None if fini else nxt,
            "plus_ancien": brut[-1].get(champ) if brut else None, "fini": fini or not nxt}


# ---- collecte ---------------------------------------------------------------

def _collecter_mails(curseurs, options, identite, sortie):
    top = int(options.get("top_mails", 25))
    r = graph.obtenir("/me/messages?$top=%d&$orderby=receivedDateTime%%20desc&$select=%s" % (top, CHAMPS_MAIL))
    recus = r.get("value", [])
    initiale = "mails_vus" not in curseurs
    vus = set(curseurs.get("mails_vus") or [])
    canaux = {}
    for m in recus:
        if not initiale and m.get("id") in vus:
            continue
        msg = analyse.analyser_mail(m, identite)
        if analyse.pieces_a_lister(m):       # hasAttachments OU cid: (les pièces « inline » ne comptent pas dedans)
            try:
                # le listage rend aussi les images « inline » (cid:), marquées dans le corps du texte
                msg = analyse.analyser_mail(m, identite, attachments=lister_pieces_brutes(m["id"]))
            except ErreurConnecteur as e:
                sortie["avertissements"].append("mail %s : pièces illisibles (%s)" % (m["id"][:12], e))
        sortie["messages"].append(msg)
        canal = analyse.canal_mail(m)
        canaux.setdefault(canal["ref"], canal)
    sortie["canaux"] += list(canaux.values())
    sortie["curseurs"]["mails_vus"] = analyse.fusion_mails_vus([m["id"] for m in recus], curseurs.get("mails_vus"))
    return initiale


def _collecter_agenda(curseurs, options, sortie):
    debut, fin = analyse.fenetre_agenda(int(options.get("jours_agenda", 14)))
    chemin = ("/me/calendarView?startDateTime=%s&endDateTime=%s&$top=100&$select=%s"
              % (debut, fin, CHAMPS_AGENDA))
    elements, tronque = graph.pages(chemin, max_pages=10, en_tetes=PREFER_UTC)
    if tronque:
        sortie["avertissements"].append("agenda : plus de 1000 événements, lecture tronquée")
    initiale = "agenda" not in curseurs
    avant = curseurs.get("agenda") or {}
    nouveau = {}
    for raw in elements:
        ev = analyse.analyser_evenement(raw)
        nouveau[ev["ref_evenement"]] = ev["signature"]
        ancien = avant.get(ev["ref_evenement"])
        ev["changement"] = "nouveau" if ancien is None else ("inchange" if ancien == ev["signature"] else "modifie")
        sortie["evenements"].append(ev)
    sortie["curseurs"]["agenda"] = nouveau
    return initiale


def lire_agenda(debut_iso, fin_iso):
    """LECTURE SEULE, à la demande : les événements de [debut, fin[ (UTC ISO), même forme que la collecte
    (`analyser_evenement`), hors fenêtre de 14 jours de la collecte. `changement` = « inchange » : rien à signaler."""
    chemin = ("/me/calendarView?startDateTime=%s&endDateTime=%s&$top=100&$select=%s" % (debut_iso, fin_iso, CHAMPS_AGENDA))
    elements, tronque = graph.pages(chemin, max_pages=5, en_tetes=PREFER_UTC)
    evs = []
    for raw in elements:
        ev = analyse.analyser_evenement(raw)
        ev["changement"] = "inchange"
        evs.append(ev)
    return evs, tronque


def lire_evenement(ref):
    """LECTURE SEULE, à la demande : un événement par id Graph, sinon par iCalUId (une série peut rendre
    plusieurs occurrences). -> liste d'événements analysés (vide si rien)."""
    ref = (ref or "").strip()
    try:
        raw = graph.obtenir("/me/events/%s?$select=%s" % (graph.quoter(ref), CHAMPS_AGENDA), en_tetes=PREFER_UTC)
        ev = analyse.analyser_evenement(raw)
        ev["changement"] = "inchange"
        return [ev]
    except graph.ErreurGraph as e:
        if e.statut not in (400, 404):
            raise
    uid = ref.replace("'", "''")
    elements, _ = graph.pages("/me/events?$filter=iCalUId%%20eq%%20'%s'&$top=20&$select=%s" % (
        graph.urllib_quote(uid), CHAMPS_AGENDA), max_pages=1, en_tetes=PREFER_UTC)
    evs = []
    for raw in elements:
        ev = analyse.analyser_evenement(raw)
        ev["changement"] = "inchange"
        evs.append(ev)
    return evs


def _relire_chat_bouge(chat_id, cur, lm, identite, sortie, illisibles):
    """(messages, echec) : messages neufs d'un chat dont l'aperçu a bougé (relecture depuis le curseur, sinon
    l'aperçu seul) ; `echec` vrai si la relecture a échoué hors 403 (le curseur ne doit pas avancer)."""
    echec = False
    if cur is not None:
        try:
            return [analyse.analyser_message_chat(m, chat_id, identite) for m in _lire_brut(chat_id, cur[0], 20,
                                                                                   sortie["avertissements"])], False
        except graph.ErreurGraph as e:
            if e.statut == 403:
                illisibles.add(chat_id)
            else:
                echec = True
                sortie["avertissements"].append("%s %s : relecture impossible (%s), curseur non avancé, relu à la "
                                                "prochaine passe" % (MARQUE_ILLISIBLE, chat_id[:14], e))
    return [analyse.analyser_message_chat(lm, chat_id, identite)], echec


def _collecter_chats(curseurs, options, identite, sortie):
    elements, tronque = graph.pages("/me/chats?$expand=lastMessagePreview,members&$top=50", PAGES_CHATS_MAX)
    if tronque:
        sortie["avertissements"].append("chats : %d pages lues, liste tronquée" % PAGES_CHATS_MAX)
    initiale = "chats" not in curseurs
    cur_chats = dict(curseurs.get("chats") or {})
    nouveaux = dict(cur_chats)
    par_id = {c["id"]: c for c in elements}
    illisibles, deja = set(), set()
    complet = bool(options.get("complet_chats"))
    for c in elements:
        lm = c.get("lastMessagePreview") or {}
        date = lm.get("createdDateTime")
        if not date:
            continue  # chat sans message
        cur = cur_chats.get(c["id"])
        if not initiale and not analyse.chat_a_bouge(date, cur):
            continue
        echec = False
        if initiale and complet:
            try:
                msgs = [analyse.analyser_message_chat(m, c["id"], identite) for m in _lire_brut(c["id"], None, 20)]
            except graph.ErreurGraph as e:
                if e.statut == 403:
                    illisibles.add(c["id"])
                else:
                    echec = True
                    sortie["avertissements"].append("%s %s : relecture impossible (%s), curseur non avancé"
                                                    % (MARQUE_ILLISIBLE, c["id"][:14], e))
                msgs = [analyse.analyser_message_chat(lm, c["id"], identite)]
        elif initiale:
            msgs = [analyse.analyser_message_chat(lm, c["id"], identite)]
        else:
            msgs, echec = _relire_chat_bouge(c["id"], cur, lm, identite, sortie, illisibles)
        msgs = [m for m in msgs if m]
        sortie["messages"] += msgs
        sortie["canaux"].append(analyse.analyser_canal(c, identite))
        nouveau_cur = analyse.curseur_chat_apres(cur, date, lm.get("id"), echec)
        if nouveau_cur is None:
            nouveaux.pop(c["id"], None)
        else:
            nouveaux[c["id"]] = nouveau_cur
        deja.add(c["id"])
    # chats chauds (mode conversation) : toujours relus, même si l'aperçu n'a pas bougé
    for ref in options.get("chats_chauds") or []:
        if ref in deja:
            continue
        cur = nouveaux.get(ref)
        try:
            brut = _lire_brut(ref, cur[0] if cur else None, 20, sortie["avertissements"])
        except graph.ErreurGraph as e:
            if e.statut == 403:
                illisibles.add(ref)
            else:
                sortie["avertissements"].append("%s %s (chat chaud) : %s" % (MARQUE_ILLISIBLE, ref[:14], e))
            continue
        if not brut:
            continue
        sortie["messages"] += [m for m in (analyse.analyser_message_chat(b, ref, identite) for b in brut) if m]
        derniere = brut[-1]
        nouveaux[ref] = [derniere.get("createdDateTime"), derniere.get("id")]
        raw_chat = par_id.get(ref)
        if raw_chat is None:
            try:
                raw_chat = graph.obtenir("/me/chats/%s?$expand=members" % graph.quoter(ref))
            except graph.ErreurGraph:
                raw_chat = {"id": ref}
        sortie["canaux"].append(analyse.analyser_canal(raw_chat, identite))
    if illisibles:
        sortie["avertissements"].append("chats : %d illisible(s) (403), ignorés" % len(illisibles))
    sortie["curseurs"]["chats"] = nouveaux
    _relire_reactions(options, identite, sortie)
    return initiale


def _relire_reactions(options, identite, sortie):
    """relit les `TOP_REACTIONS` derniers messages des chats `options["reactions_a_relire"]` (choisis et bornés
    par l'appelant), pour leurs réactions seulement (aucun message rendu : la collecte normale s'en charge). Un appel par
    chat ; arrêt au premier 429 (la passe recule) ou erreur hors 403/404, jamais d'échec de la section. Rend dans
    `sortie["reactions"]` : [{"canal_ref", "messages": [{"ref_message", "reactions"}]}]."""
    for ref in options.get("reactions_a_relire") or []:
        if graph.STATS["par_statut"].get(429):      # Microsoft limite déjà cette passe : on n'insiste pas
            break
        try:
            brut = _lire_brut(ref, None, TOP_REACTIONS)
        except graph.ErreurGraph as e:
            sortie["avertissements"].append("réactions du chat %s non relues (%s)" % (ref[:14], e))
            if e.statut in (403, 404):
                continue
            break
        sortie["reactions"].append({"canal_ref": ref, "messages": [
            {"ref_message": b.get("id"), "reactions": analyse.reactions_message(b.get("reactions") or [], identite)}
            for b in brut if b.get("id")]})


def _collecter_notes(curseurs, options, identite, sortie):
    """Chats de notes du titulaire (`options["chats_notes"]`, ex. « 48:notes »), hors liste `/me/chats` : un appel Graph par
    chat (`lire_chat`), curseur propre `curseurs["notes"][ref]`. Section « initiale » tant que la clé `notes` manque
    du curseur (premier passage : tout est rendu, l'appelant l'enregistre `clos`, aucun réveil)."""
    refs = list(options.get("chats_notes") or [])
    if not refs:
        return False
    initiale = "notes" not in curseurs
    anciens = dict(curseurs.get("notes") or {})
    nouveaux = dict(anciens)
    for ref in refs:
        cur = anciens.get(ref)
        try:
            brut = _lire_brut(ref, cur[0] if cur else None, 20, sortie["avertissements"])
        except graph.ErreurGraph as e:      # page 1 illisible : la section échoue (comme avant), le chat est nommé
            raise graph.ErreurGraph("%s %s : %s" % (MARQUE_ILLISIBLE, ref[:14], e), statut=e.statut,
                                    code=getattr(e, "code", None)) from e
        msgs = [m for m in (analyse.analyser_message_chat(b, ref, identite) for b in brut) if m]
        sortie["messages"] += msgs
        sortie["canaux"].append(analyse.canal_notes(ref))
        nouveau = analyse.curseur_notes_apres(cur, brut)
        if nouveau is not None:
            nouveaux[ref] = nouveau
    sortie["curseurs"]["notes"] = nouveaux
    return initiale


def reinitialiser_statistiques():
    """Remet à zéro le compteur d'appels Graph du processus."""
    graph.reinitialiser_statistiques()


def statistiques():
    """Appels Graph depuis la dernière remise à zéro : {appels, par_statut, http_429, retry_after_max_s, attente_s}."""
    return graph.statistiques()


def collecter(curseurs, options=None):
    """Une passe de lecture. `options` : {"top_mails":25, "jours_agenda":14, "chats_chauds":[ref], "complet_chats":False,
    "chats_notes":[ref], "seulement_notes":False}. `seulement_notes` (hors créneau) : ne lit QUE les chats de notes
    (un appel Graph par chat), les curseurs des autres sections sont conservés tels quels.

    Rend {"canaux","messages","evenements","curseurs","avertissements","premiere_passe","sections_initiales",
    "sections_en_echec"} :
    - `messages` : mails neufs (hors ids déjà vus), messages Teams neufs d'autrui ET du titulaire (`de_titulaire` les
      distingue ; l'orchestrateur décide des réveils), triés par `recu_le` ;
    - `canaux` : ceux des messages rendus (pas les ~500 chats à chaque passe) ;
    - `evenements` : TOUS ceux de la fenêtre, chacun avec `changement` = nouveau | modifie | inchange (champ
      ajouté au contrat) et `toute_journee` ;
    - `premiere_passe` : True si les curseurs sont vides ou si une section est initiale (tout est rendu, ne rien
      réveiller) ; `sections_initiales` précise lesquelles ;
    - une section qui échoue (hors authentification) ne fait pas échouer la collecte : `sections_en_echec` +
      `avertissements`, et son curseur est conservé. Si TOUTES échouent, ou si l'authentification est morte,
      `ErreurConnecteur` est levée (santé).
    Premier passage : pour les chats, seul le dernier message de chaque chat (l'aperçu) est rendu ;
    `complet_chats=True` relit en plus 20 messages par chat (1 appel par chat, ~500 : à éviter en routine).
    """
    curseurs = dict(curseurs or {})
    options = options or {}
    identite = moi()
    sortie = {"canaux": [], "messages": [], "evenements": [], "avertissements": [], "reactions": [],
              "curseurs": {"v": 1, "mails_vus": curseurs.get("mails_vus"), "chats": curseurs.get("chats"),
                           "agenda": curseurs.get("agenda"), "notes": curseurs.get("notes"),
                           "limites_signalees": list(curseurs.get("limites_signalees") or [])},
              "sections_initiales": [], "sections_en_echec": []}
    erreurs = []
    sections = [("mails", lambda: _collecter_mails(curseurs, options, identite, sortie)),
                ("agenda", lambda: _collecter_agenda(curseurs, options, sortie)),
                ("chats", lambda: _collecter_chats(curseurs, options, identite, sortie)),
                ("notes", lambda: _collecter_notes(curseurs, options, identite, sortie))]
    if options.get("seulement_notes"):
        sections = [x for x in sections if x[0] == "notes"]
    elif options.get("seulement_teams"):        # passe Teams (chats + chat de notes), ni mails ni agenda
        sections = [x for x in sections if x[0] in ("chats", "notes")]
        if not options.get("chats_notes"):
            sections = [x for x in sections if x[0] != "notes"]
    elif options.get("sans_teams"):             # passe mails + agenda (Teams a sa propre passe)
        sections = [x for x in sections if x[0] in ("mails", "agenda")]
    elif not options.get("chats_notes"):
        sections = [x for x in sections if x[0] != "notes"]
    for nom, fonction in sections:
        avant = {k: list(v) for k, v in sortie.items() if isinstance(v, list)}
        try:
            if fonction():
                sortie["sections_initiales"].append(nom)
        except auth.ErreurAuth:
            raise
        except ErreurConnecteur as e:
            erreurs.append(e)
            sortie["sections_en_echec"].append(nom)
            sortie["avertissements"].append("%s : %s" % (nom, e))
            for k, v in avant.items():  # rien de partiel d'une section en échec
                if k not in ("avertissements", "sections_en_echec", "sections_initiales"):
                    sortie[k] = v
    if erreurs and len(erreurs) == len(sections):
        raise erreurs[0]
    cur = sortie["curseurs"]
    for cle in ("mails_vus", "chats", "agenda", "notes"):
        if cur[cle] is None:
            del cur[cle]  # section jamais réussie : reste « initiale »
    if "canaux_equipe" not in cur["limites_signalees"]:
        cur["limites_signalees"].append("canaux_equipe")
        sortie["avertissements"].append(LIMITE_CANAUX)
    sortie["messages"].sort(key=lambda m: analyse.epoch(m["recu_le"]))
    # un canal par ref
    uniques = {}
    for c in sortie["canaux"]:
        uniques.setdefault(c["ref"], c)
    sortie["canaux"] = list(uniques.values())
    sortie["premiere_passe"] = (not curseurs) or bool(sortie["sections_initiales"])
    return sortie


# ---- ÉCRITURES (appelées par `services` après regles.controler_envoi ; jamais par un test) ----------------

def envoyer_chat(chat_ref, contenu, html=True, *, autorisation=None):
    """ÉCRITURE : poste un message dans un chat Teams au nom du titulaire. `html=True` : `contenu` est du HTML déjà
    prêt, envoyé tel quel ; `html=False` : texte brut, converti (échappé, sauts de ligne, listes `- `).
    `autorisation` : obligatoire, issue d'un pre-flight confirmé, pour ce canal ; sinon `ErreurAutorisation`.
    Rend {"ref_message": id Graph du message créé (champ `id` de la réponse) ou None, "http": statut}."""
    base.exiger_autorisation(autorisation, "message", chat_ref)
    statut, r = graph.poster("/chats/%s/messages" % graph.quoter(chat_ref), analyse.corps_message_chat(contenu, html))
    return {"ref_message": r.get("id") if isinstance(r, dict) else None, "http": statut}


def envoyer_nouveau_chat(ref_pseudo, cible, contenu_html, *, autorisation=None):
    """ÉCRITURE : premier message à une personne sans chat à deux connu. Trois temps, au moment de l'envoi
    seulement :
    1. `POST /chats` oneOnOne (titulaire + `cible["utilisateur"]`, id AAD ou UPN) : Graph rend le chat existant s'il y en a un
       (jamais de doublon). Un échec ou un délai ici est CERTAIN pour le message (rien n'est posté) ;
    2. membres relus (`GET /chats/{id}/members`) et comparés (`noyau.chat.ecart_membres`) : un écart = `ErreurMembresEcart`,
       rien n'est posté ;
    3. `POST /chats/{id}/messages` : comme `envoyer_chat` (incertain sur 5xx ou délai, jamais rejoué) ; l'exception porte alors
       `chat_id`, pour que la base retrouve le chat.
    `autorisation` : pre-flight d'action `message` pour le canal pseudo `ref_pseudo` (`chat-nouveau:<personne>`).
    Rend {"chat_id", "ref_message", "http", "http_creation", "membres"}."""
    from ...noyau import chat as chatpur
    base.exiger_autorisation(autorisation, "message", ref_pseudo)
    identite = moi()
    try:
        corps = analyse.corps_creation_chat_1a1(identite.get("compte_id"), (cible or {}).get("utilisateur"))
    except ValueError as e:
        raise ErreurConnecteur(str(e))
    try:
        statut_creation, r = graph.poster("/chats", corps)
    except graph.ErreurEnvoiIncertain as e:
        # le chat a peut-être été créé, mais AUCUN message n'est parti : certain pour l'envoi (un nouvel essai rendra le chat)
        raise ErreurConnecteur("création du chat d'issue inconnue (%s) : aucun message n'est parti" % e)
    chat_id = r.get("id") if isinstance(r, dict) else None
    if not chat_id:
        raise ErreurConnecteur("création du chat : réponse de Graph sans identifiant (HTTP %s), aucun message n'est parti"
                               % statut_creation)
    if r.get("chatType") not in (None, "oneOnOne"):
        raise ErreurMembresEcart("chat %s rendu par Graph de type %s, pas un chat à deux : aucun message n'est parti"
                                 % (chat_id, r.get("chatType")), chat_id, ["type %s" % r.get("chatType")])
    try:
        membres = membres_chat(chat_id)
    except ErreurConnecteur as e:
        raise ErreurConnecteur("membres du chat créé non relus (%s) : aucun message n'est parti" % e)
    ecarts = chatpur.ecart_membres(membres, identite, cible)
    if ecarts:
        raise ErreurMembresEcart("chat %s : membres relus inattendus (%s) ; aucun message n'est parti"
                                 % (chat_id, " ; ".join(ecarts)), chat_id, ecarts)
    try:
        statut, rm = graph.poster("/chats/%s/messages" % graph.quoter(chat_id), analyse.corps_message_chat(contenu_html, True))
    except Exception as e:
        e.chat_id = chat_id
        raise
    return {"chat_id": chat_id, "ref_message": rm.get("id") if isinstance(rm, dict) else None, "http": statut,
            "http_creation": statut_creation, "membres": membres}


class ErreurGroupeIncertain(graph.ErreurEnvoiIncertain):
    """Création d'une discussion à plusieurs d'issue inconnue (délai, 5xx, réponse sans identifiant) : un groupe a PEUT-ÊTRE été
    créé, aucun message n'est parti. Incertain pour l'envoi : la réservation est gardée, un nouvel essai créerait un second
    groupe (Graph ne réutilise pas un groupe) ; vérifier Teams puis `envoi resoudre`."""


def envoyer_nouveau_groupe(ref_pseudo, cibles, contenu_html, *, sujet=None, chat_id=None, autorisation=None):
    """ÉCRITURE : premier message dans une NOUVELLE discussion Teams à plusieurs. Au moment de l'envoi seulement :
    1. `POST /chats` `chatType: group` (titulaire + chaque `cibles[i]["utilisateur"]`, tous owner, `topic` = `sujet` s'il est
       donné). Graph crée un nouveau chat À CHAQUE appel : un délai, un 5xx ou une réponse sans identifiant est INCERTAIN
       (`ErreurGroupeIncertain`, jamais rejoué) ; un refus 4xx est certain (rien n'est créé). `chat_id` donné (groupe déjà créé
       par un essai précédent, resté sans message) : pas de création, on passe à 2 ;
    2. le chat rendu doit être `group` et ses membres relus (`GET /chats/{id}/members`) EXACTEMENT le titulaire et les cibles
       (`noyau.chat.ecart_membres_groupe`) : sinon `ErreurMembresEcart`, rien n'est posté ;
    3. `POST /chats/{id}/messages` : comme `envoyer_chat` (incertain sur 5xx ou délai, jamais rejoué).
    Toute exception levée après la création porte `chat_id` (le groupe existe : la base le retient pour ne pas en créer un autre).
    `autorisation` : pre-flight d'action `message` pour le canal pseudo `ref_pseudo` (`chat-groupe-nouveau:<ids>`).
    Rend {"chat_id", "ref_message", "http", "http_creation", "membres", "cree"}."""
    from ...noyau import chat as chatpur
    base.exiger_autorisation(autorisation, "message", ref_pseudo)
    identite = moi()
    statut_creation, cree = None, False
    if not chat_id:
        try:
            corps = analyse.corps_creation_chat_groupe(identite.get("compte_id"), [c.get("utilisateur") for c in cibles or []],
                                                       sujet)
        except ValueError as e:
            raise ErreurConnecteur(str(e))
        try:
            statut_creation, r = graph.poster("/chats", corps)
        except graph.ErreurEnvoiIncertain as e:
            raise ErreurGroupeIncertain("création de la discussion d'issue inconnue (%s) : un groupe a peut-être été créé, aucun "
                                        "message n'est parti ; vérifier Teams avant tout nouvel essai" % e,
                                        statut=getattr(e, "statut", None))
        chat_id = r.get("id") if isinstance(r, dict) else None
        if not chat_id:
            raise ErreurGroupeIncertain("création de la discussion : réponse de Graph sans identifiant (HTTP %s) ; un groupe a "
                                        "peut-être été créé, aucun message n'est parti" % statut_creation)
        cree = True
        if r.get("chatType") not in (None, "group"):
            raise ErreurMembresEcart("chat %s rendu par Graph de type %s, pas une discussion à plusieurs : aucun message n'est "
                                     "parti" % (chat_id, r.get("chatType")), chat_id, ["type %s" % r.get("chatType")])
    try:
        membres = membres_chat(chat_id)
    except ErreurConnecteur as e:
        err = ErreurConnecteur("membres de la discussion %s non relus (%s) : aucun message n'est parti" % (chat_id, e))
        err.chat_id = chat_id
        raise err
    ecarts = chatpur.ecart_membres_groupe(membres, identite, cibles)
    if ecarts:
        raise ErreurMembresEcart("discussion %s : membres relus inattendus (%s) ; aucun message n'est parti"
                                 % (chat_id, " ; ".join(ecarts)), chat_id, ecarts)
    try:
        statut, rm = graph.poster("/chats/%s/messages" % graph.quoter(chat_id), analyse.corps_message_chat(contenu_html, True))
    except Exception as e:
        e.chat_id = chat_id
        raise
    return {"chat_id": chat_id, "ref_message": rm.get("id") if isinstance(rm, dict) else None, "http": statut,
            "http_creation": statut_creation, "membres": membres, "cree": cree}


def reagir(chat_ref, ref_message, reaction, retirer=False, *, autorisation=None):
    """ÉCRITURE : pose (ou retire) une réaction Teams sur un message de chat, au nom du titulaire.
    `POST /chats/{chat}/messages/{message}/setReaction` (ou `unsetReaction`), corps `{"reactionType": …}`, 204 sans
    corps. Chemin `/chats/...` : sous `/me/chats/...` Graph répond 404 (mesuré le 16/10). Jamais rejouée sur 5xx ni
    délai dépassé (`ErreurEnvoiIncertain`, comme `graph.poster`). `reaction` : voir `analyse.valider_reaction`.
    `autorisation` : obligatoire (pre-flight d'action `reaction`, ce canal). Rend {"http": statut}."""
    base.exiger_autorisation(autorisation, "reaction", chat_ref)
    try:
        valeur = analyse.valider_reaction(reaction)
    except ValueError as e:
        raise ErreurConnecteur(str(e))
    statut, _ = graph.poster("/chats/%s/messages/%s/%s" % (graph.quoter(chat_ref), graph.quoter(str(ref_message)),
                                                          "unsetReaction" if retirer else "setReaction"),
                             analyse.corps_reaction(valeur))
    return {"http": statut}


def valider_reaction(texte):
    """Voir `analyse.valider_reaction` (ValueError si la réaction n'est pas valable)."""
    return analyse.valider_reaction(texte)


def envoyer_mail_titulaire(sujet, texte, *, autorisation=None):
    """ÉCRITURE : un mail en texte brut au titulaire SEUL (l'adresse est celle du compte), copie en éléments envoyés.
    `autorisation` : obligatoire (pre-flight d'action `mail`)."""
    base.exiger_autorisation(autorisation, "mail")
    adresse = moi().get("mail")
    if not adresse:
        raise ErreurConnecteur("adresse du compte introuvable (/me)")
    statut, _ = graph.poster("/me/sendMail", analyse.corps_mail(sujet, texte, adresse))
    return {"http": statut}


# ---- ÉCRITURES DE MAIL (lot N19) : transférer, répondre, créer ------------------------------
# Prudence extrême sur les destinataires :
# 1. brouillon créé par Graph (`createForward`, `createReply` — jamais `createReplyAll` — ou `POST /me/messages`), avec
#    `toRecipients`, `ccRecipients` ET `bccRecipients` posés explicitement (vides si aucun) : rien n'est hérité de l'origine ;
# 2. pièces locales ajoutées (`POST /me/messages/{brouillon}/attachments`, fileAttachment) ;
# 3. brouillon RELU (`GET /me/messages/{brouillon}?$select=toRecipients,ccRecipients,bccRecipients,subject,hasAttachments`
#    et `/attachments?$select=name,size,isInline`) et comparé à la déclaration : tout écart de destinataires ou de pièces, ou
#    une relecture impossible = AUCUN envoi, brouillon supprimé (échec CERTAIN : `ErreurDestinatairesEcart`,
#    `ErreurPiecesEcart`, `ErreurBrouillon`) ;
# 4. `POST /me/messages/{brouillon}/send`. Un échec ou délai à cette étape est INCERTAIN (`ErreurEnvoiIncertain`) : le brouillon
#    n'est PAS supprimé (le mail peut être parti). Aucun POST n'est rejoué sur 5xx / délai.

def _supprimer_brouillon(brouillon_id):
    """Tentative unique, sans rejeu. Rend True si le brouillon est supprimé."""
    if not brouillon_id:
        return None
    try:
        graph.supprimer("/me/messages/%s" % graph.quoter(brouillon_id))
        return True
    except Exception:       # noqa: BLE001 : la suppression est un nettoyage, jamais une raison d'envoyer
        return False


def _avant_envoi(brouillon_id, fn):
    """Exécute une étape d'avant l'envoi : toute erreur est un échec CERTAIN (rien n'est parti) ; le brouillon est supprimé."""
    try:
        return fn()
    except (base.ErreurBrouillon, base.ErreurAutorisation):
        raise
    except Exception as e:      # noqa: BLE001
        sup = _supprimer_brouillon(brouillon_id)
        raise base.ErreurBrouillon("échec avant l'envoi, rien n'est parti (%s : %s)%s" % (
            type(e).__name__, str(e)[:200], "" if brouillon_id else " ; un brouillon a pu rester dans Brouillons"),
            brouillon_id=brouillon_id, brouillon_supprime=sup) from e


def _controle_entrees(to, cc, pieces, interdits):
    attendus = {"to": [], "cc": [], "bcc": []}
    for role, liste in (("to", to), ("cc", cc)):
        for a in liste or []:
            n = mailpur.normaliser_adresse(a)
            if n is None:
                raise ErreurConnecteur("adresse illisible : %r" % (a,))
            if n not in attendus[role]:
                attendus[role].append(n)
    if not attendus["to"]:
        raise ErreurConnecteur("aucun destinataire principal")
    noirs = mailpur.liste_noire(attendus, interdits or ())
    if noirs:
        raise ErreurConnecteur("destinataire en liste noire : %s" % ", ".join(t["adresse"] for t in noirs))
    total = 0
    for p in pieces or []:
        if len(p["contenu"]) > mailpur.PIECE_MAX:
            raise ErreurConnecteur("pièce %s trop grosse : à joindre à la main" % p["nom"])
        total += len(p["contenu"])
    if total > mailpur.PIECES_TOTAL_MAX:
        raise ErreurConnecteur("pièces trop grosses au total : à joindre à la main")
    return attendus


def _joindre(bid, p):
    """Joint UNE pièce locale au brouillon `bid` (déjà « quoté ») : en un POST jusqu'à 3 Mo, sinon par session d'envoi
    (`createUploadSession`, morceaux de ~3,9 Mo en `PUT` vers l'`uploadUrl`, comme Outlook ;). Toute erreur est un
    échec CERTAIN d'avant l'envoi (`_avant_envoi` supprime le brouillon)."""
    contenu = p["contenu"]
    if not mailpur.par_session(len(contenu)):
        return graph.poster("/me/messages/%s/attachments" % bid, analyse.corps_piece(p["nom"], contenu, p.get("mime")))
    _, session = graph.poster("/me/messages/%s/attachments/createUploadSession" % bid,
                              analyse.corps_session_piece(p["nom"], len(contenu), p.get("mime")))
    url = (session or {}).get("uploadUrl")
    if not url:
        raise ErreurConnecteur("createUploadSession n'a pas rendu d'uploadUrl pour %s" % p["nom"])
    statut = None
    for debut, fin in mailpur.morceaux(len(contenu)):
        statut, _ = graph.televerser_morceau(url, contenu, debut, fin, len(contenu))
    # le dernier morceau rend 201 (200 avant) ; la relecture du brouillon (nom, taille) reste le juge : pièce incomplète = aucun envoi
    return statut


def _verifier_et_envoyer(brouillon_id, attendus, pieces, pieces_origine):
    """Ajoute les pièces locales, RELIT le brouillon, le compare à la déclaration, puis l'envoie. Voir le bloc ci-dessus."""
    bid = graph.quoter(brouillon_id)
    for p in pieces or []:
        _avant_envoi(brouillon_id, lambda p=p: _joindre(bid, p))
    try:
        raw = graph.obtenir("/me/messages/%s?$select=toRecipients,ccRecipients,bccRecipients,subject,hasAttachments" % bid)
        elements, _ = graph.pages("/me/messages/%s/attachments?$select=name,size,isInline" % bid, max_pages=3)
    except Exception as e:      # noqa: BLE001 : relecture impossible = fail closed
        sup = _supprimer_brouillon(brouillon_id)
        raise base.ErreurBrouillon("brouillon non relu (%s : %s) : AUCUN envoi, brouillon %s" % (
            type(e).__name__, str(e)[:160], "supprimé" if sup else "à supprimer à la main"),
            brouillon_id=brouillon_id, brouillon_supprime=sup) from e
    reels = analyse.destinataires_brouillon(raw)
    cmp_ = mailpur.comparer_destinataires(attendus, reels)
    if not cmp_["ok"]:
        sup = _supprimer_brouillon(brouillon_id)
        raise base.ErreurDestinatairesEcart(
            "destinataires du brouillon différents de la déclaration : AUCUN envoi, brouillon %s (%s)" % (
                "supprimé" if sup else "à supprimer à la main", mailpur.libelle_ecart(attendus, reels)),
            attendus, reels, cmp_["ecarts"], brouillon_id=brouillon_id, brouillon_supprime=sup)
    annoncees = [{"nom": p["nom"], "taille": len(p["contenu"])} for p in pieces or []] + list(pieces_origine or [])
    vues = analyse.pieces_brouillon(elements)
    cmp_p = mailpur.comparer_pieces(annoncees, vues)
    if not cmp_p["ok"]:
        sup = _supprimer_brouillon(brouillon_id)
        raise base.ErreurPiecesEcart("pièces du brouillon différentes de celles annoncées : AUCUN envoi, brouillon %s (%s)" % (
            "supprimé" if sup else "à supprimer à la main", " ; ".join(cmp_p["ecarts"])),
            cmp_p["ecarts"], brouillon_id=brouillon_id, brouillon_supprime=sup)
    try:
        statut, _ = graph.poster("/me/messages/%s/send" % bid, {})
    except graph.ErreurEnvoiIncertain:
        raise                   # incertain : le brouillon reste (il a pu partir)
    except ErreurConnecteur as e:
        sup = _supprimer_brouillon(brouillon_id)    # refus certain (4xx) ou échec avant l'envoi
        raise base.ErreurBrouillon("envoi refusé, rien n'est parti (%s)" % str(e)[:200], brouillon_id=brouillon_id,
                                   brouillon_supprime=sup) from e
    return {"http": statut, "ref_message": brouillon_id, "brouillon_id": brouillon_id,
            "verification": {"destinataires": reels, "pieces": vues, "sujet": raw.get("subject")}}


def _canal_mail(operation):
    return "mail:%s" % operation


def transferer_mail(ref_message, to, cc, commentaire_html, objet=None, *, autorisation=None, pieces=(),
                    pieces_origine=(), interdits=()):
    """ÉCRITURE : transfère un mail reçu (`createForward`, `message` = to / cc / bcc explicites + objet, `comment` = notre HTML
    au-dessus du fil d'origine ; les pièces d'origine sont reprises par Graph), ajoute `pieces` ({"nom","mime","contenu"}),
    relit le brouillon, vérifie, envoie. `pieces_origine` : [{"nom","taille"}] annoncées par `lister_pieces` (attendues dans
    le brouillon). `autorisation` : pre-flight d'action `mail`, canal `mail:transferer`. Rend {"http","brouillon_id","verification"}."""
    base.exiger_autorisation(autorisation, "mail", _canal_mail("transferer"))
    attendus = _controle_entrees(to, cc, pieces, interdits)
    _, r = _avant_envoi(None, lambda: graph.poster("/me/messages/%s/createForward" % graph.quoter(ref_message),
                                                    analyse.corps_forward(attendus["to"], attendus["cc"], commentaire_html, objet)))
    bid = (r or {}).get("id")
    if not bid:
        raise base.ErreurBrouillon("createForward n'a pas rendu d'identifiant de brouillon")
    return _verifier_et_envoyer(bid, attendus, pieces, pieces_origine)


def repondre_mail(ref_message, to_supplementaires, cc, commentaire_html, objet=None, *, autorisation=None, pieces=(),
                  interdits=()):
    """ÉCRITURE : répond par mail (`createReply`, jamais `createReplyAll`) à `to_supplementaires` + `cc` EXACTEMENT (rien n'est
    repris des destinataires d'origine), objet modifiable. Même relecture et même envoi que `transferer_mail`."""
    base.exiger_autorisation(autorisation, "mail", _canal_mail("repondre"))
    attendus = _controle_entrees(to_supplementaires, cc, pieces, interdits)
    _, r = _avant_envoi(None, lambda: graph.poster("/me/messages/%s/createReply" % graph.quoter(ref_message),
                                                    analyse.corps_reply(attendus["to"], attendus["cc"], commentaire_html, objet)))
    bid = (r or {}).get("id")
    if not bid:
        raise base.ErreurBrouillon("createReply n'a pas rendu d'identifiant de brouillon")
    return _verifier_et_envoyer(bid, attendus, pieces, ())


def creer_mail(to, cc, objet, corps_html, *, autorisation=None, pieces=(), interdits=()):
    """ÉCRITURE : un NOUVEAU mail. Brouillon (`POST /me/messages`), pièces, relecture, envoi (jamais `sendMail` direct : la
    même vérification s'applique)."""
    base.exiger_autorisation(autorisation, "mail", _canal_mail("creer"))
    attendus = _controle_entrees(to, cc, pieces, interdits)
    _, r = _avant_envoi(None, lambda: graph.poster("/me/messages", analyse.corps_brouillon(attendus["to"], attendus["cc"], objet,
                                                                                      corps_html)))
    bid = (r or {}).get("id")
    if not bid:
        raise base.ErreurBrouillon("la création du brouillon n'a pas rendu d'identifiant")
    return _verifier_et_envoyer(bid, attendus, pieces, ())


# ---- ÉCRITURES D'AGENDA (lot N10) : gardées comme `envoyer_chat` ------------------------------------

canal_agenda_ref = base.canal_agenda_ref


def repondre_evenement(event_id, reponse, commentaire=None, envoyer_reponse=True, *, autorisation=None):
    """ÉCRITURE : répond à une invitation au nom du titulaire. `reponse` : accepter | decliner | provisoire ->
    `POST /me/events/{id}/accept|decline|tentativelyAccept`, corps `{comment, sendResponse}` (202 sans corps). Jamais
    rejouée sur 5xx ni délai dépassé (`ErreurEnvoiIncertain`). `autorisation` : pre-flight d'action `agenda` pour CET événement."""
    base.exiger_autorisation(autorisation, "agenda", canal_agenda_ref(event_id))
    try:
        suffixe = analyse.chemin_reponse(reponse)
    except ValueError as e:
        raise ErreurConnecteur(str(e))
    statut, _ = graph.poster("/me/events/%s/%s" % (graph.quoter(event_id), suffixe),
                             analyse.corps_reponse(commentaire, envoyer_reponse))
    return {"http": statut}


def creer_evenement(sujet, debut_utc, fin_utc, *, corps=None, lieu=None, montre_comme="busy", prive=False, journee=False,
                    autorisation=None):
    """ÉCRITURE : crée un BLOC dans l'agenda du titulaire (`POST /me/events`, objet marqué « [Bloc assistant] », sans participant).
    Rend {"ref_evenement", "http"}. `autorisation` : pre-flight d'action `agenda`, opération de création."""
    base.exiger_autorisation(autorisation, "agenda", canal_agenda_ref())
    try:
        contenu = analyse.corps_creation(sujet, debut_utc, fin_utc, corps, lieu, montre_comme, prive, journee)
    except ValueError as e:
        raise ErreurConnecteur(str(e))
    statut, r = graph.poster("/me/events", contenu)
    return {"ref_evenement": r.get("id") if isinstance(r, dict) else None, "http": statut}


def creer_reunion(sujet, debut_utc, fin_utc, invites, *, corps=None, lieu=None, montre_comme="busy", teams=True,
                  autorisation=None):
    """ÉCRITURE : crée une RÉUNION dans l'agenda du titulaire (`POST /me/events`) avec les invités EXPLICITES donnés
    (`[{adresse, role requis|facultatif}]`) et un lien Teams (`isOnlineMeeting`, `teamsForBusiness`) ; Microsoft envoie
    l'invitation à chacun. Objet sans marque. Un seul appel, jamais rejoué (5xx ou délai = incertain, à vérifier dans Outlook).
    Rend {"ref_evenement", "http", "lien_teams", "evenement" (analysé comme une lecture, pour la base, ou None)}.
    `autorisation` : pre-flight d'action `agenda`, opération de création."""
    base.exiger_autorisation(autorisation, "agenda", canal_agenda_ref())
    try:
        contenu = analyse.corps_reunion(sujet, debut_utc, fin_utc, invites, corps, lieu, montre_comme, teams)
    except ValueError as e:
        raise ErreurConnecteur(str(e))
    statut, r = graph.poster("/me/events", contenu)
    r = r if isinstance(r, dict) else {}
    evenement = None
    if r.get("id") and r.get("start") and r.get("end"):
        try:
            evenement = analyse.analyser_evenement(r)
            evenement["changement"] = "inchange"
        except (ValueError, TypeError, KeyError):      # la réunion existe : ne jamais faire échouer l'écriture ici
            evenement = None
    return {"ref_evenement": r.get("id"), "http": statut, "lien_teams": analyse.lien_teams(r), "evenement": evenement}


def modifier_evenement(event_id, champs, *, autorisation=None):
    """ÉCRITURE : `PATCH /me/events/{id}` (champs : sujet, debut, fin, corps, lieu, montre_comme ; heures UTC ISO)."""
    base.exiger_autorisation(autorisation, "agenda", canal_agenda_ref(event_id))
    try:
        contenu = analyse.corps_modification(champs or {})
    except ValueError as e:
        raise ErreurConnecteur(str(e))
    statut, _ = graph.modifier("/me/events/%s" % graph.quoter(event_id), contenu)
    return {"http": statut}


def supprimer_evenement(event_id, *, autorisation=None):
    """ÉCRITURE : `DELETE /me/events/{id}` (204). Pour un bloc de l'assistant ; jamais rejouée sur 5xx."""
    base.exiger_autorisation(autorisation, "agenda", canal_agenda_ref(event_id))
    statut, _ = graph.supprimer("/me/events/%s" % graph.quoter(event_id))
    return {"http": statut}


# ---- aides du cœur ----------------------------------------------

def connexion(etat=False, **injections):
    """Commande `connexion` : device code Microsoft (voir `connexion.py`) ; `etat=True` : droits du jeton disque."""
    from . import connexion as flux
    return flux.cmd_connexion(etat, **injections)


def requete_agenda(operation, reponse, commentaire, envoyer_reponse, champs):
    """La requête qu'une écriture d'agenda ferait (`--simuler`), sans la faire. ValueError : champs refusés."""
    if operation == "repondre":
        return {"methode": "POST", "chemin": "/me/events/{id}/%s" % analyse.chemin_reponse(reponse),
                "corps": analyse.corps_reponse(commentaire, envoyer_reponse)}
    if operation == "creer":
        return {"methode": "POST", "chemin": "/me/events",
                "corps": analyse.corps_creation(champs["sujet"], champs["debut"], champs["fin"], champs.get("corps"),
                                                champs.get("lieu"), champs.get("montre_comme", "busy"),
                                                bool(champs.get("prive")), bool(champs.get("journee")))}
    if operation == "reunion":
        return {"methode": "POST", "chemin": "/me/events",
                "corps": analyse.corps_reunion(champs["sujet"], champs["debut"], champs["fin"], champs["invites"],
                                               champs.get("corps"), champs.get("lieu"),
                                               champs.get("montre_comme", "busy"), bool(champs.get("teams")))}
    if operation == "modifier":
        return {"methode": "PATCH", "chemin": "/me/events/{id}", "corps": analyse.corps_modification(champs)}
    return {"methode": "DELETE", "chemin": "/me/events/{id}", "corps": None}


def requetes_mail(operation, calc, objet, html, pieces):
    """Les appels Graph que `--simuler` MONTRE sans les faire (le contenu des pièces n'est pas affiché)."""
    if operation == "transferer":
        creation = {"methode": "POST", "chemin": "/me/messages/{id}/createForward",
                    "corps": analyse.corps_forward(calc["to"], calc["cc"], html, objet)}
    elif operation == "repondre":
        creation = {"methode": "POST", "chemin": "/me/messages/{id}/createReply (jamais createReplyAll)",
                    "corps": analyse.corps_reply(calc["to"], calc["cc"], html, objet)}
    else:
        creation = {"methode": "POST", "chemin": "/me/messages", "corps": analyse.corps_brouillon(calc["to"], calc["cc"], objet, html)}
    appels = [creation]
    for x in pieces:
        if mailpur.par_session(x["taille"]):
            plages = mailpur.morceaux(x["taille"])
            appels.append({"methode": "POST", "chemin": "/me/messages/{brouillon}/attachments/createUploadSession",
                           "corps": analyse.corps_session_piece(x["nom"], x["taille"], x["mime"])})
            appels.append({"methode": "PUT", "chemin": "{uploadUrl} (sans jeton)",
                           "role": "%d morceau(x) de %d octets au plus, Content-Range bytes 0-%d/%d … %d-%d/%d" % (
                               len(plages), mailpur.MORCEAU, plages[0][1], x["taille"], plages[-1][0], plages[-1][1], x["taille"])})
            continue
        appels.append({"methode": "POST", "chemin": "/me/messages/{brouillon}/attachments",
                       "corps": {"@odata.type": "#microsoft.graph.fileAttachment", "name": x["nom"], "contentType": x["mime"],
                                 "contentBytes": "<%d octets en base64>" % x["taille"]}})
    appels += [{"methode": "GET", "chemin": "/me/messages/{brouillon}?$select=toRecipients,ccRecipients,bccRecipients,subject,"
                                            "hasAttachments", "role": "relecture AVANT l'envoi"},
               {"methode": "GET", "chemin": "/me/messages/{brouillon}/attachments?$select=name,size,isInline",
                "role": "relecture des pièces"},
               {"methode": "POST", "chemin": "/me/messages/{brouillon}/send", "corps": {},
                "role": "envoi, seulement si la comparaison est exacte"}]
    return appels
