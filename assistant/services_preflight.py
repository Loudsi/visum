"""Pre-flight d'écriture (lot N6) : `preflight ouvrir | confirmer | voir | annuler | lister`.

Demande du titulaire : dès que l'assistant agit vers l'extérieur (message, mail, agenda, réaction), le
système lui donne ses garde-fous, sans contournement possible. L'agent DÉCLARE (canal, destinataires, sujet, engagement) ;
le code RENDS tout ce qui est pertinent (mode, mandat, marque, style du titulaire, faits sur les personnes, décisions,
leçons, derniers échanges, alertes) ; l'agent adapte son texte puis CONFIRME (texte exact lié par sha256) ; `envoyer` et
`reagir` exigent `--preflight <référence>` et la consomment (une fois, validité courte) dans la transaction de
réservation. Lecture pure sauf `ouvrir`, `confirmer`, `annuler` (les seules écritures). Règles pures : noyau/preflight.py.
"""
import json
import re

from . import services_regles as sr
from . import services_style as ss
from .connecteurs import base, registre
from .erreurs import ErreurExterne, ErreurUsage, Refus
from .noyau import depot, preflight as pf, recherche as rch, regles, temps
from .noyau import chat as chatpur, emetteur as em
from .services_memoire import apercu, p, resoudre_personne, trouver, _parole_ligne

ACTIONS_CHAT = ("chat_1a1", "chat_groupe", "notes")
TYPE_CANAL_DE = {"message": ACTIONS_CHAT, "reaction": ACTIONS_CHAT, "mail": ("conversation_mail",), "agenda": ("agenda",)}
EXTRAIT = 200


# ====================================================================== accès base

def lire_reference(texte):
    t = str(texte or "").strip()
    m = re.fullmatch(r"(?i)(?:pf-?)?(\d+)", t)
    if not m:
        raise ErreurUsage("référence de pre-flight illisible « %s » (attendu PF-12 ou 12)" % texte)
    return int(m.group(1))


def libelle_reference(pid):
    return "PF-%d" % pid


def decoder(ligne):
    """Ligne `preflight` -> dict avec JSON décodés (destinataires, contexte, mode)."""
    if ligne is None:
        return None
    d = dict(ligne)
    for c in ("destinataires", "contexte", "mode", "messages_vus"):
        d[c] = json.loads(d[c]) if d.get(c) else ([] if c in ("destinataires", "messages_vus") else None)
    return d


def charger(con, reference):
    if reference is None or str(reference).strip() == "":
        return None
    try:
        pid = lire_reference(reference)
    except ErreurUsage:
        return None
    return decoder(depot.un(con, "SELECT * FROM preflight WHERE id=?", (pid,)))


def verifier(con, reference, demande):
    """Lecture : (pre-flight ou None, refus). `demande` : voir `pf.verifier_consommation` ; `maintenant` y est ajouté ici."""
    ligne = charger(con, reference)
    return ligne, pf.verifier_consommation(ligne, demande, demande["maintenant"])


def consommer(con, ligne, texte_sha, maintenant, envoi_id):
    """DANS la transaction de réservation de l'envoi : consomme le pre-flight (une fois), ou lève Refus (donc annule
    la réservation)."""
    cur = con.execute("UPDATE preflight SET etat='consomme', consomme_le=?, envoi_id=? WHERE id=? AND etat='confirme' "
                      "AND envoi_id IS NULL AND texte_sha256=? AND expire_le>?",
                      (maintenant, envoi_id, ligne["id"], texte_sha, maintenant))
    if cur.rowcount != 1:
        from . import i18n
        raise Refus("preflight_deja_utilise",
                    i18n.t("refus.preflight.deja_utilise", ref=libelle_reference(ligne["id"])),
                    i18n.t("regle.preflight"))


def liberer(con, envoi_id):
    """Échec CERTAIN avant l'envoi (rien n'est parti) : le pre-flight redevient confirmé (dans sa validité), avant que la
    réservation soit supprimée."""
    con.execute("UPDATE preflight SET etat='confirme', envoi_id=NULL, consomme_le=NULL WHERE envoi_id=?", (envoi_id,))


def autorisation_envoi(ligne, canal_ref, maintenant=None):
    """Autorisation opaque pour les fonctions d'écriture du connecteur ; n'existe que pour un pre-flight CONFIRMÉ et
    valide (sinon Refus)."""
    maintenant = maintenant or depot.maintenant()
    etat = pf.etat_effectif(ligne, maintenant) if ligne else None
    if etat != "confirme":
        from . import i18n
        raise Refus("preflight_non_confirme",
                    i18n.t("refus.preflight.non_confirme", etat=etat or "absent"),
                    i18n.t("regle.preflight"))
    return base.creer_autorisation(ligne["id"], ligne["action"], canal_ref)


# ====================================================================== « la discussion a bougé » (lot N18)

CHATS_RELUS = ("chat_1a1", "chat_groupe")


def relire_discussion(con, conn, ligne, depuis_iso):
    """LECTURE Graph (aucune écriture M365) des messages d'autrui arrivés dans le canal du pre-flight depuis `depuis_iso`,
    jamais montrés à l'agent (`ligne["messages_vus"]`). Rend {"nouveaux": [Message], "avertissement": str|None,
    "ignore": str|None}. Jamais pour le chat de notes du titulaire, un agenda ou un canal hors M365. Graph injoignable (ou
    connecteur sans relecture de conversation) : un avertissement, jamais un blocage."""
    canal = depot.un(con, "SELECT * FROM canal WHERE id=?", (ligne["canal_id"],))
    if canal is not None and canal["ref_externe"] == "mail-nouveau":       # canal pseudo des nouveaux mails (lot N19)
        return {"nouveaux": [], "avertissement": None, "ignore": "nouveau mail"}
    if canal is not None and chatpur.est_ref_nouveau(canal["ref_externe"]):  # chat pas encore créé
        return {"nouveaux": [], "avertissement": None, "ignore": "nouveau chat"}
    if canal is None or canal["type"] not in CHATS_RELUS + ("conversation_mail",) or canal["systeme"] != registre.systeme():
        return {"nouveaux": [], "avertissement": None, "ignore": canal["type"] if canal else "canal introuvable"}
    apres = pf.depuis_pour_relecture(depuis_iso)
    try:
        if canal["type"] in CHATS_RELUS:
            lus = conn.lire_chat(canal["ref_externe"], apres, 50)
        else:
            lire = getattr(conn, "lire_conversation", None)
            if lire is None:
                return {"nouveaux": [], "ignore": None,
                        "avertissement": "la discussion n'a pas pu être relue (ce connecteur ne relit pas une conversation mail) : "
                                         "vérifier à la main qu'elle n'a pas bougé"}
            lus = [m for m in lire(canal["ref_externe"], apres) if m.get("recu_le") and m["recu_le"] > apres]
    except Exception as e:      # Graph injoignable, 403, délai : l'indicatif tombe, l'envoi n'est pas bloqué
        return {"nouveaux": [], "ignore": None,
                "avertissement": "la discussion n'a pas pu être relue à Graph (%s) : vérifier à la main qu'elle n'a pas "
                                 "bougé avant d'envoyer" % type(e).__name__}
    gids = [m["ref_message"] for m in lus if m.get("ref_message")]
    connus = {}
    for i in range(0, len(gids), 200):
        morceau = gids[i:i + 200]
        for r in depot.tous(con, "SELECT ref_message, cree_le FROM message WHERE ref_message IN (%s)"
                            % ",".join("?" * len(morceau)), morceau):
            connus[r["ref_message"]] = r["cree_le"]
    return {"nouveaux": pf.messages_a_montrer(lus, connus, depuis_iso, ligne.get("messages_vus")),
            "avertissement": None, "ignore": None}


