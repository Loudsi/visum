"""Services de lecture et de tenue : état, réveils, à-traiter, messages, pièces, contexte.

Le SQL vit ici ; la mise en forme est isolée en fonctions pures (testées dans tests/test_services_lecture.py).
Écritures : `depot.*` dans `depot.transaction`, seulement pour la prise en compte d'un réveil, le statut
d'un message, la marque « pièce lue », la remise à jour de l'id Graph d'un mail déplacé (:
`piece lire`, `message voir --frais` sur un id périmé) et la clôture d'un point (`clore_point`). Une lecture ne
change jamais l'état (exceptions voulues : `reveil voir`, `piece lire`, `message voir --frais` sur un id Graph
périmé) ; le README les liste.
"""
import os
import re
from datetime import timedelta

from . import collecte, plateforme, services_memoire as mem
from .connecteurs import registre
from .erreurs import ErreurUsage
from .noyau import depot, regles, temps
from .noyau import emetteur as em

p = mem.p
apercu = mem.apercu

STATUTS_MESSAGE = ("nouveau", "a_lire", "a_repondre", "propose", "envoye", "clos", "ignore")
STATUTS_OUVERTS = ("nouveau", "a_lire", "a_repondre", "propose")
RANG_URGENCE = {"immediate": 0, "point": 1, "aucune": 2}
DOSSIER_PIECES = plateforme.dossier_pieces()      # Windows : %LOCALAPPDATA%\\assistant\\pieces


def chemin_ecritures():
    """`ecritures.log` : ASSISTANT_ECRITURES_LOG d'abord, sinon le défaut du système."""
    return os.environ.get("ASSISTANT_ECRITURES_LOG") or plateforme.chemin_ecritures_log()


def chemin_pieces():
    """Dossier des pièces téléchargées : ASSISTANT_PIECES d'abord, sinon le défaut du système."""
    return os.environ.get("ASSISTANT_PIECES") or DOSSIER_PIECES


# ---------------------------------------------------------------- aides pures
def cle_tri_a_traiter(m):
    """Urgence (immédiate d'abord), puis ancienneté (le plus vieux d'abord), puis id."""
    return (RANG_URGENCE.get(m.get("urgence"), 3), m.get("recu_le") or "", m.get("id") or 0)


def trier_a_traiter(messages):
    return sorted(messages, key=cle_tri_a_traiter)


def bornes_jour_paris(maintenant_iso):
    """(début, fin) UTC ISO du jour local qui contient `maintenant_iso`."""
    d = temps.vers_local(maintenant_iso).replace(tzinfo=None, hour=0, minute=0, second=0, microsecond=0)
    return temps.vers_utc_iso(temps.localiser(d)), temps.vers_utc_iso(temps.localiser(d + timedelta(days=1)))


def requete_fts(texte):
    """Texte libre -> requête FTS5 sûre : chaque mot entre guillemets (ET). Lève ErreurUsage si vide."""
    mots = re.findall(r"\w+", texte or "", flags=re.UNICODE)
    if not mots:
        raise ErreurUsage("texte de recherche vide")
    return " ".join('"%s"' % m for m in mots)


def resume_mode(mode, parole=None):
    if not mode:
        return None
    return {"envoi": mode["envoi"], "marque": mode["marque"], "mandat": mode.get("mandat_id"),
            "regle_mode": mode.get("regle_mode_id"), "parole": parole}


def resume_message(m, canal=None, mode=None):
    """Forme courte d'un message pour l'agent (heures locales)."""
    return {
        "id": m["id"], "canal": (canal or {}).get("titre"), "canal_type": (canal or {}).get("type"),
        "auteur": m.get("auteur_nom") or m.get("auteur_mail"), "de_titulaire": bool(m.get("de_titulaire")),
        "emetteur": m.get("emetteur"), "etiquette": em.etiquette(m.get("emetteur")),
        "recu_paris": p(m.get("recu_le")), "objet": m.get("objet"), "apercu": apercu(m.get("corps_texte")),
        "statut": m.get("statut"), "urgence": m.get("urgence"), "pieces": bool(m.get("a_pieces")),
        "sujet_id": m.get("sujet_id"), "dossier_id": m.get("dossier_id"),
        "relance_paris": p(m.get("echeance_relance")), "mode": mode,
    }


def formater_octets(n):
    return "%d o" % n if n < 1024 else "%.1f Ko" % (n / 1024) if n < 1024 ** 2 else "%.1f Mo" % (n / 1024 ** 2)


def ligne_images(images):
    """Signalement des images d'un message pour l'agent (pur) : « 1 image : `assistant piece lire 812` »
    (une commande par image) ; None si aucune. L'image téléchargée s'EFFACE après lecture."""
    if not images:
        return None
    n = len(images)
    return "%d image%s : %s" % (n, "" if n == 1 else "s",
                                ", ".join("`assistant piece lire %s`" % i["id"] for i in images))


def permissions_octal(mode):
    return oct(mode & 0o777)[2:].zfill(3)


# ---------------------------------------------------------------- aides base
def _connecteur():
    return registre.actif()


def _canaux(con):
    return {c["id"]: c for c in depot.tous(con, "SELECT * FROM canal")}


def _poser_curseur(con, systeme, cle, valeur, maintenant):
    ligne = depot.un(con, "SELECT id FROM curseur WHERE systeme=? AND cle=?", (systeme, cle))
    if ligne:
        depot.modifier(con, "curseur", ligne["id"], {"valeur": str(valeur), "maj_le": maintenant})
    else:
        depot.inserer(con, "curseur", {"systeme": systeme, "cle": cle, "valeur": str(valeur), "maj_le": maintenant})


def _curseur(con, systeme, cle):
    r = depot.un(con, "SELECT valeur FROM curseur WHERE systeme=? AND cle=?", (systeme, cle))
    return r["valeur"] if r else None


