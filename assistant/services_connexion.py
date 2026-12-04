"""Commande `connexion` : connecter l'application au compte du titulaire. Le parcours appartient au connecteur
actif : pour Microsoft 365, `connecteurs/m365/connexion.py` (device code).
"""
from . import connecteurs
from .connecteurs import registre


def cmd_connexion(con, args, ctx, **injections):
    conf = ctx.conf if ctx is not None else None
    prov, cpt_cfg = connecteurs.compte_de_objet(con, conf, args=args)
    conn = registre.charger(prov) if any(args.get(k) for k in ("compte", "connecteur", "espace", "categorie", "outil")) else None
    with connecteurs.avec_compte(cpt_cfg):
        return registre.capacite("connexion", conn)(bool(args.get("etat")), **injections)


COMMANDES = [
    {"nom": "connexion",
     "aide": "Connecte l'application au compte du titulaire chez le fournisseur du connecteur actif ou demandé ; "
             "jeton jamais affiché. --etat : droits du jeton.",
     "args": [("--etat", {"action": "store_true", "help": "lecture seule : validité, expiration et scopes du jeton disque"}),
              ("--espace", {"help": "espace cible (slug ou nom)"}),
              ("--categorie", {"choices": ("perso", "pro", "autre"), "help": "catégorie d'espace"}),
              ("--compte", {"help": "compte cible (slug ou identifiant)"}),
              ("--outil", {"help": "outil cible (ex. outlook, gmail)"}),
              ("--connecteur", {"help": "connecteur cible (ex. m365, gmail)"})],
     "fn": cmd_connexion},
]
