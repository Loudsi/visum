"""Connecteur Google / Gmail : les fonctions du contrat (`connecteurs/base.py`) sur l'API Gmail REST.

Lecture : collecte des mails (hors brouillons, spam, corbeille), lecture d'un mail ou d'un fil, recherche, pièces.
Écriture : TOUJOURS un brouillon d'abord (`drafts.create`), relu (`format=raw`) et comparé à la déclaration du
pre-flight ; l'envoi (`drafts.send`) n'a lieu que si `app.env` dit `ENVOI=direct`. Aucune écriture n'est rejouée.

Gmail n'a ni chat, ni réaction, et l'agenda Google n'est pas couvert : ces fonctions refusent clairement.
Curseurs : {"v": 1, "mails_vus": [id, …]} (récents d'abord).
"""
import base64
import html
import os

from datetime import datetime, timedelta, timezone

from . import agenda as gagenda, analyse, api, auth
from .. import base
from ..base import ErreurConnecteur, ErreurEnvoiIncertain
from ...noyau import mail as mailpur
from .auth import droits  # noqa: F401  (contrat)

NOM = "gmail"
LIBELLE = "Gmail"
BROUILLONS = True          # sait créer un brouillon sans l'envoyer (`mail … --brouillon`)
MESSAGE_ID_PERIME = "mail introuvable sous cet id Gmail (supprimé ?)"
MODE_BROUILLON = ("mode brouillon (défaut) : rien ne part de l'application ; ajouter --brouillon (le titulaire envoie depuis "
                  "Gmail), ou écrire ENVOI=direct dans app.env sur son ordre")
VUS_MAX = 500
PAGES_COLLECTE_MAX = 4
MIME_MAX = 5 * 1024 * 1024      # octets : au-delà il faudrait l'envoi « upload » de Gmail, non fait
PIECE_LECTURE_MAX = 100 * 1024 * 1024
LIMITES = "limite : pas de chat avec le connecteur Gmail"
LIMITES_SANS_AGENDA = ("limite : scope Google Calendar absent du jeton (mails seuls collectés ; "
                       "relancer `visum connexion` pour synchroniser les agendas Google)")

reinitialiser_statistiques = api.reinitialiser_statistiques
statistiques = api.statistiques

_cache = {"moi": None}


def moi():
    if _cache["moi"] is None:
        adresse = (api.obtenir("/profile").get("emailAddress") or "").strip().lower()
        if not adresse:
            raise ErreurConnecteur("adresse du compte introuvable (profil Gmail)")
        _cache["moi"] = {"mail": adresse, "adresses": [adresse], "compte_id": None, "nom": None}
    return _cache["moi"]


def domaine_interne():
    return analyse.domaine_interne(moi()["mail"])


def connexion(etat=False, **injections):
    from . import connexion as flux
    return flux.cmd_connexion(etat, **injections)


def voie_piece(canal_type):
    return "mail"


def id_perime(erreur):
    return getattr(erreur, "statut", None) == 404


def mail_retrouve(bruts):
    if len(bruts) != 1:
        raise ValueError("%d mails portent cet internet message id : aucun n'est choisi" % len(bruts))
    return bruts[0]


def refus_envoi():
    """Pourquoi un envoi est refusé (mode brouillon), ou None."""
    return None if auth.envoi_direct() else MODE_BROUILLON


# ---------------------------------------------------------------- lecture

def _brut(ref_message, format_="full"):
    return api.obtenir("/messages/%s" % api.quoter(ref_message), format=format_)


def _lire_partie(ref_message):
    return lambda piece_id: api.obtenir("/messages/%s/attachments/%s" % (api.quoter(ref_message),
                                                                        api.quoter(piece_id))).get("data")


def _analyser(raw):
    return analyse.analyser_message(raw, moi()["adresses"], _lire_partie(raw.get("id")))


def lire_mail(ref_message):
    return _analyser(_brut(ref_message))


