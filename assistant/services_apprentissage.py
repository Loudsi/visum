"""Signaux proactifs d'apprentissage : collecte SQL, bloc proactif et CLI.

Lecture pure : `apprentissage signaux` (et le bloc rendu par `accueil` et `preflight ouvrir`) ne modifient rien en base.
Écritures explicites : `apprentissage marquer-fait`, `reporter`, `ignorer`, `reinitialiser` (tracées dans `historique`).
"""
import json
from datetime import timedelta

from .erreurs import ErreurUsage
from .noyau import apprentissage as appr, depot, regles, temps
from .services_memoire import p

SYSTEME_CURSEUR = "apprentissage"
CLE_DERNIER_ENTRETIEN = "dernier_entretien"


def _conf_int(ctx, cle, defaut):
    if ctx is None or getattr(ctx, "conf", None) is None:
        return defaut
    try:
        return ctx.conf.getint("apprentissage", cle)
    except Exception:
        return defaut


def dernier_entretien(con):
    """Instant UTC ISO du dernier entretien d'apprentissage, ou None (lecture pure)."""
    return depot.lire_curseur(con, SYSTEME_CURSEUR, CLE_DERNIER_ENTRETIEN)


def _poser_dernier_entretien(con, maintenant):
    ligne = depot.un(con, "SELECT id FROM curseur WHERE systeme=? AND cle=?", (SYSTEME_CURSEUR, CLE_DERNIER_ENTRETIEN))
    if ligne:
        depot.modifier(con, "curseur", ligne["id"], {"valeur": maintenant, "maj_le": maintenant})
    else:
        depot.inserer(con, "curseur", {"systeme": SYSTEME_CURSEUR, "cle": CLE_DERNIER_ENTRETIEN,
                                       "valeur": maintenant, "maj_le": maintenant})


def _suivis(con):
    return {r["cle"]: r for r in depot.tous(con, "SELECT * FROM signal_apprentissage")}


