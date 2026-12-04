"""Recherche sémantique (lot N15) : règles PURES (ni base, ni disque, ni réseau, ni modèle).

Constructeurs du texte indexé de chaque objet, troncature, hash, décision d'indexation (nouveau / modifié / inchangé),
découpage en lots et budget, vecteurs (octets float32, normalisation, produit scalaire = cosinus), fusion de classements
(reciprocal rank fusion). Indicatif seulement : ce module ne décide rien.
"""
import hashlib
import heapq
import math
import re
import unicodedata
from array import array
from operator import mul

MAX_CHARS = 1500            # texte d'un document tronqué ici (le modèle coupe de toute façon à 512 jetons)
MIN_UTILE = 8               # moins de caractères alphanumériques : non indexé
RRF_K = 60

# Modèles connus : préfixes de tâche (le modèle e5 en exige ; MiniLM aucun), fichier ONNX, dimension.
MODELES = {
    "multilingual-e5-small": {"depot": "Xenova/multilingual-e5-small", "dim": 384, "prefixe_requete": "query: ",
                              "prefixe_document": "passage: "},
    "paraphrase-multilingual-MiniLM-L12-v2": {"depot": "Xenova/paraphrase-multilingual-MiniLM-L12-v2", "dim": 384,
                                              "prefixe_requete": "", "prefixe_document": ""},
}
MODELE_DEFAUT = "multilingual-e5-small"
TYPES = ("message", "personne", "sujet", "dossier", "decision", "lecon", "note", "evenement")
TYPES_REQUETE = ("message", "personne", "sujet", "dossier", "decision", "lecon", "note", "evenement")
VERBE_LIEN = {"message": "message voir %d", "personne": "personne voir %d", "sujet": "sujet voir %d",
              "dossier": "dossier voir %d", "decision": "decision lister", "lecon": "lecon lister",
              "note": "note lister --sur %s", "evenement": "agenda lister"}


# ---------------------------------------------------------------- texte
def prefixe(modele, genre):
    """Préfixe de tâche du modèle : genre 'document' (indexation) ou 'requete'."""
    if genre not in ("document", "requete"):
        raise ValueError("genre inconnu : %r" % (genre,))
    return MODELES.get(modele, {}).get("prefixe_" + genre, "")


def nettoyer(texte):
    return re.sub(r"\s+", " ", texte or "").strip()


def tronquer(texte, n=MAX_CHARS):
    t = nettoyer(texte)
    return t if len(t) <= n else t[:n].rstrip()


def caracteres_utiles(texte):
    return sum(1 for c in texte or "" if c.isalnum())


def hash_texte(texte):
    return hashlib.sha256((texte or "").encode("utf-8")).hexdigest()


def _g(d, cle):
    """Valeur d'une clé d'un dict ou d'une ligne SQLite (None si absente)."""
    try:
        return d[cle]
    except (KeyError, IndexError):
        return None


def document(table, objet_id, morceaux, n=MAX_CHARS):
    """Document à indexer {table, id, texte, hash} ; None si le texte utile est trop court."""
    texte = tronquer(" ".join(nettoyer(m) for m in morceaux if m and nettoyer(m)), n)
    if caracteres_utiles(texte) < MIN_UTILE:
        return None
    return {"table": table, "id": objet_id, "texte": texte, "hash": hash_texte(texte)}


def doc_message(m, n=MAX_CHARS):
    """m : objet, corps_texte. L'émetteur n'entre pas dans le texte (il vit dans les métadonnées du résultat)."""
    return document("message", m["id"], [_g(m, "objet"), (_g(m, "corps_texte") or "")[:3 * n]], n)


GLOSE_RELATION = {"parent_de": ("parent (père, mère, famille) de", "enfant (famille) de"),
                  "manager_de": ("manager de", "managé par")}


def texte_relation(type_, autre_nom, sortante):
    """Relation en langage naturel (sortante : la personne est le sujet du type)."""
    g = GLOSE_RELATION.get(type_)
    lib = g[0 if sortante else 1] if g else type_.replace("_", " ")
    return "%s %s" % (lib, autre_nom)


MAX_CHARS_PERSONNE = 2000      # document « personne » : plus riche qu'un message (le modèle coupe à 512 jetons)
IDENTITE = ("fonction", "organisation", "entite", "lien_titulaire")      # faits qui entrent dans l'identité, pas dans « faits »
ORDRE_FAITS = ("relation", "resume", "contexte", "role", "consigne", "regles_assistant", "ton", "style_ton", "style_tutoiement")
# plafond de chaque section (caractères) : une section bavarde ne chasse pas les suivantes ; la fin du texte est coupée à n.
CAP_SECTION = {"identite": 420, "faits": 820, "sujets": 300, "notes": 300, "relations": 260, "groupes": 100, "dossiers": 200}
CAP_ITEM = 300


