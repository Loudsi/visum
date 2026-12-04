"""Fusion de personnes (lot N13) : `personne fusionner|fusion-voir|doublons`.

La fusion est un geste de l'agent, jamais automatique : `personne doublons` ne fait que LISTER des candidats. Tout se passe
dans UNE transaction ; `--a-sec` fait le même calcul puis annule. Règles pures : `noyau/fusion.py`."""
import json

from .erreurs import ErreurUsage, Refus
from .noyau import depot, fusion
from .services_memoire import resoudre_personne

SIMPLES = ("canal_membre", "message", "message_destinataire", "evenement", "journal",
           "message_reaction")      # seuls les ids comptent (l'auteur d'une réaction suit la personne)
PAQUET = 400


def colonnes_vers_personne(con):
    """{table.colonne} de toutes les clés étrangères vers personne(id), par PRAGMA (sert au test de couverture)."""
    trouvees = set()
    for t in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'").fetchall():
        for fk in con.execute("PRAGMA foreign_key_list(%s)" % t[0]).fetchall():
            if fk["table"] == "personne":
                trouvees.add("%s.%s" % (t[0], fk["from"]))
    return trouvees


def colonnes_traitees():
    """{table.colonne} déclarées traitées ou ignorées explicitement dans `noyau/fusion.py`."""
    s = {"%s.%s" % (t, c) for t, cols in fusion.TRAITEES.items() for c in cols}
    return s | set(fusion.IGNOREES)


def _lignes(con, table, pid):
    if table in fusion.POLYMORPHES:
        type_col, id_col = fusion.POLYMORPHES[table]
        return depot.tous(con, "SELECT * FROM %s WHERE %s='personne' AND %s=?" % (table, type_col, id_col), (pid,))
    cols = fusion.TRAITEES[table]
    champs = "id" if table in SIMPLES else "*"
    return depot.tous(con, "SELECT %s FROM %s WHERE %s" % (champs, table, " OR ".join("%s=?" % c for c in cols)),
                      [pid] * len(cols))


def charger(con, garde_id, absorbe_id):
    sortie = {}
    for table in list(fusion.TRAITEES) + list(fusion.POLYMORPHES):
        sortie[table] = {"garde": [] if table in SIMPLES else _lignes(con, table, garde_id),
                         "absorbe": _lignes(con, table, absorbe_id)}
    return sortie


def comptes_references(con, garde_id, absorbe_id):
    """{table.colonne: {garde: n, absorbe: n}} : lignes qui pointent sur chacune des deux personnes."""
    sortie = {}
    cibles = [(t, c, "%s=?" % c) for t, cols in fusion.TRAITEES.items() for c in cols]
    cibles += [(t, i, "%s='personne' AND %s=?" % (tc, i)) for t, (tc, i) in fusion.POLYMORPHES.items()]
    for t, c, cond in cibles:
        n = {}
        for nom, pid in (("garde", garde_id), ("absorbe", absorbe_id)):
            n[nom] = con.execute("SELECT COUNT(*) FROM %s WHERE %s" % (t, cond), (pid,)).fetchone()[0]
        if n["garde"] or n["absorbe"]:
            sortie["%s.%s" % (t, c)] = n
    return sortie


def _paquets(ids):
    for i in range(0, len(ids), PAQUET):
        yield ids[i:i + PAQUET]


