"""Registre de décision, propositions et envois (ETUDE §5-§6, §14 Q2 et Q5).

Chaîne : `registre noter` (message sans action) | `proposer` (question au titulaire) -> `proposition decider`
(parole vérifiée, verdict) -> `envoyer` (toutes les vérifications du §6.2, marque imposée par le code, traces).

Les écritures M365 passent par le seul `connecteur` (injectable via `CONNECTEUR`) et seulement après
`regles.controler_envoi`. Les parties pures (texte, HTML, journal, demande de contrôle) sont des fonctions
simples, testées sans base ni réseau.
"""
import html as _html
import json
import os
import re
import sqlite3
from datetime import timedelta

from . import notification, paroles, plateforme, services_preflight as sp, services_regles as sr
from .connecteurs import registre
from .connecteurs.base import ErreurConnecteur, ErreurEnvoiIncertain
from .erreurs import ErreurExterne, ErreurUsage, Refus
from .noyau import depot, preflight as pfl, recherche as rch, regles, temps, texte as mise_en_forme

CONNECTEUR = None   # module connecteur de remplacement (tests, essais) ; sinon le connecteur actif du registre
JOURNAL_ECRITURES = plateforme.chemin_ecritures_log()   # Windows : %LOCALAPPDATA%\\m365\\ecritures.log
OPTIONS_DEFAUT = ("Envoyer tel quel", "Corriger", "Ne pas répondre")
APERCU = 220


def _connecteur():
    if CONNECTEUR is not None:
        return CONNECTEUR
    return registre.actif()


def _chemin_journal():
    return os.environ.get("ASSISTANT_ECRITURES_LOG") or JOURNAL_ECRITURES


# ====================================================================== parties pures

def apercu(texte, n=APERCU):
    t = re.sub(r"\s+", " ", texte or "").strip()
    return t if len(t) <= n else t[:n - 1] + "…"


def html_message(texte, marque, texte_marque=None):
    """HTML Teams d'un message. 'marquee' : marque en gras en tête, ligne vide, puis texte échappé (même mise en
    forme que l'ancien `m365.html_canal`) ; 'ninja' : texte échappé seul. La marque n'est jamais écrite deux fois."""
    if marque == "marquee":
        m = texte_marque or regles.MARQUE_PAR_DEFAUT
        reste = texte.lstrip("\n")
        if reste.startswith(m):
            reste = reste[len(m):].lstrip("\n")
        return "<b>%s</b><br><br>%s" % (_html.escape(m), mise_en_forme.texte_vers_html(reste))
    return mise_en_forme.texte_vers_html(texte)


_DISCLAIMER = re.compile(r"(?i)\ben tant qu.{0,3}(assistant|ia\b|intelligence)|\bje suis un(e)? (assistant|ia\b)|"
                         r"\bmod[eè]le de langage\b")


def avertissements_texte(texte):
    """Rappels du guide sur un texte rédigé au nom du titulaire : pas de disclaimer, première personne, aéré."""
    w = []
    if _DISCLAIMER.search(texte or ""):
        w.append("le texte ressemble à un disclaimer (« je suis un assistant ») : le guide l'exclut (mode ninja)")
    if len(texte or "") > 400 and "\n" not in texte.strip():
        w.append("texte long en un seul bloc : aérer (une idée par paragraphe, retours à la ligne, puces)")
    return w


def type_cible(canal_type, a_garde_membres):
    """'mail' | 'chat' | 'canal_groupe' | None (non envoyable : agenda, canal d'équipe non couvert)."""
    if canal_type == "conversation_mail":
        return "mail"
    if canal_type in ("chat_1a1", "notes"):
        return "canal_groupe" if a_garde_membres else "chat"
    if canal_type == "chat_groupe":
        return "canal_groupe"
    return None


def nb_pieces_non_lues(a_pieces, pieces):
    """Pièces jointes non lues d'un message. Un message à pièces sans aucune pièce enregistrée compte pour 1
    (jamais lues : prudence)."""
    if not a_pieces:
        return 0
    if not pieces:
        return 1
    return sum(1 for p in pieces if not p.get("lue_le"))


def membres_vus_depuis_connecteur(membres):
    """Adresses des membres relus à Graph ; un membre sans adresse s'écrit « nom (sans adresse) » (donc inattendu)."""
    return [m.get("mail") or ("%s (sans adresse)" % (m.get("nom") or "?")) for m in membres]


# Teams refuse un message au-delà d'environ 28 Ko (« Request Entity Too Large ») ; la limite, approximative, compte
# tout le corps HTML. On refuse AVANT tout appel au-delà de LIMITE_HTML_TEAMS octets (UTF-8), on avertit au-delà de
# AVERTIR_HTML_TEAMS. Jamais de troncature : découper le texte en plusieurs messages.
LIMITE_HTML_TEAMS = 28000
AVERTIR_HTML_TEAMS = 24000


def controle_taille_teams(html):
    """(refus, avertissement) pour la taille du HTML d'un message Teams (pur)."""
    n = len((html or "").encode("utf-8"))
    if n > LIMITE_HTML_TEAMS:
        return [{"code": "message_trop_long", "regle": "limite Teams (~28 Ko par message)",
                 "raison": "message de %d octets en HTML (au-delà de %d) : Teams le refuserait ; découper en plusieurs messages "
                           "(rien n'est tronqué)" % (n, LIMITE_HTML_TEAMS)}], None
    if n > AVERTIR_HTML_TEAMS:
        return [], ("message long : %d octets en HTML, proche de la limite de Teams (~28 Ko, approximative) ; s'il est refusé, "
                    "rien ne part (refus certain), le découper" % n)
    return [], None


def controles_locaux(canal, texte, mode, html=None):
    """Refus propres à l'envoi, ajoutés à ceux de `regles.controler_envoi`. `html` : le HTML Teams qui partira (contrôle de
    taille)."""
    refus = []
    if html is not None:
        refus += controle_taille_teams(html)[0]
    if canal["systeme"] != registre.systeme():
        refus.append({"code": "canal_non_gere", "raison": "système %s : aucun connecteur d'envoi" % canal["systeme"],
                      "regle": "connecteurs"})
    if type_cible(canal["type"], False) is None:
        refus.append({"code": "canal_non_gere", "raison": "discussion de type %s : l'envoi n'y est pas géré"
                      % canal["type"], "regle": "connecteurs"})
    if mode.get("marque") != "marquee" and (texte or "").lstrip().startswith(regles.MARQUE_PAR_DEFAUT):
        refus.append({"code": "marque_manuelle",
                      "raison": "la marque « %s » ne s'écrit jamais à la main : elle est posée par l'outil selon "
                                "la matrice" % regles.MARQUE_PAR_DEFAUT, "regle": "guide : marque imposée par l'outil"})
    return refus


def assembler_demande(mode, auto_suspendu, cible, proposition, parole, mandat, mail_titulaire, membres_vus,
                      membres_attendus, termes, texte, pieces_non_lues, maintenant):
    """Demande pour `regles.controler_envoi`, rassemblée depuis la base (une seule forme, testable)."""
    return {"mode": mode, "auto_suspendu": bool(auto_suspendu), "type_cible": cible, "proposition": proposition,
            "parole": parole, "mandat": mandat, "message_cible_mail_titulaire": bool(mail_titulaire),
            "membres_vus": membres_vus, "membres_attendus": membres_attendus, "termes_interdits": termes,
            "texte": texte, "pieces_non_lues": pieces_non_lues, "maintenant": maintenant}


