"""Services sur les discussions (canaux) : lister, poser une discussion connue (ex. le chat de notes du titulaire), mode
réactif temporaire."""
from .connecteurs import registre
from . import collecte, erreurs
from .noyau import depot, regles, temps
from .services_preflight import trouver_canal

TYPES = ("conversation_mail", "chat_1a1", "chat_groupe", "canal_equipe", "notes", "agenda")
# le mode réactif avance un réveil que le calme retient ; le chat de notes réveille déjà tout de suite, un agenda
# n'a pas de message
TYPES_REACTIFS = ("conversation_mail", "chat_1a1", "chat_groupe", "canal_equipe")


def canal_lister(con, args, ctx):
    ou, p = ["1=1"], []
    if args.get("type"):
        ou.append("c.type=?")
        p.append(args["type"])
    if args.get("cherche"):
        ou.append("(c.titre LIKE ? OR c.ref_externe LIKE ?)")
        p += ["%" + args["cherche"] + "%"] * 2
    lignes = depot.tous(con, """SELECT c.id, c.systeme, c.type, c.titre, c.ref_externe, c.chaud_jusqu_a, c.reactif_jusqu_a,
        (SELECT COUNT(*) FROM message m WHERE m.canal_id=c.id) AS messages,
        (SELECT MAX(recu_le) FROM message m WHERE m.canal_id=c.id) AS dernier
        FROM canal c WHERE %s ORDER BY dernier DESC LIMIT ?""" % " AND ".join(ou), p + [args.get("limite", 30)])
    for x in lignes:
        x["dernier_paris"] = temps.heure_locale(x.pop("dernier")) if x["dernier"] else None
        x["chaud"] = bool(x.pop("chaud_jusqu_a"))
        x["reactif"] = regles.est_reactif(x.pop("reactif_jusqu_a"), ctx.maintenant())     # 
        x["ref_externe"] = x["ref_externe"][:40]
    return {"canaux": lignes}


def canal_poser(con, args, ctx):
    """Crée (ou retrouve) une discussion connue. L'identifiant externe est celui de Graph (ex. « 48:notes »)."""
    if args["type"] not in TYPES:
        raise erreurs.ErreurUsage("type inconnu : %s" % args["type"])
    systeme = args.get("systeme") or registre.systeme()
    with depot.transaction(con):
        ex = depot.un(con, "SELECT * FROM canal WHERE systeme=? AND ref_externe=?", (systeme, args["ref"]))
        if ex:
            return {"canal": ex["id"], "cree": False}
        cid = depot.inserer(con, "canal", {"systeme": systeme, "type": args["type"], "ref_externe": args["ref"],
                                           "titre": args.get("titre")}, par=ctx.par, tracer=True)
    return {"canal": cid, "cree": True}


def _reportes_en_attente(con, canal_id):
    """Messages de la discussion dont le réveil attend encore le calme (lot N18) : ce qu'un mode réactif va libérer."""
    return depot.un(con, """SELECT COUNT(*) AS n FROM message WHERE canal_id=? AND reveil_reporte_info IS NOT NULL
                            AND statut IN ('nouveau','a_lire','a_repondre')""", (canal_id,))["n"]


