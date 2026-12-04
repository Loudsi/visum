"""Agenda (lot N10) : les mêmes outils que pour les messages, côté agenda.

Demande du titulaire. Lectures pures : `agenda lister | conflits | en-attente | decisions | blocs`.
Écritures en base seulement : `agenda decision`, `agenda bloc lier | proposer-retrait`.
Écritures vers Microsoft 365 : `agenda repondre | creer | reunion | modifier | supprimer | bloc retirer`, avec les garde-fous
d'un envoi (`reunion` : une vraie réunion, invités explicites et lien Teams ; `creer` reste un bloc sans invité) :
canal pseudo `agenda` (type `agenda`), mode de la matrice (défaut codé : `jamais` pour ce qui engage le titulaire), PRE-FLIGHT (action
`agenda`, texte canonique lié par sha256, commentaire joint compris, une seule fois, 20 minutes), réservation d'envoi unique en
base AVANT l'appel (`envoi.type='agenda'`), jamais de rejeu après un résultat incertain, ligne `ecritures.log` (`agenda-*`, sans
contenu) et parole du titulaire. Règles pures : `noyau/agenda.py`, `regles.controler_agenda`.
"""
import sqlite3
from datetime import timedelta

from . import paroles, services_envoi as se, services_preflight as sp
from .connecteurs import base as base_connecteur, registre
from .erreurs import ErreurExterne, ErreurUsage, Refus
from .noyau import agenda as ag, texte as mise_en_forme
from .noyau import depot, noms, preflight as pfl, regles, temps
from .services_memoire import p

REPONSE_TITULAIRE_DE = {"accepter": "accepted", "decliner": "declined", "provisoire": "tentativelyAccepted"}


# ====================================================================== accès base

def canal_agenda(con, creer=False, systeme=None, compte_id=None, espace_id=None):
    """Canal `agenda` (type `agenda`) pour ce compte/système (défaut : premier canal agenda existant)."""
    if compte_id is not None:
        c = depot.un(con, "SELECT * FROM canal WHERE type='agenda' AND compte_id=? ORDER BY id LIMIT 1", (compte_id,))
    elif systeme is not None:
        c = depot.un(con, "SELECT * FROM canal WHERE type='agenda' AND systeme=? ORDER BY id LIMIT 1", (systeme,))
    else:
        c = depot.un(con, "SELECT * FROM canal WHERE type='agenda' ORDER BY id LIMIT 1")
    if c is None and creer:
        from .noyau import espaces as esp_pur
        sys_nom = systeme or registre.systeme()
        cid = depot.inserer(con, "canal", {
            "systeme": sys_nom, "type": "agenda", "ref_externe": "agenda", "titre": "Agenda",
            "compte_id": compte_id, "espace_id": espace_id, "outil": esp_pur.outil_de(sys_nom, "agenda"),
        }, par="code", tracer=True)
        c = depot.un(con, "SELECT * FROM canal WHERE id=?", (cid,))
    return c


def _chercher_en_base(con, ref):
    """Événement par id de la base, id Graph ou ical_uid ; None si absent (une série à plusieurs occurrences : refus qui liste
    les ids)."""
    ref = str(ref).strip()
    if ref.isdigit():
        r = depot.un(con, "SELECT * FROM evenement WHERE id=?", (int(ref),))
        if r:
            return r
    r = depot.un(con, "SELECT * FROM evenement WHERE ref_evenement=?", (ref,))
    if r:
        return r
    rs = depot.tous(con, "SELECT * FROM evenement WHERE ical_uid=? ORDER BY debut", (ref,))
    if len(rs) == 1:
        return rs[0]
    if len(rs) > 1:
        raise ErreurUsage("ical_uid « %s » : %d occurrences (ids %s), donner l'id de l'occurrence (ou --serie pour toute la "
                          "série)" % (ref[:20], len(rs), ", ".join(str(x["id"]) for x in rs)))
    return None


def importer_depuis_connecteur(con, ctx, evenements, now):
    """Verse en base des événements lus à la demande, comme la collecte mais SANS rien signaler (amorçage : ni
    message ni réveil). Rend le nombre d'événements versés."""
    from . import collecte
    lot = collecte._nouveau_lot(con, registre.systeme(), now, None)
    lot["adresses_titulaire"] = {a for a in (depot.reglage(con, "adresses_titulaire", "") or "").split(",") if a}
    vus = {}
    for ev in evenements:
        vus[ev["ref_evenement"]] = ev
    ancre, limite = ancre_lecture(con), fin_fenetre_collecte()
    with depot.transaction(con):
        for ev in vus.values():
            collecte._enregistrer_evenement(con, lot, ev, now, True, [])
            if ancre and ev.get("debut") and ev["debut"] < limite:      # dans la fenêtre : c'est la collecte qui le relit
                con.execute("UPDATE evenement SET vu_le=? WHERE ref_evenement=? AND vu_le>?", (ancre, ev["ref_evenement"], ancre))
    return len(vus)


def lire_a_la_demande(con, ctx, ref, conn=None):
    """Lit dans Graph (LECTURE SEULE) l'événement `ref` (id Graph ou ical_uid) ET les événements de son jour (pour que les
    conflits soient évalués), puis les verse en base. Rend le nombre d'événements versés. Lève ErreurUsage si Graph ne connaît pas
    `ref`, ErreurExterne si Graph est injoignable."""
    conn = conn or se._connecteur()
    try:
        evs = conn.lire_evenement(ref)
        if not evs:
            return 0
        tous = list(evs)
        for debut, fin in {ag.jour_de(e["debut"]) for e in evs if e.get("debut")}:
            voisins, _ = conn.lire_agenda(debut, fin)
            tous += voisins
    except base_connecteur.ErreurConnecteur as e:
        raise ErreurExterne("lecture de l'événement à la demande impossible : %s" % e)
    return importer_depuis_connecteur(con, ctx, tous, ctx.maintenant())


def trouver_evenement(con, ref, ctx=None):
    """Événement par id de la base, id Graph ou ical_uid. Avec `ctx` : un événement absent de la base, ou hors de la
    fenêtre de 14 jours de la collecte et pas lu depuis 5 minutes, est LU À LA DEMANDE dans Graph (lecture seule, jour entier
    pour les conflits) puis versé en base ; les contrôles qui suivent sont ceux de tout événement."""
    ligne = _chercher_en_base(con, ref)
    if ctx is not None and ag.a_relire(ligne, ctx.maintenant()):
        try:
            n = lire_a_la_demande(con, ctx, str(ref).strip())
        except ErreurExterne as e:
            if ligne is None:
                raise
            ctx.avertir("%s : la ligne en base, possiblement périmée (hors fenêtre de la collecte), est utilisée" % e)
        else:
            if n:
                ctx.avertir("événement hors de la fenêtre de la collecte (14 jours) lu à la demande dans Graph, lecture seule : "
                            "%d événement(s) du jour versé(s) en base" % n)
                ligne = _chercher_en_base(con, ref) or ligne
    if ligne is None:
        raise ErreurUsage("événement « %s » : aucun id, id Graph ni ical_uid, ni en base ni dans Graph (voir `agenda lister`)"
                          % str(ref)[:30])
    return ligne


def fin_fenetre_collecte():
    """Fin (UTC ISO) de la fenêtre de 14 jours que lit la collecte : au-delà, les événements sont lus à la demande."""
    return ag.fenetre_jours(depot.maintenant(), ag.JOURS_COLLECTE)[1]


def ancre_lecture(con):
    """Dernière lecture de l'agenda PAR LA COLLECTE : un événement lu à la demande au-delà de sa fenêtre ne la déplace pas
    (sinon tout l'agenda de la fenêtre serait tenu pour disparu entre deux passes)."""
    return depot.un(con, "SELECT MAX(vu_le) AS m FROM evenement WHERE debut<?", (fin_fenetre_collecte(),))["m"]


def evenements_fenetre(con, debut, fin, annules=False):
    """Événements vivants qui touchent [debut, fin[ (UTC ISO), par début."""
    lignes = depot.tous(con, "SELECT * FROM evenement WHERE debut<? AND fin>? ORDER BY debut, id", (fin, debut))
    lignes = ag.evenements_vivants(lignes, ancre_lecture(con), fin_fenetre_collecte())
    return lignes if annules else [e for e in lignes if not e["annule"]]


def liens_en_cours(con):
    return depot.tous(con, "SELECT * FROM agenda_lien WHERE retire_le IS NULL ORDER BY id")


def paires_liees(con):
    return [(l["bloc_evenement_id"], l["invitation_evenement_id"]) for l in liens_en_cours(con)]


def decisions_en_cours(con):
    return depot.tous(con, "SELECT * FROM reunion_decision WHERE valide_au IS NULL ORDER BY id")


class _Infos:
    """Cache d'une commande : fiches de personnes (catégorie, faits en cours), adresses du titulaire, index des noms."""

    def __init__(self, con):
        self.con, self.cache, self._noms = con, {}, None
        self.adresses_titulaire = {a for a in (depot.reglage(con, "adresses_titulaire", "") or "").lower().split(",") if a}

    def de(self, personne_id):
        if personne_id is None:
            return {"est_titulaire": False, "categorie": None, "faits": {}}
        if personne_id not in self.cache:
            pe = depot.un(self.con, "SELECT categorie, est_titulaire FROM personne WHERE id=?", (personne_id,)) or {}
            faits = {f["attribut"]: f["valeur"] for f in depot.tous(
                self.con, "SELECT attribut, valeur FROM fait_personne WHERE personne_id=? AND valide_au IS NULL",
                (personne_id,))}
            self.cache[personne_id] = {"est_titulaire": bool(pe.get("est_titulaire")), "categorie": pe.get("categorie"),
                                       "faits": faits}
        return self.cache[personne_id]

    def _index_noms(self):
        if self._noms is None:
            self._noms = {}
            for r in depot.tous(self.con, "SELECT id, nom FROM personne WHERE archive_le IS NULL"):
                self._noms.setdefault(noms.normaliser(r["nom"]), set()).add(r["id"])
            for r in depot.tous(self.con, "SELECT a.personne_id AS id, a.alias_normalise AS a FROM personne_alias a "
                                          "JOIN personne p ON p.id=a.personne_id WHERE p.archive_le IS NULL"):
                self._noms.setdefault(r["a"], set()).add(r["id"])
        return self._noms

    def resoudre(self, nom, mail, personne_id):
        """(personne_id|None, est_titulaire, comment). Les participants d'un événement ne sont pas rattachés à la collecte
        (jamais par le nom seul pour un mail) : on les retrouve ici, en LECTURE — adresse du titulaire, identité mail connue,
        sinon nom exact (indice, signalé « par le nom »)."""
        m = (mail or "").strip().lower()
        if m and m in self.adresses_titulaire:
            return None, True, "adresse du titulaire"
        if personne_id is not None:
            return personne_id, self.de(personne_id)["est_titulaire"], "fiche"
        if m:
            r = depot.un(self.con, "SELECT personne_id FROM identite WHERE type='mail' AND lower(valeur)=? AND valide_au IS NULL "
                                   "ORDER BY id DESC LIMIT 1", (m,))
            if r:
                return r["personne_id"], self.de(r["personne_id"])["est_titulaire"], "adresse mail"
        candidats = self._index_noms().get(noms.normaliser(nom)) if nom else None
        if candidats and len(candidats) == 1:
            pid = next(iter(candidats))
            return pid, self.de(pid)["est_titulaire"], "nom exact"
        return None, False, None


