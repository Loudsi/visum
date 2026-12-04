"""Noms de personnes : formes normalisées et recherche approchée (pur). Le titulaire dicte : « Dupré »,
« Duprés », « Dupret » doivent retrouver la même personne (D5)."""
import re
import unicodedata

_PARTICULES = {"de", "du", "des", "la", "le", "van", "von", "d"}


def normaliser(texte):
    """Minuscules, sans accents, ponctuation -> espaces, espaces compactés."""
    t = unicodedata.normalize("NFKD", texte or "")
    t = "".join(c for c in t if not unicodedata.combining(c)).lower()
    t = re.sub(r"[^a-z0-9]+", " ", t)
    return re.sub(r"\s+", " ", t).strip()


def cle_phonetique(mot):
    """Clé phonétique grossière du français (un mot normalisé -> chaîne)."""
    m = normaliser(mot).replace(" ", "")
    if not m:
        return ""
    for a, b in (("ph", "f"), ("qu", "k"), ("ck", "k"), ("ch", "5"), ("sh", "5"), ("gn", "n"), ("eau", "o"),
                 ("au", "o"), ("ou", "u"), ("ai", "e"), ("ei", "e"), ("oi", "wa"), ("an", "a"), ("am", "a"),
                 ("en", "a"), ("em", "a"), ("in", "1"), ("im", "1"), ("on", "o"), ("om", "o"), ("un", "1"),
                 ("gu", "g"), ("ge", "j"), ("gi", "j"), ("ce", "s"), ("ci", "s"), ("ca", "k"), ("co", "k"),
                 ("cu", "k"), ("c", "k"), ("y", "i"), ("w", "v"), ("z", "s"), ("h", ""), ("x", "ks"),
                 ("b", "p"), ("d", "t"), ("g", "k"), ("v", "f")):
        m = m.replace(a, b)
    m = re.sub(r"(.)\1+", r"\1", m)           # doubles
    voy = m[0] + re.sub(r"[eaiou]", "", m[1:]) if len(m) > 3 else m   # voyelles internes tombent
    return re.sub(r"[sptk]$", "", voy) or voy   # consonne finale muette


def mots(texte):
    return [w for w in normaliser(texte).split() if w not in _PARTICULES]


def proximite(requete, candidat):
    """Score 0..1 : 1 = identique après normalisation ; mots en commun ; clés phonétiques égales."""
    q, c = normaliser(requete), normaliser(candidat)
    if not q or not c:
        return 0.0
    if q == c:
        return 1.0
    mq, mc = mots(requete), mots(candidat)
    if not mq or not mc:
        return 0.0
    points = 0.0
    for w in mq:
        meilleur = 0.0
        for v in mc:
            if w == v:
                meilleur = 1.0
            elif v.startswith(w) or w.startswith(v):
                meilleur = max(meilleur, 0.85)
            elif len(cle_phonetique(w)) >= 2 and cle_phonetique(w) == cle_phonetique(v):   # une clé d'1 lettre colle à tout
                meilleur = max(meilleur, 0.8)
            else:
                meilleur = max(meilleur, _distance_relative(w, v))
        points += meilleur
    return round(points / len(mq), 3)


def _distance_relative(a, b):
    """1 - Levenshtein/longueur, seuillé : ne compte que les fautes de frappe franches."""
    if abs(len(a) - len(b)) > 2 or min(len(a), len(b)) < 4:
        return 0.0
    prec = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cur.append(min(prec[j] + 1, cur[j - 1] + 1, prec[j - 1] + (ca != cb)))
        prec = cur
    s = 1 - prec[-1] / max(len(a), len(b))
    return s if s >= 0.7 else 0.0


def slug(nom):
    """« Camille Dupré » -> « camille-dupre » (même forme que les fichiers de fiches)."""
    return normaliser(nom).replace(" ", "-")
