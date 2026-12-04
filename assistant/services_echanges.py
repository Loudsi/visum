"""`echanges --personne X` (lot N17) : fil chronologique des derniers échanges avec une personne, tous canaux
confondus, texte ENTIER (borne de sécurité 6 000 caractères), secrets masqués. LECTURE PURE. Règles : `noyau/echanges.py`.

Utilisé aussi par le pre-flight (bloc `echanges_personne`). Le code ne qualifie jamais le ton : il rend les textes."""
from . import services_memoire as mem
from .erreurs import ErreurUsage
from .noyau import depot, echanges as ech, temps

META = ("m.id, m.canal_id, c.type AS canal_type, m.recu_le, m.emetteur, m.de_titulaire, m.auteur_personne_id")
COTE_TITULAIRE = "(m.de_titulaire=1 OR m.emetteur IN ('titulaire','assistant','assistant_presume'))"


def resoudre_canal(con, ref):
    """(types|None, ids|None) : un type (`chat_1a1`…), un id ou un titre EXACT."""
    r = str(ref).strip()
    if r in ech.TYPES_CANAL:
        return {r}, None
    if r.isdigit():
        if depot.un(con, "SELECT id FROM canal WHERE id=?", (int(r),)):
            return None, {int(r)}
    ids = {x["id"] for x in depot.tous(con, "SELECT id FROM canal WHERE titre=? OR ref_externe=?", (r, r))}
    if not ids:
        raise ErreurUsage("canal « %s » : ni type (%s), ni id, ni titre exact" % (r, ", ".join(ech.TYPES_CANAL)))
    return None, ids


def candidats(con, pe, espace_id=None):
    """(auteur, directs, groupes) : voir `noyau/echanges.combiner`. Métadonnées seules (le texte vient après la sélection)."""
    pid = pe["id"]
    base = "SELECT %s FROM message m JOIN canal c ON c.id=m.canal_id " % META
    filtre_esp = " AND c.espace_id=?" if espace_id is not None else ""
    arg_esp = (espace_id,) if espace_id is not None else ()
    auteur = depot.tous(con, base + "WHERE m.auteur_personne_id=?" + filtre_esp, (pid,) + arg_esp)
    directs = depot.tous(con, base + "WHERE %s AND c.type='chat_1a1' AND (m.canal_id IN (SELECT canal_id FROM canal_membre "
                         "WHERE personne_id=?) OR m.canal_id IN (SELECT canal_id FROM message WHERE auteur_personne_id=?))"
                         % COTE_TITULAIRE + filtre_esp, (pid, pid) + arg_esp)
    directs += depot.tous(con, base + "WHERE %s AND m.id IN (SELECT message_id FROM message_destinataire WHERE personne_id=?)"
                          % COTE_TITULAIRE + filtre_esp, (pid,) + arg_esp)
    groupes = depot.tous(con, base + "WHERE %s AND c.type NOT IN ('chat_1a1','conversation_mail','notes','agenda') AND "
                         "m.canal_id IN (SELECT canal_id FROM message WHERE auteur_personne_id=?)"
                         % COTE_TITULAIRE + filtre_esp, (pid,) + arg_esp)
    return auteur, directs, groupes


def selection(con, pe, depuis_utc=None, types=None, canal_ids=None, espace_id=None):
    """Tous les messages retenus pour la personne (chronologique, métadonnées)."""
    auteur, directs, groupes = candidats(con, pe, espace_id=espace_id)
    comb = ech.combiner(auteur, directs, groupes, pe["nature"] in ech.NATURES_AUTOMATE)
    return ech.filtrer(comb, depuis_utc, types, canal_ids)


def rendre(con, metas):
    """Métas retenues -> entrées complètes (texte entier borné et masqué), même ordre."""
    sortie = []
    for mt in metas:
        m = depot.un(con, "SELECT m.*, c.type AS canal_type, c.titre AS canal_titre, c.ref_externe AS canal_ref FROM message m "
                          "JOIN canal c ON c.id=m.canal_id WHERE m.id=?", (mt["id"],))
        sortie.append(ech.presenter(m, m["canal_titre"] or m["canal_ref"], mem.p(m["recu_le"])))
    return sortie