def noter_montres(con, ligne, nouveaux, maintenant):
    """Enregistre que ces messages ont été montrés à l'agent et que le pre-flight est à reconfirmer."""
    vus = list(ligne.get("messages_vus") or [])
    vus += [m["ref_message"] for m in nouveaux if m["ref_message"] not in vus]
    with depot.transaction(con):
        con.execute("UPDATE preflight SET messages_vus=?, relu_le=?, a_reconfirmer=1 WHERE id=?",
                    (json.dumps(vus), maintenant, ligne["id"]))


def controle_bouge(con, ctx, conn, ligne, depuis_iso, simule=False):
    """Garde-fou INDICATIF de l'envoi (`envoyer`, `reagir`) : relit la discussion, montre les nouveaux messages d'autrui
    (texte entier, secrets masqués) et exige une reconfirmation. Rend {"nouveaux": [présentés], "refus": [...]}. Simulation :
    relit, rapporte, n'exige rien et n'écrit rien."""
    rel = relire_discussion(con, conn, ligne, depuis_iso)
    if rel["avertissement"]:
        ctx.avertir(rel["avertissement"])
    montres = pf.presenter_nouveaux(rel["nouveaux"], p)
    decision = pf.decision_bouge(bool(ligne.get("a_reconfirmer")) and rel["ignore"] is None, rel["nouveaux"], simule)
    refus = []
    if decision == "montrer":
        noter_montres(con, ligne, rel["nouveaux"], ctx.maintenant())
        refus.append({"code": pf.CODE_BOUGE, "regle": "pre-flight : la discussion a bougé (indicatif)",
                      "raison": pf.raison_bouge(montres), "messages": [m["ref_message"] for m in montres]})
    elif decision == "reconfirmer":
        refus.append({"code": pf.CODE_BOUGE, "regle": "pre-flight : la discussion a bougé (indicatif)",
                      "raison": pf.raison_bouge(None, True)})
    return {"nouveaux": montres, "refus": refus, "decision": decision}


# ====================================================================== membres confirmés

def membres_a_confirmer(con, canal, action):
    """Vrai pour un pre-flight: action message ou réaction sur un chat de groupe RÉEL sans garde
    `membres_exacts` — ses membres y sont relus à Graph, montrés, puis liés à la confirmation (empreinte). Le Canal
    automatique (garde : chemin strict inchangé) et les canaux pseudo d'/59 (chat pas encore créé : membres
    contrôlés par le connecteur à la création) restent hors de ce chemin."""
    return (action in ("message", "reaction") and canal is not None and canal["type"] == "chat_groupe"
            and not chatpur.est_ref_nouveau(canal["ref_externe"])
            and not depot.un(con, "SELECT 1 FROM canal_garde WHERE canal_id=? AND type='membres_exacts' "
                                  "AND valide_au IS NULL", (canal["id"],)))


def lire_membres_groupe(ctx, canal):
    """membres d'un chat de groupe relus à Graph (lecture seule), même forme qu'à l'envoi
    (`services_envoi.membres_vus_depuis_connecteur`). Rend (liste ou None si illisible, avertissement ou None) : jamais
    bloquant ici, la confirmation et l'envoi refusent sans eux."""
    from .services_envoi import _connecteur, membres_vus_depuis_connecteur
    try:
        return membres_vus_depuis_connecteur(_connecteur().membres_chat(canal["ref_externe"])), None
    except ErreurExterne as e:
        return None, ("membres de la discussion non relus (%s) : relus à nouveau à la confirmation ; sans eux, "
                      "l'envoi refusera" % e)


# ====================================================================== résolutions

def trouver_canal(con, ref):
    """Canal par id, identifiant externe exact (48:notes), sinon titre EXACT ; un doute est une erreur."""
    ref = str(ref).strip()
    if ref.isdigit():
        r = depot.un(con, "SELECT * FROM canal WHERE id=?", (int(ref),))
        if r:
            return r
    rs = depot.tous(con, "SELECT * FROM canal WHERE ref_externe=?", (ref,)) or \
        depot.tous(con, "SELECT * FROM canal WHERE titre=?", (ref,))
    if not rs:
        raise ErreurUsage("canal « %s » : aucun id, identifiant externe ni titre exact (voir `canal lister`)" % ref)
    if len(rs) > 1:
        raise ErreurUsage("canal « %s » : %d canaux (ids %s), utiliser l'id" % (ref, len(rs), ", ".join(str(x["id"]) for x in rs)))
    return rs[0]


def trouver_sujet(con, ref):
    """(sujet ou None, texte). Slug ou libellé exact -> sujet connu ; sinon texte libre."""
    texte = str(ref or "").strip()
    s = depot.un(con, "SELECT * FROM sujet WHERE slug=?", (texte,)) or \
        depot.un(con, "SELECT * FROM sujet WHERE lower(libelle)=lower(?)", (texte,))
    return s, (s["slug"] if s else texte)


def action_par_defaut(canal_type):
    return {"conversation_mail": "mail", "agenda": "agenda"}.get(canal_type, "message")


# ====================================================================== contexte rendu

def _personne(con, pe, style_res):
    v = depot.un(con, "SELECT * FROM v_index WHERE personne_id=?", (pe["id"],)) or {}
    conf = depot.un(con, "SELECT niveau, raison, source FROM confiance WHERE personne_id=? AND valide_au IS NULL "
                         "ORDER BY id DESC LIMIT 1", (pe["id"],))
    incertains = depot.tous(con, "SELECT attribut, valeur, source FROM fait_personne WHERE personne_id=? AND "
                                 "valide_au IS NULL AND source IN ('suppose','deduit') ORDER BY attribut", (pe["id"],))
    notes = depot.tous(con, "SELECT texte FROM note WHERE objet_table='personne' AND objet_id=? AND valide_au IS NULL "
                            "ORDER BY id DESC LIMIT 5", (pe["id"],))
    return {"id": pe["id"], "slug": pe["slug"], "nom": pe["nom"], "est_titulaire": bool(pe["est_titulaire"]),
            "fonction": v.get("fonction"), "organisation": v.get("organisation"),
            "confiance": conf["niveau"] if conf else None,
            "confiance_detail": ({"raison": conf["raison"], "source": conf["source"]} if conf else None),
            "faits_non_certains": ["%s=%s (%s)" % (f["attribut"], f["valeur"], f["source"]) for f in incertains],
            "derniere_interaction": p(v.get("derniere_interaction")),
            "notes": [apercu(n["texte"], 300) for n in notes],
            "style_validation": style_res["validation"] if style_res else None}


def _style(pe, res):
    s = res["style"]
    portee = res.get("portee", "aucune")
    usage = {"valide": "ton du titulaire validé par lui : à suivre",
             "non_validee": "HYPOTHÈSE d'analyse, non validée par le titulaire : ne pas la présenter comme acquise",
             "aucun": "aucun style connu : ne pas inventer, demander"}[res["validation"]]
    if portee == "defaut" and res["validation"] != "aucun":
        usage = ("STYLE PAR DÉFAUT du titulaire (aucune ligne propre à %s) : son ton général, pas son style avec cette "
                 "personne. " % pe["nom"]) + usage
    elif portee == "groupe" and res["validation"] != "aucun":
        usage = "style de groupe (aucune ligne propre à %s). " % pe["nom"] + usage
    return {"personne": pe["nom"], "validation": res["validation"], "portee": portee, "lignes": res["lignes_utilisees"],
            "tutoiement": s["tutoiement"], "registre": s["registre"], "longueur": s["longueur"], "emojis": s["emojis"],
            "ouverture": s["ouverture"], "cloture": s["cloture"], "langue": s["langue"], "notes": s["notes"],
            "exemples": s["exemples"], "confiance": s["confiance"],
            "usage": usage}


