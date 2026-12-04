"""Analyseurs PURS de réponses Microsoft Graph -> format normalisé du contrat (aucun réseau, aucune E/S).

Entrées : dicts tels que rendus par Graph. Sorties : dicts du contrat (CONTRATS.md, « Connecteurs »).

`moi` (identité du compte, lue une fois par `/me` dans `connecteur.py`) : `{"mail", "adresses":[...], "compte_id", "nom"}`.
`de_titulaire` se décide par cette identité : l'adresse pour un mail, l'id AAD pour un message Teams (Graph ne donne
pas l'adresse de l'auteur d'un message de chat), JAMAIS par sous-chaîne de nom. `moi=None` : `de_titulaire` = False.

Heures : tout sort en UTC ISO à la seconde (`2026-10-16T09:59:04Z`). Les dates Graph arrivent soit en UTC
avec `Z` (`createdDateTime`), soit sans fuseau mais avec `timeZone` à côté (`start`/`end` d'un événement,
demandés en UTC avec l'en-tête `Prefer: outlook.timezone="UTC"` : voir `connecteur.py`).
"""
import base64
import hashlib
import html as _html
import json
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from ...noyau import temps
from ...noyau.texte import (MARQUE_BLOC, MONTRE_COMME, est_bloc, markdown_vers_html, sujet_de_bloc,
                            texte_vers_html)  # partagés avec le cœur, réexportés ici
from ..base import CORPS_MAX

UTC = timezone.utc

# Noms de fuseaux Windows que Graph peut renvoyer, les seuls vus ou plausibles sur ce tenant.
_FUSEAUX_WINDOWS = {
    "Romance Standard Time": "Europe/Paris", "W. Europe Standard Time": "Europe/Berlin",
    "GMT Standard Time": "Europe/London", "Central Europe Standard Time": "Europe/Budapest",
    "UTC": "UTC", "Greenwich Standard Time": "UTC",
}

_RE_DATE = re.compile(r"^(\d{4})-(\d\d)-(\d\d)[T ](\d\d):(\d\d)(?::(\d\d))?(?:\.(\d+))?\s*(Z|[+-]\d\d:?\d\d)?$")

# un id Graph de mail ne répond plus (404 ErrorItemNotFound), typiquement parce que le mail a changé
# de dossier dans Outlook (Graph lui donne un nouvel id). La phrase se rend telle quelle, sans relancer de
# recherche Graph : la prochaine collecte remettra l'id à jour.
# un mail ANCIEN déplacé n'est jamais revu par la collecte ; les chemins de lecture le retrouvent
# eux-mêmes par son internet_message_id (`services_mail.rafraichir_id_graph`), en lecture seule.
ID_GRAPH_PERIME = ("mail introuvable sous cet id Graph : il a sans doute changé de dossier ; "
                   "la prochaine collecte remettra l'id à jour")


def id_graph_perime(erreur):
    """ (pur) : une erreur de lecture Graph vient-elle d'un id qui ne répond plus (404 ou
    ErrorItemNotFound) ? Accepte toute exception : seul un Graph 404 / ErrorItemNotFound dit « périmé »."""
    return (getattr(erreur, "statut", None) == 404
            or getattr(erreur, "code", None) == "ErrorItemNotFound")


def filtre_internet_message_id(internet_message_id):
    """ (pur) : filtre OData `internetMessageId eq '…'` du GET qui retrouve un mail déplacé (l'id Graph
    change, jamais l'internet message id). Apostrophe doublée (littéral OData, comme `lire_conversation` pour
    `conversationId`). ValueError si l'id est vide : aucun filtre ne le chercherait."""
    valeur = str(internet_message_id or "").strip()
    if not valeur:
        raise ValueError("internet message id vide : aucun filtre Graph ne peut chercher ce mail")
    return "internetMessageId eq '%s'" % valeur.replace("'", "''")


def mail_retrouve(bruts):
    """ (pur) : l'UNIQUE mail rendu par le filtre `internetMessageId` (brouillons déjà écartés par le
    connecteur), sous forme brute Graph. ValueError claire si aucun (mail supprimé définitivement ?) ou plusieurs
    (un envoi à soi-même garde deux exemplaires sous le même id) : jamais de devinette."""
    if not bruts:
        raise ValueError("aucun mail ne porte cet internet message id (supprimé définitivement ?)")
    if len(bruts) > 1:
        raise ValueError("%d mails portent cet internet message id (un envoi à soi-même ?) : lequel ? aucun n'est choisi"
                         % len(bruts))
    return bruts[0]


# ---- heures -----------------------------------------------------------------

def _fuseau(nom):
    if not nom or nom.upper() in ("UTC", "Z"):
        return UTC
    nom = _FUSEAUX_WINDOWS.get(nom, nom)
    try:
        return UTC if nom == "UTC" else ZoneInfo(nom)
    except Exception:
        return UTC


def en_datetime(valeur, tz_defaut="UTC"):
    """str ISO Graph, ou `{"dateTime","timeZone"}` -> datetime conscient (UTC). None si vide ou illisible."""
    if not valeur:
        return None
    tz_nom = tz_defaut
    if isinstance(valeur, dict):
        tz_nom = valeur.get("timeZone") or tz_defaut
        valeur = valeur.get("dateTime")
    m = _RE_DATE.match((valeur or "").strip())
    if not m:
        return None
    a, mo, j, h, mi, s, frac, off = m.groups()
    micro = int((frac or "0")[:6].ljust(6, "0"))
    naif = datetime(int(a), int(mo), int(j), int(h), int(mi), int(s or 0), micro)
    if off == "Z":
        return naif.replace(tzinfo=UTC)
    if off:
        signe = 1 if off[0] == "+" else -1
        o = off[1:].replace(":", "")
        return naif.replace(tzinfo=timezone(signe * timedelta(hours=int(o[:2]), minutes=int(o[2:]))))\
            .astimezone(UTC)
    return naif.replace(tzinfo=_fuseau(tz_nom)).astimezone(UTC)


def vers_utc_iso(valeur, tz_defaut="UTC"):
    """-> `2026-10-16T09:59:04Z` (secondes, sans fraction), ou None."""
    d = en_datetime(valeur, tz_defaut)
    return d.strftime("%Y-%m-%dT%H:%M:%SZ") if d else None