def ligne_journal(maintenant_iso, type_, cible, parole, texte):
    """Ligne d'`ecritures.log`, même format que `m365.journaliser_ecriture` : date, type, cible, parole, taille. Sans contenu."""
    d = temps.analyser(maintenant_iso).strftime("%Y-%m-%d %H:%M:%SZ")
    nettoyer = lambda s: re.sub(r"[\t\r\n]+", " ", str(s))
    return "%s\t%s\t%s\t%s\t%s\n" % (d, type_, nettoyer(cible), nettoyer(parole), "%d car." % len(texte))


def lignes_rafale(precedents):
    """Messages précédents de la rafale cités dans la question au titulaire (lot N18) : id, date locale, 200 premiers
    caractères, secrets masqués AVANT la coupe. `precedents` : lignes `message` du plus ancien au plus récent."""
    if not precedents:
        return []
    lignes = ["Messages précédents de la même rafale (la proposition répond au dernier) :"]
    for m in precedents:
        brut = rch.masquer_secrets(m.get("corps_texte") or m.get("objet") or "")
        lignes.append("  #%s (%s) : « %s »" % (m["id"], temps.heure_locale(m["recu_le"]) if m.get("recu_le") else "?",
                                               apercu(brut, 200)))
    return lignes


def composer_question(prop_id, message, canal_titre, destinataires, texte, mode, jugement, raison, precedents=None,
                      membres_groupe=None):
    """Texte de l'the owner control channel posée au titulaire (rien de secret ; aperçu du message reçu, réponse proposée).
    `membres_groupe` : membres relus de la discussion de groupe sans garde, pour que le titulaire voie à
    qui l'on répond (rien d'autre ne les montre dans la question)."""
    recu = temps.heure_locale(message["recu_le"]) if message.get("recu_le") else "?"
    regle = ("règle %s" % mode["regle_mode_id"]) if mode.get("regle_mode_id") else "défaut"
    lignes = [
        "Proposition #%d — réponse à %s" % (prop_id, message.get("auteur_nom") or destinataires or "?"),
        "Discussion : %s (message #%s, %s)" % (canal_titre or "?", message["id"], recu),
        *lignes_rafale(precedents),
    ]
    if membres_groupe:
        lignes.append("Membres de la discussion (relus à l'instant) : %s" % ", ".join(membres_groupe))
    lignes += [
        "Reçu : « %s »" % apercu(message.get("corps_texte") or message.get("objet")),
        "",
        "Réponse proposée :",
        texte,
        "",
        "Jugement : auto %s, car %s" % (jugement.upper(), raison),
        "Mode calculé : %s / %s (%s)" % (mode["envoi"], mode["marque"], regle),
    ]
    return "\n".join(lignes)


def composer_compte_rendu(envoi_id, mandat, canal_titre, destinataires, message, texte_envoye, maintenant):
    """Compte rendu d'un envoi automatique, pour le fil du titulaire (Q5)."""
    return "\n".join([
        "Envoi automatique #%d — mandat #%s « %s »" % (envoi_id, mandat["id"], mandat.get("titre") or ""),
        "À : %s — %s — %s" % (destinataires or "?", canal_titre or "?", temps.heure_locale(maintenant)),
        "En réponse à : « %s »" % apercu(message.get("corps_texte") or message.get("objet"), 160),
        "Envoyé : « %s »" % apercu(texte_envoye, 500),
        "Pour couper : `assistant auto suspendre` ; pour retirer le mandat : `assistant mandat revoquer %s`." % mandat["id"],
    ])


# ====================================================================== lecture en base

def _message(con, mid):
    m = depot.un(con, "SELECT * FROM message WHERE id=?", (mid,))
    if not m:
        raise ErreurUsage("message #%s introuvable" % mid)
    return m, depot.un(con, "SELECT * FROM canal WHERE id=?", (m["canal_id"],))


def _destinataires(con, canal, message):
    inter = sr.interlocuteurs(con, canal, message)
    noms = [depot.un(con, "SELECT nom FROM personne WHERE id=?", (i["personne_id"],))["nom"]
            for i in inter if i["personne_id"] is not None]
    return ", ".join(noms) or (message.get("auteur_nom") or "")


def _texte_arg(args):
    if args.get("texte") and args.get("fichier"):
        raise ErreurUsage("--texte ou --fichier, pas les deux")
    if args.get("fichier"):
        try:
            with open(args["fichier"], encoding="utf-8") as f:
                return f.read().strip()
        except OSError as e:
            raise ErreurUsage("--fichier illisible : %s" % e)
    return (args.get("texte") or "").strip()


def marque_imposee(canal_type, marque):
    """Marque effective (pur). Dans le chat de notes du titulaire, Graph signe TOUT du nom du titulaire : seul le texte marqué
    distingue l'assistant, donc la marque y est toujours imposée, quelle que soit la matrice."""
    return "marquee" if canal_type == "notes" else marque


def _mode(con, ctx, canal, message):
    sr.expirer_echus(con, ctx)
    mode = regles.resoudre_mode(sr.charger_matrice(con), sr.contexte_mode(con, canal, message))
    if canal["type"] == "conversation_mail":
        mode = regles.sans_marque_mail(mode)
    if marque_imposee(canal["type"], mode["marque"]) != mode["marque"]:
        mode["marque"] = "marquee"
        mode["explication"].append("chat de notes du titulaire : marque « %s » imposée (Graph signe tout du nom du titulaire)"
                                   % regles.MARQUE_PAR_DEFAUT)
    if message.get("sujet_id") is not None and message.get("sujet_source") != "explicite":
        mode["explication"].append(
            "sujet #%s ignoré : %s (seul un sujet posé par `message qualifier --sujet` engage la matrice)"
            % (message["sujet_id"], "hérité du dernier message de la discussion"
               if message.get("sujet_source") == "herite" else "origine inconnue"))
    return mode


def _pieces(con, message):
    return depot.tous(con, "SELECT * FROM piece WHERE message_id=?", (message["id"],))


def _proposition(con, pid):
    p = depot.un(con, "SELECT * FROM proposition WHERE id=?", (pid,))
    if not p:
        raise ErreurUsage("proposition #%s introuvable" % pid)
    return p


def _json_ou_none(liste):
    return json.dumps(list(liste), ensure_ascii=False) if liste else None


# ====================================================================== registre

def cmd_registre_noter(con, args, ctx):
    """Une ligne de registre pour un message qui appelle une réponse, même sans action (Q2)."""
    message, canal = _message(con, args["message"])
    mode = _mode(con, ctx, canal, message)
    texte = _texte_arg(args) or None
    with depot.transaction(con):
        prop_id = _reutiliser_ou_creer(con, ctx, message, canal, mode, texte, args.get("options"), args["jugement"],
                                       args["raison"], "rien")
    return {"proposition": _proposition(con, prop_id), "mode": {k: mode[k] for k in ("envoi", "marque", "regle_mode_id")}}