def _decisions(con, pids, canal_id, sujet_id, dossier_ids):
    filtres = [("personne", i) for i in pids] + [("canal", canal_id)] + [("dossier", i) for i in dossier_ids]
    if sujet_id is not None:
        filtres.append(("sujet", sujet_id))
    from .services_memoire import lignes_decisions
    return [d for d in lignes_decisions(con, filtres) if d["portee"]]


def _lecons(con, pids, sujet_id):
    cond, params = ["l.categorie='ton'"], []
    if pids:
        marques = ",".join("?" * len(pids))
        cond.append("j.personne_id IN (%s)" % marques)
        cond.append("l.journal_id IN (SELECT journal_id FROM journal_personne WHERE personne_id IN (%s))" % marques)
        params += list(pids) * 2
    if sujet_id is not None:
        cond.append("j.sujet_id=?")
        params.append(sujet_id)
    rows = depot.tous(con, """SELECT l.id, l.categorie, l.texte FROM lecon l LEFT JOIN journal j ON j.id=l.journal_id
        WHERE l.statut='active' AND (%s) ORDER BY l.id DESC LIMIT 10""" % " OR ".join(cond), params)
    return [{"id": r["id"], "categorie": r["categorie"], "texte": r["texte"]} for r in rows]


def _echanges(con, canal_id, pids, sujet_texte, limite=6, espace_id=None):
    """Références (message_id + extrait de 200 caractères) : FTS5 sur objet et corps (mots du sujet) restreint au canal ou
    aux destinataires, isolés par `espace_id`, puis derniers messages du canal."""
    sortie, vus = [], set()

    def ajouter(m, via):
        if m["id"] in vus or len(sortie) >= limite:
            return
        vus.add(m["id"])
        sortie.append({"message_id": m["id"], "via": via, "recu_paris": p(m["recu_le"]), "auteur": em.auteur_affiche(m),
                       "de_titulaire": em.est_de_titulaire(m), "emetteur": m["emetteur"],
                       "agent": m["emetteur"] in em.DE_AGENT, "canal_id": m["canal_id"], "statut": m["statut"],
                       "extrait": apercu(rch.masquer_secrets((m["corps_texte"] or m["objet"] or "")[:2000]), EXTRAIT)})
    mots = [w for w in re.findall(r"\w+", sujet_texte or "") if len(w) >= 4][:6]
    if mots:
        q = " OR ".join('"%s"' % w for w in mots)
        sql_fts = ("SELECT m.* FROM message_fts JOIN message m ON m.id=message_fts.rowid "
                   "JOIN canal c ON c.id=m.canal_id WHERE message_fts MATCH ?")
        params_fts = [q]
        if espace_id is not None:
            sql_fts += " AND c.espace_id=?"
            params_fts.append(espace_id)
        sql_fts += " ORDER BY m.recu_le DESC LIMIT 40"
        for m in depot.tous(con, sql_fts, tuple(params_fts)):
            if m["canal_id"] == canal_id or m["auteur_personne_id"] in pids:
                ajouter(m, "fts")
    for m in depot.tous(con, "SELECT * FROM message WHERE canal_id=? ORDER BY recu_le DESC LIMIT ?", (canal_id, 5)):
        ajouter(m, "canal")
    return sortie


def _echanges_personne(con, ctx, personnes, espace_id=None):
    """Lot N17 : pour CHAQUE destinataire, ses derniers échanges avec le titulaire, tous canaux confondus, texte entier (voir
    `services_echanges`). Isolé par `espace_id` (zéro fuite cross-espaces). Informe, ne bloque rien."""
    from . import services_echanges as se
    try:
        n = max(1, int(ctx.conf.get("preflight", "echanges_n", fallback="4")))
    except ValueError:
        n = 4
    sortie = []
    for pe in personnes:
        try:
            sortie.append(se.derniers_echanges(con, pe, n, espace_id=espace_id))
        except Exception as e:                                              # noqa: BLE001 : jamais bloquant
            sortie.append({"personne": {"id": pe["id"], "nom": pe["nom"]}, "indisponible": str(e)[:160]})
    return sortie


def contexte_proche(con, ctx, sujet_texte, noms, message, echanges, limite=8, chercher=None, espace_id=None):
    """Bloc INDICATIF (lot N15) : ce que la base contient de proche du sujet, des destinataires et du message auquel on
    répond, par recherche sémantique locale fusionnée au lexical ; hors « derniers échanges » et isolé par `espace_id`."""
    from . import embeddings as emb
    from . import services_recherche as sr_
    texte = " ".join(x for x in [sujet_texte or "", " ".join(noms), (message["corps_texte"] or message["objet"] or "")[:600]
                                 if message else ""] if x).strip()
    try:
        if not texte:
            raise emb.ErreurMoteur("rien à chercher")
        deja = {("message", e["message_id"]) for e in echanges}
        fn = chercher or sr_.chercher
        if message:
            deja.add(("message", message["id"]))
        deja |= {("message", i) for i in sr_.ids_automates(con)}              # newsletters, alertes : jamais en contexte
        if espace_id is not None:
            deja |= {("message", r["id"]) for r in depot.tous(
                con, "SELECT m.id FROM message m JOIN canal c ON c.id=m.canal_id "
                     "WHERE c.espace_id IS NOT NULL AND c.espace_id<>?", (espace_id,))}
            deja |= {("evenement", r["id"]) for r in depot.tous(
                con, "SELECT id FROM evenement WHERE espace_id IS NOT NULL AND espace_id<>?", (espace_id,))}
        res = fn(con, emb.Reglages(ctx.conf), texte, None, limite, None, None, exclure=deja)
        return {"indicatif": True, "note": "indicatif : ne décide rien, à confronter aux faits (secrets masqués dans les extraits)",
                "personnes": res["personnes"][:5],
                "resultats": [dict({k: v for k, v in r.items() if k not in ("rrf", "lexical")},
                                   **({"extrait": apercu(rch.masquer_secrets(r["extrait"]), EXTRAIT)} if r.get("extrait") else {}))
                              for r in res["resultats"]]}
    except Exception as e:                                                  # noqa: BLE001 : jamais bloquant
        return {"indisponible": "recherche indisponible (indicatif)", "raison": str(e)[:160]}


def _mode(con, ctx, canal, pids, sujet_id, mail=False):
    """Mode de la matrice (filtré par espace/compte/outil du canal). `mail` (lot N19) : le défaut système
    `conversation_mail -> jamais` est écarté ; seule une règle plus spécifique peut encore dire `jamais`."""
    inter = [{"personne_id": i, "groupes": sr.groupes_de(con, i)} for i in pids] or [{"personne_id": None, "groupes": []}]
    matrice = sr.charger_matrice(con, ctx.maintenant())
    esp_id, cpt_id, outil = canal.get("espace_id"), canal.get("compte_id"), canal.get("outil")
    matrice = [
        r for r in matrice
        if (r.get("espace_id") is None or esp_id is None or r["espace_id"] == esp_id)
        and (r.get("compte_id") is None or cpt_id is None or r["compte_id"] == cpt_id)
        and (not r.get("outil") or not outil or r["outil"] == outil)
    ]
    mode = regles.resoudre_mode(regles.sans_defaut_mail(matrice) if mail else matrice, {
        "canal_id": canal["id"], "canal_type": canal["type"], "sujet_id": sujet_id, "interlocuteurs": inter})
    mode["explication"] = list(mode["explication"])
    if mail or canal["type"] == "conversation_mail":
        mode = regles.sans_marque_mail(mode)
    if canal["type"] == "notes" and mode["marque"] != "marquee":
        mode["marque"] = "marquee"
        mode["texte_marque"] = None
        mode["explication"].append("chat de notes du titulaire : marque « %s » imposée (Graph signe tout du nom du titulaire)"
                                   % regles.MARQUE_PAR_DEFAUT)
    if sujet_id is not None:
        mode["explication"].append("sujet déclaré pris en compte ici ; à l'envoi, la matrice ne retient que le sujet posé par "
                                   "`message qualifier --sujet`")
    return mode