def presents(con, ev, infos=None):
    """Organisateur et participants d'un événement, avec rôle, réponse et étiquettes (direction, client…)."""
    infos = infos or _Infos(con)
    sortie, vus = [], set()

    def ajouter(nom, mail, personne_id, role, reponse):
        pid, est_titulaire, comment = infos.resoudre(nom, mail, personne_id)
        cle = ("p", pid) if pid is not None else ("l",) if est_titulaire else ("m", noms.normaliser(nom) or (mail or "").lower())
        if cle in vus:
            return
        vus.add(cle)
        i = infos.de(pid)
        et = ag.etiquettes_personne(i["categorie"], i["faits"])
        if comment == "nom exact" and et:
            et = [e + " (par le nom)" for e in et]
        sortie.append({"nom": nom or mail or "?", "personne_id": pid, "role": role, "reponse": reponse,
                       "est_titulaire": est_titulaire, "etiquettes": et, "rattache": comment})
    if ev.get("organisateur_nom") or ev.get("organisateur_id"):
        nom = ev.get("organisateur_nom")
        if ev.get("organisateur_id") and not nom:
            nom = (depot.un(con, "SELECT nom FROM personne WHERE id=?", (ev["organisateur_id"],)) or {}).get("nom")
        mail_orga = None
        ajouter(nom, mail_orga, ev.get("organisateur_id"), "organisateur", None)
    for part in depot.tous(con, "SELECT * FROM evenement_participant WHERE evenement_id=? ORDER BY id", (ev["id"],)):
        ajouter(part["nom"], part["mail"], part["personne_id"], part["role"] or "requis", part["reponse"])
    return sortie


def _resume_decision(d):
    return None if d is None else {"id": d["id"], "decision": d["decision"], "libelle": ag.LIBELLES_DECISION[d["decision"]],
                                   "source": d["source"], "raison": d["raison"], "depuis_paris": p(d["valide_du"]),
                                   "portee": "série" if d["cle"].startswith("serie:") else "cette occurrence"}


def resume_evenement(ev, decisions):
    res = {"id": ev["id"], "sujet": ev["sujet"], "debut_paris": p(ev["debut"]), "fin_paris": p(ev["fin"]),
           "toute_journee": bool(ev["toute_journee"]), "organisateur": ev["organisateur_nom"],
           "reponse_titulaire": ev["reponse_titulaire"], "montre_comme": ev["montre_comme"], "bloc": bool(ev["bloc"]),
           "annule": bool(ev["annule"]), "decision": _resume_decision(ag.decision_courante(ev, decisions))}
    if ev.get("agenda_nom"):
        res["agenda"] = ev["agenda_nom"]
    if ev.get("agenda_id"):
        res["agenda_id"] = ev["agenda_id"]
    return res


def _importants(lst):
    return ["%s (%s)" % (x["nom"], ", ".join(x["etiquettes"])) for x in ag.importantes(lst)]


def _avertir_couverture(con, ctx):
    """Dit d'où viennent les données : la collecte lit l'agenda en journée ouvrée seulement (14 jours devant)."""
    ancre = ancre_lecture(con)
    if not ancre:
        ctx.avertir("agenda jamais lu : aucune donnée (la collecte lit l'agenda en journée ouvrée)")
    elif temps.analyser(ctx.maintenant()) - temps.analyser(ancre) > timedelta(hours=6):
        ctx.avertir("agenda lu pour la dernière fois à %s (la collecte ne lit l'agenda qu'en journée ouvrée, 14 jours "
                    "devant) : données possiblement périmées" % p(ancre))


# ====================================================================== lectures

def cmd_lister(con, args, ctx):
    maintenant = ctx.maintenant()
    try:
        if args.get("du") or args.get("au"):
            debut, fin = ag.fenetre_dates(args.get("du") or temps.jour_local(maintenant), args.get("au") or args.get("du"))
        else:
            debut, fin = ag.fenetre_jours(maintenant, args.get("jours") or 7)
    except ValueError as e:
        raise ErreurUsage(str(e))
    if args.get("lire_source"):          # lecture seule, à la demande, au-delà de la fenêtre de la collecte
        if (temps.analyser(fin) - temps.analyser(debut)).days > 62:
            raise ErreurUsage("--lire-source : 62 jours au plus")
        try:
            evs_source, tronque = se._connecteur().lire_agenda(debut, fin)
        except base_connecteur.ErreurConnecteur as e:
            raise ErreurExterne("lecture de l'agenda à la demande impossible : %s" % e)
        n = importer_depuis_connecteur(con, ctx, evs_source, maintenant) if evs_source else 0
        ctx.avertir("fenêtre lue à la demande dans Graph (lecture seule) : %d événement(s) versé(s) en base%s"
                    % (n, " ; liste TRONQUÉE (plus de 500 événements)" if tronque else ""))
    evs = evenements_fenetre(con, debut, fin)
    decisions = decisions_en_cours(con)
    # Index espace/compte/outil pour enrichir la vue unifiée et filtrer
    espaces_map = {r["id"]: r for r in depot.tous(con, "SELECT * FROM espace")}
    comptes_map = {r["id"]: r for r in depot.tous(con, "SELECT * FROM compte")}
    canaux_map = {r["id"]: r for r in depot.tous(con, "SELECT * FROM canal WHERE type='agenda'")}
    pairs = ag.conflits(evs, paires_liees(con))
    en_conflit = {}
    for c in pairs:
        en_conflit.setdefault(c["a"]["id"], []).append(c["b"]["id"])
        en_conflit.setdefault(c["b"]["id"], []).append(c["a"]["id"])
    filtre_ag = (args.get("agenda") or "").strip().casefold()
    filtre_esp = (args.get("espace") or "").strip().casefold()
    filtre_cat = (args.get("categorie") or "").strip().casefold()
    filtre_cpt = (args.get("compte") or "").strip().casefold()
    filtre_out = (args.get("outil") or "").strip().casefold()
    filtre_con = (args.get("connecteur") or "").strip().casefold()
    lignes = []
    for e in evs:
        if args.get("sans_reponse") and (e["reponse_titulaire"] != "notResponded"):
            continue
        if args.get("conflits") and e["id"] not in en_conflit:
            continue
        esp_r = espaces_map.get(e.get("espace_id"))
        cpt_r = comptes_map.get(e.get("compte_id"))
        can_r = canaux_map.get(e.get("canal_id"))
        if filtre_ag:
            noms_e = {(e.get("agenda_nom") or "").casefold(), (e.get("agenda_id") or "").casefold(),
                      ((can_r or {}).get("titre") or "").casefold()}
            if filtre_ag not in noms_e:
                continue
        if filtre_esp:
            if not esp_r or filtre_esp not in {esp_r["slug"].casefold(), esp_r["nom"].casefold()}:
                continue
        if filtre_cat:
            if not esp_r or esp_r["categorie"].casefold() != filtre_cat:
                continue
        if filtre_cpt:
            if not cpt_r or filtre_cpt not in {cpt_r["slug"].casefold(), (cpt_r.get("identifiant") or "").casefold()}:
                continue
        if filtre_con:
            if not cpt_r or filtre_con not in {cpt_r["provider"].casefold(), cpt_r["slug"].casefold()}:
                continue
        if filtre_out:
            outil_e = ((can_r or {}).get("outil") or "").casefold()
            if outil_e != filtre_out:
                continue
        r = resume_evenement(e, decisions)
        if esp_r:
            r["espace"] = esp_r["slug"]
            r["categorie"] = esp_r["categorie"]
        if cpt_r:
            r["compte"] = cpt_r["slug"]
            r["connecteur"] = cpt_r["provider"]
        if can_r and can_r.get("outil"):
            r["outil"] = can_r["outil"]
        r["en_conflit_avec"] = en_conflit.get(e["id"], [])
        lignes.append(r)
    _avertir_couverture(con, ctx)
    return {"du_paris": p(debut), "au_paris": p(fin), "total": len(lignes), "conflits": len(pairs),
            "evenements": lignes,
            "lecture_pure": "heures locales ; `reponse_titulaire` = ce que le titulaire a répondu (notResponded = sans réponse)"}


def _conflit_rendu(c, decisions, infos, con):
    a, b = c["a"], c["b"]
    ra, rb = resume_evenement(a, decisions), resume_evenement(b, decisions)
    da, db = (ag.decision_du_titulaire(ag.decision_courante(x, decisions)) for x in (a, b))
    return {"debut_paris": p(c["debut"]), "fin_paris": p(c["fin"]), "minutes": c["minutes"],
            "evenements": [dict(ra, presents_importants=_importants(presents(con, a, infos))),
                           dict(rb, presents_importants=_importants(presents(con, b, infos)))],
            "tranche_par_titulaire": bool(da or db)}


