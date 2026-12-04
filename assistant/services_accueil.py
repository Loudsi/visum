"""Commande d'accueil (lot N6) : `assistant accueil [--court]`.

Une session d'assistant neuve part de la base seule : tout ce qu'elle doit lire en entrée, tiré de la base, sans fichier
(hors le rôle en quelques lignes, fixe, qui renvoie à README.md et guides/ASSISTANT_PERSONNEL.md). Lecture pure.
Aucun nom en dur : le titulaire est nommé par son compte (`/me`, réglage `titulaire_nom` posé par la collecte).
"""
from datetime import timedelta

from . import i18n, services_memoire as mem
from .noyau import depot, preflight as pfl, temps

p = mem.p

TITULAIRE_DEFAUT = "le titulaire"    # nom inconnu : la collecte le lit sur le compte (`/me`) et le pose en réglage


def titulaire(con):
    """Nom du titulaire du compte, tel que la collecte l'a lu sur `/me` (réglage `titulaire_nom`) ; jamais une constante."""
    return (depot.reglage(con, "titulaire_nom") or "").strip() or i18n.t("accueil.titulaire_defaut")


def role(nom):
    """Le rôle en quelques lignes, au nom du titulaire (pur)."""
    return [i18n.t("accueil.role.%d" % i, nom=nom) for i in range(1, 12)]


def preflight_lignes():
    """Rappel du flux pre-flight dans la langue active."""
    return [i18n.t("accueil.preflight.%d" % i) for i in range(1, 9)]


def phrases_envoi():
    return {k: i18n.t("accueil.envoi.%s" % k) for k in ("auto", "proposition", "jamais")}


def phrases_marque():
    return {k: i18n.t("accueil.marque.%s" % k) for k in ("marquee", "ninja")}


PREFLIGHT = preflight_lignes()
PHRASE_ENVOI = phrases_envoi()
PHRASE_MARQUE = phrases_marque()


def phrase_ligne(l):
    """Une ligne de matrice en langage clair (pur). l : dict avec canal, canal_type, personne, groupe, sujet, envoi, marque."""
    where = []
    if l.get("canal"):
        where.append(i18n.t("accueil.ligne.canal", canal=l["canal"]))
    elif l.get("canal_type"):
        where.append(i18n.t("accueil.ligne.canal_type", canal_type=l["canal_type"]))
    if l.get("personne"):
        where.append(i18n.t("accueil.ligne.personne", personne=l["personne"]))
    elif l.get("groupe"):
        where.append(i18n.t("accueil.ligne.groupe", groupe=l["groupe"]))
    if l.get("sujet"):
        where.append(i18n.t("accueil.ligne.sujet", sujet=l["sujet"]))
    cadre = " ".join(where) or i18n.t("accueil.ligne.partout")
    pe, pm = phrases_envoi(), phrases_marque()
    return "%s : %s, %s" % (cadre, pe.get(l["envoi"], l["envoi"]), pm.get(l["marque"], l["marque"]))


def _mandats(con, maintenant):
    sortie = []
    for m in depot.tous(con, "SELECT * FROM mandat WHERE etat='actif' AND (expire_le IS NULL OR expire_le>?) ORDER BY id",
                        (maintenant,)):
        lignes = depot.tous(con, """SELECT r.envoi, r.marque, r.canal_type, c.titre AS canal, pe.nom AS personne,
            g.slug AS groupe, s.libelle AS sujet FROM regle_mode r LEFT JOIN canal c ON c.id=r.canal_id
            LEFT JOIN personne pe ON pe.id=r.personne_id LEFT JOIN groupe g ON g.id=r.groupe_id
            LEFT JOIN sujet s ON s.id=r.sujet_id WHERE r.mandat_id=? ORDER BY r.id""", (m["id"],))
        sortie.append({"id": m["id"], "titre": m["titre"], "origine": m["origine"], "supervision": m["supervision"],
                       "engagement": i18n.t("accueil.engagement_oui") if m["engagement"] else i18n.t("accueil.engagement_non"),
                       "expire_paris": p(m["expire_le"]), "regles": [phrase_ligne(l) for l in lignes]})
    return sortie


def _a_traiter(con):
    lignes = depot.tous(con, "SELECT urgence, COUNT(*) AS n FROM message WHERE statut IN ('nouveau','a_lire','a_repondre','propose') "
                             "GROUP BY urgence")
    n = {l["urgence"]: l["n"] for l in lignes}
    return {"immediate": n.get("immediate", 0), "point": n.get("point", 0), "aucune": n.get("aucune", 0),
            "total": sum(n.values()), "voir": "`assistant a-traiter`"}


