"""Commandes des règles : paroles, modes (matrice), mandats, urgence, interrupteur, phase.

Écritures « dites par le titulaire » : parole vérifiée via le canal de contrôle (`paroles.exiger`). Aucune règle fixe ne fabrique un
mandat (Q3) : `mandat suggestions` rend les chiffres du registre, la suggestion relève du jugement de l'agent.
Un mandat n'a pas de fin par défaut et passe en revue mensuelle (Q4) : `expire_le` est facultatif.
"""
from datetime import timedelta

from . import paroles
from .erreurs import ErreurUsage, Refus
from .noyau import depot, noms, regles, temps

REVUE_JOURS = 30
ENVOIS = ("auto", "proposition", "jamais")
MARQUES = ("marquee", "ninja")
SUPERVISIONS = ("compte_rendu_chaque", "compte_rendu_point", "aucun", "selon_phase")
CLES_LIGNE = {"canal": "canal", "canal-type": "canal_type", "personne": "personne", "groupe": "groupe",
              "sujet": "sujet", "envoi": "envoi", "marque": "marque", "texte-marque": "texte_marque"}


# ====================================================================== recherche d'entités

def _unique(candidats, genre, texte):
    if not candidats:
        raise ErreurUsage("%s introuvable : %r" % (genre, texte))
    if len(candidats) > 1:
        raise ErreurUsage("%s ambigu(ë) : %r -> %s" % (genre, texte, "; ".join(
            "#%s %s" % (c["id"], c.get("nom") or c.get("titre") or c.get("slug") or c.get("libelle")) for c in candidats[:6])))
    return candidats[0]


def trouver_canal(con, ref):
    """Un canal par id, par référence externe exacte, ou par titre (sous-chaîne normalisée)."""
    if ref is None:
        return None
    if str(ref).isdigit():
        c = depot.un(con, "SELECT * FROM canal WHERE id=?", (int(ref),))
        if c:
            return c
    c = depot.tous(con, "SELECT * FROM canal WHERE ref_externe=?", (str(ref),))
    if not c:
        n = noms.normaliser(str(ref))
        c = [x for x in depot.tous(con, "SELECT * FROM canal") if n and n in noms.normaliser(x.get("titre") or "")]
    return _unique(c, "canal", ref)


def trouver_personne(con, ref):
    """Une personne par id, slug, nom normalisé ou alias normalisé exact."""
    if ref is None:
        return None
    if str(ref).isdigit():
        p = depot.un(con, "SELECT * FROM personne WHERE id=?", (int(ref),))
        if p:
            return p
    n = noms.normaliser(str(ref))
    c = depot.tous(con, "SELECT * FROM personne WHERE slug=? AND archive_le IS NULL", (str(ref),))
    if not c:
        c = [p for p in depot.tous(con, "SELECT * FROM personne WHERE archive_le IS NULL")
             if noms.normaliser(p["nom"]) == n]
    if not c:
        c = depot.tous(con, "SELECT p.* FROM personne p JOIN personne_alias a ON a.personne_id=p.id "
                            "WHERE a.alias_normalise=? AND p.archive_le IS NULL GROUP BY p.id", (n,))
    return _unique(c, "personne", ref)


def trouver_sujet(con, ref):
    if ref is None:
        return None
    if str(ref).isdigit():
        s = depot.un(con, "SELECT * FROM sujet WHERE id=?", (int(ref),))
        if s:
            return s
    c = depot.tous(con, "SELECT * FROM sujet WHERE slug=?", (str(ref),))
    if not c:
        n = noms.normaliser(str(ref))
        c = [s for s in depot.tous(con, "SELECT * FROM sujet") if noms.normaliser(s["libelle"]) == n]
    return _unique(c, "sujet", ref)


def trouver_groupe(con, ref):
    if ref is None:
        return None
    if str(ref).isdigit():
        g = depot.un(con, "SELECT * FROM groupe WHERE id=?", (int(ref),))
        if g:
            return g
    return _unique(depot.tous(con, "SELECT * FROM groupe WHERE slug=?", (str(ref),)), "groupe", ref)


def _id(x):
    return x["id"] if x else None


# ====================================================================== matrice partagée

def expirer_echus(con, ctx):
    """ÉCRITURE (collecte et envoi seulement) : mandats actifs échus -> 'expire'. Rend les ids expirés."""
    return depot.expirer_mandats_echus(con, ctx.maintenant())