def cmd_conflits(con, args, ctx):
    maintenant = ctx.maintenant()
    debut, fin = ag.fenetre_jours(maintenant, args.get("jours") or 14)
    evs = evenements_fenetre(con, debut, fin)
    decisions, infos = decisions_en_cours(con), _Infos(con)
    pairs = [c for c in ag.conflits(evs, paires_liees(con)) if c["fin"] > maintenant]
    rendus = [_conflit_rendu(c, decisions, infos, con) for c in pairs]
    _avertir_couverture(con, ctx)
    return {"du_paris": p(debut), "au_paris": p(fin), "total": len(rendus),
            "sans_decision_du_titulaire": sum(1 for r in rendus if not r["tranche_par_titulaire"]), "conflits": rendus,
            "regle": "chevauchement entre événements non annulés où le titulaire n'a pas décliné, hors showAs libre ; un tout-jour "
                     "ne compte que s'il bloque (occupé/absent) ; un bloc relié à son invitation n'est pas un conflit"}


def invitations_sans_reponse(con, maintenant, decalage_fin=None):
    """Invitations (hors organisateur, hors bloc, non annulées, à venir) sans réponse du titulaire, par date."""
    debut = maintenant
    fin = ag.fenetre_jours(maintenant, 3650)[1]
    return [e for e in evenements_fenetre(con, debut, fin)
            if e["reponse_titulaire"] == "notResponded" and not e["est_organisateur"] and not e["bloc"]]


def cmd_en_attente(con, args, ctx):
    maintenant = ctx.maintenant()
    evs = invitations_sans_reponse(con, maintenant)
    return {"total": len(evs), "invitations": rendre_invitations(con, evs, maintenant), **_note_couverture(con, ctx)}


def _note_couverture(con, ctx):
    _avertir_couverture(con, ctx)
    return {}


def rendre_invitations(con, evs, maintenant):
    decisions, infos = decisions_en_cours(con), _Infos(con)
    debut, fin = ag.fenetre_jours(maintenant, 3650)
    tous = evenements_fenetre(con, debut, fin)
    liees = paires_liees(con)
    sortie = []
    for e in evs:
        pr = presents(con, e, infos)
        autres = [c for c in ag.chevauchements_avec(e, tous) if frozenset((e["id"], c["evenement"]["id"])) not in
                  {frozenset(x) for x in liees}]
        blocs = depot.tous(con, """SELECT b.id, b.sujet, b.debut FROM agenda_lien l JOIN evenement b ON b.id=l.bloc_evenement_id
            WHERE l.invitation_evenement_id=? AND l.retire_le IS NULL""", (e["id"],))
        r = resume_evenement(e, decisions)
        r.update({"organisateur_etiquettes": next((x["etiquettes"] for x in pr if x["role"] == "organisateur"), []),
                  "presents": len(pr), "presents_importants": _importants(pr),
                  "en_conflit_avec": [{"id": c["evenement"]["id"], "sujet": c["evenement"]["sujet"],
                                       "reponse_titulaire": c["evenement"]["reponse_titulaire"], "minutes": c["minutes"]}
                                      for c in autres],
                  "blocs_lies": [{"id": b["id"], "sujet": b["sujet"], "debut_paris": p(b["debut"])} for b in blocs]})
        sortie.append(r)
    return sortie


def point_8h(con, maintenant):
    """Ce que `a-traiter --point 8h` ajoute (lecture pure) : les conflits du jour et des 2 jours suivants, et les invitations
    sans réponse, avec les personnes présentes importantes."""
    debut, fin = ag.fenetre_jours(maintenant, 3)
    evs = evenements_fenetre(con, debut, fin)
    decisions, infos = decisions_en_cours(con), _Infos(con)
    rendus = [_conflit_rendu(c, decisions, infos, con) for c in ag.conflits(evs, paires_liees(con)) if c["fin"] > maintenant]
    inv = invitations_sans_reponse(con, maintenant)
    return {"conflits": {"du_paris": p(debut), "au_paris": p(fin), "total": len(rendus),
                         "sans_decision_du_titulaire": sum(1 for r in rendus if not r["tranche_par_titulaire"]),
                         "liste": rendus},
            "invitations_sans_reponse": {"total": len(inv), "liste": rendre_invitations(con, inv, maintenant)}}


# ====================================================================== décisions

def _parole_pour(con, ctx, args, source):
    if source == "dit_titulaire":
        if not args.get("parole"):
            raise ErreurUsage("--source dit_titulaire exige --parole (« fil N msg M » ou « notes <id> » vérifiée)")
        return paroles.exiger(con, ctx, args["parole"])
    return None


def cmd_decision(con, args, ctx):
    ev = trouver_evenement(con, args["evenement"], ctx)
    source = args.get("source") or ("dit_titulaire" if args.get("parole") else "assistant")
    if source not in ("dit_titulaire", "assistant"):
        raise ErreurUsage("--source : dit_titulaire ou assistant")
    parole_id = _parole_pour(con, ctx, args, source)          # avant toute écriture
    try:
        cle = ag.cle_decision(ev, args.get("serie"))
    except ValueError as e:
        raise ErreurUsage(str(e))
    with depot.transaction(con):
        courant = depot.un(con, "SELECT * FROM reunion_decision WHERE cle=? AND valide_au IS NULL ORDER BY id DESC LIMIT 1", (cle,))
        if courant and courant["source"] == "dit_titulaire" and source != "dit_titulaire":
            raise Refus("decision_dite_par_titulaire", "la décision en cours (#%d) a été dite par le titulaire : une note de l'assistant ne "
                        "la remplace pas (--parole du titulaire pour la changer)" % courant["id"], "reunion_decision")
        valeurs = {"evenement_id": ev["id"], "ical_uid": ev["ical_uid"], "decision": args["decision"],
                   "raison": args.get("raison"), "source": source, "parole_id": parole_id}
        did, cree = depot.versionner(con, "reunion_decision", {"cle": cle}, valeurs, par=ctx.par, parole_id=parole_id)
    d = depot.un(con, "SELECT * FROM reunion_decision WHERE id=?", (did,))
    pairs = [c for c in ag.conflits(evenements_fenetre(con, ev["debut"], ev["fin"]), paires_liees(con))
             if ev["id"] in (c["a"]["id"], c["b"]["id"])]
    if not cree:
        ctx.avertir("décision inchangée (#%d) : rien n'a été écrit" % did)
    return {"decision": _resume_decision(d), "cle": cle, "evenement": {"id": ev["id"], "sujet": ev["sujet"],
                                                                         "debut_paris": p(ev["debut"])},
            "resultat": "ecrite" if cree else "inchangee",
            "conflits_concernes": [{"avec": (c["b"] if c["a"]["id"] == ev["id"] else c["a"])["sujet"],
                                    "minutes": c["minutes"]} for c in pairs],
            "effet": "les écritures d'agenda (repondre) la respectent : une réponse qui la contredit est refusée"
                     if source == "dit_titulaire" else "note de l'assistant : informative, ne lie aucune écriture"}


def cmd_decisions(con, args, ctx):
    cond, params = [], []
    if args.get("evenement"):
        ev = trouver_evenement(con, args["evenement"], ctx)
        cles = ag.cles_possibles(ev)
        cond.append("cle IN (%s)" % ",".join("?" * len(cles)))
        params += cles
    if not args.get("historique"):
        cond.append("valide_au IS NULL")
    rows = depot.tous(con, "SELECT * FROM reunion_decision %s ORDER BY id DESC LIMIT ?"
                      % ("WHERE " + " AND ".join(cond) if cond else ""), params + [args.get("limite") or 50])
    sortie = []
    for d in rows:
        e = depot.un(con, "SELECT sujet, debut, annule FROM evenement WHERE id=?", (d["evenement_id"],)) if d["evenement_id"] else None
        r = _resume_decision(d)
        r.update({"cle": d["cle"], "en_cours": d["valide_au"] is None, "jusqu_au_paris": p(d["valide_au"]),
                  "evenement": e and {"id": d["evenement_id"], "sujet": e["sujet"], "debut_paris": p(e["debut"]),
                                      "annule": bool(e["annule"])}, "parole": d["parole_id"]})
        sortie.append(r)
    return {"total": len(sortie), "decisions": sortie}


# ====================================================================== blocs

def _bloc_ou_refus(con, ref, ctx=None):
    e = trouver_evenement(con, ref, ctx)
    if not (e["bloc"] or e["est_organisateur"]):
        raise ErreurUsage("l'événement #%s n'est pas un bloc de l'assistant (il n'est ni marqué « %s » ni organisé par le titulaire)"
                          % (e["id"], mise_en_forme.MARQUE_BLOC))
    return e


def cmd_bloc_lier(con, args, ctx):
    bloc = _bloc_ou_refus(con, args["bloc"], ctx)
    inv = trouver_evenement(con, args["invitation"], ctx)
    if bloc["id"] == inv["id"]:
        raise ErreurUsage("un bloc ne se relie pas à lui-même")
    if inv["bloc"] or inv["est_organisateur"]:
        raise ErreurUsage("l'événement #%s est un bloc ou une réunion du titulaire : l'invitation officielle est organisée par "
                          "quelqu'un d'autre" % inv["id"])
    statut = "confirme" if args.get("confirme") else "propose"
    parole_id = paroles.exiger(con, ctx, args["parole"]) if args.get("parole") else None
    if statut == "confirme" and parole_id is None:
        raise ErreurUsage("--confirme exige --parole du titulaire (lien confirmé par lui)")
    with depot.transaction(con):
        lien = depot.un(con, "SELECT * FROM agenda_lien WHERE bloc_evenement_id=? AND invitation_evenement_id=?",
                        (bloc["id"], inv["id"]))
        if lien:
            depot.modifier(con, "agenda_lien", lien["id"], {"statut": statut if statut == "confirme" else lien["statut"],
                                                             "raison": args.get("raison") or lien["raison"],
                                                             "retire_le": None, "parole_id": parole_id or lien["parole_id"]},
                           par=ctx.par, parole_id=parole_id)
            lid, cree = lien["id"], False
        else:
            lid = depot.inserer(con, "agenda_lien", {"bloc_evenement_id": bloc["id"], "invitation_evenement_id": inv["id"],
                                                    "statut": statut, "raison": args.get("raison"),
                                                    "parole_id": parole_id, "par": ctx.par},
                                par=ctx.par, parole_id=parole_id, tracer=True)
            cree = True
        if not bloc["bloc"]:
            depot.modifier(con, "evenement", bloc["id"], {"bloc": 1}, par=ctx.par, parole_id=parole_id)
    if ag.chevauchement_minutes(bloc, inv) <= 0:
        ctx.avertir("le bloc et l'invitation ne se recouvrent pas dans le temps : lien enregistré, à vérifier")
    return {"lien": depot.un(con, "SELECT * FROM agenda_lien WHERE id=?", (lid,)), "cree": cree,
            "bloc": {"id": bloc["id"], "sujet": bloc["sujet"], "debut_paris": p(bloc["debut"])},
            "invitation": {"id": inv["id"], "sujet": inv["sujet"], "debut_paris": p(inv["debut"]),
                           "reponse_titulaire": inv["reponse_titulaire"]},
            "suite": "le bloc est « à proposer au retrait » (`agenda blocs`) ; le retirer : `agenda bloc retirer` (pre-flight)"}


