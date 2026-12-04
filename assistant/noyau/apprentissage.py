"""Signaux proactifs d'apprentissage : règles PURES (ni base, ni réseau, ni horloge).

Repère les manques de connaissance qui comptent sur les interlocuteurs, sujets, dossiers et mandats réellement
actifs, les score par activité récente, applique le cooldown / snooze / ignore et plafonne le lot pour ne pas noyer
le titulaire.

Six familles :
  1. `confiance` : interlocuteur actif (≥ 5 messages OU ≥ 3 pre-flights sur 30 j) encore `a_qualifier`.
  2. `fiche`     : interlocuteur actif sans `fait_personne` OU portant des faits `suppose`/`deduit`.
  3. `style`     : interlocuteur actif avec style `propose` en attente OU sans style propre (défaut `*` seul).
  4. `sujet`     : sujet libre récurrent en pre-flight (≥ 3 pre-flights sur ≥ 2 jours distincts, hors `agenda : …`).
  5. `dossier`   : dossier ouvert à échéance dépassée OU sans activité depuis ≥ 30 jours.
  6. `mandat`    : candidat `v_candidats` validé ≥ 5 fois tel quel, 0 refus, sans mandat `auto` actif ni proposé.
"""
import re
from datetime import timedelta

from . import noms, temps

FAMILLES = ("confiance", "fiche", "style", "sujet", "dossier", "mandat")
FENETRE_JOURS = 30
SEUIL_MESSAGES_PERSONNE = 5
SEUIL_PREFLIGHTS_PERSONNE = 3
SEUIL_SUJET_PREFLIGHTS = 3
SEUIL_SUJET_JOURS = 2
SEUIL_DOSSIER_INACTIF_JOURS = 30
SEUIL_MANDAT_VALIDATIONS = 5
PLAFOND_DEFAUT = 5
COOLDOWN_JOURS = 14
INTERVALLE_ENTRETIEN_JOURS = 3

_RE_SUJET_TECHNIQUE = re.compile(r"^\s*agenda\s*:", re.IGNORECASE)


def est_sujet_technique(texte):
    """Sujet libre technique (ex. « agenda : repondre ») : jamais proposé comme sujet à cadrer (pur)."""
    s = (texte or "").strip()
    return (not s) or bool(_RE_SUJET_TECHNIQUE.match(s))


def normaliser_sujet_libre(texte):
    """Clé de regroupement d'un sujet libre : espaces fondus, minuscules."""
    return " ".join((texte or "").strip().lower().split())


def cle_sujet_libre(texte):
    """Clé stable d'un signal `sujet` : 'sujet:<slug>'."""
    s = noms.slug(normaliser_sujet_libre(texte))
    return "sujet:" + (s or "inconnu")


def cle_mandat(canal_id, personne_id, sujet_id):
    return "mandat:%d:%d:%d" % (canal_id or 0, personne_id or 0, sujet_id or 0)


def famille_depuis_cle(cle):
    """Famille portée par le préfixe d'une clé (`confiance:...` -> 'confiance'), ou None."""
    if not cle or ":" not in str(cle):
        return None
    prefixe = str(cle).split(":", 1)[0].strip().lower()
    return prefixe if prefixe in FAMILLES else None


def calculer_jusqu_a(maintenant_iso, jours):
    return temps.vers_utc_iso(temps.analyser(maintenant_iso) + timedelta(days=int(jours)))


def est_masque(suivi, maintenant_iso):
    """Ce signal est-il masqué (ignoré définitivement, ou en cooldown / reporté jusqu'à une date future) ? (pur)"""
    if not suivi:
        return False
    etat = suivi.get("etat")
    if etat == "ignore":
        return True
    if etat in ("emis", "reporte") and suivi.get("jusqu_a"):
        return temps.analyser(suivi["jusqu_a"]) > temps.analyser(maintenant_iso)
    return False


def _interlocuteur_actif(p, seuil_msgs=SEUIL_MESSAGES_PERSONNE, seuil_pf=SEUIL_PREFLIGHTS_PERSONNE):
    return (p.get("messages", 0) >= seuil_msgs) or (p.get("preflights", 0) >= seuil_pf)


def _score_personne(p):
    return int(p.get("messages", 0)) + 3 * int(p.get("preflights", 0))


def _resume_activite(p, fenetre_jours):
    morceaux = []
    if p.get("messages"):
        morceaux.append("%d message(s)" % p["messages"])
    if p.get("preflights"):
        morceaux.append("%d pre-flight(s)" % p["preflights"])
    return "%s sur %d j" % (" et ".join(morceaux) or "actif", fenetre_jours)