def _mandat(con, mode):
    if not mode.get("mandat_id"):
        return None
    m = depot.un(con, "SELECT id, titre, engagement, parole_id, expire_le, supervision FROM mandat WHERE id=?",
                 (mode["mandat_id"],))
    if not m:
        return None
    return {"id": m["id"], "titre": m["titre"], "engagement": bool(m["engagement"]), "expire_paris": p(m["expire_le"]),
            "parole": _parole_ligne(con, m["parole_id"]), "supervision": m["supervision"]}


def engagement_du_mandat(con, mode):
    """Vrai si le mandat actif qui porte la ligne de mode applicable a le champ `engagement`."""
    if not mode.get("mandat_id"):
        return False
    m = depot.un(con, "SELECT engagement FROM mandat WHERE id=? AND etat='actif'", (mode["mandat_id"],))
    return bool(m and m["engagement"])


def implication_mode(mode):
    return {"auto": "peut partir seul dans la limite du mandat (supervision et compte rendu selon la phase)",
            "proposition": "exige une proposition validée par le titulaire ou sa parole vérifiée",
            "jamais": "INTERDIT : porter au titulaire"}[mode["envoi"]]


# ====================================================================== commandes

def _qualification_a_chaud_active(conf, espace_slug=None):
    """Vrai si la qualification à chaud est bloquante pour cet espace (ou globalement dans `[preflight]`)."""
    def _vrai(v):
        return str(v or "").strip().lower() in ("1", "true", "oui", "yes", "on")
    if espace_slug and conf.has_option("espace.%s" % espace_slug, "qualification_a_chaud"):
        return _vrai(conf.get("espace.%s" % espace_slug, "qualification_a_chaud"))
    return _vrai(conf.get("preflight", "qualification_a_chaud", fallback="0"))


def _evaluer_qualification(con, ctx, canal, personnes, fiches, echanges_personne, sujet_info, mail, sujet_par_defaut):
    """Construit le bloc `qualification_requise` via le module pur `noyau/qualification.py` (ou None si rien à qualifier)."""
    from .noyau import qualification as qual_pur
    esp_row = depot.un(con, "SELECT slug, categorie FROM espace WHERE id=?", (canal.get("espace_id"),)) \
        if canal.get("espace_id") else None
    esp_slug = esp_row["slug"] if esp_row else None
    esp_cat = esp_row["categorie"] if esp_row else None
    adresses_tit = [a for a in (depot.reglage(con, "adresses_titulaire", "") or "").split(",") if a]
    nom_tit = depot.reglage(con, "titulaire_nom")

    pe_par_id = {x["id"]: x for x in personnes}
    fiches_enrichies = []
    pids_vus = set()
    for f in fiches:
        pid = f["id"]
        pids_vus.add(pid)
        pe = pe_par_id.get(pid) or {}
        faits = depot.tous(con, "SELECT attribut, valeur FROM fait_personne WHERE personne_id=? AND valide_au IS NULL", (pid,))
        mails = [r["valeur"] for r in depot.tous(
            con, "SELECT valeur FROM identite WHERE personne_id=? AND type='mail' AND valide_au IS NULL", (pid,))]
        fiches_enrichies.append(dict(f, nature=pe.get("nature"), faits=faits, adresses=mails))

    # Destinataires mail bruts sans fiche personne en base
    if mail is not None:
        from . import services_mail as sm
        for d in sm.pids_et_destinataires(mail)[1]:
            if d.get("personne_id") is None or d["personne_id"] not in pids_vus:
                fiches_enrichies.append({
                    "id": d.get("personne_id"),
                    "slug": d["adresse"],
                    "nom": d.get("nom") or d["adresse"],
                    "adresse": d["adresse"],
                    "adresses": [d["adresse"]],
                    "est_titulaire": False,
                    "nature": "humain",
                    "confiance": None,
                    "faits": [],
                    "style_validation": None,
                })

    ech_map = {}
    for bloc in echanges_personne or ():
        pe_info = bloc.get("personne") or {}
        if pe_info.get("id") is not None:
            ech_map[pe_info["id"]] = bloc.get("echanges") or []

    return qual_pur.evaluer_qualification(
        fiches_enrichies,
        sujet_info,
        adresses_titulaire=adresses_tit,
        nom_titulaire=nom_tit,
        echanges_par_personne=ech_map,
        categorie_espace=esp_cat,
        espace_slug=esp_slug,
        sujet_par_defaut=sujet_par_defaut,
    ), esp_slug


