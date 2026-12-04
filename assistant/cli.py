"""CLI : assistant <objet> <verbe> [options] [--json]

Les commandes viennent des modules `services_*.py` du paquet : chacun expose
COMMANDES = [{"nom": "personne chercher", "aide": str, "args": [(drapeaux, options argparse)],
              "fn": callable(con, args: dict, ctx: Contexte) -> dict}]
Sortie --json : une enveloppe unique. Codes de sortie : 0 succès, 2 usage, 3 refus d'un garde-fou, 4 externe.
"""
import argparse
import importlib
import json
import os
import pkgutil
import sys
from datetime import datetime, timezone

from . import i18n
try:
    from . import compat
except ImportError:
    compat = None
from . import config as cfg
from .erreurs import CODE_EXTERNE, CODE_REFUS, CODE_USAGE, ErreurExterne, ErreurUsage, Refus
from .noyau import depot, temps


class Contexte:
    """Ce que reçoit une commande en plus de la connexion."""

    def __init__(self, conf, par="assistant", maintenant=None):
        self.conf = conf
        self.par = par
        self._maintenant = maintenant
        self.avertissements = []

    def maintenant(self):
        """Heure courante, UTC ISO."""
        return self._maintenant() if self._maintenant else depot.maintenant()

    def avertir(self, texte):
        self.avertissements.append(texte)


_MODULES_SERVICES_SECOURS = (
    "services_accueil", "services_agenda", "services_apprentissage",
    "services_canal", "services_canal_membres", "services_chat",
    "services_collecte", "services_connexion", "services_echanges",
    "services_emetteur", "services_envoi", "services_envoi_reprise",
    "services_etat", "services_fusion", "services_import",
    "services_inventaire", "services_mail", "services_memoire",
    "services_preflight", "services_reaction", "services_recherche",
    "services_regles", "services_routage", "services_style", "services_tire",
)


def _noms_modules_services(paquet):
    noms = [m.name for m in pkgutil.iter_modules(paquet.__path__) if m.name.startswith("services_")]
    if noms:
        return noms
    trouves = set()
    for finder in sys.meta_path:
        toc = getattr(finder, "toc", None)
        if toc:
            for item in toc:
                if isinstance(item, str) and item.startswith("assistant.services_") and item.count(".") == 1:
                    trouves.add(item.split(".", 1)[1])
    if trouves:
        return sorted(trouves)
    return list(_MODULES_SERVICES_SECOURS)


def charger_commandes():
    import assistant
    commandes = {}
    for nom in _noms_modules_services(assistant):
        mod = importlib.import_module("assistant." + nom)
        for c in getattr(mod, "COMMANDES", []):
            commandes[c["nom"]] = c
    return commandes


def _version_visum():
    try:
        from visum import __version__
        return __version__
    except ImportError:
        return "0.2.0"


def construire_parseur(commandes):
    p = argparse.ArgumentParser(prog="visum", description=i18n.t("cli.description"))
    p.add_argument("--version", action="version", version=f"%(prog)s {_version_visum()}")
    p.add_argument("--json", action="store_true", help=i18n.t("cli.arg_json"))
    p.add_argument("--base", help=i18n.t("cli.arg_base"))
    type_par = compat.entree("par") if compat is not None else str
    p.add_argument("--par", default="assistant", choices=("assistant", "titulaire", "code"), type=type_par,
                   help=i18n.t("cli.arg_par"))
    sub = p.add_subparsers(dest="_commande", metavar=i18n.t("cli.metavar_commande"))
    _arbre(sub, [(nom.split(), c) for nom, c in sorted(commandes.items())], 0)
    return p


def _arbre(sub, entrees, profondeur):
    """Sous-parseurs imbriqués : « agenda bloc lier » = agenda -> bloc -> lier. Un mot est une feuille s'il termine une
    seule commande ; sinon il ouvre un niveau de plus (verbe obligatoire)."""
    groupes = {}
    for mots, c in entrees:
        groupes.setdefault(mots[0], []).append((mots[1:], c))
    for mot, liste in groupes.items():
        feuille = next((c for reste, c in liste if not reste), None)
        sp = sub.add_parser(mot, help=(i18n.t_cmd(feuille["nom"], feuille["aide"]) if feuille and len(liste) == 1 else None))
        if feuille is not None and len(liste) == 1:
            _ajouter_args(sp, feuille)
            sp.set_defaults(_nom=feuille["nom"])
            continue
        sv = sp.add_subparsers(dest="_verbe%d" % profondeur, metavar=i18n.t("cli.metavar_verbe"), required=True)
        _arbre(sv, [(reste, c) for reste, c in liste if reste], profondeur + 1)