def _donnees_personnes(con, depuis_iso):
    titulaire = depot.un(con, "SELECT id FROM personne WHERE est_titulaire=1 ORDER BY id LIMIT 1")
    titulaire_id = titulaire["id"] if titulaire else -1
    recus, envoyes, jours, pfs = {}, {}, {}, {}

    for r in con.execute("""
        SELECT m.auteur_personne_id AS pid, substr(m.recu_le, 1, 10) AS j
        FROM message m JOIN canal c ON c.id=m.canal_id
        WHERE c.type IN ('conversation_mail','chat_1a1','chat_groupe','canal_equipe')
          AND m.recu_le >= ? AND m.auteur_personne_id IS NOT NULL AND m.auteur_personne_id <> ?
          AND COALESCE(m.emetteur,'autrui') = 'autrui'
    """, (depuis_iso, titulaire_id)):
        pid = r[0]
        recus[pid] = recus.get(pid, 0) + 1
        jours.setdefault(pid, set()).add(r[1])

    for r in con.execute("""
        SELECT md.personne_id AS pid, substr(m.recu_le, 1, 10) AS j
        FROM message m JOIN canal c ON c.id=m.canal_id
        JOIN message_destinataire md ON md.message_id=m.id
        WHERE c.type='conversation_mail' AND m.recu_le >= ?
          AND COALESCE(m.emetteur, CASE WHEN m.de_titulaire=1 THEN 'titulaire' ELSE 'autrui' END) = 'titulaire'
          AND md.personne_id IS NOT NULL AND md.personne_id <> ?
    """, (depuis_iso, titulaire_id)):
        pid = r[0]
        envoyes[pid] = envoyes.get(pid, 0) + 1
        jours.setdefault(pid, set()).add(r[1])

    for r in con.execute("""
        SELECT cm.personne_id AS pid, substr(m.recu_le, 1, 10) AS j
        FROM message m JOIN canal c ON c.id=m.canal_id
        JOIN canal_membre cm ON cm.canal_id=c.id AND cm.parti_le IS NULL
        WHERE c.type='chat_1a1' AND m.recu_le >= ?
          AND COALESCE(m.emetteur, CASE WHEN m.de_titulaire=1 THEN 'titulaire' ELSE 'autrui' END) = 'titulaire'
          AND cm.personne_id IS NOT NULL AND cm.personne_id <> ?
    """, (depuis_iso, titulaire_id)):
        pid = r[0]
        envoyes[pid] = envoyes.get(pid, 0) + 1
        jours.setdefault(pid, set()).add(r[1])

    for r in con.execute("SELECT destinataires FROM preflight WHERE cree_le >= ?", (depuis_iso,)):
        try:
            dests = json.loads(r[0] or "[]")
        except ValueError:
            continue
        for d in dests:
            pid = d.get("personne_id")
            if pid and pid != titulaire_id:
                pfs[pid] = pfs.get(pid, 0) + 1

    confiances = {r["personne_id"]: r["niveau"] for r in depot.tous(
        con, "SELECT personne_id, niveau FROM confiance WHERE valide_au IS NULL")}
    nb_faits = {}
    faits_supposes = {}
    for r in depot.tous(con, "SELECT personne_id, attribut, source FROM fait_personne WHERE valide_au IS NULL ORDER BY attribut"):
        pid = r["personne_id"]
        nb_faits[pid] = nb_faits.get(pid, 0) + 1
        if r["source"] in ("suppose", "deduit"):
            faits_supposes.setdefault(pid, []).append(r["attribut"])

    styles_valides = set()
    styles_proposes = {}
    for r in depot.tous(con, "SELECT id, personne_id, statut FROM style_titulaire WHERE valide_au IS NULL AND personne_id IS NOT NULL"):
        if r["statut"] == "valide":
            styles_valides.add(r["personne_id"])
        elif r["statut"] == "propose":
            styles_proposes.setdefault(r["personne_id"], []).append(r["id"])

    sortie = []
    for pe in depot.tous(con, "SELECT id, slug, nom FROM personne WHERE nature='humain' AND est_titulaire=0 AND archive_le IS NULL"):
        pid = pe["id"]
        msgs = recus.get(pid, 0) + envoyes.get(pid, 0)
        pf_n = pfs.get(pid, 0)
        if msgs == 0 and pf_n == 0:
            continue
        st = "valide" if pid in styles_valides else ("propose" if pid in styles_proposes else "aucun")
        sortie.append({
            "id": pid, "slug": pe["slug"], "nom": pe["nom"],
            "messages": msgs, "preflights": pf_n, "jours": len(jours.get(pid, ())),
            "confiance": confiances.get(pid), "nb_faits": nb_faits.get(pid, 0),
            "faits_supposes": faits_supposes.get(pid, []),
            "style_statut": st, "style_ids": styles_proposes.get(pid, []),
        })
    return sortie


def _donnees_sujets(con, depuis_iso):
    pfs = depot.tous(con, "SELECT sujet_texte, substr(cree_le, 1, 10) AS jour FROM preflight "
                          "WHERE sujet_id IS NULL AND cree_le >= ?", (depuis_iso,))
    connus = []
    for r in depot.tous(con, "SELECT slug, libelle FROM sujet"):
        if r["slug"]:
            connus.append(r["slug"])
        if r["libelle"]:
            connus.append(r["libelle"])
    return pfs, connus


def _donnees_dossiers(con):
    lignes = depot.tous(con, """
        SELECT d.id, d.titre, d.etat, d.echeance, d.ouvert_le, d.cree_le,
               (SELECT MAX(recu_le) FROM message WHERE dossier_id=d.id) AS dernier_msg,
               (SELECT MAX(le) FROM journal WHERE dossier_id=d.id) AS dernier_journal
        FROM dossier d WHERE d.etat NOT IN ('clos','abandonne') ORDER BY d.id
    """)
    sortie = []
    for d in lignes:
        dates = [x for x in (d["dernier_msg"], d["dernier_journal"], d["ouvert_le"], d["cree_le"]) if x]
        sortie.append({
            "id": d["id"], "titre": d["titre"], "etat": d["etat"], "echeance": d["echeance"],
            "derniere_activite": max(dates) if dates else None,
        })
    return sortie


