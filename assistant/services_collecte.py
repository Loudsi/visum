"""Commandes de collecte et de sauvegarde : collecter, collecte etat, collecte amorcer, sauvegarder."""
import importlib
import signal
import time
from datetime import datetime, timedelta, timezone

from . import collecte, historique, notification, plateforme, sauvegarde
from .connecteurs import registre
from .erreurs import ErreurExterne, ErreurUsage
from .noyau import depot, temps


def _chemin_base(con):
    for _, nom, fichier in con.execute("PRAGMA database_list"):
        if nom == "main" and fichier:
            return fichier
    return None


class _Verrou:
    """Une seule collecte à la fois (verrou non bloquant à côté de la base, `plateforme.Verrou`)."""

    def __init__(self, con, nom="collecte"):
        base = _chemin_base(con)
        self.chemin = (base + ".%s.lock" % nom) if base else None
        self.verrou = None

    def __enter__(self):
        self.verrou = plateforme.Verrou(self.chemin)        # non bloquant ; fcntl ou msvcrt selon le système
        return self.verrou.__enter__()

    def __exit__(self, *a):
        return self.verrou.__exit__(*a)


def _connecteur():
    return registre.actif()


def _connecteur_compte(cpt, filtres_explicites=False):
    """Retourne le connecteur correspondant à `cpt['provider']` (ne réutilise `_connecteur()` que s'il correspond
    au provider cible ou est un double de test sans filtre explicite)."""
    if not filtres_explicites:
        defaut = _connecteur()
        nom_defaut = getattr(defaut, "NOM", None)
        if nom_defaut == cpt.get("provider") or nom_defaut is None:
            return defaut
    return registre.charger(cpt["provider"])


def _pont(necessaire):
    if not necessaire:
        return None
    try:
        return importlib.import_module("assistant.pont")
    except ImportError as e:
        raise ErreurExterne("module pont absent (%s) : signes impossibles, utiliser --ombre ou --a-sec" % e)


def _notifieur(con, ctx, necessaire):
    """Ce qui signe les réveils : mode `bridge` = le module `bridge`, exactement comme avant ; sinon
    l'adaptateur de `notification` (chat de notes, ou commande)."""
    if not necessaire or notification.avec_pont(ctx.conf):
        return _pont(necessaire)
    return notification.notifieur(con, ctx)


def _mode(con, args):
    if args.get("ombre"):
        return "ombre"
    m = depot.reglage(con, "mode_collecte", "reel")
    return m if m in ("ombre", "reel") else "reel"


def _creneau(ctx, now, espace_cfg=None):
    debut = (espace_cfg or {}).get("heure_debut")
    if debut is None:
        debut = ctx.conf.getint("collecte", "heure_debut")
    fin = (espace_cfg or {}).get("heure_fin")
    if fin is None:
        fin = ctx.conf.getint("collecte", "heure_fin")
    jo = (espace_cfg or {}).get("jours_ouvres_seulement")
    if jo is None:
        jo = True
    return temps.en_creneau(temps.analyser(now), debut, fin, jours_ouvres_seulement=jo)


def mode_hors_creneau(conf, creneau, force):
    """Que fait la passe ? 'complete' (dans le créneau ou --force), 'notes' (hors créneau : le chat de notes du titulaire
    seulement, `collecte.notes_hors_creneau=1` et un chat de notes configuré), 'rien' (pur)."""
    if creneau or force:
        return "complete"
    if conf.getint("collecte", "notes_hors_creneau") and collecte.refs_notes_configurees(conf.get("collecte", "chats_notes")):
        return "notes"
    return "rien"


def voie_teams(conf, creneau, force, minute_paris):
    """Que fait la passe Teams (timer 1 min) ? 'teams' (créneau ou --force : chats + chat de notes + boucle), 'notes' (hors
    créneau : le chat de notes seulement, une minute sur cinq comme), 'rien' (pur)."""
    if creneau or force:
        return "teams"
    if conf.getint("collecte", "notes_hors_creneau") and collecte.refs_notes_configurees(conf.get("collecte", "chats_notes")):
        return "notes" if minute_paris % 5 == 0 else "rien"
    return "rien"