def epoch(valeur, tz_defaut="UTC"):
    """Instant en secondes (flottant, précision sub-seconde gardée) pour COMPARER deux dates Graph ; 0.0 si vide."""
    d = en_datetime(valeur, tz_defaut)
    return d.timestamp() if d else 0.0


# ---- texte ------------------------------------------------------------------

_RE_BLOCS_MUETS = re.compile(r"<(style|script|head)\b.*?</\1\s*>", re.I | re.S)
_RE_BALISES = re.compile(r"<[^>]+>")
_RE_EMOJI = re.compile(r"<emoji\b([^>]*)>(?:\s*</emoji\s*>)?", re.I)
_RE_ATTRIBUT = re.compile(r"""\b(alt|title)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I)


def _emoji_vers_texte(m):
    """`<emoji id="salute" alt="🫡" title="Saluting face"></emoji>` -> `🫡` : Teams écrit un emoji seul dans une balise
    `<emoji>` sans texte ; sans l'attribut `alt`, le `title` entre crochets, sinon rien."""
    attrs = {a.lower(): (v1 if v1 or not v2 else v2) for a, v1, v2 in _RE_ATTRIBUT.findall(m.group(1))}
    if attrs.get("alt"):
        return attrs["alt"]
    return "[%s]" % attrs["title"] if attrs.get("title") else ""


def _espaces(t):
    return re.sub(r"\s+", " ", t).strip()


def texte_simple(html):
    """`<p>ok&nbsp;&amp;</p>` -> `ok &` : balises (et blocs style/script) retirées, entités décodées, espaces fusionnés.
    Une balise `<emoji alt="X">` (Teams) est rendue par `X`."""
    t = _RE_BLOCS_MUETS.sub(" ", html or "")
    t = _RE_EMOJI.sub(_emoji_vers_texte, t)
    t = _RE_BALISES.sub(" ", t)
    return _espaces(_html.unescape(t))


def tronquer(texte, maxi=CORPS_MAX):
    return texte if len(texte) <= maxi else texte[:maxi]


def _corps(body):
    """Corps Graph `{"contentType","content"}` -> texte tronqué ; le texte brut n'est pas passé à la moulinette des balises."""
    if not isinstance(body, dict):
        return ""
    contenu = body.get("content") or ""
    if (body.get("contentType") or "html").lower() == "html":
        return tronquer(texte_simple(contenu))
    return tronquer(_espaces(contenu))


# ---- images collées : contenus hébergés Teams, pièces « inline » d'un mail ------------------------

_RE_IMG_HOSTED = re.compile(r"""<img\b[^>]*?\ssrc\s*=\s*["']([^"']*?/hostedContents/([^"']+?)/\$value)["'][^>]*>""",
                            re.I | re.S)
_RE_IMG_CID = re.compile(r"""<img\b[^>]*?\ssrc\s*=\s*["']cid:([^"']+)["'][^>]*>""", re.I | re.S)
EXTENSIONS_IMAGES = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp",
                     "image/bmp": ".bmp", "image/x-ms-bmp": ".bmp", "image/tiff": ".tif", "image/svg+xml": ".svg",
                     "image/heic": ".heic", "image/avif": ".avif"}


def extension_image(content_type):
    """Extension de fichier d'un type MIME d'image (`.png`), ou None (pur) ; un paramètre (`;charset=`) est écarté."""
    return EXTENSIONS_IMAGES.get((content_type or "").split(";")[0].strip().lower())


def pieces_a_lister(raw):
    """Faut-il lister les pièces d'un mail (pur) : `hasAttachments` OU une image « inline » référencée dans le
    HTML du corps. La documentation Graph est claire : `hasAttachments` ne compte PAS les pièces « inline » — un mail
    dont la seule pièce est une image du corps affiche `hasAttachments: false` ; son `cid:` doit quand même déclencher
    le listage, sans appel de plus pour les mails sans image."""
    if raw.get("hasAttachments"):
        return True
    body = raw.get("body")
    return bool(isinstance(body, dict) and _RE_IMG_CID.search(body.get("content") or ""))


def _corps_avec_images_hebergees(body):
    """(texte, images) du corps d'un message Teams : chaque `<img>` de contenu hébergé (image collée) laisse
    « [image N] » dans le texte et une image dans la liste. Hors HTML (ou corps absent) : `_corps` et aucune image."""
    if not isinstance(body, dict) or (body.get("contentType") or "html").lower() != "html":
        return _corps(body), []
    marque, images = marquer_images_hebergees(body.get("content") or "")
    return tronquer(texte_simple(marque)), images


def marquer_images_hebergees(html):
    """(html marqué, images) : chaque balise `<img>` dont l'adresse mène à `…/hostedContents/{id}/$value` (image collée
    Teams) devient « [image N] » ; `images` = [{"id","nom","type","taille"}] dans l'ordre d'apparition, une par id unique
    (numéroté à sa première apparition : la même image collée deux fois garde son numéro). Une `<img>` externe (https…)
    n'est ni marquée ni enregistrée. L'id est repris TEL QUEL de l'adresse : c'est lui qui sert au téléchargement (pur)."""
    numeros, images = {}, []

    def remplacer(m):
        iid = m.group(2)
        n = numeros.get(iid)
        if n is None:
            n = len(numeros) + 1
            numeros[iid] = n
            images.append({"id": iid, "nom": "image-%d" % n, "type": None, "taille": None})
        return " [image %d] " % n

    return _RE_IMG_HOSTED.sub(remplacer, html or ""), images


def marquer_images_cid(html, attachments):
    """(html marqué, images) pour un mail : chaque balise `<img src="cid:X">` dont X est une pièce `isInline` (image du
    corps) devient « [image N] » ; `images` = [{"id","nom","type","taille"}] (id Graph de la pièce), une par
    pièce, dans l'ordre d'apparition. Un `cid:` sans pièce « inline » correspondante reste invisible (comme avant) (pur)."""
    inline = {}
    for att in attachments or []:
        cid = (att.get("contentId") or "").strip("<>").strip()
        if cid and att.get("isInline") and cid not in inline:
            inline[cid] = att
    numeros, images = {}, []

    def remplacer(m):
        att = inline.get(m.group(1).strip())
        if att is None:
            return m.group(0)
        cid = (att.get("contentId") or "").strip("<>").strip()
        n = numeros.get(cid)
        if n is None:
            n = len(numeros) + 1
            numeros[cid] = n
            images.append({"id": att.get("id"), "nom": att.get("name") or "image-%d" % n,
                           "type": att.get("contentType"), "taille": att.get("size")})
        return " [image %d] " % n

    return _RE_IMG_CID.sub(remplacer, html or ""), images


