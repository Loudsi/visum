"""Réactions posées sur les messages Teams : règles pures.

Cas vécu (20/10) : le titulaire a réagi « OK » au message d'une personne ; la collecte ne relisait pas les réactions, le
message est resté « sans suite » et l'assistant a proposé une réponse inutile une semaine plus tard (proposition 144).
Désormais la collecte relit les réactions, et une réaction du TITULAIRE (pas une réaction posée par l'application) sur un
message d'autrui encore actif le clôt « pris en compte », avec les messages précédents de la même rafale.

Budget (Teams chaque minute) : seuls quelques chats « actifs » (un message d'autrui encore à traiter, récent) sont
relus à chaque passe, chacun au plus toutes les N minutes ; les messages lus de toute façon par la collecte apportent aussi
leurs réactions, sans appel de plus.
"""
from . import regles, temps


def chats_a_relire(candidats, relus, maintenant, max_n, intervalle_min):
    """Refs des chats dont relire les réactions à cette passe (pur). `candidats` : [{ref, dernier}] (dernier message actif
    d'autrui, ISO UTC) ; `relus` : {ref: ISO de la dernière relecture}. Un chat relu il y a moins de `intervalle_min` minutes
    attend. Ordre : jamais relu d'abord, puis le plus anciennement relu ; à égalité, le message actif le plus récent. Au plus
    `max_n`."""
    if max_n <= 0:
        return []
    now = temps.analyser(maintenant)
    eligibles = []
    for c in candidats:
        r = relus.get(c["ref"])
        if r is not None and (now - temps.analyser(r)).total_seconds() < intervalle_min * 60:
            continue
        eligibles.append(c)
    eligibles.sort(key=lambda c: (relus.get(c["ref"]) is not None, relus.get(c["ref"]) or "",
                                  _neg(c.get("dernier") or "")))
    return [c["ref"] for c in eligibles[:max_n]]


def _neg(iso):
    """Clé de tri décroissante d'une date ISO (chaînes comparables)."""
    return tuple(-ord(ch) for ch in iso)


def differences(connues, lues):
    """(ajouts, ids à marquer retirés) entre les réactions en base encore présentes (`connues` : [{id, compte_id, reaction}]) et
    celles lues à Graph (`lues` : [{compte_id, reaction, …}] ; None = inconnu, rien n'est retiré ni ajouté)."""
    if lues is None:
        return [], []
    cle = lambda x: (x.get("compte_id") or "", x.get("reaction") or "")
    deja = {cle(c): c["id"] for c in connues}
    ajouts, vus = [], set()
    for r in lues:
        k = cle(r)
        if k in vus:
            continue
        vus.add(k)
        if k not in deja:
            ajouts.append(r)
    retraits = [i for k, i in deja.items() if k not in vus]
    return ajouts, retraits


def emetteur(reaction, posee_par_application):
    """Qui a réagi : `titulaire` (le compte du titulaire, à la main), `assistant` (le compte du titulaire, mais l'application a
    posé une réaction sur ce message : `reagir`), `autrui`."""
    if not reaction.get("de_titulaire"):
        return "autrui"
    return "assistant" if posee_par_application else "titulaire"


def messages_pris_en_compte(messages, message_id):
    """Messages à clore quand le titulaire réagit à `message_id` (pur) : ce message s'il est d'autrui et actif, plus les
    messages actifs de la même rafale du même auteur qui le précèdent (une réaction au dernier message d'une rafale vaut pour
    elle). Les messages arrivés après, ceux d'un autre auteur, ceux déjà proposés, clos ou envoyés ne bougent pas.
    `messages` : la discussion (id, recu_le, emetteur, de_titulaire, statut, auteur_personne_id)."""
    cible = next((m for m in messages if m["id"] == message_id), None)
    if cible is None or regles._est_reponse(cible) or cible.get("statut") not in regles.STATUTS_ACTIFS:
        return []
    ids = regles.rafale(messages, statuts=None, auteur_personne_id=cible.get("auteur_personne_id"))
    if message_id not in ids:
        return [message_id]
    statut = {m["id"]: m.get("statut") for m in messages}
    return [i for i in ids[:ids.index(message_id) + 1] if statut.get(i) in regles.STATUTS_ACTIFS]