def detecter_personnes(personnes, fenetre_jours=FENETRE_JOURS,
                       seuil_msgs=SEUIL_MESSAGES_PERSONNE, seuil_pf=SEUIL_PREFLIGHTS_PERSONNE):
    """Signaux `confiance`, `fiche` et `style` sur les interlocuteurs actifs (pur).

    personnes : [{id, slug, nom, messages, preflights, jours, confiance, nb_faits,
                  faits_supposes: [attributs], style_statut: 'valide'|'propose'|'aucun', style_ids: [...]}]
    """
    sortie = []
    for p in personnes or []:
        if not _interlocuteur_actif(p, seuil_msgs, seuil_pf):
            continue
        pid = p["id"]
        slug = p["slug"]
        nom = p["nom"]
        base_score = _score_personne(p)
        act = _resume_activite(p, fenetre_jours)
        metriques = {"messages": p.get("messages", 0), "preflights": p.get("preflights", 0),
                     "jours": p.get("jours", 0)}
        cible = {"personne_id": pid, "slug": slug, "nom": nom}

        if p.get("confiance") in (None, "a_qualifier"):
            sortie.append({
                "cle": "confiance:personne:%d" % pid,
                "famille": "confiance",
                "score": base_score,
                "titre": "Confiance à qualifier : %s" % nom,
                "raison": "%s, confiance toujours `a_qualifier`" % act,
                "action": "Demander au titulaire, puis `visum personne confiance %s moyenne|haute --parole …`" % slug,
                "cible": cible,
                "metriques": metriques,
            })

        nb_faits = int(p.get("nb_faits") or 0)
        supposes = list(p.get("faits_supposes") or [])
        if nb_faits == 0:
            sortie.append({
                "cle": "fiche:personne:%d" % pid,
                "famille": "fiche",
                "score": base_score,
                "titre": "Fiche vide : %s" % nom,
                "raison": "%s, aucun fait enregistré (`fait_personne`)" % act,
                "action": "Renseigner fonction/organisation/lien (`assistant personne fait %s …`)" % slug,
                "cible": cible,
                "metriques": dict(metriques, nb_faits=0, faits_supposes=[]),
            })
        elif supposes:
            sortie.append({
                "cle": "fiche:personne:%d" % pid,
                "famille": "fiche",
                "score": base_score + 10,
                "titre": "Faits à confirmer : %s" % nom,
                "raison": "%s, %d fait(s) supposé(s)/déduit(s) (%s)" % (act, len(supposes), ", ".join(supposes[:5])),
                "action": "Confirmer ou corriger auprès du titulaire (`assistant personne voir %s`, puis `personne fait`)" % slug,
                "cible": cible,
                "metriques": dict(metriques, nb_faits=nb_faits, faits_supposes=supposes),
            })

        st = p.get("style_statut")
        if st == "propose":
            ids = ", ".join("#%s" % i for i in (p.get("style_ids") or []))
            sortie.append({
                "cle": "style:personne:%d" % pid,
                "famille": "style",
                "score": base_score + 5,
                "titre": "Style proposé à valider : %s" % nom,
                "raison": "%s, proposition de style en attente (%s)" % (act, ids or "propose"),
                "action": "Soumettre au titulaire (`assistant style a-valider`, puis `style valider|refuser --parole …`)",
                "cible": cible,
                "metriques": dict(metriques, style_statut=st, style_ids=list(p.get("style_ids") or [])),
            })
        elif st == "aucun":
            sortie.append({
                "cle": "style:personne:%d" % pid,
                "famille": "style",
                "score": base_score,
                "titre": "Aucun style propre : %s" % nom,
                "raison": "%s, aucun style propre validé ni proposé (défaut `*` seul)" % act,
                "action": "Lire `assistant echanges --personne %s`, puis proposer un style (`style importer` / `style valider`)" % slug,
                "cible": cible,
                "metriques": dict(metriques, style_statut=st),
            })
    return sortie


