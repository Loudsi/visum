"""Analyse et construction RFC-5322 / MIME pures pour le connecteur IMAP / SMTP (zéro réseau).

Utilise exclusivement la bibliothèque standard Python (`email`, `html`, `hashlib`, `re`).
"""
import email
import email.header
import email.message
import email.policy
import email.utils
import hashlib
import html
import re
from datetime import datetime, timezone

from ..base import CORPS_MAX
from ...noyau import mail as mailpur

DOMAINES_PUBLICS = frozenset({
    "gmail.com", "googlemail.com", "outlook.com", "hotmail.com", "hotmail.fr", "live.com",
    "yahoo.com", "yahoo.fr", "icloud.com", "me.com", "mac.com",
    "fastmail.com", "fastmail.fm", "proton.me", "protonmail.com", "pm.me",
    "orange.fr", "wanadoo.fr", "free.fr", "sfr.fr", "laposte.net", "gmx.com", "gmx.fr",
})

_RE_BALISE = re.compile(r"<[^>]+>")
_RE_SCRIPT_STYLE = re.compile(r"<(script|style)\b[^>]*>.*?</\1>", re.IGNORECASE | re.DOTALL)
_RE_ESPACES = re.compile(r"\n{3,}")
_RE_PREFIXE_SUJET = re.compile(r"^\s*(?:(?:re|fwd|fw|tr|aw|sv)\s*:\s*)+", re.IGNORECASE)


def domaine_interne(adresse):
    adr = (adresse or "").strip().lower()
    if "@" not in adr:
        return None
    dom = adr.split("@", 1)[1]
    return None if dom in DOMAINES_PUBLICS else dom


def _html_vers_texte(source):
    s = _RE_SCRIPT_STYLE.sub("", source or "")
    s = re.sub(r"<br\s*/?>", "\n", s, flags=re.IGNORECASE)
    s = re.sub(r"</(?:p|div|li|tr|h[1-6])>", "\n", s, flags=re.IGNORECASE)
    s = _RE_BALISE.sub("", s)
    s = html.unescape(s)
    lignes = [l.rstrip() for l in s.splitlines()]
    return _RE_ESPACES.sub("\n\n", "\n".join(lignes)).strip()


def normaliser_sujet(objet):
    return " ".join(_RE_PREFIXE_SUJET.sub("", objet or "").lower().split())


def meme_fil(objet_a, objet_b):
    na, nb = normaliser_sujet(objet_a), normaliser_sujet(objet_b)
    return bool(na and nb and na == nb)


def _date_iso(valeur):
    if not valeur:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    try:
        dt = email.utils.parsedate_to_datetime(valeur)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    except Exception:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _adresses(header_val, role):
    if not header_val:
        return []
    out, vus = [], set()
    for nom, adr in email.utils.getaddresses([str(header_val)]):
        m = mailpur.normaliser_adresse(adr)
        if not m or m in vus:
            continue
        vus.add(m)
        out.append({"nom": (nom or "").strip() or m, "mail": m, "role": role})
    return out


def _ref_conversation(msg, objet):
    refs = str(msg.get("References") or "").strip().split()
    if refs:
        racine = refs[0].strip("<>")
        if racine:
            return "thread:%s" % hashlib.sha256(racine.encode("utf-8")).hexdigest()[:16]
    irt = str(msg.get("In-Reply-To") or "").strip().strip("<>")
    if irt:
        return "thread:%s" % hashlib.sha256(irt.encode("utf-8")).hexdigest()[:16]
    mid = str(msg.get("Message-ID") or "").strip().strip("<>")
    sujet_norm = normaliser_sujet(objet)
    cle = mid or sujet_norm or "inconnu"
    return "thread:%s" % hashlib.sha256(cle.encode("utf-8")).hexdigest()[:16]


def extraire_corps_et_pieces(msg):
    """Extrait `(corps_texte, pieces_meta, pieces_octets_par_id)` depuis un `email.message.Message`."""
    textes_plain, textes_html = [], []
    pieces_meta, pieces_data = [], {}
    idx = 0
    if msg.is_multipart():
        for part in msg.walk():
            if part.is_multipart():
                continue
            ctype = (part.get_content_type() or "").lower()
            disp = (part.get_content_disposition() or "").lower()
            nom = part.get_filename()
            if disp == "attachment" or nom:
                idx += 1
                pid = "part-%d" % idx
                payload = part.get_payload(decode=True) or b""
                nom_propre = (nom or ("piece-%d" % idx)).strip()
                pieces_meta.append({"id": pid, "nom": nom_propre, "type": ctype or "application/octet-stream",
                                    "taille": len(payload)})
                pieces_data[pid] = payload
                continue
            if ctype == "text/plain":
                payload = part.get_payload(decode=True) or b""
                charset = part.get_content_charset() or "utf-8"
                textes_plain.append(payload.decode(charset, errors="replace"))
            elif ctype == "text/html":
                payload = part.get_payload(decode=True) or b""
                charset = part.get_content_charset() or "utf-8"
                textes_html.append(payload.decode(charset, errors="replace"))
    else:
        ctype = (msg.get_content_type() or "text/plain").lower()
        payload = msg.get_payload(decode=True) or b""
        charset = msg.get_content_charset() or "utf-8"
        texte = payload.decode(charset, errors="replace")
        if ctype == "text/html":
            textes_html.append(texte)
        else:
            textes_plain.append(texte)

    if textes_plain:
        corps = "\n\n".join(t.strip() for t in textes_plain if t.strip())
    elif textes_html:
        corps = "\n\n".join(_html_vers_texte(h) for h in textes_html if h.strip())
    else:
        corps = ""
    return corps[:CORPS_MAX], pieces_meta, pieces_data