def cmd_ouvrir(con, args, ctx):
    nouveau_chat = None
    if not args.get("canal") and not args.get("message") and args.get("action") == "message":
        # premier message à une personne : son chat à deux connu, sinon un canal pseudo (le chat Teams n'est
        # créé qu'à l'envoi)
        from . import services_chat
        nouveau_chat = services_chat.preparer_ouverture(con, ctx, args)
        args = dict(args, canal=str(nouveau_chat["canal"]["id"]))
    canal = trouver_canal(con, args["canal"]) if args.get("canal") else None
    message = trouver(con, "message", args["message"], "message") if args.get("message") else None
    if message:       # le canal se déduit du message ; un --canal donné doit être le sien
        canal_message = depot.un(con, "SELECT * FROM canal WHERE id=?", (message["canal_id"],))
        if canal is None:
            canal = canal_message
            args = dict(args, canal=str(canal["id"]))
        elif canal["id"] != canal_message["id"]:
            raise ErreurUsage("--canal #%s diffère du canal du message #%s (canal #%s) : retirer --canal ou corriger --message"
                              % (canal["id"], message["id"], canal_message["id"]))
    action = args.get("action") or ("mail" if args.get("mail_operation") else (action_par_defaut(canal["type"]) if canal else None))
    mail = None
    if args.get("mail_operation"):       # lot N19 : transférer, répondre par mail, créer un mail (destinataires EXACTS)
        if action != "mail":
            raise ErreurUsage("--mail-operation ne va qu'avec --action mail")
        from . import services_mail as sm
        mail = sm.preparer_ouverture(con, ctx, args, message, canal)
        canal = mail["canal"]
        message = mail["message"]
        args = dict(args, canal=str(canal["id"]), destinataire=[x["adresse"] for x in sm.pids_et_destinataires(mail)[1]])
    elif action == "mail" and (args.get("to") or args.get("cc") or args.get("joindre")):
        raise ErreurUsage("--to / --cc / --joindre exigent --mail-operation transferer|repondre|creer")
    agenda = None
    sujet_par_defaut = False
    if action == "agenda":       # lot N10 : écriture d'agenda (canal, destinataires et engagement se déduisent de l'action)
        from . import services_agenda as sa
        agenda = sa.preparer_ouverture(con, ctx, args)
        canal = canal or agenda["canal"]
        sujet_par_defaut = not args.get("sujet")
        args = dict(args, canal=args.get("canal") or str(canal["id"]),
                    destinataire=args.get("destinataire") or agenda["destinataires_defaut"],
                    sujet=args.get("sujet") or ("agenda : %s" % agenda["operation"]))
        if args.get("engagement") == "non" and agenda["analyse"]["engagement"]["requis"] == "oui":
            raise Refus("engagement_sous_declare", "cette écriture d'agenda engage le titulaire (%s) : déclarer --engagement oui "
                        "(refusé sans mandat qui le porte)" % agenda["analyse"]["engagement"]["raison"],
                        "règle globale : jamais d'engagement sans mandat")
    sujet, sujet_texte = trouver_sujet(con, args.get("sujet"))
    erreurs, avertissements = pf.valider_declaration({
        "canal": args.get("canal"), "destinataires": args.get("destinataire"), "sujet": args.get("sujet"),
        "engagement": args.get("engagement"), "action": action, "message": args.get("message"),
        "sujet_connu": (sujet is not None) if str(args.get("sujet") or "").strip() else None})
    if erreurs:
        raise ErreurUsage("déclaration incomplète : " + " ; ".join(erreurs) + "\n" + pf.RAPPEL_ENGAGEMENT)
    if canal["type"] not in TYPE_CANAL_DE[action]:
        raise ErreurUsage("action %s impossible dans un canal de type %s (attendu : %s)"
                          % (action, canal["type"], ", ".join(TYPE_CANAL_DE[action])))
    if message and message["canal_id"] != canal["id"]:
        raise ErreurUsage("le message #%s n'est pas dans le canal #%s" % (message["id"], canal["id"]))
    if action == "reaction" and not message["ref_message"]:
        raise ErreurUsage("message #%s sans identifiant Graph : aucune réaction possible" % message["id"])
    personnes, vus = [], set()
    if mail is not None:       # destinataires déjà résolus en adresses exactes (personnes connues rattachées)
        for ligne in sm.pids_et_destinataires(mail)[1]:
            if ligne["personne_id"] is not None and ligne["personne_id"] not in vus:
                vus.add(ligne["personne_id"])
                personnes.append(depot.un(con, "SELECT * FROM personne WHERE id=?", (ligne["personne_id"],)))
    else:
        for ref in args["destinataire"]:
            pe = resoudre_personne(con, ref, None, exact=True)
            if pe["id"] not in vus:
                vus.add(pe["id"])
                personnes.append(pe)
    pids = [x["id"] for x in personnes if not x["est_titulaire"]]
    sujet_id = sujet["id"] if sujet else None

    mode = _mode(con, ctx, canal, agenda["pids_mode"] if agenda is not None else pids, sujet_id, mail=mail is not None)
    if mail is not None and mode["envoi"] == "auto":
        mode["envoi"] = "proposition"
        mode["explication"].append("mail : aucun mandat n'ouvre l'envoi automatique d'un mail, traité comme « proposition » "
                                   "(validation du titulaire ou parole vérifiée)")
    if agenda is not None:
        from .noyau import agenda as ag
        mode = ag.mode_agenda(mode, agenda["analyse"]["engagement"]["requis"])
    refus = pf.controler_engagement(args["engagement"], engagement_du_mandat(con, mode))
    if refus:
        raise Refus(refus[0]["code"], refus[0]["raison"], refus[0]["regle"], refus=refus)

    reels = [] if mail is not None else \
        [i["personne_id"] for i in sr.interlocuteurs(con, canal, message) if i["personne_id"] is not None]
    nom = lambda i: depot.un(con, "SELECT nom FROM personne WHERE id=?", (i,))["nom"]
    ecart = {"en_trop": [nom(i) for i in pids if reels and i not in reels],
             "manquants": [nom(i) for i in reels if i not in pids]} if reels else {}
    dossiers = depot.tous(con, """SELECT DISTINCT d.id, d.titre, d.etat, d.ne_jamais_relancer FROM dossier d
        LEFT JOIN dossier_personne dp ON dp.dossier_id=d.id WHERE d.etat NOT IN ('clos','abandonne') AND
        (dp.personne_id IN (%s) OR d.sujet_id IS ?) ORDER BY d.id""" % (",".join("?" * len(pids)) or "NULL"),
                          list(pids) + [sujet_id if sujet_id is not None else -1])
    styles, fiches = [], []
    for pe in personnes:
        res = None
        if not pe["est_titulaire"]:
            res = ss.resoudre_pour(con, pe["id"], canal["id"], None, sujet_id)
            styles.append(_style(pe, res))
        fiches.append(_personne(con, pe, res))
    garde = {x["type"] for x in depot.tous(con, "SELECT type FROM canal_garde WHERE canal_id=? AND valide_au IS NULL",
                                           (canal["id"],))}
    # un groupe sans garde montre ses membres relus (le titulaire doit voir à qui l'on répond avant de
    # valider ; l'empreinte se lie à la confirmation)
    a_confirmer = membres_a_confirmer(con, canal, action)
    membres_discussion = avertissement_membres = None
    if a_confirmer:
        membres_discussion, avertissement_membres = lire_membres_groupe(ctx, canal)
        if avertissement_membres:
            ctx.avertir(avertissement_membres)
    alertes, a_demander = pf.assembler_alertes(
        mode, sujet, None if sujet else sujet_texte, fiches, dossiers, message, "mail_op" if mail is not None else action,
        canal["type"], ecart,
        depot.reglage(con, "auto_suspendu", "0") == "1", garde)
    if message is not None and action in ("message", "mail"):       # le titulaire a déjà réagi à ce message
        from .services_envoi import phrase_reactions, reactions_titulaire
        reac = reactions_titulaire(con, [message["id"]])
        if reac:
            alertes = [{"code": "reaction_du_titulaire", "gravite": "attention",
                        "texte": "le titulaire a déjà réagi (%s) : pris en compte, une réponse est-elle utile ?"
                                 % phrase_reactions(reac)}] + list(alertes)
        from .services_etat import ligne_images                     # images collées du message d'origine
        ligne = ligne_images(depot.tous(con, "SELECT id FROM piece WHERE genre='image' AND message_id=?",
                                        (message["id"],)))
        if ligne:
            alertes = [{"code": "images_message", "gravite": "info",
                        "texte": "le message #%s porte %s — la lire avant d'écrire (fichier effacé après lecture)"
                                 % (message["id"], ligne)}] + list(alertes)
    if agenda is not None:
        if sujet_par_defaut:      # le sujet « agenda : <opération> » est un repère, pas un sujet à cadrer
            alertes = [x for x in alertes if x["code"] != "sujet_a_cadrer"]
            a_demander = [x for x in a_demander if not x.startswith("Le sujet « agenda")]
        alertes = alertes + [x for x in agenda["analyse"]["alertes"]]
        a_demander = a_demander + agenda["analyse"]["a_demander"]
        ordre = {"bloquant": 0, "attention": 1, "info": 2}
        alertes.sort(key=lambda x: ordre[x["gravite"]])
    for a in avertissements:
        ctx.avertir(a)
    if mail is not None:
        for a in mail["avertissements"]:
            ctx.avertir(a)
    maintenant = ctx.maintenant()
    expire = pf.calculer_expiration(maintenant)
    mandat = _mandat(con, mode)
    sortie_mode = {"envoi": mode["envoi"], "implication": implication_mode(mode), "marque": mode["marque"],
                   "texte_marque": (mode.get("texte_marque") or regles.MARQUE_PAR_DEFAUT) if mode["marque"] == "marquee" else None,
                   "marque_regle": "« %s » posée EN TÊTE par l'outil, ne jamais l'écrire soi-même" % (
                       mode.get("texte_marque") or regles.MARQUE_PAR_DEFAUT) if mode["marque"] == "marquee"
                   else "ninja : texte sous le nom du titulaire, première personne, sans disclaimer",
                   "mandat": mandat, "regle_mode": mode.get("regle_mode_id"), "explication": mode["explication"]}
    espace_id = canal.get("espace_id")
    compte_id = canal.get("compte_id")
    echanges = _echanges(con, canal["id"], pids, sujet_texte, espace_id=espace_id)
    echanges_personne = _echanges_personne(con, ctx, [x for x in personnes if not x["est_titulaire"]], espace_id=espace_id)
    proche = contexte_proche(con, ctx, sujet_texte, [x["nom"] for x in personnes if not x["est_titulaire"]],
                             message, echanges, espace_id=espace_id)
    sujet_info = {"slug": sujet["slug"], "libelle": sujet["libelle"], "perimetre": sujet["perimetre"]} if sujet \
        else {"texte_libre": sujet_texte, "a_cadrer": True}
    qualif_bloc, esp_slug_qualif = _evaluer_qualification(
        con, ctx, canal, personnes, fiches, echanges_personne, sujet_info, mail, sujet_par_defaut,
    )
    qualif_differee = False
    if qualif_bloc is not None and _qualification_a_chaud_active(ctx.conf, esp_slug_qualif):
        if args.get("qualifier_plus_tard"):
            qualif_differee = True
            ctx.avertir("qualification à chaud différée (--qualifier-plus-tard) : %d personne(s)%s à qualifier" % (
                len(qualif_bloc["personnes_a_qualifier"]),
                " + sujet nouveau" if qualif_bloc.get("sujet_a_cadrer") else "",
            ))
        else:
            n_p = len(qualif_bloc["personnes_a_qualifier"])
            has_s = qualif_bloc.get("sujet_a_cadrer") is not None
            raison = "qualification requise avant ouverture du pre-flight (%s) ; confirmer avec le titulaire ou passer --qualifier-plus-tard" % (
                " + ".join(x for x in (("%d interlocuteur(s)" % n_p) if n_p else None,
                                       "sujet nouveau" if has_s else None) if x)
            )
            raise Refus("qualification_requise", raison, "pre-flight : qualification à chaud", refus=[{
                "code": "qualification_requise",
                "raison": raison,
                "regle": "pre-flight : qualification à chaud",
                "qualification_requise": qualif_bloc,
            }])
    contexte = {
        "action": action, "canal": {"id": canal["id"], "titre": canal["titre"], "type": canal["type"],
                                    "compte_id": compte_id, "espace_id": espace_id, "outil": canal.get("outil")},
        "compte_id": compte_id, "espace_id": espace_id,
        "sujet": sujet_info,
        "engagement": args["engagement"],
        "style": styles, "personnes": [{k: v for k, v in f.items() if k != "style_validation"} for f in fiches],
        "decisions": _decisions(con, pids, canal["id"], sujet_id, [d["id"] for d in dossiers]),
        "lecons": _lecons(con, pids, sujet_id),
        "echanges_recents": echanges, "echanges_personne": echanges_personne, "contexte_proche": proche,
        "dossiers": [{"id": d["id"], "titre": d["titre"], "etat": d["etat"], "ne_jamais_relancer": bool(d["ne_jamais_relancer"])}
                     for d in dossiers],
        "alertes": alertes, "a_demander_au_titulaire": a_demander,
    }
    if agenda is not None:
        contexte["agenda"] = agenda["contexte"]
    if nouveau_chat is not None:
        contexte["nouveau_chat"] = nouveau_chat["rendu"]
    if a_confirmer:
        contexte["membres_chat"] = membres_discussion
    destinataires = [{"personne_id": x["id"], "nom": x["nom"]} for x in personnes]
    colonnes_mail = {}
    if mail is not None:
        destinataires = [{"personne_id": x["personne_id"], "nom": x["nom"], "adresse": x["adresse"]}
                         for x in sm.pids_et_destinataires(mail)[1]]
        colonnes_mail = sm.donnees_pf(mail)
    with depot.transaction(con):
        con.execute("UPDATE preflight SET etat='expire' WHERE etat IN ('ouvert','confirme') AND expire_le<=?", (maintenant,))
        pid = depot.inserer(con, "preflight", {
            "expire_le": expire, "action": action, "canal_id": canal["id"],
            "compte_id": compte_id, "espace_id": espace_id,
            "destinataires": json.dumps(destinataires, ensure_ascii=False), "sujet_id": sujet_id,
            "sujet_texte": sujet_texte, "engagement": args["engagement"], "message_id": message["id"] if message else None,
            "evenement_id": agenda["evenement"]["id"] if agenda and agenda["evenement"] else None,
            "contexte": json.dumps(dict(contexte, mode=sortie_mode), ensure_ascii=False, default=str),
            "mode": json.dumps(mode, ensure_ascii=False, default=str), "etat": "ouvert", "par": ctx.par,
            "cree_le": maintenant, **colonnes_mail})
    en_tete = {}
    if mail is not None:       # lot N19 : la liste EXACTE des destinataires et les alertes de domaine d'abord
        en_tete = {"mail": sm.rendu_ouverture(mail)}
    marque_calculee = {} if agenda is not None else {
        "marque_calculee": regles.phrase_marque(mode["marque"], mode.get("texte_marque"), mail=mail is not None or canal["type"] == "conversation_mail")}
    from . import services_apprentissage as sap
    bloc_appr = sap.bloc_proactif(con, ctx, seulement_si_du=True)
    return {**marque_calculee, **en_tete, "rappel": pf.RAPPEL_ENGAGEMENT, "reference": libelle_reference(pid), "expire_paris": p(expire),
            "valide_minutes": pf.DUREE_MINUTES, "action": action,
            "canal": "%s (#%s, %s)" % (canal["titre"] or canal["ref_externe"], canal["id"], canal["type"]),
            "destinataires": [x["nom"] for x in destinataires], "sujet": sujet_texte,
            "engagement": args["engagement"], "mode": sortie_mode, "style": contexte["style"],
            "personnes": contexte["personnes"], "decisions": contexte["decisions"], "lecons": contexte["lecons"],
            "echanges_recents": contexte["echanges_recents"], "echanges_personne": echanges_personne,
            "contexte_proche": proche,
            "dossiers": contexte["dossiers"], "alertes": alertes, "a_demander_au_titulaire": a_demander,
            **({"qualification_requise": qualif_bloc} if qualif_bloc is not None else {}),
            **({"qualification_differee": True} if qualif_differee else {}),
            **({"apprentissage": bloc_appr} if bloc_appr is not None else {}),
            **({"membres_discussion": membres_discussion} if a_confirmer else {}),
            **({"agenda": contexte["agenda"]} if agenda is not None else {}),
            **({"nouveau_chat": nouveau_chat["rendu"]} if nouveau_chat is not None else {}),
            "etape_suivante": ("`assistant agenda confirmer %s …` (lie l'opération et ses paramètres) : avec tout ça, je "
                               "l'écris dans l'agenda ?" % libelle_reference(pid)) if agenda is not None else
            ("`assistant preflight confirmer %s --texte … --objet …` (lie texte, objet, destinataires to/cc et pièces), puis "
             "`assistant mail %s … --preflight %s` (--proposition ID ou --parole) : avec tout ça, j'envoie ?"
             % (libelle_reference(pid), mail["operation"], libelle_reference(pid))) if mail is not None else
            "adapter le texte à ce contexte, puis `assistant preflight confirmer %s --texte …` "
            "(ou --fichier) : avec tout ça, j'envoie ?" % libelle_reference(pid)}