def charger_matrice(con, maintenant=None):
    """Lignes de `v_matrice` (défauts système et mandats actifs). Avec `maintenant` : lecture pure, les mandats échus
    à cet instant en sont retirés sans être écrits ; sans : état stocké (après `expirer_echus`)."""
    if maintenant:
        return depot.matrice_a(con, maintenant)
    return depot.tous(con, "SELECT * FROM v_matrice ORDER BY id")


def groupes_de(con, personne_id):
    if personne_id is None:
        return []
    return [r["groupe_id"] for r in depot.tous(
        con, "SELECT groupe_id FROM groupe_membre WHERE personne_id=? AND valide_au IS NULL", (personne_id,))]


def interlocuteurs(con, canal, message=None):
    """Interlocuteurs d'une discussion pour la matrice : l'auteur du message (si ce n'est pas le titulaire) et, pour une
    discussion à plusieurs, ses membres connus (hors le titulaire). Aucun -> un interlocuteur non identifié."""
    ids = []

    def ajouter(pid):
        if pid is not None and pid not in ids:
            p = depot.un(con, "SELECT est_titulaire FROM personne WHERE id=?", (pid,))
            if p and not p["est_titulaire"]:
                ids.append(pid)
    if message is not None:
        ajouter(message.get("auteur_personne_id"))
    if canal and (canal["type"] in ("chat_groupe", "canal_equipe") or not ids):
        for m in depot.tous(con, "SELECT personne_id FROM canal_membre WHERE canal_id=? AND parti_le IS NULL",
                            (canal["id"],)):
            ajouter(m["personne_id"])
    if not ids:
        return [{"personne_id": None, "groupes": []}]
    return [{"personne_id": i, "groupes": groupes_de(con, i)} for i in ids]


def contexte_mode(con, canal, message=None, sujet_id=None, personne_id=None, canal_type=None):
    """Contexte pour `regles.resoudre_mode`. `personne_id` explicite remplace l'analyse du message."""
    if personne_id is not None:
        inter = [{"personne_id": personne_id, "groupes": groupes_de(con, personne_id)}]
    else:
        inter = interlocuteurs(con, canal, message)
    if sujet_id is None and message is not None:
        # un sujet hérité du dernier message de la discussion n'engage pas la matrice (seul l'explicite compte)
        sujet_id = message.get("sujet_id") if message.get("sujet_source") == "explicite" else None
    return {"canal_id": canal["id"] if canal else None,
            "canal_type": canal["type"] if canal else canal_type,
            "sujet_id": sujet_id, "interlocuteurs": inter}


def candidats(con):
    """Chiffres de `v_candidats` avec noms (canal × personne × sujet). Q3 : aucune règle, aucun seuil."""
    return depot.tous(con, """
      SELECT v.*, c.titre AS canal, c.type AS canal_type, p.nom AS personne, s.slug AS sujet
      FROM v_candidats v LEFT JOIN canal c ON c.id=v.canal_id LEFT JOIN personne p ON p.id=v.personne_id
      LEFT JOIN sujet s ON s.id=v.sujet_id ORDER BY v.propositions DESC, v.derniere DESC""")


# ====================================================================== paroles

def cmd_parole_verifier(con, args, ctx):
    pid = paroles.exiger(con, ctx, "fil %d msg %d" % (args["fil"], args["msg"]))
    return {"parole": depot.un(con, "SELECT * FROM parole WHERE id=?", (pid,))}


def cmd_parole_lister(con, args, ctx):
    sql, p = "SELECT * FROM parole", []
    if args.get("statut"):
        sql += " WHERE statut_verif=?"
        p.append(args["statut"])
    rows = depot.tous(con, sql + " ORDER BY id DESC LIMIT ?", p + [args.get("limite") or 20])
    return {"paroles": rows, "total": len(rows)}


# ====================================================================== modes

def cmd_mode_voir(con, args, ctx):
    canal = trouver_canal(con, args.get("canal"))
    personne = trouver_personne(con, args.get("personne"))
    sujet = trouver_sujet(con, args.get("sujet"))
    if not (canal or args.get("canal_type")):
        ctx.avertir("aucune discussion donnée : seules les règles « toute discussion » peuvent correspondre")
    contexte = contexte_mode(con, canal, None, _id(sujet), _id(personne), args.get("canal_type"))
    mode = regles.resoudre_mode(charger_matrice(con, ctx.maintenant()), contexte)
    return {"mode": mode, "contexte": contexte,
            "canal": canal and canal.get("titre"), "personne": personne and personne["nom"],
            "sujet": sujet and sujet["slug"]}