def _cap(texte, n):
    t = nettoyer(texte)
    return t if len(t) <= n else t[:n].rstrip()


def _liste(libelle, items, cap):
    items = [nettoyer(i) for i in items if i and nettoyer(i)]
    return _cap("%s : %s." % (libelle, " ; ".join(_cap(i, CAP_ITEM) for i in items)), cap) if items else None


def texte_sujet_personne(s):
    """Sujet d'une personne en langage naturel : chaîne telle quelle, ou (libellé, slug, rôle) / dict -> « libellé [slug], rôle »."""
    if isinstance(s, str):
        return s
    if isinstance(s, dict):
        lib, slug, role = s.get("libelle"), s.get("slug"), s.get("role")
    else:
        lib, slug, role = (list(s) + [None, None, None])[:3]
    return "%s%s%s" % (lib or slug or "", " [%s]" % slug if slug and lib else "", ", rôle %s" % role if role else "")


def doc_personne(p, n=MAX_CHARS_PERSONNE):
    """UN document par personne, dans l'ordre : identité (nom, alias, lien avec le titulaire, fonction, organisation, entité), TOUS les
    faits en cours (valeur comprise, ceux qui disent qui elle est et comment lui parler d'abord), ses sujets avec leur rôle, ses
    notes en cours, ses relations (avec le nom de l'autre), ses groupes, ses dossiers ouverts, la confiance. Chaque section est
    plafonnée, l'ensemble borné à n : les éléments les moins importants sont en dernier. Toute modification change le texte, donc
    le hash. p : id, nom, nature, alias [str], fonction, organisation, faits [(attribut, valeur)], sujets [str | (libellé, slug,
    rôle)], notes [str], relations [str], groupes [str], dossiers [str], confiance (niveau ou None)."""
    faits = [(a, v) for a, v in (_g(p, "faits") or []) if v and nettoyer(v)]
    premier = {}
    for a, v in faits:
        premier.setdefault(a, v)
    ident = [_g(p, "nom")]
    if _g(p, "nature") and p["nature"] != "humain":
        ident.append("nature %s" % p["nature"])
    alias = [x for x in (_g(p, "alias") or []) if x and x != _g(p, "nom")]
    if alias:
        ident.append("alias : %s" % ", ".join(alias))
    if premier.get("lien_titulaire"):
        ident.append(premier["lien_titulaire"])
    ident += [_g(p, "fonction") or premier.get("fonction"), _g(p, "organisation") or premier.get("organisation")]
    if premier.get("entite"):
        ident.append("entité %s" % premier["entite"])
    reste = [(a, v) for a, v in faits if a not in IDENTITE]
    reste.sort(key=lambda av: ORDRE_FAITS.index(av[0]) if av[0] in ORDRE_FAITS else len(ORDRE_FAITS))     # tri stable
    sections = [_cap(" · ".join(nettoyer(x) for x in ident if x and nettoyer(x)), CAP_SECTION["identite"]) + ".",
                _liste("faits", ["%s : %s" % (a.replace("_", " "), v) for a, v in reste], CAP_SECTION["faits"]),
                _liste("sujets", [texte_sujet_personne(s) for s in _g(p, "sujets") or []], CAP_SECTION["sujets"]),
                _liste("notes", _g(p, "notes") or [], CAP_SECTION["notes"]),
                _liste("relations", _g(p, "relations") or [], CAP_SECTION["relations"]),
                _liste("groupes", _g(p, "groupes") or [], CAP_SECTION["groupes"]),
                _liste("dossiers ouverts", _g(p, "dossiers") or [], CAP_SECTION["dossiers"]),
                "confiance %s" % p["confiance"] if _g(p, "confiance") else None]
    return document("personne", p["id"], sections, n)


def doc_sujet(s, n=MAX_CHARS):
    return document("sujet", s["id"], [_g(s, "libelle"), _g(s, "mots_cles")], n)


def doc_dossier(d, n=MAX_CHARS):
    return document("dossier", d["id"], [_g(d, "titre"), _g(d, "sujet_libelle")], n)


def doc_decision(d, n=MAX_CHARS):
    return document("decision", d["id"], [_g(d, "texte")], n)


def doc_lecon(l, n=MAX_CHARS):
    return document("lecon", l["id"], [_g(l, "texte")], n)


def doc_note(x, n=MAX_CHARS):
    return document("note", x["id"], [_g(x, "texte")], n)