def _rendre_bloc(con, b, maintenant, tous):
    liens = depot.tous(con, "SELECT * FROM agenda_lien WHERE bloc_evenement_id=? ORDER BY id", (b["id"],))
    rendu = {"id": b["id"], "sujet": b["sujet"], "debut_paris": p(b["debut"]), "fin_paris": p(b["fin"]),
             "annule": bool(b["annule"]), "liens": []}
    propose = False
    for l in liens:
        inv = depot.un(con, "SELECT * FROM evenement WHERE id=?", (l["invitation_evenement_id"],))
        a_ret, remarque = ag.bloc_a_proposer_au_retrait(l, inv, b)
        propose = propose or a_ret
        rendu["liens"].append({"lien": l["id"], "statut": l["statut"], "retrait_propose_paris": p(l["retrait_propose_le"]),
                               "retire_paris": p(l["retire_le"]), "raison": l["raison"],
                               "invitation": {"id": inv["id"], "sujet": inv["sujet"], "debut_paris": p(inv["debut"]),
                                              "reponse_titulaire": inv["reponse_titulaire"], "annule": bool(inv["annule"])},
                               "a_proposer_au_retrait": a_ret, "remarque": remarque})
    rendu["a_proposer_au_retrait"] = propose
    if not liens:
        candidats = [c["evenement"] for c in ag.chevauchements_avec(b, tous)
                     if not c["evenement"]["bloc"] and not c["evenement"]["est_organisateur"]]
        rendu["sans_invitation_officielle"] = True
        rendu["invitations_candidates"] = [{"id": c["id"], "sujet": c["sujet"], "debut_paris": p(c["debut"]),
                                            "organisateur": c["organisateur_nom"], "reponse_titulaire": c["reponse_titulaire"]}
                                           for c in candidats]
    return rendu


def cmd_blocs(con, args, ctx):
    maintenant = ctx.maintenant()
    debut = ag.fenetre_jours(maintenant, 1)[0] if not args.get("tous") else "1970-01-01T00:00:00Z"
    fin = ag.fenetre_jours(maintenant, 3650)[1]
    tous = evenements_fenetre(con, debut, fin)
    blocs = [e for e in tous if e["bloc"]]
    rendus = [_rendre_bloc(con, b, maintenant, tous) for b in blocs]
    return {"total": len(rendus), "a_proposer_au_retrait": sum(1 for r in rendus if r["a_proposer_au_retrait"]),
            "sans_invitation_officielle": sum(1 for r in rendus if r.get("sans_invitation_officielle")), "blocs": rendus,
            "regle": "un bloc relié à l'invitation officielle qui le remplace est proposé au retrait (risque de doublon) ; "
                     "un bloc sans lien attend son invitation"}


def cmd_bloc_proposer_retrait(con, args, ctx):
    bloc = _bloc_ou_refus(con, args["bloc"], ctx)
    maintenant = ctx.maintenant()
    with depot.transaction(con):
        liens = depot.tous(con, "SELECT * FROM agenda_lien WHERE bloc_evenement_id=? AND retire_le IS NULL", (bloc["id"],))
        if not liens:
            raise ErreurUsage("le bloc #%s n'est relié à aucune invitation (`agenda bloc lier`)" % bloc["id"])
        for l in liens:
            depot.modifier(con, "agenda_lien", l["id"], {"retrait_propose_le": maintenant}, par=ctx.par)
    return {"bloc": bloc["id"], "retrait_propose_paris": p(maintenant), "liens": [l["id"] for l in liens],
            "suite": "au titulaire la décision ; puis `preflight ouvrir --action agenda --operation supprimer` et "
                     "`agenda bloc retirer`"}


# ====================================================================== écritures : paramètres

def _champs(args, operation, invites=None):
    """Champs d'un bloc à créer ou modifier, ou d'une réunion (`invites` déjà résolus), normalisés (heures en UTC
    ISO). Seuls les champs donnés."""
    if operation == "reunion":
        return _champs_reunion(args, invites)
    if invites:
        raise ErreurUsage("un bloc n'a jamais d'invité : `agenda reunion` crée une réunion avec invités")
    brut = {"sujet": args.get("sujet"), "debut": args.get("debut"), "fin": args.get("fin"), "corps": args.get("corps"),
            "lieu": args.get("lieu"), "montre_comme": args.get("montre_comme"),
            "agenda": (args.get("agenda") or "").strip() or None}
    champs = {k: v for k, v in brut.items() if v is not None}
    if args.get("journee") and (args.get("debut") or args.get("fin")):
        raise ErreurUsage("--journee remplace --debut et --fin (une journée entière commence et finit à minuit)")
    try:
        for h in ("debut", "fin"):
            if h in champs:
                champs[h] = ag.parse_heure(champs[h])
        if args.get("journee"):     # minuit local, fin exclusive (le lendemain du dernier jour)
            champs["debut"], champs["fin"] = ag.plage_journee(args["journee"])
            champs["journee"] = True
    except ValueError as e:
        raise ErreurUsage(str(e))
    if args.get("prive"):
        champs["prive"] = True
    if "sujet" in champs:
        champs["sujet"] = mise_en_forme.sujet_de_bloc(champs["sujet"])
    if operation == "creer":
        manque = [k for k in ("sujet", "debut", "fin") if k not in champs]
        if manque:
            raise ErreurUsage("creer : --sujet, --debut et --fin obligatoires (manque : %s)" % ", ".join(manque))
        champs.setdefault("montre_comme", "busy")
        if champs["fin"] <= champs["debut"]:
            raise ErreurUsage("la fin doit suivre le début")
    if operation == "modifier":
        if not champs:
            raise ErreurUsage("modifier : au moins un de --sujet --debut --fin --journee --prive --corps --lieu --montre-comme")
        if "debut" in champs and "fin" in champs and champs["fin"] <= champs["debut"]:
            raise ErreurUsage("la fin doit suivre le début")
    if champs.get("montre_comme") and champs["montre_comme"] not in mise_en_forme.MONTRE_COMME:
        raise ErreurUsage("--montre-comme : %s" % "|".join(mise_en_forme.MONTRE_COMME))
    return champs


def _champs_reunion(args, invites):
    """Champs d'une RÉUNION : objet sans marque (des tiers le voient), début et fin obligatoires, invités explicites
    (au moins un), lien Teams sauf `--sans-teams`. Ni journée entière ni privé : ce sont des options de bloc."""
    for option, nom in (("journee", "--journee"), ("prive", "--prive")):
        if args.get(option):
            raise ErreurUsage("%s ne vaut que pour un bloc (`agenda creer`), pas pour une réunion avec invités" % nom)
    if not invites:
        raise ErreurUsage("une réunion exige au moins un invité explicite (--invite adresse ou personne) ; sans invité, "
                          "`agenda creer` pose un bloc")
    champs = {k: args.get(k) for k in ("sujet", "debut", "fin", "corps", "lieu", "montre_comme") if args.get(k) is not None}
    if (args.get("agenda") or "").strip():
        champs["agenda"] = args["agenda"].strip()
    manque = [k for k in ("sujet", "debut", "fin") if not champs.get(k)]
    if manque:
        raise ErreurUsage("reunion : --sujet, --debut et --fin obligatoires (manque : %s)" % ", ".join(manque))
    champs["sujet"] = champs["sujet"].strip()
    if mise_en_forme.est_bloc(champs["sujet"]):
        raise ErreurUsage("l'objet d'une réunion ne porte pas la marque « %s » : des tiers le voient" % mise_en_forme.MARQUE_BLOC)
    try:
        for h in ("debut", "fin"):
            champs[h] = ag.parse_heure(champs[h])
    except ValueError as e:
        raise ErreurUsage(str(e))
    if champs["fin"] <= champs["debut"]:
        raise ErreurUsage("la fin doit suivre le début")
    champs.setdefault("montre_comme", "busy")
    if champs["montre_comme"] not in mise_en_forme.MONTRE_COMME:
        raise ErreurUsage("--montre-comme : %s" % "|".join(mise_en_forme.MONTRE_COMME))
    champs["teams"] = not args.get("sans_teams")
    champs["invites"] = ag.trier_invites(invites)
    return champs


def adresses_titulaire(con):
    """Adresses du titulaire SANS appel Graph : réglage `adresses_titulaire` (posé par la collecte), puis les identités mail de
    sa fiche."""
    adresses = {a for a in (depot.reglage(con, "adresses_titulaire", "") or "").lower().split(",") if a.strip()}
    adresses |= {r["valeur"].strip().lower() for r in depot.tous(
        con, "SELECT i.valeur FROM identite i JOIN personne pe ON pe.id=i.personne_id WHERE pe.est_titulaire=1 AND "
             "i.type='mail' AND i.valide_au IS NULL")}
    return sorted(adresses)