def cmd_mode_matrice(con, args, ctx):
    lignes = depot.tous(con, """
      SELECT m.id, m.envoi, m.marque, m.texte_marque, m.mandat_id, m.mandat_titre, m.defaut_systeme,
             c.titre AS canal, m.canal_type, p.nom AS personne, g.slug AS groupe, s.slug AS sujet
      FROM v_matrice m LEFT JOIN canal c ON c.id=m.canal_id LEFT JOIN personne p ON p.id=m.personne_id
      LEFT JOIN groupe g ON g.id=m.groupe_id LEFT JOIN sujet s ON s.id=m.sujet_id
      WHERE m.mandat_id IS NULL OR m.mandat_id NOT IN
        (SELECT id FROM mandat WHERE expire_le IS NOT NULL AND expire_le<=?) ORDER BY m.id""", (ctx.maintenant(),))
    return {"lignes": lignes, "total": len(lignes),
            "defaut_si_aucune_regle": {"envoi": "proposition", "marque": regles.marque_defaut()}}


# ====================================================================== mandats

def _ligne_depuis_texte(con, texte):
    """« canal=3;personne=dupre;sujet=incubateur;envoi=auto;marque=marquee » -> dict de ligne de matrice."""
    brut = {}
    for part in texte.split(";"):
        if not part.strip():
            continue
        if "=" not in part:
            raise ErreurUsage("--ligne : %r (attendu cle=valeur;cle=valeur)" % part)
        k, v = part.split("=", 1)
        k = k.strip()
        if k not in CLES_LIGNE:
            raise ErreurUsage("--ligne : clé inconnue %r (permises : %s)" % (k, ", ".join(sorted(CLES_LIGNE))))
        brut[CLES_LIGNE[k]] = v.strip()
    return _ligne(con, brut)


def _ligne(con, b):
    envoi = b.get("envoi")
    if envoi not in ENVOIS:
        raise ErreurUsage("ligne de matrice : envoi doit être %s (reçu %r)" % ("|".join(ENVOIS), envoi))
    marque = b.get("marque") or regles.marque_defaut()
    if marque not in MARQUES:
        raise ErreurUsage("ligne de matrice : marque doit être %s" % "|".join(MARQUES))
    canal = trouver_canal(con, b.get("canal")) if b.get("canal") else None
    ligne = {"canal_id": _id(canal), "canal_type": b.get("canal_type"),
             "personne_id": _id(trouver_personne(con, b.get("personne"))) if b.get("personne") else None,
             "groupe_id": _id(trouver_groupe(con, b.get("groupe"))) if b.get("groupe") else None,
             "sujet_id": _id(trouver_sujet(con, b.get("sujet"))) if b.get("sujet") else None,
             "envoi": envoi, "marque": marque, "texte_marque": b.get("texte_marque"), "defaut_systeme": 0}
    if ligne["personne_id"] is not None and ligne["groupe_id"] is not None:
        raise ErreurUsage("ligne de matrice : une personne OU un groupe, pas les deux")
    return ligne