def mode_message(con, m, canal=None, matrice=None):
    """Mode d'envoi calculé par la matrice pour un message (None si on ne peut pas le calculer)."""
    try:
        canal = canal or depot.un(con, "SELECT * FROM canal WHERE id=?", (m["canal_id"],))
        if matrice is None:
            matrice = depot.matrice_a(con, depot.maintenant())
        pid = m.get("auteur_personne_id")
        groupes = [g["groupe_id"] for g in depot.tous(
            con, "SELECT groupe_id FROM groupe_membre WHERE personne_id=? AND valide_au IS NULL", (pid,))] if pid else []
        contexte = {"canal_id": m["canal_id"], "canal_type": canal["type"] if canal else None,
                    "sujet_id": m.get("sujet_id") if m.get("sujet_source") == "explicite" else None,
                    "interlocuteurs": [{"personne_id": pid, "groupes": groupes}]}
        mode = regles.resoudre_mode(matrice, contexte)
        parole = None
        if mode.get("mandat_id"):
            ma = depot.un(con, "SELECT parole_id FROM mandat WHERE id=?", (mode["mandat_id"],))
            parole = mem._parole_ligne(con, ma["parole_id"]) if ma else None
        resume = resume_mode(mode, parole)
        si = regles.auto_si_qualifie(matrice, contexte, sujet_pressenti=m.get("sujet_id"))
        if si:      # « jamais » tant que le sujet n'est pas qualifié, pas une interdiction
            resume["sujet_a_qualifier"] = {
                "sujet_herite": m.get("sujet_id") if m.get("sujet_source") != "explicite" else None,
                "si_qualifie": si,
                "lecture": "%s tant que le sujet n'est pas qualifié (seul `message qualifier --sujet` engage la matrice) ; "
                           "qualifié %s : %s/%s (mandat #%s)" % (mode["envoi"], "#%s" % si[0]["sujet_id"], si[0]["envoi"],
                                                                 si[0]["marque"], si[0]["mandat_id"])}
        return resume
    except Exception:       # le mode est un confort de lecture : ne casse jamais la commande
        return None


def _messages_resumes(con, lignes, canaux=None):
    canaux = canaux or _canaux(con)
    matrice = depot.matrice_a(con, depot.maintenant())
    return [resume_message(m, canaux.get(m["canal_id"]), mode_message(con, m, canaux.get(m["canal_id"]), matrice))
            for m in lignes]


def _message(con, ident):
    return mem.trouver(con, "message", ident)


# ---------------------------------------------------------------- chat de notes
def etat_notes(con, conf):
    """Collecte du chat de notes du titulaire (`collecte.chats_notes`) : canal connu ?, section amorcée ?, dernier message vu
    (heure locale, de qui), réveil `titulaire` ouvert. Lecture seule."""
    from . import collecte
    sortie = []
    curseurs = collecte.lire_curseurs(con, registre.systeme())
    for ref in collecte.refs_notes_configurees(conf.get("collecte", "chats_notes")):
        c = depot.un(con, "SELECT id, type FROM canal WHERE systeme=? AND ref_externe=?", (registre.systeme(), ref))
        ligne = {"ref": ref, "canal": c and c["id"], "canal_type": c and c["type"],
                 "section_amorcee": "notes" in curseurs, "messages": 0, "dernier_message_paris": None, "dernier_de": None,
                 "dernier_de_titulaire_paris": None}
        if c:
            ligne["messages"] = depot.un(con, "SELECT COUNT(*) AS n FROM message WHERE canal_id=?", (c["id"],))["n"]
            d = depot.un(con, "SELECT recu_le, de_titulaire FROM message WHERE canal_id=? ORDER BY recu_le DESC, id DESC LIMIT 1",
                         (c["id"],))
            if d:
                ligne["dernier_message_paris"] = p(d["recu_le"])
                ligne["dernier_de"] = "titulaire" if d["de_titulaire"] else "assistant"
            dl = depot.un(con, "SELECT MAX(recu_le) AS r FROM message WHERE canal_id=? AND de_titulaire=1 AND COALESCE(emetteur,'titulaire')='titulaire'", (c["id"],))
            ligne["dernier_de_titulaire_paris"] = p(dl["r"]) if dl and dl["r"] else None
        sortie.append(ligne)
    return sortie


# ---------------------------------------------------------------- etat
#  en service (16/10/2026 13h35 Paris) : avant, les envois passaient par m365.py et n'ont pas de ligne `envoi`
AUDIT_DEPUIS = "2026-10-16T11:35:00Z"


def audit_ecritures(con, maintenant):
    """`ecritures.log` contre `envoi` sur 24 h (lecture seule) ; None si le journal est illisible."""
    chemin = chemin_ecritures()
    depuis = temps.vers_utc_iso(temps.analyser(maintenant) - timedelta(hours=24))
    depuis = max(depuis, AUDIT_DEPUIS)
    try:
        with open(chemin, encoding="utf-8") as f:
            lignes = f.read().splitlines()
    except OSError:
        lignes = []
    n = depot.un(con, "SELECT COUNT(*) AS n FROM envoi WHERE simule=0 AND le>=?", (depuis,))["n"]
    from .noyau import preflight as pfl
    return pfl.comparer_journal_envois(lignes, n, depuis)


