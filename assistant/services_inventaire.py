"""`personne inventaire` (lot N9) : tous les interlocuteurs du titulaire, leurs volumes dans les deux sens et ce que
l'assistant sait d'eux. LECTURE PURE (aucune écriture). Le titulaire n'est identifié que par `emetteur` / `de_titulaire` /
`personne.est_titulaire`, jamais par le nom : voir `noyau/inventaire.py`."""
from . import services_canal_membres, services_style
from .erreurs import ErreurUsage
from .noyau import depot, inventaire
from .services_memoire import apercu, p


def _ensemble(con, sql, params=()):
    return {r[0] for r in con.execute(sql, params).fetchall() if r[0] is not None}


def _presentation(con):
    """{personne_id: [raisons]} : ce qui prouve que le titulaire a été sollicité ou a parlé de cette personne."""
    raisons = {}

    def ajouter(pids, raison):
        for pid in pids:
            raisons.setdefault(pid, []).append(raison)
    ajouter(_ensemble(con, "SELECT portee_id FROM decision WHERE portee_table='personne'"), "décision")
    ajouter(_ensemble(con, "SELECT personne_id FROM style_titulaire WHERE statut='valide'"), "style validé")
    ajouter(_ensemble(con, "SELECT personne_id FROM confiance WHERE source='dit_titulaire' OR parole_id IS NOT NULL"),
            "confiance dite par le titulaire")
    ajouter(_ensemble(con, "SELECT personne_id FROM v_registre WHERE reponse IS NOT NULL"), "réponse du titulaire à une proposition")
    for table, col in (("fait_personne", "personne_id"), ("personne_alias", "personne_id"), ("relation", "de_personne_id"),
                       ("relation", "vers_personne_id")):
        ajouter(_ensemble(con, "SELECT %s FROM %s WHERE parole_id IS NOT NULL" % (col, table)), "parole du titulaire (%s)" % table)
    return {k: sorted(set(v)) for k, v in raisons.items()}


def _meilleur_style(con, pid, types, lignes_propres):
    """(validation, propre) : 'valide' > 'non_validee' > 'aucun' pour la personne seule, puis pour chacun des types de canal
    où elle apparaît (`services_style.resoudre_pour`). `propre` : une ligne validée utilisée porte sur CETTE personne (ou un
    de ses groupes), pas seulement sur un style par défaut valable pour tous."""
    ordre = {"valide": 2, "non_validee": 1, "aucun": 0}
    meilleur, propre = "aucun", False
    for t in [None] + list(types):
        r = services_style.resoudre_pour(con, pid, canal_type=t)
        if ordre[r["validation"]] > ordre[meilleur]:
            meilleur = r["validation"]
        if r["validation"] == "valide" and any(i in lignes_propres for i in r["lignes_utilisees"]):
            propre = True
    return meilleur, propre