def cmd_mandat_poser(con, args, ctx):
    lignes = []
    if args.get("envoi"):
        lignes.append(_ligne(con, {"canal": args.get("canal"), "canal_type": args.get("canal_type"),
                                   "personne": args.get("personne"), "groupe": args.get("groupe"),
                                   "sujet": args.get("sujet"), "envoi": args["envoi"], "marque": args.get("marque"),
                                   "texte_marque": args.get("texte_marque")}))
    for t in args.get("ligne") or []:
        lignes.append(_ligne_depuis_texte(con, t))
    if not lignes:
        raise ErreurUsage("au moins une ligne de matrice : --envoi (avec --canal/--personne/--sujet…) ou --ligne")
    if args.get("expire_le"):
        try:
            expire = temps.saisie_vers_utc_iso(args["expire_le"])   # sans fuseau = heure locale
        except ValueError:
            raise ErreurUsage("--expire-le : date ISO attendue (2026-12-31T18:00 = heure locale, ou avec Z/+02:00)")
    else:
        expire = None
    parole_id = paroles.exiger(con, ctx, args["parole"]) if args.get("parole") else None
    origine = args.get("origine") or ("titulaire" if parole_id else "assistant")
    if origine == "titulaire" and not parole_id:
        raise ErreurUsage("origine titulaire : la parole du titulaire est exigée (--parole « fil N msg M »)")
    maintenant = ctx.maintenant()
    with depot.transaction(con):
        mid = depot.inserer(con, "mandat", {
            "titre": args["titre"], "texte": args.get("texte"), "origine": origine, "etat": "propose",
            "supervision": args.get("supervision") or "selon_phase", "expire_le": expire,
            "justification": args.get("justification"), "ticket": args.get("ticket"),
            "engagement": 1 if args.get("engagement") else 0},
            par=ctx.par, parole_id=parole_id, tracer=True)
        depot.ajouter_etat(con, "mandat_etat", "mandat_id", mid, "propose", par=ctx.par, le=maintenant)
        for l in lignes:
            l["mandat_id"] = mid
            depot.inserer(con, "regle_mode", l, par=ctx.par, parole_id=parole_id, tracer=True)
        if parole_id:
            _activer(con, ctx, mid, parole_id, maintenant, "posé sur la parole du titulaire")
    if args.get("engagement") and not parole_id:
        ctx.avertir("mandat #%s porte `engagement` (engager le titulaire : staffing, chiffres, coûts, réunion, prise en charge) : "
                    "il reste proposé ; l'activer exige la parole vérifiée du titulaire (mandat confirmer)" % mid)
    return {"mandat": _mandat_complet(con, mid), "actif": bool(parole_id)}


def _tracer_parole_notes(con, ctx, mid, parole_id):
    """Une parole prise dans le chat de notes peut poser, confirmer, revoir ou révoquer un mandat (c'est le titulaire), mais
    cela se journalise (`historique`, champ parole_notes) ; si le mandat ouvre `auto` hors du chat de notes, c'est dit."""
    if not parole_id:
        return
    parole = depot.un(con, "SELECT * FROM parole WHERE id=?", (parole_id,))
    if not paroles.est_notes(parole):
        return
    depot.historiser(con, "mandat", mid, "parole_notes", None, paroles.libelle(parole), ctx.par, parole_id)
    hors = depot.un(con, """SELECT COUNT(*) AS n FROM regle_mode r WHERE r.mandat_id=? AND r.envoi='auto'
        AND COALESCE(r.canal_type,'')<>'notes'
        AND (r.canal_id IS NULL OR r.canal_id NOT IN (SELECT id FROM canal WHERE type='notes'))""", (mid,))["n"]
    if hors:
        ctx.avertir("mandat #%s : la parole vient du chat de notes (%s) et le mandat ouvre `auto` hors du chat de notes "
                    "(%d ligne(s)) : journalisé" % (mid, paroles.libelle(parole), hors))


def _activer(con, ctx, mid, parole_id, maintenant, raison):
    _tracer_parole_notes(con, ctx, mid, parole_id)
    depot.ajouter_etat(con, "mandat_etat", "mandat_id", mid, "actif", par=ctx.par, raison=raison,
                       parole_id=parole_id, le=maintenant)
    depot.modifier(con, "mandat", mid, {"parole_id": parole_id, "actif_du": maintenant}, par=ctx.par,
                   parole_id=parole_id)


def _mandat(con, mid):
    m = depot.un(con, "SELECT * FROM mandat WHERE id=?", (mid,))
    if not m:
        raise ErreurUsage("mandat #%s introuvable" % mid)
    return m


def _mandat_complet(con, mid):
    m = _mandat(con, mid)
    m["expire_paris"] = temps.heure_locale(m["expire_le"]) if m.get("expire_le") else None
    m["lignes"] = depot.tous(con, "SELECT * FROM regle_mode WHERE mandat_id=? ORDER BY id", (mid,))
    m["etats"] = depot.tous(con, "SELECT etat, le, par, raison, parole_id FROM mandat_etat WHERE mandat_id=? "
                                 "ORDER BY id", (mid,))
    return m