def _reutiliser_ou_creer(con, ctx, message, canal, mode, texte, options, jugement, raison, action):
    valeurs = {"texte": texte, "options": _json_ou_none(options), "regle_mode_id": mode["regle_mode_id"],
               "envoi_calcule": mode["envoi"], "marque_calculee": mode["marque"],
               "jugement_auto": jugement, "jugement_raison": raison, "action": action}
    ancienne = depot.un(con, "SELECT * FROM proposition WHERE message_id=? AND action='rien' AND etat='ouverte' "
                             "ORDER BY id DESC LIMIT 1", (message["id"],))
    if ancienne:
        depot.modifier(con, "proposition", ancienne["id"], valeurs, par=ctx.par)
        return ancienne["id"]
    valeurs.update({"message_id": message["id"], "canal_id": canal["id"],
                    "destinataires": _destinataires(con, canal, message)})
    return depot.inserer(con, "proposition", valeurs, par=ctx.par)


# ====================================================================== proposer

def rafale_de(con, message, canal, exact=False):
    """(message visé, messages précédents de la rafale, note) : lot N18, le dernier message de la rafale de la même personne
    dans la même discussion (voir `regles.cible_proposition`). `exact` : le message demandé, rien d'autre."""
    metas = depot.tous(con, "SELECT id, recu_le, emetteur, de_titulaire, statut, auteur_personne_id FROM message "
                            "WHERE canal_id=? ORDER BY recu_le DESC, id DESC LIMIT 200", (canal["id"],))
    cible_id, precedents_ids = regles.cible_proposition(message["id"], metas, exact)
    if cible_id == message["id"]:
        return message, [], None
    cible, _ = _message(con, cible_id)
    precedents = [_message(con, i)[0] for i in precedents_ids]
    return cible, precedents, "ciblé #%d (dernier de la rafale) au lieu de #%d" % (cible_id, message["id"])


def reactions_titulaire(con, message_ids):
    """réactions du titulaire (à la main, pas celles de l'application), encore présentes, sur ces messages."""
    ids = [i for i in message_ids if i is not None]
    if not ids:
        return []
    return depot.tous(con, "SELECT message_id, reaction, le FROM message_reaction WHERE emetteur='titulaire' AND retiree_le IS NULL "
                           "AND message_id IN (%s) ORDER BY le" % ",".join("?" * len(ids)), ids)


def phrase_reactions(reactions):
    return ", ".join("%s sur le message #%s (%s)" % (r["reaction"], r["message_id"], temps.heure_locale(r["le"]) if r["le"] else "?")
                     for r in reactions)


def cmd_proposer(con, args, ctx):
    if bool(args.get("message")) == bool(args.get("personne")):
        raise ErreurUsage("exactement un de MESSAGE (réponse) ou --personne P (premier message, sans message d'origine)")
    if args.get("personne"):        # premier message à une personne (chat à deux existant ou nouveau)
        from . import services_chat
        return services_chat.cmd_proposer(con, args, ctx)
    message, canal = _message(con, args["message"])
    texte = _texte_arg(args)
    if not texte:
        raise ErreurUsage("--texte ou --fichier : le texte de la réponse proposée")
    message, precedents, note_rafale = rafale_de(con, message, canal, bool(args.get("exact")))
    mode = _mode(con, ctx, canal, message)
    # dans un groupe sans garde, la question au titulaire montre les membres relus (à qui l'on répond)
    membres_groupe = None
    if canal["type"] == "chat_groupe" and not _garde(con, canal["id"])[0]:
        membres_groupe, _ = membres_du_chat(_connecteur(), ctx, canal, "canal_groupe", [])
    refus = []
    nb = sum(nb_pieces_non_lues(m["a_pieces"], _pieces(con, m)) for m in precedents + [message])
    if nb:
        refus.append({"code": "pieces_non_lues", "raison": "%d pièce(s) jointe(s) non lue(s) : les lire avant de "
                      "proposer (piece lire)" % nb, "regle": "piece.lue_le"})
    if mode["envoi"] == "jamais":
        refus.append({"code": "mode_jamais", "raison": "la matrice interdit toute réponse dans ce contexte : porter "
                      "au titulaire, ne pas proposer", "regle": "regle_mode %s" % mode["regle_mode_id"]})
    reac = reactions_titulaire(con, [m["id"] for m in precedents] + [message["id"]])
    if reac and not args.get("malgre_reaction"):
        refus.append({"code": "reaction_du_titulaire", "regle": " : une réaction du titulaire vaut « pris en compte »",
                      "raison": "le titulaire a déjà réagi (%s) : pris en compte, une réponse est-elle utile ? "
                                "(--malgre-reaction pour proposer quand même)" % phrase_reactions(reac)})
    if refus:
        raise Refus(refus[0]["code"], refus[0]["raison"], refus[0]["regle"], refus=refus)
    if reac:
        ctx.avertir("proposé malgré la réaction du titulaire : %s" % phrase_reactions(reac))
    for w in avertissements_texte(texte):
        ctx.avertir(w)
    options = args.get("options") or list(OPTIONS_DEFAUT)
    with depot.transaction(con):
        prop_id = _reutiliser_ou_creer(con, ctx, message, canal, mode, texte, options, args["jugement"],
                                       args["raison"], "propose")
        depot.ajouter_etat(con, "message_statut", "message_id", message["id"], "propose", par=ctx.par,
                           raison="proposition #%d" % prop_id, le=ctx.maintenant())
        for m in precedents:        # les messages précédents de la rafale sont couverts par la même proposition
            if m["statut"] in regles.STATUTS_ACTIFS:
                depot.ajouter_etat(con, "message_statut", "message_id", m["id"], "propose", par=ctx.par,
                                   raison="proposition #%d (rafale)" % prop_id, le=ctx.maintenant())
    prop = _proposition(con, prop_id)
    sortie = {"proposition": prop, "mode": {k: mode[k] for k in ("envoi", "marque", "regle_mode_id", "explication")},
              "bridge": None}
    if note_rafale:
        sortie["rafale"] = {"note": note_rafale, "message_vise": message["id"],
                            "precedents": [m["id"] for m in precedents]}
    if args.get("sans_pont"):
        return sortie
    texte_q = composer_question(prop_id, message, canal.get("titre"), prop["destinataires"], texte, mode,
                                args["jugement"], args["raison"], precedents, membres_groupe=membres_groupe)
    resume = "Proposition #%d : %s" % (prop_id, apercu(message.get("objet") or message.get("auteur_nom") or "réponse", 60))
    try:
        res = notification.poser_proposition(con, ctx, texte_q, options, 1, resume)
    except ErreurExterne as e:
        raise ErreurExterne("proposition #%d créée, mais la question au titulaire n'est pas partie : %s" % (prop_id, e))
    if res["canal"] == "notes":         # sans pont de contrôle, la carte est dans le chat de notes du titulaire
        if res["ref_message"]:
            depot.lier(con, "proposition", prop_id, registre.systeme(), "carte", res["ref_message"])
        sortie["notes"] = {"envoi_id": res["envoi_id"], "ref_message": res["ref_message"]}
        return sortie
    fil = res["fil"]
    depot.modifier(con, "proposition", prop_id, {"canal_fil": int(fil), "canal_msg": res["message_id"]}, par=ctx.par)
    if res["message_id"] is not None:
        depot.lier(con, "proposition", prop_id, "bridge", "question", "%s/%s" % (fil, res["message_id"]))
    else:
        ctx.avertir("question posée, mais le numéro du message du canal de contrôle n'a pas pu être lu dans la réponse")
    sortie["proposition"] = _proposition(con, prop_id)
    sortie["bridge"] = {"fil": int(fil), "message": res["message_id"]}
    return sortie