def _texte(args):
    if args.get("texte") is not None and args.get("fichier"):
        raise ErreurUsage("--texte ou --fichier, pas les deux")
    if args.get("fichier"):
        try:
            with open(args["fichier"], encoding="utf-8") as f:
                return f.read()
        except OSError as e:
            raise ErreurUsage("--fichier illisible : %s" % e)
    return args.get("texte") or ""


def cmd_confirmer(con, args, ctx):
    from . import i18n
    ligne = charger(con, args["reference"])
    if ligne is None:
        raise ErreurUsage(i18n.t("erreur.preflight.introuvable", ref=args["reference"]))
    maintenant = ctx.maintenant()
    etat = pf.etat_effectif(ligne, maintenant)
    if etat not in ("ouvert", "confirme"):
        raise Refus("preflight_" + {"expire": "expire", "consomme": "deja_utilise"}.get(etat, "non_confirme"),
                    i18n.t("refus.preflight.non_confirmable", ref=libelle_reference(ligne["id"]), etat=etat),
                    i18n.t("regle.preflight"))
    bloquantes = [a for a in (ligne["contexte"] or {}).get("alertes", []) if a["gravite"] == "bloquant"]
    if bloquantes:
        details = " ; ".join(a["texte"] for a in bloquantes)
        raise Refus("preflight_alerte_bloquante", i18n.t("refus.preflight.alerte_bloquante", details=details),
                    i18n.t("regle.preflight"),
                    refus=[{"code": "preflight_alerte_bloquante:" + a["code"], "raison": a["texte"],
                            "regle": i18n.t("regle.preflight")} for a in bloquantes])
    refus = pf.controler_engagement(ligne["engagement"], engagement_du_mandat(con, ligne["mode"] or {}))
    if refus:
        raise Refus(refus[0]["code"], refus[0]["raison"], refus[0]["regle"], refus=refus)
    texte = pf.normaliser_texte(_texte(args))
    if ligne["action"] == "reaction":
        try:
            reaction = registre.capacite("valider_reaction")(texte)
        except ValueError as e:
            raise ErreurUsage(i18n.t("erreur.preflight.reaction_texte", detail=e))
        texte = pf.texte_de_reaction(reaction, bool(args.get("retirer")))
    elif ligne["action"] == "agenda":
        if not texte.startswith("agenda:"):
            raise ErreurUsage(i18n.t("erreur.preflight.agenda_texte", ref=libelle_reference(ligne["id"])))
    elif not texte:
        raise ErreurUsage(i18n.t("erreur.preflight.texte_vide"))
    elif ligne.get("mail_operation") is None and (args.get("objet") or args.get("joindre")):
        raise ErreurUsage(i18n.t("erreur.preflight.mail_options"))
    else:
        from .services_envoi import avertissements_texte
        for w in avertissements_texte(texte):
            ctx.avertir(w)
        mode = ligne["mode"] or {}
        if mode.get("marque") != "marquee" and texte.startswith(regles.MARQUE_PAR_DEFAUT):
            raise Refus("marque_manuelle",
                        i18n.t("refus.preflight.marque_manuelle", marque=regles.MARQUE_PAR_DEFAUT),
                        i18n.t("regle.marque_manuelle"))
    contexte = ligne["contexte"] or {}
    if args.get("vu"):
        contexte["vu_par_l_agent"] = args["vu"]
    sha = pf.hash_texte(texte)
    colonnes_mail, rendu_mail = {}, {}
    if ligne.get("mail_operation"):         # lot N19 : lie aussi l'objet, les listes to/cc et les pièces (sha256 d'ici)
        from . import services_mail as sm
        colonnes_mail, rendu_mail = sm.preparer_confirmation(con, ctx, ligne, args)
    # lot N18 : la discussion a-t-elle bougé depuis l'ouverture ? Indicatif : on montre, on note, l'agent reconfirme.
    from . import services_envoi
    if ligne["action"] == "message" and not ligne.get("mail_operation"):     # trop long pour Teams, rien à confirmer
        mode_pf = ligne["mode"] or {}
        trop = services_envoi.controle_taille_teams(
            services_envoi.html_message(texte, mode_pf.get("marque"), mode_pf.get("texte_marque")))[0]
        if trop:
            raise Refus(trop[0]["code"], trop[0]["raison"], trop[0]["regle"], refus=trop)
    bouge = controle_bouge(con, ctx, services_envoi._connecteur(), ligne, ligne["cree_le"])
    if bouge["decision"] == "montrer":
        r = bouge["refus"][0]
        raise Refus(r["code"], r["raison"], r["regle"], refus=bouge["refus"])
    # un groupe sans garde relit ses membres une dernière fois et lie leur empreinte à la confirmation ;
    # un membre apparu ensuite (entre ici et l'envoi) = refus à l'envoi
    canal_pf = depot.un(con, "SELECT * FROM canal WHERE id=?", (ligne["canal_id"],))
    a_confirmer_pf = membres_a_confirmer(con, canal_pf, ligne["action"])
    membres_confirmes = None
    if a_confirmer_pf:
        membres, avertissement_membres = lire_membres_groupe(ctx, canal_pf)
        if avertissement_membres:
            ctx.avertir(avertissement_membres)
        membres_confirmes = pf.membres_normalises(membres) if membres else None
        if membres_confirmes:
            anciens = pf.membres_normalises(contexte.get("membres_chat"))
            if anciens and anciens != membres_confirmes:
                ctx.avertir(i18n.t("warn.preflight.membres_changes", membres=", ".join(membres_confirmes)))
            contexte["membres_chat"] = membres_confirmes
            contexte["empreinte_membres"] = pf.empreinte_membres(membres_confirmes)
        else:
            contexte["membres_chat"] = None
            contexte.pop("empreinte_membres", None)
    with depot.transaction(con):
        extra = "".join(", %s=?" % c for c in colonnes_mail)
        cur = con.execute("UPDATE preflight SET etat='confirme', texte_sha256=?, texte_confirme=?, confirme_le=?, "
                          "contexte=?, a_reconfirmer=0" + extra + " WHERE id=? AND etat IN ('ouvert','confirme') "
                          "AND envoi_id IS NULL",
                          (sha, texte, maintenant, json.dumps(contexte, ensure_ascii=False, default=str),
                           *colonnes_mail.values(), ligne["id"]))
        if cur.rowcount != 1:
            raise Refus("preflight_deja_utilise", i18n.t("refus.preflight.deja_consomme"), i18n.t("regle.preflight"))
    rendu_teams = {}
    if ligne["action"] == "message" and not ligne.get("mail_operation"):     # le HTML qui partira, à relire
        mode_pf = ligne["mode"] or {}
        html = services_envoi.html_message(texte, mode_pf.get("marque"), mode_pf.get("texte_marque"))
        rendu_teams = {"html_teams": html, "taille_html_octets": len(html.encode("utf-8")),
                       "limite_html_octets": services_envoi.LIMITE_HTML_TEAMS}
        if services_envoi.controle_taille_teams(html)[1]:      # le refus, lui, est rendu avant toute écriture
            ctx.avertir(services_envoi.controle_taille_teams(html)[1])
    return {**({"mail": rendu_mail} if rendu_mail else {}), **rendu_teams,
            **({"membres_confirmes": membres_confirmes} if a_confirmer_pf else {}),
            "reference": libelle_reference(ligne["id"]), "etat": "confirme", "expire_paris": p(ligne["expire_le"]),
            "texte_sha256": sha, "taille": len(texte), "action": ligne["action"],
            "suite": ("l'envoi doit porter exactement ce texte, cet objet, ces destinataires et ces pièces : `assistant mail %s … "
                      "--preflight %s`" % (ligne["mail_operation"], libelle_reference(ligne["id"]))) if ligne.get("mail_operation")
            else "l'envoi doit porter exactement ce texte : `assistant envoyer … --preflight %s`"
                     % libelle_reference(ligne["id"]) if ligne["action"] != "reaction"
            else "`assistant reagir --message %s --reaction … --preflight %s`" % (ligne["message_id"], libelle_reference(ligne["id"]))}