def _recul_restant(con, genre, maintenant):
    return collecte.pause_en_cours(depot.reglage(con, "recul_%s_jusqua" % genre), maintenant)


def _noter_limitation(con, ctx, genre, stats, maintenant):
    """Bilan de limitation de la passe : un 429 vu => recul (double de 120 s à 15 min, jamais sous le
    Retry-After), une ligne au journal ; sinon le recul retombe à zéro. Rend la ligne de recul ou None."""
    cle_s, cle_j = "recul_%s_s" % genre, "recul_%s_jusqua" % genre
    actuel = int(depot.reglage(con, cle_s, "0") or 0)
    if stats and stats.get("http_429"):
        recul, pause = collecte.recul_apres_429(actuel, stats.get("retry_after_max_s"))
        jusqua = temps.vers_utc_iso(temps.analyser(maintenant) + timedelta(seconds=pause))
        depot.poser_reglage(con, cle_s, str(recul), par="code")
        depot.poser_reglage(con, cle_j, jusqua, par="code")
        ligne = ("limitation fournisseur (HTTP 429, %d fois, Retry-After %s s) : passes %s suspendues %d s (recul %d s)"
                 % (stats["http_429"], stats.get("retry_after_max_s") or "?", genre, pause, recul))
        ctx.avertir(ligne)
        return ligne
    if actuel:
        depot.poser_reglage(con, cle_s, "0", par="code")
        depot.poser_reglage(con, cle_j, "", par="code")
    return None


def _comptes_collecte(con, ctx, args):
    """Liste les comptes actifs à collecter selon `ctx.conf` et les filtres CLI (`--espace`, `--categorie`, `--compte`,
    `--outil`, `--connecteur`). Synchronise `espace` / `compte` en base (idempotent)."""
    from . import connecteurs
    from .noyau import espaces as esp_pur
    sync = connecteurs.synchroniser_base(con, ctx.conf)
    esps, cpts = esp_pur.lire_config(ctx.conf)
    esp_map = {e["slug"]: e for e in esps}
    filt = esp_pur.filtrer_comptes(
        cpts, esp_map,
        espace=args.get("espace"), categorie=args.get("categorie"),
        compte=args.get("compte"), outil=args.get("outil"), connecteur=args.get("connecteur"),
        seulement_actifs=True,
    )
    out = []
    for c in filt:
        row = sync["comptes"].get(c["slug"])
        out.append(dict(c, id=row["id"] if row else None, espace_id=row["espace_id"] if row else None,
                        _espace_cfg=esp_map.get(c["espace"])))
    return out


def _options_compte(base_opts, cpt):
    opts = dict(base_opts)
    if cpt.get("agendas"):
        opts["agendas_gmail"] = cpt["agendas"]
    if cpt.get("chats_notes"):
        opts["chats_notes"] = collecte.refs_notes_configurees(cpt["chats_notes"])
    return opts


