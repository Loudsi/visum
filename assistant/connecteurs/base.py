"""Contrat d'un connecteur (CONTRATS.md, section « Connecteurs »).

Un connecteur est un MODULE (pas de classe obligatoire, pas d'état global autre que le jeton disque et
quelques caches de processus) qui expose les fonctions ci-dessous ; il se branche par `registre.py`, seul chemin
par lequel le cœur l'atteint. Les identifiants sont NEUTRES (`ref_message`, `compte_id`…) : chaque connecteur traduit les siens. Tout est normalisé : heures en UTC ISO
(`2026-10-16T09:59:04Z`), textes en clair, `de_titulaire` décidé par l'identité du compte.

Formats rendus (dicts JSON-sérialisables) :

    Canal     {"ref", "type", "titre", "membres":[{"nom","mail","compte_id"}]}
              type : conversation_mail | chat_1a1 | chat_groupe | canal_equipe | notes | agenda
    Message   {"canal_ref", "ref_message", "ref_conversation", "internet_message_id",
               "auteur_nom", "auteur_mail", "auteur_compte_id", "de_titulaire", "recu_le", "objet",
               "corps_texte", "a_pieces", "pieces":[{"id","nom","type","taille"}], "repond_a_ref",
               "destinataires":[{"nom","mail","role":"to|cc"}]  (mails seulement ; absent pour un chat),
               +: "images":[{"id","nom","type","taille"}]  (images collées, sans contenu téléchargé ;
               chacune laisse un repère « [image N] » dans corps_texte et devient une ligne piece genre image)}
    Evenement {"ref_evenement", "ical_uid", "sujet", "debut", "fin", "organisateur_nom", "organisateur_mail",
               "en_ligne", "annule", "modifie_source_le", "signature",
               "participants":[{"nom","mail","reponse","role"}]  (role : requis | facultatif | ressource),
               + lot N10 : "toute_journee", "reponse_titulaire" (none | organizer | tentativelyAccepted | accepted |
               declined | notResponded), "est_organisateur", "montre_comme" (showAs), "type_evenement",
               "participants_requis", "participants_facultatifs", "signature_agenda"}

Attributs et aides : `NOM` (valeur de `canal.systeme`), `LIBELLE` (système distant dans les messages), puis, selon
ce que le connecteur sait faire (absent = la commande qui en a besoin le dit, `registre.capacite`) :
    connexion(etat=False) -> dict                                  commande `connexion`
    valider_reaction(texte) -> str                                 ValueError si la réaction n'est pas valable
    voie_piece(canal_type) -> "chat" | autre                       comment lire une pièce de ce type de discussion
    id_perime(erreur) -> bool, MESSAGE_ID_PERIME                   identifiant de message qui ne désigne plus rien
    mail_retrouve(bruts) -> {"id", ...}                            le résultat de `retrouver_mail` à retenir
    requete_agenda(...), requetes_mail(...)                        ce que `--simuler` montre sans le faire
    domaine_interne() -> str | None: domaine « interne » (défaut : celui du compte ;
                                                                   None pour une boîte grand public)
    chercher_mails(requete, top) -> [Message]                      recherche à la source (`mail chercher`)
    BROUILLONS = True, `envoyer=False` des écritures de mail       brouillon relu sans envoi (`mail … --brouillon`)
    refus_envoi() -> str | None                                    pourquoi l'envoi est fermé (mode brouillon)

Fonctions du contrat (voir `m365/connecteur.py` pour la documentation détaillée) :

    droits() -> {"valide","expire_le","scopes","erreur"}        lit le jeton sans jamais le rendre
    collecter(curseurs, options) -> {"canaux","messages","evenements","curseurs","avertissements",
                                      "premiere_passe", ...}
    lire_chat(chat_ref, apres_iso=None, top=20) -> [Message]
    lire_mail(ref_message) -> Message
    membres_chat(chat_ref) -> [{"nom","mail","compte_id"}]
    lister_pieces(ref_message) -> [{"id","nom","type","taille"}]
    telecharger_piece(ref_message, piece_id, dossier) -> chemin
    telecharger_piece_detail(ref_message, piece_id, dossier) -> (chemin, mail_joint | None)
    retrouver_mail(internet_message_id) -> [dicts Graph bruts]                                        (lecture seule)
    envoyer_chat(chat_ref, contenu, html=True, *, autorisation) -> {"ref_message","http"}     ÉCRITURE
    envoyer_mail_titulaire(sujet, texte, *, autorisation) -> {"http"}                                    ÉCRITURE
    (hors contrat minimal, lots N3 et N10 : reagir(…), repondre_evenement(event_id, reponse, commentaire=None,
     envoyer_reponse=True, *, autorisation), creer_evenement(sujet, debut_utc, fin_utc, *, corps, lieu, montre_comme,
     autorisation) -> {"ref_evenement","http"}, modifier_evenement(event_id, champs, *, autorisation),
     supprimer_evenement(event_id, *, autorisation), creer_reunion(sujet, debut_utc, fin_utc, invites, *, corps, lieu,
     montre_comme, teams, autorisation) -> {"ref_evenement","http","lien_teams","evenement"} : toutes ÉCRITURE,
     gardées, jamais rejouées)

Règles communes :
- une erreur d'un système externe lève `ErreurConnecteur` (sous-classe d'`ErreurExterne`, code de sortie 4),
  jamais avec un jeton dans le message ;
- une lecture partielle (un chat en 403, une section en échec) ne lève pas : elle remonte en `avertissements`
  de `collecter` ;
- les écritures ne sont appelées que par `services`, après `regles.controler_envoi` ; un test pur ne les appelle jamais.
"""
from typing import Protocol, runtime_checkable