def corps_creation_chat_1a1(moi_utilisateur, autre_utilisateur):
    """Corps du `POST /chats` d'un chat à deux. Chaque membre est désigné par son id AAD ou son nom d'utilisateur
    (UPN), apostrophe doublée (littéral OData). Pour un oneOnOne, Graph rend le chat EXISTANT s'il y en a déjà un entre les
    deux personnes : jamais de doublon."""
    if not str(moi_utilisateur or "").strip() or not str(autre_utilisateur or "").strip():
        raise ValueError("chat à deux : les deux membres doivent être désignés (id AAD ou nom d'utilisateur)")

    def membre(u):
        return {"@odata.type": "#microsoft.graph.aadUserConversationMember", "roles": ["owner"],
                "user@odata.bind": "https://graph.microsoft.com/v1.0/users('%s')" % str(u).strip().replace("'", "''")}
    return {"chatType": "oneOnOne", "members": [membre(moi_utilisateur), membre(autre_utilisateur)]}


def corps_creation_chat_groupe(moi_utilisateur, autres_utilisateurs, sujet=None):
    """Corps du `POST /chats` d'une discussion à plusieurs : `chatType: group`, le titulaire et chaque destinataire
    (id AAD ou UPN), tous `owner`, et `topic` si un nom de discussion est donné. ATTENTION : Graph crée un NOUVEAU chat à chaque
    appel (pas de réutilisation comme pour le oneOnOne)."""
    autres = [str(u or "").strip() for u in autres_utilisateurs or []]
    if not str(moi_utilisateur or "").strip() or len(autres) < 2 or not all(autres):
        raise ValueError("discussion à plusieurs : le titulaire et au moins deux destinataires, tous désignés (id AAD ou nom "
                         "d'utilisateur)")
    if len({u.casefold() for u in autres} | {str(moi_utilisateur).strip().casefold()}) != len(autres) + 1:
        raise ValueError("discussion à plusieurs : un même compte est désigné deux fois")

    def membre(u):
        return {"@odata.type": "#microsoft.graph.aadUserConversationMember", "roles": ["owner"],
                "user@odata.bind": "https://graph.microsoft.com/v1.0/users('%s')" % str(u).strip().replace("'", "''")}
    corps = {"chatType": "group", "members": [membre(moi_utilisateur)] + [membre(u) for u in autres]}
    if str(sujet or "").strip():
        corps["topic"] = str(sujet).strip()
    return corps


def corps_message_chat(contenu, html=True):
    """Corps du POST `/chats/{id}/messages`. `html=True` : `contenu` est déjà du HTML, envoyé tel quel ;
    `html=False` : texte brut, converti par `texte_vers_html` (échappé)."""
    return {"body": {"contentType": "html", "content": contenu if html else texte_vers_html(contenu)}}


# ---- Lire une pièce de chat Teams : lien de partage -> driveItem -> URL pré-authentifiée ---------------------
def voie_piece(canal_type):
    """Par où se lit une pièce (pur) : `mail` (`/me/messages/{id}/attachments/{id}`) pour un mail, `chat` pour toute discussion
    Teams (le message de chat porte un lien vers le fichier, lu par l'API des partages)."""
    return "mail" if canal_type == "conversation_mail" else "chat"


def id_partage(url):
    """Identifiant d'un lien de partage pour `GET /shares/{id}/driveItem` (pur) : `u!` + base64 « URL » (sans remplissage,
    `+` -> `-`, `/` -> `_`) de l'adresse du fichier."""
    b64 = base64.b64encode((url or "").encode("utf-8")).decode("ascii")
    return "u!" + b64.rstrip("=").replace("/", "_").replace("+", "-")


def piece_du_message(attachments, piece_id, nom=None):
    """Pièce de ce message de chat Graph : celle dont l'`id` est `piece_id`, sinon (id absent) celle qui porte ce nom (pur)."""
    for a in attachments or []:
        if piece_id and a.get("id") == piece_id:
            return a
    if nom:
        for a in attachments or []:
            if a.get("name") == nom:
                return a
    return None


def lien_fichier_de_piece(attachment):
    """Adresse (https) du fichier d'une pièce de chat (`reference` : `contentUrl`), ou None si elle n'en porte pas (pur)."""
    url = (attachment or {}).get("contentUrl") or ""
    return url if url.lower().startswith("https://") else None


def url_telechargement(driveitem):
    """URL de téléchargement pré-authentifiée d'un driveItem, ou None (pur) : seulement https, jamais un dossier."""
    if not driveitem or driveitem.get("folder"):
        return None
    url = driveitem.get("@microsoft.graph.downloadUrl") or ""
    return url if url.lower().startswith("https://") else None


REACTIONS_GRAPH = ("like", "heart", "laugh", "surprised", "sad", "angry")
# Graph refuse « like » (« Unicode 'like' … not supported ») : `reactionType` est un emoji. Les noms de l'aide se
# traduisent donc. `laugh` -> 😆 (le rire de Teams) : à confirmer au réel.
EMOJI_DES_NOMS = {"like": "\U0001F44D", "heart": "❤️", "laugh": "\U0001F606", "surprised": "\U0001F62E",
                  "sad": "\U0001F622", "angry": "\U0001F620"}
_MARQUES_EMOJI = {"So", "Sk", "Me", "Mn"}       # symboles, modificateurs (teintes), voile de clavier, sélecteurs
_JOINTS_EMOJI = {"\u200d"}                        # liaison de séquences (couple, famille, drapeau noir…)


