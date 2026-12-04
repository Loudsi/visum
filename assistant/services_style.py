"""Style du titulaire (lot N5) : import des propositions d'analyse, validation par le titulaire, résolution.

Toute écriture passe par `depot.*` dans `depot.transaction`. Une ligne validée (`statut=valide`) est toujours
`source=dit_titulaire` avec une parole vérifiée (`paroles.exiger`, appelée AVANT d'ouvrir la transaction) : la base le
refuse aussi (CHECK). Un style qui n'est pas validé n'est jamais présenté comme validé (`validation` de `style resoudre`).
Lecture pour le pre-flight d'envoi : `resoudre_pour(con, personne_id, canal_id=…, sujet_id=…)`.
"""
import json
import re

from . import paroles
from .erreurs import ErreurUsage, Refus
from .noyau import depot, style
from .services_memoire import apercu, resoudre_personne, trouver, trouver_sujet
from .services_regles import trouver_groupe

TOUS = ("*", "tous", "tout", "defaut", "défaut", "default")

CLE = ("personne_id", "groupe_id", "canal_type", "canal_id", "sujet_id")
VALEURS = style.CHAMPS_STYLE + ("confiance",)
_PAROLE = ("--parole", {"required": True, "help": "« fil N msg M » ou « notes <id> » : la parole du titulaire"})


# ---------------------------------------------------------------- aides pures
def normaliser_valeurs(prop):
    """Valeurs de colonnes (comparables) d'un dict de proposition : défauts 'inconnu' / 'faible', exemples en JSON."""
    v = {}
    for c in style.CHAMPS_ENUM:
        v[c] = prop.get(c) or "inconnu"
    for c in style.CHAMPS_TEXTE:
        t = prop.get(c)
        v[c] = t.strip() if isinstance(t, str) and t.strip() else None
    ex = style.lire_exemples(prop.get("exemples"))
    v["exemples"] = json.dumps(ex, ensure_ascii=False) if ex else None
    v["confiance"] = prop.get("confiance") or "faible"
    return v


def memes_valeurs(ligne, valeurs):
    return all(_texte(ligne.get(c)) == _texte(valeurs.get(c)) for c in VALEURS)


def _texte(x):
    return None if x in (None, "") else str(x)


def tutoiement_depuis_fait(valeur):
    """« tutoiement » / « vouvoiement » (faits de l'ancien apprentissage) -> tu|vous|variable|inconnu."""
    v = (valeur or "").lower()
    tu = re.search(r"\btu(toi\w*)?\b", v)
    vous = re.search(r"\bvou(s|voi\w*)\b", v)
    return "variable" if tu and vous else "tu" if tu else "vous" if vous else "inconnu"


def parse_corrections(liste):
    """['champ=valeur', …] -> dict ; exemples : JSON (« [..] ») ou séparés par « | ». ErreurUsage si illisible."""
    out = {}
    for item in liste or []:
        if "=" not in item:
            raise ErreurUsage("--corrige attend champ=valeur, reçu « %s »" % item)
        champ, val = item.split("=", 1)
        champ = champ.strip()
        if champ not in VALEURS:
            raise ErreurUsage("--corrige : champ « %s » inconnu (attendus : %s)" % (champ, ", ".join(VALEURS)))
        if champ == "exemples":
            try:
                val = json.loads(val) if val.strip().startswith("[") else [x.strip() for x in val.split("|") if x.strip()]
            except ValueError:
                raise ErreurUsage("--corrige exemples : JSON illisible")
        out[champ] = val
    return out


def texte_a_valider(nom, sujet_libelle, lignes):
    """Texte court d'une the owner control channel : un interlocuteur/sujet, ses lignes proposées et leurs exemples."""
    morceaux = []
    for l in lignes:
        etiquette = l["perimetre_canal"]
        champs = [x for x in (None if l["tutoiement"] == "inconnu" else l["tutoiement"],
                              None if l["registre"] == "inconnu" else l["registre"],
                              None if l["longueur"] == "inconnu" else "réponses " + l["longueur"],
                              None if l["emojis"] == "inconnu" else "emojis " + l["emojis"]) if x]
        if l.get("ouverture"):
            champs.append("ouverture « %s »" % l["ouverture"])
        if l.get("cloture"):
            champs.append("clôture « %s »" % l["cloture"])
        if l.get("notes"):
            champs.append(apercu(l["notes"], 120))
        ex = style.lire_exemples(l.get("exemples"))[:2]
        morceaux.append("[#%s %s] %s%s (confiance %s)" % (
            l["id"], etiquette, ", ".join(champs) or "rien de précis",
            (" ; ex. : " + " / ".join("« %s »" % apercu(e, 80) for e in ex)) if ex else "", l["confiance"]))
    return "Style avec %s (%s) : %s. Je valide, je corrige ou je refuse ?" % (nom, sujet_libelle, " | ".join(morceaux))


