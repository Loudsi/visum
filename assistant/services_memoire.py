"""Services de mémoire : personnes, dossiers, journal, leçons, notes, décisions, liens, sujets.

Toute écriture passe par `depot.*` dans `depot.transaction`. Une parole (« fil N msg M ») est vérifiée
AVANT d'ouvrir la transaction (la vérification peut appeler le pont de contrôle et écrire elle-même).
"""
import re
from .connecteurs import registre
from datetime import datetime

from .erreurs import ErreurUsage
from .noyau import depot, noms, temps

try:
    from . import compat
except ImportError:
    compat = None

SOURCES_FAIT = ("dit_titulaire", "referentiel", "observe", "deduit", "suppose")
SYSTEMES_LIEN_FIXES = ("bridge", "tracker", "forge", "web", "fichier")
TYPE_LIEN_DEFAUT = {"bridge": "fil", "tracker": "ticket", "forge": "depot",
                    "web": "url", "fichier": "chemin"}
TABLES_PORTEE = ("personne", "dossier", "sujet", "message", "canal")
SEUIL_RECHERCHE = 0.6


# ---------------------------------------------------------------- aides pures
def p(iso):
    """UTC ISO -> ISO local, None toléré."""
    return temps.heure_locale(iso) if iso else None


def apercu(texte, n=300):
    t = re.sub(r"\s+", " ", texte or "").strip()
    return t if len(t) <= n else t[: n - 1].rstrip() + "…"


def parse_portee(texte):
    """« personne:3 » -> ("personne", 3). Lève ErreurUsage si illisible."""
    m = re.fullmatch(r"\s*([a-z_]+)\s*[:#/]\s*(\d+)\s*", texte or "")
    if not m or m.group(1) not in TABLES_PORTEE:
        raise ErreurUsage("portée illisible « %s » : attendu <%s>:<id>" % (texte, "|".join(TABLES_PORTEE)))
    return m.group(1), int(m.group(2))


def parse_instant(texte, defaut_heure=9):
    """« 2026-10-20 » (jour local, 9h) ou ISO complet -> UTC ISO. Lève ErreurUsage."""
    t = (texte or "").strip()
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t):
            d = temps.localiser(datetime.strptime(t, "%Y-%m-%d").replace(hour=defaut_heure))
            return temps.vers_utc_iso(d)
        return temps.vers_utc_iso(temps.analyser(t))
    except ValueError:
        raise ErreurUsage("date illisible « %s » (attendu AAAA-MM-JJ ou ISO)" % texte)


def cle_lien(systeme, type_):
    if not type_ and compat is not None and systeme in compat.SYSTEMES_LIEN_LEGACY:
        return "ticket"
    return type_ or TYPE_LIEN_DEFAUT.get(systeme) or ("message" if systeme in registre.noms() else "ref")


def systemes_lien():
    """Les systèmes qu'un lien peut désigner : les connecteurs connus, puis les autres."""
    legacy = compat.SYSTEMES_LIEN_LEGACY if compat is not None else ()
    return registre.noms() + SYSTEMES_LIEN_FIXES + legacy


def _colonne_projet(con):
    cols = {r[1] for r in con.execute("PRAGMA table_info(sujet)").fetchall()}
    if "projet_tracker" in cols:
        return "projet_tracker"
    if compat is not None and compat.COLONNE_PROJET_LEGACY in cols:
        return compat.COLONNE_PROJET_LEGACY
    return "projet_tracker"


def exiger_systeme_lien(systeme):
    if systeme not in systemes_lien():
        raise ErreurUsage("système inconnu « %s » (attendu %s)" % (systeme, "|".join(systemes_lien())))
    return systeme


# ---------------------------------------------------------------- aides base
def _parole(con, ctx, reference, requise=False):
    """parole_id ; `requise` : exige une parole vérifiée (module paroles du lot S2, importé paresseusement)."""
    if not reference and not requise:
        return None
    from . import paroles
    return paroles.exiger(con, ctx, reference, verifier=True)


SEUIL_RESOLUTION = 0.8


def decider_resolution(scores, seuil=SEUIL_RESOLUTION):
    """Décision pure de résolution d'une référence floue. `scores` : [(id, score)].
    -> ("unique", id) | ("ambigu", [ids triés par score]) | ("aucun", [])."""
    bons = sorted(((i, s) for i, s in scores if s >= seuil), key=lambda x: (-x[1], x[0]))
    if not bons:
        return "aucun", []
    if len(bons) == 1:
        return "unique", bons[0][0]
    return "ambigu", [i for i, _ in bons]


def scorer_personnes(con, texte):
    """[{id, slug, nom, score, via, fonction, organisation, confiance, derniere_interaction}] : meilleur score du texte
    contre le nom, les alias et le slug de chaque personne (tous scores, non triés)."""
    alias = {}
    for a in depot.tous(con, "SELECT personne_id, alias FROM personne_alias"):
        alias.setdefault(a["personne_id"], []).append(a["alias"])
    out = []
    for pe in depot.tous(con, "SELECT * FROM v_index"):
        meilleur, via = noms.proximite(texte, pe["nom"]), pe["nom"]
        for cand in alias.get(pe["personne_id"], []) + [pe["slug"].replace("-", " ")]:
            s = noms.proximite(texte, cand)
            if s > meilleur:
                meilleur, via = s, cand
        out.append({"id": pe["personne_id"], "slug": pe["slug"], "nom": pe["nom"], "score": meilleur, "via": via,
                    "fonction": pe["fonction"], "organisation": pe["organisation"], "confiance": pe["confiance"],
                    "derniere_interaction": pe["derniere_interaction"]})
    return out