# ====================================================================== décision du titulaire

def cmd_proposition_decider(con, args, ctx):
    prop = _proposition(con, args["id"])
    if prop["etat"] != "ouverte" or prop["action"] != "propose":
        raise ErreurUsage("proposition #%d : état %s / action %s (une proposition posée au titulaire, encore ouverte, "
                          "est attendue)" % (prop["id"], prop["etat"], prop["action"]))
    reponse = args["reponse"]
    if reponse == "corrige" and not (args.get("texte_final") or "").strip():
        raise ErreurUsage("--reponse corrige exige --texte-final (le texte que le titulaire veut)")
    parole_id = paroles.exiger(con, ctx, args.get("parole"))
    ligne_parole = depot.un(con, "SELECT * FROM parole WHERE id=?", (parole_id,))
    deja = depot.un(con, "SELECT id FROM reponse_titulaire WHERE parole_id=?", (parole_id,)) is not None
    # sans pont de contrôle, la carte est posée à la création de la proposition : la parole doit lui être postérieure
    posee = prop.get("canal_msg") if notification.avec_pont(ctx.conf) else prop["id"]
    refus = paroles.refus_liaison_decision(ligne_parole, notification.fil_titulaire(ctx.conf), posee, deja,
                                           prop.get("cree_le"))
    if refus:
        raise Refus(refus[0]["code"], refus[0]["raison"], refus[0]["regle"], refus=refus)
    texte_final = (args.get("texte_final") or "").strip() or (prop["texte"] if reponse == "valide_tel_quel" else None)
    verdict = regles.calculer_verdict(prop["jugement_auto"], reponse)
    with depot.transaction(con):
        rid = depot.inserer(con, "reponse_titulaire", {
            "proposition_id": prop["id"], "reponse": reponse, "texte_final": texte_final,
            "parole_id": parole_id, "verdict": verdict, "remarque": args.get("remarque")},
            par=ctx.par, parole_id=parole_id)
        depot.modifier(con, "proposition", prop["id"], {"etat": "decidee"}, par=ctx.par, parole_id=parole_id)
    if reponse in ("refuse", "sans_suite"):
        ctx.avertir("rien ne part ; qualifier le message #%s (message qualifier) selon la suite voulue" % prop["message_id"])
    return {"reponse_titulaire": depot.un(con, "SELECT * FROM reponse_titulaire WHERE id=?", (rid,)),
            "proposition": _proposition(con, prop["id"]), "verdict": verdict}


def cmd_proposition_lister(con, args, ctx):
    sql, p = ("SELECT pr.id, pr.cree_le, pr.message_id, pr.destinataires, pr.action, pr.etat, pr.envoi_calcule, "
              "pr.jugement_auto, pr.canal_fil, pr.canal_msg FROM proposition pr"), []
    cond = []
    if args.get("etat"):
        cond.append("pr.etat=?")
        p.append(args["etat"])
    if args.get("message"):
        cond.append("pr.message_id=?")
        p.append(args["message"])
    rows = depot.tous(con, sql + (" WHERE " + " AND ".join(cond) if cond else "") + " ORDER BY pr.id DESC LIMIT ?",
                      p + [args.get("limite") or 30])
    return {"propositions": rows, "total": len(rows)}


def cmd_proposition_voir(con, args, ctx):
    prop = _proposition(con, args["id"])
    return {"proposition": prop,
            "reponses": depot.tous(con, "SELECT * FROM reponse_titulaire WHERE proposition_id=? ORDER BY id", (prop["id"],)),
            "envois": depot.tous(con, "SELECT * FROM envoi WHERE proposition_id=? ORDER BY id", (prop["id"],)),
            "message": prop["message_id"] and depot.un(
                con, "SELECT id, canal_id, auteur_nom, recu_le, objet, statut FROM message WHERE id=?",
                (prop["message_id"],))}


# ====================================================================== envoyer

def _garde(con, canal_id):
    g = depot.tous(con, "SELECT * FROM canal_garde WHERE canal_id=? AND valide_au IS NULL", (canal_id,))
    membres = [x["valeur"] for x in g if x["type"] == "membres_exacts"]
    termes = [x["valeur"] for x in g if x["type"] == "terme_interdit"]
    if not membres:
        membres = [x["mail"] for x in depot.tous(
            con, "SELECT mail FROM canal_membre WHERE canal_id=? AND attendu=1 AND mail IS NOT NULL", (canal_id,))]
    return membres, termes


def surcharge_marque(con, ctx, args, defaut, garde_types=(), canal_type=None):
    """Surcharge explicite de la marque (--marque). Rend (marque choisie ou None, refus [], parole_id).
    Vers ninja quand la matrice dit marquee : parole vérifiée du titulaire exigée, au fil du titulaire, jamais déjà utilisée
    pour une autre surcharge ; INTERDITE dans une discussion à garde `terme_interdit` / `membres_exacts` (canal
    automatique : la marque y est imposée par le code) et dans le chat de notes du titulaire (`notes`, même raison).
    Vers marquee : libre."""
    choisie = args.get("marque")
    if not choisie or choisie == defaut:
        return None, [], None
    if canal_type == "conversation_mail":
        return choisie, [{"code": "marque_mail", "regle": "", "raison": regles.RAISON_MARQUE_MAIL}], None
    if choisie == "marquee":
        return choisie, [], None
    prefixe = "surcharge de la marque vers ninja (matrice : marquee) : "
    if canal_type == "notes":
        return choisie, [{"code": "marque_imposee", "regle": "chat de notes",
                          "raison": prefixe + "dans le chat de notes du titulaire la marque est imposée par le code "
                                              "(Graph signe tout du nom du titulaire : sans elle, on prendrait l'assistant "
                                              "pour le titulaire)"}], None
    if {"terme_interdit", "membres_exacts"} & set(garde_types or ()):
        return choisie, [{"code": "marque_imposee", "regle": "canal_garde",
                          "raison": prefixe + "cette discussion porte une garde (canal automatique) : la marque y est "
                                              "imposée par le code"}], None
    try:
        pid = paroles.exiger(con, ctx, args.get("parole"))
    except Refus as r:
        return choisie, [dict(x, raison=prefixe + x["raison"]) for x in r.refus], None
    ligne = depot.un(con, "SELECT * FROM parole WHERE id=?", (pid,))
    deja = depot.un(con, "SELECT id FROM historique WHERE table_nom='envoi' AND champ='marque' AND parole_id=?",
                    (pid,)) is not None
    refus = paroles.refus_liaison_surcharge(ligne, notification.fil_titulaire(ctx.conf), deja)
    if refus:
        return choisie, [dict(x, raison=prefixe + x["raison"]) for x in refus], None
    return choisie, [], pid


def echec_certain(exc):
    """Vrai si l'échec d'un envoi prouve que rien n'est parti (pur) : refus 4xx, erreur classée du connecteur avant
    le POST. Faux (incertain) : `ErreurEnvoiIncertain`, statut 5xx, ou toute exception non classée."""
    if isinstance(exc, ErreurEnvoiIncertain):
        return False
    if isinstance(exc, ErreurConnecteur):
        return not (getattr(exc, "statut", None) or 0) >= 500
    return isinstance(exc, ErreurExterne)