def doc_evenement(e, n=MAX_CHARS):
    return document("evenement", e["id"], [_g(e, "sujet"), _g(e, "organisateur_nom")], n)


# ---------------------------------------------------------------- masquage des secrets
MASQUE = "••••"
_QUALIF = r"(?:temporaire|provisoire|initial|actuel|nouveau|temporary|temp|new|current|wifi|wi-fi)"
_LABEL = (r"(?:mot\s+de\s+passe|password|passwd|pwd|mdp|pass|token|secret|api[\s_-]?key|apikey|cl[ée]\s+api|cl[ée]\s+secr[èe]te)")
_RE_ETIQUETTE = re.compile(
    r"(?P<etiq>(?<![\w@.-])" + _LABEL + r"(?:\s+" + _QUALIF + r")?[*_\"'`]*)"
    r"(?P<sep>\s*[:=]\s*|\s+(?:est|is)\s*[:=]?\s*|\s+)(?P<val>[^\s]+)", re.I)
_RE_BEARER = re.compile(r"(?P<etiq>\bbearer)(?P<sep>\s+)(?P<val>[A-Za-z0-9._~+/=-]{8,})", re.I)
_RE_CONNEXION = re.compile(r"(?P<debut>\b[A-Za-z][A-Za-z0-9+.-]*://[^\s:/@]+:)(?P<val>[^\s@/]+)(?P<fin>@)")
_RE_JETON = re.compile(
    r"\beyJ[A-Za-z0-9_-]{6,}\.[A-Za-z0-9_-]{4,}(?:\.[A-Za-z0-9_-]*)?"          # JWT
    r"|\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,}"                                       # clés d'API de type sk-…
    r"|\b(?:ghp|gho|ghs|ghu|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"  # GitHub
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"                                           # AWS
    r"|\bxox[bapors]-[A-Za-z0-9-]{10,}")                                        # Slack
_RE_IDENTIFIANT = re.compile(
    r"(?P<id>\b(?:identifiant|login|username|user|utilisateur|id)\s*[:=]\s*[^\s,;/|]+)"
    r"(?P<sep>\s*(?:[/|;,]|\bet\b|\band\b)\s*)(?P<val>[^\s,;/|]{6,})", re.I)
_RE_LONG = re.compile(r"[A-Za-z0-9+/_=-]{32,}")
_STOP_APRES_ETIQUETTE = {"de", "du", "des", "d", "le", "la", "les", "l", "un", "une", "pour", "que", "qui", "quoi", "à", "a", "au",
                         "aux", "et", "ou", "ne", "n", "pas", "sur", "dans", "par", "avec", "sans", "en", "ce", "cette", "ces",
                         "of", "the", "to", "for", "and", "or", "in", "on", "your", "my", "our", "ton", "ta", "tes", "votre",
                         "vos", "son", "sa", "ses", "mon", "ma", "mes", "notre", "nos", "leur", "est", "is", "was", "sont",
                         "nécessaire", "necessaire", "requis", "oublié", "oublie", "perdu", "changé", "change", "expiré",
                         "expire", "reçu", "recu", "envoyé", "envoye", "bien", "déjà", "deja", "aussi", "car", "mais"}


def _decouper_val(val):
    """(ouvrants, cœur, fermants) d'une valeur : on garde la ponctuation autour du secret."""
    m = re.match(r"^([\"'`<(\[*_]*)(.*?)([\"'`>)\]*_.,;:]*)$", val, re.S)
    return m.group(1), m.group(2), m.group(3)


def _remplacer_etiquette(m):
    ouvr, coeur, ferm = _decouper_val(m.group("val"))
    if not coeur or set(coeur) <= set(MASQUE):
        return m.group(0)
    if not re.search(r"[:=]|\b(?:est|is)\b", m.group("sep"), re.I) and coeur.lower().rstrip("'’") in _STOP_APRES_ETIQUETTE:
        return m.group(0)                      # « mot de passe de la box » : ce n'est pas une valeur, on ne masque que sur un séparateur
    if re.fullmatch(r"\s+(?:est|is)\s*", m.group("sep"), re.I) and coeur.lower() in ("le", "la", "l", "un", "une", "the", "a"):
        return m.group(0)
    return m.group("etiq") + m.group("sep") + ouvr + MASQUE + ferm


def _mot_long(m):
    mot = m.group(0)
    if re.fullmatch(r"[0-9a-fA-F]{32,}", mot):
        return MASQUE
    if mot.count("-") + mot.count("_") >= 3 and not (re.search(r"[A-Z]", mot) and re.search(r"[a-z]", mot) and re.search(r"\d", mot)):
        return mot                             # slug / identifiant lisible
    if re.search(r"[A-Z]", mot) and re.search(r"[a-z]", mot) and re.search(r"\d", mot):
        return MASQUE
    return mot