def resoudre_personne(con, ref, ctx=None, exact=False):
    """Personne par id numérique, slug exact, sinon alias/nom : un seul résultat de score >= 0,8 est pris (avertissement
    « résolu depuis … » si `ctx`), plusieurs sont refusés en listant les candidats. ErreurUsage sinon."""
    ref = str(ref).strip()
    if ref.isdigit():
        r = depot.un(con, "SELECT * FROM personne WHERE id=?", (int(ref),))
    else:
        r = depot.un(con, "SELECT * FROM personne WHERE slug=?", (ref,)) or \
            depot.un(con, "SELECT * FROM personne WHERE slug=?", (noms.slug(ref),))
    if r is not None:
        return r
    if ref.isdigit() or not noms.normaliser(ref):
        raise ErreurUsage("personne introuvable : %s (essayer `personne chercher`)" % ref)
    cands = {c["id"]: c for c in scorer_personnes(con, ref)}
    verdict, valeur = decider_resolution([(i, c["score"]) for i, c in cands.items()])
    if exact and verdict == "unique" and cands[valeur]["score"] < 1.0:
        # écriture : jamais sur une correspondance approchée (un fait sur la mauvaise personne coûte plus qu'un refus)
        raise ErreurUsage("« %s » ressemble à #%s %s [%s] mais l'écriture exige l'id, le slug ou le nom exact"
                          % (ref, valeur, cands[valeur]["nom"], cands[valeur]["slug"]))
    if verdict == "unique":
        r = depot.un(con, "SELECT * FROM personne WHERE id=?", (valeur,))
        if ctx is not None:
            ctx.avertir("résolu depuis « %s » : #%s %s (%s)" % (ref, r["id"], r["nom"], r["slug"]))
        return r
    if verdict == "ambigu":
        raise ErreurUsage("« %s » désigne plusieurs personnes : %s (préciser l'id ou le slug)" % (
            ref, " ; ".join("#%s %s [%s] (%.2f)" % (i, cands[i]["nom"], cands[i]["slug"], cands[i]["score"])
                            for i in valeur)))
    raise ErreurUsage("personne introuvable : %s (essayer `personne chercher`)" % ref)


def trouver_personne(con, ref, ctx=None):
    """Alias de `resoudre_personne` (nom historique)."""
    return resoudre_personne(con, ref, ctx)


def trouver(con, table, ident, nom=None):
    try:
        i = int(ident)
    except (TypeError, ValueError):
        raise ErreurUsage("%s : identifiant numérique attendu, reçu « %s »" % (nom or table, ident))
    r = depot.un(con, "SELECT * FROM %s WHERE id=?" % table, (i,))
    if r is None:
        raise ErreurUsage("%s #%s introuvable" % (nom or table, i))
    return r


def trouver_sujet(con, ref):
    ref = str(ref).strip()
    r = depot.un(con, "SELECT * FROM sujet WHERE id=?", (int(ref),)) if ref.isdigit() else \
        depot.un(con, "SELECT * FROM sujet WHERE slug=?", (ref,))
    if r is None:
        raise ErreurUsage("sujet introuvable : %s (voir `sujet lister`)" % ref)
    return r


def libelle_objet(con, table, ident):
    """Un nom lisible pour (table, id), pour les liens et les portées."""
    champ = {"personne": "nom", "dossier": "titre", "sujet": "libelle", "message": "objet", "canal": "titre"}.get(table)
    if not champ:
        return None
    r = depot.un(con, "SELECT %s AS l FROM %s WHERE id=?" % (champ, table), (ident,))
    return r["l"] if r else None


def _parole_ligne(con, parole_id):
    if not parole_id:
        return None
    r = depot.un(con, "SELECT canal_fil, canal_msg, statut_verif, source, ref_externe FROM parole WHERE id=?", (parole_id,))
    from . import paroles
    return paroles.libelle(r)


# ---------------------------------------------------------------- fiche personne
def _fusionnee_dans(con, personne):
    """Lot N13 : {id, slug, nom} de la personne qui a absorbé celle-ci, sinon None."""
    cible = personne.get("fusionnee_dans_id")
    return depot.un(con, "SELECT id, slug, nom FROM personne WHERE id=?", (cible,)) if cible else None