def _types_garde(con, canal_id):
    return {x["type"] for x in depot.tous(
        con, "SELECT type FROM canal_garde WHERE canal_id=? AND valide_au IS NULL", (canal_id,))}


def _journaliser(ctx, chemin, maintenant, type_, cible, ref_parole, texte_marque):
    try:
        os.makedirs(os.path.dirname(chemin), exist_ok=True)
        with open(chemin, "a", encoding="utf-8") as f:
            f.write(ligne_journal(maintenant, type_, cible, ref_parole, texte_marque))
    except OSError as e:
        ctx.avertir("ecritures.log non écrit (%s) : la base trace l'envoi" % e)


def refus_reservation(existante):
    """Refus (dict) à rendre quand une réservation d'envoi existe déjà pour la proposition (pur)."""
    incertaine = existante.get("ref_message") is None and existante.get("http") is None
    raison = ("un envoi est déjà réservé pour cette proposition (envoi #%s, %s) sans preuve d'envoi : il est INCERTAIN, "
              "vérifier le chat (ou la boîte d'envoi) avant toute décision" if incertaine else
              "cette proposition a déjà été envoyée (envoi #%s, %s)") % (existante["id"], existante.get("le") or "?")
    return {"code": "envoi_deja_reserve", "raison": raison, "regle": "envoi unique par proposition"}


def _reserver(con, ctx, prop, message, canal, mode, destinataires, texte, voie_auto, parole_trace, texte_marque,
              maintenant, preflight=None):
    """Réserve l'envoi AVANT le POST (BEGIN IMMEDIATE) : ligne `envoi` simule=0 sans id Graph ni statut HTTP, protégée
    par l'index unique partiel. Sans proposition (--message), la proposition est créée dans la même transaction.
    Rend (proposition_id, envoi_id, proposition_creee)."""
    with depot.transaction(con):
        if prop is None:
            deja = depot.un(con, "SELECT * FROM envoi WHERE message_id=? AND simule=0 AND type='message' "
                            "ORDER BY id DESC LIMIT 1",
                            (message["id"],))
            courant = depot.un(con, "SELECT statut FROM message WHERE id=?", (message["id"],))
            if deja or (courant and courant["statut"] == "envoye"):
                r = refus_reservation(deja) if deja else {
                    "code": "message_deja_envoye", "regle": "envoi unique",
                    "raison": "le message est déjà au statut « envoyé »"}
                raise Refus(r["code"], r["raison"], r["regle"])
            prop_id = depot.inserer(con, "proposition", {
                "message_id": message["id"], "canal_id": canal["id"], "destinataires": destinataires, "texte": texte,
                "regle_mode_id": mode["regle_mode_id"], "envoi_calcule": mode["envoi"],
                "marque_calculee": mode["marque"], "jugement_auto": "oui",
                "jugement_raison": "envoi automatique couvert par le mandat #%s" % mode["mandat_id"],
                "action": "propose", "etat": "ouverte"}, par=ctx.par)
            creee = True
        else:
            prop_id, creee = prop["id"], False
            deja = depot.un(con, "SELECT * FROM envoi WHERE proposition_id=? AND simule=0 ORDER BY id DESC LIMIT 1",
                            (prop_id,))
            if deja:
                r = refus_reservation(deja)
                raise Refus(r["code"], r["raison"], r["regle"])
        try:
            envoi_id = depot.inserer(con, "envoi", {
                "proposition_id": prop_id, "message_id": message["id"], "canal_id": canal["id"],
                "ref_message": None, "mode": "auto" if voie_auto else "valide", "marque": mode["marque"],
                "mandat_id": mode["mandat_id"], "regle_mode_id": mode["regle_mode_id"],
                "parole_id": parole_trace and parole_trace["id"], "taille": len(texte_marque),
                "http": None, "le": maintenant, "simule": 0}, par=ctx.par)
        except sqlite3.IntegrityError:
            r = refus_reservation({"id": "?", "ref_message": None, "http": None})
            raise Refus(r["code"], r["raison"], r["regle"])
        if preflight is not None:      # même transaction que la réservation ; échec = rien n'est réservé
            sp.consommer(con, preflight, pfl.hash_texte(texte), maintenant, envoi_id)
    return prop_id, envoi_id, creee


def _liberer(con, envoi_id, proposition_a_supprimer=None):
    """Échec CERTAIN avant l'envoi : la réservation (et la proposition créée pour elle) disparaît."""
    with depot.transaction(con):
        sp.liberer(con, envoi_id)
        con.execute("DELETE FROM envoi WHERE id=?", (envoi_id,))
        if proposition_a_supprimer is not None:
            con.execute("DELETE FROM proposition WHERE id=?", (proposition_a_supprimer,))


def membres_du_chat(conn, ctx, canal, cible, garde_membres, preflight=None):
    """(membres vus à Graph ou None, membres attendus ou None) pour un chat individuel, à garde, ou —  — un
    chat de groupe SANS garde : ses attendus sont alors les membres confirmés au pre-flight (`pfl.membres_confirmes`),
    None sans pre-flight empreinté (refus « membres non confirmés » au contrôle). Même règle pour un envoi et une
    réaction. Le chat de notes `N:notes` n'est pas un « ChatThread » (Graph 400 sur /members) : il est à lui
    seul par construction, l'identifiant exact fait foi."""
    chat_individuel = canal["type"] in ("chat_1a1", "notes")
    membres_vus = None
    if canal["type"] == "chat_groupe" and not garde_membres:        # groupe sans garde
        confirmes = pfl.membres_confirmes(preflight)[0]
        attendus = list(confirmes) if confirmes else None
    else:
        attendus = list(garde_membres)
    if cible == "canal_groupe" or (cible == "chat" and chat_individuel):
        moi = getattr(conn, "moi", None)
        try:
            mon_mail = moi().get("mail") if callable(moi) else None
        except ErreurExterne:
            mon_mail = None
        if canal["type"] == "notes" and re.fullmatch(r"\d+:notes", canal["ref_externe"] or "") and mon_mail:
            # le chat de notes du titulaire n'est pas un « ChatThread » (Graph 400 sur /members) : il est à lui seul
            # par construction ; l'identifiant exact « N:notes » fait foi, et seul ce type de canal en profite
            membres_vus = [mon_mail]
        else:
            try:
                membres_vus = membres_vus_depuis_connecteur(conn.membres_chat(canal["ref_externe"]))
            except ErreurExterne as e:
                ctx.avertir("membres du chat non relus (%s) : envoi refusé par précaution" % e)
        if attendus is not None and mon_mail and mon_mail not in attendus:
            attendus.append(mon_mail)
    return membres_vus, attendus


