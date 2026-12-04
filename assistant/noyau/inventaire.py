"""Inventaire des interlocuteurs du titulaire (lot N9, pur : listes en entrée, dicts en sortie, ni base ni horloge).

Qui est le titulaire ? **Uniquement** ce que disent `message.emetteur` / `message.de_titulaire` (posés par le connecteur à partir de
l'id AAD de `/me` et des adresses du compte) et `personne.est_titulaire` : jamais un fragment de nom. Un homonyme (un parent
du même nom) est un interlocuteur comme un autre. Les messages d'un agent (`assistant`, `assistant_presume`) ne
comptent pas comme du titulaire, ni comme de leur correspondant.
"""
from . import emetteur as emetteur_mod
from . import membres as membres_mod

TYPE_VERS_FAMILLE = {"conversation_mail": "mail", "chat_1a1": "chat_1a1", "chat_groupe": "groupe", "canal_equipe": "groupe"}
STATUTS = ("jamais_presente", "sans_fiche", "style_non_valide", "sans_mandat", "a_qualifier")
TRIS = ("volume", "recent", "nom")


def famille(canal_type):
    """'mail' | 'chat_1a1' | 'groupe' | None (notes, agenda : hors inventaire)."""
    return TYPE_VERS_FAMILLE.get(canal_type)


def qui(message):
    """'titulaire' | 'agent' | 'autrui' (pur, par l'émetteur seulement)."""
    e = message.get("emetteur")
    if e in emetteur_mod.DE_AGENT:
        return "agent"
    return "titulaire" if emetteur_mod.est_de_titulaire(message) else "autrui"


def _entree():
    return {"recu": {"mail": 0, "chat_1a1": 0, "groupe": 0}, "envoye": {"mail": 0, "chat_1a1": 0}, "envoye_groupes": 0,
            "premier": None, "dernier": None, "canal_ids": {"mail": set(), "chat_1a1": set(), "groupe": set()},
            "sujet_ids": {}, "dossier_ids": {}}


def _toucher(e, recu_le):
    if recu_le:
        if e["premier"] is None or recu_le < e["premier"]:
            e["premier"] = recu_le
        if e["dernier"] is None or recu_le > e["dernier"]:
            e["dernier"] = recu_le


def _compter(d, cle):
    if cle is not None:
        d[cle] = d.get(cle, 0) + 1