def derniers_echanges(con, pe, n=ech.N_DEFAUT, espace_id=None):
    """Bloc du pre-flight pour une personne (pas de refus : informe seulement ; isolé par `espace_id` si fourni)."""
    metas = ech.derniers(selection(con, pe, espace_id=espace_id), n)
    items = rendre(con, metas)
    for i in items:
        i["message_id"] = i.pop("id")
    bloc = {"personne": {"id": pe["id"], "slug": pe["slug"], "nom": pe["nom"]}, "retourne": len(items),
            "ordre": "chronologique (le plus ancien d'abord)", "echanges": items}
    note = ech.note_volume(len(items))
    if note:
        bloc["note"] = note
    return bloc


def _canaux_par_filtres(con, args):
    """Résout les IDs de canaux correspondant à `--espace`, `--categorie`, `--compte`, `--outil` (None si aucun filtre)."""
    if not any(args.get(k) for k in ("espace", "categorie", "compte", "outil")):
        return None
    sql = ("SELECT c.id FROM canal c LEFT JOIN espace e ON e.id=c.espace_id "
           "LEFT JOIN compte cp ON cp.id=c.compte_id WHERE 1=1")
    params = []
    if args.get("espace"):
        val = args["espace"].strip().casefold()
        sql += " AND (lower(e.slug)=? OR lower(e.nom)=?)"
        params.extend([val, val])
    if args.get("categorie"):
        sql += " AND lower(e.categorie)=?"
        params.append(args["categorie"].strip().casefold())
    if args.get("compte"):
        val = args["compte"].strip().casefold()
        sql += " AND (lower(cp.slug)=? OR lower(cp.identifiant)=?)"
        params.extend([val, val])
    if args.get("outil"):
        sql += " AND lower(c.outil)=?"
        params.append(args["outil"].strip().casefold())
    return {r["id"] for r in depot.tous(con, sql, tuple(params))}


def echanges(con, args, ctx):
    pe = mem.resoudre_personne(con, args["personne"], ctx)          # lecture : tolérante, avertit « résolu depuis… »
    depuis = None
    if args.get("depuis"):
        try:
            depuis = ech.borne_depuis(args["depuis"], ctx.maintenant())
        except ValueError as e:
            raise ErreurUsage(str(e))
    types = ids = None
    if args.get("canal"):
        types, ids = resoudre_canal(con, args["canal"])
    filt_canaux = _canaux_par_filtres(con, args)
    if filt_canaux is not None:
        ids = (set(ids) & filt_canaux) if ids is not None else filt_canaux
    n = args.get("n")
    if n is not None and n < 1:
        raise ErreurUsage("--n : au moins 1")
    if n is None:
        n = ech.N_DEPUIS if depuis else ech.N_COMMANDE
    trouves = selection(con, pe, depuis, types, ids)
    items = rendre(con, ech.derniers(trouves, n))
    return {"personne": {"id": pe["id"], "slug": pe["slug"], "nom": pe["nom"], "nature": pe["nature"]},
            "periode": {"depuis_paris": mem.p(depuis) if depuis else None, "n": n,
                        "canal": args.get("canal")},
            "total_trouve": len(trouves), "retourne": len(items), "ordre": "chronologique (le plus ancien d'abord)",
            "echanges": items}


COMMANDES = [
    {"nom": "echanges", "aide": "derniers échanges avec une personne, tous canaux confondus, texte entier (lecture pure)",
     "args": [("--personne", {"required": True, "help": "id, slug ou nom"}),
              ("--n", {"type": int, "help": "nombre d'échanges (défaut 10 ; 50 avec --depuis)"}),
              ("--depuis", {"help": "7j, 30j ou AAAA-MM-JJ"}),
              ("--canal", {"help": "id, titre exact, ou type (chat_1a1, chat_groupe, conversation_mail…)"}),
              ("--espace", {"help": "filtrer par espace (slug ou nom)"}),
              ("--categorie", {"choices": ("perso", "pro", "autre"), "help": "filtrer par catégorie d'espace"}),
              ("--compte", {"help": "filtrer par compte (slug ou identifiant)"}),
              ("--outil", {"help": "filtrer par outil (ex. outlook, teams, gmail)"})],
     "fn": echanges},
]