def _resume(l, maintenant):
    return {"reference": libelle_reference(l["id"]), "etat": pf.etat_effectif(l, maintenant), "action": l["action"],
            "canal": l["canal_id"], "destinataires": [d["nom"] for d in l["destinataires"]], "sujet": l["sujet_texte"],
            "engagement": l["engagement"], "message": l["message_id"], "cree_paris": p(l["cree_le"]),
            "expire_paris": p(l["expire_le"]), "confirme_paris": p(l["confirme_le"]), "consomme_paris": p(l["consomme_le"]),
            "envoi": l["envoi_id"], "par": l["par"], "evenement": l.get("evenement_id")}


def cmd_voir(con, args, ctx):
    l = charger(con, args["reference"])
    if l is None:
        raise ErreurUsage("pre-flight %s introuvable" % args["reference"])
    sortie = _resume(l, ctx.maintenant())
    sortie["texte_sha256"] = l["texte_sha256"]
    sortie["texte_confirme"] = l["texte_confirme"]
    sortie["contexte_rendu"] = l["contexte"]
    return sortie


def cmd_annuler(con, args, ctx):
    l = charger(con, args["reference"])
    if l is None:
        raise ErreurUsage("pre-flight %s introuvable" % args["reference"])
    with depot.transaction(con):
        cur = con.execute("UPDATE preflight SET etat='annule' WHERE id=? AND etat IN ('ouvert','confirme') "
                          "AND envoi_id IS NULL", (l["id"],))
    if cur.rowcount != 1:
        raise ErreurUsage("pre-flight %s : état %s, rien à annuler" % (libelle_reference(l["id"]),
                                                                       pf.etat_effectif(l, ctx.maintenant())))
    return {"reference": libelle_reference(l["id"]), "etat": "annule"}