def fiche_personne(con, personne, historique=True):
    pid = personne["id"]
    faits = depot.tous(con, "SELECT * FROM fait_personne WHERE personne_id=? ORDER BY attribut, id", (pid,))

    def fait(f):
        return {"id": f["id"], "attribut": f["attribut"], "valeur": f["valeur"], "source": f["source"],
                "preuve": f["preuve"], "parole": _parole_ligne(con, f["parole_id"]),
                "du": p(f["valide_du"]), "au": p(f["valide_au"])}

    confs = depot.tous(con, "SELECT * FROM confiance WHERE personne_id=? ORDER BY id", (pid,))

    def conf(c):
        return {"niveau": c["niveau"], "raison": c["raison"], "source": c["source"],
                "parole": _parole_ligne(con, c["parole_id"]), "du": p(c["valide_du"]), "au": p(c["valide_au"])}

    rel = depot.tous(con, """SELECT r.*, a.nom AS de_nom, b.nom AS vers_nom FROM relation r
        JOIN personne a ON a.id=r.de_personne_id JOIN personne b ON b.id=r.vers_personne_id
        WHERE (r.de_personne_id=? OR r.vers_personne_id=?) AND r.valide_au IS NULL""", (pid, pid))
    derniere = depot.un(con, "SELECT le FROM v_derniere_interaction WHERE personne_id=?", (pid,))
    fiche = {
        "id": pid, "slug": personne["slug"], "nom": personne["nom"], "nature": personne["nature"],
        "categorie": personne["categorie"], "est_titulaire": bool(personne["est_titulaire"]),
        "archivee": bool(personne["archive_le"]),
        "fusionnee_dans": _fusionnee_dans(con, personne),
        "alias": [a["alias"] for a in depot.tous(con, "SELECT alias FROM personne_alias WHERE personne_id=? ORDER BY id", (pid,))],
        "identites": [{"systeme": i["systeme"], "type": i["type"], "valeur": i["valeur"]} for i in depot.tous(
            con, "SELECT * FROM identite WHERE personne_id=? AND valide_au IS NULL", (pid,))],
        "faits_en_cours": [fait(f) for f in faits if f["valide_au"] is None],
        "confiance": next((conf(c) for c in reversed(confs) if c["valide_au"] is None), None),
        "relations": [{"de": r["de_nom"], "vers": r["vers_nom"], "type": r["type"], "source": r["source"]} for r in rel],
        "sujets": [{"slug": s["slug"], "libelle": s["libelle"], "role": s["role"]} for s in depot.tous(
            con, """SELECT s.slug, s.libelle, ps.role FROM personne_sujet ps JOIN sujet s ON s.id=ps.sujet_id
            WHERE ps.personne_id=? AND ps.valide_au IS NULL""", (pid,))],
        "notes": [{"id": n["id"], "texte": n["texte"], "auteur": n["auteur"], "du": p(n["valide_du"])} for n in depot.tous(
            con, "SELECT * FROM note WHERE objet_table='personne' AND objet_id=? AND valide_au IS NULL ORDER BY id", (pid,))],
        "derniere_interaction": p(derniere["le"]) if derniere else None,
    }
    if historique:
        fiche["faits_historique"] = [fait(f) for f in faits if f["valide_au"] is not None]
        fiche["confiance_historique"] = [conf(c) for c in confs if c["valide_au"] is not None]
    return fiche


# ---------------------------------------------------------------- personne
def personne_chercher(con, args, ctx):
    texte = args["texte"]
    if not noms.normaliser(texte):
        raise ErreurUsage("texte de recherche vide")
    out = []
    for c in scorer_personnes(con, texte):
        if c["score"] >= SEUIL_RECHERCHE:
            c["derniere_interaction"] = p(c["derniere_interaction"])
            out.append(c)
    out.sort(key=lambda x: (-x["score"], x["nom"]))
    return {"requete": texte, "resultats": out[: args.get("limite") or 10]}


def personne_voir(con, args, ctx):
    return fiche_personne(con, resoudre_personne(con, args["ref"], ctx))


def personne_ajouter(con, args, ctx):
    nom = (args["nom"] or "").strip()
    if not noms.normaliser(nom):
        raise ErreurUsage("nom vide")
    slug = args.get("slug") or noms.slug(nom)
    if depot.un(con, "SELECT id FROM personne WHERE slug=?", (slug,)):
        raise ErreurUsage("le slug « %s » existe déjà (`personne voir %s`)" % (slug, slug))
    for pe in depot.tous(con, "SELECT personne_id, nom FROM v_index"):
        if noms.proximite(nom, pe["nom"]) >= 0.85:
            ctx.avertir("ressemble à la personne #%s « %s » : doublon possible" % (pe["personne_id"], pe["nom"]))
    maintenant = ctx.maintenant()
    with depot.transaction(con):
        pid = depot.inserer(con, "personne", {
            "slug": slug, "nom": nom, "nature": args.get("nature") or "humain",
            "categorie": args.get("categorie")}, par=ctx.par, tracer=True)
        depot.inserer(con, "personne_alias", {
            "personne_id": pid, "alias": nom, "alias_normalise": noms.normaliser(nom), "origine": "signature"},
            par=ctx.par)
        depot.versionner(con, "confiance", {"personne_id": pid},
                         {"niveau": "a_qualifier", "raison": "nouvelle personne", "source": "suppose",
                          "parole_id": None}, le=maintenant, par=ctx.par)
    return {"id": pid, "slug": slug, "nom": nom}


def personne_alias(con, args, ctx):
    pe = resoudre_personne(con, args["ref"], ctx, exact=True)
    alias = (args["alias"] or "").strip()
    norm = noms.normaliser(alias)
    if not norm:
        raise ErreurUsage("alias vide")
    origine = args.get("origine") or "dictee"
    parole_id = _parole(con, ctx, args.get("parole"), requise=(origine == "correction_titulaire"))
    with depot.transaction(con):
        if depot.un(con, "SELECT id FROM personne_alias WHERE personne_id=? AND alias_normalise=?", (pe["id"], norm)):
            return {"personne": pe["slug"], "alias": alias, "cree": False}
        aid = depot.inserer(con, "personne_alias", {
            "personne_id": pe["id"], "alias": alias, "alias_normalise": norm, "origine": origine,
            "parole_id": parole_id}, par=ctx.par, parole_id=parole_id, tracer=True)
    autres = [x for x in depot.tous(con, "SELECT p.slug FROM personne_alias a JOIN personne p ON p.id=a.personne_id "
                                    "WHERE a.alias_normalise=? AND a.personne_id<>?", (norm, pe["id"]))]
    if autres:
        ctx.avertir("cet alias désigne aussi : %s" % ", ".join(x["slug"] for x in autres))
    return {"personne": pe["slug"], "alias": alias, "id": aid, "cree": True}


def personne_fait(con, args, ctx):
    pe = resoudre_personne(con, args["ref"], ctx, exact=True)
    source = args["source"]
    parole_id = _parole(con, ctx, args.get("parole"), requise=(source == "dit_titulaire"))
    with depot.transaction(con):
        fid, cree = depot.versionner(con, "fait_personne", {"personne_id": pe["id"], "attribut": args["attribut"]},
                                     {"valeur": args["valeur"], "source": source, "preuve": args.get("preuve"),
                                      "parole_id": parole_id}, le=ctx.maintenant(), par=ctx.par, parole_id=parole_id)
    return {"personne": pe["slug"], "fait": fid, "attribut": args["attribut"], "valeur": args["valeur"],
            "nouvelle_version": cree}