def cmd_collecter(con, args, ctx):
    """Collecte multi-espaces / multi-comptes : `collecter` = mails + agendas + indexation (timer 5 min) ;
    `collecter --teams` = chats Teams + chat de notes + boucle des chats chauds (timer 1 min). Isolation d'erreur par compte."""
    from . import connecteurs
    now = ctx.maintenant()
    teams = bool(args.get("teams"))
    creneau = _creneau(ctx, now)
    force = args.get("force")
    cibles = _comptes_collecte(con, ctx, args)
    if not cibles:
        return {"fait": False, "raison": "aucun compte actif ne correspond aux filtres (espace ou compte en pause ?)"}
    if teams:
        minute = temps.analyser(temps.heure_locale(now)).minute
        voie = voie_teams(ctx.conf, creneau, force, minute)
        if voie == "rien":
            return {"fait": False, "raison": "hors créneau (jours ouvrés, %sh-%sh, heure locale) ; --force pour passer outre"
                    % (ctx.conf.get("collecte", "heure_debut"), ctx.conf.get("collecte", "heure_fin"))}
    else:
        if not force:
            cibles = [c for c in cibles if _creneau(ctx, now, c.get("_espace_cfg"))]
        if not cibles:
            return {"fait": False, "raison": "hors créneau (selon l'horaire configuré par espace ou %sh-%sh) ; --force pour passer outre"
                    % (ctx.conf.get("collecte", "heure_debut"), ctx.conf.get("collecte", "heure_fin"))}
        voie = "complete"
    genre = "teams" if teams else "mails"
    reste = _recul_restant(con, genre, now)
    if reste and not force:
        return {"fait": False, "raison": "recul après une limitation fournisseur (429) : encore %d s" % reste}
    mode, a_sec = _mode(con, args), bool(args.get("a_sec"))
    notifieur = _notifieur(con, ctx, mode == "reel" and not a_sec)
    if teams:
        base_options = {"seulement_teams": True} if voie == "teams" else {"seulement_notes": True}
        limite = collecte.DUREE_BOUCLE_TEAMS_S
    else:
        base_options, limite = {"sans_teams": True}, collecte.DUREE_BOUCLE_MAX_S
    filtres_explicites = any(args.get(k) for k in ("espace", "categorie", "compte", "outil", "connecteur"))
    with _Verrou(con, "teams" if teams else "collecte") as libre:
        if not libre:
            return {"fait": False, "raison": "une autre collecte %s est en cours" % ("Teams" if teams else "mails")}
        if len(cibles) == 1:
            cpt = cibles[0]
            conn = _connecteur_compte(cpt, filtres_explicites)
            with connecteurs.avec_compte(cpt):
                if hasattr(conn, "reinitialiser_statistiques"):
                    conn.reinitialiser_statistiques()
                rapport = collecte.executer(
                    con, ctx, conn, notifieur, mode, a_sec,
                    conversation=teams and not args.get("sans_conversation"),
                    options=_options_compte(base_options, cpt), limite_s=limite,
                    compte_id=cpt.get("id"), espace_id=cpt.get("espace_id"),
                )
                stats = conn.statistiques() if hasattr(conn, "statistiques") else None
            rapport["stats_connecteur"] = stats
            rapport["limitation"] = None if a_sec else _noter_limitation(con, ctx, genre, stats, ctx.maintenant())
            rapport["fait"] = True
            rapport["voie"] = voie
            rapport["compte"] = cpt["slug"]
            rapport["espace"] = cpt["espace"]
            return rapport

        # Multi-comptes : isolation d'erreur par compte
        par_compte, erreurs = {}, []
        for idx, cpt in enumerate(cibles):
            est_dernier = (idx == len(cibles) - 1)
            try:
                conn = registre.charger(cpt["provider"])
                with connecteurs.avec_compte(cpt):
                    if hasattr(conn, "reinitialiser_statistiques"):
                        conn.reinitialiser_statistiques()
                    r = collecte.executer(
                        con, ctx, conn, notifieur, mode, a_sec,
                        conversation=teams and not args.get("sans_conversation"),
                        options=_options_compte(base_options, cpt), limite_s=limite,
                        compte_id=cpt.get("id"), espace_id=cpt.get("espace_id"),
                        indexer=est_dernier,
                    )
                    r["stats_connecteur"] = conn.statistiques() if hasattr(conn, "statistiques") else None
                    r["espace"] = cpt["espace"]
                    r["provider"] = cpt["provider"]
                    par_compte[cpt["slug"]] = r
                    if r.get("erreur"):
                        erreurs.append("%s : %s" % (cpt["slug"], r["erreur"]))
            except Exception as e:      # noqa: BLE001 : isolation d'erreur entre comptes
                msg = "%s: %s" % (type(e).__name__, str(e)[:250])
                par_compte[cpt["slug"]] = {"espace": cpt["espace"], "provider": cpt["provider"], "erreur": msg}
                erreurs.append("%s : %s" % (cpt["slug"], msg))
                ctx.avertir("collecte %s en échec : %s" % (cpt["slug"], msg))
        return {"fait": True, "voie": voie, "multi_comptes": True, "comptes": list(par_compte),
                "par_compte": par_compte, "erreurs": erreurs}