from ..erreurs import ErreurExterne
from ..noyau.texte import MONTRE_COMME  # noqa: F401 (vocabulaire du contrat)

TYPES_CANAL = ("conversation_mail", "chat_1a1", "chat_groupe", "canal_equipe", "notes", "agenda")
CORPS_MAX = 20000  # caractères gardés d'un corps de message

FONCTIONS_CONTRAT = ("droits", "collecter", "lire_chat", "lire_mail", "membres_chat",
                     "lister_pieces", "telecharger_piece", "envoyer_chat", "envoyer_mail_titulaire")
FONCTIONS_ECRITURE = ("envoyer_chat", "envoyer_mail_titulaire", "transferer_mail", "repondre_mail", "creer_mail", "reagir", "repondre_evenement", "creer_evenement", "creer_reunion",
                      "modifier_evenement", "supprimer_evenement")


class ErreurConnecteur(ErreurExterne):
    """Un système externe a répondu par une erreur (ou n'a pas répondu). `statut` : code HTTP éventuel."""

    def __init__(self, message, statut=None, code=None):
        super().__init__(message)
        self.statut, self.code = statut, code


class ErreurEnvoiIncertain(ErreurConnecteur):
    """Une écriture a pu être traitée par le système distant sans que l'on en ait la preuve (délai dépassé, coupure après
    l'envoi, 5xx) : l'état est INCERTAIN, ne jamais rejouer sans vérifier à la source."""


class ErreurMembresEcart(ErreurConnecteur):
    """Discussion créée (ou rendue par le système) dont les membres relus ne sont pas exactement ceux annoncés : AUCUN
    message n'est posté (échec certain). `chat_id` : la discussion relue."""

    def __init__(self, message, chat_id, ecarts):
        super().__init__(message)
        self.chat_id, self.ecarts = chat_id, list(ecarts)


class ErreurAutorisation(ErreurConnecteur):
    """Écriture tentée sans autorisation de pre-flight valide (défense en profondeur)."""


class ErreurBrouillon(ErreurConnecteur):
    """Mail (lot N19) : échec CERTAIN avant l'envoi (rien n'est parti). `brouillon_id` : le brouillon Graph s'il a été créé ;
    `brouillon_supprime` : vrai si sa suppression a réussi. Jamais de `statut` 5xx (sinon l'échec passerait pour incertain)."""
    code = "brouillon"

    def __init__(self, message, brouillon_id=None, brouillon_supprime=None):
        super().__init__(message, code=type(self).code)
        self.brouillon_id, self.brouillon_supprime = brouillon_id, brouillon_supprime