def detecter_sujets(preflights_libres, sujets_connus_slugs=(), fenetre_jours=FENETRE_JOURS,
                    seuil_pf=SEUIL_SUJET_PREFLIGHTS, seuil_jours=SEUIL_SUJET_JOURS):
    """Signaux `sujet` : sujets libres récurrents en pre-flight (pur).

    preflights_libres : [{sujet_texte, jour}] (sur la fenêtre)
    sujets_connus_slugs : ensemble de slugs/libellés normalisés déjà en table `sujet`.
    """
    connus = {noms.slug(s) for s in (sujets_connus_slugs or ()) if s}
    groupes = {}
    for pf in preflights_libres or []:
        brut = (pf.get("sujet_texte") or "").strip()
        if est_sujet_technique(brut):
            continue
        cle_norm = normaliser_sujet_libre(brut)
        g = groupes.setdefault(cle_norm, {"libelle": brut, "count": 0, "jours": set()})
        g["count"] += 1
        if pf.get("jour"):
            g["jours"].add(pf["jour"])
    sortie = []
    for cle_norm, g in groupes.items():
        if g["count"] < seuil_pf or len(g["jours"]) < seuil_jours:
            continue
        slug_cand = noms.slug(cle_norm)
        if slug_cand in connus:
            continue
        sortie.append({
            "cle": cle_sujet_libre(cle_norm),
            "famille": "sujet",
            "score": 5 * g["count"] + 3 * len(g["jours"]),
            "titre": "Sujet libre récurrent : %s" % g["libelle"],
            "raison": "%d pre-flight(s) sur %d jour(s) distinct(s) sur %d j, absent de la table `sujet`"
                      % (g["count"], len(g["jours"]), fenetre_jours),
            "action": "Proposer au titulaire de cadrer ce sujet (`assistant sujet poser %s …`)" % (slug_cand or "slug"),
            "cible": {"sujet_texte": g["libelle"], "slug_suggere": slug_cand},
            "metriques": {"preflights": g["count"], "jours": len(g["jours"])},
        })
    return sortie