# ---------------------------------------------------------------- aides base
def _ou_cle(cle):
    return " AND ".join("%s IS ?" % c for c in CLE), [cle[c] for c in CLE]


def lignes_en_cours(con):
    return depot.tous(con, "SELECT * FROM style_titulaire WHERE valide_au IS NULL AND statut<>'refuse' ORDER BY id")


def contexte_depuis_base(con, personne_id, canal_id=None, canal_type=None, sujet_id=None):
    groupes = [r["groupe_id"] for r in depot.tous(
        con, "SELECT groupe_id FROM groupe_membre WHERE personne_id=? AND valide_au IS NULL", (personne_id,))]
    if canal_id is not None and not canal_type:
        c = depot.un(con, "SELECT type FROM canal WHERE id=?", (canal_id,))
        canal_type = c["type"] if c else None
    return {"personne_id": personne_id, "groupes": groupes, "canal_id": canal_id, "canal_type": canal_type,
            "sujet_id": sujet_id}


def resoudre_pour(con, personne_id, canal_id=None, canal_type=None, sujet_id=None):
    """Lecture pure pour le pre-flight : style applicable (module pur) à une personne / un canal / un sujet."""
    return style.resoudre_style(lignes_en_cours(con),
                                contexte_depuis_base(con, personne_id, canal_id, canal_type, sujet_id))


def trouver_canal(con, ref):
    """Canal par id, sinon par titre EXACT ; un doute (plusieurs titres identiques) est une erreur."""
    ref = str(ref).strip()
    if ref.isdigit():
        r = depot.un(con, "SELECT * FROM canal WHERE id=?", (int(ref),))
        if r is None:
            raise ErreurUsage("canal #%s introuvable" % ref)
        return r
    rs = depot.tous(con, "SELECT * FROM canal WHERE titre=?", (ref,))
    if not rs:
        raise ErreurUsage("canal « %s » : aucun titre exact (utiliser l'id)" % ref)
    if len(rs) > 1:
        raise ErreurUsage("canal « %s » : %d canaux portent ce titre (ids %s), utiliser l'id"
                          % (ref, len(rs), ", ".join(str(x["id"]) for x in rs)))
    return rs[0]


def _noms(con, l):
    """Libellés lisibles d'une ligne (jamais d'UUID : des slugs et des titres)."""
    pe = depot.un(con, "SELECT slug, nom FROM personne WHERE id=?", (l["personne_id"],)) if l["personne_id"] else None
    gr = depot.un(con, "SELECT slug FROM groupe WHERE id=?", (l["groupe_id"],)) if l["groupe_id"] else None
    su = depot.un(con, "SELECT slug, libelle FROM sujet WHERE id=?", (l["sujet_id"],)) if l["sujet_id"] else None
    ca = depot.un(con, "SELECT titre, type FROM canal WHERE id=?", (l["canal_id"],)) if l["canal_id"] else None
    return {"personne": pe["slug"] if pe else None, "personne_nom": pe["nom"] if pe else None,
            "groupe": gr["slug"] if gr else None, "sujet": su["slug"] if su else None,
            "canal": (ca["titre"] or "canal #%s" % l["canal_id"]) if ca else None,
            "canal_type": l["canal_type"] or (ca["type"] if ca else None)}


def resume(con, l):
    n = _noms(con, l)
    return {"id": l["id"], "statut": l["statut"], "source": l["source"], "confiance": l["confiance"],
            "personne": n["personne"] or n["groupe"], "sujet": n["sujet"] or "(tous)",
            "canal": n["canal"] or n["canal_type"] or "(tous)", "tutoiement": l["tutoiement"],
            "registre": l["registre"], "longueur": l["longueur"], "emojis": l["emojis"],
            "ouverture": l["ouverture"], "cloture": l["cloture"], "langue": l["langue"], "notes": l["notes"],
            "exemples": style.lire_exemples(l["exemples"]), "en_cours": l["valide_au"] is None,
            "parole_id": l["parole_id"], "remplace_id": l["remplace_id"]}