def valider_reaction(texte):
    """Réaction Teams valable (pur) : rend la valeur à envoyer à `setReaction` (toujours un emoji), ou lève ValueError.
    Un des noms (`like`, `heart`, `laugh`, `surprised`, `sad`, `angry`, casse libre, traduit en emoji) ou un emoji de 1 à 8
    caractères : aucun caractère ASCII (sauf la base chiffre/`#`/`*` d'un emoji touche, suivie de U+20E3), ni espace,
    ni caractère de contrôle."""
    t = (texte or "").strip()
    if not t:
        raise ValueError("réaction vide")
    if t.isascii():
        if t.isalpha() and t.lower() in REACTIONS_GRAPH:
            return EMOJI_DES_NOMS[t.lower()]
        raise ValueError("réaction %r : ni un emoji, ni un nom Graph (%s)" % (t, ", ".join(REACTIONS_GRAPH)))
    if len(t) > 8:
        raise ValueError("réaction trop longue (%d caractères, 8 au plus)" % len(t))
    touche = "\u20e3" in t
    for i, c in enumerate(t):
        if c.isascii():
            if touche and c in "0123456789#*" and i == 0:
                continue
            raise ValueError("réaction %r : caractère ASCII %r interdit (un emoji ou un nom Graph seulement)" % (t, c))
        if c in _JOINTS_EMOJI:
            continue
        if unicodedata.category(c) not in _MARQUES_EMOJI:
            raise ValueError("réaction %r : caractère %r (U+%04X) qui n'est pas un emoji" % (t, c, ord(c)))
    return t


def corps_reaction(reaction):
    """Corps de `setReaction` / `unsetReaction`."""
    return {"reactionType": reaction}


def corps_mail(sujet, texte, adresse):
    """Corps du POST `/me/sendMail` : texte brut, un seul destinataire, copie dans les éléments envoyés."""
    return {"message": {"subject": sujet, "body": {"contentType": "Text", "content": texte},
                        "toRecipients": [{"emailAddress": {"address": adresse}}]},
            "saveToSentItems": True}


# ---- mails écrits par l'outil (lot N19) ---------------------------

def _destinataires_graph(adresses):
    return [{"emailAddress": {"address": a}} for a in adresses or []]


def _message_destinataires(to, cc, objet=None):
    """Destinataires POSÉS EXPLICITEMENT : `toRecipients`, `ccRecipients` et `bccRecipients` (vide si aucun). Rien n'est hérité
    du mail d'origine : seuls ces destinataires reçoivent le mail."""
    m = {"toRecipients": _destinataires_graph(to), "ccRecipients": _destinataires_graph(cc), "bccRecipients": []}
    if objet:
        m["subject"] = objet
    return m


def corps_forward(to, cc, commentaire_html, objet=None):
    """Corps de `POST /me/messages/{id}/createForward` : `message` (to/cc/bcc explicites, objet) + `comment` (notre texte HTML,
    placé au-dessus du fil d'origine ; les pièces d'origine sont reprises par Graph). Jamais `createReplyAll`."""
    return {"message": _message_destinataires(to, cc, objet), "comment": commentaire_html or ""}


def corps_reply(to, cc, commentaire_html, objet=None):
    """Corps de `POST /me/messages/{id}/createReply` (jamais `createReplyAll`) : to/cc/bcc explicites ; les destinataires du
    mail d'origine ne sont pas repris."""
    return {"message": _message_destinataires(to, cc, objet), "comment": commentaire_html or ""}


def corps_brouillon(to, cc, objet, corps_html):
    """Corps de `POST /me/messages` (brouillon d'un NOUVEAU mail, HTML, to/cc/bcc explicites)."""
    m = _message_destinataires(to, cc, objet or "")
    m["subject"] = objet or ""
    m["body"] = {"contentType": "HTML", "content": corps_html or ""}
    return m


def corps_piece(nom, contenu, mime):
    """Corps de `POST /me/messages/{brouillon}/attachments` : une `fileAttachment` (contenu en base64). `contenu` : octets."""
    return {"@odata.type": "#microsoft.graph.fileAttachment", "name": nom,
            "contentType": mime or "application/octet-stream", "contentBytes": base64.b64encode(contenu).decode("ascii")}


def corps_session_piece(nom, taille, mime):
    """Corps de `POST /me/messages/{brouillon}/attachments/createUploadSession` (pièce de plus de 3 Mo)."""
    return {"AttachmentItem": {"attachmentType": "file", "name": nom, "size": taille,
                               "contentType": mime or "application/octet-stream"}}


def entetes_morceau(debut, fin, total):
    """En-têtes du `PUT` d'un morceau vers l'`uploadUrl` (jamais d'`Authorization` : l'URL porte déjà l'accès)."""
    return {"Content-Type": "application/octet-stream", "Content-Range": "bytes %d-%d/%d" % (debut, fin, total),
            "Content-Length": str(fin - debut + 1)}


def destinataires_brouillon(raw):
    """Brouillon Graph relu (`toRecipients`, `ccRecipients`, `bccRecipients`) -> {"to","cc","bcc"} : adresses en minuscules."""
    def adresses(cle):
        return [((d.get("emailAddress") or {}).get("address") or "").strip().lower() for d in raw.get(cle) or []]
    return {"to": adresses("toRecipients"), "cc": adresses("ccRecipients"), "bcc": adresses("bccRecipients")}


def pieces_brouillon(elements):
    """Pièces du brouillon relu (`name`, `size`, `isInline`) -> [{"nom","taille"}], hors images « inline » (signatures)."""
    return [{"nom": a.get("name"), "taille": a.get("size")} for a in elements or [] if not a.get("isInline")]


# ---- identité ---------------------------------------------------------------

def identite_moi(raw_me):
    """Réponse de `/me?$select=id,displayName,mail,userPrincipalName` -> `moi`."""
    adresses = []
    for k in ("mail", "userPrincipalName"):
        a = (raw_me.get(k) or "").strip().lower()
        if a and a not in adresses:
            adresses.append(a)
    return {"mail": adresses[0] if adresses else None, "adresses": adresses,
            "compte_id": raw_me.get("id"), "nom": raw_me.get("displayName")}


def _adresse_est_moi(adresse, moi):
    return bool(moi and adresse and adresse.strip().lower() in (moi.get("adresses") or []))


def _aad_est_moi(compte_id, moi):
    return bool(moi and compte_id and moi.get("compte_id") and compte_id == moi["compte_id"])


# ---- membres, pièces --------------------------------------------------------

def _membre_graph(m):
    """Membre de chat Graph (`aadUserConversationMember`) -> {"nom","mail","compte_id"}."""
    return {"nom": m.get("displayName"), "mail": (m.get("email") or None), "compte_id": m.get("userId")}


def _membre_mail(destinataire):
    ea = (destinataire or {}).get("emailAddress") or {}
    return {"nom": ea.get("name") or None, "mail": (ea.get("address") or None), "compte_id": None}


def _piece(a, avec_taille=True):
    return {"id": a.get("id"), "nom": a.get("name"), "type": a.get("contentType"),
            "taille": a.get("size") if avec_taille else None}


