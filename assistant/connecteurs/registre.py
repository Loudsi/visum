"""Registre des connecteurs : le cœur ne nomme aucun fournisseur, il demande ici le connecteur actif.

Un connecteur est un module (ou un objet) qui tient le contrat de `base.py` : collecte, lecture, aides du pre-flight et
envoi. Son nom (`NOM`) est aussi la valeur de `canal.systeme`, `identite.systeme`, `lien.systeme` et `curseur.systeme`.

- connecteurs livrés avec l'application : `INTEGRES` (nom -> module, importé à la demande seulement) ;
- un autre : `enregistrer(nom, module_ou_chemin)`, ou `[connecteur] module = mon.paquet.connecteur` dans assistant.ini ;
- un seul connecteur est ACTIF à la fois (`configurer`) : un second compte = une seconde instance (sa configuration et sa
  base), pas encore plusieurs connecteurs dans la même.

Ce module est le seul, hors de `connecteurs/<nom>/`, qui connaisse un connecteur par son nom.
"""
import importlib

from ..erreurs import ErreurExterne, ErreurUsage
from .base import manque_au_contrat

DEFAUT = "m365"
INTEGRES = {"m365": "assistant.connecteurs.m365.connecteur",
            "gmail": "assistant.connecteurs.gmail.connecteur",
            "imap": "assistant.connecteurs.imap.connecteur"}

_cibles = dict(INTEGRES)      # nom -> chemin de module (texte) ou module / objet déjà chargé
_actif = DEFAUT


def enregistrer(nom, cible):
    """Ajoute (ou remplace) un connecteur : `cible` est un chemin de module ou un module / objet déjà chargé."""
    nom = (nom or "").strip()
    if not nom:
        raise ErreurUsage("connecteur sans nom")
    _cibles[nom] = cible
    return nom


def retirer(nom):
    """Retire un connecteur ajouté (les connecteurs livrés reviennent à leur définition d'origine)."""
    global _actif
    if nom in INTEGRES:
        _cibles[nom] = INTEGRES[nom]
    else:
        _cibles.pop(nom, None)
        if _actif == nom:
            _actif = DEFAUT


def noms():
    return tuple(sorted(_cibles))


def _importer(chemin):
    try:
        return importlib.import_module(chemin)
    except ImportError as e:
        raise ErreurUsage("connecteur « %s » : import impossible (%s)" % (chemin, e))


def charger(nom=None):
    """Le connecteur demandé (l'actif par défaut), importé et vérifié contre le contrat."""
    nom = nom or _actif
    cible = _cibles.get(nom)
    if cible is None:
        raise ErreurUsage("connecteur inconnu : « %s » (connus : %s)" % (nom, ", ".join(noms())))
    module = _importer(cible) if isinstance(cible, str) else cible
    manque = manque_au_contrat(module)
    if manque:
        raise ErreurUsage("connecteur « %s » incomplet : il manque %s" % (nom, ", ".join(manque)))
    return module


def configurer(valeur=None):
    """Choisit le connecteur actif : un nom connu, ou le chemin d'un module qui porte son `NOM`. Vide = le défaut.
    Un connecteur connu n'est pas importé ici (seulement à son premier usage)."""
    global _actif
    valeur = (valeur or "").strip() or DEFAUT
    if valeur not in _cibles:
        if "." not in valeur:
            raise ErreurUsage("connecteur inconnu : « %s » (connus : %s)" % (valeur, ", ".join(noms())))
        module = _importer(valeur)
        valeur = enregistrer(getattr(module, "NOM", None), module)
    _actif = valeur
    return valeur


def systeme():
    """Nom du connecteur actif, tel qu'il est écrit en base (sans l'importer)."""
    return _actif


def actif():
    """Le module du connecteur actif."""
    return charger()


def libelle(nom=None):
    """Nom lisible du système distant, pour les messages (« Graph » pour M365)."""
    mod = charger(nom) if nom else actif()
    return getattr(mod, "LIBELLE", None) or (nom or systeme())


def capacite(nom, connecteur=None):
    """La fonction ou la valeur `nom` du connecteur demandé (actif par défaut) ; refus clair s'il ne sait pas le faire."""
    mod = charger(connecteur) if isinstance(connecteur, str) else (connecteur or actif())
    sys_nom = getattr(mod, "NOM", None) or (connecteur if isinstance(connecteur, str) else systeme())
    valeur = getattr(mod, nom, None)
    if valeur is None:
        raise ErreurExterne("le connecteur « %s » ne propose pas « %s »" % (sys_nom, nom))
    return valeur