def lire_conversation(ref_conversation, apres_iso=None, top=30):
    """Messages d'un fil, du plus ancien au plus récent, reçus strictement après `apres_iso`."""
    fil = api.obtenir("/threads/%s" % api.quoter(ref_conversation), format="full")
    msgs = [_analyser(m) for m in fil.get("messages") or []
            if not set(m.get("labelIds") or []) & set(analyse.LIBELLES_ECARTES)]
    if apres_iso:
        msgs = [m for m in msgs if m["recu_le"] > apres_iso]
    return sorted(msgs, key=lambda m: m["recu_le"])[-top:]


def chercher_mails(requete, top=20):
    """LECTURE : recherche à la source, syntaxe de la barre de recherche Gmail. Messages du plus récent au plus ancien."""
    r = api.obtenir("/messages", q=requete, maxResults=min(max(int(top), 1), 100))
    return [lire_mail(x["id"]) for x in r.get("messages") or []]


def retrouver_mail(internet_message_id):
    valeur = str(internet_message_id or "").strip().strip("<>")
    if not valeur or any(c.isspace() for c in valeur):
        raise ErreurConnecteur("internet message id inutilisable pour une recherche")
    r = api.obtenir("/messages", q="rfc822msgid:%s" % valeur, maxResults=5)
    return [{"id": x["id"]} for x in r.get("messages") or []]


