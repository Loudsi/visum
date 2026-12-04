"""Rattachement des membres d'un chat à leur personne (lot N11, pur : listes en entrée, décisions en sortie).

Jamais de comparaison de noms : un membre se rattache par son mail ou son compte_id (voir `collecte.rattacher_auteur`) ; à défaut,
dans un chat 1-à-1, par le REPLI ci-dessous, qui s'appuie sur l'identité déjà établie des auteurs des messages."""

RAISONS = {
    "aucun_auteur_autrui": "personne d'autre que le titulaire n'a écrit dans ce chat",
    "plusieurs_auteurs": "plusieurs personnes distinctes ont écrit dans ce chat 1-à-1",
    "aucun_membre_libre": "aucun membre non rattaché à qui attribuer l'auteur",
    "plusieurs_membres_libres": "plusieurs membres non rattachés : impossible de savoir lequel est l'auteur",
    "aucun_membre_enregistre": "seul le titulaire est membre enregistré de ce chat et personne d'autre n'y a écrit",
    "auteur_deja_membre": "l'auteur est déjà rattaché à un autre membre du chat",
}


def decider_repli(auteurs, titulaire_id, deja_rattaches=(), membres_libres=1):
    """('ok', personne_id) | ('refus', raison) : l'interlocuteur d'un chat 1-à-1 non résolu par identité est l'UNIQUE auteur
    `autrui` du canal (identifié par `message.auteur_personne_id`, jamais par le nom).

    auteurs : personne_id des messages `autrui` du canal (None et le titulaire ignorés)
    deja_rattaches : personnes déjà rattachées à un membre du chat (hors le titulaire)
    membres_libres : nombre de membres non rattachés qui ne sont pas le titulaire (le chat 1-à-1 en a au plus un)"""
    distincts = {a for a in (auteurs or ()) if a is not None and a != titulaire_id}
    if not distincts:
        return "refus", "aucun_auteur_autrui"
    if len(distincts) > 1:
        return "refus", "plusieurs_auteurs"
    if membres_libres > 1:
        return "refus", "plusieurs_membres_libres"
    pid = next(iter(distincts))
    if pid in set(deja_rattaches or ()):
        return "refus", "auteur_deja_membre"
    return "ok", pid
