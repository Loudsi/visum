"""Analyseurs et constructeurs PURS pour Gmail : réponses de l'API -> formats du contrat (`connecteurs/base.py`), et
message MIME d'un brouillon. Ni réseau, ni base, ni disque."""
import base64
import html as _html
import re
from datetime import datetime, timezone
from email import message_from_bytes, policy
from email.header import decode_header, make_header
from email.message import EmailMessage
from email.utils import getaddresses
from html.parser import HTMLParser

from ..base import CORPS_MAX

# onglets de Gmail qui ne sont pas la boîte « principale » : comme `inferenceClassification = other`, aucun réveil
CATEGORIES_AUTRES = ("CATEGORY_PROMOTIONS", "CATEGORY_SOCIAL", "CATEGORY_UPDATES", "CATEGORY_FORUMS")
LIBELLES_ECARTES = ("DRAFT", "SPAM", "TRASH")
DOMAINES_PUBLICS = ("gmail.com", "googlemail.com")
_RE_CID = re.compile(r"""<img\b[^>]*?\ssrc\s*=\s*["']cid:([^"']+)["'][^>]*>""", re.I | re.S)


def domaine_interne(adresse):
    """Domaine qui vaut « interne » : aucun pour une boîte grand public (n'importe qui ouvre une adresse gmail.com)."""
    d = (adresse or "").rpartition("@")[2].strip().lower()
    return None if not d or d in DOMAINES_PUBLICS else d


def b64_octets(donnees):
    d = (donnees or "").encode()
    return base64.urlsafe_b64decode(d + b"=" * (-len(d) % 4))