def _donnees_mandats(con, maintenant_iso):
    lignes = depot.tous(con, "SELECT * FROM v_candidats WHERE validees_telles_quelles >= ? AND refusees = 0",
                        (appr.SEUIL_MANDAT_VALIDATIONS,))
    if not lignes:
        return []
    matrice = depot.matrice_a(con, maintenant_iso)
    canaux = {r["id"]: r for r in depot.tous(con, "SELECT id, titre, type FROM canal")}
    personnes = {r["id"]: r["nom"] for r in depot.tous(con, "SELECT id, nom FROM personne")}
    sujets = {r["id"]: r["libelle"] for r in depot.tous(con, "SELECT id, libelle FROM sujet")}
    proposes = {(r["canal_id"], r["personne_id"], r["sujet_id"]) for r in depot.tous(
        con, "SELECT rm.canal_id, rm.personne_id, rm.sujet_id FROM regle_mode rm "
             "JOIN mandat m ON m.id=rm.mandat_id WHERE m.etat='propose'")}
    groupes_par_pers = {}
    for r in depot.tous(con, "SELECT personne_id, groupe_id FROM groupe_membre WHERE valide_au IS NULL"):
        groupes_par_pers.setdefault(r["personne_id"], []).append(r["groupe_id"])

    sortie = []
    for c in lignes:
        cid, pid, sid = c["canal_id"], c["personne_id"], c["sujet_id"]
        canal = canaux.get(cid)
        ctx_mode = {"canal_id": cid, "canal_type": canal["type"] if canal else None, "sujet_id": sid,
                    "interlocuteurs": [{"personne_id": pid, "groupes": groupes_par_pers.get(pid, [])}]}
        mode = regles.resoudre_mode(matrice, ctx_mode)
        deja_couvert = (mode["envoi"] == "auto" and mode["mandat_id"] is not None) or ((cid, pid, sid) in proposes)
        sortie.append({
            "canal_id": cid, "canal_titre": canal["titre"] if canal else None,
            "personne_id": pid, "personne_nom": personnes.get(pid),
            "sujet_id": sid, "sujet_libelle": sujets.get(sid),
            "propositions": c["propositions"], "validees_telles_quelles": c["validees_telles_quelles"],
            "corrigees": c["corrigees"], "refusees": c["refusees"], "deja_couvert": deja_couvert,
        })
    return sortie


def collecter_signaux(con, maintenant_iso, fenetre_jours=appr.FENETRE_JOURS):
    """Tous les signaux bruts des 6 familles (lecture pure)."""
    depuis_iso = temps.vers_utc_iso(temps.analyser(maintenant_iso) - timedelta(days=int(fenetre_jours)))
    pfs_libres, connus = _donnees_sujets(con, depuis_iso)
    signaux = []
    signaux += appr.detecter_personnes(_donnees_personnes(con, depuis_iso), fenetre_jours=fenetre_jours)
    signaux += appr.detecter_sujets(pfs_libres, connus, fenetre_jours=fenetre_jours)
    signaux += appr.detecter_dossiers(_donnees_dossiers(con), maintenant_iso)
    signaux += appr.detecter_mandats(_donnees_mandats(con, maintenant_iso))
    return signaux


def evaluer(con, ctx, fenetre_jours=None, limite=None, famille=None, inclure_masques=False):
    """Évalue et sélectionne les signaux (lecture pure)."""
    maintenant = ctx.maintenant()
    fenetre = int(fenetre_jours if fenetre_jours is not None else _conf_int(ctx, "fenetre_jours", appr.FENETRE_JOURS))
    plafond = int(limite if limite is not None else _conf_int(ctx, "plafond", appr.PLAFOND_DEFAUT))
    bruts = collecter_signaux(con, maintenant, fenetre_jours=fenetre)
    res = appr.selectionner(bruts, _suivis(con), maintenant, limite=plafond, famille=famille,
                            inclure_masques=inclure_masques)
    return {"maintenant": maintenant, "fenetre_jours": fenetre, "plafond": plafond, **res}