def cmd_envoyer(con, args, ctx):
    if args.get("personne") and args.get("message"):
        raise ErreurUsage("--personne (premier message) ou --message (réponse), pas les deux")
    if not args.get("proposition") and args.get("personne"):
        from . import services_chat     # premier message à une personne, sous mandat
        return services_chat.envoyer(con, args, ctx)
    if args.get("proposition") and not args.get("message") and _proposition(con, args["proposition"])["message_id"] is None:
        from . import services_chat     # proposition sans message d'origine (premier message)
        return services_chat.envoyer(con, args, ctx)
    if bool(args.get("proposition")) == bool(args.get("message")) or args.get("personne"):
        raise ErreurUsage("exactement un de --proposition <id>, --message <id> --texte … ou --personne P --texte … (la "
                          "proposition #%s répond à un message : sans --personne)" % args.get("proposition"))
    if args.get("fichier"):
        raise ErreurUsage("--fichier ne va qu'avec --personne (premier message) ; une réponse prend --texte")
    conn = _connecteur()
    prop = reponse = parole = None
    if args.get("proposition"):
        if args.get("texte"):
            raise ErreurUsage("--texte n'est permis qu'avec --message : le texte d'une proposition se change en la "
                              "décidant (« corrige » + --texte-final)")
        prop = _proposition(con, args["proposition"])
        if not prop["message_id"]:
            raise ErreurUsage("proposition #%d sans message : rien à envoyer" % prop["id"])
        message, canal = _message(con, prop["message_id"])
        reponse = depot.un(con, "SELECT * FROM reponse_titulaire WHERE proposition_id=? ORDER BY id DESC LIMIT 1", (prop["id"],))
        if reponse:
            parole = depot.un(con, "SELECT * FROM parole WHERE id=?", (reponse["parole_id"],))
        texte = ((reponse and reponse["texte_final"]) or prop["texte"] or "").strip()
    else:
        message, canal = _message(con, args["message"])
        texte = (args.get("texte") or "").strip()
    if not texte:
        raise ErreurUsage("texte vide : rien à envoyer")

    mode = _mode(con, ctx, canal, message)
    marque_defaut = mode["marque"]
    types_garde = _types_garde(con, canal["id"])
    surcharge, refus_marque, parole_marque = surcharge_marque(con, ctx, args, marque_defaut, types_garde, canal["type"])
    mode = dict(mode, marque=surcharge or marque_defaut)
    mandat = depot.un(con, "SELECT m.*, p.statut_verif AS parole_statut FROM mandat m "
                           "LEFT JOIN parole p ON p.id=m.parole_id WHERE m.id=?",
                      (mode["mandat_id"],)) if mode["mandat_id"] else None
    garde_membres, termes = _garde(con, canal["id"])
    cible = type_cible(canal["type"], bool(garde_membres) and canal["type"] != "conversation_mail")
    chat_individuel = canal["type"] in ("chat_1a1", "notes")
    groupe_sans_garde = canal["type"] == "chat_groupe" and not garde_membres
    # les membres confirmés au pre-flight se chargent AVANT la lecture Graph (attendus d'un groupe sans
    # garde) ; le pre-flight lui-même est vérifié plus bas, tous les refus ensemble
    pf_membres = sp.charger(con, args.get("preflight")) if groupe_sans_garde else None
    membres_vus, attendus = membres_du_chat(conn, ctx, canal, cible, garde_membres, preflight=pf_membres)
    auteur_est_titulaire = bool(message["de_titulaire"]) or bool(
        message["auteur_personne_id"] and depot.un(
            con, "SELECT est_titulaire FROM personne WHERE id=?", (message["auteur_personne_id"],))["est_titulaire"])
    maintenant = ctx.maintenant()
    demande = assembler_demande(
        mode, depot.reglage(con, "auto_suspendu", "0") == "1", cible,
        prop and {"etat": prop["etat"], "parole_id": reponse and reponse["parole_id"],
                  "reponse": reponse and reponse["reponse"]},
        parole, mandat, auteur_est_titulaire, membres_vus, attendus, termes, texte,
        nb_pieces_non_lues(message["a_pieces"], _pieces(con, message)), maintenant)
    demande["chat_individuel"] = chat_individuel
    demande["membres_pre_flight"] = groupe_sans_garde       # attendus = membres confirmés au pre-flight
    html = html_message(texte, mode["marque"], mode["texte_marque"]) if cible != "mail" else None
    refus = regles.controler_envoi(demande) + controles_locaux(canal, texte, mode, html) + refus_marque
    if html is not None and controle_taille_teams(html)[1]:
        ctx.avertir(controle_taille_teams(html)[1])
    if prop and not any(r["code"] == "proposition_non_validee" for r in refus):
        # même en mode auto : une proposition déjà envoyée ou refusée par le titulaire ne part pas
        if prop["etat"] == "envoyee" or (reponse and reponse["reponse"] in ("refuse", "sans_suite")):
            refus.append({"code": "proposition_non_validee", "regle": "proposition",
                          "raison": "la proposition est %s" % ("déjà envoyée" if prop["etat"] == "envoyee"
                                                               else "refusée par le titulaire")})
    if prop is None and message["statut"] == "envoye":
        refus.append({"code": "message_deja_envoye", "regle": "envoi unique",
                      "raison": "le message est déjà au statut « envoyé » : une réponse est déjà partie"})
    # ----: pre-flight confirmé, lié à ce texte, ce canal, ces destinataires, cette action
    inter_ids = [i["personne_id"] for i in sr.interlocuteurs(con, canal, message) if i["personne_id"] is not None]
    titulaire_ids = [r["id"] for r in depot.tous(con, "SELECT id FROM personne WHERE est_titulaire=1")]
    action_pf = "mail" if cible == "mail" else "message"
    ligne_pf = None
    if args.get("preflight") or not args.get("simuler"):
        ligne_pf, refus_pf = sp.verifier(con, args.get("preflight"), {
            "action": action_pf, "canal_id": canal["id"], "texte_sha256": pfl.hash_texte(texte),
            "destinataires_ids": inter_ids, "ignorer_ids": titulaire_ids, "message_id": message["id"],
            "mandat_engagement": sp.engagement_du_mandat(con, mode),
            "empreinte_membres": pfl.empreinte_membres(membres_vus),      # composition du jour
            "maintenant": maintenant})
        refus += refus_pf
    # ---- lot N18 : « la discussion a bougé » (indicatif) depuis la proposition, sinon depuis l'ouverture du pre-flight
    bouge = None
    if ligne_pf is not None and pfl.etat_effectif(ligne_pf, maintenant) == "confirme":
        depuis = min(prop["cree_le"], ligne_pf["cree_le"]) if prop else ligne_pf["cree_le"]
        bouge = sp.controle_bouge(con, ctx, conn, ligne_pf, depuis, simule=bool(args.get("simuler")))
        refus += bouge["refus"]
    texte_marque = regles.marquer_texte(texte, mode["marque"], mode["texte_marque"])
    voie_auto = mode["envoi"] == "auto" and not demande["auto_suspendu"]
    resume = {"marque_calculee": regles.phrase_marque(mode["marque"], mode["texte_marque"], mail=cible == "mail"),
              "autorise": not refus, "simule": bool(args.get("simuler")), "mode": mode["envoi"],
              "voie": "auto" if voie_auto else "valide", "marque": mode["marque"],
              "marque_defaut": marque_defaut, "marque_surchargee": mode["marque"] != marque_defaut, "type_cible": cible,
              "texte_final": texte_marque, "html_teams": html, "refus": refus, "explication_mode": mode["explication"],
              "canal": canal.get("titre") or canal["ref_externe"],
              "preflight": args.get("preflight") or "absent (exigé à l'envoi réel : `preflight ouvrir`)"}
    if bouge is not None and bouge["nouveaux"]:
        resume["discussion_a_bouge"] = bouge["nouveaux"]
    if args.get("simuler"):
        return resume
    if refus:
        raise Refus(refus[0]["code"], refus[0]["raison"], refus[0].get("regle"), refus=refus)
    autorisation = sp.autorisation_envoi(ligne_pf, canal["ref_externe"] if cible != "mail" else None, maintenant)

    parole_trace = parole or (mandat and depot.un(con, "SELECT * FROM parole WHERE id=?", (mandat["parole_id"],)))
    ref_parole = paroles.libelle(parole_trace) if parole_trace else "-"
    if voie_auto:
        ref_parole = "mandat %s (%s)" % (mandat["id"], ref_parole)
    ref_parole += " ; %s" % sp.libelle_reference(ligne_pf["id"])
    type_journal = ("mail" if cible == "mail" else "teams-groupe" if groupe_sans_garde
                    else "teams-canal-auto" if cible == "canal_groupe" else "teams-chat")
    cible_journal = "titulaire-seul" if cible == "mail" else resume["canal"]
    destinataires = _destinataires(con, canal, message)

    # ---- RÉSERVATION atomique AVANT le POST : un seul envoi réel par proposition (index unique partiel)
    prop_id, envoi_id, proposition_creee = _reserver(
        con, ctx, prop, message, canal, mode, destinataires, texte, voie_auto, parole_trace, texte_marque, maintenant,
        preflight=ligne_pf)

    # ---- écriture M365 : seulement ici, après tous les contrôles et la réservation
    try:
        if cible == "mail":
            sujet = args.get("objet") or "Re: %s" % (message.get("objet") or "")
            res = conn.envoyer_mail_titulaire(sujet, texte_marque, autorisation=autorisation)
        else:
            res = conn.envoyer_chat(canal["ref_externe"], html, html=True, autorisation=autorisation)
        http = (res or {}).get("http")
        if http and http >= 300:
            if http >= 500:
                raise ErreurEnvoiIncertain("%s a répondu HTTP %s à l'envoi" % (registre.libelle(), http), statut=http)
            raise ErreurExterne("%s a répondu HTTP %s à l'envoi" % (registre.libelle(), http))
    except Exception as e:
        # certain : refus 4xx, erreur classée du connecteur avant le POST. Incertain : timeout, 5xx, tout le reste.
        certain = echec_certain(e)
        if certain:
            _liberer(con, envoi_id, prop_id if proposition_creee else None)
            raise
        _journaliser(ctx, _chemin_journal(), maintenant, type_journal + "-incertain", cible_journal, ref_parole,
                     texte_marque)
        raise ErreurExterne("envoi incertain : vérifier le chat (ou la boîte d'envoi) avant de réessayer ; la "
                            "réservation d'envoi #%d est conservée et bloque tout renvoi (%s : %s)"
                            % (envoi_id, type(e).__name__, str(e)[:200]))
    ref_envoyee = (res or {}).get("ref_message")

    traces = {"journal": _chemin_journal()}
    _journaliser(ctx, traces["journal"], maintenant, type_journal, cible_journal, ref_parole, texte_marque)

    with depot.transaction(con):
        con.execute("UPDATE envoi SET ref_message=?, http=?, le=? WHERE id=?",
                    (ref_envoyee, (res or {}).get("http"), maintenant, envoi_id))
        depot.modifier(con, "proposition", prop_id, {"action": "envoye", "etat": "envoyee"}, par=ctx.par)
        depot.ajouter_etat(con, "message_statut", "message_id", message["id"], "envoye", par=ctx.par,
                           raison="envoi #%d" % envoi_id, le=maintenant)
        if ref_envoyee:
            depot.lier(con, "envoi", envoi_id, registre.systeme(), "message", ref_envoyee)
        if mode["marque"] != marque_defaut:
            depot.historiser(con, "envoi", envoi_id, "marque", marque_defaut, mode["marque"], ctx.par, parole_marque)

    compte_rendu = None
    if voie_auto:
        phase = depot.reglage(con, "phase", "adoption")
        cr = regles.phase_compte_rendu(phase, mandat.get("supervision"))
        compte_rendu = {"phase": phase, "apres_chaque": cr["apres_chaque"], "quotidien": cr["quotidien"],
                        "envoye": False}
        if canal["type"] == "notes":        # Le titulaire lit le chat en direct : ni compte rendu au titulaire, ni « à rapporter »
            compte_rendu["apres_chaque"] = compte_rendu["quotidien"] = False
            compte_rendu["raison"] = "chat de notes : le titulaire lit la réponse en direct"
        if compte_rendu["apres_chaque"] and not args.get("sans_pont"):
            try:
                r = notification.compte_rendu(con, ctx, composer_compte_rendu(
                    envoi_id, mandat, resume["canal"], destinataires, message, texte_marque, maintenant),
                    "Envoi automatique #%d" % envoi_id)
                if r["canal"] == "bridge":
                    fil = r["fil"]
                    compte_rendu.update({"envoye": True, "canal_fil": int(fil), "canal_msg": r["message_id"]})
                    depot.lier(con, "envoi", envoi_id, "bridge", "compte_rendu", "%s/%s" % (fil, r["message_id"]))
                else:           # dans le chat de notes ; le lien `compte_rendu` le retire des « à rapporter »
                    compte_rendu.update({"envoye": True, "notes_envoi": r["envoi_id"]})
                    depot.lier(con, "envoi", envoi_id, "bridge", "compte_rendu", "notes/%s" % r["envoi_id"])
            except ErreurExterne as e:
                compte_rendu["erreur"] = str(e)
                ctx.avertir("compte rendu au titulaire non envoyé (%s) : il reste dans `compte-rendu envois`" % e)
    resume.update({"envoye": True, "envoi_id": envoi_id, "proposition_id": prop_id, "ref_message": ref_envoyee,
                   "http": (res or {}).get("http"), "message_statut": "envoye", "parole": ref_parole,
                   "journal": traces["journal"], "compte_rendu": compte_rendu, "html": html})
    return resume