def analyser_rfc822(ref_message, octets, adresses_titulaire=()):
    """Normalise un mail RFC-5322 brut (`bytes`) au format `Message` de `connecteurs/base.py`."""
    msg = email.message_from_bytes(octets, policy=email.policy.default)
    objet = str(msg.get("Subject") or "").strip()
    expediteurs = _adresses(msg.get("From"), "from")
    auteur_nom = expediteurs[0]["nom"] if expediteurs else ""
    auteur_mail = expediteurs[0]["mail"] if expediteurs else ""
    moi_set = {a.strip().lower() for a in (adresses_titulaire or ()) if a}
    de_titulaire = bool(auteur_mail and auteur_mail in moi_set)
    dests = _adresses(msg.get("To"), "to") + _adresses(msg.get("Cc"), "cc")
    corps, pieces, _ = extraire_corps_et_pieces(msg)
    ref_conv = _ref_conversation(msg, objet)
    mid = str(msg.get("Message-ID") or "").strip()
    irt = str(msg.get("In-Reply-To") or "").strip() or None
    return {
        "canal_ref": ref_conv,
        "ref_message": str(ref_message),
        "ref_conversation": ref_conv,
        "internet_message_id": mid or None,
        "auteur_nom": auteur_nom,
        "auteur_mail": auteur_mail,
        "auteur_compte_id": None,
        "de_titulaire": de_titulaire,
        "recu_le": _date_iso(msg.get("Date")),
        "objet": objet,
        "corps_texte": corps,
        "a_pieces": bool(pieces),
        "pieces": pieces,
        "repond_a_ref": irt,
        "destinataires": dests,
        "images": [],
    }


def construire_mime(from_addr, to, cc, objet, corps_html, pieces=(), en_tetes=None):
    """Construit un message RFC-5322 (`bytes`) multipart/alternative (+ pièces jointes)."""
    em = email.message.EmailMessage()
    em["From"] = from_addr
    em["To"] = ", ".join(to)
    if cc:
        em["Cc"] = ", ".join(cc)
    em["Subject"] = objet or ""
    em["Date"] = email.utils.formatdate(usegmt=True)
    dom = from_addr.split("@", 1)[1] if "@" in (from_addr or "") else "visum.local"
    em["Message-ID"] = email.utils.make_msgid(domain=dom)
    for k, v in (en_tetes or {}).items():
        if k and v:
            em[k] = v
    texte_clair = _html_vers_texte(corps_html or "")
    em.set_content(texte_clair or "")
    if corps_html:
        em.add_alternative(corps_html, subtype="html")
    for p in pieces or ():
        mime = (p.get("mime") or "application/octet-stream").split("/", 1)
        maintype = mime[0] if len(mime) == 2 else "application"
        subtype = mime[1] if len(mime) == 2 else "octet-stream"
        em.add_attachment(
            p["contenu"],
            maintype=maintype,
            subtype=subtype,
            filename=p["nom"],
        )
    return em.as_bytes()


def lire_mime(octets):
    """Relit un message MIME construit pour vérification de défense en profondeur avant envoi."""
    msg = email.message_from_bytes(octets, policy=email.policy.default)
    _, pieces, _ = extraire_corps_et_pieces(msg)
    return {
        "to": [d["mail"] for d in _adresses(msg.get("To"), "to")],
        "cc": [d["mail"] for d in _adresses(msg.get("Cc"), "cc")],
        "bcc": [d["mail"] for d in _adresses(msg.get("Bcc"), "bcc")],
        "sujet": str(msg.get("Subject") or "").strip(),
        "pieces": [{"nom": p["nom"], "taille": p["taille"]} for p in pieces],
        "message_id": str(msg.get("Message-ID") or "").strip() or None,
    }


def citation_transfert(message_normalise):
    """Bloc HTML court citant le mail d'origine lors d'un transfert."""
    auteur = html.escape(message_normalise.get("auteur_nom") or message_normalise.get("auteur_mail") or "")
    date = html.escape(message_normalise.get("recu_le") or "")
    sujet = html.escape(message_normalise.get("objet") or "")
    corps = html.escape(message_normalise.get("corps_texte") or "").replace("\n", "<br>")
    return (
        "<br><br>---------- Forwarded message ----------<br>"
        "From: %s<br>Date: %s<br>Subject: %s<br><br>%s" % (auteur, date, sujet, corps)
    )