def proposer(con, ctx, cle, valeurs, source="observe"):
    """Pose une ligne `propose` pour un périmètre, sans jamais toucher une ligne validée. Rejouable.
    -> (action, id) avec action dans cree | nouvelle_version | inchange | inchange_valide | inchange_refuse."""
    ou, params = _ou_cle(cle)
    lignes = depot.tous(con, "SELECT * FROM style_titulaire WHERE %s ORDER BY id DESC" % ou, params)
    en_cours_p = next((l for l in lignes if l["valide_au"] is None and l["statut"] == "propose"), None)
    en_cours_v = next((l for l in lignes if l["valide_au"] is None and l["statut"] == "valide"), None)
    refusee = next((l for l in lignes if l["statut"] == "refuse"), None)
    if en_cours_p and memes_valeurs(en_cours_p, valeurs):
        return "inchange", en_cours_p["id"]
    if en_cours_v and memes_valeurs(en_cours_v, valeurs):
        return "inchange_valide", en_cours_v["id"]
    if refusee and memes_valeurs(refusee, valeurs):
        return "inchange_refuse", refusee["id"]
    remplace = None
    if en_cours_p:
        depot.modifier(con, "style_titulaire", en_cours_p["id"], {"valide_au": ctx.maintenant()}, par=ctx.par)
        remplace = en_cours_p["id"]
    elif en_cours_v:
        remplace = en_cours_v["id"]          # la ligne validée reste en vigueur jusqu'à la décision du titulaire
    ligne = dict(cle)
    ligne.update(valeurs)
    ligne.update({"source": source, "statut": "propose", "valide_du": ctx.maintenant(), "remplace_id": remplace})
    nid = depot.inserer(con, "style_titulaire", ligne, par=ctx.par, tracer=True)
    return ("nouvelle_version" if remplace else "cree"), nid


class _ASec(Exception):
    pass


# ---------------------------------------------------------------- commandes
def style_importer(con, args, ctx):
    try:
        with open(args["fichier"], encoding="utf-8") as f:
            props = json.load(f)
    except (OSError, ValueError) as e:
        raise ErreurUsage("fichier illisible (%s) : %s" % (args["fichier"], e))
    if not isinstance(props, list):
        raise ErreurUsage("le JSON doit être une liste de propositions")
    rapport = {"a_sec": bool(args.get("a_sec")), "total": len(props), "crees": [], "nouvelles_versions": [],
               "inchanges": [], "rejetes": []}
    vues = set()
    try:
        with depot.transaction(con):
            for i, prop in enumerate(props):
                ok, erreurs = style.valider_proposition(prop)
                if not ok:
                    rapport["rejetes"].append({"index": i, "personne": prop.get("personne") if isinstance(prop, dict)
                                               else None, "raisons": erreurs})
                    continue
                cle, raisons = {}, []
                cle["groupe_id"] = None
                if str(prop["personne"]).strip().lower() in TOUS:
                    # style par défaut du titulaire : « tout interlocuteur » (personne NULL), éventuellement un groupe
                    pe = {"slug": "*", "est_titulaire": 0}
                    cle["personne_id"] = None
                    if prop.get("groupe"):
                        try:
                            cle["groupe_id"] = trouver_groupe(con, prop["groupe"])["id"]
                            pe["slug"] = "groupe:%s" % prop["groupe"]
                        except ErreurUsage as e:
                            raisons.append(str(e))
                else:
                    try:
                        pe = resoudre_personne(con, prop["personne"], None, exact=True)
                        cle["personne_id"] = pe["id"]
                        if pe["est_titulaire"]:
                            raisons.append("la personne est le titulaire lui-même (style par défaut : personne « * »)")
                    except ErreurUsage as e:
                        raisons.append("personne : %s" % e)
                        pe = {"slug": None}
                cle.setdefault("personne_id", None)
                cle["canal_type"], cle["canal_id"], cle["sujet_id"] = prop.get("canal_type"), None, None
                if prop.get("canal") is not None:
                    try:
                        ca = trouver_canal(con, prop["canal"])
                        cle["canal_id"] = ca["id"]
                    except ErreurUsage as e:
                        raisons.append(str(e))
                if prop.get("sujet") is not None:
                    try:
                        if not isinstance(prop["sujet"], str):
                            raise ErreurUsage("sujet : le slug (texte) est attendu")
                        cle["sujet_id"] = trouver_sujet(con, prop["sujet"])["id"]
                    except ErreurUsage as e:
                        raisons.append(str(e))
                if not raisons:
                    empreinte = tuple(cle[c] for c in CLE)
                    if empreinte in vues:
                        raisons.append("même périmètre (personne/canal/sujet) qu'un élément précédent du fichier")
                    vues.add(empreinte)
                if raisons:
                    rapport["rejetes"].append({"index": i, "personne": prop["personne"], "raisons": raisons})
                    continue
                action, lid = proposer(con, ctx, cle, normaliser_valeurs(prop), "observe")
                entree = {"index": i, "id": lid, "personne": pe["slug"]}
                if action == "cree":
                    rapport["crees"].append(entree)
                elif action == "nouvelle_version":
                    rapport["nouvelles_versions"].append(entree)
                else:
                    entree["etat"] = action
                    rapport["inchanges"].append(entree)
            if args.get("a_sec"):
                raise _ASec()
    except _ASec:
        pass
    rapport["resume"] = "%d créée(s), %d nouvelle(s) version(s), %d inchangée(s), %d rejetée(s)%s" % (
        len(rapport["crees"]), len(rapport["nouvelles_versions"]), len(rapport["inchanges"]),
        len(rapport["rejetes"]), " (à sec : rien écrit)" if rapport["a_sec"] else "")
    return rapport