# ====================================================================== registre : lecture et bilans

def cmd_registre_voir(con, args, ctx):
    cond, p = [], []
    for cle, col in (("message", "r.message_id"), ("jugement", "r.jugement_auto"), ("verdict", "r.verdict"),
                     ("action", "r.action")):
        if args.get(cle):
            cond.append(col + "=?")
            p.append(args[cle])
    rows = depot.tous(con, """
      SELECT r.*, pe.nom AS personne, s.slug AS sujet, c.titre AS canal, pr.texte AS texte_propose
      FROM v_registre r LEFT JOIN personne pe ON pe.id=r.personne_id LEFT JOIN sujet s ON s.id=r.sujet_id
      LEFT JOIN canal c ON c.id=r.canal_id LEFT JOIN proposition pr ON pr.id=r.proposition_id
      %s ORDER BY r.proposition_id DESC LIMIT ?""" % ("WHERE " + " AND ".join(cond) if cond else ""),
                      p + [args.get("limite") or 30])
    return {"lignes": rows, "total": len(rows)}


def cmd_registre_bilan(con, args, ctx):
    depuis = None
    if args.get("semaine"):
        depuis = temps.vers_utc_iso(temps.analyser(ctx.maintenant()) - timedelta(days=7))
    ou, p = ("WHERE r.cree_le>=?", [depuis]) if depuis else ("", [])
    lignes = depot.tous(con, """
      SELECT r.personne_id, r.sujet_id, pe.nom AS personne, s.slug AS sujet, COUNT(*) AS total,
        COALESCE(SUM(r.action='rien'),0) AS sans_action, COALESCE(SUM(r.action='propose'),0) AS proposees,
        COALESCE(SUM(r.action='envoye'),0) AS envoyees, COALESCE(SUM(r.reponse IS NOT NULL),0) AS decidees,
        COALESCE(SUM(r.verdict='juste'),0) AS justes,
        COALESCE(SUM(r.verdict='a_tort_prudent'),0) AS a_tort_prudent,
        COALESCE(SUM(r.verdict='a_tort_audacieux'),0) AS a_tort_audacieux,
        COALESCE(SUM(r.reponse IS NOT NULL AND r.verdict='a_constater'),0) AS a_constater
      FROM v_registre r LEFT JOIN personne pe ON pe.id=r.personne_id LEFT JOIN sujet s ON s.id=r.sujet_id
      %s GROUP BY r.personne_id, r.sujet_id ORDER BY total DESC""" % ou, p)
    for l in lignes:
        jug = l["justes"] + l["a_tort_prudent"] + l["a_tort_audacieux"]
        l["justesse"] = round(l["justes"] / jug, 2) if jug else None
    envois_auto = depot.un(con, "SELECT COUNT(*) AS n FROM envoi WHERE mode='auto' AND simule=0"
                                + (" AND le>=?" if depuis else ""), [depuis] if depuis else [])["n"]
    return {"depuis": depuis, "lignes": lignes, "total_lignes": len(lignes), "envois_automatiques": envois_auto,
            "note": "justesse = justes / (justes + à tort), sur les propositions décidées par le titulaire"}