def bloc_proactif(con, ctx, seulement_si_du=False, court=False):
    """Bloc `apprentissage` pour `accueil` et `preflight ouvrir` (lecture pure).
    Si `seulement_si_du=True` et non dû (ou 0 signal actif), rend None."""
    ev = evaluer(con, ctx)
    dernier = dernier_entretien(con)
    intervalle = _conf_int(ctx, "intervalle_jours", appr.INTERVALLE_ENTRETIEN_JOURS)
    bloc = appr.bloc_proactif(ev, dernier, ev["maintenant"], intervalle_jours=intervalle,
                              dernier_paris=p(dernier))
    if seulement_si_du and not bloc["du"]:
        return None
    if court:
        bloc = {k: v for k, v in bloc.items() if k not in ("signaux",)}
    return bloc


def _upsert_suivi(con, cle, famille, etat, jusqu_a, raison, maintenant, emis_le=None, par="assistant"):
    existant = depot.un(con, "SELECT * FROM signal_apprentissage WHERE cle=?", (cle,))
    if existant:
        changements = {"etat": etat, "jusqu_a": jusqu_a, "raison": raison, "maj_le": maintenant}
        if emis_le is not None:
            changements["emis_le"] = emis_le
        depot.modifier(con, "signal_apprentissage", existant["id"], changements, par=par)
        return existant["id"]
    return depot.inserer(con, "signal_apprentissage", {
        "cle": cle, "famille": famille, "etat": etat, "jusqu_a": jusqu_a,
        "raison": raison, "emis_le": emis_le, "maj_le": maintenant,
    }, par=par, tracer=True)


# ---------------------------------------------------------------- commandes CLI
def cmd_signaux(con, args, ctx):
    famille = args.get("famille")
    if famille and famille not in appr.FAMILLES:
        raise ErreurUsage("--famille : %s" % ", ".join(appr.FAMILLES))
    ev = evaluer(con, ctx, fenetre_jours=args.get("fenetre"), limite=args.get("limite"),
                 famille=famille, inclure_masques=bool(args.get("tous")))
    dernier = dernier_entretien(con)
    intervalle = _conf_int(ctx, "intervalle_jours", appr.INTERVALLE_ENTRETIEN_JOURS)
    return {
        "du": len(ev["actifs"]) > 0 and appr.est_du(dernier, ev["maintenant"], intervalle),
        "dernier_entretien_paris": p(dernier),
        "intervalle_jours": intervalle,
        "fenetre_jours": ev["fenetre_jours"],
        "plafond": ev["plafond"],
        "total_actifs": len(ev["actifs"]),
        "total_masques": len(ev["masques"]),
        "par_famille": ev["par_famille"],
        "signaux": ev["selection"],
    }


def cmd_marquer_fait(con, args, ctx):
    maintenant = ctx.maintenant()
    cooldown = args.get("jours_cooldown")
    if cooldown is None:
        cooldown = _conf_int(ctx, "cooldown_jours", appr.COOLDOWN_JOURS)
    if cooldown < 0:
        raise ErreurUsage("--jours-cooldown doit être >= 0")
    ev = evaluer(con, ctx)
    jusqu_a = appr.calculer_jusqu_a(maintenant, cooldown)
    en_cooldown = []
    with depot.transaction(con):
        _poser_dernier_entretien(con, maintenant)
        depot.historiser(con, "curseur", 0, "apprentissage_entretien", None, maintenant, par=ctx.par)
        if not args.get("sans_cooldown") and cooldown > 0:
            for s in ev["selection"]:
                _upsert_suivi(con, s["cle"], s["famille"], "emis", jusqu_a,
                              "présenté lors de la passe d'apprentissage", maintenant, emis_le=maintenant, par=ctx.par)
                en_cooldown.append(s["cle"])
    return {
        "dernier_entretien_paris": p(maintenant),
        "signaux_en_cooldown": en_cooldown,
        "cooldown_jusqua_paris": p(jusqu_a) if en_cooldown else None,
        "note": "compteur d'entretien remis à zéro ; les signaux non résolus présentés sont en cooldown %d j" % cooldown
                if en_cooldown else "compteur d'entretien remis à zéro",
    }


def _exiger_cle(cle):
    c = (cle or "").strip()
    fam = appr.famille_depuis_cle(c)
    if not fam:
        raise ErreurUsage("clé de signal invalide « %s » (attendu : <famille>:<identifiant>, familles : %s)"
                          % (cle, ", ".join(appr.FAMILLES)))
    return c, fam


