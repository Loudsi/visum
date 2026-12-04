"""Configuration (aucun secret) : ~/.config/assistant/assistant.ini (Windows : %APPDATA%\\assistant\\assistant.ini), avec défauts.

Les secrets Microsoft restent dans ~/.config/m365/ ; rien de secret ici.
Aucun défaut n'est propre à un titulaire : les réglages du canal de contrôle viennent de son `assistant.ini` ;
un réglage requis absent est refusé par `exiger`, jamais deviné.
Les réglages [bridge] ne sont exigés qu'en `[notification] mode = bridge` (voir `notification.py`).
Défauts propres au système (`plateforme.py`) : chemin du fichier et de la base ; sous Windows la recherche
sémantique est coupée (`[recherche] actif = 0`). Linux et macOS : défauts inchangés. `ASSISTANT_CONF` garde la priorité.
"""
import configparser
import os

from . import i18n, plateforme
try:
    from . import compat
except ImportError:
    compat = None
from .connecteurs import registre
from .noyau import regles, temps

CHEMIN = plateforme.chemin_config()

_DEFAUTS_COMMUNS = {
    "general": {
        "fuseau": "",                    # nom IANA (ex. Europe/Paris) ; vide = fuseau du système
        "langue": i18n.DEFAUT,           # langue des messages utilisateur : en (défaut) ou fr (alias : lang)
        "marque_defaut": regles.MARQUE_DEFAUT_INITIALE,  # marquee (défaut) ou ninja
    },
    "connecteur": {
        "module": "m365",                # nom d'un connecteur livré, ou chemin d'un module qui tient le contrat
    },
    "connecteurs": {
        "actifs": "",                    # CSV ordonné de providers (ex. m365, gmail) ; vide = [connecteur] module
    },
    "bridge": {
        "cmd": "",                       # external JSON stdin/stdout bridge command
        "channel": "",                   # control channel / thread for wake-ups (optional)
        "owner_channel": "",             # owner channel / thread (consent, questions, reports)
        "owner_author": "",              # expected owner handle for consent verification
        "timeout_s": "60",               # bridge subprocess timeout in seconds
    },
    "notification": {                    # how Visum notifies the agent and owner
        "mode": "notes",                 # notes (default) | command | bridge
        "bridge_cmd": "",                # optional alias for [bridge] cmd
        "commande_reveil": "",           # mode command: executable + args (no shell), wake line appended
        "delai_s": "30",                 # mode command: timeout in seconds
        "plafond_heure": "20",           # modes notes / command: max notifications per hour in self-notes chat
    },
    "collecte": {
        "heure_debut": "8", "heure_fin": "20",
        "top_mails": "25", "jours_agenda": "14",
        "conversation_secondes": "15",   # relecture des chats chauds
        "conversation_minutes": "15",    # un chat reste chaud 15 min après son dernier message
        "chats_notes": "48:notes",       # chats collectés à part (hors /me/chats) : chat de notes du titulaire, séparés par ,
        "notes_hors_creneau": "1",       # 1 : hors créneau (nuit, week-end), ne lire QUE le chat de notes ; 0 : rien
        # réactions relues dans la passe Teams (chaque minute) : chats ayant un message d'autrui à traiter reçu
        # depuis `reactions_jours`, `reactions_par_passe` appels au plus, chacun relu au plus toutes les N minutes
        "reactions_par_passe": "2", "reactions_intervalle_min": "10", "reactions_jours": "14",
    },
    "recherche": {                       # lot N15 : recherche sémantique locale (processus enfant éphémère, aucun service)
        "actif": "1",
        "venv": "~/.local/share/assistant/venv",
        "modeles": "~/.local/share/assistant/modeles",
        "modele": "multilingual-e5-small",
        "threads": "2", "nice": "15",   # inférence : 2 threads, nice 15
        "lot": "8", "pause_ms": "100",  # textes par appel du moteur ; pause entre deux lots
        "budget_passe_s": "20",          # plafond d'indexation par passe de collecte
        "timeout_s": "120",
    },
    "preflight": {
        "echanges_n": "4",               # lot N17 : échanges récents rendus par destinataire (3 à 4)
        "qualification_a_chaud": "0",    # 1 : bloque `preflight ouvrir` (exit 3) si interlocuteur/sujet non qualifié (sauf --qualifier-plus-tard)
    },
    "apprentissage": {                   # signaux proactifs portés par preflight ouvrir & accueil
        "intervalle_jours": "3",         # délai entre deux entretiens (~2x/semaine quand l'agent est actif)
        "fenetre_jours": "30",           # fenêtre glissante d'activité
        "plafond": "5",                  # signaux max présentés par lot
        "cooldown_jours": "14",          # cooldown d'un signal non résolu après une passe d'apprentissage
    },
    "mail": {                            # lot N19 : écriture de mails
        "jamais_ecrire": "",             # liste noire de sécurité : adresses ou domaines (virgule) ; refus dur. Vide par défaut.
        "extensions_interdites": "exe,bat,cmd,com,scr,msi,ps1,vbs,jar,dll,lnk,apk",   # pièces jointes refusées
    },
    "gmail": {                           # connecteur Google (Gmail + Google Calendar multi-agendas)
        "agendas": "*",                  # * = tous les agendas non masqués ; ou noms/IDs séparés par des virgules
    },
}