def etat(con, args, ctx):
    passe = depot.un(con, "SELECT * FROM passe ORDER BY id DESC LIMIT 1")
    echecs = depot.tous(con, "SELECT * FROM passe WHERE erreurs IS NOT NULL AND erreurs<>'' ORDER BY id DESC LIMIT 5")
    consecutifs = 0
    for r in depot.tous(con, "SELECT erreurs FROM passe ORDER BY id DESC LIMIT 20"):
        if r["erreurs"]:
            consecutifs += 1
        else:
            break

    def passe_resume(x):
        return {"id": x["id"], "debut": p(x["debut"]), "fin": p(x["fin"]), "connecteur": x["connecteur"],
                "nouveaux": x["nouveaux"], "mode": x["mode"], "erreurs": x["erreurs"]}

    mandats = depot.tous(con, "SELECT * FROM mandat WHERE etat='actif' AND (expire_le IS NULL OR expire_le>?) ORDER BY id",
                         (ctx.maintenant(),))
    reveils = depot.tous(con, "SELECT * FROM reveil WHERE suite IS NULL ORDER BY id")
    try:
        d = _connecteur().droits()
        droits = {"valide": d.get("valide"), "expire_paris": p(d.get("expire_le")),
                  "scopes": sorted(d.get("scopes") or []), "erreur": d.get("erreur")}
    except Exception as e:
        droits = {"valide": None, "expire_paris": None, "scopes": [], "erreur": "droits illisibles : %s" % type(e).__name__}
        ctx.avertir(droits["erreur"])
    chemin = (depot.un(con, "PRAGMA database_list") or {}).get("file") or \
        next((r[2] for r in con.execute("PRAGMA database_list") if r[2]), None)
    base = {"chemin": chemin}
    windows = plateforme.systeme() == plateforme.WINDOWS
    if chemin and os.path.exists(chemin):
        st = os.stat(chemin)
        base["taille"] = formater_octets(st.st_size)
        if not windows:
            base["permissions"] = permissions_octal(st.st_mode)
            if st.st_mode & 0o077:
                ctx.avertir("la base est lisible par d'autres que le titulaire (permissions %s, attendu 600)" % base["permissions"])
    if windows:
        # chmod ne protège rien sous Windows ; l'ACL réservée au titulaire est posée par installer.ps1 sur les
        # dossiers de configuration et d'état (les fichiers en héritent) : on dit si elle manque
        d = plateforme.dossiers()
        a_voir = [d["conf"], d["etat"], d["conf_m365"], d["etat_m365"]] + ([os.path.dirname(chemin)] if chemin else [])
        alertes = plateforme.alertes_protection(list(dict.fromkeys(a_voir)))
        base["protection"] = "acl à revoir" if alertes else "acl réservée au titulaire"
        for dossier, probleme in alertes:
            ctx.avertir("dossier %s : %s ; relancer plateforme\\windows\\installer.ps1" % (dossier, probleme))
    audit = audit_ecritures(con, ctx.maintenant())
    if audit and not audit["coherent"]:
        ctx.avertir("audit des écritures : %d ligne(s) dans ecritures.log, %d envoi(s) en base sur 24 h (écart %+d) : écriture "
                    "hors de l'application ou trace manquante" % (audit["lignes_journal"], audit["envois_en_base"], audit["ecart"]))
    return {
        "audit_ecritures": audit,
        "derniere_passe": passe_resume(passe) if passe else None,
        "echecs_recents": [passe_resume(x) for x in echecs], "echecs_consecutifs": consecutifs,
        "mode_collecte": depot.reglage(con, "mode_collecte"),
        "auto_suspendu": depot.reglage(con, "auto_suspendu") == "1",
        "phase": depot.reglage(con, "phase"),
        "mandats_actifs": [{"id": m["id"], "titre": m["titre"], "origine": m["origine"], "supervision": m["supervision"],
                            "actif_du": p(m["actif_du"]), "expire_le": p(m["expire_le"])} for m in mandats],
        "reveils_ouverts": [{"id": r["id"], "motif": r["motif"], "le": p(r["le"]), "pris_en_compte": bool(r["pris_en_compte_le"])}
                            for r in reveils],
        "chats_notes": etat_notes(con, ctx.conf),
        "canaux_reactifs": [{"canal": c["id"], "type": c["type"], "titre": c["titre"],
                             "reactif_jusqu_a": p(c["reactif_jusqu_a"])}
                            for c in collecte.canaux_reactifs(con, ctx.maintenant())],     # 
        "reveils_titulaire_ouverts": [r["id"] for r in reveils if r["motif"] == "titulaire" and not r["pris_en_compte_le"]],
        "droits": droits, "base": base,
    }


# ---------------------------------------------------------------- réveils
def _reveil(con, n):
    return mem.trouver(con, "reveil", n, "réveil")


def reveil_voir(con, args, ctx):
    r = _reveil(con, args["numero"])
    canaux = _canaux(con)
    lignes = depot.tous(con, """SELECT m.* FROM reveil_message rm JOIN message m ON m.id=rm.message_id
        WHERE rm.reveil_id=? ORDER BY m.recu_le""", (r["id"],))
    messages = _messages_resumes(con, lignes, canaux)
    images_par_message = {}
    if lignes:
        for x in depot.tous(con, "SELECT id, message_id FROM piece WHERE genre='image' AND message_id IN (%s)"
                            % ",".join("?" * len(lignes)), [m["id"] for m in lignes]):
            images_par_message.setdefault(x["message_id"], []).append(x)
    for res, m in zip(messages, lignes):
        # décision du titulaire (16/10) : le code signale, l'agent lit TOUT à la source — texte intégral, pas d'aperçu
        res.pop("apercu", None)
        res["corps_texte"] = m["corps_texte"]
        res["images"] = ligne_images(images_par_message.get(m["id"]))     # 
        recent = depot.tous(con, """SELECT auteur_nom, de_titulaire, emetteur, recu_le, corps_texte FROM message
            WHERE canal_id=? AND recu_le<? AND id<>? ORDER BY recu_le DESC LIMIT 3""", (m["canal_id"], m["recu_le"], m["id"]))
        res["avant"] = [{"auteur": em.auteur_affiche(x), "emetteur": x["emetteur"], "recu_paris": p(x["recu_le"]),
                         "corps_texte": x["corps_texte"]} for x in reversed(recent)]
        res["liens"] = {"source_message": m["ref_message"], "source_conversation": m["ref_conversation"]}
    premiere_fois = r["pris_en_compte_le"] is None
    if premiere_fois:
        with depot.transaction(con):
            depot.modifier(con, "reveil", r["id"], {"pris_en_compte_le": ctx.maintenant()}, par=ctx.par)
    return {"reveil": r["id"], "motif": r["motif"], "detail": r["detail"], "le": p(r["le"]),
            "pris_en_compte_paris": p(r["pris_en_compte_le"] or ctx.maintenant()), "premier_appel": premiere_fois,
            "suite": r["suite"], "messages": messages}