def personne_sujet_lier(con, args, ctx):
    """Relie une personne à un sujet (`personne_sujet`, versionnée, historisée) ou retire le lien (`--retirer`).
    Écriture exacte : la personne par id, slug ou nom exact ; le sujet par slug ou id."""
    pe = resoudre_personne(con, args["ref"], ctx, exact=True)
    su = trouver_sujet(con, args["sujet"])
    source = args.get("source") or "suppose"
    parole_id = _parole(con, ctx, args.get("parole"), requise=(source == "dit_titulaire"))
    with depot.transaction(con):
        courant = depot.un(con, "SELECT * FROM personne_sujet WHERE personne_id=? AND sujet_id=? AND valide_au IS NULL "
                                "ORDER BY id DESC LIMIT 1", (pe["id"], su["id"]))
        if args.get("retirer"):
            if courant is None:
                return {"personne": pe["slug"], "sujet": su["slug"], "retire": False, "raison": "aucun lien en cours"}
            depot.clore(con, "personne_sujet", courant["id"], ctx.maintenant())
            depot.historiser(con, "personne_sujet", courant["id"], "retire", "en cours", "retiré", ctx.par, parole_id)
            return {"personne": pe["slug"], "sujet": su["slug"], "retire": True}
        lid, cree = depot.versionner(con, "personne_sujet", {"personne_id": pe["id"], "sujet_id": su["id"]},
                                     {"role": args.get("role"), "source": source}, le=ctx.maintenant(), par=ctx.par,
                                     parole_id=parole_id)
    return {"personne": pe["slug"], "sujet": su["slug"], "role": args.get("role"), "source": source,
            "id": lid, "cree": cree}


def personne_nature(con, args, ctx):
    """Nature d'une personne (humain, machine, liste) : lue par le filtre des réveils `message_entrant` (colonne
    `personne.nature`, pas un fait). Écriture exacte seulement : un automate mal classé coûte un réveil ou en rate un."""
    pe = resoudre_personne(con, args["ref"], ctx, exact=True)
    if pe["est_titulaire"]:
        raise ErreurUsage("Le titulaire n'est pas reclassable")
    with depot.transaction(con):
        champs = depot.modifier(con, "personne", pe["id"], {"nature": args["nature"]}, par=ctx.par)
    return {"personne": pe["id"], "slug": pe["slug"], "nature": args["nature"], "change": bool(champs)}


def personne_confiance(con, args, ctx):
    pe = resoudre_personne(con, args["ref"], ctx, exact=True)
    parole_id = _parole(con, ctx, args.get("parole"))
    with depot.transaction(con):
        cid, cree = depot.versionner(con, "confiance", {"personne_id": pe["id"]},
                                     {"niveau": args["niveau"], "raison": args.get("raison"),
                                      "source": "dit_titulaire" if parole_id else "suppose", "parole_id": parole_id},
                                     le=ctx.maintenant(), par=ctx.par, parole_id=parole_id)
    return {"personne": pe["slug"], "confiance": args["niveau"], "id": cid, "nouvelle_version": cree}


# ---------------------------------------------------------------- dossier
ETATS_DOSSIER = ("ouvert", "attente_titulaire", "attente_tiers", "clos", "abandonne")


def resume_dossier(d):
    return {"id": d["id"], "titre": d["titre"], "etat": d["etat"], "echeance": p(d["echeance"]),
            "ne_jamais_relancer": bool(d["ne_jamais_relancer"]), "ouvert_le": p(d["ouvert_le"]),
            "clos_le": p(d["clos_le"])}


def fiche_dossier(con, d):
    did = d["id"]
    out = resume_dossier(d)
    sujet = depot.un(con, "SELECT slug, libelle, perimetre FROM sujet WHERE id=?", (d["sujet_id"],)) if d["sujet_id"] else None
    out["sujet"] = sujet
    out["etats"] = [{"etat": e["etat"], "le": p(e["le"]), "par": e["par"], "raison": e["raison"]}
                    for e in depot.tous(con, "SELECT * FROM dossier_etat WHERE dossier_id=? ORDER BY id", (did,))]
    out["personnes"] = depot.tous(con, """SELECT pe.id, pe.slug, pe.nom, dp.role FROM dossier_personne dp
        JOIN personne pe ON pe.id=dp.personne_id WHERE dp.dossier_id=?""", (did,))
    out["liens"] = [{"systeme": l["systeme"], "type": l["type"], "valeur": l["valeur"], "libelle": l["libelle"]}
                    for l in depot.tous(con, "SELECT * FROM lien WHERE objet_table='dossier' AND objet_id=?", (did,))]
    out["messages"] = [{"id": m["id"], "recu_paris": p(m["recu_le"]), "auteur": m["auteur_nom"], "objet": m["objet"],
                        "statut": m["statut"]} for m in depot.tous(
        con, "SELECT * FROM message WHERE dossier_id=? ORDER BY recu_le DESC LIMIT 10", (did,))]
    out["notes"] = [{"texte": n["texte"], "auteur": n["auteur"], "du": p(n["valide_du"])} for n in depot.tous(
        con, "SELECT * FROM note WHERE objet_table='dossier' AND objet_id=? AND valide_au IS NULL", (did,))]
    return out


