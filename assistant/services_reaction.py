"""Réactions Teams : accuser réception d'un message par un emoji, sans écrire de message.

`reagir` est soumise aux garde-fous d'un envoi (mode de la matrice, mandat ou parole du titulaire, interrupteur
`auto_suspendu`, membres du chat relus à Graph) mais sans texte, sans marque, sans proposition ni compte rendu au titulaire.
Trace : une ligne `envoi` de type 'reaction' (réservée AVANT le POST ; `message_id` = message réagi, `ref_message`
reste vide : il désigne les messages que nous avons postés), une ligne d'historique avec la réaction, une ligne
`ecritures.log` (`teams-reaction`, sans contenu). `message_statut` ne change pas.
"""
from . import paroles, services_envoi as se, services_preflight as sp, services_regles as sr
from .connecteurs import registre
from .erreurs import ErreurExterne, ErreurUsage, Refus
from .noyau import depot, preflight as pfl, regles

TYPES_CHAT = ("chat_1a1", "chat_groupe", "notes")


def controles_locaux_reaction(canal, message):
    """Refus propres à la réaction, ajoutés à ceux de `regles.controler_reaction` (pur)."""
    refus = []
    if canal["systeme"] != registre.systeme():
        refus.append({"code": "canal_non_gere", "raison": "système %s : aucun connecteur de réaction" % canal["systeme"],
                      "regle": "connecteurs"})
    if canal["type"] not in TYPES_CHAT:
        refus.append({"code": "canal_non_gere", "raison": "discussion de type %s : une réaction ne se pose que dans un "
                      "chat Teams (chat_1a1, chat_groupe, notes)" % canal["type"], "regle": "connecteurs"})
    if not message.get("ref_message"):
        refus.append({"code": "message_sans_id_graph", "raison": "le message n'a pas d'identifiant Graph en base",
                      "regle": "connecteurs"})
    return refus


def refus_reaction_incertaine(existante):
    """Refus (dict) quand une réaction précédente sur ce message est d'issue inconnue (pur)."""
    return {"code": "reaction_incertaine", "regle": "envoi unique",
            "raison": "une réaction sur ce message (envoi #%s) est d'issue INCERTAINE : vérifier le chat puis "
                      "`envoi resoudre` avant de réessayer" % existante["id"]}