def cle_point(point, instant_iso):
    """Clé d'un point : « AAAA-MM-JJ 8h » (jour local de l'instant)."""
    return "%s %s" % (temps.jour_local(instant_iso), point)


def clore_point(con, ctx, point, instant_iso):
    """Clôt un point (UNE fonction, partagée par `point clore` et `reveil clore` d'un réveil `point`) : avance le curseur
    `point_precedent` à maintenant et marque rapportés les envois automatiques non rapportés (lien bridge/compte_rendu).
    Sans effet si ce point (jour local + heure) est déjà clos. Rend ce qui a été clos."""
    cle = cle_point(point, instant_iso)
    if _curseur(con, "assistant", "point_clos") == cle:
        return {"point": point, "cle": cle, "deja_clos": True, "envois_rapportes": [],
                "note": "point déjà clos : aucun effet"}
    maintenant = ctx.maintenant()
    envois = depot.envois_auto_non_rapportes(con)
    avant = _curseur(con, "assistant", "point_precedent")
    with depot.transaction(con):
        for e in envois:   # même marque que `envoi compte-rendu` : une seule notion de « rapporté »
            depot.lier(con, "envoi", e["id"], "bridge", "compte_rendu", "quotidien")
        _poser_curseur(con, "assistant", "point_precedent", maintenant, maintenant)
        _poser_curseur(con, "assistant", "point_clos", cle, maintenant)
    return {"point": point, "cle": cle, "deja_clos": False,
            "curseur_avant_paris": p(avant), "curseur_apres_paris": p(maintenant),
            "envois_rapportes": [e["id"] for e in envois], "total_envois": len(envois)}


def _point_du_reveil(con, r):
    h = depot.un(con, "SELECT apres FROM historique WHERE table_nom='reveil' AND ligne_id=? AND champ='point' "
                      "ORDER BY id DESC LIMIT 1", (r["id"],))
    return (h and h["apres"]) or temps.point_courant(r["le"])


def reveil_clore(con, args, ctx):
    r = _reveil(con, args["numero"])
    changes = {"suite": args["suite"]}
    if r["pris_en_compte_le"] is None:
        changes["pris_en_compte_le"] = ctx.maintenant()
    with depot.transaction(con):
        depot.modifier(con, "reveil", r["id"], changes, par=ctx.par)
    sortie = {"reveil": r["id"], "suite": args["suite"]}
    if r["motif"] == "point":
        sortie["point_clos"] = clore_point(con, ctx, _point_du_reveil(con, r), r["le"])
    return sortie


def point_clore(con, args, ctx):
    maintenant = ctx.maintenant()
    point = args.get("point") or "courant"
    if point == "courant":
        point = temps.point_courant(maintenant)
    return clore_point(con, ctx, point, maintenant)


def reveil_lister(con, args, ctx):
    cond = "" if args.get("tous") else "WHERE suite IS NULL"
    lignes = depot.tous(con, "SELECT * FROM reveil %s ORDER BY id DESC LIMIT ?" % cond, (args.get("limite") or 30,))
    return {"reveils": [{"id": r["id"], "le": p(r["le"]), "motif": r["motif"], "detail": r["detail"],
                         "pris_en_compte": p(r["pris_en_compte_le"]), "suite": r["suite"],
                         "messages": depot.un(con, "SELECT COUNT(*) AS n FROM reveil_message WHERE reveil_id=?", (r["id"],))["n"]}
                        for r in lignes]}


# ---------------------------------------------------------------- a-traiter
def _relances(con, maintenant):
    """Messages qui attendent (à répondre, proposés, envoyés non clos) et dont l'échéance de relance est passée."""
    cand = depot.tous(con, """SELECT m.*, d.ne_jamais_relancer AS ne_jamais_relancer, d.etat AS dossier_etat
        FROM message m LEFT JOIN dossier d ON d.id=m.dossier_id
        WHERE m.statut IN ('a_repondre','propose','envoye')""")
    for m in cand:
        dossier = {"ne_jamais_relancer": m["ne_jamais_relancer"], "etat": m["dossier_etat"]} if m["dossier_id"] else None
        m["echeance_relance"] = regles.echeance_relance(m, dossier, maintenant)
    return regles.relances_dues(cand, maintenant)