def _changer_etat(con, args, ctx, depart, arrivee, raison_defaut):
    m = _mandat(con, args["id"])
    if m["etat"] not in depart:
        raise ErreurUsage("mandat #%s : état %s (attendu %s)" % (m["id"], m["etat"], "|".join(depart)))
    parole_id = paroles.exiger(con, ctx, args.get("parole"))
    maintenant = ctx.maintenant()
    with depot.transaction(con):
        if arrivee == "actif":
            _activer(con, ctx, m["id"], parole_id, maintenant, args.get("raison") or raison_defaut)
        else:
            _tracer_parole_notes(con, ctx, m["id"], parole_id)
            depot.ajouter_etat(con, "mandat_etat", "mandat_id", m["id"], arrivee, par=ctx.par,
                               raison=args.get("raison") or raison_defaut, parole_id=parole_id, le=maintenant)
    return {"mandat": _mandat_complet(con, m["id"])}


def cmd_mandat_confirmer(con, args, ctx):
    return _changer_etat(con, args, ctx, ("propose",), "actif", "confirmé par le titulaire")


def cmd_mandat_refuser(con, args, ctx):
    return _changer_etat(con, args, ctx, ("propose",), "refuse", "refusé par le titulaire")


def cmd_mandat_revoquer(con, args, ctx):
    return _changer_etat(con, args, ctx, ("actif", "propose"), "revoque", "révoqué par le titulaire")


def cmd_mandat_revoir(con, args, ctx):
    """Revue mensuelle (Q4) : le titulaire a revu l'autorisation et la maintient. Ajoute une ligne `actif` au journal d'états."""
    m = _mandat(con, args["id"])
    if m["etat"] != "actif":
        raise ErreurUsage("mandat #%s : état %s (seul un mandat actif se revoit)" % (m["id"], m["etat"]))
    parole_id = paroles.exiger(con, ctx, args.get("parole"))
    _tracer_parole_notes(con, ctx, m["id"], parole_id)
    depot.ajouter_etat(con, "mandat_etat", "mandat_id", m["id"], "actif", par=ctx.par,
                       raison="revue : maintenu" + (" — " + args["remarque"] if args.get("remarque") else ""),
                       parole_id=parole_id, le=ctx.maintenant())
    return {"mandat": _mandat_complet(con, m["id"])}


def _derniere_revue(con, mandat):
    r = depot.un(con, "SELECT MAX(le) AS le FROM mandat_etat WHERE mandat_id=? AND etat='actif'", (mandat["id"],))
    return (r and r["le"]) or mandat.get("actif_du") or mandat["cree_le"]


def cmd_mandat_lister(con, args, ctx):
    """Lecture pure : un mandat actif dont `expire_le` est passé est montré « expire » sans être écrit (l'écriture
    revient à la collecte et à l'envoi)."""
    sql = "SELECT * FROM mandat" + ("" if args.get("tous") else " WHERE etat IN ('actif','propose')") + " ORDER BY id"
    maintenant = temps.analyser(ctx.maintenant())
    sortie, a_revoir = [], []
    for m in depot.tous(con, sql):
        if m["etat"] == "actif" and m["expire_le"] and m["expire_le"] <= ctx.maintenant():
            m["etat"] = "expire"
            m["expire_calcule"] = True   # pas encore écrit : la prochaine collecte ou le prochain envoi l'écrira
            if not args.get("tous"):
                continue
        m["expire_paris"] = temps.heure_locale(m["expire_le"]) if m.get("expire_le") else None
        m["lignes"] = depot.tous(con, "SELECT * FROM regle_mode WHERE mandat_id=? ORDER BY id", (m["id"],))
        if m["etat"] == "actif":
            rev = _derniere_revue(con, m)
            m["derniere_revue"] = rev
            if temps.analyser(rev) <= maintenant - timedelta(days=REVUE_JOURS):
                m["a_revoir"] = True
                a_revoir.append(m["id"])
        sortie.append(m)
    if a_revoir:
        ctx.avertir("mandat(s) %s sans revue depuis %d jours : à passer en revue avec le titulaire (mandat revoir)"
                    % (", ".join("#%d" % i for i in a_revoir), REVUE_JOURS))
    return {"mandats": sortie, "total": len(sortie), "a_revoir": a_revoir}