def _filtre_lister(con, args):
    cond, params = [], []
    if not args.get("toutes"):
        cond.append("valide_au IS NULL")
    if args.get("personne"):
        cond.append("personne_id=?")
        params.append(resoudre_personne(con, args["personne"], None)["id"])
    if args.get("statut"):
        cond.append("statut=?")
        params.append(args["statut"])
    if args.get("sujet"):
        cond.append("sujet_id=?")
        params.append(trouver_sujet(con, args["sujet"])["id"])
    return (" WHERE " + " AND ".join(cond)) if cond else "", params


def style_lister(con, args, ctx):
    ou, params = _filtre_lister(con, args)
    lignes = depot.tous(con, "SELECT * FROM style_titulaire%s ORDER BY id DESC LIMIT ?" % ou, params + [args["limite"]])
    return {"nombre": len(lignes), "lignes": [resume(con, l) for l in lignes]}


def style_voir(con, args, ctx):
    l = trouver(con, "style_titulaire", args["id"], "style")
    chaine, cur = [], l
    while cur and cur["remplace_id"] and len(chaine) < 20:
        cur = depot.un(con, "SELECT * FROM style_titulaire WHERE id=?", (cur["remplace_id"],))
        if cur:
            chaine.append({"id": cur["id"], "statut": cur["statut"], "en_cours": cur["valide_au"] is None})
    out = resume(con, l)
    out["valide_du"], out["valide_au"] = l["valide_du"], l["valide_au"]
    out["remplace_chaine"] = chaine
    if l["parole_id"]:
        out["parole"] = depot.un(con, "SELECT id, canal_fil, canal_msg, auteur, dite_le, statut_verif FROM parole "
                                      "WHERE id=?", (l["parole_id"],))
    out["historique"] = depot.tous(con, "SELECT champ, avant, apres, par, le FROM historique WHERE table_nom="
                                        "'style_titulaire' AND ligne_id=? ORDER BY id", (l["id"],))
    return out


def style_resoudre(con, args, ctx):
    pe = resoudre_personne(con, args["personne"], ctx)
    canal = trouver_canal(con, args["canal"]) if args.get("canal") else None
    if args.get("canal_type") and canal and canal["type"] != args["canal_type"]:
        raise ErreurUsage("--canal-type %s ne correspond pas au canal #%s (%s)" % (args["canal_type"], canal["id"],
                                                                                  canal["type"]))
    sujet = trouver_sujet(con, args["sujet"]) if args.get("sujet") else None
    r = resoudre_pour(con, pe["id"], canal["id"] if canal else None, args.get("canal_type"),
                      sujet["id"] if sujet else None)
    r["contexte"] = {"personne": pe["slug"], "canal": canal["titre"] if canal else None,
                     "canal_type": args.get("canal_type") or (canal["type"] if canal else None),
                     "sujet": sujet["slug"] if sujet else None}
    if r["validation"] != "valide":
        r["avertissement"] = ("style NON validé par le titulaire : à ne pas présenter comme tel" if r["validation"] ==
                              "non_validee" else "aucun style connu pour ce contexte")
    return r