def resoudre_invites(con, args, ctx=None):
    """`--invite` / `--facultatif` (adresse, ou personne de la base par id, slug ou nom exact : son adresse connue, jamais
    devinée) -> {"invites", "detail" {adresse: {nom, personne_id}}, "domaines_titulaire", "hors_domaine"}. ErreurUsage si aucun
    invité, une adresse illisible ou une personne sans adresse unique."""
    from . import services_mail as sm
    detail, listes = {}, {"requis": [], "facultatif": []}
    for role, cle in (("requis", "invite"), ("facultatif", "facultatif")):
        for ref in args.get(cle) or []:
            r = sm.resoudre_destinataire(con, ref)
            detail[r["adresse"]] = {"nom": r["nom"], "personne_id": r["personne_id"]}
            listes[role].append(r["adresse"])
    moi = adresses_titulaire(con)
    calc = ag.invites_reunion(listes["requis"], listes["facultatif"], moi)
    if calc["erreurs"]:
        raise ErreurUsage("invités : " + " ; ".join(calc["erreurs"]))
    if ctx is not None:
        for x in calc["retires"]:
            ctx.avertir(x)
        if not moi:
            ctx.avertir("adresse du titulaire inconnue : tous les invités sont signalés comme hors domaine")
    domaines = ag.domaines_de(moi)
    return {"invites": calc["invites"], "detail": detail, "domaines_titulaire": domaines,
            "hors_domaine": ag.invites_hors_domaine(calc["invites"], domaines)}


def rendu_reunion(champs, detail, domaines_titulaire):
    """Ce que la réunion enverra, à relire (pur) : objet, horaire local, participants EXACTS (nom connu, rôle, hors domaine),
    corps, lieu, lien Teams."""
    hors = {i["adresse"] for i in ag.invites_hors_domaine(champs.get("invites") or [], domaines_titulaire)}
    return {"objet": champs.get("sujet"),
            "horaire_paris": "%s -> %s" % (p(champs["debut"]), p(champs["fin"])) if champs.get("debut") else None,
            "participants": [{"adresse": i["adresse"], "role": i["role"],
                              "nom": (detail.get(i["adresse"]) or {}).get("nom") or i["adresse"],
                              "hors_domaine": i["adresse"] in hors} for i in champs.get("invites") or []],
            "corps": champs.get("corps"), "lieu": champs.get("lieu"), "montre_comme": champs.get("montre_comme"),
            "lien_teams": "OUI : lien Teams créé par Microsoft (isOnlineMeeting, teamsForBusiness)" if champs.get("teams")
            else "NON (--sans-teams)"}


def presents_reunion(con, invites, detail, infos=None):
    """Les invités d'une réunion à créer, comme les présents d'un événement (étiquettes direction / client)."""
    infos = infos or _Infos(con)
    sortie = []
    for i in invites:
        d = detail.get(i["adresse"]) or {}
        pid, est_titulaire, comment = infos.resoudre(d.get("nom"), i["adresse"], d.get("personne_id"))
        f = infos.de(pid)
        sortie.append({"nom": d.get("nom") or i["adresse"], "personne_id": pid, "role": i["role"], "reponse": None,
                       "est_titulaire": est_titulaire, "etiquettes": ag.etiquettes_personne(f["categorie"], f["faits"]),
                       "rattache": comment})
    return sortie


def _virtuel(ev, champs):
    """L'événement tel qu'il serait après l'action (pour les conflits qu'elle engagerait). Les valeurs non textuelles
    (simples drapeaux de `preflight ouvrir --champs`) sont ignorées."""
    v = dict(ev) if ev else {"id": None, "ref_evenement": "creation", "ical_uid": None, "annule": 0,
                              "reponse_titulaire": "organizer", "toute_journee": 0, "bloc": 1, "est_organisateur": 1,
                              "montre_comme": "busy", "debut": None, "fin": None}
    for k in ("debut", "fin", "montre_comme"):
        if isinstance(champs.get(k), str):
            v[k] = champs[k]
    if champs.get("journee") is True:
        v["toute_journee"] = 1
    return v


def analyse_action(con, operation, ev, reponse, champs, maintenant, infos=None, drapeaux=None, reunion=None):
    """Tout ce que le pre-flight et l'écriture ont à savoir d'une action d'agenda (lecture pure) : décision en cours,
    engagement, présents, conflits engagés / levés, alertes, bloc lié. `reunion` : `resoudre_invites`."""
    infos = infos or _Infos(con)
    decisions = decisions_en_cours(con)
    decision = ag.decision_courante(ev, decisions) if ev else None
    if reunion is not None:
        champs = dict(champs, invites=reunion["invites"])
    eng = ag.engagement_requis(operation, reponse, decision, drapeaux if drapeaux is not None else champs)
    pr = presents(con, ev, infos) if ev else \
        presents_reunion(con, reunion["invites"], reunion["detail"], infos) if reunion is not None else []
    debut, fin = ag.fenetre_jours(maintenant, 3650)
    tous = evenements_fenetre(con, debut, fin)
    liees = {frozenset(x) for x in paires_liees(con)}
    engages, leves = [], []
    if ev is not None or operation in ("creer", "reunion"):
        avant = [c for c in ag.chevauchements_avec(ev, tous) if frozenset((ev["id"], c["evenement"]["id"])) not in liees] \
            if ev is not None else []
        if operation == "repondre":
            if reponse in ("accepter", "provisoire"):
                engages = avant
            else:
                leves = avant
        elif operation == "supprimer":
            leves = avant
        elif operation in ("creer", "modifier", "reunion"):
            if operation == "modifier":
                leves = avant
            apres_ev = _virtuel(ev, champs)
            engages = [] if not (apres_ev.get("debut") and apres_ev.get("fin")) else \
                [c for c in ag.chevauchements_avec(apres_ev, tous)
                 if not (ev is not None and frozenset((ev["id"], c["evenement"]["id"])) in liees)]
            if operation == "modifier":
                ids_apres = {c["evenement"]["id"] for c in engages}
                leves = [c for c in leves if c["evenement"]["id"] not in ids_apres]
    lien = None
    autres_liens = []
    if ev is not None:
        l = depot.un(con, """SELECT b.id, b.sujet FROM agenda_lien l JOIN evenement b ON b.id=l.bloc_evenement_id
            WHERE l.invitation_evenement_id=? AND l.retire_le IS NULL ORDER BY l.id LIMIT 1""", (ev["id"],))
        lien = l
        autres_liens = depot.tous(con, """SELECT i.id, i.sujet, i.reponse_titulaire FROM agenda_lien l
            JOIN evenement i ON i.id=l.invitation_evenement_id WHERE l.bloc_evenement_id=? AND l.retire_le IS NULL""", (ev["id"],))
    al, demander = ag.alertes(operation, reponse, ev, pr, engages, leves, decision, eng, lien, autres_liens,
                              invites=reunion and reunion["invites"], hors_domaine=reunion and reunion["hors_domaine"],
                              teams=bool(champs.get("teams", True)))
    return {"decision": decision, "engagement": eng, "presents": pr, "engages": engages, "leves": leves, "alertes": al,
            "a_demander": demander, "lien": lien}


def pids_pour_le_mode(presents_):
    """Interlocuteurs que retient la matrice pour une écriture d'agenda : l'ORGANISATEUR seul (celui qui invite), pas chaque
    invité — une règle écrite pour tel destinataire de messages ne doit pas décider d'une réponse à une réunion. Une règle de
    l'agenda (canal) ou de l'organisateur s'applique ; aucun organisateur connu -> [] (règles de l'agenda seulement)."""
    orga = next((x for x in presents_ if x["role"] == "organisateur"), None)
    return [orga["personne_id"]] if orga and orga["personne_id"] is not None and not orga["est_titulaire"] else []


def contexte_rendu(a):
    """Partie « agenda » du contexte rendu par le pre-flight (sérialisable)."""
    dec = lambda c: {"id": c["evenement"]["id"], "sujet": c["evenement"]["sujet"], "minutes": c["minutes"],
                     "debut_paris": p(c["evenement"]["debut"]), "reponse_titulaire": c["evenement"]["reponse_titulaire"]}
    return {"engagement": a["engagement"], "decision_en_cours": _resume_decision(a["decision"]),
            "presents": [{"nom": x["nom"], "role": x["role"], "reponse": x["reponse"], "etiquettes": x["etiquettes"]}
                         for x in a["presents"] if not x["est_titulaire"]],
            "presents_importants": _importants(a["presents"]),
            "conflits_engages": [dec(c) for c in a["engages"]], "conflits_leves": [dec(c) for c in a["leves"]],
            "bloc_lie": a["lien"]}


# ====================================================================== pre-flight (appelé par `preflight ouvrir`)

