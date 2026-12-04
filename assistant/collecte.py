"""Collecte : une passe de lecture -> base -> réveils (ETUDE §7, §14 Q6-Q9).

Une passe (`une_passe`) :
  1. lit les curseurs en table `curseur`, appelle `connecteur.collecter(curseurs, options)` (hors transaction) ;
  2. dans UNE transaction : canaux et membres, messages (texte intégral, pièces, liens), événements, auteurs
     rattachés aux personnes, urgence, statuts, curseurs, ligne `passe`, puis planification des réveils
     (`regles.planifier_reveils`) et lignes `reveil` / `reveil_message` ;
  3. une fois la transaction validée seulement : notifications de réveil (réel), résultat noté sur la ligne `reveil`.
`--a-sec` : tout est calculé puis la transaction est annulée (rien n'est écrit, aucun signe).
Mode `ombre` : mêmes calculs, ligne `reveil` créée avec detail='ombre' et notify_ok NULL, aucun signe.

Idempotence : `ref_message` est UNIQUE, un message déjà connu est sauté ; rejouer une passe ne crée rien.
un mail déplacé dans Outlook garde son `internet_message_id` mais reçoit un NOUVEL id Graph — il n'est
pas recréé en doublon, l'id du message existant est mis à jour (`decider_mail_deplace`, `_deplacer_mail`), sans
réveil ni règle d'urgence.

Amorçage : les messages d'une section « initiale » du connecteur (premier passage de cette section) sont
enregistrés `clos` (raison « amorçage ») et ne réveillent rien ; les autres sections de la même passe restent actives.

SUJET À CADRER (règle exacte, `est_sujet_a_cadrer`) : message d'AUTRUI, d'un auteur de nature `humain`, dont
l'urgence n'est pas `aucune`, ET (l'auteur est une personne créée à l'instant par cette collecte, OU la discussion
n'a aucun message déjà rattaché à un sujet ou à un dossier). Un message qui hérite d'un sujet/dossier (dernier
message rattaché de la même discussion) n'est donc jamais « à cadrer ».

Mode conversation : après chaque lot, `regles.mode_conversation` marque `canal.chaud_jusqu_a` ; `executer`
continue ensuite en boucle (relecture des seuls chats chauds) jusqu'à ce qu'aucun ne le soit ou 4 min 45.
Mode réactif : un chat dont `canal.reactif_jusqu_a` est dans le futur (posé par la CLI `canal reactif`,
jamais ici) se relit comme un chat chaud (`chats_a_relire`) et son réveil n'attend pas le calme de 2 min
(`etat["reactifs"]`, `regles.planifier`).

CHAT DE NOTES (lot N) : `collecte.chats_notes` (« 48:notes ») est une section de collecte à part (curseur propre
`curseurs["notes"][ref]`, hors `/me/chats`). Graph signe tous ses messages du nom du titulaire : `regles.auteur_message_notes`
tranche (marque « 🤖 Assistant » ou id dans `envoi.ref_message` -> assistant, `de_titulaire=0`, clos, jamais de réveil ;
sinon le titulaire, `de_titulaire=1`, statut `nouveau`, réveil immédiat de motif `titulaire`). Ce chat est « chaud » en permanence dans
le créneau (relu à chaque tour de la boucle) ; hors créneau la passe ne lit que lui (`notes_hors_creneau`).

Écritures : `depot.inserer/modifier/versionner/ajouter_etat/lier` partout où la table est de référence ou
historisée ; UPDATE directs réservés à l'état opérationnel volatil (`curseur`, `passe`, `canal.chaud_jusqu_a`).
`canal.reactif_jusqu_a` n'est jamais écrit par la collecte, qui ne fait que le lire.
"""
import copy
import json
import os
import re
import time
from datetime import timedelta

from . import plateforme
from .connecteurs import registre
from .noyau import depot, noms, regles, temps, texte as mise_en_forme
from .noyau import emetteur as emetteur_mod
from .noyau import reactions as reactions_mod

DUREE_BOUCLE_MAX_S = 285            # 4 min 45 : la passe de 5 min suivante prend le relais (le flock évite tout chevauchement)
FUSION_RESIGNE_MIN = 10             # un réveil ouvert n'est re-signé qu'après 10 min
FUSION_RESIGNE_TITULAIRE_MIN = 2        # ... 2 min pour un réveil `titulaire` (conversation)
OUVERT_MAX_MIN = 60                 # au-delà, un réveil jamais pris en compte n'absorbe plus les messages
ECHECS_SIGNE_MAX = 3                # tentatives de signe consécutives ratées sur un même réveil
TYPES_CHAT = ("chat_1a1", "chat_groupe")
PRIORITE_MOTIFS = ("titulaire", "canal_auto", "urgent", "message_entrant", "sujet_a_cadrer", "point", "sante")

_RE_MACHINE = re.compile(r"(no[-_.]?reply|do[-_.]?not[-_.]?reply|notification|mailer-daemon|postmaster|bounce"
                         r"|microsoft|teams\.mail)", re.I)


# ======================================================================
# Décisions pures
# ======================================================================

def nature_auteur(nom, mail, compte_id=None):
    """'machine' pour une adresse de type noreply/notification/microsoft, ou un auteur sans mail ni identifiant
    (application Teams) ; sinon 'humain'."""
    if _RE_MACHINE.search(" ".join(x for x in (nom, mail) if x)):
        return "machine"
    if not mail and not compte_id:
        return "machine"
    return "humain"


def type_pour_urgence(canal_type):
    return "mail" if canal_type == "conversation_mail" else "chat"


def type_evenement(annule, changement):
    """Type de message d'agenda pour `regles.evaluer_urgence`."""
    if annule:
        return "agenda_annule"
    return "agenda_nouveau" if changement == "nouveau" else "agenda_modifie"


def est_sujet_a_cadrer(urgence, nature, personne_creee, canal_sans_rattachement):
    """Règle du docstring de module."""
    return (urgence != "aucune" and nature == "humain"
            and bool(personne_creee or canal_sans_rattachement))


RAISON_ID_MAJ = "id Graph mis à jour : mail déplacé"


def decider_mail_deplace(existants, ref_message, canal_id, ref_conversation, recu_le, ids_passes=()):
    """ (pur) : un mail dont l'`internet_message_id` est déjà en base pour un AUTRE id Graph est-il le
    même mail, déplacé dans Outlook (Graph lui donne alors un nouvel id) ? ('deplace', message_id) si c'est sûr,
    sinon ('nouveau', None) (rien de connu) ou ('homonyme', None) : homonyme légitime — un mail envoyé à
    soi-même a un exemplaire dans Envoyés et un dans la Boîte de réception — et le comportement actuel (un second
    message) est gardé.

    Sûr = un SEUL message en base (hors `ignore`) de cet internet_message_id, le même canal OU la même
    conversation, le même `recu_le`, et l'ancien id Graph ne revient pas dans `ids_passes` (les ids de la passe en
    cours : les deux exemplaires d'un envoi à soi-même y seraient tous les deux)."""
    candidats = [r for r in existants if r.get("statut") != "ignore"]
    if not candidats:
        return "nouveau", None
    if len(candidats) > 1:
        return "homonyme", None
    c = candidats[0]
    if c["ref_message"] == ref_message:
        return "nouveau", None         # déjà connu : la collecte l'a sauté avant d'arriver ici
    meme_discussion = (c["canal_id"] == canal_id
                       or (ref_conversation and c.get("ref_conversation") == ref_conversation))
    if not meme_discussion or c["recu_le"] != recu_le or c["ref_message"] in set(ids_passes or ()):
        return "homonyme", None
    return "deplace", c["id"]


def chats_chauds(canaux, maintenant):
    """Références des chats dont `chaud_jusqu_a` est dans le futur (canaux = lignes de table)."""
    now = temps.analyser(maintenant)
    return [c["ref_externe"] for c in canaux
            if c.get("type") in TYPES_CHAT and c.get("chaud_jusqu_a")
            and temps.analyser(c["chaud_jusqu_a"]) > now]


def chats_reactifs(canaux, maintenant):
    """Références des chats en mode réactif, fenêtre ouverte : ils se relisent comme des chats chauds."""
    now = temps.analyser(maintenant)
    return [c["ref_externe"] for c in canaux
            if c.get("type") in TYPES_CHAT and c.get("reactif_jusqu_a")
            and temps.analyser(c["reactif_jusqu_a"]) > now]


def refs_boucle(refs_chauds, refs_notes):
    """Chats relus à chaque tour de la boucle : les chats chauds + les chats de notes (toujours chauds), sans doublon."""
    return list(dict.fromkeys(list(refs_chauds or []) + list(refs_notes or [])))


def refs_notes_configurees(texte):
    """« 48:notes, 19:xxx:notes » -> ["48:notes", ...] (config `collecte.chats_notes`)."""
    return [r.strip() for r in (texte or "").split(",") if r.strip()]


def apres_pour_lecture(derniere_en_base, curseur):
    """Borne `apres_iso` de la relecture d'un chat de notes : le dernier message en base, sinon la date du curseur
    (`[date, id]`), sinon None."""
    if derniere_en_base:
        return derniere_en_base
    if curseur and curseur[0]:
        return curseur[0]
    return None


# ----: deux passes, Teams chaque minute, mails + agenda toutes les 5 min --------------------------------
DUREE_BOUCLE_TEAMS_S = 50           # la passe Teams (timer 1 min) s'arrête avant la suivante ; le flock Teams évite tout chevauchement
RECUL_MIN_S = 120                   # premier recul après un 429
RECUL_MAX_S = 900                   # plafond du recul (15 min)
ECHECS_SANTE_TEAMS = 5              # une passe par minute : 5 échecs de suite (pas 3) avant l'alerte santé
SEUIL_CHAT_ILLISIBLE = 5            # passes de suite où un même chat est illisible avant l'alerte santé
SECTIONS_CURSEURS = {"complete": ("mails_vus", "agenda", "chats", "notes"), "mails": ("mails_vus", "agenda"),
                     "teams": ("chats", "notes"), "notes": ("notes",)}


def genre_passe(options):
    """Genre d'une passe d'après ses options (pur) : 'teams' (chats + chat de notes), 'notes' (chat de notes seul, hors
    créneau), 'mails' (mails + agenda), 'complete' (tout, ancien comportement : amorçage, `--complete`)."""
    options = options or {}
    if options.get("seulement_teams"):
        return "teams"
    if options.get("seulement_notes"):
        return "notes"
    if options.get("sans_teams"):
        return "mails"
    return "complete"


def etiquette_passe(systeme, genre):
    """Valeur de `passe.connecteur` : les passes Teams se distinguent des autres (santé, `collecte etat`)."""
    return systeme + ":teams" if genre in ("teams", "notes") else systeme


def fusion_curseurs(actuels, nouveaux, ecrites):
    """Curseurs à écrire (pur) : les sections `ecrites` viennent de la passe, les autres restent celles de la base AU
    MOMENT de l'écriture (deux passes de genres différents ne s'écrasent jamais). `limites_signalees` : union."""
    sortie = copy.deepcopy(actuels or {})
    for cle in ecrites:
        if cle in (nouveaux or {}):
            sortie[cle] = copy.deepcopy(nouveaux[cle])
    sortie["v"] = (nouveaux or {}).get("v", sortie.get("v", 1))
    limites = list((actuels or {}).get("limites_signalees") or []) + list((nouveaux or {}).get("limites_signalees") or [])
    sortie["limites_signalees"] = list(dict.fromkeys(limites))
    return sortie