def cmd_amorcer(con, args, ctx):
    from . import connecteurs
    a_sec = bool(args.get("a_sec"))
    cibles = _comptes_collecte(con, ctx, args)
    if not cibles:
        return {"fait": False, "raison": "aucun compte actif ne correspond aux filtres"}
    filtres_explicites = any(args.get(k) for k in ("espace", "categorie", "compte", "outil", "connecteur"))
    with _Verrou(con) as libre:
        if not libre:
            return {"fait": False, "raison": "une autre collecte est en cours"}
        if len(cibles) == 1:
            cpt = cibles[0]
            conn = _connecteur_compte(cpt, filtres_explicites)
            with connecteurs.avec_compte(cpt):
                rapport = collecte.executer(
                    con, ctx, conn, None, "reel", a_sec, conversation=False, amorcage=True,
                    options=_options_compte({}, cpt), compte_id=cpt.get("id"), espace_id=cpt.get("espace_id"),
                )
            rapport["fait"] = True
            rapport["compte"] = cpt["slug"]
            return rapport
        par_compte = {}
        for cpt in cibles:
            try:
                conn = registre.charger(cpt["provider"])
                with connecteurs.avec_compte(cpt):
                    par_compte[cpt["slug"]] = collecte.executer(
                        con, ctx, conn, None, "reel", a_sec, conversation=False, amorcage=True,
                        options=_options_compte({}, cpt), compte_id=cpt.get("id"), espace_id=cpt.get("espace_id"),
                    )
            except Exception as e:      # noqa: BLE001
                par_compte[cpt["slug"]] = {"erreur": "%s: %s" % (type(e).__name__, str(e)[:250])}
        return {"fait": True, "multi_comptes": True, "par_compte": par_compte}


def cmd_etat(con, args, ctx):
    now = ctx.maintenant()
    passes = []
    for p in depot.tous(con, "SELECT * FROM passe ORDER BY id DESC LIMIT ?", (int(args.get("passes") or 10),)):
        duree = None
        if p["fin"]:
            duree = int((temps.analyser(p["fin"]) - temps.analyser(p["debut"])).total_seconds())
        passes.append({"id": p["id"], "debut": temps.heure_locale(p["debut"]), "duree_s": duree, "mode": p["mode"],
                       "genre": "teams" if p["connecteur"].endswith(":teams") else "mails",
                       "nouveaux": p["nouveaux"], "erreurs": (p["erreurs"] or "")[:200] or None})
    curseurs = collecte.lire_curseurs(con, registre.systeme())
    ligne = depot.un(con, "SELECT maj_le FROM curseur WHERE systeme=? AND cle='etat'", (registre.systeme(),))
    resume = {"mails_vus": len(curseurs.get("mails_vus") or []), "chats": len(curseurs.get("chats") or {}),
              "evenements": len(curseurs.get("agenda") or {}),
              "notes": {ref: (v or [None])[0] for ref, v in (curseurs.get("notes") or {}).items()},
              "limites_signalees": curseurs.get("limites_signalees") or [],
              "maj": temps.heure_locale(ligne["maj_le"]) if ligne and ligne["maj_le"] else None}
    chauds = [{"canal_id": c["id"], "type": c["type"], "chaud_jusqu_a": temps.heure_locale(c["chaud_jusqu_a"])}
              for c in collecte.canaux_chauds(con, now)]
    reactifs = [{"canal_id": c["id"], "type": c["type"], "reactif_jusqu_a": temps.heure_locale(c["reactif_jusqu_a"])}
                for c in collecte.canaux_reactifs(con, now)]       # relus comme des chats chauds
    ouverts = depot.un(con, "SELECT COUNT(*) AS n FROM reveil WHERE pris_en_compte_le IS NULL")["n"]
    recents = [r["erreurs"] for r in depot.tous(con, "SELECT erreurs FROM passe ORDER BY id DESC LIMIT 10")]
    return {"mode_collecte": depot.reglage(con, "mode_collecte", "reel"), "dans_le_creneau": _creneau(ctx, now),
            "passes": passes, "curseurs": resume, "chats_chauds": chauds, "canaux_reactifs": reactifs,
            "reveils_ouverts": ouverts,
            "echecs_consecutifs": collecte.echecs_en_tete(recents)}