def collecter(curseurs, options=None):
    """Une passe : les mails non vus, en remontant les pages jusqu'au premier déjà vu. `seulement_teams` et
    `seulement_notes` n'ont rien à lire ici."""
    curseurs = dict(curseurs or {})
    options = options or {}
    sortie = {"canaux": [], "messages": [], "evenements": [], "reactions": [], "avertissements": [],
              "curseurs": dict(curseurs, v=1), "sections_initiales": [], "sections_en_echec": [],
              "premiere_passe": False}
    if options.get("seulement_teams") or options.get("seulement_notes"):
        return sortie
    top = min(max(int(options.get("top_mails", 25)), 1), 100)
    initiale = "mails_vus" not in curseurs
    vus = list(curseurs.get("mails_vus") or [])
    connus = set(vus)
    nouveaux, page = [], None
    for n in range(PAGES_COLLECTE_MAX):
        params = {"maxResults": top, "q": "-in:drafts"}
        if page:
            params["pageToken"] = page
        r = api.obtenir("/messages", **params)
        ids = [x["id"] for x in r.get("messages") or []]
        nouveaux += [i for i in ids if i not in connus]
        page = r.get("nextPageToken")
        if initiale or not page or connus & set(ids):
            break
    else:
        sortie["avertissements"].append("mails : plus de %d nouveaux messages, les plus anciens ne sont pas collectés"
                                        % len(nouveaux))
    lus, canaux = [], {}
    for i in nouveaux:
        try:
            raw = _brut(i)
            if set(raw.get("labelIds") or []) & set(analyse.LIBELLES_ECARTES):
                continue        # pas « vu » : un brouillon envoyé, ou un spam repêché, doit pouvoir revenir
            msg = _analyser(raw)
        except auth.ErreurAuth:
            raise
        except ErreurConnecteur as e:
            if e.statut != 404:      # supprimé entre-temps : rien à relire ; sinon relu à la passe suivante
                sortie["avertissements"].append("mail %s illisible (%s), relu à la prochaine passe" % (i[:12], e))
            continue
        lus.append(i)
        sortie["messages"].append(msg)
        canaux.setdefault(msg["canal_ref"], analyse.canal_de(msg))
    sortie["messages"].sort(key=lambda m: m["recu_le"])
    sortie["canaux"] = list(canaux.values())
    sortie["curseurs"]["mails_vus"] = (lus + vus)[:VUS_MAX]
    # ---- Google Calendar (tous les agendas filtrés si le scope `calendar` est présent)
    limites = list(curseurs.get("limites_signalees") or [])
    if auth.a_scope_agenda():
        jours = int(options.get("jours_agenda", 14))
        maintenant = datetime.now(timezone.utc)
        debut_iso = (maintenant - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        fin_iso = (maintenant + timedelta(days=jours)).strftime("%Y-%m-%dT%H:%M:%SZ")
        filtre_ag = options.get("agendas_gmail", "*")
        try:
            evs, tronque, av_ag = gagenda.collecter_agendas(
                debut_iso, fin_iso, filtre=filtre_ag, adresses_titulaire=moi()["adresses"]
            )
            sortie["evenements"] = evs
            sortie["avertissements"].extend(av_ag)
            if tronque:
                sortie["avertissements"].append("agenda : liste tronquée (%d événements)" % len(evs))
            if "agenda_vu" not in curseurs:
                sortie["sections_initiales"].append("agenda")
            sortie["curseurs"]["agenda_vu"] = maintenant.strftime("%Y-%m-%dT%H:%M:%SZ")
        except auth.ErreurAuth:
            raise
        except ErreurConnecteur as e:
            sortie["sections_en_echec"].append("agenda")
            sortie["avertissements"].append("agenda Google : %s" % e)
    else:
        if "gmail_sans_agenda" not in limites:
            sortie["avertissements"].append(LIMITES_SANS_AGENDA)
            limites.append("gmail_sans_agenda")
    sortie["curseurs"]["limites_signalees"] = limites
    if initiale:
        sortie["sections_initiales"].append("mails")
        sortie["premiere_passe"] = True
    return sortie


# ---------------------------------------------------------------- pièces

def lister_pieces(ref_message):
    """Pièces d'un mail (hors images affichées dans le corps) ; `id` = partId, stable (l'attachmentId de Gmail ne l'est
    pas)."""
    return analyse.corps_et_pieces(_brut(ref_message).get("payload"), _lire_partie(ref_message))[1]


def _octets_partie(ref_message, partie):
    corps = partie.get("body") or {}
    if (corps.get("size") or 0) > PIECE_LECTURE_MAX:
        raise ErreurConnecteur("pièce de %d octets : au-delà de la limite de lecture" % corps["size"])
    donnees = corps.get("data")
    if donnees is None and corps.get("attachmentId"):
        donnees = _lire_partie(ref_message)(corps["attachmentId"])
    return analyse.b64_octets(donnees)


def _ecrire_fichier_sur(dossier, nom, octets):
    os.makedirs(dossier, mode=0o700, exist_ok=True)
    nom = os.path.basename((nom or "").replace("\x00", "").replace("\\", "/")).strip().lstrip(".") or "piece"
    racine, ext = os.path.splitext(nom)
    chemin, n = os.path.join(dossier, nom), 1
    while True:
        try:
            fd = os.open(chemin, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            break
        except FileExistsError:
            n += 1
            chemin = os.path.join(dossier, "%s (%d)%s" % (racine, n, ext))
    with os.fdopen(fd, "wb") as f:
        f.write(octets)
    return chemin


def telecharger_piece_detail(ref_message, piece_id, dossier):
    raw = _brut(ref_message)
    partie = next((p for p in analyse.parties(raw.get("payload") or {}) if analyse.id_partie(p) == piece_id), None)
    if partie is None:
        raise ErreurConnecteur("pièce introuvable dans ce mail")
    nom = analyse.decoder_entete(partie.get("filename")) or "piece-%s" % piece_id
    return _ecrire_fichier_sur(dossier, nom, _octets_partie(ref_message, partie)), None


def telecharger_piece(ref_message, piece_id, dossier):
    return telecharger_piece_detail(ref_message, piece_id, dossier)[0]


# ---------------------------------------------------------------- ce que Gmail n'a pas

def _absent(quoi):
    raise ErreurConnecteur("le connecteur Gmail n'a pas %s" % quoi)


def lire_chat(chat_ref, apres_iso=None, top=20):
    _absent("de chat")


def membres_chat(chat_ref):
    _absent("de chat")


def lire_agenda(debut_iso, fin_iso, filtre="*"):
    return gagenda.lire_agenda(debut_iso, fin_iso, filtre=filtre, adresses_titulaire=moi()["adresses"])


def lire_evenement(ref, filtre="*"):
    return gagenda.lire_evenement(ref, filtre=filtre, adresses_titulaire=moi()["adresses"])


# Les écritures absentes lèvent une erreur CLASSÉE (rien n'est parti) : une AttributeError laisserait une réservation
# d'envoi « incertaine ».
def envoyer_chat(chat_ref, contenu, html=True, *, autorisation=None):
    _absent("de chat")


def envoyer_nouveau_chat(ref_pseudo, cible, contenu_html, *, autorisation=None):
    _absent("de chat")


def envoyer_nouveau_groupe(ref_pseudo, cibles, contenu_html, *, sujet=None, chat_id=None, autorisation=None):
    _absent("de chat")


def reagir(chat_ref, ref_message, reaction, retirer=False, *, autorisation=None):
    _absent("de réaction")


def repondre_evenement(event_id, reponse, commentaire=None, envoyer_reponse=True, *, autorisation=None):
    return gagenda.repondre_evenement(
        event_id, reponse, commentaire=commentaire, envoyer_reponse=envoyer_reponse,
        adresses_titulaire=moi()["adresses"], autorisation=autorisation,
    )


def creer_evenement(sujet, debut_utc, fin_utc, *, corps=None, lieu=None, montre_comme="busy", prive=False, journee=False,
                    agenda=None, autorisation=None):
    return gagenda.creer_evenement(
        sujet, debut_utc, fin_utc, corps=corps, lieu=lieu, montre_comme=montre_comme,
        prive=prive, journee=journee, agenda=agenda, autorisation=autorisation,
    )


def creer_reunion(sujet, debut_utc, fin_utc, invites, *, corps=None, lieu=None, montre_comme="busy", teams=True,
                  agenda=None, autorisation=None):
    return gagenda.creer_reunion(
        sujet, debut_utc, fin_utc, invites, corps=corps, lieu=lieu, montre_comme=montre_comme,
        teams=teams, agenda=agenda, adresses_titulaire=moi()["adresses"], autorisation=autorisation,
    )


def modifier_evenement(event_id, champs, *, autorisation=None):
    return gagenda.modifier_evenement(event_id, champs, autorisation=autorisation)


def supprimer_evenement(event_id, *, autorisation=None):
    return gagenda.supprimer_evenement(event_id, autorisation=autorisation)


requete_agenda = gagenda.requete_agenda


# ---------------------------------------------------------------- écritures (appelées par `services`, jamais ailleurs)

def _supprimer_brouillon(draft_id):
    try:
        api.appeler("DELETE", "/drafts/%s" % api.quoter(draft_id))
        return True
    except Exception:       # noqa: BLE001 : nettoyage, jamais une raison d'envoyer
        return False


def _controle_entrees(to, cc, pieces, interdits):
    attendus = {"to": [], "cc": [], "bcc": []}
    for role, liste in (("to", to), ("cc", cc)):
        for a in liste or []:
            n = mailpur.normaliser_adresse(a)
            if n is None:
                raise ErreurConnecteur("adresse illisible : %r" % (a,))
            if n not in attendus[role]:
                attendus[role].append(n)
    if not attendus["to"]:
        raise ErreurConnecteur("aucun destinataire principal")
    noirs = mailpur.liste_noire(attendus, interdits or ())
    if noirs:
        raise ErreurConnecteur("destinataire en liste noire : %s" % ", ".join(t["adresse"] for t in noirs))
    return attendus


def _brouillon(attendus, objet, html, pieces, envoyer, en_tetes=None, fil=None):
    """Crée le brouillon, le relit, compare, puis l'envoie si `envoyer`. Tout échec avant l'envoi est CERTAIN."""
    try:
        octets = analyse.construire_mime(attendus["to"], attendus["cc"], objet, html, pieces, en_tetes)
    except (ValueError, TypeError) as e:
        raise ErreurConnecteur("message non constructible : %s" % e)
    if len(octets) > MIME_MAX:
        raise ErreurConnecteur("message de %d octets : au-delà de %d, à joindre à la main dans Gmail"
                               % (len(octets), MIME_MAX))
    message = {"raw": base64.urlsafe_b64encode(octets).decode()}
    if fil:
        message["threadId"] = fil
    try:
        _, r = api.appeler("POST", "/drafts", corps={"message": message})
    except ErreurConnecteur as e:       # incertain compris : au pire un brouillon reste, rien n'est parti
        raise base.ErreurBrouillon("brouillon non créé ou d'issue inconnue, rien n'est parti (%s) ; vérifier les "
                                   "Brouillons de Gmail" % str(e)[:200]) from e
    did = r.get("id")
    if not did:
        raise base.ErreurBrouillon("Gmail n'a pas rendu d'identifiant de brouillon")
    try:
        relu = api.obtenir("/drafts/%s" % api.quoter(did), format="raw")
        vu = analyse.lire_mime(analyse.b64_octets(relu["message"]["raw"]))
    except Exception as e:      # noqa: BLE001 : relecture impossible = aucun envoi
        sup = _supprimer_brouillon(did)
        raise base.ErreurBrouillon("brouillon non relu (%s) : AUCUN envoi" % type(e).__name__, brouillon_id=did,
                                   brouillon_supprime=sup) from e
    reels = {k: vu[k] for k in ("to", "cc", "bcc")}
    cmp_ = mailpur.comparer_destinataires(attendus, reels)
    if not cmp_["ok"]:
        sup = _supprimer_brouillon(did)
        raise base.ErreurDestinatairesEcart(
            "destinataires du brouillon différents de la déclaration : AUCUN envoi (%s)"
            % mailpur.libelle_ecart(attendus, reels), attendus, reels, cmp_["ecarts"], brouillon_id=did,
            brouillon_supprime=sup)
    cmp_p = mailpur.comparer_pieces([{"nom": p["nom"], "taille": len(p["contenu"])} for p in pieces], vu["pieces"])
    if not cmp_p["ok"]:
        sup = _supprimer_brouillon(did)
        raise base.ErreurPiecesEcart("pièces du brouillon différentes de celles annoncées : AUCUN envoi (%s)"
                                     % " ; ".join(cmp_p["ecarts"]), cmp_p["ecarts"], brouillon_id=did,
                                     brouillon_supprime=sup)
    if " ".join(vu["sujet"].split()) != " ".join((objet or "").split()):
        sup = _supprimer_brouillon(did)
        raise base.ErreurBrouillon("objet du brouillon différent de celui confirmé : AUCUN envoi", brouillon_id=did,
                                   brouillon_supprime=sup)
    verification = {"destinataires": reels, "pieces": vu["pieces"], "sujet": vu["sujet"]}
    if not envoyer:
        return {"http": 200, "ref_message": None, "brouillon_id": did, "verification": verification}
    try:
        statut, envoye = api.appeler("POST", "/drafts/send", corps={"id": did})
    except ErreurEnvoiIncertain:
        raise                   # le brouillon reste : il a pu partir
    except ErreurConnecteur as e:
        sup = _supprimer_brouillon(did)
        raise base.ErreurBrouillon("envoi refusé, rien n'est parti (%s)" % str(e)[:200], brouillon_id=did,
                                   brouillon_supprime=sup) from e
    return {"http": statut, "ref_message": envoye.get("id"), "brouillon_id": did, "verification": verification}


def _ecriture(operation, autorisation, envoyer):
    """Autorisation de pre-flight, puis mode brouillon : rien ne part si `ENVOI` n'est pas `direct`."""
    base.exiger_autorisation(autorisation, "mail", None if operation is None else "mail:%s" % operation)
    if envoyer and refus_envoi():
        raise ErreurConnecteur(refus_envoi())


def creer_mail(to, cc, objet, corps_html, *, autorisation=None, pieces=(), interdits=(), envoyer=True):
    _ecriture("creer", autorisation, envoyer)
    return _brouillon(_controle_entrees(to, cc, pieces, interdits), objet, corps_html, list(pieces), envoyer)


def _origine(ref_message):
    try:
        return _brut(ref_message)
    except ErreurConnecteur as e:
        raise base.ErreurBrouillon("mail d'origine non lu, rien n'est parti (%s)" % str(e)[:200]) from e


def repondre_mail(ref_message, to_supplementaires, cc, commentaire_html, objet=None, *, autorisation=None, pieces=(),
                  interdits=(), envoyer=True):
    """Réponse à `to` + `cc` EXACTEMENT (jamais « répondre à tous »), rattachée au fil si le sujet est le même."""
    _ecriture("repondre", autorisation, envoyer)
    attendus = _controle_entrees(to_supplementaires, cc, pieces, interdits)
    raw = _origine(ref_message)
    h = analyse.entetes(raw.get("payload") or {})
    objet_origine = analyse.decoder_entete(h.get("subject"))
    objet = objet or mailpur.objet_final("repondre", None, objet_origine)
    suite = {}
    mid = " ".join(h.get("message-id", "").split())
    if mid:
        suite = {"In-Reply-To": mid, "References": " ".join((h.get("references", "") + " " + mid).split())}
    fil = raw.get("threadId") if analyse.meme_fil(objet, objet_origine) else None
    return _brouillon(attendus, objet, commentaire_html, list(pieces), envoyer, suite, fil)


def transferer_mail(ref_message, to, cc, commentaire_html, objet=None, *, autorisation=None, pieces=(),
                    pieces_origine=(), interdits=(), envoyer=True):
    """Transfert : notre texte, puis l'original cité en texte, et ses pièces reprises (celles annoncées au pre-flight)."""
    _ecriture("transferer", autorisation, envoyer)
    attendus = _controle_entrees(to, cc, pieces, interdits)
    raw = _origine(ref_message)
    try:
        texte, decrites, _ = analyse.corps_et_pieces(raw.get("payload"), _lire_partie(ref_message))
        par_id = {analyse.id_partie(p): p for p in analyse.parties(raw.get("payload") or {})}
        reprises = [{"nom": d["nom"], "mime": d["type"], "contenu": _octets_partie(ref_message, par_id[d["id"]])}
                    for d in decrites]
    except ErreurConnecteur as e:
        raise base.ErreurBrouillon("pièces d'origine non lues, rien n'est parti (%s)" % str(e)[:200]) from e
    ecarts = mailpur.comparer_pieces(list(pieces_origine), [{"nom": p["nom"], "taille": len(p["contenu"])}
                                                           for p in reprises])
    if not ecarts["ok"]:
        raise base.ErreurPiecesEcart("pièces d'origine différentes de celles annoncées : AUCUN envoi", ecarts["ecarts"])
    objet = objet or mailpur.objet_final("transferer", None,
                                         analyse.decoder_entete(analyse.entetes(raw.get("payload") or {}).get("subject")))
    html = commentaire_html + analyse.citation_transfert(raw, texte)
    return _brouillon(attendus, objet, html, list(pieces) + reprises, envoyer)


def envoyer_mail_titulaire(sujet, texte, *, autorisation=None):
    """ÉCRITURE : un mail en texte au titulaire SEUL."""
    _ecriture(None, autorisation, True)
    corps = html.escape(texte or "").replace("\n", "<br>")
    r = _brouillon({"to": [moi()["mail"]], "cc": [], "bcc": []}, sujet, corps, [], True)
    return {"http": r["http"], "ref_message": r["ref_message"]}


def requetes_mail(operation, calc, objet, html, pieces):
    """Les appels que `--simuler` MONTRE sans les faire."""
    appels = [] if operation == "creer" else [{"methode": "GET", "chemin": "/messages/{id}", "role": "mail d'origine"}]
    appels += [{"methode": "POST", "chemin": "/drafts",
                "corps": {"to": calc["to"], "cc": calc["cc"], "bcc": [], "objet": objet, "html": html,
                          "pieces": ["%s (%d octets)" % (p["nom"], p["taille"]) for p in pieces]}},
               {"methode": "GET", "chemin": "/drafts/{brouillon}?format=raw", "role": "relecture AVANT l'envoi"},
               {"methode": "POST", "chemin": "/drafts/send",
                "role": "envoi : seulement sans --brouillon, ENVOI=direct et comparaison exacte"}]
    return appels