# ---- chats ------------------------------------------------------------------

def type_canal(raw):
    cid = raw.get("id") or ""
    if cid.startswith("48:notes"):
        return "notes"
    return "chat_1a1" if raw.get("chatType") == "oneOnOne" else "chat_groupe"


def analyser_canal(raw, moi=None):
    """Chat Graph (avec `members` développés) -> Canal. Titre : le sujet, sinon les autres membres (3 au plus)."""
    membres = [_membre_graph(m) for m in raw.get("members") or []]
    titre = raw.get("topic") or None
    if not titre:
        autres = [m["nom"] or m["mail"] for m in membres
                  if not (_aad_est_moi(m["compte_id"], moi) or _adresse_est_moi(m["mail"], moi))
                  and (m["nom"] or m["mail"])]
        titre = " & ".join(autres[:3]) or None
    return {"ref": raw.get("id"), "type": type_canal(raw), "titre": titre, "membres": membres,
            "type_graph": raw.get("chatType")}


def _mentionne_moi(mentions, moi):
    """`mentions` d'un chatMessage Graph (`mentioned.user.id`) : le titulaire est-il mentionné nommément ? (lot N12)"""
    if not (moi and moi.get("compte_id")):
        return False
    return any(((m.get("mentioned") or {}).get("user") or {}).get("id") == moi["compte_id"] for m in mentions or [])


def analyser_message_chat(raw, chat_ref, moi=None):
    """Message de chat Graph (ou `lastMessagePreview`, même forme) -> Message, ou None pour un message système
    (`messageType != 'message'` : jointures de réunion, ajout de membre...) ou supprimé.: les images collées
    (contenus hébergés du HTML) vont dans `images`, chacune marquée « [image N] » dans le texte."""
    if raw.get("messageType") not in (None, "message"):
        return None
    if raw.get("deletedDateTime") or raw.get("isDeleted"):
        return None
    de = raw.get("from") or {}
    user = de.get("user") or {}
    nom = user.get("displayName") or (de.get("application") or {}).get("displayName")
    pieces = [_piece(a, avec_taille=False) for a in raw.get("attachments") or []
              if a.get("name") and a.get("contentType") != "messageReference"]
    corps, images = _corps_avec_images_hebergees(raw.get("body"))
    return {
        "canal_ref": chat_ref, "ref_message": raw.get("id"), "ref_conversation": None,
        "internet_message_id": None,
        "auteur_nom": nom, "auteur_mail": None, "auteur_compte_id": user.get("id"),
        "de_titulaire": _aad_est_moi(user.get("id"), moi),
        "recu_le": vers_utc_iso(raw.get("createdDateTime")), "objet": raw.get("subject") or None,
        "corps_texte": corps, "a_pieces": bool(pieces) or bool(images), "pieces": pieces, "images": images,
        "repond_a_ref": raw.get("replyToId") or None,
        "mentionne_titulaire": _mentionne_moi(raw.get("mentions"), moi),
        "reactions": reactions_message(raw.get("reactions"), moi),
    }


def reactions_message(brutes, moi=None):
    """Réactions Graph d'un message de chat -> [{"reaction","compte_id","nom","le","de_titulaire"}] ; None si le champ
    est absent (aperçu `lastMessagePreview` : on ne sait pas), [] s'il est vide. Les anciens noms (`like`…) deviennent leur
    emoji ; une réaction sans auteur identifié est ignorée."""
    if brutes is None:
        return None
    sortie = []
    for r in brutes:
        user = ((r or {}).get("user") or {}).get("user") or {}
        aad = user.get("id")
        t = str((r or {}).get("reactionType") or "").strip()
        if not aad or not t:
            continue
        sortie.append({"reaction": EMOJI_DES_NOMS.get(t.lower(), t), "compte_id": aad, "nom": user.get("displayName"),
                       "le": vers_utc_iso(r.get("createdDateTime")) if r.get("createdDateTime") else None,
                       "de_titulaire": _aad_est_moi(aad, moi)})
    return sortie


# ---- mails ------------------------------------------------------------------

def canal_mail(raw):
    """Conversation du mail -> Canal `conversation_mail` (ref = `conversationId`, sinon l'id du mail)."""
    vus, membres = set(), []
    de = [raw["from"]] if raw.get("from") else []
    for d in de + list(raw.get("toRecipients") or []) + list(raw.get("ccRecipients") or []):
        m = _membre_mail(d)
        cle = (m["mail"] or m["nom"] or "").lower()
        if cle and cle not in vus:
            vus.add(cle)
            membres.append(m)
    return {"ref": raw.get("conversationId") or raw.get("id"), "type": "conversation_mail",
            "titre": raw.get("subject") or None, "membres": membres}


def destinataires_mail(raw):
    """Destinataires d'un mail Graph -> [{"nom","mail","role":"to"|"cc"}] (adresses en minuscules, sans doublon par rôle)."""
    sortie, vus = [], set()
    for role, cle in (("to", "toRecipients"), ("cc", "ccRecipients")):
        for d in raw.get(cle) or []:
            m = _membre_mail(d)
            ident = (m["mail"] or m["nom"] or "").lower()
            if not ident or (role, ident) in vus:
                continue
            vus.add((role, ident))
            sortie.append({"nom": m["nom"], "mail": m["mail"].lower() if m["mail"] else None, "role": role})
    return sortie