def detecter_dossiers(dossiers, maintenant_iso, seuil_inactif_jours=SEUIL_DOSSIER_INACTIF_JOURS):
    """Signaux `dossier` : dossier ouvert à échéance dépassée OU sans activité depuis >= seuil_inactif_jours (pur).

    dossiers : [{id, titre, etat, echeance, derniere_activite}] (dossiers ouverts uniquement ou filtrés ici).
    """
    now = temps.analyser(maintenant_iso)
    limite = now - timedelta(days=seuil_inactif_jours)
    sortie = []
    for d in dossiers or []:
        if d.get("etat") in ("clos", "abandonne"):
            continue
        did = d["id"]
        titre = d["titre"]
        ech = d.get("echeance")
        ech_depassee = False
        retard_jours = 0
        if ech:
            try:
                dt_ech = temps.analyser(ech)
                if dt_ech < now:
                    ech_depassee = True
                    retard_jours = max(1, int((now - dt_ech).total_seconds() // 86400))
            except ValueError:
                pass
        activite = d.get("derniere_activite")
        inactif = False
        inactif_jours = None
        if activite:
            try:
                dt_act = temps.analyser(activite)
                if dt_act <= limite:
                    inactif = True
                    inactif_jours = int((now - dt_act).total_seconds() // 86400)
            except ValueError:
                pass
        else:
            inactif = True
        if not ech_depassee and not inactif:
            continue
        raisons = []
        if ech_depassee:
            raisons.append("échéance dépassée (%s, +%d j)" % (str(ech)[:10], retard_jours))
        if inactif:
            raisons.append("sans activité depuis %d j" % inactif_jours if inactif_jours is not None else "aucune activité enregistrée")
        score = (60 + min(30, retard_jours)) if ech_depassee else (25 + min(20, (inactif_jours or seuil_inactif_jours) - seuil_inactif_jours))
        sortie.append({
            "cle": "dossier:%d" % did,
            "famille": "dossier",
            "score": score,
            "titre": "Dossier à revoir : #%d %s" % (did, titre),
            "raison": "dossier [%s] — %s" % (d.get("etat") or "ouvert", " ; ".join(raisons)),
            "action": "Clore (`assistant dossier etat %d clos`) ou mettre à jour (`dossier voir %d`)" % (did, did),
            "cible": {"dossier_id": did, "titre": titre, "etat": d.get("etat")},
            "metriques": {"echeance": ech, "retard_jours": retard_jours, "inactif_jours": inactif_jours},
        })
    return sortie


def detecter_mandats(candidats, seuil_validations=SEUIL_MANDAT_VALIDATIONS):
    """Signaux `mandat` : candidat validé >= seuil_validations fois tel quel, 0 refus, pas encore en mandat auto/proposé (pur).

    candidats : [{canal_id, canal_titre, personne_id, personne_nom, sujet_id, sujet_libelle,
                  propositions, validees_telles_quelles, corrigees, refusees, deja_couvert}]
    """
    sortie = []
    for c in candidats or []:
        if c.get("deja_couvert"):
            continue
        val = int(c.get("validees_telles_quelles") or 0)
        ref = int(c.get("refusees") or 0)
        if val < seuil_validations or ref > 0:
            continue
        cid, pid, sid = c.get("canal_id"), c.get("personne_id"), c.get("sujet_id")
        if cid is None and pid is None and sid is None:
            continue
        morceaux = []
        if c.get("personne_nom"):
            morceaux.append(c["personne_nom"])
        if c.get("canal_titre"):
            morceaux.append("canal « %s »" % c["canal_titre"])
        if c.get("sujet_libelle"):
            morceaux.append("sujet « %s »" % c["sujet_libelle"])
        etiquette = " / ".join(morceaux) or cle_mandat(cid, pid, sid)
        sortie.append({
            "cle": cle_mandat(cid, pid, sid),
            "famille": "mandat",
            "score": 4 * val,
            "titre": "Candidat mandat : %s" % etiquette,
            "raison": "%d validation(s) telle(s) quelle(s), %d corrigée(s), 0 refus"
                      % (val, int(c.get("corrigees") or 0)),
            "action": "Proposer un mandat au titulaire (`assistant mandat suggestions`, puis `mandat poser --parole …`)",
            "cible": {"canal_id": cid, "personne_id": pid, "sujet_id": sid,
                      "personne_nom": c.get("personne_nom"), "canal_titre": c.get("canal_titre"),
                      "sujet_libelle": c.get("sujet_libelle")},
            "metriques": {"propositions": int(c.get("propositions") or 0),
                          "validees_telles_quelles": val, "corrigees": int(c.get("corrigees") or 0), "refusees": ref},
        })
    return sortie


def selectionner(signaux, suivis_par_cle, maintenant_iso, limite=PLAFOND_DEFAUT, famille=None, inclure_masques=False):
    """Filtre, trie par score décroissant et applique le plafond (pur).

    Rend {"actifs": [...], "masques": [...], "selection": [...], "par_famille": {famille: n_actifs}}.
    """
    actifs, masques = [], []
    for s in signaux or []:
        if famille and s["famille"] != famille:
            continue
        suivi = (suivis_par_cle or {}).get(s["cle"])
        item = dict(s)
        item["statut_suivi"] = ({"etat": suivi["etat"], "jusqu_a": suivi.get("jusqu_a"),
                                 "raison": suivi.get("raison"), "emis_le": suivi.get("emis_le")}
                                if suivi else None)
        if est_masque(suivi, maintenant_iso):
            masques.append(item)
        else:
            actifs.append(item)
    cle_tri = lambda x: (-x["score"], x["famille"], x["cle"])
    actifs.sort(key=cle_tri)
    masques.sort(key=cle_tri)
    par_famille = {}
    for s in actifs:
        par_famille[s["famille"]] = par_famille.get(s["famille"], 0) + 1
    base = actifs + masques if inclure_masques else actifs
    selection = base[:limite] if limite and limite > 0 else base
    return {"actifs": actifs, "masques": masques, "selection": selection, "par_famille": par_famille}


def est_du(dernier_entretien_iso, maintenant_iso, intervalle_jours=INTERVALLE_ENTRETIEN_JOURS):
    """Un entretien d'apprentissage est-il dû ? Vrai si jamais fait ou si le délai >= intervalle_jours (pur)."""
    if not dernier_entretien_iso:
        return True
    ecart = temps.analyser(maintenant_iso) - temps.analyser(dernier_entretien_iso)
    return ecart >= timedelta(days=int(intervalle_jours))


def bloc_proactif(selection_res, dernier_entretien_iso, maintenant_iso,
                  intervalle_jours=INTERVALLE_ENTRETIEN_JOURS, dernier_paris=None):
    """Bloc `apprentissage` rendu par `accueil` et (quand `du` est vrai) par `preflight ouvrir` (pur)."""
    nb_actifs = len(selection_res.get("actifs") or [])
    nb_masques = len(selection_res.get("masques") or [])
    du = nb_actifs > 0 and est_du(dernier_entretien_iso, maintenant_iso, intervalle_jours)
    sel = list(selection_res.get("selection") or []) if du else []
    consigne = None
    if du:
        consigne = (
            "Entretien d'apprentissage dû (%d signal(aux) actif(s), %d présenté(s)) : lancer le travail de fond — "
            "exécuter `assistant apprentissage signaux`, qualifier en autonomie les confiances `moyenne` évidentes et "
            "les fiches factuelles observables, consulter le titulaire pour les confiances `haute`, "
            "styles, sujets à cadrer et mandats, reporter/ignorer les faux positifs, puis clore la passe avec "
            "`assistant apprentissage marquer-fait`." % (nb_actifs, len(sel))
        )
    return {
        "du": du,
        "dernier_entretien_paris": dernier_paris,
        "intervalle_jours": int(intervalle_jours),
        "nb_signaux": nb_actifs,
        "nb_masques": nb_masques,
        "par_famille": dict(selection_res.get("par_famille") or {}),
        "signaux": sel,
        "consigne": consigne,
        "voir": "`assistant apprentissage signaux`",
    }