def cmd_reagir(con, args, ctx):
    try:
        reaction = registre.capacite("valider_reaction")(args.get("reaction"))
    except ValueError as e:
        raise ErreurUsage(str(e))
    retirer = bool(args.get("retirer"))
    conn = se._connecteur()
    message, canal = se._message(con, args["message"])

    mode = se._mode(con, ctx, canal, message)
    mandat = depot.un(con, "SELECT m.*, p.statut_verif AS parole_statut FROM mandat m "
                           "LEFT JOIN parole p ON p.id=m.parole_id WHERE m.id=?",
                      (mode["mandat_id"],)) if mode["mandat_id"] else None
    garde_membres, _ = se._garde(con, canal["id"])
    cible = se.type_cible(canal["type"], bool(garde_membres))
    groupe_sans_garde = canal["type"] == "chat_groupe" and not garde_membres
    # attendus d'un groupe sans garde = membres confirmés au pre-flight, chargés avant la lecture Graph
    pf_membres = sp.charger(con, args.get("preflight")) if groupe_sans_garde else None
    membres_vus, attendus = se.membres_du_chat(conn, ctx, canal, cible, garde_membres, preflight=pf_membres)

    refus, parole, parole_id = [], None, None
    if args.get("parole"):
        try:
            parole_id = paroles.exiger(con, ctx, args["parole"])
            parole = depot.un(con, "SELECT * FROM parole WHERE id=?", (parole_id,))
        except Refus as r:
            refus += r.refus
    maintenant = ctx.maintenant()
    demande = {"mode": mode, "auto_suspendu": depot.reglage(con, "auto_suspendu", "0") == "1", "parole": parole,
               "mandat": mandat, "type_cible": cible, "chat_individuel": canal["type"] in ("chat_1a1", "notes"),
               "membres_vus": membres_vus, "membres_attendus": attendus,
               "membres_pre_flight": groupe_sans_garde, "maintenant": maintenant}
    refus += regles.controler_reaction(demande) + controles_locaux_reaction(canal, message)
    # ----: pre-flight d'action `reaction`, lié à la réaction (et à son sens), au canal et au message
    texte_pf = pfl.texte_de_reaction(reaction, retirer)
    ligne_pf = None
    if args.get("preflight") or not args.get("simuler"):
        ligne_pf, refus_pf = sp.verifier(con, args.get("preflight"), {
            "action": "reaction", "canal_id": canal["id"], "texte_sha256": pfl.hash_texte(texte_pf),
            "destinataires_ids": [i["personne_id"] for i in sr.interlocuteurs(con, canal, message)
                                  if i["personne_id"] is not None],
            "ignorer_ids": [r["id"] for r in depot.tous(con, "SELECT id FROM personne WHERE est_titulaire=1")],
            "message_id": message["id"], "mandat_engagement": sp.engagement_du_mandat(con, mode),
            "empreinte_membres": pfl.empreinte_membres(membres_vus),      # composition du jour
            "maintenant": maintenant})
        refus += refus_pf
    # ---- lot N18 : « la discussion a bougé » (indicatif), depuis l'ouverture du pre-flight
    bouge = None
    if ligne_pf is not None and pfl.etat_effectif(ligne_pf, maintenant) == "confirme":
        bouge = sp.controle_bouge(con, ctx, conn, ligne_pf, ligne_pf["cree_le"], simule=bool(args.get("simuler")))
        refus += bouge["refus"]
    incertaine = depot.un(con, "SELECT * FROM envoi WHERE message_id=? AND type='reaction' AND simule=0 "
                               "AND ref_message IS NULL AND http IS NULL ORDER BY id DESC LIMIT 1", (message["id"],))
    if incertaine:
        refus.append(refus_reaction_incertaine(incertaine))
    voie_auto = mode["envoi"] == "auto" and not demande["auto_suspendu"] and not parole_id
    resume = {"autorise": not refus, "simule": bool(args.get("simuler")), "mode": mode["envoi"],
              "voie": "auto" if voie_auto else "valide", "reaction": reaction, "retirer": retirer,
              "refus": refus, "explication_mode": mode["explication"], "canal": canal.get("titre") or canal["ref_externe"],
              "preflight": args.get("preflight") or "absent (exigé à la réaction réelle : `preflight ouvrir --action reaction`)"}
    if bouge is not None and bouge["nouveaux"]:
        resume["discussion_a_bouge"] = bouge["nouveaux"]
    if args.get("simuler"):
        return resume
    if refus:
        raise Refus(refus[0]["code"], refus[0]["raison"], refus[0].get("regle"), refus=refus)
    autorisation = sp.autorisation_envoi(ligne_pf, canal["ref_externe"], maintenant)

    parole_trace = parole or (mandat and depot.un(con, "SELECT * FROM parole WHERE id=?", (mandat["parole_id"],)))
    ref_parole = paroles.libelle(parole_trace) if parole_trace else "-"
    if voie_auto:
        ref_parole = "mandat %s (%s)" % (mandat["id"], ref_parole)
    ref_parole += " ; %s" % sp.libelle_reference(ligne_pf["id"])

    with depot.transaction(con):      # réservation AVANT le POST : un échec incertain laisse une trace bloquante
        envoi_id = depot.inserer(con, "envoi", {
            "type": "reaction", "proposition_id": None, "message_id": message["id"], "canal_id": canal["id"],
            "ref_message": None, "mode": "auto" if voie_auto else "valide", "marque": None,
            "mandat_id": mode["mandat_id"], "regle_mode_id": mode["regle_mode_id"],
            "parole_id": parole_trace and parole_trace["id"], "taille": len(reaction), "http": None,
            "le": maintenant, "simule": 0}, par=ctx.par)
        sp.consommer(con, ligne_pf, pfl.hash_texte(texte_pf), maintenant, envoi_id)
    journal = se._chemin_journal()
    try:
        res = conn.reagir(canal["ref_externe"], message["ref_message"], reaction, retirer=retirer,
                         autorisation=autorisation)
        http = (res or {}).get("http")
        if http and http >= 300:
            if http >= 500:
                raise se.ErreurEnvoiIncertain("%s a répondu HTTP %s à la réaction" % (registre.libelle(), http), statut=http)
            raise ErreurExterne("%s a répondu HTTP %s à la réaction" % (registre.libelle(), http))
    except Exception as e:
        if se.echec_certain(e):
            with depot.transaction(con):
                sp.liberer(con, envoi_id)
                con.execute("DELETE FROM envoi WHERE id=?", (envoi_id,))
            raise
        se._journaliser(ctx, journal, maintenant, "teams-reaction-incertain", resume["canal"], ref_parole, reaction)
        raise ErreurExterne("réaction incertaine : vérifier le chat avant de réessayer ; la réservation d'envoi #%d est "
                            "conservée (`envoi incertains`, `envoi resoudre`) (%s : %s)"
                            % (envoi_id, type(e).__name__, str(e)[:200]))
    se._journaliser(ctx, journal, maintenant, "teams-reaction", resume["canal"], ref_parole, reaction)
    with depot.transaction(con):
        con.execute("UPDATE envoi SET http=?, le=? WHERE id=?", ((res or {}).get("http") or 204, maintenant, envoi_id))
        depot.historiser(con, "envoi", envoi_id, "reaction", reaction if retirer else None,
                         None if retirer else reaction, ctx.par, parole_id)
    resume.update({"envoye": True, "envoi_id": envoi_id, "http": (res or {}).get("http"), "parole": ref_parole,
                   "journal": journal, "message_statut": "inchange"})
    return resume


COMMANDES = [
    {"nom": "reagir",
     "aide": "réagit (👍, ✅…) à un message Teams sans écrire de message, selon la matrice ; --simuler n'écrit rien",
     "args": [("--message", {"type": int, "required": True, "help": "id du message en base (avec identifiant Graph)"}),
              ("--reaction", {"required": True, "help": "un emoji, ou like|heart|laugh|surprised|sad|angry"}),
              ("--retirer", {"action": "store_true", "help": "retire la réaction (unsetReaction)"}),
              ("--parole", {"help": "parole du titulaire (« fil N msg M » ou « notes <id> ») : exigée en mode proposition"}),
              ("--preflight", {"help": "référence du pre-flight CONFIRMÉ d'action reaction (PF-12) : exigée hors --simuler"}),
              ("--simuler", {"action": "store_true"})],
     "fn": cmd_reagir},
]