def _appliquer(con, plan, ctx, now):
    gid = plan["garde"]
    groupes = {}
    for x in plan["actions"]:
        groupes.setdefault((x["table"], x["colonne"], x["action"]), []).append(x)
    # fermetures d'abord (libèrent les index uniques), puis reports
    for (table, colonne, action), xs in groupes.items():
        if action != "fermer":
            continue
        for x in xs:
            con.execute("UPDATE %s SET valide_au=? WHERE id=? AND valide_au IS NULL" % table, (now, x["id"]))
            depot.historiser(con, table, x["id"], "valide_au", None, now, par=ctx.par)
            depot.historiser(con, table, x["id"], "fermee_par", None, "fusion #%s : %s" % (plan["absorbe"], x["raison"]), par=ctx.par)
            if not x.get("reste"):      # la version fermée suit la gardée : son historique reste lisible là
                con.execute("UPDATE %s SET %s=? WHERE id=?" % (table, colonne), (gid, x["id"]))
    for (table, colonne, action), xs in groupes.items():
        if action != "reporter":
            continue
        ids = [x["id"] for x in xs]
        for lot in _paquets(ids):
            con.execute("UPDATE %s SET %s=? WHERE id IN (%s)" % (table, colonne, ",".join("?" * len(lot))), [gid] + lot)
    for a in plan["alias_a_ajouter"]:
        depot.inserer(con, "personne_alias", {"personne_id": gid, "alias": a["alias"], "alias_normalise": a["alias_normalise"],
                                              "origine": a["origine"]}, par=ctx.par, tracer=True)


class _ASec(Exception):
    pass


def verifier_couverture(con):
    """Garde-fou à l'exécution (remplace un test avec base) : toute clé vers `personne` doit être traitée ou ignorée
    explicitement dans noyau/fusion.py ; sinon une migration future ajouterait une table que la fusion oublierait."""
    non_couvertes = sorted(colonnes_vers_personne(con) - colonnes_traitees())
    if non_couvertes:
        raise Refus("schema_non_couvert", "des colonnes référencent `personne` sans traitement de fusion : %s"
                    % ", ".join(non_couvertes), "fusion de personnes")


def personne_fusionner(con, args, ctx):
    verifier_couverture(con)
    garde = resoudre_personne(con, args["garde"], ctx, exact=True)
    absorbe = resoudre_personne(con, args["absorbe"], ctx, exact=True)
    refus = fusion.verifier_fusion(garde, absorbe, forcer_nature=bool(args.get("forcer_nature")))
    if refus:
        raise Refus(refus[0]["code"], refus[0]["raison"], "fusion de personnes", refus=[dict(r, regle="fusion de personnes") for r in refus])
    a_sec = bool(args.get("a_sec"))
    now = ctx.maintenant()
    resultat = {}
    try:
        with depot.transaction(con):
            avant = comptes_references(con, garde["id"], absorbe["id"])
            plan = fusion.planifier_fusion(garde, absorbe, charger(con, garde["id"], absorbe["id"]))
            _appliquer(con, plan, ctx, now)
            if plan["categorie"]:
                depot.modifier(con, "personne", garde["id"], {"categorie": plan["categorie"]}, par=ctx.par)
            depot.modifier(con, "personne", absorbe["id"], {"archive_le": now}, par=ctx.par)
            con.execute("UPDATE personne SET fusionnee_dans_id=? WHERE id=?", (garde["id"], absorbe["id"]))
            depot.historiser(con, "personne", absorbe["id"], "fusionnee_dans", None, garde["id"], par=ctx.par)
            apres = comptes_references(con, garde["id"], absorbe["id"])
            deplacements = {"actions": fusion.regrouper(plan["actions"]), "alias_ajoutes": plan["alias_a_ajouter"],
                            "categorie_reprise": plan["categorie"], "comptes_avant": avant, "comptes_apres": apres}
            fid = None
            if not a_sec:
                fid = depot.inserer(con, "fusion_personne", {
                    "garde_id": garde["id"], "absorbe_id": absorbe["id"], "par": ctx.par, "a_sec": 0,
                    "deplacements": json.dumps(deplacements, ensure_ascii=False)})
            resultat = {"fusion": fid, "a_sec": a_sec, "garde": _brief(garde), "absorbe": _brief(absorbe),
                        "comptes_actions": plan["comptes"], "comptes_avant": avant, "comptes_apres": apres,
                        "conflits": plan["conflits"], "alias_ajoutes": [a["alias"] for a in plan["alias_a_ajouter"]]}
            if a_sec:
                raise _ASec()
    except _ASec:
        pass
    if not a_sec:
        resultat["rejeu"] = "refusé : l'absorbée est désormais fusionnée (`personne fusion-voir %s`)" % resultat["fusion"]
    else:
        resultat["note"] = "à sec : rien n'a été écrit"
    return resultat


