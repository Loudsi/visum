"""Pre-flight d'écriture (lot N6) : règles PURES (ni base, ni réseau, ni horloge).

Toute action vers l'extérieur (hors lecture) est d'abord déclarée (canal, destinataires, sujet, engagement) ;
le code rend le contexte et les alertes ; l'agent confirme le texte exact ; l'envoi ne passe qu'avec la référence
du pre-flight confirmé, liée au texte (sha256), au canal, aux destinataires et à l'action, valable peu de temps,
une seule fois. Ce module décide ; `services_preflight.py` lit et écrit la base.
"""
import hashlib
import re
from datetime import timedelta

from .. import i18n
from . import echanges as ech, temps

DUREE_MINUTES = 20
ACTIONS = ("message", "mail", "agenda", "reaction")
ENGAGEMENTS = ("oui", "non")
RAPPEL_ENGAGEMENT = ("Jamais d'engagement en votre nom (staffing, chiffres, coûts, participation à une réunion, prise en "
                     "charge d'un sujet) sans mandat fort et explicite du titulaire. Répondre, préciser, aider reste libre. "
                     "Si le texte engage le titulaire : --engagement oui n'est accepté que sous un mandat qui le porte.")

# indices (jamais une preuve) qu'un message appelle le titulaire lui-même : le tri reste un jugement
_INDICES_TITULAIRE = (
    (re.compile(r"(?i)il faut qu.on parle|faut qu.on se parle|on peut s.appeler|peux[- ]tu m.appeler|appelle[- ]moi"),
     "le message demande un échange direct avec le titulaire"),
    (re.compile(r"(?i)\bconfidentiel|\bentre nous\b|\bà ne pas diffuser"), "le message se dit confidentiel"),
    (re.compile(r"(?i)\bdémission|\bdemission|\blicenci|\bplainte\b|\bavocat\b"), "sujet sensible (RH ou juridique)"),
)