def cmd_mandat_suggestions(con, args, ctx):
    matrice = charger_matrice(con, ctx.maintenant())
    lignes = candidats(con)
    for l in lignes:
        canal = depot.un(con, "SELECT * FROM canal WHERE id=?", (l["canal_id"],)) if l["canal_id"] else None
        mode = regles.resoudre_mode(matrice, contexte_mode(
            con, canal, None, l["sujet_id"], l["personne_id"], l.get("canal_type")))
        l["mode_actuel"] = {"envoi": mode["envoi"], "marque": mode["marque"], "mandat_id": mode["mandat_id"]}
    return {"candidats": lignes, "total": len(lignes),
            "note": "chiffres du registre seulement : aucune règle fixe ne propose un mandat (Q3) ; "
                    "la suggestion relève du jugement de l'agent, le titulaire confirme toujours"}


# ====================================================================== urgence

def cmd_urgence_lister(con, args, ctx):
    sql = ("SELECT r.*, p.nom AS personne FROM regle_urgence r LEFT JOIN personne p ON p.id=r.personne_id"
           + ("" if args.get("tous") else " WHERE r.valide_au IS NULL") + " ORDER BY r.id")
    rows = depot.tous(con, sql)
    return {"regles": rows, "total": len(rows)}


def cmd_urgence_poser(con, args, ctx):
    personne = trouver_personne(con, args.get("personne"))
    if args["type"] == "personne" and not personne:
        raise ErreurUsage("règle de type personne : --personne obligatoire")
    motif = args.get("motif") or (personne["nom"] if personne else None)
    if not motif:
        raise ErreurUsage("--motif obligatoire (mot ou type de changement)")
    parole_id = paroles.exiger(con, ctx, args.get("parole"))
    with depot.transaction(con):
        rid = depot.inserer(con, "regle_urgence", {
            "type": args["type"], "personne_id": _id(personne), "motif": motif,
            "effet": args.get("effet") or "reveil_immediat", "parole_id": parole_id,
            "valide_du": ctx.maintenant()}, par=ctx.par, parole_id=parole_id, tracer=True)
    return {"regle": depot.un(con, "SELECT * FROM regle_urgence WHERE id=?", (rid,))}


def cmd_urgence_retirer(con, args, ctx):
    r = depot.un(con, "SELECT * FROM regle_urgence WHERE id=?", (args["id"],))
    if not r:
        raise ErreurUsage("règle d'urgence #%s introuvable" % args["id"])
    if r["valide_au"]:
        raise ErreurUsage("règle d'urgence #%s déjà retirée" % r["id"])
    parole_id = paroles.exiger(con, ctx, args.get("parole"))
    maintenant = ctx.maintenant()
    with depot.transaction(con):
        depot.clore(con, "regle_urgence", r["id"], maintenant)
        depot.historiser(con, "regle_urgence", r["id"], "valide_au", None, maintenant, ctx.par, parole_id)
    return {"retiree": depot.un(con, "SELECT * FROM regle_urgence WHERE id=?", (r["id"],))}


# ====================================================================== interrupteur et phase

def _etat_auto(con, ctx):
    return {"suspendu": depot.reglage(con, "auto_suspendu", "0") == "1",
            "phase": depot.reglage(con, "phase", "adoption"),
            "mandats_actifs": depot.un(con, "SELECT COUNT(*) AS n FROM mandat WHERE etat='actif' AND (expire_le IS NULL OR expire_le>?)",
                (ctx.maintenant(),))["n"],
            "lignes_auto_actives": len([r for r in depot.matrice_a(con, ctx.maintenant()) if r["envoi"] == "auto"])}


def cmd_auto_suspendre(con, args, ctx):
    """Coupe tout envoi automatique. Sans parole : c'est le sens prudent (la reprise, elle, exige la parole)."""
    parole_id = paroles.exiger(con, ctx, args["parole"]) if args.get("parole") else None
    depot.poser_reglage(con, "auto_suspendu", "1", parole_id=parole_id, par=ctx.par)
    return _etat_auto(con, ctx)


def cmd_auto_reprendre(con, args, ctx):
    parole_id = paroles.exiger(con, ctx, args.get("parole"))
    depot.poser_reglage(con, "auto_suspendu", "0", parole_id=parole_id, par=ctx.par)
    return _etat_auto(con, ctx)


def cmd_auto_etat(con, args, ctx):
    return _etat_auto(con, ctx)