def preparer_ouverture(con, ctx, args):
    """Déclaration d'un pre-flight d'agenda : opération, événement, engagement CALCULÉ (la déclaration de l'agent ne peut pas
    être plus basse). Rend {canal, evenement, operation, reponse, champs, destinataires_defaut, analyse}."""
    operation = args.get("operation")
    if operation not in ag.OPERATIONS:
        raise ErreurUsage("une écriture d'agenda se déclare avec --operation %s" % "|".join(ag.OPERATIONS))
    reponse = args.get("reponse")
    if operation == "repondre" and reponse not in ag.REPONSES:
        raise ErreurUsage("--operation repondre exige --reponse %s" % "|".join(ag.REPONSES))
    ev, reunion = None, None
    if operation not in ("creer", "reunion") and (args.get("invite") or args.get("facultatif") or args.get("sans_teams")):
        raise ErreurUsage("--invite / --facultatif / --sans-teams ne concernent qu'une réunion (--operation reunion)")
    if operation in ("creer", "reunion"):
        if args.get("evenement"):
            raise ErreurUsage("--operation %s : pas d'--evenement (un événement nouveau)" % operation)
        if operation == "creer" and (args.get("invite") or args.get("facultatif")):
            raise ErreurUsage("--operation creer pose un bloc SANS invité : une réunion avec invités se déclare "
                              "--operation reunion")
        if operation == "reunion":
            for option, nom in (("journee", "--journee"), ("prive", "--prive")):
                if args.get(option):
                    raise ErreurUsage("%s ne vaut que pour un bloc (--operation creer)" % nom)
            reunion = resoudre_invites(con, args, ctx)
    else:
        if not args.get("evenement"):
            raise ErreurUsage("--evenement obligatoire (id en base, id Graph ou ical_uid)")
        ev = trouver_evenement(con, args["evenement"], ctx)
    valeurs, drapeaux = {}, None
    try:
        for h in ("debut", "fin"):
            if args.get(h):
                valeurs[h] = ag.parse_heure(args[h])
    except ValueError as e:
        raise ErreurUsage(str(e))
    if args.get("montre_comme"):
        valeurs["montre_comme"] = args["montre_comme"]
    if args.get("journee"):         # la journée remplace début et fin (conflits chiffrés sur ces bornes)
        if args.get("debut") or args.get("fin"):
            raise ErreurUsage("--journee remplace --debut et --fin")
        try:
            valeurs["debut"], valeurs["fin"] = ag.plage_journee(args["journee"])
        except ValueError as e:
            raise ErreurUsage(str(e))
        valeurs["journee"] = True
    if args.get("prive"):
        valeurs["prive"] = True
    if (args.get("agenda") or "").strip():
        valeurs["agenda"] = args["agenda"].strip()
    if operation == "modifier":     # sans --champs : prudence, on suppose que l'horaire change
        drapeaux = {k.strip(): True for k in (args.get("champs") or "debut,fin,montre_comme").split(",") if k.strip()}
    if reunion is not None:
        valeurs["teams"] = not args.get("sans_teams")
    a = analyse_action(con, operation, ev, reponse, valeurs, ctx.maintenant(), drapeaux=drapeaux, reunion=reunion)
    titulaire = depot.tous(con, "SELECT id FROM personne WHERE est_titulaire=1")
    defaut = [str(x["personne_id"]) for x in a["presents"] if x["personne_id"] is not None and not x["est_titulaire"]] \
        or [str(l["id"]) for l in titulaire[:1]]
    contexte = dict(contexte_rendu(a), operation=operation, reponse=reponse, declare=_declare(valeurs))
    if reunion is not None:       # la liste EXACTE des invités, liée ensuite par `agenda confirmer`
        contexte["invites"] = reunion["invites"]
        contexte["reunion"] = rendu_reunion(dict(valeurs, invites=reunion["invites"]), reunion["detail"],
                                            reunion["domaines_titulaire"])
        contexte["hors_domaine"] = [i["adresse"] for i in reunion["hors_domaine"]]
    from . import connecteurs
    prov, cpt_cfg = connecteurs.compte_de_objet(con, ctx.conf, evenement=ev, args=args)
    cpt_id = ev.get("compte_id") if ev else None
    esp_id = ev.get("espace_id") if ev else None
    if cpt_id is None and cpt_cfg:
        sync = connecteurs.synchroniser_base(con, ctx.conf)
        row = sync["comptes"].get(cpt_cfg["slug"])
        if row:
            cpt_id, esp_id = row["id"], row["espace_id"]
    canal_cible = (depot.un(con, "SELECT * FROM canal WHERE id=?", (ev["canal_id"],))
                   if ev and ev.get("canal_id") else None) or canal_agenda(
                       con, creer=True, systeme=prov, compte_id=cpt_id, espace_id=esp_id)
    return {"canal": canal_cible, "evenement": ev, "operation": operation, "reponse": reponse,
            "destinataires_defaut": defaut, "pids_mode": pids_pour_le_mode(a["presents"]), "analyse": a,
            "contexte": contexte}


def _declare(valeurs):
    """Ce que la déclaration du pre-flight annonce de l'événement, à relire : privé, journée entière, bornes locales."""
    d = {}
    if valeurs.get("prive"):
        d["prive"] = "OUI : sensitivity private (le titre est caché à qui voit l'agenda)"
    if valeurs.get("agenda"):
        d["agenda"] = valeurs["agenda"]
    if valeurs.get("journee"):
        d["journee_entiere"] = "OUI : de minuit %s à minuit %s (heure locale, fin exclusive)" % (
            p(valeurs["debut"])[:10], p(valeurs["fin"])[:10])
    elif valeurs.get("debut") and valeurs.get("fin"):
        d["horaire_paris"] = "%s -> %s" % (p(valeurs["debut"]), p(valeurs["fin"]))
    return d


def _agenda_depuis_pf(ligne):
    c = (ligne.get("contexte") or {}).get("agenda") or {}
    return c


def cmd_confirmer(con, args, ctx):
    """Confirme un pre-flight d'agenda : lie le texte canonique de l'opération déclarée (+ les paramètres donnés ici)."""
    ligne = sp.charger(con, args["reference"])
    if ligne is None:
        raise ErreurUsage("pre-flight %s introuvable" % args["reference"])
    if ligne["action"] != "agenda":
        raise ErreurUsage("pre-flight %s : action %s (cette commande confirme une action `agenda`)"
                          % (sp.libelle_reference(ligne["id"]), ligne["action"]))
    decl = _agenda_depuis_pf(ligne)
    operation = decl.get("operation")
    ev = depot.un(con, "SELECT * FROM evenement WHERE id=?", (ligne["evenement_id"],)) if ligne["evenement_id"] else None
    reponse = args.get("reponse") or decl.get("reponse")
    if operation == "repondre" and reponse != decl.get("reponse"):
        raise ErreurUsage("--reponse %s ≠ celle déclarée à l'ouverture (%s) : ouvrir un nouveau pre-flight"
                          % (reponse, decl.get("reponse")))
    reunion, rendu = None, {}
    if operation == "reunion":       # les invités redonnés ici doivent être EXACTEMENT ceux déclarés
        reunion = resoudre_invites(con, args, ctx)
        ecart = ag.comparer_invites(decl.get("invites") or [], reunion["invites"])
        if not ecart["ok"]:
            raise ErreurUsage("invités différents de ceux déclarés à l'ouverture (en trop : %s ; manquants : %s) : ouvrir un "
                              "nouveau pre-flight" % (", ".join("%s (%s)" % (i["adresse"], i["role"]) for i in ecart["en_trop"])
                                                      or "aucun", ", ".join("%s (%s)" % (i["adresse"], i["role"])
                                                                            for i in ecart["manquants"]) or "aucun"))
    elif args.get("invite") or args.get("facultatif") or args.get("sans_teams"):
        raise ErreurUsage("--invite / --facultatif / --sans-teams ne concernent qu'une réunion (--operation reunion)")
    champs = _champs(args, operation, reunion and reunion["invites"]) if operation in ("creer", "modifier", "reunion") else {}
    if reunion is not None:
        rendu = {"reunion": rendu_reunion(champs, reunion["detail"], reunion["domaines_titulaire"])}
    texte = ag.texte_operation(operation, ev["ref_evenement"] if ev else None, reponse, args.get("commentaire"),
                               not args.get("sans_envoyer_reponse"), champs)
    return rendu | sp.cmd_confirmer(con, {"reference": args["reference"], "texte": texte, "fichier": None, "vu": args.get("vu"),
                                          "retirer": False}, ctx) | {"texte_canonique": texte}


# ====================================================================== écritures vers Microsoft 365

def _incertaine(con, ev, cle):
    return depot.un(con, "SELECT * FROM envoi WHERE type='agenda' AND simule=0 AND http IS NULL AND "
                         "(cle_agenda=? OR evenement_id IS ?) ORDER BY id DESC LIMIT 1", (cle, ev["id"] if ev else -1))


def refus_incertain(e):
    return {"code": "agenda_incertain", "regle": "envoi unique",
            "raison": "une écriture d'agenda (envoi #%s, %s) est d'issue INCERTAINE ou en cours : vérifier l'agenda du titulaire "
                      "(agenda du fournisseur) puis la résoudre avant tout nouvel essai" % (e["id"], e.get("operation") or "?")}