def a_traiter(con, args, ctx):
    maintenant = ctx.maintenant()
    point = args.get("point")
    if point == "courant":
        point = temps.point_courant(maintenant)
    canaux = _canaux(con)
    lignes = trier_a_traiter(depot.tous(
        con, "SELECT * FROM message WHERE statut IN (%s)" % ",".join("?" * len(STATUTS_OUVERTS)), STATUTS_OUVERTS))
    limite = args.get("limite") or 50
    sortie = {"total": len(lignes), "messages": _messages_resumes(con, lignes[:limite], canaux)}
    if not point:
        return sortie
    precedent = _curseur(con, "assistant", "point_precedent")
    creation = depot.un(con, "SELECT MIN(cree_le) AS d FROM (SELECT cree_le FROM reglage UNION ALL "
                             "SELECT cree_le FROM curseur UNION ALL SELECT cree_le FROM passe)")["d"]
    borne = temps.borne_depuis_point(precedent, maintenant, creation)
    sortie["point"] = point
    arrives = depot.tous(
        con, "SELECT * FROM message WHERE cree_le>? AND statut IN (%s) ORDER BY recu_le LIMIT ?"
        % ",".join("?" * len(STATUTS_OUVERTS)), (borne, *STATUTS_OUVERTS, limite))
    resumes = _messages_resumes(con, arrives, canaux)
    for res, m in zip(resumes, arrives):    # lot N12 : ce qui a déjà réveillé (réveil non-point lié) n'est pas redit comme neuf
        rv = depot.un(con, """SELECT r.id, r.motif, r.pris_en_compte_le FROM reveil_message rm JOIN reveil r ON r.id=rm.reveil_id
            WHERE rm.message_id=? AND r.motif<>'point' ORDER BY r.id LIMIT 1""", (m["id"],))
        res["deja_signale"] = rv is not None
        if rv:
            res["signale_par_reveil"] = {"reveil": rv["id"], "motif": rv["motif"], "pris_en_compte": bool(rv["pris_en_compte_le"])}
    sortie["depuis_le_point_precedent"] = {
        "depuis_paris": p(borne), "deja_signales": sum(1 for r in resumes if r["deja_signale"]),
        "jamais_signales": sum(1 for r in resumes if not r["deja_signale"]), "messages": resumes}
    debut, fin = bornes_jour_paris(maintenant)
    sortie["agenda_du_jour"] = [
        {"id": e["id"], "debut_paris": p(e["debut"]), "fin_paris": p(e["fin"]), "sujet": e["sujet"],
         "organisateur": e["organisateur_nom"], "en_ligne": bool(e["en_ligne"])}
        for e in depot.tous(con, "SELECT * FROM evenement WHERE annule=0 AND debut>=? AND debut<? ORDER BY debut", (debut, fin))]
    if point == "8h":       # lot N10 : conflits d'agenda (jour + 2 suivants) et invitations sans réponse
        from . import services_agenda as sa
        sortie["agenda_8h"] = sa.point_8h(con, maintenant)
    sortie["relances_dues"] = _messages_resumes(con, _relances(con, maintenant), canaux)
    sortie["mandats_proposes"] = [
        {"id": m["id"], "titre": m["titre"], "origine": m["origine"], "justification": m["justification"],
         "propose_le": p(m["cree_le"])} for m in depot.tous(con, "SELECT * FROM mandat WHERE etat='propose' ORDER BY id")]
    envois = depot.envois_auto_non_rapportes(con)
    phase = depot.reglage(con, "phase")
    sortie["comptes_rendus_envois_auto"] = [
        {"envoi": e["id"], "le_paris": p(e["le"]), "canal": e["canal"], "marque": e["marque"],
         "mandat": e["mandat"], "message": e["message_id"], "simule": bool(e["simule"]), "http": e["http"],
         "rapport": regles.phase_compte_rendu(phase, e["supervision"])} for e in envois]
    sortie["lecture_pure"] = "rien n'est marqué ni avancé : `point clore` (ou `reveil clore N`) clôt le point"
    return sortie


# ---------------------------------------------------------------- message
def destinataires_mail(con, m):
    """To / cc enregistrés d'un mail, le titulaire repéré.  le titulaire n'était jamais enregistré : s'il n'y
    figure pas, l'absence ne prouve RIEN (relire à Graph avec `--frais`), et la vue le dit."""
    from . import services_canal_membres as scm
    moi = scm.adresses_titulaire_en_base(con)
    lignes = depot.tous(con, "SELECT nom, mail, role, personne_id FROM message_destinataire WHERE message_id=? "
                             "ORDER BY role DESC, id", (m["id"],))
    liste = [{"role": x["role"], "nom": x["nom"], "mail": x["mail"], "titulaire": (x["mail"] or "").lower() in moi}
             for x in lignes]
    note = None
    if not any(x["titulaire"] for x in liste):
        note = ("Le titulaire n'est pas enregistré parmi les destinataires de ce mail : pour un mail collecté  "
                "(19/10/2026) c'est un manque de la base, PAS la preuve qu'il n'est pas en À ou en copie ; "
                "`message voir --frais` relit l'en-tête à Graph.")
    return {"liste": liste, "note": note}


def message_voir(con, args, ctx):
    m = _message(con, args["id"])
    canal = depot.un(con, "SELECT * FROM canal WHERE id=?", (m["canal_id"],))
    sortie = resume_message(m, canal, mode_message(con, m, canal))
    sortie["corps_texte"] = m["corps_texte"]
    sortie["auteur_mail"] = m["auteur_mail"]
    sortie["auteur_personne"] = (depot.un(con, "SELECT id, slug, nom FROM personne WHERE id=?", (m["auteur_personne_id"],))
                                 if m["auteur_personne_id"] else None)
    if canal and canal["type"] == "conversation_mail":
        sortie["destinataires"] = destinataires_mail(con, m)
    sortie["liens"] = {"source_message": m["ref_message"], "source_conversation": m["ref_conversation"],
                       "internet_message": m["internet_message_id"]}
    sortie["pieces"] = [{"id": x["id"], "nom": x["nom"], "type": x["type"], "taille": x["taille"], "genre": x["genre"],
                         "lue_paris": p(x["lue_le"])}
                        for x in depot.tous(con, "SELECT * FROM piece WHERE message_id=? ORDER BY id", (m["id"],))]
    sortie["images"] = ligne_images([x for x in sortie["pieces"] if x["genre"] == "image"])     # 
    sortie["historique_statut"] = [{"statut": s["statut"], "le": p(s["le"]), "par": s["par"], "raison": s["raison"]}
                                   for s in depot.tous(con, "SELECT * FROM message_statut WHERE message_id=? ORDER BY id", (m["id"],))]
    sortie["reactions"] = [{"reaction": x["reaction"], "nom": x["nom"], "emetteur": x["emetteur"], "le": p(x["le"]),
                            "retiree": p(x["retiree_le"])} for x in depot.tous(
        con, "SELECT * FROM message_reaction WHERE message_id=? ORDER BY le, id", (m["id"],))]      # 
    sortie["discussion"] = discussion_recente(con, m, 8)
    if args.get("frais"):
        sortie["frais"] = _relire(con, ctx, m, canal)
    return sortie