def analyser_mail(raw, moi=None, attachments=None):
    """Mail Graph -> Message. `from` absent (brouillon, expéditeur supprimé) : auteur None. Si `attachments` est donné
    (pièces listées à part, comme à la collecte) ou développé dans `raw`, `pieces` = les pièces non « inline » ET
    `images` = les pièces « inline » référencées par `cid:` dans le HTML du corps, chacune marquée « [image N] »
 ; sinon `a_pieces` = `hasAttachments`, `pieces` = `images` = []."""
    ea = (raw.get("from") or {}).get("emailAddress") or {}
    adresse = ea.get("address") or None
    brutes = raw.get("attachments") if attachments is None else attachments
    if brutes is not None:
        pieces = [_piece(a) for a in brutes if not a.get("isInline")]
    else:
        pieces = []
    images = []
    body = raw.get("body")
    if brutes is not None and isinstance(body, dict) and (body.get("contentType") or "html").lower() == "html":
        marque, images = marquer_images_cid(body.get("content") or "", brutes)
        corps = tronquer(texte_simple(marque))
    else:
        corps = _corps(body) if body else tronquer(_espaces(raw.get("bodyPreview") or ""))
    a_pieces = (bool(pieces) or bool(images)) if brutes is not None else bool(raw.get("hasAttachments"))
    return {
        "canal_ref": raw.get("conversationId") or raw.get("id"), "ref_message": raw.get("id"),
        "ref_conversation": raw.get("conversationId") or None,
        "internet_message_id": raw.get("internetMessageId") or None,
        "auteur_nom": ea.get("name") or None, "auteur_mail": adresse.lower() if adresse else None,
        "auteur_compte_id": None, "de_titulaire": _adresse_est_moi(adresse, moi),
        "recu_le": vers_utc_iso(raw.get("receivedDateTime") or raw.get("sentDateTime") or raw.get("createdDateTime")),
        "objet": raw.get("subject") or None, "corps_texte": corps, "a_pieces": a_pieces, "pieces": pieces,
        "images": images, "repond_a_ref": None, "destinataires": destinataires_mail(raw),
        "classification": raw.get("inferenceClassification") or None,
    }


_ITEMS_MESSAGE = frozenset("#microsoft.graph." + t for t in (
    "message", "eventMessage", "eventMessageRequest", "eventMessageResponse"))


def nature_piece_mail(raw):
    """nature d'une pièce de mail selon son `@odata.type` (et, pour un élément joint, le type de l'élément, lu
    avec `$expand=microsoft.graph.itemattachment/item`) -> "fichier" | "message" (mail joint, lisible en MIME) |
    "element" (événement, contact, ou type indéterminé : refusé) | "reference" (référence cloud : refusée)."""
    t = (raw or {}).get("@odata.type")
    if t == "#microsoft.graph.fileAttachment":
        return "fichier"
    if t == "#microsoft.graph.itemAttachment":
        item = raw.get("item")
        return "message" if isinstance(item, dict) and item.get("@odata.type") in _ITEMS_MESSAGE else "element"
    if t == "#microsoft.graph.referenceAttachment":
        return "reference"
    return "element"


def refus_piece_mail(nature, raw):
    """phrase de refus, qui dit lequel des cas c'est (référence cloud / élément joint non message)."""
    if nature == "reference":
        return "pièce non téléchargeable : référence cloud (lien vers un fichier hébergé), pas un fichier joint au mail"
    item = raw.get("item") if isinstance(raw, dict) else None
    genre = (item.get("@odata.type") or "").replace("#microsoft.graph.", "") if isinstance(item, dict) else ""
    if genre:
        return "pièce non téléchargeable : élément joint de type « %s » (seuls les mails joints se lisent)" % genre
    return "pièce non téléchargeable : élément joint dont le type est indéterminé (seuls les mails joints se lisent)"