def cmd_historique(con, args, ctx):
    """Rattrapage historique (lot N9) : lecture seule de Microsoft 365, écriture en base (sauf --a-sec), aucun réveil."""
    if args.get("etat"):
        return historique.etat_curseurs(con)
    choix = [bool(args.get("chat")), bool(args.get("personne")), bool(args.get("tout"))]
    if sum(choix) > 1:
        raise ErreurUsage("--chat, --personne et --tout s'excluent")
    jours = args.get("jours") if args.get("jours") is not None else historique.JOURS_DEFAUT
    if jours < 1 or jours > 800:
        raise ErreurUsage("--jours : entre 1 et 800")
    o = {"jours": jours, "chat": args.get("chat"), "budget_secondes": args.get("budget_secondes"),
         "a_sec": bool(args.get("a_sec")), "reprendre": bool(args.get("reprendre")), "pause_s": args.get("pause"),
         "chats": args.get("seulement") != "mails", "mails": args.get("seulement") != "chats"}
    if args.get("personne"):
        from .services_memoire import resoudre_personne
        o["personne_id"] = resoudre_personne(con, args["personne"], ctx)["id"]
    connecteur = _connecteur()
    if not hasattr(connecteur, "page_mails"):        # 
        raise ErreurExterne("le connecteur « %s » ne propose pas le rattrapage historique" % registre.systeme())
    return historique.executer(con, ctx, connecteur, o, progression=bool(args.get("progression")))


def cmd_sauvegarder(con, args, ctx):
    return sauvegarde.sauvegarder(con, args.get("dossier"), datetime.now(timezone.utc),
                                  int(args.get("garder") or sauvegarde.GARDER))


def _dormir_interruptible(secondes, arret_fn):
    """Dort par tranches courtes pour réagir vite à SIGINT/SIGTERM sans dépendre d'un OS."""
    if secondes <= 0:
        return
    fin = time.monotonic() + float(secondes)
    while not arret_fn():
        reste = fin - time.monotonic()
        if reste <= 0:
            return
        time.sleep(min(0.5, reste))