def _etat_entrants(con):
    from . import collecte
    phase = depot.reglage(con, "phase", "adoption")
    reglage = depot.reglage(con, "reveil_message_entrant", "1")
    return {"reglage": reglage == "1", "phase": phase, "actif": collecte.message_entrant_actif(con),
            "note": "actif seulement en phase d'adoption ET réglage à 1 ; `phase poser croisiere` le désactive de fait"}


def cmd_phase_voir(con, args, ctx):
    phase = depot.reglage(con, "phase", "adoption")
    sortie = {"phase": phase, "comptes_rendus": regles.phase_compte_rendu(phase, "selon_phase")}
    sortie["reveil_message_entrant"] = _etat_entrants(con)
    return sortie


def cmd_reveil_entrants(con, args, ctx):
    """Réveil `message_entrant` : etat | activer | desactiver (les deux exigent la parole du titulaire, décision n° 11)."""
    action = args["action"]
    if action != "etat":
        parole_id = paroles.exiger(con, ctx, args.get("parole"))
        with depot.transaction(con):
            depot.poser_reglage(con, "reveil_message_entrant", "1" if action == "activer" else "0",
                                parole_id=parole_id, par=ctx.par)
    return _etat_entrants(con)


def cmd_phase_poser(con, args, ctx):
    parole_id = paroles.exiger(con, ctx, args.get("parole"))
    depot.poser_reglage(con, "phase", args["phase"], parole_id=parole_id, par=ctx.par)
    sortie = cmd_phase_voir(con, args, ctx)
    sortie["note"] = ("phase croisière : le réveil `message_entrant` est désactivé de fait (seuls les points et les "
                      "règles d'urgence réveillent)" if args["phase"] == "croisiere" else
                      "phase adoption : le réveil `message_entrant` est actif si le réglage vaut 1 (`reveil entrants etat`)")
    return sortie


# ====================================================================== déclaration

_PAROLE = ("--parole", {"help": "la parole du titulaire : « fil N msg M » (vérifiée via le canal de contrôle) ou « notes <id> » (chat de notes)"})
_PAROLE_REQ = ("--parole", {"required": True, "help": "la parole du titulaire : « fil N msg M » (vérifiée via le canal de contrôle) ou « notes <id> » (chat de notes)"})
_DISCUSSION = [
    ("--canal", {"help": "discussion : id, référence externe ou partie du titre"}),
    ("--canal-type", {"choices": ("conversation_mail", "chat_1a1", "chat_groupe", "canal_equipe", "notes", "agenda"),
                      "help": "type de discussion"}),
    ("--personne", {"help": "interlocuteur : id, slug ou nom"}),
    ("--sujet", {"help": "sujet : id ou slug"}),
]