def masquer_secrets(texte):
    """Texte où les secrets reconnaissables sont remplacés par `••••` (l'étiquette ou l'identifiant sont conservés). PUR.
    Couvre : chaînes de connexion `://user:pass@`, jetons reconnaissables (JWT `eyJ…`, `sk-…`, `ghp_…`, `AKIA…`, `xox?-…`),
    `bearer X`, étiquettes (mot de passe, password, passwd, pwd, mdp, pass, token, secret, api key, clé API) suivies de `:`, `=`,
    `est` ou d'une espace et d'une valeur, `identifiant : X / valeur` (la valeur masquée), suites hex ou base64 de 32 caractères
    et plus hors URL. Les faux positifs sont préférés aux fuites. Idempotent. Protège les EXTRAITS, pas la lecture à la source."""
    if not texte:
        return texte
    t = _RE_CONNEXION.sub(lambda m: m.group("debut") + MASQUE + m.group("fin"), texte)
    t = _RE_JETON.sub(MASQUE, t)
    t = _RE_BEARER.sub(lambda m: m.group("etiq") + m.group("sep") + MASQUE, t)
    t = _RE_ETIQUETTE.sub(_remplacer_etiquette, t)

    def identifiant(m):
        ouvr, coeur, ferm = _decouper_val(m.group("val"))
        if set(coeur) <= set(MASQUE) or not (re.search(r"\d", coeur) or re.search(r"[^\w.\-@]", coeur)
                                            or (re.search(r"[A-Z]", coeur) and re.search(r"[a-z]", coeur))):
            return m.group(0)                  # un mot ordinaire après « identifiant : X / », pas un mot de passe
        return m.group("id") + m.group("sep") + ouvr + MASQUE + ferm
    t = _RE_IDENTIFIANT.sub(identifiant, t)
    # suites longues, mot par mot, hors URL / chemins de fichiers
    sortie, dernier = [], 0
    for m in re.finditer(r"\S+", t):
        mot = m.group(0)
        if "://" in mot or mot.startswith(("/", "~", "www.")) or "\\" in mot:
            continue
        nouveau = _RE_LONG.sub(lambda x: _mot_long(x) if not re.match(r"[./~]", mot[max(0, x.start() - 1):x.start()] or " ") else x.group(0), mot)
        if nouveau != mot:
            sortie.append(t[dernier:m.start()])
            sortie.append(nouveau)
            dernier = m.end()
    sortie.append(t[dernier:])
    return "".join(sortie)


# ---------------------------------------------------------------- décision d'indexation
def decision_indexation(hash_existant, hash_nouveau):
    """'nouveau' (rien d'indexé), 'modifie' (hash différent), 'inchange'."""
    if hash_existant is None:
        return "nouveau"
    return "inchange" if hash_existant == hash_nouveau else "modifie"


def plan_indexation(documents, existants):
    """documents : liste ordonnée de docs (priorité décroissante) ; existants : {(table, id): hash}.
    Rend (a_faire, comptes, orphelins) : a_faire = docs nouveaux ou modifiés (les modifiés d'abord, ordre conservé),
    orphelins = clés indexées dont l'objet n'existe plus (ou n'est plus indexable)."""
    vus, modifies, nouveaux = set(), [], []
    comptes = {"nouveau": 0, "modifie": 0, "inchange": 0}
    for d in documents:
        cle = (d["table"], d["id"])
        vus.add(cle)
        etat = decision_indexation(existants.get(cle), d["hash"])
        comptes[etat] += 1
        if etat == "modifie":
            modifies.append(d)
        elif etat == "nouveau":
            nouveaux.append(d)
    return modifies + nouveaux, comptes, sorted(set(existants) - vus)


def decouper_lots(elements, taille):
    taille = max(1, int(taille))
    return [elements[i:i + taille] for i in range(0, len(elements), taille)]


def budget_restant(budget_s, ecoule_s):
    """Secondes encore utilisables (jamais négatif). budget_s None : sans limite (float('inf'))."""
    if budget_s is None:
        return float("inf")
    return max(0.0, budget_s - ecoule_s)


def budget_passe(dans_creneau, seulement_notes, plafond_s, restant_s):
    """Budget d'indexation d'une passe de collecte : 0 hors créneau sauf le chat de notes (plafond/4), sinon le plafond,
    toujours borné par le temps restant à la passe."""
    if not dans_creneau and not seulement_notes:
        return 0.0
    base = plafond_s if dans_creneau else plafond_s / 4.0
    return max(0.0, min(base, restant_s))