def cmd_veiller(con, args, ctx):
    """Démon de veille portable (Linux, macOS, Windows, Docker — zéro systemd/cron).

    Enchaîne `collecter` à cadence configurable (`--intervalle`, défaut 300 s) et, si `--avec-teams`,
    intercale les passes rapides `--teams` (`--intervalle-teams`, défaut 60 s). Respecte les créneaux
    horaires configurés par espace et isole toute erreur réseau transitoire entre passes.
    """
    intervalle = max(0.0, float(args.get("intervalle") if args.get("intervalle") is not None else 300))
    intervalle_teams = max(0.0, float(args.get("intervalle_teams") if args.get("intervalle_teams") is not None else 60))
    avec_teams = bool(args.get("avec_teams"))
    tours_max = int(args.get("tours") or 0)
    arret = {"stop": False, "signal": None}

    def _on_signal(signum, _frame):
        arret["stop"] = True
        arret["signal"] = signum

    anciens = {}
    for sig_nom in ("SIGINT", "SIGTERM"):
        sig = getattr(signal, sig_nom, None)
        if sig is not None:
            try:
                anciens[sig] = signal.getsignal(sig)
                signal.signal(sig, _on_signal)
            except (ValueError, OSError):
                pass

    tours, erreurs, dernier = 0, 0, None
    prochain_complet = 0.0
    prochain_teams = 0.0
    try:
        while not arret["stop"]:
            maintenant_m = time.monotonic()
            base_args = {k: args.get(k) for k in ("ombre", "a_sec", "force", "sans_conversation",
                                                  "espace", "categorie", "compte", "outil", "connecteur")}
            fait_un_tour = False
            if maintenant_m >= prochain_complet:
                tours += 1
                fait_un_tour = True
                try:
                    dernier = cmd_collecter(con, dict(base_args, teams=False), ctx)
                except Exception as e:      # noqa: BLE001 : résilience démon
                    erreurs += 1
                    dernier = {"fait": False, "erreur": "%s: %s" % (type(e).__name__, str(e)[:250])}
                    ctx.avertir("veiller (complet) : %s" % dernier["erreur"])
                prochain_complet = time.monotonic() + intervalle
            elif avec_teams and maintenant_m >= prochain_teams:
                tours += 1
                fait_un_tour = True
                try:
                    dernier = cmd_collecter(con, dict(base_args, teams=True), ctx)
                except Exception as e:      # noqa: BLE001
                    erreurs += 1
                    dernier = {"fait": False, "erreur": "%s: %s" % (type(e).__name__, str(e)[:250])}
                    ctx.avertir("veiller (teams) : %s" % dernier["erreur"])
                prochain_teams = time.monotonic() + intervalle_teams

            if tours_max > 0 and tours >= tours_max:
                break
            if arret["stop"]:
                break
            prochaine_ech = min(prochain_complet, prochain_teams) if avec_teams else prochain_complet
            attente = max(0.0, prochaine_ech - time.monotonic())
            if not fait_un_tour and attente <= 0:
                attente = 0.05
            _dormir_interruptible(attente, lambda: arret["stop"])
    finally:
        for sig, handler in anciens.items():
            try:
                signal.signal(sig, handler)
            except (ValueError, OSError):
                pass

    return {
        "tours": tours,
        "erreurs": erreurs,
        "intervalle_s": intervalle,
        "avec_teams": avec_teams,
        "arret_signal": arret["signal"],
        "dernier": dernier,
    }


_FILTRES_COLLECTE = [
    ("--espace", {"help": "limiter à un espace (slug ou nom)"}),
    ("--categorie", {"choices": ("perso", "pro", "autre"), "help": "limiter à une catégorie d'espace"}),
    ("--compte", {"help": "limiter à un compte (slug ou identifiant)"}),
    ("--outil", {"help": "limiter à un outil (ex. outlook, teams, gmail, gcal)"}),
    ("--connecteur", {"help": "limiter à un connecteur (ex. m365, gmail)"}),
]