def _brief(p):
    return {"id": p["id"], "slug": p["slug"], "nom": p["nom"], "nature": p["nature"]}


def fusion_voir(con, args, ctx):
    ident = str(args["id"]).strip()
    if not ident.isdigit():
        raise ErreurUsage("identifiant de fusion numérique attendu (voir `personne voir <absorbée>` : fusionnee_dans)")
    f = depot.un(con, "SELECT * FROM fusion_personne WHERE id=?", (int(ident),))
    if f is None:
        raise ErreurUsage("fusion #%s introuvable" % ident)
    d = json.loads(f["deplacements"])
    detail = {}
    for cle, par_action in d.get("actions", {}).items():
        detail[cle] = {a: (len(v) if a == "reporter" and not args.get("ids") else v) for a, v in par_action.items()}
    noms_ = {p["id"]: _brief(p) for p in depot.tous(con, "SELECT * FROM personne WHERE id IN (?,?)", (f["garde_id"], f["absorbe_id"]))}
    return {"fusion": f["id"], "le": ctx_heure(f["cree_le"]), "par": f["par"], "a_sec": bool(f["a_sec"]),
            "garde": noms_.get(f["garde_id"]), "absorbe": noms_.get(f["absorbe_id"]),
            "alias_ajoutes": [a["alias"] for a in d.get("alias_ajoutes", [])],
            "actions": detail, "comptes_avant": d.get("comptes_avant"), "comptes_apres": d.get("comptes_apres"),
            "pour_defaire_a_la_main": "reporter : remettre la colonne à l'id de l'absorbée ; fermer : valide_au=NULL et la colonne remise à l'id de l'absorbée (sauf auto-relation, restée) ; "
                                      "ignorer : rien n'a bougé ; puis personne.archive_le=NULL, fusionnee_dans_id=NULL "
                                      "(avec --ids, la liste complète des lignes)"}


def ctx_heure(iso):
    from .noyau import temps
    return temps.heure_locale(iso) if iso else None


def personne_doublons(con, args, ctx):
    personnes = depot.tous(con, "SELECT id, slug, nom, nature, est_titulaire FROM personne "
                                "WHERE archive_le IS NULL AND fusionnee_dans_id IS NULL")
    alias = depot.tous(con, "SELECT personne_id, alias_normalise FROM personne_alias")
    identites = depot.tous(con, "SELECT personne_id, type, valeur FROM identite WHERE valide_au IS NULL")
    paires = fusion.candidats_doublons(personnes, alias, identites)
    limite = args.get("limite") or 30
    return {"total": len(paires), "affiches": min(limite, len(paires)), "candidats": paires[:limite],
            "note": "lecture seule : aucune fusion automatique. `personne fusionner <garde> <absorbe> --a-sec` pour voir le plan."}


COMMANDES = [
    {"nom": "personne fusionner",
     "aide": "reporte tout ce qui touche l'absorbée sur la gardée, archive l'absorbée (id, slug ou nom exact ; --a-sec = plan sans écrire)",
     "args": [("garde", {"help": "personne conservée"}), ("absorbe", {"help": "personne absorbée (archivée)"}),
              ("--a-sec", {"action": "store_true", "help": "même calcul, transaction annulée, rend le plan et les comptes"}),
              ("--forcer-nature", {"action": "store_true", "help": "autorise machine/liste <-> humain"})],
     "fn": personne_fusionner},
    {"nom": "personne fusion-voir", "aide": "détail d'une fusion (lignes reportées, fermées, laissées) pour la comprendre ou la défaire à la main",
     "args": [("id", {"help": "id de fusion_personne"}), ("--ids", {"action": "store_true", "help": "liste complète des ids reportés"})],
     "fn": fusion_voir},
    {"nom": "personne doublons", "aide": "candidats de doublons (nom, alias, slug proche, identité partagée) ; lecture pure, rien n'est fusionné",
     "args": [("--limite", {"type": int, "default": 30})], "fn": personne_doublons},
]