def style_valider(con, args, ctx):
    l = trouver(con, "style_titulaire", args["id"], "style")
    if l["valide_au"] is not None or l["statut"] != "propose":
        raise ErreurUsage("style #%s : seule une proposition en cours peut être validée (statut %s%s)"
                          % (l["id"], l["statut"], ", close" if l["valide_au"] else ""))
    corr = parse_corrections(args.get("corrige"))
    if corr:
        fusion = {c: l[c] for c in VALEURS}
        if "exemples" not in corr:
            fusion["exemples"] = None       # les exemples de la proposition contredisent la règle corrigée (lot N9)
        fusion.update(corr)
        fusion["exemples"] = style.lire_exemples(fusion["exemples"])
        ok, erreurs = style.valider_proposition(dict(fusion, personne="x"))
        if not ok:
            raise ErreurUsage("corrections invalides : " + " ; ".join(erreurs))
    parole_id = paroles.exiger(con, ctx, args.get("parole"))       # avant toute écriture
    if not parole_id:
        from . import i18n
        raise Refus("parole_absente", i18n.t("refus.style.parole_absente"), i18n.t("regle.style_valide"))
    now = ctx.maintenant()
    ou, params = _ou_cle({c: l[c] for c in CLE})
    with depot.transaction(con):
        ancienne = depot.un(con, "SELECT * FROM style_titulaire WHERE %s AND statut='valide' AND valide_au IS NULL AND id<>?"
                            % ou, params + [l["id"]])
        if ancienne:
            depot.modifier(con, "style_titulaire", ancienne["id"], {"valide_au": now}, par=ctx.par, parole_id=parole_id)
        confiance = corr.get("confiance", "haute")
        if not corr:
            depot.modifier(con, "style_titulaire", l["id"], {
                "statut": "valide", "source": "dit_titulaire", "parole_id": parole_id, "confiance": confiance,
                "remplace_id": ancienne["id"] if ancienne else l["remplace_id"]},
                par=ctx.par, parole_id=parole_id)
            nid = l["id"]
        else:
            depot.modifier(con, "style_titulaire", l["id"], {"valide_au": now}, par=ctx.par, parole_id=parole_id)
            vals = normaliser_valeurs(dict(fusion, confiance=confiance))
            ligne = {c: l[c] for c in CLE}
            ligne.update(vals)
            ligne.update({"source": "dit_titulaire", "statut": "valide", "parole_id": parole_id, "valide_du": now,
                          "remplace_id": l["id"]})
            nid = depot.inserer(con, "style_titulaire", ligne, par=ctx.par, parole_id=parole_id, tracer=True)
    out = resume(con, depot.un(con, "SELECT * FROM style_titulaire WHERE id=?", (nid,)))
    out["version"] = "nouvelle version corrigée (ancienne proposition #%s close)" % l["id"] if corr else "validée telle quelle"
    return out


def style_refuser(con, args, ctx):
    l = trouver(con, "style_titulaire", args["id"], "style")
    if l["valide_au"] is not None or l["statut"] == "refuse":
        raise ErreurUsage("style #%s : déjà clos ou refusé" % l["id"])
    parole_id = paroles.exiger(con, ctx, args.get("parole"))
    with depot.transaction(con):
        depot.modifier(con, "style_titulaire", l["id"], {"statut": "refuse", "parole_id": parole_id,
                                                      "valide_au": ctx.maintenant()}, par=ctx.par, parole_id=parole_id)
    return {"id": l["id"], "statut": "refuse", "note": "un rejeu du même import ne la reproposera pas (valeurs identiques)"}


def style_a_valider(con, args, ctx):
    lignes = depot.tous(con, "SELECT * FROM style_titulaire WHERE statut='propose' AND valide_au IS NULL ORDER BY id")
    groupes = {}
    for l in lignes:
        n = _noms(con, l)
        l = dict(l, perimetre_canal=n["canal"] or n["canal_type"] or "tous canaux")
        groupes.setdefault((l["personne_id"], l["groupe_id"], l["sujet_id"]), []).append((l, n))
    sortie = []
    for (_, _, _), items in groupes.items():
        n = items[0][1]
        nom = n["personne_nom"] or n["groupe"] or "tout le monde"
        sujet = n["sujet"] or "tous sujets"
        sortie.append({"personne": n["personne"] or n["groupe"], "sujet": n["sujet"] or "(tous)",
                       "ids": [l["id"] for l, _ in items],
                       "texte": texte_a_valider(nom, sujet, [l for l, _ in items])})
    sortie = sortie[: args["limite"]] if args.get("limite") else sortie
    return {"nombre": len(sortie), "a_valider": sortie}


