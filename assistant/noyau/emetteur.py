"""Qui a réellement écrit un message ? (lot N8, pur : ni base, ni disque, ni horloge).

Graph met TOUJOURS le nom du titulaire comme auteur d'un message posté avec son jeton, y compris par un agent. La colonne
`message.emetteur` (migration 8) porte donc la réponse de l'application, sans la déduire du nom :
  - `assistant` : envoyé par l'application (id Graph dans `envoi.ref_message`) ou texte qui commence par la marque
    « 🤖 Assistant » (message du titulaire côté Graph seulement : un tiers qui cite la marque reste `autrui`) ;
  - `assistant_presume` : message du titulaire (côté Graph) émis à ±3 minutes d'une écriture tracée dans `ecritures.log`
    (types teams, teams-chat, teams-canal-auto) dont la cible correspond au titre du canal ;
  - `titulaire` : message du titulaire sans aucun de ces indices ;
  - `autrui` : tout le reste.
Limite connue : un agent qui écrit dans un chat SANS laisser de ligne dans `ecritures.log` ne peut pas être reconnu.
"""
import re
import unicodedata

from . import temps

VALEURS = ("titulaire", "assistant", "assistant_presume", "autrui")
DE_AGENT = ("assistant", "assistant_presume")        # ne comptent jamais comme du titulaire
TYPES_LOG = ("teams", "teams-chat", "teams-canal-auto")
FENETRE_S = 180                                      # ±3 minutes
MARQUE = "🤖 Assistant"


def _marque_re(marque=None):
    mots = (marque or MARQUE).split()
    return re.compile(r"\s*" + r"\s*".join(re.escape(m) for m in mots), re.IGNORECASE)


def porte_la_marque(texte, marque=None):
    return bool(_marque_re(marque).match(texte or ""))


def normaliser(texte):
    """Minuscules, sans accents, ponctuation -> espaces."""
    s = unicodedata.normalize("NFKD", texte or "").encode("ascii", "ignore").decode()
    return " ".join(re.findall(r"[a-z0-9]+", s.lower()))


def lire_ecritures(texte):
    """Texte d'`ecritures.log` (date TAB type TAB cible TAB …) -> [{instant, type, cible}] ; lignes illisibles ignorées.
    Seuls les types de messages Teams (`TYPES_LOG`) sont gardés."""
    sortie = []
    for ligne in (texte or "").splitlines():
        champs = ligne.split("\t")
        if len(champs) < 3 or champs[1] not in TYPES_LOG:
            continue
        try:
            instant = temps.analyser(champs[0].replace(" ", "T"))
        except ValueError:
            continue
        sortie.append({"instant": instant, "type": champs[1], "cible": champs[2]})
    return sortie


def cible_correspond(cible, titre, type_ecriture=None):
    """La cible d'une ligne du journal vise-t-elle ce canal ? Tous les mots de la cible (≥ 2 lettres) sont dans le titre,
    ou, pour `teams-canal-auto`, le titre est celui du canal automatique. Titre vide : jamais."""
    t = normaliser(titre)
    if not t:
        return False
    if type_ecriture == "teams-canal-auto" and t.startswith("canal automatique"):
        return True
    mots = [w for w in normaliser(cible).split() if len(w) >= 2]
    return bool(mots) and all(w in t.split() for w in mots)


def dans_une_ecriture(recu_le, titre_canal, ecritures, fenetre_s=FENETRE_S):
    """Une ligne du journal, à ±fenêtre du message, vise-t-elle ce canal ?"""
    try:
        instant = temps.analyser(recu_le)
    except (ValueError, TypeError):
        return False
    return any(abs((instant - e["instant"]).total_seconds()) <= fenetre_s
               and cible_correspond(e["cible"], titre_canal, e["type"]) for e in ecritures or ())


def decider_emetteur(message, ids_envoi, marque=None, ecritures=None, titre_canal=None):
    """Valeur d'`emetteur` (pur). `message` : dict avec `ref_message`, `corps_texte`, `recu_le` et `de_titulaire` (côté
    Graph : l'auteur est le compte du titulaire). `ids_envoi` : ensemble des ids Graph envoyés par l'application."""
    gid = message.get("ref_message")
    if gid and gid in (ids_envoi or ()):
        return "assistant"
    if not message.get("de_titulaire"):
        return "autrui"
    if porte_la_marque(message.get("corps_texte"), marque):
        return "assistant"
    if dans_une_ecriture(message.get("recu_le"), titre_canal, ecritures):
        return "assistant_presume"
    return "titulaire"


def etiquette(emetteur):
    """« [agent] » pour un message d'agent, sinon None."""
    return "[agent]" if emetteur in DE_AGENT else None


def auteur_affiche(m):
    """Étiquette d'auteur pour l'agent : « [agent] <nom> » pour un message d'agent, « le titulaire » pour un message du titulaire,
    sinon le nom Graph. Un message d'agent n'est JAMAIS présenté comme du titulaire."""
    nom = m.get("auteur_nom") or m.get("auteur_mail")
    if m.get("emetteur") in DE_AGENT:
        return "[agent]"
    if m.get("emetteur") == "titulaire" or (m.get("emetteur") is None and m.get("de_titulaire")):
        return "Le titulaire"
    return nom


def est_de_titulaire(m):
    """Vrai si le titulaire lui-même a écrit (source de vérité : `emetteur`, repli sur `de_titulaire` tant qu'il est NULL)."""
    e = m.get("emetteur")
    return e == "titulaire" if e is not None else bool(m.get("de_titulaire"))