def _ecriture(con, args, ctx, operation):
    from . import connecteurs
    maintenant = ctx.maintenant()
    ev = None if operation in ("creer", "reunion") else trouver_evenement(con, args["evenement"], ctx)
    prov, cpt_cfg = connecteurs.compte_de_objet(con, ctx.conf, evenement=ev, args=args)
    if ev is None and not any(args.get(k) for k in ("compte", "connecteur", "espace", "categorie", "outil")):
        conn = se._connecteur()
        prov = getattr(conn, "NOM", None) or prov
    else:
        conn = registre.charger(prov)
    cpt_id = ev.get("compte_id") if ev else None
    if cpt_id is None and cpt_cfg:
        row = depot.un(con, "SELECT id FROM compte WHERE slug=?", (cpt_cfg["slug"],))
        cpt_id = row["id"] if row else None
    canal = (depot.un(con, "SELECT * FROM canal WHERE id=?", (ev["canal_id"],))
             if ev and ev.get("canal_id") else None) or canal_agenda(con, systeme=prov, compte_id=cpt_id)
    reponse = args.get("reponse")
    commentaire = (args.get("commentaire") or "").strip() or None
    envoyer_reponse = not args.get("sans_envoyer_reponse")
    reunion = resoudre_invites(con, args, ctx) if operation == "reunion" else None
    champs = _champs(args, operation, reunion and reunion["invites"]) if operation in ("creer", "modifier", "reunion") else {}
    gid = ev["ref_evenement"] if ev else None
    texte = ag.texte_operation(operation, gid, reponse, commentaire, envoyer_reponse, champs)
    sha = pfl.hash_texte(texte)
    a = analyse_action(con, operation, ev, reponse, champs, maintenant, reunion=reunion)
    eng = a["engagement"]
    pids = pids_pour_le_mode(a["presents"])
    refus = []
    if canal is None:
        refus.append({"code": "canal_agenda_absent", "regle": "pre-flight",
                      "raison": "aucun canal `agenda` en base : `preflight ouvrir --action agenda` le crée"})
        if not args.get("preflight"):
            refus.append({"code": "preflight_absent", "regle": "pre-flight",
                          "raison": "aucun pre-flight : `assistant preflight ouvrir --action agenda`, puis `agenda confirmer`, "
                                    "puis `--preflight <référence>`"})
        mode = ag.mode_agenda({"envoi": "proposition", "marque": "ninja", "texte_marque": None, "regle_mode_id": None,
                               "mandat_id": None, "explication": []}, eng["requis"])
    else:
        mode = ag.mode_agenda(sp._mode(con, ctx, canal, pids, None), eng["requis"])
    mandat = depot.un(con, "SELECT m.*, p.statut_verif AS parole_statut FROM mandat m "
                           "LEFT JOIN parole p ON p.id=m.parole_id WHERE m.id=?",
                      (mode["mandat_id"],)) if mode.get("mandat_id") else None
    parole, parole_id = None, None
    if args.get("parole"):
        try:
            parole_id = paroles.exiger(con, ctx, args["parole"])
            parole = depot.un(con, "SELECT * FROM parole WHERE id=?", (parole_id,))
        except Refus as r:
            refus += r.refus
    demande = {"mode": mode, "auto_suspendu": depot.reglage(con, "auto_suspendu", "0") == "1", "parole": parole,
               "mandat": mandat, "maintenant": maintenant}
    refus += regles.controler_agenda(demande)
    refus += [{"code": "agenda_" + x["code"], "raison": x["texte"], "regle": "pre-flight d'agenda"}
              for x in a["alertes"] if x["gravite"] == "bloquant"]
    ligne_pf = None
    if canal is not None and (args.get("preflight") or not args.get("simuler")):
        ligne_pf, refus_pf = sp.verifier(con, args.get("preflight"), {
            "action": "agenda", "canal_id": canal["id"], "compte_id": canal.get("compte_id"),
            "espace_id": canal.get("espace_id"),
            "texte_sha256": sha, "destinataires_ids": [],
            "ignorer_ids": [], "message_id": None, "evenement_id": ev["id"] if ev else None,
            "mandat_engagement": sp.engagement_du_mandat(con, mode), "maintenant": maintenant})
        refus += refus_pf
        if ligne_pf and eng["requis"] == "oui" and ligne_pf["engagement"] != "oui":
            refus.append({"code": "engagement_sous_declare", "regle": "règle globale : jamais d'engagement sans mandat",
                          "raison": "cette écriture engage le titulaire (%s) mais le pre-flight a déclaré --engagement non : en "
                                    "ouvrir un nouveau" % eng["raison"]})
    cle = ag.cle_reservation(operation, gid, texte)
    inc = _incertaine(con, ev, cle)
    if inc:
        refus.append(refus_incertain(inc))
    voie_auto = mode["envoi"] == "auto" and not demande["auto_suspendu"] and not parole_id
    requete_prevue = _requete_prevue(operation, reponse, commentaire, envoyer_reponse, champs, conn=conn)
    resume = {"autorise": not refus, "simule": bool(args.get("simuler")), "operation": operation, "mode": mode["envoi"],
              "voie": "auto" if voie_auto else "valide", "evenement": ev and {"id": ev["id"], "sujet": ev["sujet"],
                                                                                "debut_paris": p(ev["debut"])},
              "appel_prevu": requete_prevue, "texte_canonique": texte, "engagement": eng,
              "refus": refus, "alertes": a["alertes"], "explication_mode": mode["explication"],
              "conflits_engages": [c["evenement"]["sujet"] for c in a["engages"]],
              "conflits_leves": [c["evenement"]["sujet"] for c in a["leves"]],
              "preflight": args.get("preflight") or "absent (exigé à l'écriture réelle : `preflight ouvrir --action agenda`)"}
    if reunion is not None:
        resume["reunion"] = rendu_reunion(champs, reunion["detail"], reunion["domaines_titulaire"])
    if args.get("simuler"):
        return resume
    if refus:
        raise Refus(refus[0]["code"], refus[0]["raison"], refus[0].get("regle"), refus=refus)
    autorisation = sp.autorisation_envoi(ligne_pf, base_connecteur.canal_agenda_ref(gid), maintenant)
    parole_trace = parole or (mandat and depot.un(con, "SELECT * FROM parole WHERE id=?", (mandat["parole_id"],)))
    ref_parole = paroles.libelle(parole_trace) if parole_trace else "-"
    if voie_auto:
        ref_parole = "mandat %s (%s)" % (mandat["id"], ref_parole)
    ref_parole += " ; %s" % sp.libelle_reference(ligne_pf["id"])

    # ---- RÉSERVATION atomique AVANT l'appel : une écriture d'agenda par cible, jamais de rejeu
    try:
        with depot.transaction(con):
            envoi_id = depot.inserer(con, "envoi", {
                "type": "agenda", "proposition_id": None, "message_id": None, "canal_id": canal["id"],
                "compte_id": canal.get("compte_id"), "espace_id": canal.get("espace_id"),
                "ref_message": None, "mode": "auto" if voie_auto else "valide", "marque": None,
                "mandat_id": mode.get("mandat_id"), "regle_mode_id": mode.get("regle_mode_id"),
                "parole_id": parole_trace and parole_trace["id"], "taille": len(texte), "http": None, "le": maintenant,
                "simule": 0, "evenement_id": ev["id"] if ev else None, "operation": ag.operation_envoi(operation),
                "cle_agenda": cle},
                par=ctx.par)
            sp.consommer(con, ligne_pf, sha, maintenant, envoi_id)
    except Exception as e:
        if isinstance(e, sqlite3.IntegrityError) and "cle_agenda" in str(e):
            r = refus_incertain({"id": "?", "operation": operation})
            raise Refus(r["code"], r["raison"], r["regle"])
        raise
    journal = se._chemin_journal()
    type_journal = "agenda-" + operation
    cible_journal = ("reunion" if operation == "reunion" else "creation") if ev is None else "evt-%s" % ev["id"]
    try:
        with connecteurs.avec_compte(cpt_cfg):
            res = _appeler(conn, operation, gid, reponse, commentaire, envoyer_reponse, champs, autorisation)
        http = (res or {}).get("http")
        if http and http >= 300:
            if http >= 500:
                raise se.ErreurEnvoiIncertain("%s a répondu HTTP %s à l'écriture d'agenda" % (registre.libelle(prov), http), statut=http)
            raise ErreurExterne("%s a répondu HTTP %s à l'écriture d'agenda" % (registre.libelle(prov), http))
    except Exception as e:
        if se.echec_certain(e):
            with depot.transaction(con):
                sp.liberer(con, envoi_id)
                con.execute("DELETE FROM envoi WHERE id=?", (envoi_id,))
            raise
        se._journaliser(ctx, journal, maintenant, type_journal + "-incertain", cible_journal, ref_parole, texte)
        raise ErreurExterne("écriture d'agenda incertaine : vérifier l'agenda du titulaire avant de réessayer ; la "
                            "réservation d'envoi #%d est conservée et bloque tout nouvel essai (%s : %s)"
                            % (envoi_id, type(e).__name__, str(e)[:200]))
    se._journaliser(ctx, journal, maintenant, type_journal, cible_journal, ref_parole, texte)
    cree_id = (res or {}).get("ref_evenement")
    with depot.transaction(con):
        con.execute("UPDATE envoi SET http=?, le=?, ref_message=? WHERE id=?",
                    ((res or {}).get("http") or 200, maintenant, cree_id, envoi_id))
        _maj_locale(con, ctx, operation, ev, reponse, champs, maintenant, parole_id, cree_id or gid)
    resume.update({"envoye": True, "envoi_id": envoi_id, "http": (res or {}).get("http"), "parole": ref_parole,
                   "journal": journal, "ref_evenement": cree_id})
    if operation == "reunion":
        resume["lien_teams"] = (res or {}).get("lien_teams")
        resume["suite"] = _verser_reunion(con, ctx, res, maintenant)
        return resume
    if operation == "creer":
        resume["suite"] = ("le bloc apparaîtra en base à la prochaine collecte (≤ 5 min en journée) ; le relier à son "
                           "invitation : `agenda bloc lier`")
    return resume


def _verser_reunion(con, ctx, res, maintenant):
    """Verse en base l'événement que Graph a rendu à la création (comme une lecture à la demande : sans réveil). Un échec ne
    défait rien (la réunion est créée) : la collecte le versera à sa prochaine passe."""
    ev = (res or {}).get("evenement")
    if not ev:
        return "la réunion apparaîtra en base à la prochaine collecte (≤ 5 min en journée)"
    try:
        importer_depuis_connecteur(con, ctx, [ev], maintenant)
    except Exception as e:      # la réunion existe chez Microsoft : ne jamais laisser croire le contraire
        ctx.avertir("réunion créée, mais non versée en base (%s : %s) : la collecte la versera" % (type(e).__name__, str(e)[:120]))
        return "la réunion apparaîtra en base à la prochaine collecte (≤ 5 min en journée)"
    return "réunion versée en base (agenda lister) ; les réponses des invités arriveront avec la collecte"


def _requete_prevue(operation, reponse, commentaire, envoyer_reponse, champs, conn=None):
    try:
        return registre.capacite("requete_agenda", conn)(operation, reponse, commentaire, envoyer_reponse, champs)
    except ValueError as e:
        raise ErreurUsage(str(e))


def _appeler(conn, operation, gid, reponse, commentaire, envoyer_reponse, champs, autorisation):
    if operation == "repondre":
        return conn.repondre_evenement(gid, reponse, commentaire, envoyer_reponse, autorisation=autorisation)
    if operation == "creer":
        kw = {"corps": champs.get("corps"), "lieu": champs.get("lieu"),
              "montre_comme": champs.get("montre_comme", "busy"),
              "prive": bool(champs.get("prive")), "journee": bool(champs.get("journee")),
              "autorisation": autorisation}
        if champs.get("agenda"):
            kw["agenda"] = champs["agenda"]
        return conn.creer_evenement(champs["sujet"], champs["debut"], champs["fin"], **kw)
    if operation == "reunion":
        kw = {"corps": champs.get("corps"), "lieu": champs.get("lieu"),
              "montre_comme": champs.get("montre_comme", "busy"),
              "teams": bool(champs.get("teams")), "autorisation": autorisation}
        if champs.get("agenda"):
            kw["agenda"] = champs["agenda"]
        return conn.creer_reunion(champs["sujet"], champs["debut"], champs["fin"], champs["invites"], **kw)
    if operation == "modifier":
        return conn.modifier_evenement(gid, champs, autorisation=autorisation)
    return conn.supprimer_evenement(gid, autorisation=autorisation)


def _maj_locale(con, ctx, operation, ev, reponse, champs, maintenant, parole_id, gid_cible):
    """Après un succès : la base suit tout de suite (la collecte confirmera), et le curseur `agenda/ecrit:<id>` dit à la
    collecte que le changement vu est le nôtre (aucun réveil)."""
    if gid_cible:
        depot.poser_curseur(con, "agenda", "ecrit:%s" % gid_cible, maintenant)
    if ev is None:
        return
    if operation == "repondre":
        depot.modifier(con, "evenement", ev["id"], {"reponse_titulaire": REPONSE_TITULAIRE_DE[reponse]}, par=ctx.par,
                       parole_id=parole_id)
    elif operation == "supprimer":
        depot.modifier(con, "evenement", ev["id"], {"annule": 1}, par=ctx.par, parole_id=parole_id)
        con.execute("UPDATE agenda_lien SET retire_le=? WHERE bloc_evenement_id=? AND retire_le IS NULL",
                    (maintenant, ev["id"]))
    elif operation == "modifier":
        locale = {"sujet": champs.get("sujet"), "debut": champs.get("debut"), "fin": champs.get("fin"),
                  "montre_comme": champs.get("montre_comme")}
        depot.modifier(con, "evenement", ev["id"], {k: v for k, v in locale.items() if v is not None}, par=ctx.par,
                       parole_id=parole_id)