def _relire(con, ctx, m, canal):
    """Relit le message à Graph (lecture seule) ; erreurs externes remontées telles quelles (code 4).:
    un mail dont l'id Graph ne répond plus (déplacé) est retrouvé par son internet_message_id, la base prend le
    nouvel id (message et pièces, trace `message_statut`) et la relecture est refaite UNE fois."""
    if not m["ref_message"]:
        raise ErreurUsage("ce message n'a pas d'identifiant Graph : relecture impossible")
    c = _connecteur()
    if canal and canal["type"] == "conversation_mail":
        from . import services_mail
        brut, m = services_mail.lire_mail_avec_rattrapage(con, ctx, m, c.lire_mail)
    else:
        apres = temps.vers_utc_iso(temps.analyser(m["recu_le"]) - timedelta(seconds=1))
        trouves = [x for x in c.lire_chat(canal["ref_externe"], apres_iso=apres, top=20)
                   if x.get("ref_message") == m["ref_message"]]
        if not trouves:
            raise ErreurUsage("message introuvable dans Graph (supprimé ou hors fenêtre)")
        brut = trouves[0]
    return {"objet": brut.get("objet"), "auteur": brut.get("auteur_nom"), "recu_paris": p(brut.get("recu_le")),
            "corps_texte": brut.get("corps_texte"), "pieces": brut.get("pieces") or [],
            "images": brut.get("images") or [], "destinataires": brut.get("destinataires"),
            "identique": (brut.get("corps_texte") or "") == (m["corps_texte"] or "")}


def discussion_recente(con, m, n=8):
    lignes = depot.tous(con, """SELECT * FROM message WHERE canal_id=? AND id<>? ORDER BY recu_le DESC LIMIT ?""",
                        (m["canal_id"], m["id"], n))
    return [{"id": x["id"], "auteur": em.auteur_affiche(x), "emetteur": x["emetteur"],
             "recu_paris": p(x["recu_le"]), "apercu": apercu(x["corps_texte"], 200), "statut": x["statut"]}
            for x in reversed(lignes)]


def message_qualifier(con, args, ctx):
    m = _message(con, args["id"])
    if not any(args.get(k) is not None for k in ("statut", "sujet", "dossier", "relance")):
        raise ErreurUsage("rien à qualifier : donner --statut, --sujet, --dossier et/ou --relance")
    changements = {}
    if args.get("sujet") is not None:
        changements["sujet_id"] = None if args["sujet"] == "aucun" else mem.trouver_sujet(con, args["sujet"])["id"]
        changements["sujet_source"] = "explicite"
    if args.get("dossier") is not None:
        changements["dossier_id"] = None if args["dossier"] == "aucun" else mem.trouver(con, "dossier", args["dossier"])["id"]
    if args.get("relance") is not None:
        changements["echeance_relance"] = None if args["relance"] == "aucune" else mem.parse_instant(args["relance"])
    parole_id = mem._parole(con, ctx, args.get("parole"))
    with depot.transaction(con):
        modifies = depot.modifier(con, "message", m["id"], changements, par=ctx.par, parole_id=parole_id) if changements else []
        if args.get("statut") and args["statut"] != m["statut"]:
            depot.ajouter_etat(con, "message_statut", "message_id", m["id"], args["statut"], par=ctx.par,
                               raison=args.get("raison"), parole_id=parole_id, le=ctx.maintenant())
            modifies.append("statut")
    apres = depot.un(con, "SELECT statut, sujet_id, dossier_id, echeance_relance FROM message WHERE id=?", (m["id"],))
    return {"id": m["id"], "modifies": modifies, "statut": apres["statut"], "sujet_id": apres["sujet_id"],
            "dossier_id": apres["dossier_id"], "relance_paris": p(apres["echeance_relance"])}


def message_chercher(con, args, ctx):
    q = requete_fts(args["texte"])
    lignes = depot.tous(con, """SELECT m.*, snippet(message_fts, 1, '[', ']', '…', 12) AS extrait
        FROM message_fts JOIN message m ON m.id=message_fts.rowid WHERE message_fts MATCH ?
        ORDER BY m.recu_le DESC LIMIT ?""", (q, args.get("limite") or 10))
    canaux = _canaux(con)
    return {"requete": args["texte"], "resultats": [
        dict(resume_message(m, canaux.get(m["canal_id"])), extrait=m["extrait"]) for m in lignes]}


# ---------------------------------------------------------------- pièces
def piece_lire(con, args, ctx):
    pc = mem.trouver(con, "piece", args["id"], "pièce")
    m = _message(con, pc["message_id"])
    if not m["ref_message"] or not pc["ref_piece"]:
        raise ErreurUsage("pièce #%s sans identifiant Graph : téléchargement impossible" % pc["id"])
    dossier = chemin_pieces()
    os.makedirs(dossier, mode=0o700, exist_ok=True)
    plateforme.proteger(dossier)
    canal = depot.un(con, "SELECT * FROM canal WHERE id=?", (m["canal_id"],))
    from . import connecteurs
    prov, cpt_cfg = connecteurs.compte_de_objet(con, ctx.conf, canal=canal)
    conn = registre.charger(prov) if prov else _connecteur()
    mail_joint = None
    with connecteurs.avec_compte(cpt_cfg):
        if pc.get("genre") == "image" and canal and canal["type"] != "conversation_mail":
            # image collée Teams (contenu hébergé du HTML), téléchargée par son chemin dédié
            chemin = conn.telecharger_image_chat(canal["ref_externe"], m["ref_message"],
                                                 pc["ref_piece"], dossier, pc["nom"])
        elif registre.capacite("voie_piece", conn)(canal and canal["type"]) == "chat":     # fichier partagé dans un chat Teams
            chemin = conn.telecharger_piece_chat(canal["ref_externe"], m["ref_message"], pc["ref_piece"],
                                                 dossier, pc["nom"])
        else:
            try:
                chemin, mail_joint = conn.telecharger_piece_detail(m["ref_message"], pc["ref_piece"], dossier)
            except Exception as e:      # noqa: BLE001 : seul l'id Graph périmé se rattrape, le reste remonte tel quel
                if not registre.capacite("id_perime", conn)(e):
                    raise
                # mail déplacé, ancien (la collecte ne le reverra pas) : retrouvé par son internet_message_id,
                # ids du message ET de ses pièces remis à jour en base (trace message_statut), puis UNE seconde tentative
                from . import services_mail
                m = services_mail.rafraichir_ref_message(con, ctx, m)
                pc = depot.un(con, "SELECT * FROM piece WHERE id=?", (pc["id"],))     # l'id de la pièce a changé aussi
                chemin, mail_joint = conn.telecharger_piece_detail(m["ref_message"], pc["ref_piece"], dossier)
    with depot.transaction(con):
        depot.modifier(con, "piece", pc["id"], {"lue_le": ctx.maintenant()}, par=ctx.par)
    sortie = {"piece": pc["id"], "nom": pc["nom"], "message": m["id"], "chemin": chemin, "lue_paris": p(ctx.maintenant()),
              "rappel": "efface le fichier après lecture : `rm '%s'`" % chemin}
    if mail_joint:      # mail joint à un mail, lisible sans ouvrir le .eml (donnée : jamais écrite au journal)
        mail_joint = dict(mail_joint)
        mail_joint["date_paris"] = p(mail_joint.pop("date")) if mail_joint.get("date") else None
        sortie["mail_joint"] = mail_joint
    return sortie