COMMANDES = [
    {"nom": "collecter", "aide": "Une passe de collecte multi-comptes : mails + agendas + indexation (timer 5 min) ; avec --teams, chats Teams + chat de "
                                 "notes + chats chauds (timer 1 min). Hors créneau : le chat de notes seulement (--teams).",
     "args": [("--teams", {"action": "store_true", "help": "passe Teams (chats + chat de notes + chats chauds, 50 s au plus) "
                                                          "au lieu de la passe mails + agenda"}),
              ("--ombre", {"action": "store_true", "help": "calcule les réveils sans signer (reveil detail='ombre')"}),
              ("--a-sec", {"action": "store_true", "help": "lit et calcule, n'écrit rien en base, ne signe pas"}),
              ("--force", {"action": "store_true", "help": "même hors créneau (jours ouvrés 8h-20h, heure locale)"}),
              ("--sans-conversation", {"action": "store_true", "help": "pas de boucle des chats chauds"}),
              *_FILTRES_COLLECTE],
     "fn": cmd_collecter},
    {"nom": "veiller", "aide": "Démon de veille portable (Linux, macOS, Windows, Docker — zéro systemd/cron) : "
                               "enchaîne `collecter` à cadence configurable en respectant les horaires par espace.",
     "args": [("--intervalle", {"type": float, "default": 300.0,
                                "help": "secondes entre deux passes complètes mails/agenda (défaut 300)"}),
              ("--avec-teams", {"action": "store_true",
                                "help": "intercaler aussi les passes rapides `--teams`"}),
              ("--intervalle-teams", {"type": float, "default": 60.0,
                                      "help": "secondes entre deux passes `--teams` (défaut 60)"}),
              ("--tours", {"type": int, "default": 0,
                           "help": "arrêter après N passes (0 = continu jusqu'à Ctrl+C / SIGTERM)"}),
              ("--ombre", {"action": "store_true", "help": "calcule les réveils sans notifier"}),
              ("--a-sec", {"action": "store_true", "help": "lit et calcule, n'écrit rien en base"}),
              ("--force", {"action": "store_true", "help": "même hors créneau horaire"}),
              ("--sans-conversation", {"action": "store_true", "help": "pas de boucle des chats chauds"}),
              *_FILTRES_COLLECTE],
     "fn": cmd_veiller},
    {"nom": "collecte etat", "aide": "Dernières passes, curseurs, chats chauds, canaux en mode réactif, réveils ouverts.",
     "args": [("--passes", {"type": int, "default": 10, "help": "nombre de passes listées"})], "fn": cmd_etat},
    {"nom": "collecte amorcer", "aide": "Premier passage : enregistre l'existant en 'clos' (amorçage), aucun réveil.",
     "args": [("--a-sec", {"action": "store_true", "help": "n'écrit rien"}), *_FILTRES_COLLECTE], "fn": cmd_amorcer},
    {"nom": "collecte historique",
     "aide": "Rattrapage historique en LECTURE SEULE de M365 : chats Teams + mails reçus/envoyés sur N jours, versés `clos` "
             "(raison historique), jamais de réveil ; reprenable, rejouable, borné. Sortie : des comptes.",
     "args": [("--jours", {"type": int, "help": "fenêtre en jours (défaut %d)" % historique.JOURS_DEFAUT}),
              ("--chat", {"action": "append", "help": "un chat (id Graph ou titre exact), répétable"}),
              ("--personne", {"help": "les chats dont cette personne est membre (par identité), sans les mails"}),
              ("--tout", {"action": "store_true", "help": "tous les chats et les mails (défaut)"}),
              ("--seulement", {"choices": ("mails", "chats"), "help": "limiter à une famille"}),
              ("--budget-secondes", {"type": float, "help": "s'arrête proprement au-delà (reprendre avec --reprendre)"}),
              ("--reprendre", {"action": "store_true", "help": "reprend aux curseurs (sans : on repart du haut, rejeu idempotent)"}),
              ("--a-sec", {"action": "store_true", "help": "lit et compte, n'écrit rien"}),
              ("--pause", {"type": float, "help": "secondes entre deux appels Graph (défaut %.2f)" % historique.PAUSE_DEFAUT_S}),
              ("--progression", {"action": "store_true", "help": "une ligne JSON de comptes sur stderr toutes les 30 s"}),
              ("--etat", {"action": "store_true", "help": "lecture pure : sources par état, comptes, dernière mise à jour"})],
     "fn": cmd_historique},
    {"nom": "sauvegarder", "aide": "Copie cohérente de la base (rotation : 5 dernières).",
     "args": [("--dossier", {"help": "défaut : sauvegardes/ à côté de la base"}),
              ("--garder", {"type": int, "default": sauvegarde.GARDER, "help": "nombre de copies gardées"})],
     "fn": cmd_sauvegarder},
]