def recul_apres_429(recul_actuel_s, retry_after_s):
    """(recul suivant, pause avant la prochaine tentative), en secondes (pur). Le recul double (120, 240, … 900) ; la
    pause n'est jamais plus courte que le `Retry-After` demandé par Microsoft."""
    recul = min(RECUL_MAX_S, max(RECUL_MIN_S, 2 * int(recul_actuel_s or 0)))
    return recul, max(recul, int(-(-(retry_after_s or 0) // 1)))


def pause_en_cours(pause_jusqu_a, maintenant):
    """Reste-t-il du recul à tenir ? (pur ; ISO UTC ou None). Rend les secondes restantes (0 si terminé)."""
    if not pause_jusqu_a:
        return 0
    reste = (temps.analyser(pause_jusqu_a) - temps.analyser(maintenant)).total_seconds()
    return int(reste) + 1 if reste > 0 else 0


def echecs_sante(genre, statuts):
    """Échecs consécutifs comptés pour la santé (pur) : les passes Teams (une par minute) en exigent
    `ECHECS_SANTE_TEAMS`, sinon une coupure de 3 minutes alerterait ; en dessous, 0."""
    n = echecs_en_tete(statuts)
    return n if genre not in ("teams", "notes") or n >= ECHECS_SANTE_TEAMS else 0


_RE_ILLISIBLE = re.compile(r"chat illisible (\S+)")


def chats_illisibles_dans(texte):
    """Refs (tronquées à 14 caractères par le connecteur) des chats marqués « chat illisible » dans le texte d'erreurs
    d'une passe (pur)."""
    return set(_RE_ILLISIBLE.findall(texte or ""))


def chats_illisibles_persistants(statuts, seuil=SEUIL_CHAT_ILLISIBLE):
    """chats illisibles dans CHACUNE des `seuil` dernières passes (`statuts` : textes d'erreurs, récents
    d'abord) (pur). Liste triée ; vide s'il y a moins de `seuil` passes."""
    if len(statuts) < seuil:
        return []
    communs = None
    for s in statuts[:seuil]:
        refs = chats_illisibles_dans(s)
        communs = refs if communs is None else communs & refs
        if not communs:
            return []
    return sorted(communs)


def texte_avertissements(avertissements):
    """Texte d'erreurs d'une passe (600 caractères, 120 par avertissement) ; les « chat illisible » d'abord, pour que
    la santé les retrouve même quand la passe en porte beaucoup (pur)."""
    tries = sorted(avertissements, key=lambda a: not _RE_ILLISIBLE.search(a[:120]))
    return ("avertissements : " + " | ".join(a[:120] for a in tries))[:600]


def continuer_boucle(ecoule_s, refs_chauds, pause_s, limite_s=DUREE_BOUCLE_MAX_S, en_creneau=True):
    """Faut-il refaire un tour (dormir `pause_s` puis relire) ? Oui s'il reste un chat chaud, si l'on est dans
    le créneau et si le tour suivant tient avant la limite."""
    return bool(refs_chauds) and bool(en_creneau) and ecoule_s + pause_s < limite_s


def delai_resigne_min(motif):
    """Minutes avant de re-signer un réveil ouvert : 2 pour `titulaire`, 10 pour les autres."""
    return FUSION_RESIGNE_TITULAIRE_MIN if motif == "titulaire" else FUSION_RESIGNE_MIN


def doit_signer(dernier_signe, maintenant, echecs_consecutifs, delai_min=FUSION_RESIGNE_MIN):
    """Signer (ou re-signer) un réveil ? Jamais tenté : oui. Sinon : pas après 3 échecs de suite, et pas avant
    `delai_min` (10 par défaut, 2 pour `titulaire`) minutes après la dernière tentative."""
    if dernier_signe is None:
        return True
    if echecs_consecutifs >= ECHECS_SIGNE_MAX:
        return False
    return (temps.analyser(maintenant) - temps.analyser(dernier_signe)).total_seconds() >= delai_min * 60


def echecs_en_tete(statuts):
    """Nombre d'échecs consécutifs en tête d'une liste (récents d'abord) de valeurs 'ECHEC…' / autre."""
    n = 0
    for s in statuts:
        if s and str(s).startswith("ECHEC"):
            n += 1
        else:
            break
    return n


def motif_principal(motifs):
    return sorted(motifs, key=PRIORITE_MOTIFS.index)[0]


# ======================================================================
# Personnes
# ======================================================================

def _titulaire_id(con, lot):
    if "titulaire" not in lot:
        r = depot.un(con, "SELECT id FROM personne WHERE est_titulaire=1 ORDER BY id LIMIT 1")
        lot["titulaire"] = r["id"] if r else None
    return lot["titulaire"]


def _index_noms(con, lot):
    if "noms" not in lot:
        idx = {}
        for r in depot.tous(con, "SELECT id, nom FROM personne WHERE archive_le IS NULL"):
            idx.setdefault(noms.normaliser(r["nom"]), set()).add(r["id"])
        for r in depot.tous(con, "SELECT a.personne_id AS id, a.alias_normalise AS a FROM personne_alias a "
                                 "JOIN personne p ON p.id=a.personne_id WHERE p.archive_le IS NULL"):
            idx.setdefault(r["a"], set()).add(r["id"])
        lot["noms"] = idx
    return lot["noms"]


def _par_identite(con, type_, valeur):
    if not valeur:
        return None
    r = depot.un(con, "SELECT personne_id FROM identite WHERE type=? AND lower(valeur)=lower(?) AND valide_au IS NULL "
                      "ORDER BY id DESC LIMIT 1", (type_, valeur))
    return r["personne_id"] if r else None


def _par_nom(con, lot, nom):
    """Candidats par égalité normalisée stricte du nom ou d'un alias (jamais de proximité floue)."""
    if not nom or not noms.normaliser(nom):
        return set()
    return set(_index_noms(con, lot).get(noms.normaliser(nom)) or ())


def domaine_de(adresse):
    """Domaine (minuscules) d'une adresse mail, ou None."""
    a = (adresse or "").strip().lower()
    return a.rsplit("@", 1)[1] if "@" in a and a.rsplit("@", 1)[1] else None


def decider_rattachement(canal_type, pid_identite, aad_connu, candidats_exacts, mail=None, domaine_interne=None,
                         sans_mail=()):
    """Décision pure du rattachement d'un auteur : ('identite', pid) | ('nom', pid) | ('creer', None).

    Identité (mail ou compte_id connus) d'abord. Teams : par nom seulement si l'compte_id n'est dans aucune identité connue
    ET qu'un seul candidat a exactement ce nom (égalité normalisée). Mail (ou source sans canal) : jamais par nom,
    SAUF si l'adresse a exactement le domaine du titulaire (`domaine_interne`), qu'un seul candidat porte ce nom et que
    ce candidat (dans `sans_mail`) n'a encore aucune identité mail ; une adresse d'un autre domaine ne rattache jamais
    par le nom (règle de sécurité : un nom se copie, une adresse interne ne se forge pas)."""
    if pid_identite is not None:
        return "identite", pid_identite
    candidats = set(candidats_exacts or ())
    if canal_type == "conversation_mail" or canal_type is None:
        d = domaine_de(mail)
        if d and domaine_interne and d == domaine_interne.lower() and len(candidats) == 1:
            pid = next(iter(candidats))
            if pid in set(sans_mail or ()):
                return "nom", pid
        return "creer", None
    if aad_connu:
        return "creer", None
    if len(candidats) == 1:
        return "nom", next(iter(candidats))
    return "creer", None


def _nature_de(con, pid):
    r = depot.un(con, "SELECT nature FROM personne WHERE id=?", (pid,))
    return r["nature"] if r else "humain"


def _lier_identites(con, pid, mail, compte_id, now):
    """Ajoute l'identité observée si cette personne ne l'a pas déjà (quel que soit le système noté).
    Rend les types ajoutés (l'adresse n'est écrite que dans `identite.valeur`, jamais dans l'historique)."""
    ajoutes = []
    for type_, valeur in (("mail", (mail or "").lower()), ("compte_id", compte_id or "")):
        if not valeur:
            continue
        if depot.un(con, "SELECT id FROM identite WHERE personne_id=? AND type=? AND lower(valeur)=lower(?) "
                         "AND valide_au IS NULL", (pid, type_, valeur)):
            continue
        depot.versionner(con, "identite", {"personne_id": pid, "systeme": registre.systeme(), "type": type_, "valeur": valeur},
                         {}, le=now, par="code")
        ajoutes.append(type_)
    return ajoutes


def _slug_libre(con, base):
    base = base or "inconnu"
    slug, n = base, 1
    while depot.un(con, "SELECT id FROM personne WHERE slug=?", (slug,)):
        n += 1
        slug = "%s-%d" % (base, n)
    return slug


def _creer_personne(con, lot, nom, mail, compte_id, now):
    nature = nature_auteur(nom, mail, compte_id)
    base = noms.slug(nom) if nom else ""
    if not base and mail:
        base = noms.slug(mail.split("@")[0].replace(".", " ").replace("_", " "))
    pid = depot.inserer(con, "personne", {"slug": _slug_libre(con, base), "nom": nom or mail or base,
                                          "nature": nature, "est_titulaire": 0}, par="code", tracer=True)
    _lier_identites(con, pid, mail, compte_id, now)
    depot.versionner(con, "confiance", {"personne_id": pid},
                     {"niveau": "a_qualifier", "raison": "créée par la collecte (auteur inconnu)", "source": "observe"},
                     le=now, par="code")
    if nom:
        _index_noms(con, lot).setdefault(noms.normaliser(nom), set()).add(pid)
    lot["creees"].add(pid)
    return pid, nature


def rattacher_auteur(con, lot, nom, mail, compte_id, now, creer=True, canal_type=None):
    """(personne_id|None, cree: bool, nature|None) : identité (mail, compte_id) -> nom exact (Teams seulement)
    -> création `a_qualifier`. `canal_type` None est traité comme un mail (aucun rapprochement par nom)."""
    if not (nom or mail or compte_id):
        return None, False, None
    cle = (mail or "").lower() or compte_id or noms.normaliser(nom)
    if cle in lot["auteurs"]:
        pid = lot["auteurs"][cle]
        return pid, pid in lot["creees"], _nature_de(con, pid)
    pid_aad = _par_identite(con, "compte_id", compte_id)
    pid_id = _par_identite(con, "mail", mail) or pid_aad
    candidats = _par_nom(con, lot, nom) if pid_id is None else set()
    domaine = lot.get("domaine_interne")
    sans_mail = {c for c in candidats if not depot.un(
        con, "SELECT id FROM identite WHERE personne_id=? AND type='mail' AND valide_au IS NULL", (c,))}
    voie, pid = decider_rattachement(canal_type, pid_id, pid_aad is not None, candidats, mail, domaine, sans_mail)
    cree = False
    if voie == "identite":
        _lier_identites(con, pid, mail, compte_id, now)    # identité exacte : on complète l'autre
    elif voie == "nom":
        # rattachement par le nom : on enregistre l'identité observée pour que la suite passe par l'id.
        # Teams : l'compte_id (et le mail seulement s'il est du domaine interne et que la personne n'en a pas) ;
        # mail : le mail (décision déjà prise sur le domaine).
        mail_ok = domaine_de(mail) == (domaine or "").lower() and domaine_de(mail) is not None and pid in sans_mail
        for type_ in _lier_identites(con, pid, mail if mail_ok else None, compte_id, now):
            depot.historiser(con, "personne", pid, "identite_rattachee", None, "graph:" + type_, par="code")
    elif voie == "creer":
        pid = None
        if creer:
            pid, _ = _creer_personne(con, lot, nom, mail, compte_id, now)
            cree = True
    if pid is not None:
        lot["auteurs"][cle] = pid
    return pid, cree, (_nature_de(con, pid) if pid is not None else None)


def _groupes_de(con, lot, pid):
    if pid is None:
        return []
    if pid not in lot["groupes"]:
        lot["groupes"][pid] = [r["groupe_id"] for r in depot.tous(
            con, "SELECT groupe_id FROM groupe_membre WHERE personne_id=? AND valide_au IS NULL", (pid,))]
    return lot["groupes"][pid]


def couverture_mandat_auto(con, lot, canal_id, canal_type, pid, sujet_pressenti=None):
    """(couvert, sujets à qualifier) : couvert si le message est automatique sous mandat sans sujet, OU s'il le deviendrait
    une fois son sujet qualifié (mandat par sujet ; `sujets` non vide = « sous réserve de qualifier »). Le
    sujet hérité n'engage toujours pas la matrice : il ne fait que passer en tête des sujets à qualifier."""
    contexte = {"canal_id": canal_id, "canal_type": canal_type, "sujet_id": None,
                "interlocuteurs": [{"personne_id": pid, "groupes": _groupes_de(con, lot, pid)}]}
    mode = regles.resoudre_mode(lot["matrice"], contexte)
    if mode["envoi"] == "auto" and mode["mandat_id"] is not None:
        return True, []
    sujets = [s["sujet_id"] for s in regles.auto_si_qualifie(lot["matrice"], contexte, sujet_pressenti)]
    return bool(sujets), sujets


def couvert_par_mandat_auto(con, lot, canal_id, canal_type, pid):
    return couverture_mandat_auto(con, lot, canal_id, canal_type, pid)[0]


# ======================================================================
# Canaux, événements, messages
# ======================================================================

def _canal(con, lot, ref, c, now):
    """(canal_id, type) : le crée (avec ses liens) ou le met à jour (titre) ; membres vus enregistrés."""
    if ref in lot["canaux"]:
        return lot["canaux"][ref]
    from .noyau import espaces as esp_pur
    systeme = lot["systeme"]
    compte_id = lot.get("compte_id")
    espace_id = lot.get("espace_id")
    if compte_id is not None:
        row = depot.un(con, "SELECT id, type, titre FROM canal WHERE systeme=? AND compte_id=? AND ref_externe=?",
                       (systeme, compte_id, ref))
        if row is None:
            row = depot.un(con, "SELECT id, type, titre FROM canal WHERE systeme=? AND compte_id IS NULL AND ref_externe=?",
                           (systeme, ref))
            if row is not None:
                con.execute("UPDATE canal SET compte_id=?, espace_id=COALESCE(espace_id, ?), outil=COALESCE(outil, ?) WHERE id=?",
                            (compte_id, espace_id, esp_pur.outil_de(systeme, row["type"]), row["id"]))
    else:
        row = depot.un(con, "SELECT id, type, titre FROM canal WHERE systeme=? AND ref_externe=? ORDER BY id LIMIT 1",
                       (systeme, ref))
    if row is None:
        type_ = (c or {}).get("type") or "chat_groupe"
        outil = (c or {}).get("outil") or esp_pur.outil_de(systeme, type_)
        cid = depot.inserer(con, "canal", {
            "systeme": systeme, "type": type_, "ref_externe": ref,
            "titre": (c or {}).get("titre"), "compte_id": compte_id, "espace_id": espace_id, "outil": outil,
        }, par="code", tracer=True)
        depot.lier(con, "canal", cid, systeme, "chat_id" if type_ != "conversation_mail" else "conversation_id", ref)
        row = {"id": cid, "type": type_, "titre": (c or {}).get("titre")}
    elif c and c.get("titre") and c["titre"] != row["titre"]:
        depot.modifier(con, "canal", row["id"], {"titre": c["titre"]}, par="code")
    lot["canaux"][ref] = (row["id"], row["type"])
    if c:
        rattacher_membres(con, lot, row["id"], c.get("membres") or [], now, row["type"])
    return lot["canaux"][ref]


def rattacher_membres(con, lot, canal_id, membres, now, canal_type=None):
    """Écrit `canal_membre` AVEC la personne (lot N11) : identité (mail, compte_id) -> nom exact (Teams, comme pour un auteur)
    -> création `a_qualifier` dans un chat 1-à-1 (l'interlocuteur est forcément quelqu'un). Les adresses du titulaire le
    rattachent au titulaire. Un membre déjà connu mais sans personne est rattaché à cette occasion (réparation à l'usage)."""
    connus = {}
    for r in depot.tous(con, "SELECT id, mail, nom, personne_id FROM canal_membre WHERE canal_id=? AND parti_le IS NULL",
                        (canal_id,)):
        connus[(r["mail"] or "").lower() or noms.normaliser(r["nom"])] = r
    adresses = lot.get("adresses_titulaire") or ()
    for m in membres:
        mail = (m.get("mail") or "").lower()
        cle = mail or noms.normaliser(m.get("nom"))
        if not cle:
            continue
        deja = connus.get(cle)
        if deja is not None and deja["personne_id"] is not None:
            con.execute("UPDATE canal_membre SET vu_le=? WHERE id=?", (now, deja["id"]))
            continue
        if mail and mail in adresses:
            pid = _titulaire_id(con, lot)
        else:
            creer = canal_type == "chat_1a1" and bool(adresses) and bool(mail or m.get("compte_id"))
            pid, _, _ = rattacher_auteur(con, lot, m.get("nom"), m.get("mail"), m.get("compte_id"), now, creer=creer,
                                         canal_type=canal_type)
        if deja is not None:
            con.execute("UPDATE canal_membre SET vu_le=?, personne_id=COALESCE(?, personne_id) WHERE id=?",
                        (now, pid, deja["id"]))
            continue
        depot.inserer(con, "canal_membre", {"canal_id": canal_id, "personne_id": pid, "mail": m.get("mail"),
                                            "nom": m.get("nom"), "attendu": 0, "vu_le": now})


def _canal_agenda(con, lot, now):
    return _canal(con, lot, "agenda", {"type": "agenda", "titre": "Agenda", "membres": []}, now)


def analyse_est_bloc(sujet):
    return mise_en_forme.est_bloc(sujet)


def _ecrit_par_nous(con, gid, now, minutes=15):
    """Une écriture d'agenda de l'application sur cet événement date de moins de `minutes` minutes (curseur
    `agenda`/`ecrit:<id>`, posé par `services_agenda`) : le changement vu est le nôtre, pas une nouvelle."""
    le = depot.lire_curseur(con, "agenda", "ecrit:%s" % gid)
    return bool(le) and temps.analyser(now) - temps.analyser(le) < timedelta(minutes=minutes)


def _ecrire_champs_agenda(con, lot, eid, ev, now):
    """Champs d'agenda du lot N10 et participants (remplacés) d'un événement déjà en base."""
    con.execute("UPDATE evenement SET reponse_titulaire=?, est_organisateur=?, montre_comme=?, toute_journee=?, "
                "type_evenement=?, signature_agenda=?, bloc=MAX(bloc, ?), agenda_id=?, agenda_nom=? WHERE id=?",
                (ev.get("reponse_titulaire"), int(bool(ev.get("est_organisateur"))), ev.get("montre_comme"),
                 int(bool(ev.get("toute_journee"))), ev.get("type_evenement"), ev.get("signature_agenda"),
                 int(analyse_est_bloc(ev.get("sujet"))), ev.get("agenda_id"), ev.get("agenda_nom"), eid))
    con.execute("DELETE FROM evenement_participant WHERE evenement_id=?", (eid,))
    for p in ev.get("participants") or []:
        ppid, _, _ = rattacher_auteur(con, lot, p.get("nom"), p.get("mail"), None, now, creer=False,
                                    canal_type="conversation_mail")
        depot.inserer(con, "evenement_participant", {"evenement_id": eid, "personne_id": ppid, "nom": p.get("nom"),
                                                     "mail": p.get("mail"), "reponse": p.get("reponse"),
                                                     "role": p.get("role")})


def _enregistrer_evenement(con, lot, ev, now, amorce, infos):
    """Insère ou met à jour un événement ; rend 'nouveau'|'modifie'|'inchange'. Un changement notable hors
    amorçage devient un message de l'agenda si une règle d'urgence le touche (sinon rien ne réveille)."""
    gid = ev["ref_evenement"]
    ag_id = ev.get("agenda_id")
    ref_canal_ag = ("agenda:%s" % ag_id) if ag_id else "agenda"
    canal_ag_id, _ = _canal(con, lot, ref_canal_ag, {"type": "agenda", "titre": ev.get("agenda_nom") or "Agenda", "membres": []}, now)
    compte_id = lot.get("compte_id")
    espace_id = lot.get("espace_id")
    ligne = depot.un(con, "SELECT id, signature, signature_agenda FROM evenement WHERE canal_id=? AND ref_evenement=?",
                     (canal_ag_id, gid))
    if ligne is None:
        ligne = depot.un(con, "SELECT id, signature, signature_agenda FROM evenement WHERE canal_id IS NULL AND ref_evenement=?",
                         (gid,))
    if ligne and ligne["signature"] == ev["signature"]:
        # lot N10 : même événement pour les réveils, mais les champs d'agenda (réponse du titulaire, showAs, rôles…) ont pu
        # changer ou n'avoir jamais été lus : mise à jour SILENCIEUSE (aucun message, aucun réveil)
        con.execute("UPDATE evenement SET vu_le=?, canal_id=?, compte_id=COALESCE(compte_id, ?), "
                    "espace_id=COALESCE(espace_id, ?) WHERE id=?",
                    (now, canal_ag_id, compte_id, espace_id, ligne["id"]))
        if ligne["signature_agenda"] != ev.get("signature_agenda"):
            _ecrire_champs_agenda(con, lot, ligne["id"], ev, now)
        return "inchange"
    changement = "modifie" if ligne else "nouveau"
    if not ligne and ev.get("changement") == "inchange":
        changement = "inchange"                 # connu du curseur, pas de la base : on enregistre sans rien signaler
    pid, _, _ = rattacher_auteur(con, lot, ev.get("organisateur_nom"), ev.get("organisateur_mail"), None, now, creer=False,
                                canal_type="conversation_mail")
    valeurs = {"ical_uid": ev.get("ical_uid"), "sujet": ev.get("sujet"), "debut": ev.get("debut"), "fin": ev.get("fin"),
               "organisateur_id": pid, "organisateur_nom": ev.get("organisateur_nom"),
               "en_ligne": int(bool(ev.get("en_ligne"))), "annule": int(bool(ev.get("annule"))),
               "modifie_source_le": ev.get("modifie_source_le"), "signature": ev["signature"],
               "canal_id": canal_ag_id, "compte_id": compte_id, "espace_id": espace_id}
    if ligne:
        eid = ligne["id"]
        depot.modifier(con, "evenement", eid, valeurs, par="code")
    else:
        valeurs["ref_evenement"] = gid
        eid = depot.inserer(con, "evenement", valeurs)
        depot.lier(con, "evenement", eid, lot["systeme"], "event_id", gid)
    _ecrire_champs_agenda(con, lot, eid, ev, now)
    con.execute("UPDATE evenement SET vu_le=? WHERE id=?", (now, eid))
    if amorce or changement == "inchange":
        return changement
    if ev.get("est_organisateur") or analyse_est_bloc(ev.get("sujet")) or _ecrit_par_nous(con, gid, now):
        return changement       # lot N10 : un changement qu'a fait le titulaire (ou l'assistant) lui-même n'est pas une nouvelle
    if ev.get("fin") and ev["fin"] < now:
        return changement       # événement déjà terminé : rien à signaler (un réveil pour une réunion passée n'a aucun sens)
    typ = type_evenement(ev.get("annule"), changement)
    verbe = {"agenda_annule": "annulé", "agenda_modifie": "modifié", "agenda_nouveau": "nouveau"}[typ]
    objet = ev.get("sujet")
    corps = "Événement %s : %s (de %s à %s, heure locale)" % (
        verbe, objet or "(sans titre)", temps.heure_locale(ev["debut"]), temps.heure_locale(ev["fin"]))
    u = regles.evaluer_urgence({"auteur_personne_id": pid, "auteur_nom": ev.get("organisateur_nom"), "objet": objet,
                                "corps_texte": corps, "type": typ, "de_titulaire": False}, lot["regles_urgence"], [])
    if u["urgence"] == "aucune":
        return changement
    canal_id, canal_type = _canal_agenda(con, lot, now)
    mid = depot.inserer(con, "message", {
        "canal_id": canal_id, "ref_message": "evt:%s:%s" % (gid, ev["signature"]), "auteur_personne_id": pid,
        "auteur_nom": ev.get("organisateur_nom"), "auteur_mail": ev.get("organisateur_mail"), "de_titulaire": 0,
        "recu_le": ev.get("modifie_source_le") or now, "objet": objet, "corps_texte": corps, "a_pieces": 0,
        "urgence": u["urgence"], "regle_urgence_id": u["regle_urgence_id"], "statut": "nouveau",
        "passe_id": lot["passe_id"]})
    depot.ajouter_etat(con, "message_statut", "message_id", mid, "nouveau", par="code", raison="collecte (agenda)", le=now)
    infos.append({"id": mid, "canal_id": canal_id, "canal_type": canal_type, "urgence": u["urgence"],
                  "couvert_par_mandat_auto": False, "sujet_a_cadrer": False, "recu_le": now, "de_titulaire": False,
                  "nature": "agenda"})
    return changement


def _rattachement_canal(con, lot, canal_id):
    """Dernier (sujet_id, dossier_id) rattaché dans la discussion, ou (None, None)."""
    if canal_id not in lot["rattachement"]:
        r = depot.un(con, "SELECT sujet_id, dossier_id FROM message WHERE canal_id=? AND (sujet_id IS NOT NULL "
                          "OR dossier_id IS NOT NULL) ORDER BY recu_le DESC, id DESC LIMIT 1", (canal_id,))
        lot["rattachement"][canal_id] = (r["sujet_id"], r["dossier_id"]) if r else (None, None)
    return lot["rattachement"][canal_id]


def decider_emetteur(message, ids_envoi, marque=None, ecritures=None, titre_canal=None):
    """Qui a écrit ce message (pur) : voir `noyau/emetteur.py`. `message["de_titulaire"]` : l'auteur Graph est le titulaire."""
    return emetteur_mod.decider_emetteur(message, ids_envoi, marque, ecritures, titre_canal)


def lire_journal_ecritures(chemin=None):
    """`ecritures.log` en lecture seule -> écritures Teams exploitables ; [] si illisible (jamais d'échec de collecte)."""
    chemin = chemin or os.environ.get("ASSISTANT_ECRITURES_LOG") or plateforme.chemin_ecritures_log()
    try:
        with open(chemin, encoding="utf-8", errors="replace") as f:
            return emetteur_mod.lire_ecritures(f.read())
    except OSError:
        return []


def corriger_emetteurs_envoyes(con):
    """Course : l'id Graph d'un envoi est écrit APRÈS la collecte du message. À chaque passe, tout message dont l'id est
    dans `envoi` devient `assistant` (nombre de lignes corrigées rendu)."""
    return con.execute("""UPDATE message SET emetteur='assistant'
        WHERE ref_message IN (SELECT ref_message FROM envoi WHERE ref_message IS NOT NULL)
          AND (emetteur IS NULL OR emetteur<>'assistant')""").rowcount


def enregistrer_destinataires(con, lot, message_id, destinataires, now, creer=False):
    """Destinataires (to/cc) d'un mail dans `message_destinataire` (lot N9) ; idempotent (index unique). Rattachés comme
    des auteurs de mail (jamais par le nom seul pour une adresse externe) ; `creer` : les inconnus sont créés
    « à qualifier » (mails ENVOYÉS par le titulaire seulement : on ne crée pas une personne par adresse en copie d'un reçu).
    Rend le nombre de lignes ajoutées."""
    ajoutes = 0
    for d in destinataires or []:
        if not (d.get("mail") or d.get("nom")) or d.get("role") not in ("to", "cc"):
            continue
        # Le titulaire est enregistré comme les autres : « le titulaire : to » doit se lire. L'inventaire l'écarte lui-même
        # (`noyau/inventaire.agreger`), et on ne crée jamais sa fiche ici.
        est_titulaire = (d.get("mail") or "").lower() in (lot.get("adresses_titulaire") or ())
        pid, _, _ = rattacher_auteur(con, lot, d.get("nom"), d.get("mail"), None, now, creer=creer and not est_titulaire,
                                     canal_type="conversation_mail")
        cur = con.execute("INSERT OR IGNORE INTO message_destinataire (message_id, personne_id, nom, mail, role) "
                          "VALUES (?,?,?,?,?)", (message_id, pid, d.get("nom"), (d.get("mail") or "").lower() or None, d["role"]))
        ajoutes += cur.rowcount
    return ajoutes


def _enregistrer_message(con, lot, m, canal_id, canal_type, now, amorce, infos, compte, raison_amorce=None):
    gid = m["ref_message"]
    if depot.un(con, "SELECT id FROM message WHERE ref_message=?", (gid,)):
        compte["deja_connus"] += 1
        return
    if m.get("internet_message_id"):
        # même internet_message_id sous un autre id Graph = mail déplacé (Outlook) : pas de doublon,
        # l'id du message existant est mis à jour, sans urgence ni réveil.
        existants = depot.tous(con, "SELECT id, canal_id, ref_conversation, ref_message, recu_le, statut "
                                    "FROM message WHERE internet_message_id=?", (m["internet_message_id"],))
        voie, cible = decider_mail_deplace(existants, gid, canal_id, m.get("ref_conversation"), m["recu_le"],
                                           lot.get("ids_passes"))
        if voie == "deplace":
            _deplacer_mail(con, cible, m, now)
            compte["deplaces"] += 1
            return
    if "ids_envoi" not in lot:
        lot["ids_envoi"] = {r["ref_message"] for r in depot.tous(
            con, "SELECT ref_message FROM envoi WHERE ref_message IS NOT NULL")}
        lot["ecritures"] = lire_journal_ecritures()
    titres = lot.setdefault("titres", {})
    if canal_id not in titres:
        r = depot.un(con, "SELECT titre FROM canal WHERE id=?", (canal_id,))
        titres[canal_id] = r["titre"] if r else None
    titre = titres[canal_id]
    emetteur = decider_emetteur(m, lot["ids_envoi"], ecritures=lot["ecritures"], titre_canal=titre)
    de_titulaire = bool(m.get("de_titulaire"))
    notes, auteur_nom = canal_type == "notes", m.get("auteur_nom")
    if notes:       # Graph signe tout du nom du titulaire : la marque et les envois de l'application départagent
        envoye = depot.un(con, "SELECT 1 FROM envoi WHERE ref_message=?", (gid,)) is not None
        de_titulaire = regles.auteur_message_notes(m.get("corps_texte"), envoye) == "titulaire"
        if not de_titulaire:
            auteur_nom = "assistant"
    if de_titulaire:
        pid, cree, nature = _titulaire_id(con, lot), False, "humain"
    elif notes:
        pid, cree, nature = None, False, "humain"
    else:
        pid, cree, nature = rattacher_auteur(con, lot, m.get("auteur_nom"), m.get("auteur_mail"),
                                             m.get("auteur_compte_id"), now, canal_type=canal_type)
    sujet_id, dossier_id = _rattachement_canal(con, lot, canal_id)
    dossier = depot.un(con, "SELECT * FROM dossier WHERE id=?", (dossier_id,)) if dossier_id else None
    if notes:
        clos_raison = "amorçage" if amorce else (None if de_titulaire else "message de l'assistant (chat de notes)")
    else:
        clos_raison = "message du titulaire" if de_titulaire else ("amorçage" if amorce else None)
    if amorce and raison_amorce:        # rattrapage historique (lot N9) : tout est clos « historique », même du titulaire
        clos_raison = raison_amorce
    urgence, regle_id, relance = "aucune", None, None
    if not clos_raison and not notes:
        u = regles.evaluer_urgence({"auteur_personne_id": pid, "auteur_nom": m.get("auteur_nom"),
                                    "objet": m.get("objet"), "corps_texte": m.get("corps_texte"),
                                    "type": type_pour_urgence(canal_type), "de_titulaire": False},
                                   lot["regles_urgence"], [])
        urgence, regle_id = u["urgence"], u["regle_urgence_id"]
        if dossier:
            relance = regles.echeance_relance({"statut": "nouveau", "recu_le": m["recu_le"]}, dossier, now)
    repond = None
    if m.get("repond_a_ref"):
        r = depot.un(con, "SELECT id FROM message WHERE ref_message=?", (m["repond_a_ref"],))
        repond = r["id"] if r else None
    mid = depot.inserer(con, "message", {
        "canal_id": canal_id, "ref_message": gid, "ref_conversation": m.get("ref_conversation"),
        "internet_message_id": m.get("internet_message_id"), "repond_a_id": repond, "auteur_personne_id": pid,
        "auteur_nom": auteur_nom, "auteur_mail": m.get("auteur_mail"), "de_titulaire": int(de_titulaire),
        "emetteur": emetteur, "recu_le": m["recu_le"], "objet": m.get("objet"), "corps_texte": m.get("corps_texte"),
        "a_pieces": int(bool(m.get("a_pieces"))), "sujet_id": sujet_id, "dossier_id": dossier_id,
        "sujet_source": "herite" if sujet_id is not None else None, "urgence": urgence, "regle_urgence_id": regle_id, "statut": "nouveau", "echeance_relance": relance,
        "passe_id": lot["passe_id"]})
    depot.ajouter_etat(con, "message_statut", "message_id", mid, "nouveau", par="code", raison="collecte", le=now)
    for p in m.get("pieces") or []:
        depot.inserer(con, "piece", {"message_id": mid, "ref_piece": p.get("id"), "nom": p.get("nom"),
                                     "type": p.get("type"), "taille": p.get("taille")})
    for img in m.get("images") or []:
        # image collée (Teams : contenu hébergé ; mail : pièce « inline » cid:) enregistrée comme pièce,
        # SANS son contenu ; `ref_piece` = id du contenu hébergé (chat) ou de la pièce Graph (mail)
        depot.inserer(con, "piece", {"message_id": mid, "ref_piece": img.get("id"), "nom": img.get("nom"),
                                     "type": img.get("type"), "taille": img.get("taille"), "genre": "image"})
    depot.lier(con, "message", mid, registre.systeme(), "message_id", gid)
    if m.get("destinataires"):
        enregistrer_destinataires(con, lot, mid, m["destinataires"], now, creer=de_titulaire and canal_type == "conversation_mail")
    compte["inseres"] += 1
    if clos_raison:
        depot.ajouter_etat(con, "message_statut", "message_id", mid, "clos", par="code", raison=clos_raison, le=now)
        compte["de_titulaire" if de_titulaire else "amorces"] += 1
        return
    if notes:       # Le titulaire parle à l'assistant : réveil immédiat `titulaire`, ni « à cadrer » ni urgence
        infos.append({"id": mid, "canal_id": canal_id, "canal_type": canal_type, "urgence": "aucune",
                      "recu_le": m["recu_le"], "de_titulaire": True, "notes_titulaire": True, "nature": "humain",
                      "couvert_par_mandat_auto": False, "sujet_a_cadrer": False})
        return
    if canal_id not in lot["sans_rattachement"]:
        lot["sans_rattachement"][canal_id] = (sujet_id is None and dossier_id is None)
    entrant = False
    if lot.get("message_entrant_actif") and not de_titulaire:
        titulaire_participe, assistant_participe = (False, False)
        if canal_type == "chat_groupe":
            depuis = temps.vers_utc_iso(temps.analyser(now) - timedelta(days=regles.JOURS_PARTICIPATION))
            titulaire_participe, assistant_participe = participation_groupe(con, canal_id, depuis)
        entrant = regles.message_entrant_concerne(
            {"emetteur": emetteur, "auteur_nom": m.get("auteur_nom"), "auteur_mail": m.get("auteur_mail"),
             "auteur_nature": nature, "destinataires": m.get("destinataires"), "classification": m.get("classification"),
             "mentionne_titulaire": m.get("mentionne_titulaire")},
            {"type": canal_type}, {"adresses_titulaire": lot.get("adresses_titulaire") or (),
                                   "titulaire_participe": titulaire_participe, "assistant_participe": assistant_participe})
    couvert, a_qualifier = couverture_mandat_auto(con, lot, canal_id, canal_type, pid, sujet_pressenti=sujet_id)
    infos.append({
        "id": mid, "canal_id": canal_id, "canal_type": canal_type, "urgence": urgence, "recu_le": m["recu_le"],
        "de_titulaire": False, "nature": nature, "message_entrant": entrant,
        "couvert_par_mandat_auto": couvert, "sujets_a_qualifier": a_qualifier,
        "sujet_a_cadrer": est_sujet_a_cadrer(urgence, nature, cree, lot["sans_rattachement"][canal_id])})


def participation_groupe(con, canal_id, depuis):
    """(titulaire_participe, assistant_participe) dans un `chat_groupe` depuis `depuis` (UTC ISO)."""
    lignes = depot.tous(
        con, "SELECT DISTINCT emetteur, de_titulaire FROM message WHERE canal_id=? AND recu_le>=? "
        "AND (emetteur IN ('titulaire','assistant','assistant_presume') OR (emetteur IS NULL AND de_titulaire=1))",
        (canal_id, depuis))
    titulaire = any(r["emetteur"] == "titulaire" or (r["emetteur"] is None and r["de_titulaire"]) for r in lignes)
    assistant = any(r["emetteur"] in emetteur_mod.DE_AGENT for r in lignes)
    return titulaire, assistant


def _maj_pieces_deplacees(con, message_id, fraiches):
    """id Graph des pièces d'un message déplacé — l'id d'une pièce dépend du message. `fraiches` :
    [{"id","nom","type","taille","genre"}] du listage frais (le plus récent). Par id s'il est déjà le bon, sinon
    par nom ; une pièce jamais vue est ajoutée ; une ligne sans correspond reste (un listage partiel ne doit pas
    perdre ce qui est su)."""
    lignes = depot.tous(con, "SELECT id, ref_piece, nom FROM piece WHERE message_id=?", (message_id,))
    par_id = {l["ref_piece"]: l["id"] for l in lignes if l["ref_piece"]}
    pris = set()
    for p in fraiches:
        pid = par_id.get(p.get("id"))
        if pid is None:
            libres = [l for l in lignes if l["id"] not in pris and l["nom"] == p.get("nom")]
            pid = libres[0]["id"] if libres else None
        if pid is None:
            depot.inserer(con, "piece", {"message_id": message_id, "ref_piece": p.get("id"),
                                         "nom": p.get("nom"), "type": p.get("type"), "taille": p.get("taille"),
                                         "genre": p.get("genre") or "fichier"})
            continue
        pris.add(pid)
        depot.modifier(con, "piece", pid, {"ref_piece": p.get("id")}, par="code")


def _deplacer_mail(con, message_id, m, now):
    """le mail a changé de dossier côté Outlook (même internet_message_id, nouvel id Graph) : le
    message existant garde tout (statut, sujet, dossier…), seuls changent son id Graph et ceux de ses pièces.
    Aucune règle d'urgence, aucun réveil ; trace en `message_statut`."""
    statut = depot.un(con, "SELECT statut FROM message WHERE id=?", (message_id,))["statut"]
    depot.modifier(con, "message", message_id,
                   {"ref_message": m["ref_message"], "a_pieces": int(bool(m.get("a_pieces")))}, par="code")
    depot.lier(con, "message", message_id, registre.systeme(), "message_id", m["ref_message"])
    _maj_pieces_deplacees(con, message_id,
                          [dict(p, genre="fichier") for p in m.get("pieces") or []]
                          + [dict(i, genre="image") for i in m.get("images") or []])
    depot.ajouter_etat(con, "message_statut", "message_id", message_id, statut, par="code",
                       raison=RAISON_ID_MAJ, le=now)


def _section_message(canal_type):
    if canal_type == "notes":
        return "notes"
    return "mails" if canal_type == "conversation_mail" else "chats"


_CACHES_LOT = ("auteurs", "creees", "noms", "groupes", "canaux", "rattachement", "sans_rattachement")


def _sous_savepoint(con, lot, nom, fonction):
    """Exécute `fonction()` dans un SAVEPOINT. Rend (résultat, None) ou (None, exception) après ROLLBACK TO du
    savepoint et restauration des caches du lot (un id créé puis annulé ne doit pas survivre en mémoire)."""
    copie = {k: copy.deepcopy(lot[k]) for k in _CACHES_LOT if k in lot}
    con.execute("SAVEPOINT %s" % nom)
    try:
        r = fonction()
    except Exception as e:
        con.execute("ROLLBACK TO %s" % nom)
        con.execute("RELEASE %s" % nom)
        lot.update(copie)
        return None, e
    con.execute("RELEASE %s" % nom)
    return r, None


def curseurs_apres_erreurs(anciens, nouveaux, chats_en_erreur, mails_en_erreur, evenements_en_erreur):
    """Curseurs à écrire quand certains éléments ont échoué à l'écriture (pur) : le curseur d'un chat en erreur
    reste à sa valeur précédente (ou disparaît), un mail en erreur sort de `mails_vus`, un événement en erreur
    retrouve sa signature précédente (ou disparaît) : tous seront relus à la passe suivante."""
    sortie = copy.deepcopy(nouveaux)
    anciens = anciens or {}
    for ref in chats_en_erreur:
        if "notes" not in anciens and ref in (sortie.get("notes") or {}):
            sortie.pop("notes")             # amorçage du chat de notes incomplet : la section reste « initiale »
            continue
        for cle in ("chats", "notes"):      # le chat de notes a son propre curseur
            if isinstance(sortie.get(cle), dict):
                av = (anciens.get(cle) or {}).get(ref)
                if av is None:
                    sortie[cle].pop(ref, None)
                else:
                    sortie[cle][ref] = av
    if mails_en_erreur and isinstance(sortie.get("mails_vus"), list):
        sortie["mails_vus"] = [i for i in sortie["mails_vus"] if i not in set(mails_en_erreur)]
    for gid in evenements_en_erreur:
        if isinstance(sortie.get("agenda"), dict):
            av = (anciens.get("agenda") or {}).get(gid)
            if av is None:
                sortie["agenda"].pop(gid, None)
            else:
                sortie["agenda"][gid] = av
    return sortie


def ecrire_resultat(con, lot, resultat, now, sections_amorce):
    """Écrit canaux, messages, événements d'un résultat de connecteur. Rend (infos pour les réveils, comptes).

    Chaque message (et chaque événement) est écrit dans un SAVEPOINT : une exception sur l'un l'annule seul, est
    notée dans `lot["erreurs"]` (type d'exception + identifiant Graph, jamais le texte) et le chat / mail / événement
    concerné est mémorisé dans `lot["en_erreur"]` pour que son curseur n'avance pas. La passe continue."""
    infos = []
    compte = {"inseres": 0, "deja_connus": 0, "deplaces": 0, "amorces": 0, "de_titulaire": 0,
              "evenements": {"nouveau": 0, "modifie": 0, "inchange": 0}}
    lot.setdefault("erreurs", [])
    err = lot.setdefault("en_erreur", {"chats": set(), "mails": set(), "evenements": set()})
    # ids de cette passe : si l'ancien id d'un mail revient dans la passe, ses deux exemplaires
    # (envoi à soi-même) y sont tous les deux — jamais de déplacement d'id alors.
    lot["ids_passes"] = {m["ref_message"] for m in resultat.get("messages") or [] if m.get("ref_message")}
    canaux = {c["ref"]: c for c in resultat.get("canaux") or []}
    for ref, c in canaux.items():
        _canal(con, lot, ref, c, now)
    for m in sorted(resultat.get("messages") or [], key=lambda x: x["recu_le"]):
        if not m.get("ref_message"):
            continue

        def ecrire(m=m):
            canal_id, canal_type = _canal(con, lot, m["canal_ref"], canaux.get(m["canal_ref"]), now)
            tmp_infos, tmp_compte = [], {"inseres": 0, "deja_connus": 0, "deplaces": 0, "amorces": 0, "de_titulaire": 0}
            _enregistrer_message(con, lot, m, canal_id, canal_type, now,
                                 _section_message(canal_type) in sections_amorce, tmp_infos, tmp_compte)
            return canal_type, tmp_infos, tmp_compte

        r, e = _sous_savepoint(con, lot, "msg", ecrire)
        if e is not None:
            lot["erreurs"].append("message ignoré : %s %s" % (type(e).__name__, m["ref_message"]))
            err["chats"].add(m["canal_ref"])            # l'un ou l'autre selon le type : sans effet sur l'autre
            err["mails"].add(m["ref_message"])
            continue
        _, tmp_infos, tmp_compte = r
        infos += tmp_infos
        for k, v in tmp_compte.items():
            compte[k] += v
    for ev in resultat.get("evenements") or []:
        c, e = _sous_savepoint(con, lot, "evt", lambda ev=ev: _enregistrer_evenement(
            con, lot, ev, now, "agenda" in sections_amorce, infos))
        if e is not None:
            lot["erreurs"].append("événement ignoré : %s %s" % (type(e).__name__, ev.get("ref_evenement")))
            err["evenements"].add(ev.get("ref_evenement"))
            continue
        compte["evenements"][c] += 1
    r, e = _sous_savepoint(con, lot, "reac", lambda: enregistrer_reactions(con, lot, resultat, now))
    if e is not None:       # jamais d'échec de la passe pour des réactions
        lot["erreurs"].append("réactions ignorées : %s" % type(e).__name__)
    else:
        compte["reactions"] = r
        if r["clos"]:       # un message « pris en compte » par une réaction du titulaire ne réveille pas
            infos = [i for i in infos if i.get("id") not in set(r["clos"])]
    lot["touches"] = {cid for cid, _ in lot["canaux"].values()}
    return infos, compte


# ======================================================================
# Réactions
# ======================================================================

STATUTS_REACTIONS = ("nouveau", "a_lire", "a_repondre", "propose")


def chats_pour_reactions(con, conf, now, systeme=None):
    """Chats dont relire les réactions à cette passe Teams : un message d'autrui encore à traiter (ou proposé) reçu depuis
    `reactions_jours`, relu au plus toutes les `reactions_intervalle_min`, `reactions_par_passe` au plus (budget)."""
    systeme = systeme or registre.systeme()
    try:
        n = conf.getint("collecte", "reactions_par_passe")
        intervalle = conf.getint("collecte", "reactions_intervalle_min")
        jours = conf.getint("collecte", "reactions_jours")
    except (ValueError, KeyError):
        return []
    depuis = temps.vers_utc_iso(temps.analyser(now) - timedelta(days=jours))
    candidats = depot.tous(con, """SELECT c.ref_externe AS ref, MAX(m.recu_le) AS dernier FROM message m
        JOIN canal c ON c.id=m.canal_id
        WHERE c.systeme=? AND c.type IN ('chat_1a1','chat_groupe') AND m.de_titulaire=0
          AND COALESCE(m.emetteur,'autrui')='autrui' AND m.statut IN (%s) AND m.recu_le>=?
        GROUP BY c.id""" % ",".join("?" * len(STATUTS_REACTIONS)), (systeme, *STATUTS_REACTIONS, depuis))
    relus = {r["cle"]: r["valeur"] for r in depot.tous(con, "SELECT cle, valeur FROM curseur WHERE systeme='reactions'")}
    return reactions_mod.chats_a_relire(candidats, relus, now, n, intervalle)


def enregistrer_reactions(con, lot, resultat, now):
    """Écrit les réactions lues (relecture dédiée `resultat["reactions"]` et messages de chat lus par la passe) : ajouts,
    retraits ; une réaction du TITULAIRE (pas une réaction posée par l'application) clôt « pris en compte » le message
    d'autrui encore actif et les précédents de sa rafale (`noyau/reactions`). Rend des comptes et les ids clos."""
    items = []
    for bloc in resultat.get("reactions") or []:
        items += [(x["ref_message"], x["reactions"]) for x in bloc.get("messages") or []]
    for m in resultat.get("messages") or []:
        if m.get("reactions") is not None:
            items.append((m["ref_message"], m["reactions"]))
    sortie = {"ajoutees": 0, "retirees": 0, "du_titulaire": 0, "clos": []}
    if not items:
        return sortie
    app = {r["message_id"] for r in depot.tous(
        con, "SELECT DISTINCT message_id FROM envoi WHERE type='reaction' AND simule=0 AND message_id IS NOT NULL")}
    for gid, lues in items:
        msg = depot.un(con, "SELECT id, canal_id FROM message WHERE ref_message=?", (gid,))
        if msg is None:
            continue
        connues = depot.tous(con, "SELECT id, compte_id, reaction FROM message_reaction WHERE message_id=? AND retiree_le IS NULL",
                             (msg["id"],))
        ajouts, retraits = reactions_mod.differences(connues, lues)
        for r in ajouts:
            em = reactions_mod.emetteur(r, msg["id"] in app)
            pid = _titulaire_id(con, lot) if r.get("de_titulaire") else _par_identite(con, "compte_id", r["compte_id"])
            con.execute("""INSERT INTO message_reaction (message_id, reaction, compte_id, nom, personne_id, emetteur, le, vu_le)
                VALUES (?,?,?,?,?,?,?,?) ON CONFLICT (message_id, compte_id, reaction) DO UPDATE SET retiree_le=NULL,
                vu_le=excluded.vu_le, emetteur=excluded.emetteur""",
                        (msg["id"], r["reaction"], r["compte_id"], r.get("nom"), pid, em, r.get("le"), now))
            sortie["ajoutees"] += 1
            if em != "titulaire":
                continue
            sortie["du_titulaire"] += 1
            discussion = depot.tous(con, "SELECT id, recu_le, emetteur, de_titulaire, statut, auteur_personne_id FROM message "
                                         "WHERE canal_id=? ORDER BY recu_le DESC, id DESC LIMIT 200", (msg["canal_id"],))
            for i in reactions_mod.messages_pris_en_compte(discussion, msg["id"]):
                depot.ajouter_etat(con, "message_statut", "message_id", i, "clos", par="code", le=now,
                                   raison="pris en compte : réaction %s du titulaire sur le message #%d" % (r["reaction"], msg["id"]))
                sortie["clos"].append(i)
        for i in retraits:
            con.execute("UPDATE message_reaction SET retiree_le=? WHERE id=?", (now, i))
            sortie["retirees"] += 1
    for bloc in resultat.get("reactions") or []:
        con.execute("INSERT INTO curseur (systeme, cle, valeur, maj_le) VALUES ('reactions', ?, ?, ?) "
                    "ON CONFLICT(systeme, cle) DO UPDATE SET valeur=excluded.valeur, maj_le=excluded.maj_le",
                    (bloc["canal_ref"], now, now))
    return sortie


# ======================================================================
# Curseurs, passes, état de santé
# ======================================================================

def lire_curseurs(con, systeme, compte_id=0):
    cid = int(compte_id or 0)
    r = depot.un(con, "SELECT valeur FROM curseur WHERE systeme=? AND compte_id=? AND cle='etat'", (systeme, cid))
    if r is None and cid != 0:
        r = depot.un(con, "SELECT valeur FROM curseur WHERE systeme=? AND compte_id=0 AND cle='etat'", (systeme,))
    if r and r["valeur"]:
        try:
            return json.loads(r["valeur"])
        except ValueError:
            return {}
    return {}


def ecrire_curseurs(con, systeme, curseurs, now, compte_id=0):
    cid = int(compte_id or 0)
    con.execute("INSERT INTO curseur (systeme, compte_id, cle, valeur, maj_le) VALUES (?, ?, 'etat', ?, ?) "
                "ON CONFLICT(systeme, compte_id, cle) DO UPDATE SET valeur=excluded.valeur, maj_le=excluded.maj_le",
                (systeme, cid, json.dumps(curseurs, ensure_ascii=False), now))


def message_entrant_actif(con):
    """Le réveil `message_entrant` est-il actif ? Phase d'adoption ET réglage `reveil_message_entrant` à 1 (lot N12)."""
    return (depot.reglage(con, "phase", "adoption") == "adoption"
            and depot.reglage(con, "reveil_message_entrant", "1") == "1")


def _nouveau_lot(con, systeme, now, passe_id, compte_id=None, espace_id=None):
    return {"systeme": systeme, "compte_id": compte_id, "espace_id": espace_id,
            "now": now, "passe_id": passe_id, "auteurs": {}, "creees": set(), "groupes": {},
            "canaux": {}, "rattachement": {}, "sans_rattachement": {}, "touches": set(),
            "regles_urgence": depot.tous(con, "SELECT * FROM regle_urgence WHERE valide_au IS NULL"),
            "matrice": depot.tous(con, "SELECT * FROM v_matrice")}


def _domaine_interne(connecteur):
    """Domaine de l'adresse du titulaire (`connecteur.moi()["mail"]`), None si on ne peut pas le savoir. Un connecteur
    peut dire le sien (`domaine_interne()` : aucun pour une boîte grand public)."""
    try:
        propre = getattr(connecteur, "domaine_interne", None)
        if callable(propre):
            return propre()
        return domaine_de((connecteur.moi() or {}).get("mail"))
    except Exception:
        return None


def adresses_titulaire(connecteur):
    """Adresses du compte du titulaire (`connecteur.moi()["adresses"]`), en minuscules ; vide si inconnues."""
    try:
        return {a.lower() for a in (connecteur.moi() or {}).get("adresses") or []}
    except Exception:
        return set()


def nom_titulaire(connecteur):
    """Nom affiché du compte (`connecteur.moi()["nom"]`), sans espaces superflus ; None si inconnu."""
    try:
        nom = ((connecteur.moi() or {}).get("nom") or "").strip()
    except Exception:
        return None
    return nom or None


def _filtre_famille(famille):
    return "COALESCE(detail,'')='ombre'" if famille == "ombre" else "COALESCE(detail,'')<>'ombre'"


def _jour(iso):
    return temps.jour_local(iso)


def _etat_sante(con, connecteur, now, famille, statuts_passes, genre="complete"):
    f = _filtre_famille(famille)
    droits = None
    try:
        droits = connecteur.droits() if hasattr(connecteur, "droits") else None
    except Exception:
        droits = None
    dernier_signe = depot.un(con, "SELECT notify_ok FROM reveil WHERE %s AND notify_ok IS NOT NULL ORDER BY id DESC LIMIT 1" % f)
    alerte = depot.un(con, "SELECT le FROM reveil WHERE motif='sante' AND %s ORDER BY id DESC LIMIT 1" % f)
    return {"collecte_echecs_consecutifs": echecs_sante(genre, statuts_passes),
            "jeton_valide": (droits.get("valide") if isinstance(droits, dict) else True) is not False,
            "signe_refuse": bool(dernier_signe and dernier_signe["notify_ok"] == 0),
            "derniere_alerte_sante": alerte["le"] if alerte else None,
            "chats_illisibles": chats_illisibles_persistants(statuts_passes)}


def _en_attente(con, now, famille, point, phase):
    f = _filtre_famille(famille)
    non_urgents = depot.un(con, """
        SELECT COUNT(*) AS n FROM message m LEFT JOIN personne p ON p.id=m.auteur_personne_id
        WHERE m.statut IN ('nouveau','a_lire') AND m.de_titulaire=0
          AND (m.urgence='point' OR p.nature IS NULL OR p.nature<>'machine')
          AND NOT EXISTS (SELECT 1 FROM reveil_message rm JOIN reveil r ON r.id=rm.reveil_id
                          WHERE rm.message_id=m.id AND r.motif<>'point')""")["n"]
    messages = depot.tous(con, """
        SELECT m.id, m.statut, m.echeance_relance, COALESCE(d.ne_jamais_relancer,0) AS ne_jamais_relancer
        FROM message m LEFT JOIN dossier d ON d.id=m.dossier_id
        WHERE m.echeance_relance IS NOT NULL AND m.statut NOT IN ('clos','ignore','envoye')""")
    relances = len(regles.relances_dues(messages, now))
    proposes = depot.un(con, "SELECT COUNT(*) AS n FROM mandat WHERE etat='propose'")["n"]
    cr = regles.phase_compte_rendu(phase, None)
    p = temps.vers_local(now)
    comptes = 0
    if cr["quotidien"] or (cr["hebdo"] and p.weekday() == 4 and point == "17h"):
        comptes = len(depot.envois_auto_non_rapportes(con))
    return {"non_urgents": non_urgents, "relances_dues": relances, "mandats_proposes": proposes,
            "comptes_rendus": comptes}


def _points_emis(con, now, famille):
    return [r["apres"] for r in depot.tous(
        con, "SELECT apres, le FROM historique WHERE table_nom='reveil' AND champ='point' AND avant=?", (famille,))
        if _jour(r["le"]) == _jour(now)]


def _reveil_ouvert(con, now, famille):
    limite = temps.vers_utc_iso(temps.analyser(now).replace(microsecond=0) - _minutes(OUVERT_MAX_MIN))
    r = depot.un(con, "SELECT * FROM reveil WHERE pris_en_compte_le IS NULL AND %s AND le>=? ORDER BY id DESC LIMIT 1"
                 % _filtre_famille(famille), (limite,))
    if r:
        r["motifs"] = [r["motif"]]
    return r


def _reveil_titulaire_ouvert(con, now, famille):
    """Réveil de motif `titulaire` encore ouvert (non pris en compte, moins d'une heure), ou None."""
    limite = temps.vers_utc_iso(temps.analyser(now).replace(microsecond=0) - _minutes(OUVERT_MAX_MIN))
    r = depot.un(con, "SELECT * FROM reveil WHERE motif='titulaire' AND pris_en_compte_le IS NULL AND %s AND le>=? "
                      "ORDER BY id DESC LIMIT 1" % _filtre_famille(famille), (limite,))
    if r:
        r["motifs"] = [r["motif"]]
    return r


def _minutes(n):
    return timedelta(minutes=n)


def _historique_signe(con, rid):
    """(dernier signe iso | None, échecs consécutifs en tête)."""
    rows = depot.tous(con, "SELECT le, apres FROM historique WHERE table_nom='reveil' AND ligne_id=? AND champ='signe' "
                           "ORDER BY id DESC", (rid,))
    if not rows:
        return None, 0
    n = 0
    for r in rows:
        if r["apres"] == "0":
            n += 1
        else:
            break
    return rows[0]["le"], n


def _messages_reportes(con):
    """Messages d'une passe précédente dont le réveil attend le calme de leur discussion (lot N18) : les infos de collecte
    figées en JSON à leur report, plus `reporte_le`. Seuls les messages encore actifs (jamais traités entre-temps)."""
    sortie = []
    for r in depot.tous(con, "SELECT id, reveil_reporte_le, reveil_reporte_info FROM message "
                             "WHERE reveil_reporte_info IS NOT NULL AND statut IN ('nouveau','a_lire','a_repondre') "
                             "ORDER BY recu_le, id"):
        info = json.loads(r["reveil_reporte_info"])
        info.update({"id": r["id"], "reporte_le": r["reveil_reporte_le"]})
        sortie.append(info)
    return sortie


def _rafales(con, infos):
    """{canal_id: [{"id","recu_le"}]} : la rafale (messages d'autrui actifs depuis la dernière réponse du titulaire ou de
    l'agent) des discussions qui ont un candidat de réveil. Le chat de notes n'en a pas (réveil immédiat)."""
    sortie = {}
    for cid in {i["canal_id"] for i in infos if not i.get("notes_titulaire")}:
        lignes = depot.tous(con, "SELECT id, recu_le, emetteur, de_titulaire, statut, auteur_personne_id FROM message "
                                 "WHERE canal_id=? ORDER BY recu_le DESC, id DESC LIMIT 200", (cid,))
        ids = regles.rafale(lignes)
        par_id = {l["id"]: l for l in lignes}
        sortie[cid] = [{"id": i, "recu_le": par_id[i]["recu_le"]} for i in ids]
    return sortie


def _noter_reportes(con, reportes):
    """Écrit le report des messages reportés cette passe (leur premier report seulement : jamais renouvelé). Rend un
    résumé sans texte : [{"canal_id","messages","reporte_le","dernier_recu_le"}]."""
    for r in reportes:
        for m in r["messages"]:
            if m.get("reporte_le"):
                continue
            info = {k: m.get(k) for k in ("canal_id", "canal_type", "urgence", "recu_le", "de_titulaire", "nature",
                                          "message_entrant", "couvert_par_mandat_auto", "sujets_a_qualifier",
                                          "sujet_a_cadrer")}
            con.execute("UPDATE message SET reveil_reporte_le=?, reveil_reporte_info=? WHERE id=?",
                        (r["reporte_le"], json.dumps(info), m["id"]))
    return [{"canal_id": r["canal_id"], "messages": len(r["message_ids"]), "reporte_le": r["reporte_le"],
             "dernier_recu_le": r["dernier_recu_le"]} for r in reportes]


def _liberer_reportes(con, message_ids):
    """Les messages liés à un réveil n'attendent plus (le report reste tracé dans `reveil_reporte_le`)."""
    for i in set(message_ids):
        con.execute("UPDATE message SET reveil_reporte_info=NULL WHERE id=? AND reveil_reporte_info IS NOT NULL", (i,))


# ======================================================================
# Réveils
# ======================================================================

def _emettre_plan(con, plan, ouvert, now, famille, point, signer, titulaire_ouvert=None):
    """Crée ou fusionne les réveils du plan. Rend (lignes de rapport, [(reveil_id, motif) à signer]).

    Le motif `titulaire` ne fusionne que dans un réveil `titulaire` ouvert (`titulaire_ouvert`), jamais dans un réveil d'un autre
    motif : sans réveil `titulaire` ouvert, il en crée un nouveau (même si un autre réveil est ouvert). Les autres motifs
    fusionnent dans le réveil ouvert (`ouvert`), sinon dans le premier réveil créé par ce plan."""
    rapport, a_signer = [], []
    plan = sorted(plan, key=lambda i: PRIORITE_MOTIFS.index(i["motif"]))
    cible = ouvert["id"] if ouvert else None
    nouveau, motif_row = None, None         # premier réveil créé par ce plan (pour les motifs autres que titulaire)
    creations = []                          # (reveil_id, motif) créés par ce plan
    fusion_titulaire = None
    for item in plan:
        if item["motif"] == "titulaire":
            if titulaire_ouvert:
                rid, fusionne, fusion_titulaire = titulaire_ouvert["id"], True, titulaire_ouvert["id"]
            else:
                rid = depot.inserer(con, "reveil", {"le": now, "agent": "assistant", "motif": "titulaire",
                                                    "detail": "ombre" if famille == "ombre" else item["detail"]})
                creations.append((rid, "titulaire"))
                fusionne = False
                if cible is None:
                    nouveau, cible, motif_row = rid, rid, "titulaire"
        elif cible is None:
            rid = depot.inserer(con, "reveil", {"le": now, "agent": "assistant", "motif": item["motif"],
                                                "detail": "ombre" if famille == "ombre" else item["detail"]})
            nouveau = cible = rid
            motif_row = item["motif"]
            creations.append((rid, item["motif"]))
            fusionne = False
        else:
            rid = cible
            fusionne = nouveau is None
            if nouveau is not None and famille != "ombre":
                lignes = depot.un(con, "SELECT detail FROM reveil WHERE id=?", (rid,))
                depot.modifier(con, "reveil", rid, {"detail": "%s ; %s" % (lignes["detail"], item["detail"])}, par="code")
        for mid in item["message_ids"]:
            con.execute("INSERT OR IGNORE INTO reveil_message (reveil_id, message_id) VALUES (?,?)", (rid, mid))
        if item["motif"] == "point":
            depot.inserer(con, "historique", {"table_nom": "reveil", "ligne_id": rid, "champ": "point", "avant": famille,
                                              "apres": point, "par": "code", "le": now})
        rapport.append({"reveil_id": rid, "motif": item["motif"], "detail": item["detail"],
                        "messages": len(item["message_ids"]), "fusionne_dans_ouvert": fusionne})
    if not signer:
        for r in rapport:
            r["signe"] = "non (ombre)" if famille == "ombre" else "non (à sec)"
        return rapport, []
    statuts = {}
    for rid, motif in creations:
        a_signer.append((rid, motif))
        statuts[rid] = "oui"
    vus = {rid for rid, _ in creations}
    if fusion_titulaire is not None:        # re-signe d'un réveil `titulaire` ouvert : au bout de 2 min seulement
        dernier, echecs = _historique_signe(con, fusion_titulaire)
        if doit_signer(dernier, now, echecs, delai_resigne_min("titulaire")):
            a_signer.append((fusion_titulaire, "titulaire"))
            statuts[fusion_titulaire] = "oui (re-signe)"
        else:
            statuts[fusion_titulaire] = "non (déjà signé il y a moins de %d min)" % FUSION_RESIGNE_TITULAIRE_MIN
        vus.add(fusion_titulaire)
    autres = [i for i in plan if i["motif"] != "titulaire"]
    if ouvert and autres and ouvert["id"] not in vus:
        dernier, echecs = _historique_signe(con, ouvert["id"])
        delai = delai_resigne_min(ouvert["motif"])
        if doit_signer(dernier, now, echecs, delai):
            a_signer.append((ouvert["id"], motif_principal([i["motif"] for i in autres])))
            statuts[ouvert["id"]] = "oui (re-signe)"
        else:
            statuts[ouvert["id"]] = "non (déjà signé il y a moins de %d min)" % delai
        vus.add(ouvert["id"])
    for r in rapport:
        r["signe"] = statuts.get(r["reveil_id"], "-")
    if ouvert and not autres and ouvert["id"] not in vus and ouvert.get("notify_ok") in (None, 0):
        dernier, echecs = _historique_signe(con, ouvert["id"])
        if doit_signer(dernier, now, echecs, delai_resigne_min(ouvert["motif"])):
            a_signer.append((ouvert["id"], ouvert["motif"]))
            rapport.append({"reveil_id": ouvert["id"], "motif": ouvert["motif"], "detail": "nouvelle tentative de signe",
                            "messages": 0, "fusionne_dans_ouvert": True, "signe": "oui (nouvelle tentative)"})
    return rapport, a_signer


def _signer(con, ctx, notifieur, a_signer, horloge):
    """Après validation de la transaction : un signe par réveil, résultat noté. Jamais de relance immédiate."""
    resultats = []
    for rid, motif in a_signer:
        try:
            ok, sortie = notifieur.signe(ctx.conf, regles.ligne_signe(rid, motif))
        except Exception as e:      # un échec de signe est un état, pas une exception
            ok, sortie = False, "%s: %s" % (type(e).__name__, e)
        now = horloge()
        with depot.transaction(con):
            depot.modifier(con, "reveil", rid, {"notify_ok": 1 if ok else 0, "notify_detail": (sortie or "")[:300]},
                           par="code")
            depot.inserer(con, "historique", {"table_nom": "reveil", "ligne_id": rid, "champ": "signe", "avant": None,
                                              "apres": "1" if ok else "0", "par": "code", "le": now})
        resultats.append({"reveil_id": rid, "ok": bool(ok)})
    return resultats


# ======================================================================
# Chats chauds (mode conversation)
# ======================================================================

def mettre_a_jour_chauds(con, lot, canal_ids, now):
    """Pose ou lève `canal.chaud_jusqu_a` des chats touchés. Rend le nombre de chats chauds."""
    for cid in canal_ids:
        c = depot.un(con, "SELECT id, type, chaud_jusqu_a FROM canal WHERE id=?", (cid,))
        if not c or c["type"] not in TYPES_CHAT:
            continue
        derniers = depot.tous(con, "SELECT recu_le, de_titulaire, auteur_personne_id FROM message WHERE canal_id=? "
                                   "ORDER BY recu_le DESC LIMIT 20", (cid,))
        autrui = next((m["auteur_personne_id"] for m in derniers if not m["de_titulaire"]), None)
        couvert = couvert_par_mandat_auto(con, lot, cid, c["type"], autrui)
        res = regles.mode_conversation({"type": c["type"], "couvert_par_mandat_auto": couvert}, derniers, now)
        nouveau = res["jusqu_a"] if res["chaud"] else None
        if nouveau != c["chaud_jusqu_a"]:
            con.execute("UPDATE canal SET chaud_jusqu_a=? WHERE id=?", (nouveau, cid))
    return depot.un(con, "SELECT COUNT(*) AS n FROM canal WHERE chaud_jusqu_a>?", (now,))["n"]


def canaux_notes(con, conf, systeme=None):
    """Références des chats de notes à relire en permanence : configurés, déjà connus en base (type `notes`) et dont
    la section a été amorcée (sinon la relecture prendrait des messages anciens pour du neuf)."""
    systeme = systeme or registre.systeme()
    refs = refs_notes_configurees(conf.get("collecte", "chats_notes"))
    if not refs or "notes" not in lire_curseurs(con, systeme):
        return []
    connus = {r["ref_externe"] for r in depot.tous(
        con, "SELECT ref_externe FROM canal WHERE systeme=? AND type='notes'", (systeme,))}
    return [r for r in refs if r in connus]


def canaux_chauds(con, now):
    return depot.tous(con, "SELECT * FROM canal WHERE chaud_jusqu_a IS NOT NULL AND chaud_jusqu_a>?", (now,))


def canaux_reactifs(con, now):
    """Lignes de `canal` en mode réactif, fenêtre ouverte. La collecte ne lit que cette colonne : `canal reactif`
    (CLI) est le seul à la poser, à la prolonger ou à la retirer."""
    return depot.tous(con, "SELECT id, systeme, type, titre, ref_externe, reactif_jusqu_a FROM canal "
                           "WHERE reactif_jusqu_a IS NOT NULL AND reactif_jusqu_a>?", (now,))


def chats_a_relire(con, maintenant):
    """Références des chats relus comme des chats chauds, sans doublon : chauds (mode conversation) et en mode réactif
. La passe les relit même si leur aperçu n'a pas bougé ; la boucle de conversation les relit à chaque tour."""
    canaux = canaux_chauds(con, maintenant) + canaux_reactifs(con, maintenant)
    return list(dict.fromkeys(chats_chauds(canaux, maintenant) + chats_reactifs(canaux, maintenant)))


# ======================================================================
# Une passe
# ======================================================================

def _transaction_lot(con, ctx, connecteur, resultat, erreur, mode, a_sec, passe_id, now, famille, avertissements,
                     amorcage, sections_amorce, plan_actif=True, debut=None, genre="complete",
                     compte_id=None, espace_id=None):
    """Toute l'écriture d'un lot, en UNE transaction. Rend un rapport partiel + les signes à faire.
    `genre` : voir `genre_passe` ; il borne les sections de curseurs écrites et l'étiquette de la passe."""
    systeme = getattr(connecteur, "NOM", None) or registre.systeme()
    etiquette = etiquette_passe(systeme, genre)
    con.execute("BEGIN IMMEDIATE")
    try:
        if passe_id is None:
            passe_id = depot.inserer(con, "passe", {"debut": debut or now, "connecteur": etiquette,
                                                    "compte_id": compte_id,
                                                    "mode": "a_sec" if a_sec else mode})
        depot.expirer_mandats_echus(con, now)   # l'expiration par le temps s'écrit ici (et à l'envoi), jamais à la lecture
        lot = _nouveau_lot(con, systeme, now, passe_id, compte_id=compte_id, espace_id=espace_id)
        lot["domaine_interne"] = _domaine_interne(connecteur) if resultat is not None else None
        lot["adresses_titulaire"] = adresses_titulaire(connecteur) if resultat is not None else set()
        if lot["adresses_titulaire"]:
            existantes = {a for a in (depot.reglage(con, "adresses_titulaire", "") or "").split(",") if a}
            union = sorted(existantes | lot["adresses_titulaire"])
            if ",".join(union) != depot.reglage(con, "adresses_titulaire"):
                # lot N10 : l'agenda reconnaît le titulaire parmi les participants (union multi-comptes)
                depot.poser_reglage(con, "adresses_titulaire", ",".join(union), par="code")
        nom = nom_titulaire(connecteur) if resultat is not None else None
        if nom and depot.reglage(con, "titulaire_nom") != nom:
            # le nom du titulaire vient de son compte, jamais d'une constante (accueil)
            depot.poser_reglage(con, "titulaire_nom", nom, par="code")
        lot["message_entrant_actif"] = message_entrant_actif(con)
        infos, compte = [], {"inseres": 0, "deja_connus": 0, "deplaces": 0, "amorces": 0, "de_titulaire": 0,
                             "evenements": {"nouveau": 0, "modifie": 0, "inchange": 0}}
        if resultat is not None:
            infos, compte = ecrire_resultat(con, lot, resultat, now, sections_amorce)
            if resultat.get("curseurs") is not None:
                en_erreur = lot.get("en_erreur") or {"chats": (), "mails": (), "evenements": ()}
                actuels = lire_curseurs(con, systeme, compte_id=compte_id or 0)
                ecrire_curseurs(con, systeme, curseurs_apres_erreurs(
                    actuels, fusion_curseurs(actuels, resultat["curseurs"], SECTIONS_CURSEURS[genre]),
                    en_erreur["chats"], en_erreur["mails"], en_erreur["evenements"]), now, compte_id=compte_id or 0)
            avertissements = list(avertissements or []) + lot.get("erreurs", [])
        corriger_emetteurs_envoyes(con)     # course : id d'envoi écrit après la collecte du message
        nouveaux_reels = len(infos)
        texte_erreur = None
        if erreur:
            texte_erreur = "ECHEC : " + erreur[:400]
        elif avertissements:
            texte_erreur = texte_avertissements(avertissements)
        con.execute("UPDATE passe SET fin=?, nouveaux=nouveaux+?, "
                    "erreurs=CASE WHEN ? IS NULL THEN erreurs WHEN erreurs IS NULL THEN ? ELSE erreurs || ' // ' || ? END "
                    "WHERE id=?", (now, nouveaux_reels, texte_erreur, texte_erreur, texte_erreur, passe_id))
        chauds = mettre_a_jour_chauds(con, lot, lot["touches"], now)
        reveils, a_signer, reportes = [], [], []
        if plan_actif and not amorcage:
            creneau = temps.en_creneau(temps.analyser(now), ctx.conf.getint("collecte", "heure_debut"),
                                       ctx.conf.getint("collecte", "heure_fin"))
            point = temps.point_du_jour(temps.analyser(now))
            statuts = [r["erreurs"] for r in depot.tous(
                con, "SELECT erreurs FROM passe WHERE (mode<>'a_sec' OR id=?) AND connecteur=? ORDER BY id DESC LIMIT 10",
                (passe_id, etiquette))]
            etat = {"maintenant": now,
                    "messages_nouveaux": [i for i in infos if not i["de_titulaire"] or i.get("notes_titulaire")],
                    "calme_min": regles.CALME_MIN, "report_max_min": regles.REPORT_MAX_MIN,
                    "messages_reportes": _messages_reportes(con),
                    "reveil_ouvert": _reveil_ouvert(con, now, famille),
                    "reveil_titulaire_ouvert": _reveil_titulaire_ouvert(con, now, famille), "point_du_jour": point,
                    "points_emis": _points_emis(con, now, famille), "hors_creneau": not creneau,
                    "sante": _etat_sante(con, connecteur, now, famille, statuts, genre) if creneau else {}}
            if creneau and point and point not in etat["points_emis"]:
                etat["en_attente_pour_point"] = _en_attente(con, now, famille, point,
                                                            depot.reglage(con, "phase", "adoption"))
            etat["rafales"] = _rafales(con, etat["messages_nouveaux"] + etat["messages_reportes"])
            etat["reactifs"] = {c["id"]: c["reactif_jusqu_a"] for c in canaux_reactifs(con, now)}   # 
            plan_complet = regles.planifier(etat)
            plan = plan_complet["reveils"]
            reportes = _noter_reportes(con, plan_complet["reportes"])
            reveils, a_signer = _emettre_plan(con, plan, etat["reveil_ouvert"], now, famille, point,
                                              signer=(famille == "reel" and not a_sec),
                                              titulaire_ouvert=etat["reveil_titulaire_ouvert"])
            _liberer_reportes(con, [i for item in plan for i in item["message_ids"]])
        con.execute("ROLLBACK" if a_sec else "COMMIT")
    except Exception:
        con.execute("ROLLBACK")
        raise
    return {"passe_id": passe_id, "messages": compte, "nouveaux_a_traiter": nouveaux_reels,
            "personnes_creees": len(lot["creees"]), "canaux": len(lot["canaux"]), "chats_chauds": chauds,
            "reveils": reveils, "reportes": reportes}, a_signer


def une_passe(con, ctx, connecteur, notifieur, mode, a_sec, options=None, amorcage=False, horloge=None,
              compte_id=None, espace_id=None):
    """Une passe complète (voir le docstring du module). Rend un rapport de comptes (aucun texte de message).

    mode : 'ombre'|'reel' ; a_sec : rien n'est écrit ni signé ; amorcage : curseurs ignorés, tout est clos, aucun réveil.
    """
    horloge = horloge or ctx.maintenant
    debut = horloge()
    systeme = getattr(connecteur, "NOM", None) or registre.systeme()
    famille = "ombre" if mode == "ombre" else "reel"
    conf = ctx.conf
    opts = {"top_mails": conf.getint("collecte", "top_mails"), "jours_agenda": conf.getint("collecte", "jours_agenda"),
            "chats_chauds": chats_a_relire(con, debut), "complet_chats": False,
            "chats_notes": refs_notes_configurees(conf.get("collecte", "chats_notes")), "seulement_notes": False,
            "agendas_gmail": conf.get("gmail", "agendas", fallback="*")}
    opts.update(options or {})
    if opts.get("seulement_teams") and not amorcage and "reactions_a_relire" not in opts:
        opts["reactions_a_relire"] = chats_pour_reactions(con, conf, debut, systeme)     # , borné
    genre = "complete" if amorcage else genre_passe(opts)
    curseurs = {} if amorcage else lire_curseurs(con, systeme, compte_id=compte_id or 0)
    resultat, erreur = None, None
    try:
        resultat = connecteur.collecter(curseurs, opts)
    except Exception as e:
        erreur = "%s: %s" % (type(e).__name__, str(e)[:300])
    avertissements = list((resultat or {}).get("avertissements") or [])
    sections = {"mails", "chats", "agenda"}
    if resultat is not None and not amorcage and "sections_initiales" in resultat:
        sections = set(resultat["sections_initiales"])
    elif resultat is not None and not amorcage and not resultat.get("premiere_passe"):
        sections = set()
    if amorcage:
        sections = {"mails", "chats", "agenda", "notes"}
    try:
        rapport, a_signer = _transaction_lot(con, ctx, connecteur, resultat, erreur, mode, a_sec, None, horloge(),
                                             famille, avertissements, amorcage, sections, debut=debut, genre=genre,
                                             compte_id=compte_id, espace_id=espace_id)
    except Exception as e:      # l'écriture a échoué : rien n'est gardé, mais l'échec est tracé (santé)
        erreur = "écriture %s: %s" % (type(e).__name__, str(e)[:300])
        rapport, a_signer = _transaction_lot(con, ctx, connecteur, None, erreur, mode, a_sec, None, horloge(),
                                             famille, [], amorcage, set(), debut=debut, genre=genre,
                                             compte_id=compte_id, espace_id=espace_id)
    rapport.update({"mode": "a_sec" if a_sec else mode, "amorcage": amorcage, "erreur": erreur,
                    "avertissements": len(avertissements),
                    "sections_initiales": sorted(sections) if resultat is not None else [],
                    "signes": _signer(con, ctx, notifieur, a_signer, horloge) if a_signer else []})
    ctx_av = getattr(ctx, "avertir", None)
    if ctx_av:
        for a in avertissements:
            ctx_av(a)
    return rapport


# ======================================================================
# Exécution complète : passe + boucle de conversation
# ======================================================================

def _lot_conversation(con, ctx, connecteur, notifieur, mode, a_sec, passe_id, horloge, refs, notes_refs=()):
    """Un tour de la boucle : relit les chats chauds, traite le neuf comme une passe, même chemin de réveil."""
    systeme = getattr(connecteur, "NOM", None) or registre.systeme()
    messages, erreurs = [], 0
    for ref in refs:
        c = depot.un(con, "SELECT id FROM canal WHERE systeme=? AND ref_externe=?", (systeme, ref))
        apres = depot.un(con, "SELECT MAX(recu_le) AS r FROM message WHERE canal_id=?", (c["id"],))["r"] if c else None
        if c and ref in notes_refs:
            apres = apres_pour_lecture(apres, (lire_curseurs(con, systeme).get("notes") or {}).get(ref))
        try:
            messages += connecteur.lire_chat(ref, apres)
        except Exception:
            erreurs += 1
    inconnus = [m for m in messages if not depot.un(con, "SELECT id FROM message WHERE ref_message=?",
                                                    (m["ref_message"],))]
    now = horloge()
    famille = "ombre" if mode == "ombre" else "reel"
    rapport, a_signer = _transaction_lot(con, ctx, connecteur, {"canaux": [], "messages": inconnus, "evenements": []},
                                         None, mode, a_sec, passe_id, now, famille, [], False, set())
    rapport["signes"] = _signer(con, ctx, notifieur, a_signer, horloge) if a_signer else []
    rapport["erreurs_lecture"] = erreurs
    return rapport


def executer(con, ctx, connecteur, notifieur, mode, a_sec=False, conversation=True, options=None, amorcage=False,
             horloge=None, dormir=None, limite_s=DUREE_BOUCLE_MAX_S, compte_id=None, espace_id=None, indexer=True):
    """`une_passe`, puis (hors à sec / amorçage) la boucle de conversation : relecture des seuls chats chauds
    toutes les `conversation_secondes`, jusqu'à ce qu'aucun ne le soit, que le créneau finisse ou que `limite_s`
    s'écoule depuis le début de l'exécution. Le chat de notes du titulaire est toujours relu (donc, dans le créneau, la
    boucle va jusqu'à `limite_s` à chaque exécution) ; hors créneau, pas de boucle."""
    horloge = horloge or ctx.maintenant
    dormir = dormir or time.sleep
    debut = horloge()
    rapport = une_passe(con, ctx, connecteur, notifieur, mode, a_sec, options, amorcage, horloge,
                        compte_id=compte_id, espace_id=espace_id)
    rapport["tours_conversation"] = 0
    genre = genre_passe(options)
    # la passe Teams (une par minute) n'indexe pas ; l'indexation se fait à la passe mails + agenda (5 min)
    if indexer and not (a_sec or amorcage) and genre != "teams":       # lot N15 : indexation bornée, jamais bloquante (voir services_recherche)
        from . import services_recherche
        restant = limite_s - (temps.analyser(horloge()) - temps.analyser(debut)).total_seconds()
        notes = bool((options or {}).get("seulement_notes"))
        rapport["indexation"] = services_recherche.indexer_fin_de_passe(con, ctx, not notes, notes, restant)
    if a_sec or amorcage or not conversation or rapport.get("erreur"):
        return rapport
    pause = ctx.conf.getint("collecte", "conversation_secondes")
    systeme = getattr(connecteur, "NOM", None) or registre.systeme()
    h0, h1 = ctx.conf.getint("collecte", "heure_debut"), ctx.conf.getint("collecte", "heure_fin")
    echecs = 0
    while True:
        now = horloge()
        notes_refs = canaux_notes(con, ctx.conf, systeme)
        refs = refs_boucle(chats_a_relire(con, now), notes_refs)
        ecoule = (temps.analyser(now) - temps.analyser(debut)).total_seconds()
        if not continuer_boucle(ecoule, refs, pause, limite_s, temps.en_creneau(temps.analyser(now), h0, h1)):
            break
        dormir(pause)
        stats = getattr(connecteur, "statistiques", None)
        if stats and stats().get("http_429"):       # Microsoft limite — on n'insiste pas, la passe recule
            rapport["avertissements"] += 1
            break
        tour = _lot_conversation(con, ctx, connecteur, notifieur, mode, a_sec, rapport["passe_id"], horloge, refs,
                                 notes_refs)
        rapport["tours_conversation"] += 1
        rapport["messages"]["inseres"] += tour["messages"]["inseres"]
        rapport["reveils"] += tour["reveils"]
        rapport["reportes"] = tour["reportes"]
        rapport["signes"] += tour["signes"]
        rapport["chats_chauds"] = tour["chats_chauds"]
        echecs = echecs + 1 if tour["erreurs_lecture"] and tour["erreurs_lecture"] >= len(refs) else 0
        if echecs >= 3:
            rapport["avertissements"] += 1
            break
    return rapport