def cmd_candidats(con, args, ctx):
    lignes = sr.candidats(con)
    return {"candidats": lignes, "total": len(lignes),
            "note": "chiffres du registre seulement : aucune règle fixe ne propose un mandat (Q3)"}


def cmd_compte_rendu_envois(con, args, ctx):
    """Envois automatiques non rapportés au titulaire ; les marque rapportés (sauf --lecture). Pour le point quotidien."""
    rows = depot.envois_auto_non_rapportes(con)
    if not args.get("lecture"):
        with depot.transaction(con):
            for r in rows:
                depot.lier(con, "envoi", r["id"], "bridge", "compte_rendu", "quotidien")
    for r in rows:
        r["le_paris"] = temps.heure_locale(r["le"])
    return {"non_rapportes": rows, "total": len(rows), "marques_rapportes": not args.get("lecture")}


# ====================================================================== déclaration

_JUGEMENT = [("--jugement", {"required": True, "choices": ("oui", "non"),
                             "help": "jugement « auto OUI/NON » : cette réponse aurait pu partir seule ?"}),
             ("--raison", {"required": True, "help": "« car … » du jugement"}),
             ("--options", {"action": "append", "help": "option proposée au titulaire (répétable)"})]

COMMANDES = [
    {"nom": "registre noter", "aide": "ligne de registre pour un message qui appelle une réponse, même sans action",
     "args": [("message", {"type": int}), *_JUGEMENT,
              ("--texte", {"help": "la réponse que l'agent aurait proposée"}), ("--fichier", {})],
     "fn": cmd_registre_noter},
    {"nom": "registre voir", "aide": "lignes du registre de décision",
     "args": [("--message", {"type": int}), ("--jugement", {"choices": ("oui", "non")}),
              ("--verdict", {"choices": ("juste", "a_tort_prudent", "a_tort_audacieux", "a_constater")}),
              ("--action", {"choices": ("rien", "propose", "envoye")}), ("--limite", {"type": int})],
     "fn": cmd_registre_voir},
    {"nom": "registre bilan", "aide": "justesse du jugement par personne × sujet (--semaine : 7 derniers jours)",
     "args": [("--semaine", {"action": "store_true"})], "fn": cmd_registre_bilan},
    {"nom": "candidats", "aide": "chiffres du registre par discussion × personne × sujet (vue candidats)",
     "args": [], "fn": cmd_candidats},
    {"nom": "proposer",
     "aide": "propose une réponse au titulaire : fige le mode, passe le message en « propose », pose la question au titulaire",
     "args": [("message", {"type": int, "nargs": "?", "help": "message auquel on répond (ou --personne)"}),
              ("--personne", {"action": "append",
                              "help": "premier message à cette personne, sans message d'origine (chat à deux existant, sinon "
                                      "créé à l'envoi ;) ; répétable : nouvelle discussion à plusieurs"}),
              ("--texte", {}), ("--fichier", {}), *_JUGEMENT,
              ("--exact", {"action": "store_true", "help": "vise exactement ce message (pas le dernier de la rafale "
                                                           "de la même personne dans la discussion)"}),
              ("--malgre-reaction", {"action": "store_true", "dest": "malgre_reaction",
                                     "help": "proposer même si le titulaire a déjà réagi au message"}),
              ("--sans-pont", {"action": "store_true", "help": "n'écrit rien via le canal de contrôle"})],
     "fn": cmd_proposer},
    {"nom": "proposition decider", "aide": "consigne la réponse du titulaire (parole vérifiée) et calcule le verdict",
     "args": [("id", {"type": int}),
              ("--reponse", {"required": True, "choices": ("valide_tel_quel", "corrige", "refuse", "sans_suite")}),
              ("--parole", {"required": True, "help": "« fil N msg M » : la réponse du titulaire"}),
              ("--texte-final", {}), ("--remarque", {})], "fn": cmd_proposition_decider},
    {"nom": "proposition lister", "aide": "propositions du registre",
     "args": [("--etat", {"choices": ("ouverte", "decidee", "envoyee", "abandonnee")}),
              ("--message", {"type": int}), ("--limite", {"type": int})], "fn": cmd_proposition_lister},
    {"nom": "proposition voir", "aide": "une proposition, les réponses du titulaire, les envois",
     "args": [("id", {"type": int})], "fn": cmd_proposition_voir},
    {"nom": "envoyer",
     "aide": "envoie selon la matrice (§6.2 : tous les refus applicables sont rendus ensemble) ; --simuler n'envoie rien",
     "args": [("--proposition", {"type": int}), ("--message", {"type": int}),
              ("--personne", {"action": "append",
                              "help": "premier message à cette personne (chat à deux ; sous mandat, avec --texte) ;; "
                                      "répétable : discussion à plusieurs"}),
              ("--texte", {}), ("--fichier", {"help": "avec --personne : le texte depuis un fichier"}),
              ("--marque", {"choices": ("marquee", "ninja"),
                            "help": "surcharge la marque de la matrice ; vers ninja (matrice marquee) exige --parole"}),
              ("--parole", {"help": "parole du titulaire (« fil N msg M »), exigée pour passer de marquee à ninja"}),
              ("--objet", {"help": "objet du mail (réponse par mail au titulaire ; pour un tiers : `assistant mail transferer|repondre|creer`)"}),
              ("--preflight", {"help": "référence du pre-flight CONFIRMÉ (PF-12) : exigée hors --simuler"}),
              ("--simuler", {"action": "store_true"}),
              ("--sans-pont", {"action": "store_true", "help": "pas de compte rendu immédiat via le canal de contrôle"})],
     "fn": cmd_envoyer},
    {"nom": "compte-rendu envois",
     "aide": "envois automatiques non rapportés au titulaire, marqués rapportés (point quotidien)",
     "args": [("--lecture", {"action": "store_true", "help": "ne pas marquer comme rapportés"})],
     "fn": cmd_compte_rendu_envois},
]