def _ajouter_args(parseur, commande):
    # options globales acceptées aussi après la commande (« assistant etat --json »)
    parseur.add_argument("--json", action="store_true", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    parseur.add_argument("--base", default=argparse.SUPPRESS, help=argparse.SUPPRESS)
    type_par = compat.entree("par") if compat is not None else str
    parseur.add_argument("--par", default=argparse.SUPPRESS, choices=("assistant", "titulaire", "code"),
                         type=type_par, help=argparse.SUPPRESS)
    for drapeaux, opts in commande.get("args", []):
        if isinstance(drapeaux, str):
            drapeaux = (drapeaux,)
        opts_arg = compat.options(drapeaux, opts) if compat is not None else opts
        if "help" in opts_arg and opts_arg["help"] is not argparse.SUPPRESS:
            opts_arg = dict(opts_arg, help=i18n.t_arg(drapeaux, opts_arg["help"], commande=commande["nom"]))
        parseur.add_argument(*drapeaux, **opts_arg)


def enveloppe_ok(nom, donnees, avertissements, maintenant_iso):
    return {"ok": True, "commande": nom, "heure_paris": temps.heure_locale(maintenant_iso),
            "donnees": donnees, "avertissements": avertissements}


def enveloppe_refus(nom, refus, maintenant_iso):
    return {"ok": False, "commande": nom, "heure_paris": temps.heure_locale(maintenant_iso),
            "refus": refus[0] if len(refus) == 1 else refus[0], "refus_tous": refus}


def rendre_texte(obj, indent=0):
    """Rendu lisible (hors --json) : clés et listes, sans fioriture."""
    pad = "  " * indent
    lignes = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            if isinstance(v, (dict, list)) and v:
                lignes.append("%s%s :" % (pad, k))
                lignes.extend(rendre_texte(v, indent + 1))
            else:
                lignes.append("%s%s : %s" % (pad, k, v if v not in (None, "") else "-"))
    elif isinstance(obj, list):
        for v in obj:
            if isinstance(v, (dict, list)):
                lignes.append("%s-" % pad)
                lignes.extend(rendre_texte(v, indent + 1))
            else:
                lignes.append("%s- %s" % (pad, v))
    else:
        lignes.append("%s%s" % (pad, obj))
    return lignes


def main(argv=None, commandes=None):
    for flux in (sys.stdout, sys.stderr):
        if hasattr(flux, "reconfigure"):
            try:
                flux.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass
    i18n.charger_depuis_config_silencieux()
    commandes = commandes or charger_commandes()
    p = construire_parseur(commandes)
    try:
        ns = p.parse_args(argv)
    except SystemExit as e:
        return CODE_USAGE if e.code else 0
    if not getattr(ns, "_nom", None):
        p.print_help()
        return CODE_USAGE
    commande = commandes[ns._nom]
    try:
        conf = cfg.charger()
    except ErreurUsage as e:
        print(i18n.t("cli.usage_prefixe", detail=e), file=sys.stderr)
        return CODE_USAGE
    ctx = Contexte(conf, par=ns.par)
    maintenant = ctx.maintenant()
    args = {k: v for k, v in vars(ns).items() if not k.startswith("_")}
    sortie, code = None, 0
    con = None
    try:
        con = depot.ouvrir(ns.base or os.environ.get("ASSISTANT_DB") or os.path.expanduser(conf.get("base", "chemin")))
        donnees = commande["fn"](con, args, ctx)
        sortie = enveloppe_ok(ns._nom, donnees, ctx.avertissements, maintenant)
    except Refus as r:
        sortie, code = enveloppe_refus(ns._nom, r.refus, maintenant), CODE_REFUS
    except ErreurUsage as e:
        sortie = {"ok": False, "commande": ns._nom, "erreur": {"code": "usage", "raison": str(e)}}
        code = CODE_USAGE
    except ErreurExterne as e:
        sortie = {"ok": False, "commande": ns._nom, "erreur": {"code": "externe", "raison": str(e)}}
        code = CODE_EXTERNE
    finally:
        if con is not None:
            con.close()
    if args.get("json"):
        sortie_locale = temps.avec_cles_locales(sortie)
        rendu_json = compat.avec_alias(sortie_locale) if compat is not None else sortie_locale
        print(json.dumps(rendu_json, ensure_ascii=False, indent=1, default=str))
    elif sortie.get("ok"):
        print("\n".join(rendre_texte(sortie["donnees"])))
        for a in sortie.get("avertissements", []):
            print("! " + a, file=sys.stderr)
    else:
        refus = sortie.get("refus_tous") or [sortie.get("erreur", {})]
        for r in refus:
            print("%s : %s" % (r.get("code", i18n.t("cli.erreur_defaut")), r.get("raison", "")), file=sys.stderr)
    return code
