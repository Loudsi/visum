"""Internationalisation (i18n) de l'application : anglais par défaut (`en`), catalogue français (`fr`).

Bibliothèque standard seule, aucune dépendance tierce, aucun appel réseau.
Résolution de la langue :
1. variable d'environnement `ASSISTANT_LANG` (prioritaire si définie et non vide) ;
2. réglage `[general] langue` (alias `[general] lang`) chargé par `config.charger()` ;
3. défaut : `"en"`.
"""
import configparser
import json
import os

LANGUES = ("en", "fr")
DEFAUT = "en"
VAR_ENV_VISUM = "VISUM_LANG"
VAR_ENV = "ASSISTANT_LANG"
DOSSIER_LOCALES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "locales")

_langue_configuree = None
_CATALOGUES = {}


def normaliser(valeur):
    """Normalise un code de langue (`en`, `fr`, `fr_FR.UTF-8`, `en-US`…) ; None/vide -> None ; inconnu -> ValueError."""
    if valeur is None:
        return None
    texte = str(valeur).strip()
    if not texte:
        return None
    base = texte.lower().replace("-", "_").split(".", 1)[0].split("_", 1)[0]
    if base not in LANGUES:
        raise ValueError("unknown language %r (expected: %s)" % (valeur, ", ".join(LANGUES)))
    return base


def configurer(valeur=None):
    """Configure la langue active pour le processus ; None ou vide réinitialise au défaut (`en`)."""
    global _langue_configuree
    _langue_configuree = normaliser(valeur)
    return langue()


def reinitialiser():
    """Réinitialise la langue configurée (repli sur `ASSISTANT_LANG` ou `"en"`)."""
    global _langue_configuree
    _langue_configuree = None


def _langue_env():
    for var in (VAR_ENV_VISUM, VAR_ENV):
        val = (os.environ.get(var) or "").strip()
        if val:
            return val
    return ""


def langue():
    """Langue active (`en` ou `fr`). `VISUM_LANG` puis `ASSISTANT_LANG` priment sur la configuration chargée."""
    env = _langue_env()
    if env:
        try:
            return normaliser(env)
        except ValueError:
            pass
    return _langue_configuree or DEFAUT


def charger_depuis_config_silencieux(chemin=None):
    """Lit `[general] langue` (ou alias `lang`) sans échouer, pour que `--help` suive la config avant `config.charger()`."""
    if _langue_env():
        return langue()
    if _langue_configuree is not None:
        return _langue_configuree
    from . import plateforme
    cible = chemin or os.environ.get("ASSISTANT_CONF") or plateforme.chemin_config()
    if not cible or not os.path.exists(cible):
        return langue()
    c = configparser.ConfigParser()
    try:
        c.read(cible, encoding="utf-8")
    except (OSError, configparser.Error):
        return langue()
    val = None
    if c.has_option("general", "langue") and c.get("general", "langue").strip():
        val = c.get("general", "langue")
    elif c.has_option("general", "lang") and c.get("general", "lang").strip():
        val = c.get("general", "lang")
    if val:
        try:
            configurer(val)
        except ValueError:
            pass
    return langue()


def charger_catalogue(code):
    """Charge et met en cache le catalogue JSON d'une langue supportée."""
    code = normaliser(code) or DEFAUT
    if code not in _CATALOGUES:
        chemin = os.path.join(DOSSIER_LOCALES, "%s.json" % code)
        with open(chemin, encoding="utf-8") as f:
            _CATALOGUES[code] = json.load(f)
    return _CATALOGUES[code]


def catalogue(code=None):
    """Catalogue actif (ou celui de `code`)."""
    return charger_catalogue(code or langue())


def _formater(modele, params):
    if not params:
        return modele
    try:
        return modele.format(**params)
    except (KeyError, IndexError, ValueError):
        return modele


def t(cle, /, langue_cible=None, **params):
    """Traduit `cle` dans la langue active (ou `langue_cible`), repli sur `en`, puis sur `cle`."""
    cat = catalogue(langue_cible)
    texte = cat.get(cle)
    if texte is None:
        texte = charger_catalogue(DEFAUT).get(cle, cle)
    return _formater(texte, params)


def t_ou(cle, defaut, /, langue_cible=None, **params):
    """Traduit `cle`, ou rend `defaut` si absente des catalogues."""
    cat = catalogue(langue_cible)
    texte = cat.get(cle)
    if texte is None:
        texte = charger_catalogue(DEFAUT).get(cle)
    if texte is None:
        texte = defaut
    return _formater(texte, params) if texte is not None else None


def t_cmd(nom, defaut=None, langue_cible=None):
    """Aide traduite d'une commande CLI (`cmd.<nom>`), repli sur `defaut`."""
    return t_ou("cmd." + nom, defaut, langue_cible=langue_cible)


def t_arg(drapeaux, defaut=None, langue_cible=None, commande=None):
    """Aide traduite d'un argument CLI (`arg.<commande>.<drapeau>` puis `arg.<drapeau>`), repli sur `defaut`."""
    if not defaut:
        return defaut
    if isinstance(drapeaux, str):
        drapeaux = (drapeaux,)
    cat = catalogue(langue_cible)
    for d in drapeaux:
        nom = d.lstrip("-")
        if commande:
            cle_cmd = "arg.%s.%s" % (commande, nom)
            if cle_cmd in cat:
                return cat[cle_cmd]
        cle = "arg." + nom
        if cle in cat:
            return cat[cle]
    return defaut