def canal_reactif(con, args, ctx):
    """active, prolonge ou retire le mode réactif d'une discussion (décision pure : `regles.fin_mode_reactif`).
    Seul chemin d'écriture de `canal.reactif_jusqu_a`, tracé dans `historique` ; la collecte ne fait que le lire."""
    now = ctx.maintenant()
    c = trouver_canal(con, args["canal"])
    if c["type"] not in TYPES_REACTIFS:
        raison = ("le chat de notes du titulaire réveille déjà sans attendre (motif `titulaire`)" if c["type"] == "notes"
                  else "un agenda n'est pas une discussion : aucun message, aucun réveil à avancer")
        raise erreurs.ErreurUsage("canal %d (%s) : %s" % (c["id"], c["type"], raison))
    retirer = bool(args.get("retirer"))
    if retirer:
        minutes = None
    else:
        minutes = args.get("minutes")
        if minutes is None:                     # 0 reste 0 : il doit être refusé, pas remplacé par le défaut
            minutes = regles.REACTIF_MIN_DEFAUT
    try:
        nouvelle = regles.fin_mode_reactif(c["reactif_jusqu_a"], now, minutes)
    except ValueError as e:
        raise erreurs.ErreurUsage(str(e))
    actif_avant = regles.est_reactif(c["reactif_jusqu_a"], now)
    if retirer:
        action = "retire"
    elif not actif_avant:
        action = "active"
    elif nouvelle == c["reactif_jusqu_a"]:
        action = "inchange"
    else:
        action = "prolonge"
    with depot.transaction(con):
        depot.modifier(con, "canal", c["id"], {"reactif_jusqu_a": nouvelle}, par=ctx.par)
    actif = regles.est_reactif(nouvelle, now)
    reste_min = int((temps.analyser(nouvelle) - temps.analyser(now)).total_seconds() // 60) if actif else 0
    en_attente = _reportes_en_attente(con, c["id"])
    sortie = {"canal": c["id"], "titre": c["titre"], "type": c["type"], "ref_externe": c["ref_externe"][:40],
              "action": action, "actif_avant": actif_avant, "actif": actif,
              "reactif_jusqu_a": temps.heure_locale(nouvelle) if actif else None,
              "minutes": minutes, "reste_min": reste_min, "reportes_en_attente": en_attente}
    if not actif:
        return sortie
    if en_attente:
        sortie["note"] = ("%d message(s) de cette discussion attendaient le calme : libérés au prochain tour de la collecte"
                          % en_attente)
    if not temps.en_creneau(temps.analyser(now), ctx.conf.getint("collecte", "heure_debut"),
                            ctx.conf.getint("collecte", "heure_fin")):
        ctx.avertir("hors créneau (jours ouvrés, %sh-%sh, heure locale) : la collecte ne réveille que pour le chat de notes ; le mode "
                    "réactif ne prend effet que dans le créneau"
                    % (ctx.conf.get("collecte", "heure_debut"), ctx.conf.get("collecte", "heure_fin")))
    return sortie


def canal_reactifs(con, args, ctx):
    """discussions en mode réactif, fenêtre ouverte (lecture pure)."""
    now = temps.analyser(ctx.maintenant())
    lignes = []
    for c in collecte.canaux_reactifs(con, ctx.maintenant()):
        lignes.append({"canal": c["id"], "titre": c["titre"], "type": c["type"], "ref_externe": c["ref_externe"][:40],
                       "reactif_jusqu_a": temps.heure_locale(c["reactif_jusqu_a"]),
                       "reste_min": int((temps.analyser(c["reactif_jusqu_a"]) - now).total_seconds() // 60),
                       "reportes_en_attente": _reportes_en_attente(con, c["id"])})
    return {"canaux": lignes}


COMMANDES = [
    {"nom": "canal lister", "aide": "discussions connues (chats, conversations de mail), la plus récente d'abord",
     "args": [("--type", {"choices": TYPES}), ("--cherche", {"help": "morceau du titre ou de l'identifiant"}),
              ("--limite", {"type": int, "default": 30})], "fn": canal_lister},
    {"nom": "canal poser", "aide": "enregistre une discussion connue (ex. le chat de notes du titulaire, « 48:notes »)",
     "args": [("--ref", {"required": True}), ("--type", {"required": True, "choices": TYPES}),
              ("--titre", {}), ("--systeme", {"help": "défaut : le connecteur actif"})], "fn": canal_poser},
    {"nom": "canal reactif", "aide": "mode réactif temporaire d'une discussion : son réveil n'attend pas le calme "
                                     "de 2 min, un chat en est relu toutes les 15 s ; active ou prolonge (sans jamais "
                                     "raccourcir), --retirer coupe",
     "args": [("canal", {"help": "id, référence externe ou titre exact de la discussion"}),
              ("--minutes", {"type": int, "default": regles.REACTIF_MIN_DEFAUT,
                             "help": "durée depuis maintenant, de 1 à %d (défaut %d)"
                                     % (regles.REACTIF_MIN_MAX, regles.REACTIF_MIN_DEFAUT)}),
              ("--retirer", {"action": "store_true", "help": "coupe le mode réactif avant terme"})],
     "fn": canal_reactif},
    {"nom": "canal reactifs", "aide": "discussions actuellement en mode réactif", "args": [], "fn": canal_reactifs},
]