def defauts(systeme=None, env=None, home=None):
    """Les défauts pour un système (simulable) : copie de `_DEFAUTS_COMMUNS` + ce qui dépend du système."""
    d = {section: dict(valeurs) for section, valeurs in _DEFAUTS_COMMUNS.items()}
    d["base"] = {"chemin": plateforme.base_ini_defaut(systeme, env, home)}
    if plateforme.systeme(systeme) == plateforme.WINDOWS:
        d["recherche"]["actif"] = "0"    # recherche sémantique (venv, processus enfant) : Linux et macOS seulement
    return d


DEFAUTS = defauts()


def charger(chemin=None):
    c = configparser.ConfigParser()
    c.read_dict(DEFAUTS)
    cible = chemin or os.environ.get("ASSISTANT_CONF") or CHEMIN
    fichier = configparser.ConfigParser()
    fichier.read(cible)
    c.read(cible)
    if fichier.has_option("general", "lang") and not fichier.has_option("general", "langue"):
        c.set("general", "langue", fichier.get("general", "lang"))
    if compat is not None:
        compat.reprendre_anciennes_cles(c)
    try:
        langue_env = i18n._langue_env()
        i18n.configurer(langue_env or c.get("general", "langue"))
    except ValueError as e:
        from .erreurs import ErreurUsage
        raise ErreurUsage(i18n.t("erreur.config.langue", detail=e))
    try:
        temps.configurer(c.get("general", "fuseau"))
    except ValueError as e:
        from .erreurs import ErreurUsage
        raise ErreurUsage(i18n.t("erreur.config.fuseau", detail=e))
    try:
        regles.configurer_marque_defaut(c.get("general", "marque_defaut"))
    except ValueError as e:
        from .erreurs import ErreurUsage
        raise ErreurUsage(str(e))
    from .noyau import espaces as esp_pur
    try:
        _, cpts = esp_pur.lire_config(c)
    except ValueError as e:
        from .erreurs import ErreurUsage
        raise ErreurUsage(str(e))
    premier = cpts[0]["provider"] if cpts else c.get("connecteur", "module")
    registre.configurer(premier)
    return c


def exiger(conf, section, cle):
    """Valeur d'un réglage requis ; ErreurUsage s'il est vide (aucun défaut propre à un titulaire)."""
    valeur = (conf.get(section, cle, fallback="") or "").strip()
    if not valeur:
        from .erreurs import ErreurUsage
        raise ErreurUsage(i18n.t("erreur.config.reglage_absent", section=section, cle=cle, chemin=CHEMIN))
    return valeur