def dossier_ouvrir(con, args, ctx):
    titre = (args["titre"] or "").strip()
    if not titre:
        raise ErreurUsage("titre vide")
    sujet = trouver_sujet(con, args["sujet"]) if args.get("sujet") else None
    personnes = [resoudre_personne(con, r, ctx) for r in (args.get("personne") or [])]
    echeance = parse_instant(args["echeance"]) if args.get("echeance") else None
    maintenant = ctx.maintenant()
    with depot.transaction(con):
        did = depot.inserer(con, "dossier", {
            "titre": titre, "sujet_id": sujet["id"] if sujet else None, "etat": "ouvert", "echeance": echeance,
            "ne_jamais_relancer": 1 if args.get("ne_jamais_relancer") else 0, "ouvert_le": maintenant},
            par=ctx.par, tracer=True)
        depot.ajouter_etat(con, "dossier_etat", "dossier_id", did, "ouvert", par=ctx.par, raison="ouverture", le=maintenant)
        for pe in personnes:
            depot.inserer(con, "dossier_personne", {"dossier_id": did, "personne_id": pe["id"]})
    return {"id": did, "titre": titre}


def dossier_voir(con, args, ctx):
    return fiche_dossier(con, trouver(con, "dossier", args["id"]))


def dossier_etat(con, args, ctx):
    d = trouver(con, "dossier", args["id"])
    etat = args["etat"]
    parole_id = _parole(con, ctx, args.get("parole"))
    maintenant = ctx.maintenant()
    with depot.transaction(con):
        if d["etat"] != etat:
            depot.ajouter_etat(con, "dossier_etat", "dossier_id", d["id"], etat, par=ctx.par,
                               raison=args.get("raison"), parole_id=parole_id, le=maintenant)
            depot.modifier(con, "dossier", d["id"], {"clos_le": maintenant if etat in ("clos", "abandonne") else None},
                           par=ctx.par, parole_id=parole_id)
    return {"id": d["id"], "avant": d["etat"], "etat": etat}


def dossier_lister(con, args, ctx):
    cond, params = [], []
    if args.get("etat"):
        cond.append("etat=?")
        params.append(args["etat"])
    elif not args.get("tous"):
        cond.append("etat NOT IN ('clos','abandonne')")
    lignes = depot.tous(con, "SELECT * FROM dossier %s ORDER BY COALESCE(echeance,'9999'), id LIMIT ?" % (
        "WHERE " + " AND ".join(cond) if cond else ""), params + [args.get("limite") or 50])
    return {"dossiers": [resume_dossier(d) for d in lignes]}


def _lier(con, ctx, table, ident, args):
    systeme = exiger_systeme_lien(args["systeme"])
    with depot.transaction(con):
        return depot.lier(con, table, ident, systeme, cle_lien(systeme, args.get("type")), args["valeur"],
                          args.get("libelle"))


def dossier_lier(con, args, ctx):
    d = trouver(con, "dossier", args["id"])
    lid = _lier(con, ctx, "dossier", d["id"], args)
    return {"dossier": d["id"], "lien": lid, "systeme": args["systeme"], "valeur": args["valeur"]}


# ---------------------------------------------------------------- journal, leçons, notes, décisions
TYPES_JOURNAL = ("interaction", "correction", "lecon", "operation", "audit")
CATEGORIES_LECON = ("outil", "tri", "ton", "fuseau", "verification", "pattern")


def journal_ajouter(con, args, ctx):
    titre = (args["titre"] or "").strip()
    if not titre:
        raise ErreurUsage("titre vide")
    pe = resoudre_personne(con, args["personne"], ctx) if args.get("personne") else None
    doss = trouver(con, "dossier", args["dossier"]) if args.get("dossier") else None
    suj = trouver_sujet(con, args["sujet"]) if args.get("sujet") else None
    msg = trouver(con, "message", args["message"]) if args.get("message") else None
    parole_id = _parole(con, ctx, args.get("parole"))
    le = parse_instant(args["le"]) if args.get("le") else ctx.maintenant()
    with depot.transaction(con):
        jid = depot.inserer(con, "journal", {
            "le": le, "type": args.get("type") or "operation", "titre": titre, "texte": args.get("texte"),
            "personne_id": pe["id"] if pe else None, "dossier_id": doss["id"] if doss else None,
            "sujet_id": suj["id"] if suj else None, "message_id": msg["id"] if msg else None,
            "parole_id": parole_id, "ticket": args.get("ticket")}, par=ctx.par)
    return {"id": jid, "le": p(le)}


def journal_lister(con, args, ctx):
    cond, params = [], []
    if args.get("personne"):
        pe = resoudre_personne(con, args["personne"], ctx)
        cond.append("(j.personne_id=? OR j.id IN (SELECT journal_id FROM journal_personne WHERE personne_id=?))")
        params += [pe["id"], pe["id"]]
    if args.get("dossier"):
        cond.append("j.dossier_id=?")
        params.append(int(args["dossier"]))
    if args.get("type"):
        cond.append("j.type=?")
        params.append(args["type"])
    sql = "SELECT j.* FROM journal j %s ORDER BY j.le DESC, j.id DESC LIMIT ?" % ("WHERE " + " AND ".join(cond) if cond else "")
    return {"entrees": [{"id": j["id"], "le": p(j["le"]), "type": j["type"], "titre": j["titre"], "texte": j["texte"],
                         "ticket": j["ticket"], "personne_id": j["personne_id"], "dossier_id": j["dossier_id"]}
                        for j in depot.tous(con, sql, params + [args.get("limite") or 20])]}


def lecon_ajouter(con, args, ctx):
    texte = (args["texte"] or "").strip()
    if not texte:
        raise ErreurUsage("texte vide")
    parole_id = _parole(con, ctx, args.get("parole"))
    if args.get("journal"):
        trouver(con, "journal", args["journal"])
    with depot.transaction(con):
        lid = depot.inserer(con, "lecon", {
            "texte": texte, "categorie": args.get("categorie") or "pattern",
            "journal_id": int(args["journal"]) if args.get("journal") else None, "parole_id": parole_id}, par=ctx.par)
    return {"id": lid}