class _Texte(HTMLParser):
    BLOCS = ("p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "table", "ul", "ol", "blockquote")
    MUETS = ("style", "script", "head", "title")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.morceaux, self.muet = [], 0

    def handle_starttag(self, balise, attrs):
        if balise in self.MUETS:
            self.muet += 1
        elif balise in self.BLOCS:
            self.morceaux.append("\n")

    def handle_endtag(self, balise):
        if balise in self.MUETS:
            self.muet = max(0, self.muet - 1)
        elif balise in self.BLOCS:
            self.morceaux.append("\n")

    def handle_data(self, donnees):
        if not self.muet:
            self.morceaux.append(donnees)


def _espaces(t):
    t = (t or "").replace("\r\n", "\n").replace("\r", "\n").replace("\xa0", " ")
    t = re.sub(r"[ \t]+", " ", t)
    return re.sub(r"\n\s*\n+", "\n\n", re.sub(r" *\n *", "\n", t)).strip()


def texte_de_html(contenu):
    p = _Texte()
    p.feed(contenu or "")
    p.close()
    return _espaces("".join(p.morceaux))


def decoder_entete(valeur):
    try:
        return str(make_header(decode_header(valeur or "")))
    except (ValueError, LookupError, UnicodeError):
        return valeur or ""


def entetes(partie):
    """{nom en minuscules: valeur brute} (première occurrence)."""
    sortie = {}
    for h in partie.get("headers") or []:
        sortie.setdefault((h.get("name") or "").lower(), h.get("value") or "")
    return sortie


def adresses(valeur):
    """En-tête d'adresses -> [(nom ou None, adresse en minuscules)]."""
    return [(decoder_entete(n) or None, a.lower()) for n, a in getaddresses([valeur or ""]) if "@" in a]


def parties(charge):
    """Feuilles d'un `payload` Gmail."""
    sous = charge.get("parts") or []
    if not sous:
        return [charge]
    return [f for p in sous for f in parties(p)]


def id_partie(partie):
    """`partId` d'une partie ; la racine d'un message sans découpage a un partId vide."""
    return partie.get("partId") or "racine"


def _est_piece(partie):
    return bool(partie.get("filename"))


def _cid(partie):
    return entetes(partie).get("content-id", "").strip().strip("<>")


def _description(partie):
    return {"id": id_partie(partie), "nom": decoder_entete(partie.get("filename")) or None,
            "type": partie.get("mimeType"), "taille": (partie.get("body") or {}).get("size")}


def _charset(partie):
    m = re.search(r"charset\s*=\s*\"?([\w.:-]+)", entetes(partie).get("content-type", ""), re.I)
    return m.group(1) if m else "utf-8"


def _decoder_texte(partie, lire_partie):
    corps = partie.get("body") or {}
    donnees = corps.get("data")
    if donnees is None and corps.get("attachmentId") and lire_partie:
        donnees = lire_partie(corps["attachmentId"])
    octets = b64_octets(donnees)
    try:
        return octets.decode(_charset(partie), "replace")
    except LookupError:
        return octets.decode("utf-8", "replace")


def corps_et_pieces(charge, lire_partie=None):
    """(texte entier, pièces, images). `text/plain` d'abord, sinon le HTML dépouillé. Une image référencée par `cid:` dans
    le HTML est une « image » (marquée « [image N] » quand le texte vient du HTML), pas une pièce. `lire_partie(id)` ->
    base64 d'un texte trop gros pour être rendu avec le message."""
    feuilles = parties(charge or {})
    textes = {t: [p for p in feuilles if p.get("mimeType") == t and not _est_piece(p)]
              for t in ("text/plain", "text/html")}
    html = "\n".join(_decoder_texte(p, lire_partie) for p in textes["text/html"])
    cids = []
    for m in _RE_CID.finditer(html):
        if m.group(1) not in cids:
            cids.append(m.group(1))
    images = [p for p in feuilles if _cid(p) in cids and (p.get("mimeType") or "").startswith("image/")]
    pieces = [p for p in feuilles if _est_piece(p) and p not in images]
    if textes["text/plain"]:
        texte = _espaces("\n".join(_decoder_texte(p, lire_partie) for p in textes["text/plain"]))
    else:
        numeros = {_cid(p): n for n, p in enumerate(images, 1)}
        texte = texte_de_html(_RE_CID.sub(
            lambda m: " [image %d] " % numeros[m.group(1)] if m.group(1) in numeros else " ", html))
    rendues = []
    for n, p in enumerate(images, 1):
        d = _description(p)
        d["nom"] = d["nom"] or "image-%d" % n
        rendues.append(d)
    return texte, [_description(p) for p in pieces], rendues


def date_utc(raw):
    return datetime.fromtimestamp(int(raw.get("internalDate") or 0) / 1000, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def analyser_message(raw, mes_adresses=(), lire_partie=None):
    """Message Gmail `format=full` -> Message du contrat. « Du titulaire » : libellé SENT (le compte l'a envoyé, alias
    compris) ou expéditeur égal à l'adresse du compte, jamais un nom."""
    h = entetes(raw.get("payload") or {})
    de = adresses(h.get("from"))
    nom, mail = de[0] if de else (None, None)
    libelles = raw.get("labelIds") or []
    destinataires, vus = [], set()
    for role in ("to", "cc"):
        for n, a in adresses(h.get(role)):
            if (role, a) not in vus:
                vus.add((role, a))
                destinataires.append({"nom": n, "mail": a, "role": role})
    texte, pieces, images = corps_et_pieces(raw.get("payload"), lire_partie)
    if len(texte) > CORPS_MAX:
        texte = texte[:CORPS_MAX] + "…"
    return {
        "canal_ref": raw.get("threadId") or raw.get("id"), "ref_message": raw.get("id"),
        "ref_conversation": raw.get("threadId"), "internet_message_id": h.get("message-id", "").strip() or None,
        "auteur_nom": nom, "auteur_mail": mail, "auteur_compte_id": None,
        "de_titulaire": "SENT" in libelles or mail in set(mes_adresses),
        "recu_le": date_utc(raw), "objet": decoder_entete(h.get("subject")) or None,
        "corps_texte": texte or _html.unescape(raw.get("snippet") or ""), "a_pieces": bool(pieces or images),
        "pieces": pieces, "images": images, "repond_a_ref": None, "destinataires": destinataires,
        "classification": "other" if set(libelles) & set(CATEGORIES_AUTRES) else None,
    }


def canal_de(message):
    """Canal `conversation_mail` d'un message normalisé."""
    membres, vus = [], set()
    gens = [{"nom": message["auteur_nom"], "mail": message["auteur_mail"]}] + message["destinataires"]
    for g in gens:
        if g["mail"] and g["mail"] not in vus:
            vus.add(g["mail"])
            membres.append({"nom": g["nom"], "mail": g["mail"], "compte_id": None})
    return {"ref": message["canal_ref"], "type": "conversation_mail", "titre": message["objet"], "membres": membres}


# ---------------------------------------------------------------- écriture

def _sujet_nu(sujet):
    return re.sub(r"^(\s*(re|tr|fw|fwd|réf|rép)\s*:)+", "", sujet or "", flags=re.I).strip().casefold()


def meme_fil(objet, objet_origine):
    """Gmail ne rattache une réponse à son fil que si le sujet est le même (préfixes « Re: » mis à part)."""
    return _sujet_nu(objet) == _sujet_nu(objet_origine)


def construire_mime(to, cc, objet, html, pieces=(), en_tetes=None):
    """Octets du message d'un brouillon : destinataires EXACTS, jamais de copie cachée ; texte brut et HTML ; pièces
    [{"nom","mime","contenu"}]. ValueError : en-tête illégal (saut de ligne injecté)."""
    msg = EmailMessage(policy=policy.SMTP)
    for nom, valeur in [("To", ", ".join(to)), ("Cc", ", ".join(cc)), ("Subject", objet or "")] + \
            sorted((en_tetes or {}).items()):
        if "\r" in (valeur or "") or "\n" in (valeur or ""):
            raise ValueError("en-tête %s : saut de ligne refusé" % nom)
        if valeur:
            msg[nom] = valeur
    msg.set_content(texte_de_html(html) or " ")
    msg.add_alternative(html, subtype="html")
    for p in pieces or []:
        principal, _, sous = (p.get("mime") or "application/octet-stream").partition("/")
        if principal in ("message", "multipart", "text") or not sous:
            principal, sous = "application", "octet-stream"     # les octets partent tels quels
        msg.add_attachment(p["contenu"], maintype=principal, subtype=sous, filename=p["nom"])
    return msg.as_bytes()


def lire_mime(octets):
    """Brouillon relu (`format=raw`) -> {"to","cc","bcc", "sujet", "pieces":[{"nom","taille"}]}."""
    msg = message_from_bytes(octets, policy=policy.default)
    sortie = {role: [a.lower() for _, a in getaddresses([str(v) for v in msg.get_all(role, [])]) if a]
              for role in ("to", "cc", "bcc")}
    sortie["sujet"] = str(msg.get("subject") or "")
    sortie["pieces"] = [{"nom": p.get_filename(), "taille": len(p.get_payload(decode=True) or b"")}
                        for p in msg.walk() if not p.is_multipart() and p.get_filename()]
    return sortie


def citation_transfert(raw, texte):
    """Bloc « message transféré » (texte ÉCHAPPÉ : aucun HTML d'un tiers n'est repris)."""
    h = entetes(raw.get("payload") or {})
    lignes = ["---------- Message transféré ----------"]
    for libelle, cle in (("De", "from"), ("Date", "date"), ("Objet", "subject"), ("À", "to"), ("Cc", "cc")):
        if h.get(cle):
            lignes.append("%s : %s" % (libelle, decoder_entete(h[cle])))
    return "<br><div>%s<br><br>%s</div>" % ("<br>".join(_html.escape(x) for x in lignes),
                                            _html.escape(texte).replace("\n", "<br>"))