def style_amorcer(con, args, ctx):
    faits = depot.tous(con, """SELECT f.personne_id, f.attribut, f.valeur, f.source FROM fait_personne f
        JOIN personne p ON p.id=f.personne_id WHERE f.valide_au IS NULL AND p.est_titulaire=0 AND p.nature='humain' AND p.archive_le IS NULL
        AND f.attribut IN ('style_tutoiement','style_ton','style_moment') ORDER BY f.personne_id, f.id""")
    par_pers = {}
    for f in faits:
        par_pers.setdefault(f["personne_id"], {})[f["attribut"]] = f
    force = {"suppose": 0, "deduit": 1}          # la source la plus faible des faits ; sinon « observe »
    rapport = {"crees": [], "nouvelles_versions": [], "inchanges": [], "ignores": []}
    with depot.transaction(con):
        for pid, fs in par_pers.items():
            prop = {}
            if "style_tutoiement" in fs:
                prop["tutoiement"] = tutoiement_depuis_fait(fs["style_tutoiement"]["valeur"])
            notes = []
            if "style_ton" in fs:
                notes.append("ton : %s" % fs["style_ton"]["valeur"])
            if "style_moment" in fs:
                notes.append("moment : %s" % fs["style_moment"]["valeur"])
            if notes:
                prop["notes"] = apercu(" ; ".join(notes), style.MAX_TEXTE["notes"])
            prop["confiance"] = "faible"
            ok, _ = style.valider_proposition(dict(prop, personne="x"))
            slug = depot.un(con, "SELECT slug FROM personne WHERE id=?", (pid,))["slug"]
            if not ok:
                rapport["ignores"].append({"personne": slug, "raison": "rien d'exploitable dans les faits de style"})
                continue
            plus_faible = min((x["source"] for x in fs.values()), key=lambda s: force.get(s, 2))
            source = plus_faible if plus_faible in force else "observe"
            cle = {"personne_id": pid, "groupe_id": None, "canal_type": None, "canal_id": None, "sujet_id": None}
            action, lid = proposer(con, ctx, cle, normaliser_valeurs(prop), source)
            rapport["crees" if action == "cree" else "nouvelles_versions" if action == "nouvelle_version"
                    else "inchanges"].append({"id": lid, "personne": slug})
    rapport["resume"] = "%d créée(s), %d nouvelle(s) version(s), %d inchangée(s), %d ignorée(s)" % (
        len(rapport["crees"]), len(rapport["nouvelles_versions"]), len(rapport["inchanges"]), len(rapport["ignores"]))
    return rapport


COMMANDES = [
    {"nom": "style importer", "aide": "importe un JSON de propositions de style (lignes `propose`, source observe), rejouable",
     "args": [("--fichier", {"required": True}), ("--a-sec", {"action": "store_true", "help": "ne rien écrire"})],
     "fn": style_importer},
    {"nom": "style lister", "aide": "lignes de style en cours (--toutes : avec les closes)",
     "args": [("--personne", {}), ("--statut", {"choices": ("propose", "valide", "refuse")}), ("--sujet", {}),
              ("--toutes", {"action": "store_true"}), ("--limite", {"type": int, "default": 50})],
     "fn": style_lister},
    {"nom": "style voir", "aide": "une ligne de style, sa parole, ses versions et son historique",
     "args": [("id", {})], "fn": style_voir},
    {"nom": "style resoudre", "aide": "style applicable à une personne / un canal / un sujet (lecture pure, explique)",
     "args": [("--personne", {"required": True}), ("--canal", {"help": "id ou titre exact"}),
              ("--canal-type", {"choices": style.CANAL_TYPES}), ("--sujet", {"help": "slug"})],
     "fn": style_resoudre},
    {"nom": "style valider", "aide": "Le titulaire valide une proposition (parole vérifiée) ; --corrige champ=valeur : nouvelle version",
     "args": [("id", {}), _PAROLE, ("--corrige", {"action": "append", "help": "champ=valeur (répétable)"})],
     "fn": style_valider},
    {"nom": "style refuser", "aide": "Le titulaire refuse une proposition (parole vérifiée)",
     "args": [("id", {}), _PAROLE], "fn": style_refuser},
    {"nom": "style a-valider", "aide": "une ligne par interlocuteur/sujet à valider, texte prêt pour une the owner control channel",
     "args": [("--limite", {"type": int, "default": 0})], "fn": style_a_valider},
    {"nom": "style amorcer", "aide": "propositions faibles depuis les faits style_tutoiement/ton/moment des fiches, rejouable",
     "args": [], "fn": style_amorcer},
]
