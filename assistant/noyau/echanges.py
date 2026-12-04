"""Échanges récents avec une personne (lot N17) : sélection, sens, fenêtre, troncature. PUR : ni base, ni disque.

Demande du titulaire : l'assistant avait proposé un « bravo ! » sans tenir compte du ton dur de la veille.
Le code RENDS les textes, jamais une qualification du ton (pas d'IA côté serveur).

Un candidat est un dict : id, canal_id, canal_type, recu_le, emetteur, de_titulaire, auteur_personne_id.

Messages d'une personne (tous canaux confondus) :
  (a) ceux qu'elle a écrits (`auteur_personne_id`) ;
  (b) ceux du titulaire dans un chat 1-à-1 dont elle est le membre ;
  (c) les mails du titulaire dont elle est destinataire ;
  (d) GROUPE : seulement ses messages, plus, côté titulaire, ceux du même groupe qui répondent à elle : après un de ses messages
      ET (dans les `FENETRE_REPONSE_H` = 24 h qui le suivent, OU avant un message suivant de sa part). Un message du titulaire
      avant tout message d'elle, ou plus de 24 h après le dernier sans nouveau message d'elle ensuite, n'est pas retenu.
"""
import re
from datetime import timedelta

from . import emetteur as em, recherche as rch, temps

TRONCATURE = 6000
MENTION_TRONQUE = "[tronqué à 6 000 car. ; `message voir ID` pour le texte complet]"
FENETRE_REPONSE_H = 24
N_DEFAUT = 4                # pre-flight
N_COMMANDE = 10             # commande `echanges`
N_DEPUIS = 50               # `--depuis` sans `--n` : plafond
TYPES_CANAL = ("conversation_mail", "chat_1a1", "chat_groupe", "canal_equipe", "notes")
SANS_GROUPE = ("chat_1a1", "conversation_mail", "notes", "agenda")
NATURES_AUTOMATE = ("machine", "liste")


def sens(m):
    """`de_agent` (assistant, assistant_presume : jamais du titulaire) | `de_titulaire` | `de_la_personne`."""
    if m.get("emetteur") in em.DE_AGENT:
        return "de_agent"
    return "de_titulaire" if em.est_de_titulaire(m) else "de_la_personne"


def borner_texte(texte, borne=TRONCATURE):
    """(texte masqué par `masquer_secrets`, tronqué ?). Masquage AVANT la coupe (un secret n'est jamais coupé en deux)."""
    t = rch.masquer_secrets(texte or "") or ""
    if len(t) <= borne:
        return t, False
    return t[:borne].rstrip() + "\n" + MENTION_TRONQUE, True


def borne_depuis(texte, maintenant_iso):
    """`7j`, `30j` ou `AAAA-MM-JJ` (minuit local) -> UTC ISO. ValueError si illisible."""
    s = str(texte or "").strip().lower()
    m = re.fullmatch(r"(\d{1,4})j", s)
    if m:
        return temps.vers_utc_iso(temps.analyser(maintenant_iso) - timedelta(days=int(m.group(1))))
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", s):
        return temps.saisie_vers_utc_iso(s + "T00:00:00")
    raise ValueError("--depuis « %s » : attendu 7j, 30j ou AAAA-MM-JJ" % texte)


def reponses_de_groupe(titulaire, personne, fenetre_h=FENETRE_REPONSE_H):
    """Règle (d) : parmi les messages du titulaire d'UN groupe, ceux qui répondent à la personne. `titulaire` et `personne` : candidats
    du même canal. Retourne la sous-liste de `titulaire` retenue."""
    t_p = sorted(temps.analyser(x["recu_le"]) for x in personne)
    gardes = []
    for m in titulaire:
        t = temps.analyser(m["recu_le"])
        avant = [x for x in t_p if x <= t]
        if not avant:
            continue
        apres = [x for x in t_p if x > t]
        if t - avant[-1] <= timedelta(hours=fenetre_h) or apres:
            gardes.append(m)
    return gardes


def combiner(auteur, titulaire_directs, titulaire_groupes, exclure_auteur_automate=False):
    """Fusion dédoublonnée triée du plus ancien au plus récent (recu_le puis id). `auteur` : (a) ; `titulaire_directs` : (b)+(c) ;
    `titulaire_groupes` : messages du titulaire dans les canaux où la personne a écrit, filtrés par la règle (d) (sauf 1-à-1 qui
    sont directs). `exclure_auteur_automate` : personne de nature machine/liste, ses propres messages sont écartés."""
    if exclure_auteur_automate:
        auteur = []
    par_canal_p = {}
    for x in auteur:
        par_canal_p.setdefault(x["canal_id"], []).append(x)
    par_canal_l = {}
    for x in titulaire_groupes:
        par_canal_l.setdefault(x["canal_id"], []).append(x)
    retenus = []
    for cid, lm in par_canal_l.items():
        retenus += reponses_de_groupe(lm, par_canal_p.get(cid, []))
    tous = {}
    for x in list(auteur) + list(titulaire_directs) + retenus:
        tous[x["id"]] = x
    return sorted(tous.values(), key=lambda x: (temps.analyser(x["recu_le"]), x["id"]))


def filtrer(messages, depuis_utc=None, types=None, canal_ids=None):
    """Après la règle (d) : fenêtre `--depuis` (>=) et canal (types OU ids)."""
    sortie = []
    borne = temps.analyser(depuis_utc) if depuis_utc else None
    for x in messages:
        if borne is not None and temps.analyser(x["recu_le"]) < borne:
            continue
        if types is not None or canal_ids is not None:
            if not ((types and x["canal_type"] in types) or (canal_ids and x["canal_id"] in canal_ids)):
                continue
        sortie.append(x)
    return sortie


def derniers(messages, n):
    """Les `n` derniers (liste déjà chronologique), ordre chronologique conservé."""
    return list(messages[-n:]) if n and n > 0 else []


def presenter(m, canal_titre, quand_paris):
    """Entrée de sortie pour un message complet (corps_texte, objet). Pas de qualification du ton."""
    corps = m.get("corps_texte") or ""
    if m.get("canal_type") == "conversation_mail" and m.get("objet"):
        corps = "Objet : %s\n%s" % (m["objet"], corps)
    elif not corps:
        corps = m.get("objet") or ""
    texte, tronque = borner_texte(corps)
    return {"id": m["id"], "quand_paris": quand_paris, "canal": canal_titre, "canal_type": m["canal_type"],
            "sens": sens(m), "emetteur": m.get("emetteur"), "texte": texte, "tronque": tronque}


def note_volume(retourne, voulu=3):
    """Phrase d'information sur le volume trouvé (pre-flight)."""
    if retourne == 0:
        return "aucun échange en base (rattrapage de 120 jours)"
    if retourne < voulu:
        return "seulement %d échange%s connu%s" % (retourne, "s" if retourne > 1 else "", "s" if retourne > 1 else "")
    return None