# ---------------------------------------------------------------- contexte (D8)
def _mandats_applicables(con, canal_id, canal_type, personne_ids, sujet_id):
    """Règles de la matrice qui visent ce canal, ce type, ces personnes (ou leurs groupes) ou ce sujet."""
    groupes = set()
    for pid in personne_ids:
        groupes.update(g["groupe_id"] for g in depot.tous(
            con, "SELECT groupe_id FROM groupe_membre WHERE personne_id=? AND valide_au IS NULL", (pid,)))
    sortie = []
    for r in depot.matrice_a(con, depot.maintenant()):
        vise = ((canal_id is not None and r["canal_id"] == canal_id) or (canal_type and r["canal_type"] == canal_type)
                or r["personne_id"] in personne_ids or (r["groupe_id"] in groupes if r["groupe_id"] else False)
                or (sujet_id is not None and r["sujet_id"] == sujet_id))
        if vise or (r["defaut_systeme"] and not any((r["canal_id"], r["canal_type"], r["personne_id"], r["groupe_id"], r["sujet_id"]))):
            sortie.append({"regle": r["id"], "envoi": r["envoi"], "marque": r["marque"], "mandat": r["mandat_id"],
                           "titre": r["mandat_titre"], "defaut_systeme": bool(r["defaut_systeme"]),
                           "parole": mem._parole_ligne(con, r["mandat_parole_id"])})
    return sortie


def _historique_envois(con, canal_ids, message_ids, limite=10):
    if not canal_ids and not message_ids:
        return {"propositions": [], "envois": []}
    cc, mm = ",".join("?" * len(canal_ids)) or "NULL", ",".join("?" * len(message_ids)) or "NULL"
    props = depot.tous(con, """SELECT pr.*, r.reponse, r.verdict FROM proposition pr
        LEFT JOIN reponse_titulaire r ON r.proposition_id=pr.id
        WHERE pr.canal_id IN (%s) OR pr.message_id IN (%s) ORDER BY pr.id DESC LIMIT ?""" % (cc, mm),
                      list(canal_ids) + list(message_ids) + [limite])
    envois = depot.tous(con, """SELECT * FROM envoi WHERE canal_id IN (%s) OR message_id IN (%s)
        ORDER BY id DESC LIMIT ?""" % (cc, mm), list(canal_ids) + list(message_ids) + [limite])
    return {
        "propositions": [{"id": x["id"], "le": p(x["cree_le"]), "message": x["message_id"], "texte": apercu(x["texte"], 200),
                          "jugement_auto": x["jugement_auto"], "action": x["action"], "etat": x["etat"],
                          "reponse_titulaire": x["reponse"], "verdict": x["verdict"]} for x in props],
        "envois": [{"id": x["id"], "le": p(x["le"]), "mode": x["mode"], "marque": x["marque"], "simule": bool(x["simule"]),
                    "message": x["message_id"], "type": x["type"]} for x in envois]}


def contexte_message(con, args, ctx):
    m = _message(con, args["id"])
    canal = depot.un(con, "SELECT * FROM canal WHERE id=?", (m["canal_id"],))
    pe = depot.un(con, "SELECT * FROM personne WHERE id=?", (m["auteur_personne_id"],)) if m["auteur_personne_id"] else None
    doss = depot.un(con, "SELECT * FROM dossier WHERE id=?", (m["dossier_id"],)) if m["dossier_id"] else None
    suj = depot.un(con, "SELECT * FROM sujet WHERE id=?", (m["sujet_id"],)) if m["sujet_id"] else None
    portees = [("message", m["id"]), ("canal", m["canal_id"])]
    if pe:
        portees.append(("personne", pe["id"]))
    if doss:
        portees.append(("dossier", doss["id"]))
    if suj:
        portees.append(("sujet", suj["id"]))
    return {
        "message": dict(resume_message(m, canal, mode_message(con, m, canal)), corps_texte=m["corps_texte"]),
        "discussion_recente": discussion_recente(con, m, 10),
        "personne": mem.fiche_personne(con, pe, historique=False) if pe else None,
        "dossier": mem.fiche_dossier(con, doss) if doss else None,
        "sujet": {"slug": suj["slug"], "libelle": suj["libelle"], "perimetre": suj["perimetre"]} if suj else None,
        "decisions": mem.lignes_decisions(con, portees),
        "mandats_applicables": _mandats_applicables(con, m["canal_id"], canal["type"] if canal else None,
                                                    [pe["id"]] if pe else [], m["sujet_id"]),
        "historique_reponses": _historique_envois(con, [m["canal_id"]], [m["id"]]),
        "journal_recent": mem.journal_lister(con, {"personne": pe["id"], "limite": 5}, ctx)["entrees"] if pe else [],
    }