def analyser_eml(octets):
    """MIME d'un mail joint (`.eml`) -> {"expediteur","date" (UTC ISO ou None),"objet","texte" (tronqué),
    "pieces":[{"nom","type","taille"}]}. Les pièces imbriquées restent dans le `.eml` (rien n'est écrit pour elles).
    Ne lève pas : un contenu vide ou illisible rend des champs vides."""
    from email import message_from_bytes, policy, utils
    msg = message_from_bytes(octets or b"", policy=policy.default)
    date = None
    try:
        dt = utils.parsedate_to_datetime(str(msg["Date"])) if msg["Date"] else None
        if dt is not None:
            date = (dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except (TypeError, ValueError):
        pass
    texte = ""
    try:
        corps = msg.get_body(preferencelist=("plain", "html"))
        if corps is not None:
            contenu = corps.get_content()
            texte = texte_simple(contenu) if corps.get_content_subtype() == "html" else contenu.strip()
    except (LookupError, ValueError, KeyError):
        texte = ""
    pieces = []
    for p in msg.iter_attachments():
        try:
            if p.get_content_type() == "message/rfc822":
                taille = len(p.as_bytes())
                nom = p.get_filename() or ((p.get_payload(0)["Subject"] if p.get_payload() else None) or None)
            else:
                taille = len(p.get_payload(decode=True) or b"")
                nom = p.get_filename()
        except (LookupError, ValueError, KeyError, IndexError):
            taille, nom = None, p.get_filename()
        pieces.append({"nom": str(nom) if nom else None, "type": p.get_content_type(), "taille": taille})
    return {"expediteur": str(msg["From"]) if msg["From"] else None, "date": date,
            "objet": str(msg["Subject"]) if msg["Subject"] else None, "texte": tronquer(texte), "pieces": pieces}


def analyser_pieces(raws):
    """Pièces jointes Graph d'un mail -> [{"id","nom","type","taille"}] (les images « inline » des signatures sont écartées)."""
    return [_piece(a) for a in raws or [] if not a.get("isInline")]


# ---- agenda -----------------------------------------------------------------

def fenetre_agenda(jours, maintenant=None):
    """(début, fin) en UTC ISO : de minuit aujourd'hui (heure locale) à +`jours` jours, comme l'ancien watcher."""
    maintenant = temps.vers_local(maintenant or datetime.now(UTC))
    minuit = maintenant.replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
    debut, fin = temps.localiser(minuit), temps.localiser(minuit + timedelta(days=jours))
    f = "%Y-%m-%dT%H:%M:%SZ"
    return debut.astimezone(UTC).strftime(f), fin.astimezone(UTC).strftime(f)


def signature_evenement(raw):
    """Empreinte courte (16 hex) de ce qui compte : sujet, début, fin, dernière modification, annulation.
    Deux lectures identiques donnent la même signature ; un déplacement, un renommage, une annulation la changent."""
    base = [raw.get("subject"), vers_utc_iso(raw.get("start")), vers_utc_iso(raw.get("end")),
            vers_utc_iso(raw.get("lastModifiedDateTime")), bool(raw.get("isCancelled"))]
    return hashlib.sha1(json.dumps(base, ensure_ascii=False).encode()).hexdigest()[:16]


ROLES_PARTICIPANT = {"required": "requis", "optional": "facultatif", "resource": "ressource"}
REPONSES_TITULAIRE = ("none", "organizer", "tentativelyAccepted", "accepted", "declined", "notResponded")


def signature_agenda(ev):
    """Empreinte courte (16 hex) des champs d'agenda ajoutés au lot N10 : réponse du titulaire, organisateur, showAs, type,
    tout-jour, participants (rôle, réponse). Différente de `signature_evenement` (inchangée : elle pilote les réveils) :
    un changement ici met la base à jour en silence."""
    base = [ev.get("reponse_titulaire"), ev.get("est_organisateur"), ev.get("montre_comme"), ev.get("type_evenement"),
            ev.get("toute_journee"),
            sorted([p.get("mail") or p.get("nom") or "", p.get("role") or "", p.get("reponse") or ""]
                   for p in ev.get("participants") or [])]
    return hashlib.sha1(json.dumps(base, ensure_ascii=False).encode()).hexdigest()[:16]


def analyser_evenement(raw):
    """Événement de `calendarView` -> Evenement. Les événements tout-jour gardent leurs bornes converties en UTC
    (minuit du fuseau de l'événement) et portent `toute_journee: True` (champ ajouté au contrat).
    Lot N10 : `reponse_titulaire` (`responseStatus.response` : none|organizer|tentativelyAccepted|accepted|declined|
    notResponded), `est_organisateur`, `montre_comme` (showAs), `type_evenement`, participants avec `role`
    (requis|facultatif|ressource) et `reponse`, listes `participants_requis` / `participants_facultatifs`."""
    orga = ((raw.get("organizer") or {}).get("emailAddress")) or {}
    participants = []
    for a in raw.get("attendees") or []:
        ea = a.get("emailAddress") or {}
        participants.append({"nom": ea.get("name") or None, "mail": ea.get("address") or None,
                             "reponse": (a.get("status") or {}).get("response") or None,
                             "role": ROLES_PARTICIPANT.get(a.get("type"), "requis")})
    reponse = (raw.get("responseStatus") or {}).get("response")
    ev = {
        "ref_evenement": raw.get("id"), "ical_uid": raw.get("iCalUId") or None,
        "sujet": raw.get("subject") or None,
        "debut": vers_utc_iso(raw.get("start")), "fin": vers_utc_iso(raw.get("end")),
        "organisateur_nom": orga.get("name") or None, "organisateur_mail": orga.get("address") or None,
        "en_ligne": bool(raw.get("isOnlineMeeting")), "annule": bool(raw.get("isCancelled")),
        "modifie_source_le": vers_utc_iso(raw.get("lastModifiedDateTime")),
        "signature": signature_evenement(raw), "participants": participants,
        "toute_journee": bool(raw.get("isAllDay")),
        "reponse_titulaire": reponse if reponse in REPONSES_TITULAIRE else None,
        "est_organisateur": bool(raw.get("isOrganizer")), "montre_comme": raw.get("showAs") or None,
        "type_evenement": raw.get("type") or None,
    }
    ev["participants_requis"] = [p for p in participants if p["role"] == "requis"]
    ev["participants_facultatifs"] = [p for p in participants if p["role"] == "facultatif"]
    ev["signature_agenda"] = signature_agenda(ev)
    return ev


# ---- écritures d'agenda : corps Graph (purs) ----------------------------------

def corps_reponse(commentaire=None, envoyer_reponse=True):
    """Corps de `accept` / `decline` / `tentativelyAccept` : `{"comment", "sendResponse"}` (commentaire en texte brut)."""
    return {"comment": (commentaire or "").strip(), "sendResponse": bool(envoyer_reponse)}


CHEMINS_REPONSE = {"accepter": "accept", "decliner": "decline", "provisoire": "tentativelyAccept"}


def chemin_reponse(reponse):
    """`accepter|decliner|provisoire` -> suffixe Graph. ValueError sinon."""
    if reponse not in CHEMINS_REPONSE:
        raise ValueError("réponse inconnue « %s » (accepter|decliner|provisoire)" % reponse)
    return CHEMINS_REPONSE[reponse]


def _horaire(utc_iso):
    d = en_datetime(utc_iso)
    if d is None:
        raise ValueError("heure illisible « %s »" % utc_iso)
    return {"dateTime": d.strftime("%Y-%m-%dT%H:%M:%S"), "timeZone": "UTC"}


def fuseau_journee():
    """Nom du fuseau à donner à Graph, qui exige minuit « dans le fuseau donné » pour une journée entière : nom Windows
    quand il est connu, sinon nom IANA ; fuseau système sous Windows : le nom du registre."""
    nom = temps.nom_fuseau()
    if nom in ("UTC", "Etc/UTC"):
        return "UTC"
    if nom:
        return next((w for w, iana in _FUSEAUX_WINDOWS.items() if iana == nom), nom)
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SYSTEM\CurrentControlSet\Control\TimeZoneInformation") as cle:
            return winreg.QueryValueEx(cle, "TimeZoneKeyName")[0]
    except (ImportError, OSError):
        raise ValueError("journée entière : fuseau système sans nom lisible, poser [general] fuseau dans assistant.ini")


def _horaire_journee(utc_iso):
    """Minuit local (donné en UTC) -> `dateTimeTimeZone` d'un événement de journée entière. ValueError si ce n'est pas minuit."""
    d = en_datetime(utc_iso)
    if d is None:
        raise ValueError("heure illisible « %s »" % utc_iso)
    local = temps.vers_local(d)
    if (local.hour, local.minute, local.second) != (0, 0, 0):
        raise ValueError("journée entière : l'heure (%s, heure locale) doit être minuit" % local.strftime("%H:%M"))
    return {"dateTime": local.strftime("%Y-%m-%dT00:00:00"), "timeZone": fuseau_journee()}


def corps_creation(sujet, debut_utc, fin_utc, corps=None, lieu=None, montre_comme="busy", prive=False, journee=False):
    """Corps de `POST /me/events` : un BLOC (objet marqué, sans participant : créer ne convoque personne), heures en UTC.
    `prive` : `sensitivity: private` (un tiers qui voit l'agenda n'en lit pas le titre). `journee` : `isAllDay`, début et
    fin à minuit local, fin exclusive."""
    if en_datetime(fin_utc) <= en_datetime(debut_utc):
        raise ValueError("la fin doit suivre le début")
    if montre_comme not in MONTRE_COMME:
        raise ValueError("showAs inconnu « %s » (%s)" % (montre_comme, "|".join(MONTRE_COMME)))
    horaire = _horaire_journee if journee else _horaire
    c = {"subject": sujet_de_bloc(sujet), "start": horaire(debut_utc), "end": horaire(fin_utc), "showAs": montre_comme,
         "isReminderOn": True}
    if journee:
        c["isAllDay"] = True
    if prive:
        c["sensitivity"] = "private"
    if corps:
        c["body"] = {"contentType": "text", "content": corps}
    if lieu:
        c["location"] = {"displayName": lieu}
    return c


TYPE_INVITE = {"requis": "required", "facultatif": "optional"}


def corps_reunion(sujet, debut_utc, fin_utc, invites, corps=None, lieu=None, montre_comme="busy", teams=True):
    """Corps de `POST /me/events` d'une VRAIE réunion : invités explicites (`[{adresse, role requis|facultatif}]`),
    objet SANS la marque du bloc (des tiers le voient), lien Teams (`isOnlineMeeting`, `teamsForBusiness`) sauf `teams=False`.
    Le corps est du texte rendu en HTML échappé (`texte_vers_html`) : Graph ajoute le bloc « Rejoindre » de Teams à la suite.
    ValueError si aucun invité, adresse ou rôle illisible, fin avant début, objet vide ou marqué."""
    s = (sujet or "").strip()
    if not s:
        raise ValueError("une réunion a un objet")
    if est_bloc(s):
        raise ValueError("l'objet d'une réunion ne porte pas la marque « %s » (des tiers le voient)" % MARQUE_BLOC)
    if en_datetime(fin_utc) <= en_datetime(debut_utc):
        raise ValueError("la fin doit suivre le début")
    if montre_comme not in MONTRE_COMME:
        raise ValueError("showAs inconnu « %s » (%s)" % (montre_comme, "|".join(MONTRE_COMME)))
    participants = []
    for i in invites or []:
        adresse = (i.get("adresse") or "").strip().lower()
        if "@" not in adresse or i.get("role") not in TYPE_INVITE:
            raise ValueError("invité illisible : %r" % (i,))
        participants.append({"emailAddress": {"address": adresse}, "type": TYPE_INVITE[i["role"]]})
    if not participants:
        raise ValueError("une réunion sans invité est un bloc (`corps_creation`)")
    c = {"subject": s, "start": _horaire(debut_utc), "end": _horaire(fin_utc), "showAs": montre_comme, "isReminderOn": True,
         "responseRequested": True, "attendees": participants}
    if teams:
        c["isOnlineMeeting"] = True
        c["onlineMeetingProvider"] = "teamsForBusiness"
    if corps:
        c["body"] = {"contentType": "html", "content": texte_vers_html(corps)}
    if lieu:
        c["location"] = {"displayName": lieu}
    return c


def lien_teams(raw):
    """Lien « Rejoindre » d'un événement rendu par Graph (`onlineMeeting.joinUrl`), ou None."""
    return ((raw or {}).get("onlineMeeting") or {}).get("joinUrl") or None


CHAMPS_MODIFIABLES = ("sujet", "debut", "fin", "corps", "lieu", "montre_comme", "prive", "journee")


def corps_modification(champs):
    """Corps de `PATCH /me/events/{id}` depuis `{sujet, debut (UTC ISO), fin, corps, lieu, montre_comme}` (seuls les champs
    donnés). Le sujet d'un bloc garde sa marque. ValueError si rien à changer ou champ inconnu."""
    inconnus = set(champs) - set(CHAMPS_MODIFIABLES)
    if inconnus:
        raise ValueError("champ(s) non modifiable(s) : %s" % ", ".join(sorted(inconnus)))
    c = {}
    if champs.get("sujet") is not None:
        c["subject"] = sujet_de_bloc(champs["sujet"])
    horaire = _horaire_journee if champs.get("journee") else _horaire
    if champs.get("debut") is not None:
        c["start"] = horaire(champs["debut"])
    if champs.get("fin") is not None:
        c["end"] = horaire(champs["fin"])
    if champs.get("journee"):
        c["isAllDay"] = True
    if champs.get("prive"):
        c["sensitivity"] = "private"
    if champs.get("corps") is not None:
        c["body"] = {"contentType": "text", "content": champs["corps"]}
    if champs.get("lieu") is not None:
        c["location"] = {"displayName": champs["lieu"]}
    if champs.get("montre_comme") is not None:
        if champs["montre_comme"] not in MONTRE_COMME:
            raise ValueError("showAs inconnu « %s »" % champs["montre_comme"])
        c["showAs"] = champs["montre_comme"]
    if not c:
        raise ValueError("rien à modifier")
    if "start" in c and "end" in c and en_datetime(c["end"]["dateTime"]) <= en_datetime(c["start"]["dateTime"]):
        raise ValueError("la fin doit suivre le début")
    return c


# ---- curseurs (purs) --------------------------------------------------------

def chat_a_bouge(date_apercu, curseur_chat):
    """Le dernier message d'un chat est-il postérieur à ce que le curseur `[date, id]` a vu ?
    Curseur absent : oui (chat nouveau pour nous)."""
    if curseur_chat is None:
        return True
    return epoch(date_apercu) > epoch(curseur_chat[0])


def curseur_chat_apres(ancien, date_apercu, id_apercu, relecture_echouee):
    """Curseur `[date, id]` d'un chat après sa passe. Si la relecture a échoué (hors 403), le curseur n'avance PAS :
    le chat est relu à la passe suivante (les messages déjà connus sont dédoublonnés par id)."""
    if relecture_echouee:
        return ancien
    return [date_apercu, id_apercu]


def curseur_notes_apres(ancien, brut):
    """Curseur `[date, id]` d'un chat de notes après lecture de `brut` (messages Graph, du plus ancien au plus
    récent) : celui du dernier message lu (date BRUTE de Graph), sinon l'ancien (None si le chat est vide)."""
    if not brut:
        return ancien
    dernier = brut[-1]
    return [dernier.get("createdDateTime"), dernier.get("id")]


def canal_notes(ref, titre="Chat de notes du titulaire"):
    """Canal du chat de notes (`N:notes`) : ce n'est pas un ChatThread Graph, aucun membre à lire."""
    return {"ref": ref, "type": "notes", "titre": titre, "membres": [], "type_graph": None}


def fusion_mails_vus(ids_recus, anciens, maxi=100):
    """Ids de mails déjà vus : les récents d'abord, sans doublon, bornés (un mail déplacé ne se re-signale pas)."""
    sortie, vus = [], set()
    for i in list(ids_recus) + list(anciens or []):
        if i not in vus:
            vus.add(i)
            sortie.append(i)
    return sortie[:maxi]