def cmd_reporter(con, args, ctx):
    cle, fam = _exiger_cle(args["cle"])
    jours = args.get("jours")
    if jours is None or jours <= 0:
        raise ErreurUsage("--jours doit être un entier positif")
    maintenant = ctx.maintenant()
    jusqu_a = appr.calculer_jusqu_a(maintenant, jours)
    with depot.transaction(con):
        sid = _upsert_suivi(con, cle, fam, "reporte", jusqu_a, args.get("raison"), maintenant, par=ctx.par)
    return {"id": sid, "cle": cle, "famille": fam, "etat": "reporte", "jours": jours,
            "jusqua_paris": p(jusqu_a), "raison": args.get("raison")}


def cmd_ignorer(con, args, ctx):
    cle, fam = _exiger_cle(args["cle"])
    maintenant = ctx.maintenant()
    with depot.transaction(con):
        sid = _upsert_suivi(con, cle, fam, "ignore", None, args.get("raison"), maintenant, par=ctx.par)
    return {"id": sid, "cle": cle, "famille": fam, "etat": "ignore", "raison": args.get("raison")}


def cmd_reinitialiser(con, args, ctx):
    cle = (args["cle"] or "").strip()
    ligne = depot.un(con, "SELECT * FROM signal_apprentissage WHERE cle=?", (cle,))
    if not ligne:
        raise ErreurUsage("aucun suivi enregistré pour la clé « %s »" % cle)
    with depot.transaction(con):
        con.execute("DELETE FROM signal_apprentissage WHERE id=?", (ligne["id"],))
        depot.historiser(con, "signal_apprentissage", ligne["id"], "reinitialise", ligne["etat"], None, par=ctx.par)
    return {"cle": cle, "etat_precedent": ligne["etat"], "reinitialise": True}


COMMANDES = [
    {"nom": "apprentissage signaux",
     "aide": "Signaux proactifs d'apprentissage scorés par activité récente (confiance, fiche, style, sujet, dossier, mandat). Lecture pure.",
     "args": [("--limite", {"type": int, "help": "nombre max de signaux (défaut : config [apprentissage] plafond = 5 ; 0 = tous)"}),
              ("--fenetre", {"type": int, "help": "fenêtre glissante en jours (défaut : 30)"}),
              ("--famille", {"choices": appr.FAMILLES, "help": "filtrer sur une famille"}),
              ("--tous", {"action": "store_true", "help": "inclure les signaux en cooldown, reportés ou ignorés"})],
     "fn": cmd_signaux},
    {"nom": "apprentissage marquer-fait",
     "aide": "Clôt une passe d'apprentissage (remet le délai d'entretien à zéro et pose un cooldown de 14 j sur les signaux restants du lot).",
     "args": [("--jours-cooldown", {"type": int, "help": "cooldown en jours sur les signaux non résolus du lot (défaut : 14)"}),
              ("--sans-cooldown", {"action": "store_true", "help": "ne pas poser de cooldown sur les signaux du lot"})],
     "fn": cmd_marquer_fait},
    {"nom": "apprentissage reporter",
     "aide": "Reporte (snooze) un signal d'apprentissage pour N jours.",
     "args": [("cle", {"help": "clé du signal (ex. confiance:personne:42, sujet:lacroix)"}),
              ("--jours", {"type": int, "default": appr.COOLDOWN_JOURS, "help": "durée du report en jours (défaut : 14)"}),
              ("--raison", {"help": "motif du report"})],
     "fn": cmd_reporter},
    {"nom": "apprentissage ignorer",
     "aide": "Ignore définitivement un signal d'apprentissage (faux positif, sujet à ne pas cadrer).",
     "args": [("cle", {"help": "clé du signal"}),
              ("--raison", {"help": "motif de l'ignorance"})],
     "fn": cmd_ignorer},
    {"nom": "apprentissage reinitialiser",
     "aide": "Supprime le cooldown, le report ou l'ignorance d'un signal pour le rendre à nouveau actif.",
     "args": [("cle", {"help": "clé du signal"})],
     "fn": cmd_reinitialiser},
]