class ErreurDestinatairesEcart(ErreurBrouillon):
    """Le brouillon relu avant l'envoi n'a pas les destinataires déclarés au pre-flight : AUCUN envoi."""
    code = "destinataires_ecart"

    def __init__(self, message, attendus, reels, ecarts, **kw):
        super().__init__(message, **kw)
        self.attendus, self.reels, self.ecarts = attendus, reels, ecarts


class ErreurPiecesEcart(ErreurBrouillon):
    """Le brouillon relu avant l'envoi n'a pas exactement les pièces annoncées : AUCUN envoi."""
    code = "pieces_ecart"

    def __init__(self, message, ecarts, **kw):
        super().__init__(message, **kw)
        self.ecarts = ecarts


_SCEAU = object()


class Autorisation:
    """Autorisation d'écriture : objet opaque, créé par `services_preflight.autorisation_envoi` à partir d'un pre-flight
    CONFIRMÉ et valide. Les fonctions d'écriture des connecteurs l'exigent. Défense en profondeur seulement : un script
    qui importerait ce module pourrait en fabriquer une ; la parade est la règle de rôle et l'audit (README)."""
    __slots__ = ("_sceau", "preflight_id", "action", "canal_ref")

    def __init__(self, sceau, preflight_id, action, canal_ref):
        if sceau is not _SCEAU:
            raise ErreurAutorisation("autorisation d'écriture : création refusée hors pre-flight")
        self._sceau, self.preflight_id, self.action, self.canal_ref = sceau, preflight_id, action, canal_ref

    def __repr__(self):
        return "<Autorisation pre-flight %s %s>" % (self.preflight_id, self.action)


def creer_autorisation(preflight_id, action, canal_ref):
    """Réservé à `services_preflight.autorisation_envoi`, qui vérifie l'état du pre-flight."""
    return Autorisation(_SCEAU, preflight_id, action, canal_ref)


def exiger_autorisation(autorisation, action, canal_ref=None):
    """Lève `ErreurAutorisation` sauf si `autorisation` est une vraie autorisation de cette action (et de ce canal)."""
    if not isinstance(autorisation, Autorisation) or autorisation._sceau is not _SCEAU:
        raise ErreurAutorisation("écriture refusée : pas d'autorisation de pre-flight (`assistant preflight ouvrir`, "
                                 "puis `assistant envoyer --preflight`)")
    if autorisation.action != action:
        raise ErreurAutorisation("écriture refusée : l'autorisation est d'action %s, pas %s" % (autorisation.action, action))
    if canal_ref is not None and autorisation.canal_ref != canal_ref:
        raise ErreurAutorisation("écriture refusée : l'autorisation vaut pour un autre canal")


def canal_agenda_ref(event_id=None):
    """Référence que porte l'autorisation d'une écriture d'agenda : l'événement visé (id Graph) ou « creation »."""
    return "agenda:%s" % (event_id or "creation")


@runtime_checkable
class Connecteur(Protocol):
    """Forme d'un connecteur (documentaire : les modules sont vérifiés par `manque_au_contrat`)."""

    def droits(self): ...
    def collecter(self, curseurs, options): ...
    def lire_chat(self, chat_ref, apres_iso=None, top=20): ...
    def lire_mail(self, ref_message): ...
    def membres_chat(self, chat_ref): ...
    def lister_pieces(self, ref_message): ...
    def telecharger_piece(self, ref_message, piece_id, dossier): ...
    def telecharger_piece_detail(self, ref_message, piece_id, dossier): ...
    def retrouver_mail(self, internet_message_id): ...
    def envoyer_chat(self, chat_ref, contenu, html=True, *, autorisation=None): ...
    def envoyer_mail_titulaire(self, sujet, texte, *, autorisation=None): ...


def manque_au_contrat(module):
    """Noms des fonctions du contrat absentes (ou non appelables) d'un module connecteur ; [] = conforme."""
    return [n for n in FONCTIONS_CONTRAT if not callable(getattr(module, n, None))]
