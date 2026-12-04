"""Reprise d'un envoi « incertain » (timeout ou 5xx après le POST : le message est peut-être parti).

La réservation d'envoi (ligne `envoi` sans id Graph ni code HTTP) bloque tout nouvel envoi de la même proposition
jusqu'à ce que l'agent ait VÉRIFIÉ dans le chat (lecture : `connecteur.lire_chat`) si le message est parti.
"""
from . import erreurs
from .noyau import depot, temps


def _incertains(con):
    return depot.tous(con, """SELECT e.id, e.type, e.operation, e.evenement_id, e.proposition_id, e.message_id, e.canal_id, e.le, e.mode, e.marque, e.taille,
        c.titre AS canal, c.ref_externe FROM envoi e LEFT JOIN canal c ON c.id=e.canal_id
        WHERE e.simule=0 AND e.ref_message IS NULL AND e.http IS NULL ORDER BY e.id""")


def envoi_incertains(con, args, ctx):
    lignes = _incertains(con)
    for x in lignes:
        x["le_paris"] = temps.heure_locale(x.pop("le"))
        x["ref_externe"] = (x["ref_externe"] or "")[:40]
    return {"incertains": lignes,
            "conduite": "relire le chat (lecture), l'agenda du titulaire (pour une écriture d'agenda) ou ses éléments envoyés "
                "et ses brouillons (pour un mail : le brouillon n'est PAS supprimé après un envoi incertain) ; si c'est parti : "
                "`envoi resoudre ID --issue envoye` ; sinon `--issue non_envoye`"}


def envoi_resoudre(con, args, ctx):
    e = depot.un(con, "SELECT * FROM envoi WHERE id=?", (args["id"],))
    if e is None or e["simule"] or e["ref_message"] is not None or e["http"] is not None:
        raise erreurs.ErreurUsage("l'envoi %s n'est pas une réservation incertaine" % args["id"])
    now = ctx.maintenant()
    with depot.transaction(con):
        if args["issue"] == "envoye":
            con.execute("UPDATE envoi SET ref_message=?, http=? WHERE id=?",
                        (args.get("ref_message") or "constate-a-la-main", 200, e["id"]))
            if e["proposition_id"] and e["type"] in ("message", "mail"):
                depot.modifier(con, "proposition", e["proposition_id"], {"etat": "envoyee", "action": "envoye"}, par=ctx.par)
            if e["message_id"] and e["type"] in ("message", "mail"):      # une réaction ne change pas le statut du message
                depot.ajouter_etat(con, "message_statut", "message_id", e["message_id"], "envoye", par=ctx.par,
                                   raison="envoi incertain constaté comme parti", le=now)
        else:
            # le pre-flight consommé par cette réservation (clé étrangère, index unique) est annulé : un nouvel envoi exige un
            # nouveau pre-flight (lot N10 : valable aussi pour une écriture d'agenda)
            con.execute("UPDATE preflight SET etat='annule', envoi_id=NULL WHERE envoi_id=?", (e["id"],))
            con.execute("DELETE FROM envoi WHERE id=?", (e["id"],))
            depot.historiser(con, "envoi", e["id"], "reservation", "incertaine", "supprimée (non envoyé constaté)", ctx.par)
    return {"envoi": e["id"], "issue": args["issue"]}


COMMANDES = [
    {"nom": "envoi incertains", "aide": "réservations d'envoi dont l'issue est inconnue (message peut-être parti)",
     "args": [], "fn": envoi_incertains},
    {"nom": "envoi resoudre", "aide": "clôt un envoi incertain après vérification du chat",
     "args": [("id", {"type": int}), ("--issue", {"required": True, "choices": ("envoye", "non_envoye")}),
              (("--ref-message", "--graph-message-id"), {"dest": "ref_message"})], "fn": envoi_resoudre},
]