# ---------------------------------------------------------------- vecteurs
def normaliser(v):
    """array('f') de norme 1 (le vecteur nul reste nul)."""
    n = sum(x * x for x in v) ** 0.5
    return array("f", v) if n == 0 else array("f", (x / n for x in v))


def vers_octets(v):
    return array("f", v).tobytes()


def depuis_octets(b):
    a = array("f")
    a.frombytes(bytes(b))
    return a


def produit_scalaire(a, b):
    """Cosinus si les deux vecteurs sont normalisés."""
    return sum(map(mul, a, b))


def classer(requete, candidats, limite, facteur=None):
    """candidats : itérable de (cle, octets) ; rend [(score, cle)] décroissant, au plus `limite`. `facteur` : cle -> coefficient
    appliqué au cosinus avant le tri (déclassement : 0,5 pour un message d'automate)."""
    return heapq.nlargest(limite, ((produit_scalaire(requete, depuis_octets(b)) * (facteur(cle) if facteur else 1.0), cle)
                                   for cle, b in candidats), key=lambda x: x[0])


FACTEUR_AUTOMATE = 0.5


def deprioriser(cles, automates):
    """Liste de clés (classement lexical) où les clés `automates` passent après les autres, ordre relatif conservé."""
    return [c for c in cles if c not in automates] + [c for c in cles if c in automates]


def fusion_rrf(classements, k=RRF_K, poids=None):
    """Reciprocal rank fusion. classements : listes de clés (meilleure d'abord). Rend [(cle, score)] décroissant ;
    à égalité, l'ordre d'apparition (le premier classement prime)."""
    poids = poids or [1.0] * len(classements)
    score, ordre = {}, {}
    for c, w in zip(classements, poids):
        for rang, cle in enumerate(c, 1):
            score[cle] = score.get(cle, 0.0) + w / (k + rang)
            ordre.setdefault(cle, len(ordre))
    return sorted(score.items(), key=lambda x: (-x[1], ordre[x[0]]))


MOTS_VIDES = {"avec", "dans", "pour", "dont", "plus", "sont", "cette", "cela", "nous", "vous", "elle", "leur", "mais",
              "that", "this", "with", "from", "have", "will", "your", "about", "what", "when", "where"}


def mots_utiles(texte, maximum=8):
    """Mots utiles (≥ 4 caractères, sans mots vides, sans doublon) d'un texte libre."""
    sortie = []
    for w in re.findall(r"\w+", texte or "", flags=re.UNICODE):
        if len(w) >= 4 and w.lower() not in MOTS_VIDES and w.lower() not in [x.lower() for x in sortie]:
            sortie.append(w)
    return sortie[:maximum]


def requete_lexicale(texte, maximum=8):
    """Mots utiles d'un texte libre, pour une requête FTS5 OU."""
    return " OR ".join('"%s"' % w for w in mots_utiles(texte, maximum))


def _racine(mot):
    """Mot sans accent, en minuscules, réduit à ses 5 premières lettres s'il en a 6 ou plus (famille/familial, canada/canadien)."""
    m = unicodedata.normalize("NFD", mot.lower())
    m = "".join(c for c in m if not unicodedata.combining(c))
    return m[:5] if len(m) >= 6 else m


def classer_lexical(mots, documents, limite, k1=1.2, b=0.75):
    """Classement lexical (BM25 simplifié, mots à la racine) des fiches. mots : mots de la requête ; documents : [(cle, texte)] ;
    rend les clés (meilleure d'abord) des documents qui contiennent au moins un mot, au plus `limite`. Pur, sans index."""
    racines = [r for r in dict.fromkeys(_racine(w) for w in mots) if r]
    if not racines or not documents:
        return []
    freqs, longueurs = [], []
    for _, texte in documents:
        toks = [_racine(t) for t in re.findall(r"\w+", texte or "", flags=re.UNICODE)]
        longueurs.append(len(toks))
        freqs.append({r: toks.count(r) for r in racines if r in toks})
    n = len(documents)
    moyenne = (sum(longueurs) / n) or 1.0
    idf = {r: math.log(1 + (n - sum(1 for f in freqs if r in f) + 0.5) / (sum(1 for f in freqs if r in f) + 0.5)) for r in racines}
    scores = []
    for i, f in enumerate(freqs):
        if f:
            sc = sum(idf[r] * tf * (k1 + 1) / (tf + k1 * (1 - b + b * longueurs[i] / moyenne)) for r, tf in f.items())
            scores.append((-sc, i))
    return [documents[i][0] for _, i in sorted(scores)[:limite]]