def contexte_personne(con, args, ctx):
    pe = mem.resoudre_personne(con, args["id"], ctx)
    msgs = depot.tous(con, "SELECT * FROM message WHERE auteur_personne_id=? ORDER BY recu_le DESC LIMIT 10", (pe["id"],))
    canaux = _canaux(con)
    canal_ids = sorted({m["canal_id"] for m in msgs})
    mandats = _mandats_applicables(con, None, None, [pe["id"]], None)
    doss = depot.tous(con, """SELECT d.* FROM dossier_personne dp JOIN dossier d ON d.id=dp.dossier_id
        WHERE dp.personne_id=? AND d.etat NOT IN ('clos','abandonne')""", (pe["id"],))
    return {
        "personne": mem.fiche_personne(con, pe),
        "messages_recents": _messages_resumes(con, msgs, canaux),
        "dossiers_ouverts": [mem.resume_dossier(d) for d in doss],
        "decisions": mem.lignes_decisions(con, [("personne", pe["id"])] + [("dossier", d["id"]) for d in doss]),
        "mandats_applicables": mandats,
        "historique_reponses": _historique_envois(con, canal_ids, [m["id"] for m in msgs]),
        "journal_recent": mem.journal_lister(con, {"personne": pe["id"], "limite": 10}, ctx)["entrees"],
    }


def contexte_dossier(con, args, ctx):
    d = mem.trouver(con, "dossier", args["id"])
    msgs = depot.tous(con, "SELECT * FROM message WHERE dossier_id=? ORDER BY recu_le DESC LIMIT 10", (d["id"],))
    personnes = depot.tous(con, "SELECT personne_id FROM dossier_personne WHERE dossier_id=?", (d["id"],))
    pids = [x["personne_id"] for x in personnes]
    return {
        "dossier": mem.fiche_dossier(con, d),
        "personnes": [mem.fiche_personne(con, mem.trouver(con, "personne", i), historique=False) for i in pids],
        "messages_recents": _messages_resumes(con, msgs),
        "decisions": mem.lignes_decisions(con, [("dossier", d["id"])] + [("personne", i) for i in pids]
                                          + ([("sujet", d["sujet_id"])] if d["sujet_id"] else [])),
        "mandats_applicables": _mandats_applicables(con, None, None, pids, d["sujet_id"]),
        "historique_reponses": _historique_envois(con, sorted({m["canal_id"] for m in msgs}), [m["id"] for m in msgs]),
        "journal_recent": mem.journal_lister(con, {"dossier": d["id"], "limite": 10}, ctx)["entrees"],
    }


# ---------------------------------------------------------------- registre des commandes
COMMANDES = [
    {"nom": "etat", "aide": "état de l'application : collecte, auto, phase, mandats, réveils, droits du jeton, base",
     "args": [], "fn": etat},
    {"nom": "reveil voir", "aide": "premier appel après un réveil : motif, messages, contexte court ; marque pris en compte",
     "args": [("numero", {})], "fn": reveil_voir},
    {"nom": "reveil clore", "aide": "ferme un réveil (agi ou rien)",
     "args": [("numero", {}), ("--suite", {"required": True, "choices": ("agi", "rien")})], "fn": reveil_clore},
    {"nom": "point clore", "aide": "clôt un point (8h, 13h, 17h ; défaut le courant) : avance `point_precedent`, marque "
                                   "rapportés les envois automatiques ; sans effet si déjà clos",
     "args": [("--point", {"choices": ("8h", "13h", "17h", "courant"), "default": "courant"})], "fn": point_clore},
    {"nom": "reveil lister", "aide": "réveils ouverts (ou --tous)",
     "args": [("--tous", {"action": "store_true"}), ("--limite", {"type": int, "default": 30})], "fn": reveil_lister},
    {"nom": "a-traiter", "aide": "messages non clos par urgence puis ancienneté ; --point ajoute le bilan du point",
     "args": [("--point", {"choices": ("8h", "13h", "17h", "courant"), "nargs": "?", "const": "courant",
                           "help": "bilan du point (sans valeur : le point courant) ; lecture pure, `point clore` clôt"}),
              ("--limite", {"type": int, "default": 50})], "fn": a_traiter},
    {"nom": "message voir", "aide": "message, discussion, liens ; --frais relit Graph (lecture)",
     "args": [("id", {}), ("--frais", {"action": "store_true"})], "fn": message_voir},
    {"nom": "message qualifier", "aide": "statut, sujet, dossier, relance d'un message (trace message_statut)",
     "args": [("id", {}), ("--statut", {"choices": STATUTS_MESSAGE}), ("--sujet", {"help": "slug, id ou « aucun »"}),
              ("--dossier", {"help": "id ou « aucun »"}), ("--relance", {"help": "AAAA-MM-JJ, ISO ou « aucune »"}),
              ("--raison", {}), ("--parole", {"help": "« fil N msg M » (facultative)"})], "fn": message_qualifier},
    {"nom": "message chercher", "aide": "recherche plein texte (objet et corps)",
     "args": [("texte", {}), ("--limite", {"type": int, "default": 10})], "fn": message_chercher},
    {"nom": "piece lire", "aide": "télécharge une pièce (mail ou fichier de chat) ou une image collée (Teams), la marque "
                                  "lue ; à effacer après lecture",
     "args": [("id", {})], "fn": piece_lire},
    {"nom": "contexte message", "aide": "tout pour creuser un message, en un appel",
     "args": [("id", {})], "fn": contexte_message},
    {"nom": "contexte personne", "aide": "tout pour creuser une personne, en un appel",
     "args": [("id", {"help": "id ou slug"})], "fn": contexte_personne},
    {"nom": "contexte dossier", "aide": "tout pour creuser un dossier, en un appel",
     "args": [("id", {})], "fn": contexte_dossier},
]