def lecon_lister(con, args, ctx):
    cond, params = [], []
    if not args.get("toutes"):
        cond.append("statut='active'")
    if args.get("categorie"):
        cond.append("categorie=?")
        params.append(args["categorie"])
    lignes = depot.tous(con, "SELECT * FROM lecon %s ORDER BY id DESC LIMIT ?" % (
        "WHERE " + " AND ".join(cond) if cond else ""), params + [args.get("limite") or 50])
    return {"lecons": [{"id": l["id"], "categorie": l["categorie"], "texte": l["texte"], "statut": l["statut"],
                        "le": p(l["cree_le"])} for l in lignes]}


def note_ajouter(con, args, ctx):
    table, ident = parse_portee(args["sur"])
    trouver(con, table, ident)
    texte = (args["texte"] or "").strip()
    if not texte:
        raise ErreurUsage("texte vide")
    auteur = args.get("auteur") or "assistant"
    parole_id = _parole(con, ctx, args.get("parole"), requise=(auteur == "titulaire"))
    with depot.transaction(con):
        nid = depot.inserer(con, "note", {
            "objet_table": table, "objet_id": ident, "texte": texte, "auteur": auteur, "source": args.get("source"),
            "parole_id": parole_id, "valide_du": ctx.maintenant()}, par=ctx.par, parole_id=parole_id)
    return {"id": nid, "sur": "%s:%d" % (table, ident)}


def note_lister(con, args, ctx):
    ou, p = ["1=1"], []
    if args.get("sur"):
        table, ident = parse_portee(args["sur"])
        ou.append("objet_table=? AND objet_id=?")
        p += [table, ident]
    if not args.get("tous"):
        ou.append("valide_au IS NULL")
    lignes = depot.tous(con, "SELECT id, objet_table, objet_id, texte, auteur, source, valide_du, valide_au "
                             "FROM note WHERE %s ORDER BY id DESC LIMIT ?" % " AND ".join(ou), p + [args.get("limite", 30)])
    for x in lignes:
        x["texte"] = apercu(x["texte"], 300)
        x["valide_du"], x["valide_au"] = temps.heure_locale(x["valide_du"]), (temps.heure_locale(x["valide_au"]) if x["valide_au"] else None)
    return {"notes": lignes}


def note_retirer(con, args, ctx):
    """Ferme une note (rien n'est effacé : valide_au + historique). La parole du titulaire est exigée : une note
    est un savoir de la base, la retirer est une correction."""
    n = depot.un(con, "SELECT * FROM note WHERE id=?", (args["id"],))
    if n is None:
        raise ErreurUsage("note #%s introuvable" % args["id"])
    if n["valide_au"] is not None:
        return {"id": n["id"], "deja_retiree": True}
    parole_id = _parole(con, ctx, args.get("parole"), requise=True)
    with depot.transaction(con):
        depot.clore(con, "note", n["id"], ctx.maintenant())
        depot.historiser(con, "note", n["id"], "retiree", "en cours",
                         "retirée : %s" % (args.get("raison") or "(sans raison)"), ctx.par, parole_id)
    return {"id": n["id"], "sur": "%s:%d" % (n["objet_table"], n["objet_id"]), "retiree": True}


def decision_noter(con, args, ctx):
    texte = (args["texte"] or "").strip()
    if not texte:
        raise ErreurUsage("texte vide")
    table = ident = None
    if args.get("portee"):
        table, ident = parse_portee(args["portee"])
        trouver(con, table, ident)
    parole_id = _parole(con, ctx, args.get("parole"), requise=True)
    ligne = depot.un(con, "SELECT dite_le FROM parole WHERE id=?", (parole_id,)) or {}
    with depot.transaction(con):
        did = depot.inserer(con, "decision", {
            "texte": texte, "categorie": args.get("categorie") or "conduite", "portee_table": table,
            "portee_id": ident, "parole_id": parole_id, "ticket": args.get("ticket"),
            "dite_le": ligne.get("dite_le") or ctx.maintenant(), "valide_du": ctx.maintenant()},
            par=ctx.par, parole_id=parole_id, tracer=True)
    return {"id": did, "parole": _parole_ligne(con, parole_id)}


def lignes_decisions(con, filtres=None):
    """Décisions en cours ; `filtres` : liste de (table, id) — rend celles de cette portée et les générales."""
    lignes = depot.tous(con, "SELECT * FROM decision WHERE valide_au IS NULL ORDER BY id DESC")
    if filtres is not None:
        permis = set(filtres)
        lignes = [d for d in lignes if d["portee_table"] is None or (d["portee_table"], d["portee_id"]) in permis]
    return [{"id": d["id"], "texte": d["texte"], "categorie": d["categorie"],
             "portee": ("%s:%s" % (d["portee_table"], d["portee_id"])) if d["portee_table"] else None,
             "dite_le": p(d["dite_le"]), "parole": _parole_ligne(con, d["parole_id"]), "ticket": d["ticket"]}
            for d in lignes]


def decision_lister(con, args, ctx):
    filtres = None
    if args.get("portee"):
        filtres = [parse_portee(args["portee"])]
    return {"decisions": lignes_decisions(con, filtres)}