def agreger(messages, destinataires_mail, membres_canal, titulaire_id, membres_libres=None, non_rattaches=None):
    """{personne_id: entrée} pour tous les interlocuteurs (jamais le titulaire).

    messages : [{id, canal_id, canal_type, auteur_personne_id, emetteur, de_titulaire, recu_le, sujet_id, dossier_id}]
    destinataires_mail : {message_id: [personne_id, …]} (to + cc, personnes connues)
    membres_canal : {canal_id: [personne_id, …]} (membres du chat, le titulaire compris : il est écarté ici)
    membres_libres : {canal_id: n} membres non rattachés et qui ne sont pas le titulaire (borne le repli ; défaut : 1)
    non_rattaches : dict rempli {canal_id: {"messages": n, "raison": code}} pour les 1-à-1 où le titulaire a écrit sans interlocuteur

    Chat 1-à-1 sans membre rattaché (hors le titulaire) : REPLI, l'interlocuteur est l'unique auteur `autrui` du canal
    (`membres.decider_repli`) ; sinon les messages du titulaire ne sont attribués à personne et le canal est noté dans
    `non_rattaches`.
    """
    sortie = {}
    auteurs_1a1 = {}
    for m in messages:
        if famille(m.get("canal_type")) == "chat_1a1" and qui(m) == "autrui":
            auteurs_1a1.setdefault(m["canal_id"], set()).add(m.get("auteur_personne_id"))
    membres_libres = membres_libres or {}
    repli = {}

    def cibles_1a1(canal_id):
        resolus = [x for x in dict.fromkeys(membres_canal.get(canal_id) or []) if x is not None and x != titulaire_id]
        if resolus:
            return resolus
        if canal_id not in repli:
            etat, v = membres_mod.decider_repli(auteurs_1a1.get(canal_id), titulaire_id, (), membres_libres.get(canal_id, 1))
            repli[canal_id] = (etat, v)
        etat, v = repli[canal_id]
        return [v] if etat == "ok" else []

    def e_de(pid):
        return sortie.setdefault(pid, _entree())

    for m in messages:
        fam = famille(m.get("canal_type"))
        if fam is None:
            continue
        auteur = qui(m)
        if auteur == "agent":
            continue
        if auteur == "autrui":
            pid = m.get("auteur_personne_id")
            if pid is None or pid == titulaire_id:
                continue
            e = e_de(pid)
            e["recu"][fam] += 1
            e["canal_ids"][fam].add(m["canal_id"])
            _toucher(e, m.get("recu_le"))
            _compter(e["sujet_ids"], m.get("sujet_id"))
            _compter(e["dossier_ids"], m.get("dossier_id"))
            continue
        # message du titulaire : à qui ?
        if fam == "mail":
            cibles = list(dict.fromkeys((destinataires_mail or {}).get(m["id"]) or []))
        elif fam == "chat_1a1":
            cibles = cibles_1a1(m["canal_id"])
            if not cibles and non_rattaches is not None:
                ligne = non_rattaches.setdefault(m["canal_id"], {"messages": 0, "raison": repli[m["canal_id"]][1]})
                ligne["messages"] += 1
        else:
            cibles = list(dict.fromkeys(membres_canal.get(m["canal_id"]) or []))
        for pid in cibles:
            if pid is None or pid == titulaire_id:
                continue
            e = e_de(pid)
            if fam == "groupe":
                e["envoye_groupes"] += 1
            else:
                e["envoye"][fam] += 1
            e["canal_ids"][fam].add(m["canal_id"])
            _toucher(e, m.get("recu_le"))
            _compter(e["sujet_ids"], m.get("sujet_id"))
            _compter(e["dossier_ids"], m.get("dossier_id"))
    return sortie


def volume(entree):
    """Échanges directs + groupes (reçus et envoyés)."""
    return sum(entree["recu"].values()) + sum(entree["envoye"].values()) + entree["envoye_groupes"]


def statuts(fiche, confiance, style_validation, a_mandat, presente):
    """Tags de statut d'un interlocuteur (pur)."""
    s = []
    if not presente:
        s.append("jamais_presente")
    if not fiche:
        s.append("sans_fiche")
    if style_validation != "valide":
        s.append("style_non_valide")
    if not a_mandat:
        s.append("sans_mandat")
    if confiance in (None, "a_qualifier"):
        s.append("a_qualifier")
    return s


def filtrer(lignes, statut=None, min_messages=0):
    return [l for l in lignes if l["volume"] >= (min_messages or 0) and (not statut or statut in l["statuts"])]


def trier(lignes, tri="volume"):
    if tri == "nom":
        return sorted(lignes, key=lambda l: (l["nom"] or "").lower())
    if tri == "recent":
        return sorted(lignes, key=lambda l: (l["dernier_iso"] or "", l["volume"]), reverse=True)
    return sorted(lignes, key=lambda l: (l["volume"], l["dernier_iso"] or ""), reverse=True)


def resume(lignes):
    """Comptes par statut (sur les lignes données)."""
    r = {"interlocuteurs": len(lignes)}
    for s in STATUTS:
        r[s] = sum(1 for l in lignes if s in l["statuts"])
    r["ont_ecrit_au_titulaire"] = sum(1 for l in lignes if l["recu_total"] > 0)
    r["titulaire_leur_a_ecrit"] = sum(1 for l in lignes if l["envoye_total"] > 0)
    return r