def _personnes_cles(con, maintenant, limite):
    depuis = temps.vers_utc_iso(temps.analyser(maintenant) - timedelta(days=14))
    rows = depot.tous(con, """SELECT * FROM v_index WHERE nom IS NOT NULL AND (dossiers_ouverts>0 OR a_repondre>0
        OR derniere_interaction>=?) AND personne_id NOT IN (SELECT id FROM personne WHERE est_titulaire=1) ORDER BY dossiers_ouverts DESC, a_repondre DESC,
        derniere_interaction DESC LIMIT ?""", (depuis, limite))
    return [{"nom": r["nom"], "slug": r["slug"], "fonction": r["fonction"], "organisation": r["organisation"],
             "confiance": r["confiance"] or "a_qualifier", "dossiers_ouverts": r["dossiers_ouverts"],
             "a_repondre": r["a_repondre"], "derniere_interaction": p(r["derniere_interaction"])} for r in rows]


def ligne_recherche(con, ctx):
    from . import services_recherche
    return services_recherche.ligne_etat(con, ctx)


def ligne_essai_tire(con, maintenant):
    from . import services_tire
    return services_tire.etat_essai(con, maintenant)


def ligne_apprentissage(con, ctx, court=False):
    from . import services_apprentissage
    return services_apprentissage.bloc_proactif(con, ctx, seulement_si_du=False, court=court)


def cmd_accueil(con, args, ctx):
    court = bool(args.get("court"))
    maintenant = ctx.maintenant()
    reveils = depot.tous(con, "SELECT * FROM reveil WHERE suite IS NULL ORDER BY id")
    incertains = depot.tous(con, "SELECT id, type, le, canal_id, message_id FROM envoi WHERE simule=0 AND http IS NULL AND "
                                 "ref_message IS NULL ORDER BY id")
    decisions = [d for d in depot.tous(con, "SELECT * FROM decision WHERE valide_au IS NULL AND categorie IN "
                                            "('conduite','organisation','outil') ORDER BY id")]
    lecons = depot.tous(con, "SELECT id, categorie, texte FROM lecon WHERE statut='active' ORDER BY id")
    styles = depot.un(con, "SELECT COUNT(*) AS n FROM style_titulaire WHERE statut='propose' AND valide_au IS NULL")["n"]
    urgence = depot.tous(con, """SELECT r.type, r.motif, r.effet, pe.nom AS personne FROM regle_urgence r
        LEFT JOIN personne pe ON pe.id=r.personne_id WHERE r.valide_au IS NULL ORDER BY r.id""")
    texte_role = role(titulaire(con))
    sortie = {
        "titulaire": titulaire(con),
        "role": texte_role[:4] if court else texte_role,
        "phase": depot.reglage(con, "phase"),
        "interrupteur_auto": i18n.t("accueil.interrupteur_coupe") if depot.reglage(con, "auto_suspendu") == "1" else i18n.t("accueil.interrupteur_actif"),
        "mandats_actifs": _mandats(con, maintenant),
        "reveils_ouverts": [{"id": r["id"], "motif": r["motif"], "le": p(r["le"]), "pris_en_compte": bool(r["pris_en_compte_le"])}
                            for r in reveils],
        "a_traiter": _a_traiter(con),
        "styles_a_valider": styles,
        "envois_incertains": [{"envoi": e["id"], "type": e["type"], "le": p(e["le"]), "canal": e["canal_id"],
                               "message": e["message_id"]} for e in incertains],
        "recherche": ligne_recherche(con, ctx),
        "essai_reveil_tire": ligne_essai_tire(con, maintenant),
        "apprentissage": ligne_apprentissage(con, ctx, court=court),
        "preflight": preflight_lignes(),
        "rappel_engagement": pfl.RAPPEL_ENGAGEMENT,
    }
    if court:
        sortie.update({"decisions": len(decisions), "lecons_actives": len(lecons), "regles_urgence": len(urgence),
                       "personnes_cles": len(_personnes_cles(con, maintenant, 15)),
                       "suite": i18n.t("accueil.suite")})
        return sortie
    sortie.update({
        "decisions": [{"id": d["id"], "categorie": d["categorie"], "texte": d["texte"], "dite_le": p(d["dite_le"]),
                       "portee": ("%s:%s" % (d["portee_table"], d["portee_id"])) if d["portee_table"] else None} for d in decisions],
        "lecons_actives": [{"id": l["id"], "categorie": l["categorie"], "texte": l["texte"]} for l in lecons],
        "personnes_cles": _personnes_cles(con, maintenant, 15),
        "regles_urgence": [{"type": u["type"], "motif": u["motif"], "effet": u["effet"], "personne": u["personne"]} for u in urgence],
    })
    return sortie


COMMANDES = [
    {"nom": "accueil",
     "aide": "tout ce qu'une session neuve doit lire, tiré de la base (rôle, mandats, réveils, décisions, leçons, pre-flight)",
     "args": [("--court", {"action": "store_true", "help": "version courte : comptes plutôt que listes"})],
     "fn": cmd_accueil},
]