def lignes_inventaire(con, non_rattaches=None):
    """Toutes les lignes (non filtrées) de l'inventaire. `non_rattaches` (dict) reçoit les 1-à-1 sans interlocuteur."""
    titulaire = depot.un(con, "SELECT id FROM personne WHERE est_titulaire=1 ORDER BY id LIMIT 1")
    titulaire_id = titulaire["id"] if titulaire else None
    messages = depot.tous(con, """SELECT m.id, m.canal_id, c.type AS canal_type, m.auteur_personne_id, m.emetteur, m.de_titulaire,
        m.recu_le, m.sujet_id, m.dossier_id FROM message m JOIN canal c ON c.id=m.canal_id
        WHERE c.type IN ('conversation_mail','chat_1a1','chat_groupe','canal_equipe')""")
    dest = {}
    for r in con.execute("SELECT message_id, personne_id FROM message_destinataire WHERE personne_id IS NOT NULL"):
        dest.setdefault(r[0], []).append(r[1])
    membres = {}
    for r in con.execute("SELECT canal_id, personne_id FROM canal_membre WHERE personne_id IS NOT NULL AND parti_le IS NULL"):
        membres.setdefault(r[0], []).append(r[1])
    libres = services_canal_membres.membres_libres_par_canal(con, services_canal_membres.adresses_titulaire_en_base(con))
    agreg = inventaire.agreger(messages, dest, membres, titulaire_id, libres, non_rattaches)

    personnes = {r["id"]: r for r in depot.tous(
        con, "SELECT * FROM personne WHERE nature='humain' AND est_titulaire=0 AND archive_le IS NULL")}
    sujets = {r["id"]: r["libelle"] for r in depot.tous(con, "SELECT id, libelle FROM sujet")}
    dossiers = {r["id"]: r["titre"] for r in depot.tous(con, "SELECT id, titre FROM dossier")}
    canaux = {r["id"]: r["titre"] for r in depot.tous(con, "SELECT id, titre FROM canal")}
    faits = _ensemble(con, "SELECT personne_id FROM fait_personne WHERE valide_au IS NULL")
    confiances = {r["personne_id"]: r["niveau"] for r in depot.tous(
        con, "SELECT personne_id, niveau FROM confiance WHERE valide_au IS NULL")}
    mandats, urgences = {}, {}
    for r in depot.tous(con, "SELECT id, personne_id, envoi, marque, mandat_id FROM v_matrice WHERE personne_id IS NOT NULL"):
        mandats.setdefault(r["personne_id"], []).append({"regle": r["id"], "envoi": r["envoi"], "marque": r["marque"],
                                                         "mandat": r["mandat_id"]})
    for r in depot.tous(con, "SELECT id, personne_id, effet FROM regle_urgence WHERE valide_au IS NULL AND type='personne' "
                             "AND personne_id IS NOT NULL"):
        urgences.setdefault(r["personne_id"], []).append({"regle": r["id"], "effet": r["effet"]})
    sujets_pers = {}
    for r in depot.tous(con, """SELECT ps.personne_id, s.libelle FROM personne_sujet ps JOIN sujet s ON s.id=ps.sujet_id
                                WHERE ps.valide_au IS NULL"""):
        sujets_pers.setdefault(r["personne_id"], []).append(r["libelle"])
    dossiers_pers = {}
    for r in depot.tous(con, """SELECT dp.personne_id, d.titre FROM dossier_personne dp JOIN dossier d ON d.id=dp.dossier_id"""):
        dossiers_pers.setdefault(r["personne_id"], []).append(r["titre"])
    liens_pers = {}
    for r in depot.tous(con, "SELECT objet_id, libelle FROM lien WHERE objet_table='personne' AND libelle IS NOT NULL"):
        liens_pers.setdefault(r["objet_id"], []).append(r["libelle"])
    presentes = _presentation(con)
    lignes_propres = {r["id"] for r in depot.tous(
        con, "SELECT id FROM style_titulaire WHERE valide_au IS NULL AND statut='valide' AND (personne_id IS NOT NULL OR groupe_id IS NOT NULL)")}

    lignes = []
    for pid, pers in personnes.items():
        e = agreg.get(pid) or inventaire._entree()
        vol = inventaire.volume(e)
        types_canaux = [t for t, fam in (("conversation_mail", "mail"), ("chat_1a1", "chat_1a1"), ("chat_groupe", "groupe"))
                        if e["canal_ids"][fam]]
        niveau = confiances.get(pid)
        fiche = pid in faits or (niveau not in (None, "a_qualifier"))
        validation, propre = _meilleur_style(con, pid, types_canaux, lignes_propres)
        regles = mandats.get(pid) or []
        raisons = presentes.get(pid) or []
        compte_sujets = {}
        for sid, n in e["sujet_ids"].items():
            if sid in sujets:
                compte_sujets[sujets[sid]] = compte_sujets.get(sujets[sid], 0) + n
        for did, n in e["dossier_ids"].items():
            if did in dossiers:
                compte_sujets["dossier : " + dossiers[did]] = compte_sujets.get("dossier : " + dossiers[did], 0) + n
        for lib in sujets_pers.get(pid, []):
            compte_sujets.setdefault(lib, 0)
        for t in dossiers_pers.get(pid, []):
            compte_sujets.setdefault("dossier : " + t, 0)
        tops = sorted(compte_sujets.items(), key=lambda kv: (-kv[1], kv[0]))
        titres = sorted({canaux.get(c) for f in e["canal_ids"] for c in e["canal_ids"][f] if canaux.get(c)})
        lignes.append({
            "id": pid, "slug": pers["slug"], "nom": pers["nom"],
            "recu": dict(e["recu"], total=sum(e["recu"].values())),
            "envoye": dict(e["envoye"], total=sum(e["envoye"].values())), "envoye_groupes": e["envoye_groupes"],
            "recu_total": sum(e["recu"].values()), "envoye_total": sum(e["envoye"].values()), "volume": vol,
            "premier": p(e["premier"]), "dernier": p(e["dernier"]), "dernier_iso": e["dernier"],
            "canaux": {f: len(e["canal_ids"][f]) for f in e["canal_ids"]},
            "canaux_titres": [apercu(t, 60) for t in titres[:5]],
            "sujets": [k for k, _ in tops[:6]], "liens": [apercu(x, 60) for x in liens_pers.get(pid, [])[:3]],
            "fiche": fiche, "confiance": niveau, "style": validation, "style_propre": propre,
            "mandat": regles, "urgence": urgences.get(pid) or [],
            "presente_au_titulaire": bool(raisons), "presentee_raisons": raisons or ["jamais présentée"],
            "statuts": inventaire.statuts(fiche, niveau, ("valide" if propre else "valide_par_defaut") if validation == "valide" else validation, bool(regles), bool(raisons)),
        })
    return lignes