def normaliser_texte(texte):
    """Texte tel qu'il est lié : sauts de ligne Unix, espaces de tête et de queue retirés."""
    return (texte or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def hash_texte(texte):
    return hashlib.sha256(normaliser_texte(texte).encode("utf-8")).hexdigest()


# ---: membres d'un chat de groupe SANS garde, liés à la confirmation ---

def membres_normalises(adresses):
    """Liste triée, casse repliée, doublons et blancs fondus. Un membre sans adresse s'écrit « nom (sans adresse) »
    (forme de `services_envoi.membres_vus_depuis_connecteur`) : il compte, distinct de toute adresse."""
    return sorted({str(m).strip().casefold() for m in (adresses or []) if m is not None and str(m).strip()})


def empreinte_membres(adresses):
    """Empreinte sha256 de la composition d'un chat : la liste normalisée, jointe par sauts de ligne.
    Liste vide ou illisible -> None (aucune composition confirmée)."""
    vus = membres_normalises(adresses)
    if not vus:
        return None
    return hashlib.sha256("\n".join(vus).encode("utf-8")).hexdigest()


def membres_confirmes(preflight):
    """(membres, empreinte) confirmés au pre-flight pour un groupe sans garde, lus du contexte ;
    (None, None) si le pre-flight n'a rien confirmé (absent, membres non relus, ouvert)."""
    contexte = (preflight or {}).get("contexte") or {}
    membres = membres_normalises(contexte.get("membres_chat"))
    if not membres:
        return None, None
    return membres, empreinte_membres(membres)


def texte_de_reaction(reaction, retirer=False):
    """Ce que lie un pre-flight de réaction : la réaction (déjà validée) et le sens (pose ou retrait)."""
    return ("-" if retirer else "+") + (reaction or "")


def calculer_expiration(maintenant, minutes=DUREE_MINUTES):
    return temps.vers_utc_iso(temps.analyser(maintenant) + timedelta(minutes=minutes))


def etat_effectif(preflight, maintenant):
    """État réel à `maintenant` : un pre-flight ouvert ou confirmé dont l'échéance est passée est « expire »."""
    if preflight is None:
        return None
    if preflight["etat"] in ("ouvert", "confirme") and preflight["expire_le"] <= temps.vers_utc_iso(maintenant):
        return "expire"
    return preflight["etat"]


def valider_declaration(d):
    """Déclaration {canal, destinataires:[…], sujet, engagement, action, message, sujet_connu} -> (erreurs, avertissements).
    Un sujet libre est accepté (inconnu de la base) mais signalé « à cadrer »."""
    erreurs, avertissements = [], []
    if not str(d.get("canal") or "").strip():
        erreurs.append(i18n.t("preflight.valider_canal"))
    dest = [x for x in (d.get("destinataires") or []) if str(x).strip()]
    if not dest:
        erreurs.append(i18n.t("preflight.valider_destinataire"))
    if not str(d.get("sujet") or "").strip():
        erreurs.append(i18n.t("preflight.valider_sujet"))
    elif d.get("sujet_connu") is False:
        avertissements.append(i18n.t("preflight.valider_sujet_libre", sujet=str(d["sujet"]).strip()))
    if d.get("engagement") not in ENGAGEMENTS:
        erreurs.append(i18n.t("preflight.valider_engagement"))
    if d.get("action") not in ACTIONS:
        erreurs.append(i18n.t("preflight.valider_action", action=d.get("action"), actions="|".join(ACTIONS)))
    if d.get("action") == "reaction" and not d.get("message"):
        erreurs.append(i18n.t("preflight.valider_reaction_message"))
    return erreurs, avertissements


def controler_engagement(engagement, mandat_engagement):
    """Refus (liste) d'un engagement « oui » sans mandat qui le porte. `mandat_engagement` : le mandat porteur de la
    ligne de mode applicable a `engagement` vrai."""
    if engagement == "oui" and not mandat_engagement:
        return [{"code": "engagement_sans_mandat", "regle": i18n.t("preflight.engagement_regle"),
                 "raison": i18n.t("preflight.engagement_sans_mandat")}]
    return []


def _refus(code, raison, regle="pre-flight"):
    return {"code": code, "raison": raison, "regle": regle}


def verifier_consommation(preflight, demande, maintenant):
    """Refus (liste, vide = autorisé) à l'usage d'un pre-flight.

    preflight : ligne `preflight` (destinataires déjà décodés en liste de {personne_id, nom}) ou None.
    demande   : {action, canal_id, texte_sha256, destinataires_ids (réels, le titulaire exclu), ignorer_ids (le titulaire),
                 message_id, mandat_engagement}."""
    if not preflight:
        return [_refus("preflight_absent", i18n.t("preflight.absent"))]
    refus = []
    etat = etat_effectif(preflight, maintenant)
    if etat == "expire":
        refus.append(_refus("preflight_expire", i18n.t("preflight.expire", expire_le=preflight["expire_le"])))
    if etat in ("consomme",) or preflight.get("envoi_id") is not None:
        refus.append(_refus("preflight_deja_utilise", i18n.t("preflight.deja_utilise", envoi_id=preflight.get("envoi_id"))))
    if etat in ("ouvert", "annule"):
        etat_lbl = i18n.t("preflight.etat_annule") if etat == "annule" else i18n.t("preflight.etat_non_confirme")
        refus.append(_refus("preflight_non_confirme", i18n.t("preflight.non_confirme", etat=etat_lbl)))
    if preflight.get("action") != demande.get("action"):
        refus.append(_refus("preflight_action_differente",
                            i18n.t("preflight.action_differente", attendu=preflight.get("action"), recu=demande.get("action"))))
    if preflight.get("canal_id") != demande.get("canal_id"):
        refus.append(_refus("preflight_canal_different",
                            i18n.t("preflight.canal_different", attendu=preflight.get("canal_id"), recu=demande.get("canal_id"))))
    if preflight.get("espace_id") is not None and demande.get("espace_id") is not None \
            and preflight["espace_id"] != demande["espace_id"]:
        refus.append(_refus("preflight_espace_different",
                            "pre-flight opened for space #%s, not #%s" % (preflight["espace_id"], demande["espace_id"])))
    if preflight.get("compte_id") is not None and demande.get("compte_id") is not None \
            and preflight["compte_id"] != demande["compte_id"]:
        refus.append(_refus("preflight_compte_different",
                            "pre-flight opened for account #%s, not #%s" % (preflight["compte_id"], demande["compte_id"])))
    if preflight.get("evenement_id") != demande.get("evenement_id"):
        refus.append(_refus("preflight_evenement_different",
                            i18n.t("preflight.evenement_different", attendu=preflight.get("evenement_id"), recu=demande.get("evenement_id"))))
    if preflight.get("message_id") is not None and demande.get("message_id") not in (None, preflight["message_id"]):
        refus.append(_refus("preflight_message_different",
                            i18n.t("preflight.message_different", attendu=preflight["message_id"], recu=demande.get("message_id"))))
    ignorer = set(demande.get("ignorer_ids") or ())
    declares = {d["personne_id"] for d in preflight.get("destinataires") or [] if d.get("personne_id") is not None} - ignorer
    reels = set(demande.get("destinataires_ids") or ()) - ignorer
    if reels and reels != declares:
        refus.append(_refus("preflight_destinataires_differents",
                            i18n.t("preflight.destinataires_differents",
                                   declares=sorted(declares) or i18n.t("preflight.aucun"), reels=sorted(reels))))
    if etat in ("confirme", "consomme", "expire") and preflight.get("texte_sha256") is not None \
            and preflight["texte_sha256"] != demande.get("texte_sha256"):
        refus.append(_refus("preflight_texte_different", i18n.t("preflight.texte_different")))
    empreinte_confirmee = (preflight.get("contexte") or {}).get("empreinte_membres")
    if empreinte_confirmee is not None and demande.get("empreinte_membres") is not None \
            and empreinte_confirmee != demande["empreinte_membres"]:       # groupe sans garde
        refus.append(_refus("preflight_membres_differents", i18n.t("preflight.membres_differents"),
                            "pre-flight : membres confirmés"))
    # ceinture et bretelles : un engagement « oui » n'est jamais consommé sans mandat qui le porte
    refus += controler_engagement(preflight.get("engagement"), demande.get("mandat_engagement"))
    return refus


def assembler_alertes(mode, sujet, sujet_libre, personnes, dossiers, message, action, canal_type, destinataires_ecart,
                      auto_suspendu, garde_types=()):
    """Alertes et questions au titulaire, déterministes. -> (alertes, a_demander).

    alerte : {code, gravite: bloquant|attention|info, texte}. `bloquant` : `preflight confirmer` refuse (la base dit
    non ; seule une décision du titulaire qui la change rouvre la voie).
    mode        {envoi, marque, mandat_id…} ; sujet {slug, libelle, perimetre} ou None ; sujet_libre : texte non connu
    personnes   [{nom, est_titulaire, confiance, style_validation, faits_non_certains:[…]}]
    dossiers    [{id, titre, etat, ne_jamais_relancer}] ; message {corps_texte, objet} ou None
    destinataires_ecart  {en_trop:[noms], manquants:[noms]} entre déclarés et réels (peut être vide)."""
    alertes, a_demander = [], []

    def alerte(code, gravite, texte):
        alertes.append({"code": code, "gravite": gravite, "texte": texte})

    if mode.get("envoi") == "jamais":
        alerte("mode_jamais", "bloquant", i18n.t("preflight.alerte_mode_jamais"))
    elif mode.get("envoi") == "proposition":
        alerte("validation_requise", "attention", i18n.t("preflight.alerte_validation_requise"))
    if auto_suspendu:
        alerte("auto_suspendu", "attention", i18n.t("preflight.alerte_auto_suspendu"))
    if sujet:
        if sujet.get("perimetre") == "ne_pas_traiter":
            alerte("sujet_ne_pas_traiter", "bloquant", i18n.t("preflight.alerte_sujet_ne_pas_traiter", libelle=sujet.get("libelle")))
        elif sujet.get("perimetre") == "titulaire_seul":
            alerte("sujet_titulaire_seul", "bloquant", i18n.t("preflight.alerte_sujet_titulaire_seul", libelle=sujet.get("libelle")))
        elif sujet.get("perimetre") == "agent_de_projet":
            alerte("sujet_agent_de_projet", "attention", i18n.t("preflight.alerte_sujet_agent_de_projet", libelle=sujet.get("libelle")))
    elif sujet_libre:
        alerte("sujet_a_cadrer", "info", i18n.t("preflight.alerte_sujet_a_cadrer", sujet=sujet_libre))
        a_demander.append(i18n.t("preflight.demander_sujet", sujet=sujet_libre))
    if action == "mail":
        autres = [p["nom"] for p in personnes if not p.get("est_titulaire")]
        if autres:
            alerte("mail_hors_titulaire", "bloquant", i18n.t("preflight.alerte_mail_hors_titulaire", autres=", ".join(autres)))
    for d in dossiers:
        if d.get("ne_jamais_relancer") and d.get("etat") not in ("clos", "abandonne"):
            alerte("dossier_ne_jamais_relancer", "attention", i18n.t("preflight.alerte_dossier_ne_jamais_relancer", id=d["id"], titre=d["titre"]))
    if destinataires_ecart and (destinataires_ecart.get("en_trop") or destinataires_ecart.get("manquants")):
        alerte("destinataires_incoherents", "bloquant",
               i18n.t("preflight.alerte_destinataires_incoherents",
                      en_trop=", ".join(destinataires_ecart.get("en_trop") or []) or "-",
                      manquants=", ".join(destinataires_ecart.get("manquants") or []) or "-"))
    for p in personnes:
        if p.get("est_titulaire"):
            continue
        if p.get("confiance") in (None, "a_qualifier"):
            alerte("confiance_a_qualifier", "attention", i18n.t("preflight.alerte_confiance_a_qualifier", nom=p["nom"]))
            a_demander.append(i18n.t("preflight.demander_confiance", nom=p["nom"]))
        if p.get("faits_non_certains"):
            alerte("faits_non_certains", "info",
                   i18n.t("preflight.alerte_faits_non_certains", nom=p["nom"], n=len(p["faits_non_certains"]),
                          faits=", ".join(p["faits_non_certains"][:6])))
        if p.get("style_validation") == "non_validee":
            alerte("style_non_valide", "attention", i18n.t("preflight.alerte_style_non_valide", nom=p["nom"]))
            a_demander.append(i18n.t("preflight.demander_style_valider", nom=p["nom"]))
        elif p.get("style_validation") == "aucun":
            alerte("style_inconnu", "attention", i18n.t("preflight.alerte_style_inconnu", nom=p["nom"]))
            a_demander.append(i18n.t("preflight.demander_style_inconnu", nom=p["nom"]))
    if message:
        brut = "%s\n%s" % (message.get("objet") or "", message.get("corps_texte") or "")
        for motif, raison in _INDICES_TITULAIRE:
            if motif.search(brut):
                alerte("message_necessite_titulaire", "attention", i18n.t("preflight.alerte_message_necessite_titulaire", raison=raison))
                break
    if "terme_interdit" in garde_types or "membres_exacts" in garde_types:
        alerte("canal_a_garde", "info", i18n.t("preflight.alerte_canal_a_garde"))
    if canal_type == "notes":
        alerte("marque_imposee_notes", "info", i18n.t("preflight.alerte_marque_imposee_notes"))
    ordre = {"bloquant": 0, "attention": 1, "info": 2}
    alertes.sort(key=lambda a: ordre[a["gravite"]])
    return alertes, a_demander


def comparer_journal_envois(lignes_journal, nb_envois, depuis_iso):
    """Audit (pur) : `ecritures.log` (une ligne par écriture tracée) contre la table `envoi` (une ligne par envoi réel,
    simulations exclues), depuis `depuis_iso`. Un écart veut dire une écriture hors de l'application (ancienne commande
    `m365.py`) ou une trace manquante. Ne voit PAS un appel Graph à la main qui ne laisse aucune trace (README)."""
    depuis = temps.analyser(depuis_iso)
    n = 0
    for l in lignes_journal:
        champs = l.split("\t")
        debut = champs[0].strip()
        if len(champs) > 1 and champs[1] == "mail-brouillon":      # un brouillon n'est pas un envoi
            continue
        try:
            if temps.analyser(debut.replace(" ", "T")) >= depuis:
                n += 1
        except ValueError:
            continue
    return {"depuis": depuis_iso, "lignes_journal": n, "envois_en_base": nb_envois, "ecart": n - nb_envois,
            "coherent": n == nb_envois}


# ======================================================================
# « La discussion a bougé » (lot N18) : indicatif, jamais un refus définitif
# ======================================================================

MARGE_RELECTURE_MIN = 10        # on relit Graph un peu avant l'ouverture : un message reçu avant mais collecté après compte
CODE_BOUGE = "discussion_a_bouge"


def depuis_pour_relecture(depuis_iso, marge_min=MARGE_RELECTURE_MIN):
    """Borne basse de la relecture Graph (UTC ISO) : l'ouverture du pre-flight moins la marge."""
    return temps.vers_utc_iso(temps.analyser(depuis_iso) - timedelta(minutes=marge_min))


def messages_a_montrer(messages_source, connus, depuis_iso, vus=()):
    """Messages D'AUTRUI arrivés depuis `depuis_iso` et pas encore montrés à l'agent, du plus ancien au plus récent (pur).

    messages_source : Message normalisés relus à Graph (`ref_message`, `recu_le`, `de_titulaire`…) ; les messages du titulaire
    ou de l'agent (`de_titulaire`) ne comptent jamais. connus : {ref_message: cree_le en base}. Un message est « arrivé
    depuis » si reçu APRÈS `depuis_iso`, OU absent de la base, OU entré en base après (reçu avant l'ouverture mais collecté
    après : l'agent ne l'a pas vu). vus : ids Graph déjà montrés (par un `confirmer` / `envoyer` précédent)."""
    depuis = temps.analyser(depuis_iso)
    vus = set(vus or ())
    sortie = []
    for m in messages_source or []:
        gid = m.get("ref_message")
        if m.get("de_titulaire") or not gid or gid in vus:
            continue
        cree = connus.get(gid)
        if temps.analyser(m["recu_le"]) > depuis or cree is None or temps.analyser(cree) > depuis:
            sortie.append(m)
    return sorted(sortie, key=lambda m: (temps.analyser(m["recu_le"]), m["ref_message"]))


def decision_bouge(a_reconfirmer, nouveaux, simule=False):
    """Que fait `envoyer` / `reagir` de la relecture ? (pur)
    'montrer' : des messages d'autrui jamais montrés -> les afficher, les noter, exiger une reconfirmation ;
    'reconfirmer' : déjà montrés mais le pre-flight n'a pas été reconfirmé depuis -> refuser (sans nouveau texte) ;
    'ok'. En simulation rien n'est exigé : toujours 'ok' (le rapport liste quand même `nouveaux`)."""
    if simule:
        return "ok"
    if nouveaux:
        return "montrer"
    return "reconfirmer" if a_reconfirmer else "ok"


def presenter_nouveaux(messages, quand_paris):
    """Messages montrés -> [{"ref_message","quand_paris","auteur","texte","tronque"}] : texte ENTIER, secrets masqués
    (avant la coupe), borne de sécurité de 6 000 caractères signalée. `quand_paris` : fonction UTC ISO -> heure locale."""
    sortie = []
    for m in messages:
        corps = m.get("corps_texte") or ""
        if m.get("objet") and not corps.startswith(m["objet"]):
            corps = "Objet : %s\n%s" % (m["objet"], corps)
        texte, tronque = ech.borner_texte(corps)
        sortie.append({"ref_message": m["ref_message"], "quand_paris": quand_paris(m["recu_le"]),
                       "auteur": m.get("auteur_nom") or m.get("auteur_mail") or "?", "texte": texte, "tronque": tronque})
    return sortie


def raison_bouge(montres, a_reconfirmer_seul=False):
    """Phrase du refus `discussion_a_bouge` avec les textes entiers (pur)."""
    if a_reconfirmer_seul:
        return i18n.t("preflight.bouge_reconfirmer")
    lignes = [i18n.t("preflight.bouge_nouveaux", n=len(montres))]
    for m in montres:
        lignes.append("--- %s — %s%s" % (m["auteur"], m["quand_paris"], i18n.t("preflight.bouge_tronque") if m["tronque"] else ""))
        lignes.append(m["texte"])
    return "\n".join(lignes)