# ---------------------------------------------------------------- liens, sujets
def lien_chercher(con, args, ctx):
    systeme, valeur = exiger_systeme_lien(args["systeme"]), (args["valeur"] or "").strip()
    if not valeur:
        raise ErreurUsage("valeur vide")
    liens = depot.tous(con, "SELECT * FROM lien WHERE systeme=? AND (valeur=? OR valeur LIKE ? ESCAPE '\\') ORDER BY id",
                       (systeme, valeur, "%" + valeur.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"))
    out = []
    for l in liens:
        out.append({"lien": l["id"], "valeur": l["valeur"], "type": l["type"], "libelle": l["libelle"],
                    "objet": "%s:%s" % (l["objet_table"], l["objet_id"]),
                    "objet_libelle": libelle_objet(con, l["objet_table"], l["objet_id"])})
    complements = {}
    for l in liens:
        if l["objet_table"] == "dossier":
            complements.setdefault("messages", []).extend(
                {"id": m["id"], "recu_paris": p(m["recu_le"]), "objet": m["objet"], "statut": m["statut"]}
                for m in depot.tous(con, "SELECT id, recu_le, objet, statut FROM message WHERE dossier_id=? ORDER BY recu_le DESC LIMIT 10",
                                    (l["objet_id"],)))
            complements.setdefault("journal", []).extend(
                {"id": j["id"], "le": p(j["le"]), "titre": j["titre"]}
                for j in depot.tous(con, "SELECT id, le, titre FROM journal WHERE dossier_id=? ORDER BY le DESC LIMIT 10",
                                    (l["objet_id"],)))
    if systeme == "tracker" or (compat is not None and systeme in compat.SYSTEMES_LIEN_LEGACY):
        complements.setdefault("journal", []).extend(
            {"id": j["id"], "le": p(j["le"]), "titre": j["titre"]}
            for j in depot.tous(con, "SELECT id, le, titre FROM journal WHERE ticket=? ORDER BY le DESC LIMIT 10", (valeur,)))
    return {"systeme": systeme, "valeur": valeur, "liens": out, **complements}


def sujet_lister(con, args, ctx):
    cond, params = [], []
    if args.get("perimetre"):
        cond.append("s.perimetre=?")
        params.append(args["perimetre"])
    col_projet = _colonne_projet(con)
    lignes = depot.tous(con, """SELECT s.*, d.nom AS depot_nom FROM sujet s LEFT JOIN depot d ON d.id=s.depot_id %s
        ORDER BY s.slug""" % ("WHERE " + " AND ".join(cond) if cond else ""), params)
    return {"sujets": [{"id": s["id"], "slug": s["slug"], "libelle": s["libelle"], "perimetre": s["perimetre"],
                        "depot": s["depot_nom"], "projet_tracker": s[col_projet], "mots_cles": s["mots_cles"]}
                       for s in lignes]}


def sujet_poser(con, args, ctx):
    slug = noms.slug(args["slug"])
    if not slug:
        raise ErreurUsage("slug vide")
    depot_id = None
    if args.get("depot"):
        d = depot.un(con, "SELECT id FROM depot WHERE nom=?", (args["depot"],))
        if d is None:
            raise ErreurUsage("dépôt inconnu : %s" % args["depot"])
        depot_id = d["id"]
    col_projet = _colonne_projet(con)
    champs = {k: v for k, v in (("libelle", args.get("libelle")), ("perimetre", args.get("perimetre")),
                                (col_projet, args.get("projet")), ("mots_cles", args.get("mots_cles")),
                                ("depot_id", depot_id)) if v is not None}
    existant = depot.un(con, "SELECT * FROM sujet WHERE slug=?", (slug,))
    with depot.transaction(con):
        if existant:
            changes = depot.modifier(con, "sujet", existant["id"], champs, par=ctx.par) if champs else []
            return {"id": existant["id"], "slug": slug, "cree": False, "modifies": changes}
        if not champs.get("libelle"):
            raise ErreurUsage("--libelle est requis pour créer un sujet")
        sid = depot.inserer(con, "sujet", dict(champs, slug=slug), par=ctx.par, tracer=True)
    return {"id": sid, "slug": slug, "cree": True}


# ---------------------------------------------------------------- registre des commandes
_PAROLE = ("--parole", {"help": "« fil N msg M » : la parole du titulaire (vérifiée via le canal de contrôle)"})
_LIMITE = ("--limite", {"type": int, "default": 20})

COMMANDES = [
    {"nom": "personne chercher", "aide": "recherche approchée (noms, alias, phonétique)",
     "args": [("texte", {"help": "nom, alias ou fragment dicté"}), ("--limite", {"type": int, "default": 10})],
     "fn": personne_chercher},
    {"nom": "personne voir", "aide": "fiche complète : faits (en cours et historique), confiance, relations, notes",
     "args": [("ref", {"help": "id ou slug"})], "fn": personne_voir},
    {"nom": "personne ajouter", "aide": "crée une personne (confiance « à qualifier »)",
     "args": [("nom", {}), ("--slug", {}), ("--nature", {"choices": ("humain", "machine", "liste")}),
              ("--categorie", {})], "fn": personne_ajouter},
    {"nom": "personne alias", "aide": "ajoute un alias (dictée, correction du titulaire…)",
     "args": [("ref", {}), ("alias", {}),
              ("--origine", {"choices": ("dictee", "annuaire", "signature", "correction_titulaire", "import")}), _PAROLE],
     "fn": personne_alias},
    {"nom": "personne fait", "aide": "nouvelle version d'un fait (dit_titulaire exige une parole)",
     "args": [("ref", {}), ("--attribut", {"required": True}), ("--valeur", {"required": True}),
              ("--source", {"required": True, "choices": SOURCES_FAIT}), ("--preuve", {}), _PAROLE],
     "fn": personne_fait},
    {"nom": "personne sujet", "aide": "relie une personne à un sujet (ou --retirer) ; historisé",
     "args": [("ref", {}), ("sujet", {"help": "slug ou id du sujet"}), ("--role", {}),
              ("--source", {"choices": SOURCES_FAIT, "default": "suppose"}), ("--retirer", {"action": "store_true"}),
              _PAROLE], "fn": personne_sujet_lier},
    {"nom": "personne nature", "aide": "nature (humain|machine|liste) : colonne lue par le filtre des réveils ; un automate = machine",
     "args": [("ref", {}), ("--nature", {"required": True, "choices": ("humain", "machine", "liste")})],
     "fn": personne_nature},
    {"nom": "personne confiance", "aide": "niveau de confiance (nouvelle version)",
     "args": [("ref", {}), ("--niveau", {"required": True, "choices": ("a_qualifier", "moyenne", "haute")}),
              ("--raison", {"required": True}), _PAROLE], "fn": personne_confiance},
    {"nom": "note lister", "aide": "notes (en cours par défaut ; --tous : retirées comprises)",
     "args": [("--sur", {"help": "table:id (ex. personne:27)"}), ("--tous", {"action": "store_true"}),
              ("--limite", {"type": int, "default": 30})], "fn": note_lister},
    {"nom": "note retirer", "aide": "ferme une note fausse ou périmée (parole du titulaire exigée ; rien n'est effacé)",
     "args": [("id", {"type": int}), ("--raison", {}), _PAROLE], "fn": note_retirer},
    {"nom": "dossier ouvrir", "aide": "ouvre un dossier",
     "args": [("titre", {}), ("--sujet", {"help": "slug ou id"}), ("--echeance", {"help": "AAAA-MM-JJ ou ISO"}),
              ("--personne", {"action": "append", "help": "id ou slug, répétable"}),
              ("--ne-jamais-relancer", {"action": "store_true"})], "fn": dossier_ouvrir},
    {"nom": "dossier voir", "aide": "dossier, états, personnes, liens, messages récents",
     "args": [("id", {})], "fn": dossier_voir},
    {"nom": "dossier etat", "aide": "change l'état d'un dossier (journal d'états)",
     "args": [("id", {}), ("--etat", {"required": True, "choices": ETATS_DOSSIER}), ("--raison", {}), _PAROLE],
     "fn": dossier_etat},
    {"nom": "dossier lister", "aide": "dossiers non clos (ou --tous / --etat)",
     "args": [("--etat", {"choices": ETATS_DOSSIER}), ("--tous", {"action": "store_true"}),
              ("--limite", {"type": int, "default": 50})], "fn": dossier_lister},
    {"nom": "dossier lier", "aide": "lie un dossier à un objet externe (ticket tracker, canal de contrôle…)",
     "args": [("id", {}), ("systeme", {"help": "|".join(systemes_lien())}), ("valeur", {}), ("--type", {}),
              ("--libelle", {})], "fn": dossier_lier},
    {"nom": "journal ajouter", "aide": "ajoute une entrée au journal",
     "args": [("titre", {}), ("--type", {"choices": TYPES_JOURNAL}), ("--texte", {}), ("--personne", {}),
              ("--dossier", {}), ("--sujet", {}), ("--message", {}), ("--ticket", {}), ("--le", {"help": "AAAA-MM-JJ ou ISO"}),
              _PAROLE], "fn": journal_ajouter},
    {"nom": "journal lister", "aide": "entrées récentes du journal",
     "args": [("--personne", {}), ("--dossier", {}), ("--type", {"choices": TYPES_JOURNAL}), _LIMITE],
     "fn": journal_lister},
    {"nom": "lecon ajouter", "aide": "note une leçon apprise",
     "args": [("texte", {}), ("--categorie", {"choices": CATEGORIES_LECON}), ("--journal", {}), _PAROLE],
     "fn": lecon_ajouter},
    {"nom": "lecon lister", "aide": "leçons actives (--toutes : avec les obsolètes)",
     "args": [("--categorie", {"choices": CATEGORIES_LECON}), ("--toutes", {"action": "store_true"}),
              ("--limite", {"type": int, "default": 50})], "fn": lecon_lister},
    {"nom": "note ajouter", "aide": "note sur une personne, un dossier, un sujet, un message ou un canal",
     "args": [("sur", {"help": "<table>:<id>, ex. personne:3"}), ("texte", {}),
              ("--auteur", {"choices": ("assistant", "titulaire")}), ("--source", {}), _PAROLE], "fn": note_ajouter},
    {"nom": "decision noter", "aide": "consigne une décision du titulaire (parole vérifiée obligatoire)",
     "args": [("texte", {}), ("--categorie", {"choices": ("conduite", "organisation", "outil", "relation")}),
              ("--portee", {"help": "<table>:<id>"}), ("--ticket", {}), ("--parole", {"required": True})],
     "fn": decision_noter},
    {"nom": "decision lister", "aide": "décisions en cours",
     "args": [("--portee", {"help": "<table>:<id> : celles de cette portée et les générales"})],
     "fn": decision_lister},
    {"nom": "lien chercher", "aide": "tout ce qui touche un objet externe (ex. tracker PROJET-42)",
     "args": [("systeme", {"help": "|".join(systemes_lien())}), ("valeur", {})], "fn": lien_chercher},
    {"nom": "sujet lister", "aide": "sujets connus et leur périmètre",
     "args": [("--perimetre", {"choices": ("assistant", "agent_de_projet", "titulaire_seul", "ne_pas_traiter")})],
     "fn": sujet_lister},
    {"nom": "sujet poser", "aide": "crée ou met à jour un sujet",
     "args": [("slug", {}), ("--libelle", {}),
              ("--perimetre", {"choices": ("assistant", "agent_de_projet", "titulaire_seul", "ne_pas_traiter")}),
              ("--depot", {"help": "nom du dépôt"}), ("--projet", {"help": "projet du tracker"}),
              ("--mots-cles", {})], "fn": sujet_poser},
]