def cmd_inventaire(con, args, ctx):
    tri = args.get("tri") or "volume"
    if tri not in inventaire.TRIS:
        raise ErreurUsage("--tri : %s" % ", ".join(inventaire.TRIS))
    statut = args.get("statut")
    if statut and statut not in inventaire.STATUTS:
        raise ErreurUsage("--statut : %s" % ", ".join(inventaire.STATUTS))
    mini = args.get("min_messages")
    mini = 1 if mini is None else mini
    reste = {}
    toutes = inventaire.filtrer(lignes_inventaire(con, reste), None, mini)
    titres = {r["id"]: r["titre"] for r in depot.tous(con, "SELECT id, titre FROM canal WHERE id IN (%s)" % (
        ",".join(str(int(i)) for i in reste) or "NULL"))}
    non_rattaches = {"canaux": len(reste), "messages_titulaire": sum(v["messages"] for v in reste.values()),
                     "detail": [{"canal": i, "titre": apercu(titres.get(i), 60), "messages_titulaire": v["messages"],
                                 "raison": v["raison"]} for i, v in sorted(reste.items())]}
    if args.get("resume"):
        return {"resume": inventaire.resume(toutes), "min_messages": mini, "non_rattaches": non_rattaches}
    choisies = inventaire.trier(inventaire.filtrer(toutes, statut, 0), tri)
    limite = args.get("limite")
    limite = 100 if limite is None else limite
    if limite:
        choisies = choisies[:limite]
    for l in choisies:
        l.pop("dernier_iso", None)
        l.pop("recu_total", None)
        l.pop("envoye_total", None)
    return {"total": len(inventaire.filtrer(toutes, statut, 0)), "affiches": len(choisies), "tri": tri, "statut": statut,
            "min_messages": mini, "non_rattaches": non_rattaches, "interlocuteurs": choisies}


COMMANDES = [
    {"nom": "personne inventaire",
     "aide": "Inventaire des interlocuteurs du titulaire : volumes reçu/envoyé, premier/dernier échange, sujets, fiche, style, "
             "mandat, urgence, présentée au titulaire (lecture pure).",
     "args": [("--tri", {"choices": inventaire.TRIS, "default": "volume"}),
              ("--statut", {"choices": inventaire.STATUTS, "help": "ne garder que ce statut"}),
              ("--min-messages", {"type": int, "help": "volume minimal (défaut 1 ; 0 : tous les humains connus)"}),
              ("--limite", {"type": int, "help": "nombre de lignes (défaut 100 ; 0 : toutes)"}),
              ("--resume", {"action": "store_true", "help": "comptes par statut seulement"})],
     "fn": cmd_inventaire},
]