def cmd_repondre(con, args, ctx):
    return _ecriture(con, args, ctx, "repondre")


def cmd_creer(con, args, ctx):
    return _ecriture(con, args, ctx, "creer")


def cmd_reunion(con, args, ctx):
    return _ecriture(con, args, ctx, "reunion")


def cmd_modifier(con, args, ctx):
    return _ecriture(con, args, ctx, "modifier")


def cmd_supprimer(con, args, ctx):
    return _ecriture(con, args, ctx, "supprimer")


def cmd_bloc_retirer(con, args, ctx):
    ev = trouver_evenement(con, args["bloc"], ctx)
    return _ecriture(con, dict(args, evenement=str(ev["id"])), ctx, "supprimer")


# ====================================================================== déclaration

_COMMUNS_ECRITURE = [("--preflight", {"help": "référence du pre-flight CONFIRMÉ d'action agenda (PF-12) : exigée hors --simuler"}),
                     ("--parole", {"help": "parole du titulaire (« fil N msg M » ou « notes <id> ») : exigée en mode proposition"}),
                     ("--simuler", {"action": "store_true", "help": "ne fait aucun appel ni aucune écriture : dit ce qui se passerait"})]
_CHAMPS_BLOC = [("--sujet", {"help": "objet du bloc (la marque « [Bloc assistant] » est posée par l'outil)"}),
                ("--debut", {"help": "AAAA-MM-JJTHH:MM (heure locale) ou avec Z / +02:00"}), ("--fin", {}),
                ("--corps", {}), ("--lieu", {}),
                ("--montre-comme", {"dest": "montre_comme", "choices": mise_en_forme.MONTRE_COMME}),
                ("--prive", {"action": "store_true", "help": "événement PRIVÉ (sensitivity private) : un tiers qui voit l'agenda n'en lit pas le titre"}),
                ("--journee", {"help": "journée entière AAAA-MM-JJ ou AAAA-MM-JJ..AAAA-MM-JJ (derniers jours inclus, heure locale) ; remplace --debut/--fin"}),
                ("--agenda", {"help": "nom ou identifiant de l'agenda cible (multi-agendas Google Calendar, défaut primary)"})]
_INVITES = [("--invite", {"action": "append", "help": "invité REQUIS : adresse, ou personne de la base (id, slug, nom exact : "
                                                "son adresse connue, jamais devinée) ; répétable"}),
            ("--facultatif", {"action": "append", "help": "invité facultatif (même forme) ; répétable"}),
            ("--sans-teams", {"action": "store_true", "dest": "sans_teams", "help": "réunion sans lien Teams (donner un --lieu)"})]
_CHAMPS_REUNION = [("--sujet", {"help": "objet de la réunion, SANS marque (des tiers le voient)"}),
                   ("--debut", {"help": "AAAA-MM-JJTHH:MM (heure locale) ou avec Z / +02:00"}), ("--fin", {}),
                   ("--corps", {"help": "texte de l'invitation (Markdown simple, rendu en HTML ; le lien Teams s'ajoute après)"}),
                   ("--lieu", {}), ("--montre-comme", {"dest": "montre_comme", "choices": mise_en_forme.MONTRE_COMME}),
                   ("--agenda", {"help": "nom ou identifiant de l'agenda cible (multi-agendas Google Calendar, défaut primary)"}),
                   *_INVITES]

_FILTRES_AGENDA = [
    ("--espace", {"help": "filtrer ou cibler par espace (slug ou nom)"}),
    ("--categorie", {"choices": ("perso", "pro", "autre"), "help": "filtrer par catégorie d'espace"}),
    ("--compte", {"help": "filtrer ou cibler par compte (slug ou identifiant)"}),
    ("--outil", {"help": "filtrer par outil (ex. outlook_cal, gcal)"}),
    ("--connecteur", {"help": "filtrer ou cibler par connecteur (ex. m365, gmail)"}),
]

COMMANDES = [
    {"nom": "agenda lister", "aide": "agenda du titulaire (heures locales) : réponse du titulaire, décision en cours, conflits",
     "args": [("--jours", {"type": int, "help": "à partir de minuit aujourd'hui (défaut 7)"}),
              ("--du", {"help": "AAAA-MM-JJ (heure locale)"}), ("--au", {"help": "AAAA-MM-JJ inclus"}),
              ("--agenda", {"help": "filtrer par nom ou identifiant d'agenda (multi-agendas Google Calendar)"}),
              *_FILTRES_AGENDA,
              ("--conflits", {"action": "store_true"}), ("--sans-reponse", {"action": "store_true"}),
              (("--lire-source", "--lire-graph"), {"action": "store_true", "dest": "lire_source", "help": "lit la fenêtre à la source (lecture seule, 62 jours au plus) "
                                                                "et la verse en base : pour retrouver un id au-delà des 14 jours "
                                                                "que lit la collecte"})],
     "fn": cmd_lister},
    {"nom": "agenda conflits", "aide": "chevauchements à venir entre événements qui comptent, avec la décision du titulaire",
     "args": [("--jours", {"type": int, "help": "défaut 14"})], "fn": cmd_conflits},
    {"nom": "agenda en-attente",
     "aide": "invitations sans réponse du titulaire : organisateur, personnes présentes importantes (direction, client), conflits",
     "args": [], "fn": cmd_en_attente},
    {"nom": "agenda decision",
     "aide": "consigne ce que le titulaire décide d'une réunion (historisé) ; dit_titulaire exige une parole vérifiée",
     "args": [("evenement", {"help": "id en base, id Graph ou ical_uid"}),
              ("--decision", {"required": True, "choices": ag.DECISIONS}), ("--raison", {}),
              ("--parole", {"help": "parole du titulaire qui porte la décision"}),
              ("--source", {"choices": ("dit_titulaire", "assistant"), "help": "défaut : dit_titulaire avec --parole, sinon assistant"}),
              ("--serie", {"action": "store_true", "help": "toute la série (ical_uid) plutôt que cette occurrence"})],
     "fn": cmd_decision},
    {"nom": "agenda decisions", "aide": "décisions du titulaire sur les réunions (en cours, ou l'historique complet)",
     "args": [("--evenement", {}), ("--historique", {"action": "store_true"}), ("--limite", {"type": int})],
     "fn": cmd_decisions},
    {"nom": "agenda bloc lier",
     "aide": "relie un bloc posé par l'assistant à l'invitation officielle qui le remplace (le bloc est alors à proposer au retrait)",
     "args": [("bloc", {"help": "id du bloc"}), ("invitation", {"help": "id de l'invitation"}), ("--raison", {}),
              ("--confirme", {"action": "store_true", "help": "lien confirmé par le titulaire (exige --parole)"}),
              ("--parole", {})], "fn": cmd_bloc_lier},
    {"nom": "agenda blocs", "aide": "blocs de l'assistant, leur invitation officielle, ceux à proposer au retrait",
     "args": [("--tous", {"action": "store_true", "help": "y compris les blocs passés"})], "fn": cmd_blocs},
    {"nom": "agenda bloc proposer-retrait", "aide": "note que le retrait du bloc a été proposé au titulaire (écriture en base seulement)",
     "args": [("bloc", {})], "fn": cmd_bloc_proposer_retrait},
    {"nom": "agenda bloc retirer", "aide": "supprime un bloc de l'agenda du titulaire (pre-flight, mode de la matrice)",
     "args": [("bloc", {}), *_COMMUNS_ECRITURE], "fn": cmd_bloc_retirer},
    {"nom": "agenda confirmer",
     "aide": "confirme un pre-flight d'agenda : lie l'opération déclarée et ses paramètres (commentaire, horaires) par sha256",
     "args": [("reference", {}), ("--reponse", {"choices": ag.REPONSES}), ("--commentaire", {}),
              ("--sans-envoyer-reponse", {"action": "store_true"}), *_CHAMPS_BLOC, *_INVITES,
              ("--vu", {"help": "ce que j'ai pris en compte (gardé pour l'audit)"})], "fn": cmd_confirmer},
    {"nom": "agenda repondre", "aide": "accepte, décline ou répond « provisoire » à une invitation (pre-flight, engage le titulaire si accepté)",
     "args": [("evenement", {}), ("--reponse", {"required": True, "choices": ag.REPONSES}), ("--commentaire", {}),
              ("--sans-envoyer-reponse", {"action": "store_true", "help": "répond sans prévenir l'organisateur"}),
              *_COMMUNS_ECRITURE], "fn": cmd_repondre},
    {"nom": "agenda creer", "aide": "pose un BLOC dans l'agenda du titulaire (objet marqué, sans invité ; pre-flight, engage le titulaire)",
     "args": [*_CHAMPS_BLOC, *_FILTRES_AGENDA, *_COMMUNS_ECRITURE], "fn": cmd_creer},
    {"nom": "agenda reunion",
     "aide": "crée une RÉUNION avec des invités explicites et un lien Teams (objet sans marque ; pre-flight --operation reunion, "
             "ENGAGE le titulaire)",
     "args": [*_CHAMPS_REUNION, *_FILTRES_AGENDA, *_COMMUNS_ECRITURE], "fn": cmd_reunion},
    {"nom": "agenda modifier", "aide": "modifie un bloc de l'assistant (pre-flight)",
     "args": [("evenement", {}), *_CHAMPS_BLOC, *_COMMUNS_ECRITURE], "fn": cmd_modifier},
    {"nom": "agenda supprimer", "aide": "supprime un bloc de l'assistant (pre-flight)",
     "args": [("evenement", {}), *_COMMUNS_ECRITURE], "fn": cmd_supprimer},
]