COMMANDES = [
    {"nom": "parole verifier", "aide": "vérifie une parole du titulaire via le canal de contrôle et l'enregistre (refus si pas du titulaire)",
     "args": [("fil", {"type": int}), ("msg", {"type": int})], "fn": cmd_parole_verifier},
    {"nom": "parole lister", "aide": "paroles enregistrées",
     "args": [("--statut", {"choices": ("verifiee", "introuvable", "auteur_faux", "non_verifiee")}),
              ("--limite", {"type": int, "default": 20})], "fn": cmd_parole_lister},
    {"nom": "mode voir", "aide": "résolution expliquée du mode d'envoi pour une discussion × personne × sujet",
     "args": _DISCUSSION, "fn": cmd_mode_voir},
    {"nom": "mode matrice", "aide": "matrice active (défauts système et mandats actifs)", "args": [],
     "fn": cmd_mode_matrice},
    {"nom": "mandat poser",
     "aide": "pose un mandat : actif si --parole vérifiée, sinon proposé ; au moins une ligne de matrice",
     "args": [("--titre", {"required": True}), ("--texte", {}),
              *_DISCUSSION,
              ("--groupe", {"help": "interlocuteur : groupe (slug)"}),
              ("--envoi", {"choices": ENVOIS, "help": "mode de la ligne principale"}),
              ("--marque", {"choices": MARQUES, "help": "marquee (« 🤖 Assistant ») ou ninja ; défaut marquee (configurable)"}),
              ("--texte-marque", {}),
              ("--ligne", {"action": "append",
                           "help": "ligne supplémentaire « canal=…;canal-type=…;personne=…;groupe=…;sujet=…;envoi=…;marque=… »"}),
              _PAROLE,
              ("--engagement", {"action": "store_true", "help": "le mandat autorise des textes qui ENGAGENT le titulaire (staffing, "
                                                                "chiffres, coûts, réunion, prise en charge d'un sujet) ; "
                                                                "jamais par défaut ; l'activer exige une parole vérifiée"}),
              ("--supervision", {"choices": SUPERVISIONS, "default": "selon_phase"}),
              ("--expire-le", {"help": "date de fin ISO (facultatif : sans fin par défaut, revue mensuelle)"}),
              ("--origine", {"choices": ("titulaire", "suggere", "assistant", "import")}),
              ("--justification", {}), ("--ticket", {})],
     "fn": cmd_mandat_poser},
    {"nom": "mandat confirmer", "aide": "un mandat proposé devient actif (parole du titulaire)",
     "args": [("id", {"type": int}), _PAROLE_REQ, ("--raison", {})], "fn": cmd_mandat_confirmer},
    {"nom": "mandat refuser", "aide": "Le titulaire refuse un mandat proposé",
     "args": [("id", {"type": int}), _PAROLE_REQ, ("--raison", {})], "fn": cmd_mandat_refuser},
    {"nom": "mandat revoquer", "aide": "retire un mandat (les lignes cessent de s'appliquer, rien n'est effacé)",
     "args": [("id", {"type": int}), _PAROLE_REQ, ("--raison", {})], "fn": cmd_mandat_revoquer},
    {"nom": "mandat revoir", "aide": "revue mensuelle : le titulaire maintient un mandat actif",
     "args": [("id", {"type": int}), _PAROLE_REQ, ("--remarque", {})], "fn": cmd_mandat_revoir},
    {"nom": "mandat lister", "aide": "mandats actifs et proposés (--tous : toute l'histoire) ; signale les revues dues",
     "args": [("--tous", {"action": "store_true"})], "fn": cmd_mandat_lister},
    {"nom": "mandat suggestions",
     "aide": "chiffres du registre par discussion × personne × sujet (aucune règle fixe : jugement de l'agent)",
     "args": [], "fn": cmd_mandat_suggestions},
    {"nom": "urgence lister", "aide": "règles d'urgence en vigueur",
     "args": [("--tous", {"action": "store_true"})], "fn": cmd_urgence_lister},
    {"nom": "urgence poser", "aide": "pose une règle d'urgence (parole vérifiée)",
     "args": [("--type", {"required": True, "choices": ("personne", "mot", "changement")}),
              ("--personne", {}), ("--motif", {}),
              ("--effet", {"choices": ("reveil_immediat", "point_suivant", "ignorer"), "default": "reveil_immediat"}),
              _PAROLE_REQ], "fn": cmd_urgence_poser},
    {"nom": "urgence retirer", "aide": "retire une règle d'urgence (parole vérifiée)",
     "args": [("id", {"type": int}), _PAROLE_REQ], "fn": cmd_urgence_retirer},
    {"nom": "auto suspendre", "aide": "coupe tout envoi automatique (interrupteur général)",
     "args": [_PAROLE], "fn": cmd_auto_suspendre},
    {"nom": "auto reprendre", "aide": "rétablit les envois automatiques (parole vérifiée)",
     "args": [_PAROLE_REQ], "fn": cmd_auto_reprendre},
    {"nom": "auto etat", "aide": "interrupteur, phase, mandats actifs", "args": [], "fn": cmd_auto_etat},
    {"nom": "reveil entrants", "aide": "réveil `message_entrant` (phase d'adoption) : etat | activer | desactiver "
                                      "(activer/désactiver : parole vérifiée)",
     "args": [("action", {"choices": ("activer", "desactiver", "etat")}),
              ("--parole", {"help": "la parole du titulaire : « fil N msg M » (exigée pour activer et désactiver)"})],
     "fn": cmd_reveil_entrants},
    {"nom": "phase voir", "aide": "phase en cours (adoption|croisiere) et comptes rendus qu'elle entraîne",
     "args": [], "fn": cmd_phase_voir},
    {"nom": "phase poser", "aide": "change la phase (parole vérifiée)",
     "args": [("phase", {"choices": ("adoption", "croisiere")}), _PAROLE_REQ], "fn": cmd_phase_poser},
]