def cmd_lister(con, args, ctx):
    maintenant = ctx.maintenant()
    lignes = [decoder(x) for x in depot.tous(con, "SELECT * FROM preflight ORDER BY id DESC LIMIT ?", (args.get("limite") or 20,))]
    sortie = [_resume(l, maintenant) for l in lignes]
    if args.get("etat"):
        sortie = [s for s in sortie if s["etat"] == args["etat"]]
    return {"preflights": sortie, "total": len(sortie)}


_ENG = ("--engagement", {"choices": pf.ENGAGEMENTS, "help": "OBLIGATOIRE : ce texte engage-t-il le titulaire (staffing, chiffres, "
                                                               "coûts, réunion, prise en charge d'un sujet) ? « oui » refusé sans mandat"})
COMMANDES = [
    {"nom": "preflight ouvrir",
     "aide": "déclare une écriture (canal, destinataires, sujet, engagement) : rend règles, ton du titulaire, faits, alertes",
     "args": [("--canal", {"help": "id, identifiant externe (48:notes) ou titre exact ; facultatif si --message (déduit du message)"}),
              ("--destinataire", {"action": "append", "help": "personne (id, slug, nom exact), répétable ; le titulaire pour son chat de notes"}),
              ("--titre-discussion", {"help": "nom (topic) de la NOUVELLE discussion à plusieurs (sans --canal ni --message, 2 "
                                              "destinataires ou plus ;), facultatif"}),
              ("--sujet", {"help": "slug connu ou texte libre (signalé « à cadrer »)"}),
              ("--message", {"type": int, "help": "message auquel on répond (obligatoire pour une réaction) ; sans --canal ni "
                                                  "--message, `--action message --destinataire P` vise le chat à deux avec P "
                                                  "(créé à l'envoi s'il n'existe pas) ; plusieurs --destinataire : "
                                                  "une nouvelle discussion à plusieurs"}),
              ("--action", {"choices": pf.ACTIONS, "help": "défaut selon le canal : message, mail ou agenda"}),
              ("--operation", {"choices": ("repondre", "creer", "modifier", "supprimer", "reunion"),
                               "help": "agenda : l'écriture déclarée (engagement calculé par le code) ; reunion = réunion avec "
                                       "invités et lien Teams, creer = bloc sans invité"}),
              ("--invite", {"action": "append", "help": "agenda, reunion : invité requis, adresse ou personne (répétable) ; "
                                                        "la liste EXACTE est liée à la confirmation"}),
              ("--facultatif", {"action": "append", "help": "agenda, reunion : invité facultatif (répétable)"}),
              ("--sans-teams", {"action": "store_true", "dest": "sans_teams", "help": "agenda, reunion : sans lien Teams"}),
              ("--evenement", {"help": "agenda : id en base, id Graph ou ical_uid (sauf creer)"}),
              ("--reponse", {"choices": ("accepter", "decliner", "provisoire"), "help": "agenda, repondre"}),
              ("--champs", {"help": "agenda, modifier : champs changés (debut,fin,sujet…) ; sans : horaire supposé changer"}),
              ("--debut", {"help": "agenda, creer/modifier : pour chiffrer les conflits (heure locale)"}), ("--fin", {}),
              ("--montre-comme", {"dest": "montre_comme"}),
              ("--prive", {"action": "store_true", "help": "agenda, creer/modifier : événement privé (sensitivity private)"}),
              ("--journee", {"help": "agenda, creer/modifier : journée entière AAAA-MM-JJ[..AAAA-MM-JJ] (remplace --debut/--fin)"}),
              ("--agenda", {"help": "agenda, creer/reunion/modifier : nom ou identifiant de l'agenda cible (défaut primary)"}),
              ("--espace", {"help": "espace cible (slug ou nom)"}),
              ("--compte", {"help": "compte cible (slug ou identifiant)"}),
              ("--connecteur", {"help": "connecteur cible (ex. m365, gmail)"}),
              ("--qualifier-plus-tard", {"action": "store_true", "dest": "qualifier_plus_tard",
                                         "help": "soupape d'urgence : laisse passer le pre-flight même si un interlocuteur ou sujet n'est pas encore qualifié"}),
              ("--mail-operation", {"choices": ("transferer", "repondre", "creer"), "dest": "mail_operation",
                                    "help": "mail (--action mail) : transférer un mail reçu, y répondre ou en créer un ; "
                                            "--to / --cc EXPLICITES (adresse ou personne), jamais ceux du mail d'origine"}),
              ("--to", {"action": "append", "help": "mail : destinataire principal, adresse ou personne (répétable)"}),
              ("--cc", {"action": "append", "help": "mail : copie, adresse ou personne (répétable)"}),
              ("--joindre", {"action": "append", "help": "mail : fichier local à joindre (répétable), affiché avec son sha256"}),
              _ENG],
     "fn": cmd_ouvrir},
    {"nom": "preflight confirmer", "aide": "lie le texte exact (sha256) : « avec tout ça, j'envoie » ; état confirmé",
     "args": [("reference", {}), ("--texte", {"help": "texte final (réaction : l'emoji)"}), ("--fichier", {}),
              ("--retirer", {"action": "store_true", "help": "réaction : retrait"}),
              ("--objet", {"help": "mail : l'objet, lié à la confirmation (obligatoire pour un nouveau mail)"}),
              ("--joindre", {"action": "append", "help": "mail : redéclare les pièces (sinon celles déclarées à l'ouverture, relues ici)"}),
              ("--vu", {"help": "ce que j'ai pris en compte (gardé pour l'audit)"})],
     "fn": cmd_confirmer},
    {"nom": "preflight voir", "aide": "un pre-flight, son contexte rendu et son état", "args": [("reference", {})], "fn": cmd_voir},
    {"nom": "preflight annuler", "aide": "annule un pre-flight non consommé", "args": [("reference", {})], "fn": cmd_annuler},
    {"nom": "preflight lister", "aide": "pre-flights récents (états calculés à l'instant)",
     "args": [("--etat", {"choices": ("ouvert", "confirme", "consomme", "expire", "annule")}), ("--limite", {"type": int})],
     "fn": cmd_lister},
]
