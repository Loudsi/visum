"""Règles d'action (pur) : matrice des modes, contrôle d'envoi, parole, urgence, réveils, relances, registre.

Aucun accès disque, base, réseau ni horloge : tout arrive en argument (dict = lignes de table).
Écart au contrat : `phase_compte_rendu` rend un dict {"apres_chaque","quotidien","hebdo"} (booléens),
pas une chaîne « chaque|point|aucun » (voir sa docstring).
"""
import re
import unicodedata

from .. import i18n
from datetime import timedelta

from . import temps

# --- prudence : plus le rang est bas, plus c'est prudent ---
_RANG_ENVOI = {"jamais": 0, "proposition": 1, "auto": 2}
_RANG_MARQUE = {"marquee": 0, "ninja": 1}
MARQUES_VALIDES = ("marquee", "ninja")
MARQUE_DEFAUT_INITIALE = "marquee"
_marque_defaut = MARQUE_DEFAUT_INITIALE
MARQUE_PAR_DEFAUT = "🤖 Assistant"


def marque_defaut():
    """Marque appliquée par défaut quand aucune règle ne correspond (`marquee` par défaut, configurable)."""
    return _marque_defaut


def configurer_marque_defaut(valeur):
    """Configure la marque par défaut (`marquee` ou `ninja` ; vide = `marquee`)."""
    global _marque_defaut
    v = (valeur or "").strip().lower()
    if not v:
        _marque_defaut = MARQUE_DEFAUT_INITIALE
        return _marque_defaut
    if v not in MARQUES_VALIDES:
        raise ValueError("marque_defaut doit être %s (reçu %r)" % ("|".join(MARQUES_VALIDES), valeur))
    _marque_defaut = v
    return _marque_defaut
DELAI_COALESCENCE_MIN = 10
DELAI_COALESCENCE_TITULAIRE_MIN = 2     # réveil `titulaire` : une conversation, on re-signe vite
DUREE_CHAUD_MIN = 15


def normaliser(texte):
    """Minuscules, sans accents : pour comparer des termes."""
    s = unicodedata.normalize("NFKD", str(texte or ""))
    return "".join(c for c in s if not unicodedata.combining(c)).casefold()


def _contient_terme(texte_norm, terme):
    t = normaliser(terme).strip()
    if not t:
        return False
    if re.fullmatch(r"\w+", t):
        return re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", texte_norm) is not None
    return t in texte_norm


# ======================================================================
# Matrice (ETUDE §5.1)
# ======================================================================

def _regle_active(r):
    if r.get("defaut_systeme") or r.get("mandat_id") is None:
        return True
    return r.get("mandat_etat") == "actif"


def _correspond(r, canal_id, canal_type, sujet_id, personne_id, groupes):
    if r.get("canal_id") is not None and r["canal_id"] != canal_id:
        return False
    if r.get("canal_type") is not None and r["canal_type"] != canal_type:
        return False
    if r.get("personne_id") is not None and r["personne_id"] != personne_id:
        return False
    if r.get("groupe_id") is not None and r["groupe_id"] not in (groupes or []):
        return False
    if r.get("sujet_id") is not None and r["sujet_id"] != sujet_id:
        return False
    return True


def _specificite(r):
    """(sujet, interlocuteur, discussion) : comparés dans cet ordre.

    Le sujet pèse le plus : une règle « jamais » sur un sujet (Orange Wholesale) ne doit pas être
    battue par une règle large sur une discussion. Puis personne > groupe, puis discussion précise > type.
    """
    sujet = 1 if r.get("sujet_id") is not None else 0
    inter = 2 if r.get("personne_id") is not None else (1 if r.get("groupe_id") is not None else 0)
    canal = 2 if r.get("canal_id") is not None else (1 if r.get("canal_type") is not None else 0)
    return (sujet, inter, canal)


def _cle_tri(r):
    # spécificité décroissante, puis prudence croissante, puis id (stabilité)
    s = _specificite(r)
    return (-s[0], -s[1], -s[2], _RANG_ENVOI.get(r.get("envoi"), 1),
            _RANG_MARQUE.get(r.get("marque"), 1), r.get("id") or 0)


def _decrire(r):
    morceaux = []
    if r.get("canal_id") is not None:
        morceaux.append(i18n.t("regles.scope_canal", id=r["canal_id"]))
    elif r.get("canal_type") is not None:
        morceaux.append(i18n.t("regles.scope_type", t=r["canal_type"]))
    else:
        morceaux.append(i18n.t("regles.scope_toute_discussion"))
    if r.get("personne_id") is not None:
        morceaux.append(i18n.t("regles.scope_personne", id=r["personne_id"]))
    elif r.get("groupe_id") is not None:
        morceaux.append(i18n.t("regles.scope_groupe", id=r["groupe_id"]))
    else:
        morceaux.append(i18n.t("regles.scope_tout_interlocuteur"))
    morceaux.append(i18n.t("regles.scope_sujet", id=r["sujet_id"]) if r.get("sujet_id") is not None else i18n.t("regles.scope_tout_sujet"))
    origine = i18n.t("regles.origine_defaut") if (r.get("defaut_systeme") or r.get("mandat_id") is None) \
        else i18n.t("regles.origine_mandat", mandat_id=r["mandat_id"]) + (f" ({r['mandat_titre']})" if r.get("mandat_titre") else "")
    return i18n.t("regles.regle_desc", id=r.get("id"), morceaux=", ".join(morceaux),
                  envoi=r.get("envoi"), marque=r.get("marque"), origine=origine)


def _resoudre_un(regles, canal_id, canal_type, sujet_id, personne_id, groupes):
    cand = [r for r in regles if _regle_active(r)
            and _correspond(r, canal_id, canal_type, sujet_id, personne_id, groupes)]
    cand.sort(key=_cle_tri)
    if not cand:
        return None, [], []
    gagnante = cand[0]
    lignes = [f"{len(cand)} -> {_decrire(gagnante)}"]
    spec_g = _specificite(gagnante)
    for r in cand[1:]:
        if _specificite(r) != spec_g:
            lignes.append(i18n.t("regles.ecartee_spec", desc=_decrire(r)))
        else:
            lignes.append(i18n.t("regles.ecartee_prud", desc=_decrire(r)))
    if len([r for r in cand if _specificite(r) == spec_g]) > 1:
        lignes.append(i18n.t("regles.egalite_spec"))
    return gagnante, cand, lignes


def sans_defaut_mail(regles):
    """Matrice privée du défaut système `conversation_mail -> jamais` (lot N19) : ce défaut codé gardait l'ancien
    « mail au titulaire seul » ; l'écriture d'un mail sur proposition validée ne le subit plus. Seule une règle PLUS SPÉCIFIQUE
    (une personne, un groupe, un sujet, une discussion précise, un mandat) peut encore dire `jamais` à un mail."""
    return [r for r in regles if not (
        r.get("defaut_systeme") and r.get("canal_type") == "conversation_mail" and r.get("envoi") == "jamais"
        and r.get("canal_id") is None and r.get("personne_id") is None and r.get("groupe_id") is None
        and r.get("sujet_id") is None and r.get("mandat_id") is None)]


def resoudre_mode(regles, contexte):
    """Mode d'envoi, calcul UNIQUE pour toute la base. Pour un mail (`canal_type == conversation_mail`) : le défaut
    système « mail -> jamais » est écarté (`sans_defaut_mail`) et la marque est toujours `ninja`
    (`sans_marque_mail`), que l'appelant soit `proposer`, `mode voir`, `a-traiter`, `accueil`, `mail …` ou la collecte."""
    if contexte.get("canal_type") == "conversation_mail":
        return sans_marque_mail(_resoudre_mode(sans_defaut_mail(regles), contexte))
    return _resoudre_mode(regles, contexte)


def _resoudre_mode(regles, contexte):
    """Mode d'envoi pour une discussion × interlocuteur(s) × sujet (ETUDE §5.1).

    Une règle avec mandat_id non NULL ne compte que si mandat_etat == 'actif' ; défaut système et
    mandat_id NULL sont actifs d'office. Spécificité (sujet, puis personne > groupe, puis discussion
    précise > type), puis prudence à égalité. Plusieurs interlocuteurs : chacun résolu, le plus prudent gagne.
    Aucune règle : proposition/<marque_defaut> (`marquee` par défaut).
    """
    canal_id = contexte.get("canal_id")
    canal_type = contexte.get("canal_type")
    sujet_id = contexte.get("sujet_id")
    inter = contexte.get("interlocuteurs") or [{"personne_id": None, "groupes": []}]
    defaut_m = marque_defaut()
    resultats = []
    explication = []
    for it in inter:
        pid = it.get("personne_id")
        g, _, lignes = _resoudre_un(regles, canal_id, canal_type, sujet_id, pid, it.get("groupes") or [])
        etiquette = i18n.t("regles.interlocuteur", pid=pid) if pid is not None else i18n.t("regles.interlocuteur_inconnu")
        if g is None:
            explication.append(i18n.t("regles.aucune_regle", etiquette=etiquette, defaut_m=defaut_m))
            resultats.append(None)
        else:
            explication.append(f"{etiquette} : {lignes[0]}")
            explication.extend(lignes[1:])
            resultats.append(g)

    def prudence(r):
        if r is None:
            return (_RANG_ENVOI["proposition"], _RANG_MARQUE[defaut_m])
        return (_RANG_ENVOI.get(r["envoi"], 1), _RANG_MARQUE.get(r["marque"], 1))

    meilleur = min(range(len(resultats)), key=lambda i: prudence(resultats[i]))
    if len(resultats) > 1:
        explication.append(i18n.t("regles.plusieurs_interlocuteurs", idx=meilleur + 1))
    g = resultats[meilleur]
    if g is None:
        return {"envoi": "proposition", "marque": defaut_m, "texte_marque": None,
                "regle_mode_id": None, "mandat_id": None, "explication": explication}
    marque = g["marque"]
    return {"envoi": g["envoi"], "marque": marque,
            "texte_marque": g.get("texte_marque") if marque == "marquee" else None,
            "regle_mode_id": g.get("id"), "mandat_id": g.get("mandat_id"), "explication": explication}


def auto_si_qualifie(regles, contexte, sujet_pressenti=None):
    """Sujets qui, s'ils étaient qualifiés (`message qualifier --sujet`), rendraient le message automatique sous mandat
    (pur). Vide si le contexte porte déjà un sujet ou si le mode sans sujet est déjà automatique.

    Ne change rien à « seul un sujet explicite engage la matrice » : sert à réveiller (`canal_auto`, sous réserve de
    qualifier) et à dire au lecteur ce que deviendrait le mode, jamais à envoyer. Candidats : les sujets des règles
    `auto` à mandat ; chacun est résolu en entier (plus spécifique, plus prudent des interlocuteurs). Le sujet pressenti
    (hérité de la discussion) vient en tête. Rend [{"sujet_id","envoi","marque","mandat_id","regle_mode_id"}]."""
    if contexte.get("sujet_id") is not None:
        return []
    sans = resoudre_mode(regles, contexte)
    if sans["envoi"] == "auto" and sans["mandat_id"] is not None:
        return []
    candidats = sorted({r["sujet_id"] for r in regles
                        if r.get("sujet_id") is not None and r.get("envoi") == "auto" and r.get("mandat_id") is not None},
                       key=lambda s: (s != sujet_pressenti, s))
    sortie = []
    for s in candidats:
        m = resoudre_mode(regles, dict(contexte, sujet_id=s))
        if m["envoi"] == "auto" and m["mandat_id"] is not None:
            sortie.append({"sujet_id": s, "envoi": m["envoi"], "marque": m["marque"], "mandat_id": m["mandat_id"],
                           "regle_mode_id": m["regle_mode_id"]})
    return sortie


# ======================================================================
# Contrôle d'envoi (ETUDE §6.2)
# ======================================================================

def _refus(code, raison, regle=None):
    return {"code": code, "raison": raison, "regle": regle}


def _proposition_validee(prop, parole):
    """Vrai si la proposition est décidée par le titulaire (pas refusée, pas déjà envoyée) sur une parole vérifiée."""
    if not prop:
        return False
    if prop.get("etat") not in ("decidee", "validee"):
        return False
    if prop.get("reponse") in ("refuse", "sans_suite"):
        return False
    return bool(parole) and parole.get("statut_verif") == "verifiee"


def _refus_membres(demande, type_cible):
    """Refus tenant aux membres du chat (pur) : canal à garde `membres_exacts`, chat individuel à 2 membres, et —
     — groupe SANS garde : les attendus sont les membres confirmés au pre-flight (`membres_pre_flight`,
    attendus = None sans empreinte confirmée)."""
    refus = []
    if type_cible == "canal_groupe":
        vus = demande.get("membres_vus")
        pre_flight = bool(demande.get("membres_pre_flight"))          # groupe sans garde
        regle = "pre-flight : membres confirmés" if pre_flight else "canal_garde membres_exacts"
        attendus = demande.get("membres_attendus")
        if pre_flight and attendus is None:
            refus.append(_refus("membres_non_confirmes", i18n.t("regles.membres_non_confirmes"), regle))
        elif vus is None:
            refus.append(_refus("membre_inattendu", i18n.t("regles.membre_non_relu"), regle))
        else:
            attendus_norm = {str(m).strip().casefold() for m in (attendus or [])}
            en_trop = sorted({str(m).strip() for m in vus if str(m).strip().casefold() not in attendus_norm})
            if en_trop:
                refus.append(_refus("membre_inattendu",
                                    i18n.t("regles.membre_inattendu", n=len(en_trop), noms=", ".join(en_trop)),
                                    regle))

    if demande.get("chat_individuel") and type_cible in ("chat", "canal_groupe"):
        vus = demande.get("membres_vus")
        if vus is None:
            if type_cible == "chat":
                refus.append(_refus("membre_inattendu", i18n.t("regles.membre_non_relu"), "membres du chat"))
        else:
            if len(vus) > 2:
                refus.append(_refus("membre_inattendu", i18n.t("regles.chat_individuel_trop_membres", n=len(vus)),
                                    "membres du chat"))
            presents = {str(m).strip().casefold() for m in vus}
            manquants = sorted(str(m) for m in (demande.get("membres_attendus") or [])
                               if str(m).strip().casefold() not in presents)
            if manquants:
                refus.append(_refus("membre_inattendu",
                                    i18n.t("regles.membre_absent", noms=", ".join(manquants)),
                                    "canal_membre.attendu"))
    return refus


def controler_envoi(demande):
    """Liste de TOUS les refus applicables ; liste vide = envoi autorisé.

    demande : voir CONTRATS.md. Clés optionnelles ajoutées : proposition["reponse"] (reponse_titulaire.reponse),
    mandat["expire_le"] + demande["maintenant"] (mandat échu = inactif).
    """
    mode = demande.get("mode") or {}
    envoi = mode.get("envoi", "proposition")
    prop = demande.get("proposition")
    parole = demande.get("parole")
    mandat = demande.get("mandat")
    refus = []

    voie = envoi
    if envoi == "auto" and demande.get("auto_suspendu"):
        if _proposition_validee(prop, parole):
            voie = "proposition"       # Le titulaire a validé lui-même : l'interrupteur ne bloque que l'auto
        else:
            refus.append(_refus("auto_suspendu", i18n.t("regles.auto_suspendu"), "reglage auto_suspendu"))

    regle_mode = f"regle_mode {mode.get('regle_mode_id')}" if mode.get("regle_mode_id") else i18n.t("regles.matrice_defaut")
    if envoi == "jamais":
        refus.append(_refus("mode_jamais", i18n.t("regles.mode_jamais"), regle_mode))

    if voie == "proposition":
        if not prop:
            refus.append(_refus("proposition_absente", i18n.t("regles.proposition_absente"), regle_mode))
        else:
            if prop.get("etat") not in ("decidee", "validee") or prop.get("reponse") in ("refuse", "sans_suite"):
                detail = i18n.t("regles.proposition_deja_envoyee") if prop.get("etat") == "envoyee" else i18n.t("regles.proposition_non_validee_detail")
                refus.append(_refus("proposition_non_validee", i18n.t("regles.proposition_non_validee", detail=detail), "proposition"))
            if not parole or parole.get("statut_verif") != "verifiee":
                refus.append(_refus("parole_non_verifiee", i18n.t("regles.parole_non_verifiee_pont"), "parole"))
    elif voie == "auto":
        actif = bool(mandat) and mandat.get("etat") == "actif"
        if actif and mandat.get("expire_le") and demande.get("maintenant") \
                and mandat["expire_le"] <= demande["maintenant"]:
            actif = False
        if not actif:
            refus.append(_refus("mandat_inactif", i18n.t("regles.mandat_inactif"), regle_mode))
        if not mandat or not mandat.get("parole_id"):
            refus.append(_refus("mandat_sans_parole", i18n.t("regles.mandat_sans_parole"), "mandat"))
        elif mandat.get("parole_statut") != "verifiee":
            refus.append(_refus("mandat_parole_non_verifiee", i18n.t("regles.mandat_parole_non_verifiee"), "mandat"))
    elif envoi != "jamais":
        refus.append(_refus("mode_inconnu", i18n.t("regles.mode_inconnu", envoi=envoi), regle_mode))

    if prop and prop.get("etat") in ("ouverte", "abandonnee") \
            and not any(r["code"] == "proposition_non_validee" for r in refus):
        etat_txt = i18n.t("regles.proposition_abandonnee") if prop["etat"] == "abandonnee" else i18n.t("regles.proposition_ouverte")
        refus.append(_refus("proposition_non_validee", i18n.t("regles.proposition_non_decidee", etat=etat_txt), "proposition"))

    type_cible = demande.get("type_cible")
    if type_cible == "mail" and not demande.get("message_cible_mail_titulaire"):
        refus.append(_refus("mail_hors_titulaire", i18n.t("regles.mail_hors_titulaire"), "mail"))

    refus += _refus_membres(demande, type_cible)

    texte_norm = normaliser(demande.get("texte") or "")
    trouves = [t for t in (demande.get("termes_interdits") or []) if _contient_terme(texte_norm, t)]
    if trouves:
        refus.append(_refus("terme_interdit", i18n.t("regles.terme_interdit", termes=", ".join(trouves)),
                            "canal_garde terme_interdit"))

    if (demande.get("pieces_non_lues") or 0) > 0:
        refus.append(_refus("pieces_non_lues", i18n.t("regles.pieces_non_lues", n=demande["pieces_non_lues"]),
                            "piece.lue_le"))
    return refus


def controler_reaction(demande):
    """Liste de TOUS les refus applicables à une réaction Teams ; liste vide = réaction autorisée (pur).

    Mêmes garde-fous qu'un envoi, sans texte, sans marque, sans proposition : la « décision » est soit le mandat (auto),
    soit la parole du titulaire qui dit « réagis » (proposition). Clés : mode, auto_suspendu, parole (ligne `parole` ou None),
    mandat (+ `parole_statut`), type_cible ('chat' | 'canal_groupe' | autre), chat_individuel, membres_vus,
    membres_attendus, maintenant. `jamais` refuse toujours ; l'interrupteur coupe l'auto, sauf si le titulaire a dit lui-même
    de réagir (parole vérifiée) : même règle que `controler_envoi`.
    """
    mode = demande.get("mode") or {}
    envoi = mode.get("envoi", "proposition")
    parole = demande.get("parole")
    mandat = demande.get("mandat")
    parole_ok = bool(parole) and parole.get("statut_verif") == "verifiee"
    regle_mode = f"regle_mode {mode.get('regle_mode_id')}" if mode.get("regle_mode_id") else i18n.t("regles.matrice_defaut")
    refus = []

    voie = envoi
    if envoi == "auto" and demande.get("auto_suspendu"):
        if parole_ok:
            voie = "proposition"
        else:
            refus.append(_refus("auto_suspendu", i18n.t("regles.auto_suspendu"), "reglage auto_suspendu"))
    if envoi == "jamais":
        refus.append(_refus("mode_jamais", i18n.t("regles.mode_jamais"), regle_mode))
    elif voie == "proposition":
        if not parole:
            refus.append(_refus("parole_absente", i18n.t("regles.parole_absente_reaction"), "parole"))
        elif not parole_ok:
            refus.append(_refus("parole_non_verifiee", i18n.t("regles.parole_non_verifiee"), "parole"))
    elif voie == "auto":
        actif = bool(mandat) and mandat.get("etat") == "actif"
        if actif and mandat.get("expire_le") and demande.get("maintenant") \
                and mandat["expire_le"] <= demande["maintenant"]:
            actif = False
        if not actif:
            refus.append(_refus("mandat_inactif", i18n.t("regles.mandat_inactif_reaction"), regle_mode))
        if not mandat or not mandat.get("parole_id"):
            refus.append(_refus("mandat_sans_parole", i18n.t("regles.mandat_sans_parole"), "mandat"))
        elif mandat.get("parole_statut") != "verifiee":
            refus.append(_refus("mandat_parole_non_verifiee", i18n.t("regles.mandat_parole_non_verifiee"), "mandat"))
    else:
        refus.append(_refus("mode_inconnu", i18n.t("regles.mode_inconnu", envoi=envoi), regle_mode))

    type_cible = demande.get("type_cible")
    if type_cible not in ("chat", "canal_groupe"):
        refus.append(_refus("canal_non_gere", i18n.t("regles.canal_non_gere"), "connecteurs"))
    else:
        refus += _refus_membres(demande, type_cible)
    return refus


def controler_agenda(demande):
    """Liste de TOUS les refus applicables à une écriture d'agenda (lot N10) ; liste vide = autorisée (pur).

    Mêmes garde-fous qu'une réaction : sans texte, sans marque, sans proposition. La « décision » est soit le mandat (auto),
    soit la parole du titulaire qui dit de le faire (proposition) ; `jamais` refuse toujours ; l'interrupteur coupe l'auto, sauf
    si le titulaire l'a dit lui-même. Clés : mode, auto_suspendu, parole, mandat (+ `parole_statut`), maintenant."""
    mode = demande.get("mode") or {}
    envoi = mode.get("envoi", "proposition")
    parole = demande.get("parole")
    mandat = demande.get("mandat")
    parole_ok = bool(parole) and parole.get("statut_verif") == "verifiee"
    regle_mode = f"regle_mode {mode.get('regle_mode_id')}" if mode.get("regle_mode_id") else i18n.t("regles.agenda_defaut")
    refus = []
    voie = envoi
    if envoi == "auto" and demande.get("auto_suspendu"):
        if parole_ok:
            voie = "proposition"
        else:
            refus.append(_refus("auto_suspendu", i18n.t("regles.auto_suspendu"), "reglage auto_suspendu"))
    if envoi == "jamais":
        refus.append(_refus("mode_jamais", i18n.t("regles.mode_jamais_agenda"), regle_mode))
    elif voie == "proposition":
        if not parole:
            refus.append(_refus("parole_absente", i18n.t("regles.parole_absente_agenda"), "parole"))
        elif not parole_ok:
            refus.append(_refus("parole_non_verifiee", i18n.t("regles.parole_non_verifiee"), "parole"))
    elif voie == "auto":
        actif = bool(mandat) and mandat.get("etat") == "actif"
        if actif and mandat.get("expire_le") and demande.get("maintenant") \
                and mandat["expire_le"] <= demande["maintenant"]:
            actif = False
        if not actif:
            refus.append(_refus("mandat_inactif", i18n.t("regles.mandat_inactif_agenda"), regle_mode))
        if not mandat or not mandat.get("parole_id"):
            refus.append(_refus("mandat_sans_parole", i18n.t("regles.mandat_sans_parole"), "mandat"))
        elif mandat.get("parole_statut") != "verifiee":
            refus.append(_refus("mandat_parole_non_verifiee", i18n.t("regles.mandat_parole_non_verifiee"), "mandat"))
    else:
        refus.append(_refus("mode_inconnu", i18n.t("regles.mode_inconnu", envoi=envoi), regle_mode))
    return refus


def marquer_texte(texte, marque, texte_marque=None):
    """Marque « 🤖 Assistant » en tête, une seule fois, si 'marquee' ; 'ninja' : texte inchangé."""
    if marque != "marquee":
        return texte
    m = texte_marque or MARQUE_PAR_DEFAUT
    if texte.lstrip().startswith(m):
        return texte
    return f"{m}\n{texte}"


RAISON_MARQUE_MAIL = "mail : la marque ne vaut que pour Teams (décision du titulaire)"


def sans_marque_mail(mode):
    """Mode d'un MAIL (pur) : la marque est toujours `ninja`, quelle que soit la règle ou le mandat. Seule la
    marque change : le mode d'envoi (`proposition`, `jamais`, `auto`) reste celui de la matrice."""
    mode = dict(mode)
    if mode.get("marque") == "marquee":
        mode["explication"] = list(mode.get("explication") or []) + [i18n.t("regles.raison_marque_mail")]
    mode["marque"] = "ninja"
    mode["texte_marque"] = None
    return mode


def phrase_marque(marque, texte_marque=None, mail=False):
    """La marque calculée en une ligne claire, à lire avant d'envoyer."""
    if mail:
        return i18n.t("regles.phrase_marque_mail", raison=i18n.t("regles.raison_marque_mail"))
    if marque == "marquee":
        return i18n.t("regles.phrase_marque_marquee", marque=texte_marque or MARQUE_PAR_DEFAUT)
    return i18n.t("regles.phrase_marque_ninja")


# ======================================================================
# Parole (D11)
# ======================================================================

def verifier_parole(message_pont, fil_attendu, auteur_attendu):
    """Verify a message returned by the control-channel bridge: exists, in expected channel, by expected author.

    A message from another channel is treated as `introuvable`.
    """
    vide = {"statut": "introuvable", "auteur": None, "dite_le": None, "citation": None}
    if not message_pont:
        return vide
    canal_recu = message_pont.get("channel") if message_pont.get("channel") is not None else message_pont.get("thread_id")
    if canal_recu is not None:
        if str(canal_recu).strip() != str(fil_attendu).strip():
            return vide
    auteur = message_pont.get("author")
    handle = auteur.get("handle") if isinstance(auteur, dict) else (auteur if isinstance(auteur, str) else None)
    contenu = message_pont.get("text") or message_pont.get("content") or message_pont.get("body") or ""
    statut = "verifiee" if handle and str(handle).strip().casefold() == str(auteur_attendu).strip().casefold() \
        else "auteur_faux"
    return {"statut": statut, "auteur": handle, "dite_le": message_pont.get("created_at"),
            "citation": contenu[:300]}


_RE_REF = re.compile(r"\b(?:fil|thread|channel)\s*#?\s*(\d+)\s*[,;:]?\s*(?:msgs?|message)\s*#?\s*(\d+)", re.IGNORECASE)
_RE_REF_COURTE = re.compile(r"\s*(\d+)\s*/\s*(\d+)\s*")
_RE_REF_NOTES = re.compile(r"(?<!\w)notes\s*#?\s*(\d+)\b", re.IGNORECASE)


def analyser_reference_parole(texte):
    """« fil 10 msg 42 » (n'importe où dans le texte) ou « 10/42 » (texte entier) -> (fil, msg) | None.
    « notes 1792147841937 » (id Graph) ou « notes 42 » (id de la ligne `message`) -> ("notes", "<id>") : parole
    prise dans le chat de notes du titulaire."""
    if not texte:
        return None
    m = _RE_REF.search(texte) or _RE_REF_COURTE.fullmatch(texte)
    if m:
        return int(m.group(1)), int(m.group(2))
    n = _RE_REF_NOTES.search(texte)
    return ("notes", n.group(1)) if n else None


_RE_MARQUE = re.compile(r"\s*" + re.escape(MARQUE_PAR_DEFAUT.split()[0]) + r"\s*Assistant", re.IGNORECASE)


def auteur_message_notes(texte, envoye_par_application=False):
    """Qui parle dans le chat de notes du titulaire ? Graph signe TOUT du nom du titulaire : « assistant » si le texte
    commence (après espaces) par la marque « 🤖 Assistant », ou si l'application l'a elle-même envoyé (id Graph dans
    `envoi.ref_message`) ; sinon « titulaire »."""
    if envoye_par_application or _RE_MARQUE.match(texte or ""):
        return "assistant"
    return "titulaire"


def verifier_parole_notes(message, canal_type, envoye_par_application):
    """Parole du titulaire prise dans le chat de notes (pur). `message` : ligne `message` ou None. Rend
    {"statut": "verifiee"|"introuvable"|"auteur_faux", "raison": str|None, "citation", "dite_le"}.
    Verifiee : le message existe, son canal est de type `notes`, il est du titulaire (`de_titulaire=1`), ne commence pas par la
    marque et n'a pas été envoyé par l'application."""
    vide = {"citation": None, "dite_le": None}
    if not message:
        return dict(vide, statut="introuvable", raison="aucun message de ce numéro en base (ni id Graph, ni id de ligne)")
    r = dict(vide, citation=(message.get("corps_texte") or "")[:300], dite_le=message.get("recu_le"))
    if canal_type != "notes":
        return dict(r, statut="auteur_faux", raison="ce message n'est pas dans le chat de notes du titulaire")
    if not message.get("de_titulaire"):
        return dict(r, statut="auteur_faux", raison="ce message du chat de notes n'est pas du titulaire (c'est l'assistant)")
    if envoye_par_application or auteur_message_notes(message.get("corps_texte")) == "assistant":
        return dict(r, statut="auteur_faux", raison="ce message porte la marque de l'assistant ou a été envoyé par "
                                                    "l'application : ce n'est pas le titulaire")
    return dict(r, statut="verifiee", raison=None)


# ======================================================================
# Urgence (§7)
# ======================================================================

_CHANGEMENTS = {
    "annulation": {"agenda_annule"}, "annule": {"agenda_annule"}, "agenda_annule": {"agenda_annule"},
    "modification": {"agenda_modifie"}, "modifie": {"agenda_modifie"}, "agenda_modifie": {"agenda_modifie"},
    "changement": {"agenda_annule", "agenda_modifie"}, "*": {"agenda_annule", "agenda_modifie"},
}


def _regle_touche(regle, message, texte_norm):
    t = regle.get("type")
    if t == "personne":
        return regle.get("personne_id") is not None and regle["personne_id"] == message.get("auteur_personne_id")
    if t == "mot":
        return _contient_terme(texte_norm, regle.get("motif") or "")
    if t == "changement":
        motif = normaliser(regle.get("motif") or "*").strip()
        types = _CHANGEMENTS.get(motif)
        if types is None:
            # « agenda annulé » (import de l'ancien watcher) ne vise QUE les annulations ; « modifié » que les modifications
            if "annul" in motif and "modif" not in motif:
                types = {"agenda_annule"}
            elif "modif" in motif and "annul" not in motif:
                types = {"agenda_modifie"}
            else:
                types = {"agenda_annule", "agenda_modifie"}
        return message.get("type") in types
    return False


def evaluer_urgence(message, regles_urgence, personnes_urgentes):
    """Urgence d'un message : 'immediate' | 'point' | 'aucune'.

    personnes_urgentes : ids de personnes dont tout message est immédiat (hors règle). Clé optionnelle
    message["de_titulaire"] : le titulaire lui-même -> 'aucune'. Une règle 'ignorer' qui touche le message gagne sur tout.
    """
    if message.get("de_titulaire"):
        return {"urgence": "aucune", "regle_urgence_id": None, "raison": "message du titulaire lui-même"}
    texte_norm = normaliser((message.get("objet") or "") + "\n" + (message.get("corps_texte") or ""))
    touchees = [r for r in (regles_urgence or []) if _regle_touche(r, message, texte_norm)]
    for r in touchees:
        if r.get("effet") == "ignorer":
            return {"urgence": "aucune", "regle_urgence_id": r.get("id"),
                    "raison": f"règle d'urgence {r.get('id')} : ignorer ({r.get('type')} « {r.get('motif')} »)"}
    for r in touchees:
        if r.get("effet", "reveil_immediat") == "reveil_immediat":
            return {"urgence": "immediate", "regle_urgence_id": r.get("id"),
                    "raison": f"règle d'urgence {r.get('id')} : {r.get('type')} « {r.get('motif')} »"}
    if message.get("auteur_personne_id") is not None and message["auteur_personne_id"] in set(personnes_urgentes or []):
        return {"urgence": "immediate", "regle_urgence_id": None,
                "raison": f"personne {message['auteur_personne_id']} marquée urgente"}
    for r in touchees:
        if r.get("effet") == "point_suivant":
            return {"urgence": "point", "regle_urgence_id": r.get("id"),
                    "raison": f"règle d'urgence {r.get('id')} : au point suivant"}
    return {"urgence": "aucune", "regle_urgence_id": None, "raison": "aucune règle ne touche ce message"}


# ======================================================================
# Réveils (§7.2, §14 Q6/Q7)
# ======================================================================

# --- calme d'une discussion (lot N18) ---
CALME_MIN = 2               # le réveil attend que le dernier message d'autrui ait au moins 2 min
REPORT_MAX_MIN = 4          # un report ne dure jamais plus de 4 min (la passe suivante du timer de 5 min libère)
EMETTEURS_REPONSE = ("titulaire", "assistant", "assistant_presume")     # une réponse coupe la rafale
STATUTS_ACTIFS = ("nouveau", "a_lire", "a_repondre")
PRIORITE_MOTIFS_REVEIL = ("titulaire", "canal_auto", "urgent", "message_entrant", "sujet_a_cadrer")


def _est_reponse(m):
    return m.get("emetteur") in EMETTEURS_REPONSE or (m.get("emetteur") is None and bool(m.get("de_titulaire")))


def rafale(messages, statuts=STATUTS_ACTIFS, auteur_personne_id=None):
    """Ids de la rafale d'une discussion, du plus ancien au plus récent (pur) : les messages d'autrui postérieurs à la
    dernière réponse du titulaire ou de l'agent (`emetteur` titulaire | assistant | assistant_presume).

    messages : les messages de la discussion (id, recu_le, emetteur, de_titulaire, statut, auteur_personne_id), ordre quelconque.
    statuts : ne garde que ces statuts (None = tous) ; `auteur_personne_id` : ne garde que cet auteur (rafale d'une personne
    dans un groupe). Le départage des égalités de `recu_le` se fait par id."""
    ordre = sorted(messages, key=lambda m: (temps.analyser(m["recu_le"]), m["id"]))
    depuis = 0
    for i, m in enumerate(ordre):
        if _est_reponse(m):
            depuis = i + 1
    return [m["id"] for m in ordre[depuis:]
            if (statuts is None or m.get("statut") in statuts)
            and (auteur_personne_id is None or m.get("auteur_personne_id") == auteur_personne_id)]


def cible_proposition(message_id, messages, exact=False):
    """Message que vise `proposer` (pur) : le dernier message de la rafale de la MÊME personne dans la même discussion.

    Rend (cible_id, ids_precedents) ; `ids_precedents` = messages de la rafale avant la cible (cités dans la question au
    titulaire). Rien ne change (cible = message_id, précédents vides) avec `exact`, ou si le message est antérieur à la dernière
    réponse du titulaire / de l'agent, ou s'il est déjà le dernier. Tous statuts confondus : la rafale se juge sur la discussion."""
    cible_msg = next((m for m in messages if m["id"] == message_id), None)
    if exact or cible_msg is None or _est_reponse(cible_msg) or cible_msg.get("auteur_personne_id") is None:
        return message_id, []
    ids = rafale(messages, statuts=None, auteur_personne_id=cible_msg.get("auteur_personne_id"))
    if message_id not in ids:
        return message_id, []
    # un message d'un autre membre du groupe entre deux ne coupe pas la rafale de la personne : seule une réponse du titulaire
    # ou de l'agent la coupe
    return ids[-1], ids[:-1]


def doit_reporter(dernier_recu_le, reporte_le, maintenant, calme_min=CALME_MIN, report_max_min=REPORT_MAX_MIN):
    """Le réveil de cette discussion attend-il encore ? (pur)

    Libéré dès que le dernier message d'autrui a au moins `calme_min` minutes. Sinon reporté : la première fois
    (`reporte_le` None), puis tant que le report n'a pas `report_max_min` minutes (au-delà, le réveil part même si la
    discussion bouge : jamais un second report). Un report n'est donc ni prolongé ni renouvelé par un nouveau message."""
    now = temps.analyser(maintenant)
    if (now - temps.analyser(dernier_recu_le)).total_seconds() >= calme_min * 60:
        return False
    if reporte_le is not None and (now - temps.analyser(reporte_le)).total_seconds() >= report_max_min * 60:
        return False
    return True


# --- mode réactif d'une discussion ---
REACTIF_MIN_DEFAUT = 30      # minutes, par défaut
REACTIF_MIN_MAX = 120        # 2 h au plus : au-delà, c'est un réglage durable, pas un calage express


def est_reactif(reactif_jusqu_a, maintenant):
    """Cette discussion est-elle en mode réactif à cet instant ? (pur) `reactif_jusqu_a` (UTC ISO) strictement dans le
    futur. Retiré (NULL) ou échéance atteinte : la discussion retrouve le comportement normal, sans rien écrire."""
    return bool(reactif_jusqu_a) and temps.analyser(reactif_jusqu_a) > temps.analyser(maintenant)


def fin_mode_reactif(actuel, maintenant, minutes=REACTIF_MIN_DEFAUT):
    """Nouvelle valeur de `canal.reactif_jusqu_a` (pur). `minutes` None : retrait (rend None). Sinon de 1 à REACTIF_MIN_MAX
    (ValueError hors bornes) : la fenêtre dure `minutes` depuis `maintenant` ; elle PROLONGE une fenêtre encore active sans
    jamais la raccourcir (la fin la plus tardive l'emporte) et remplace une fenêtre échue."""
    if minutes is None:
        return None
    if not isinstance(minutes, int) or not 1 <= minutes <= REACTIF_MIN_MAX:
        raise ValueError("--minutes : de 1 à %d (défaut %d)" % (REACTIF_MIN_MAX, REACTIF_MIN_DEFAUT))
    nouvelle = temps.analyser(maintenant) + timedelta(minutes=minutes)
    if est_reactif(actuel, maintenant) and temps.analyser(actuel) > nouvelle:
        return actuel
    return temps.vers_utc_iso(nouvelle)


def motif_message(m):
    """Motif de réveil d'un message d'autrui (hors chat de notes), ou None (pur) : canal_auto > urgent > message_entrant >
    sujet_a_cadrer."""
    if m.get("couvert_par_mandat_auto"):
        return "canal_auto"
    if m.get("urgence") == "immediate":
        return "urgent"
    if m.get("message_entrant"):
        return "message_entrant"
    if m.get("sujet_a_cadrer"):
        return "sujet_a_cadrer"
    return None


def planifier_reveils(etat):
    """Réveils à émettre pour cette passe : [{"motif","message_ids","fusionner_dans","detail"}] (voir `planifier`)."""
    return planifier(etat)["reveils"]


def planifier(etat):
    """Plan d'une passe : {"reveils": [...], "reportes": [...]}.

    reveils : [{"motif","message_ids","fusionner_dans","detail"}], un seul élément par motif. Un message n'a qu'un motif
    (titulaire > canal_auto > urgent > message_entrant > sujet_a_cadrer).
    `message_entrant` (lot N12) : drapeau `message_entrant` posé à la collecte (voir `message_entrant_concerne`) ; un seul réveil
    par passe, fusionné comme les autres ; hors créneau, il n'émet rien (le prochain point liste ces messages).
    `titulaire` : message du titulaire dans le chat de notes (`notes_titulaire`), réveil immédiat (jamais reporté), jamais « à cadrer » ni
    soumis à l'urgence ; il est le seul motif émis HORS créneau. Son item fusionne dans `etat["reveil_titulaire_ouvert"]` (réveil
    `titulaire` non pris en compte), pas dans un réveil d'un autre motif.
    Hors créneau : seulement `titulaire`. Si un réveil est ouvert (émis, non pris en compte), tout le reste lui est fusionné
    (fusionner_dans = son id). Point : seulement si quelque chose attend (comptes rendus compris).
    Santé : une fois par jour local. Clé optionnelle etat["points_emis"] : points déjà émis aujourd'hui.
    Pas de motif `relance` seul : les relances dues passent par le point.

    CALME (lot N18), actif quand `etat["calme_min"]` est posé (sinon comportement inchangé) : les messages
    candidats d'une discussion (`messages_nouveaux` + `messages_reportes`, ceux d'une passe précédente encore en attente, avec
    `reporte_le`) forment UN groupe. Tant que le dernier message d'autrui de la discussion a moins de `calme_min` minutes
    (`doit_reporter`), le groupe est REPORTÉ (rien n'est émis, `reportes` le liste) ; sinon il est émis, avec le motif le plus
    prioritaire du groupe (urgence comprise : regroupée et reportée de la même façon), et lie TOUTE la rafale de la
    discussion (`etat["rafales"]` : {canal_id: [{"id","recu_le"}, …]}, messages d'autrui encore actifs depuis la dernière
    réponse), pas seulement les candidats de la passe. Un groupe déjà reporté (`reporte_le`) n'est jamais reporté plus de
    `report_max_min` minutes.

    MODE RÉACTIF, clé optionnelle etat["reactifs"] : {canal_id: canal.reactif_jusqu_a}. Une discussion dont la
    fenêtre est ouverte (`est_reactif`) n'attend pas : son groupe est émis à cette passe, qu'il soit neuf ou déjà reporté,
    avec le motif le plus prioritaire et toute sa rafale ; son `detail` le dit (« mode réactif ») — le réveil peut arriver en
    plein milieu d'une rafale. Les autres discussions, le chat de notes, hors créneau et la fusion dans un réveil ouvert ne
    changent pas ; échéance atteinte, retour au calme sans rien écrire."""
    maintenant = etat["maintenant"]
    ouvert = etat.get("reveil_ouvert")
    fusion = ouvert.get("id") if ouvert else None
    titulaire_ouvert = etat.get("reveil_titulaire_ouvert")
    calme_min = etat.get("calme_min")
    report_max = etat.get("report_max_min") or REPORT_MAX_MIN
    reactifs = etat.get("reactifs") or {}

    par_motif = {"titulaire": [], "canal_auto": [], "urgent": [], "message_entrant": [], "sujet_a_cadrer": []}
    groupes = {}        # canal_id -> [(message, motif)] (calme actif)
    sans_calme = {}     # motif -> discussions émises sans attendre le calme (mode réactif)
    for m in list(etat.get("messages_nouveaux") or []) + list(etat.get("messages_reportes") or []):
        if m.get("notes_titulaire"):
            par_motif["titulaire"].append(m)
        elif etat.get("hors_creneau"):
            continue
        else:
            motif = motif_message(m)
            if motif is None:
                continue
            if calme_min:
                groupes.setdefault(m.get("canal_id"), []).append((m, motif))
            else:
                par_motif[motif].append(m)

    reportes = []
    liberes = set()      # discussions que le mode réactif a libérées sans attendre le calme
    for cid, membres in groupes.items():
        rafale_cid = (etat.get("rafales") or {}).get(cid) or []
        recus = [r["recu_le"] for r in rafale_cid] + [m["recu_le"] for m, _ in membres]
        dernier = max(recus, key=temps.analyser)
        anciens = [m["reporte_le"] for m, _ in membres if m.get("reporte_le")]
        premier_report = min(anciens, key=temps.analyser) if anciens else None
        attendre = doit_reporter(dernier, premier_report, maintenant, calme_min, report_max)
        if attendre and est_reactif(reactifs.get(cid), maintenant):
            attendre = False
            liberes.add(cid)
        if attendre:
            reportes.append({"canal_id": cid, "message_ids": [m["id"] for m, _ in membres],
                             "reporte_le": premier_report or maintenant, "dernier_recu_le": dernier,
                             "messages": [m for m, _ in membres]})
            continue
        motif = min((mo for _, mo in membres), key=PRIORITE_MOTIFS_REVEIL.index)
        sans_calme[motif] = sans_calme.get(motif, 0) + (1 if cid in liberes else 0)
        ids = []
        for i in [r["id"] for r in rafale_cid] + [m["id"] for m, _ in membres]:
            if i not in ids:
                ids.append(i)
        a_qualifier = sorted({x for m, _ in membres for x in (m.get("sujets_a_qualifier") or [])})
        par_motif[motif] += [{"id": i, "canal_id": cid, "sujets_a_qualifier": a_qualifier} for i in ids]

    sortie = []
    libelles = {"titulaire": "message(s) du titulaire dans le chat de notes",
                "canal_auto": "message(s) à traiter dans un canal couvert par un mandat automatique",
                "urgent": "message(s) urgent(s)", "message_entrant": "message(s) entrant(s) à voir",
                "sujet_a_cadrer": "sujet(s) ou dossier(s) à cadrer"}
    for motif, msgs in par_motif.items():
        if not msgs:
            continue
        canaux = len({m.get("canal_id") for m in msgs})
        cible = (titulaire_ouvert.get("id") if titulaire_ouvert else None) if motif == "titulaire" else fusion
        detail = f"{len(msgs)} {libelles[motif]} ({canaux} discussion(s))"
        a_qualifier = sorted({x for m in msgs for x in (m.get("sujets_a_qualifier") or [])})
        if motif == "canal_auto" and a_qualifier:      # mandat par sujet, sujet pas encore qualifié
            detail += " ; sujet à qualifier avant tout envoi (auto si qualifié : %s)" % ", ".join(
                "#%s" % x for x in a_qualifier)
        if sans_calme.get(motif):                      # la rafale peut continuer
            detail += " ; mode réactif : %d discussion(s) sans attendre le calme" % sans_calme[motif]
        sortie.append({"motif": motif, "message_ids": [m["id"] for m in msgs], "fusionner_dans": cible,
                       "detail": detail})
    if etat.get("hors_creneau"):
        return {"reveils": sortie, "reportes": reportes}

    point = etat.get("point_du_jour")
    if point and point not in (etat.get("points_emis") or []):
        att = etat.get("en_attente_pour_point") or {}
        total = sum(int(att.get(k) or 0) for k in ("non_urgents", "relances_dues", "mandats_proposes", "comptes_rendus"))
        if total > 0:
            parts = ", ".join(f"{k}={att[k]}" for k in ("non_urgents", "relances_dues", "mandats_proposes", "comptes_rendus")
                              if att.get(k))
            sortie.append({"motif": "point", "message_ids": [], "fusionner_dans": fusion,
                           "detail": f"point de {point} : {parts}"})

    sante = etat.get("sante") or {}
    pannes = []
    if (sante.get("collecte_echecs_consecutifs") or 0) >= 3:
        pannes.append(f"collecte en échec {sante['collecte_echecs_consecutifs']} fois de suite")
    if sante.get("jeton_valide") is False:
        pannes.append("jeton invalide")
    if sante.get("signe_refuse"):
        pannes.append("signe le pont de contrôle refusé")
    if sante.get("chats_illisibles"):      # un chat (ex. le chat de notes) illisible plusieurs passes de suite
        pannes.append("chat illisible plusieurs passes de suite : " + ", ".join(sante["chats_illisibles"]))
    if pannes:
        derniere = sante.get("derniere_alerte_sante")
        if not derniere or temps.jour_local(derniere) != temps.jour_local(maintenant):
            sortie.append({"motif": "sante", "message_ids": [], "fusionner_dans": fusion,
                           "detail": ", ".join(pannes)})
    return {"reveils": sortie, "reportes": reportes}


_RE_AUTOMATE = re.compile(r"(no[-_.]?reply|do[-_.]?not[-_.]?reply|notifications?\b|newsletter|mailer-daemon|postmaster"
                          r"|bounce|\bmailing\b|\bnews@)", re.I)
JOURS_PARTICIPATION = 120


def est_automate(nom, mail):
    """Adresse ou nom d'un automate reconnu (noreply, notification, newsletter, mailer-daemon...) (pur)."""
    return bool(_RE_AUTOMATE.search(" ".join(x for x in (nom, mail) if x)))


def message_entrant_concerne(message, canal, contexte):
    """Ce message d'autrui doit-il réveiller l'assistant (motif `message_entrant`, lot N12, décision n° 11) ? (pur)

    message : emetteur, auteur_nom, auteur_mail, auteur_nature ('humain'|'machine'), destinataires [{mail, role}],
      classification (`inferenceClassification` d'un mail : 'focused'|'other'|None), mentionne_titulaire (bool).
    canal : type. contexte : adresses_titulaire (ensemble de minuscules), titulaire_participe (le titulaire a écrit dans ce canal depuis
      JOURS_PARTICIPATION jours), assistant_participe (l'assistant y a écrit depuis JOURS_PARTICIPATION jours).
    Périmètre : emetteur 'autrui' seulement ; (a) chat 1-à-1 ; (b) mail où le titulaire est destinataire direct `to` (ni copie, ni
    liste de diffusion), hors automate reconnu, hors auteur de nature machine, hors classification 'other' ; (c) groupe où
    le titulaire ou l'assistant participe, ou le titulaire est mentionné. Auteur de nature `machine` : jamais. Le chat de notes garde son motif `titulaire`."""
    if message.get("emetteur") != "autrui" or message.get("auteur_nature") == "machine":
        return False
    type_ = canal.get("type")
    if type_ == "chat_1a1":
        return not est_automate(message.get("auteur_nom"), message.get("auteur_mail"))
    if type_ == "chat_groupe":
        if est_automate(message.get("auteur_nom"), message.get("auteur_mail")):
            return False
        return (bool(contexte.get("titulaire_participe"))
                or bool(contexte.get("assistant_participe"))
                or bool(message.get("mentionne_titulaire")))
    if type_ == "conversation_mail":
        if est_automate(message.get("auteur_nom"), message.get("auteur_mail")):
            return False
        if message.get("classification") == "other":
            return False
        moi = {a.lower() for a in contexte.get("adresses_titulaire") or ()}
        return any(d.get("role") == "to" and (d.get("mail") or "").lower() in moi
                   for d in message.get("destinataires") or [])
    return False


def ligne_signe(numero, motif):
    """Signe le pont de contrôle : « réveil N : motif », 200 caractères au plus, rien d'autre."""
    return f"réveil {numero} : {motif}"[:200]


# ======================================================================
# Relances
# ======================================================================

_STATUTS_SANS_RELANCE = ("clos", "ignore", "envoye")


def echeance_relance(message, dossier, maintenant, delai_jours=2):
    """Échéance de relance (UTC ISO) d'un message en attente, ou None.

    None si le dossier est « ne jamais relancer » (ou clos/abandonné), ou le message déjà traité.
    Une échéance posée à la main (message["echeance_relance"]) prime ; sinon réception + delai_jours
    jours ouvrés (heure locale, défaut 2). `maintenant` sert de base si la réception manque.
    """
    if dossier and dossier.get("ne_jamais_relancer"):
        return None
    if dossier and dossier.get("etat") in ("clos", "abandonne"):
        return None
    if message.get("statut") in _STATUTS_SANS_RELANCE:
        return None
    if message.get("echeance_relance"):
        return message["echeance_relance"]
    return temps.ajouter_jours_ouvres(message.get("recu_le") or maintenant, delai_jours)


def relances_dues(messages, maintenant):
    """Messages dont l'échéance de relance est passée, triés par échéance. Clé optionnelle
    message["ne_jamais_relancer"] (jointe depuis le dossier) : exclu."""
    dues = []
    for m in messages:
        if m.get("ne_jamais_relancer") or m.get("statut") in _STATUTS_SANS_RELANCE:
            continue
        e = m.get("echeance_relance")
        if e and temps.analyser(e) <= temps.analyser(maintenant):
            dues.append(m)
    return sorted(dues, key=lambda m: temps.analyser(m["echeance_relance"]))


# ======================================================================
# Registre
# ======================================================================

def calculer_verdict(jugement_auto, reponse):
    """juste | a_tort_prudent | a_tort_audacieux | a_constater, d'après le jugement « auto oui/non » et la réponse du titulaire."""
    j = {"oui": "oui", "non": "non", True: "oui", False: "non"}.get(
        jugement_auto.casefold() if isinstance(jugement_auto, str) else jugement_auto)
    if reponse == "sans_suite" or j is None or reponse not in ("valide_tel_quel", "corrige", "refuse"):
        return "a_constater"
    if reponse == "valide_tel_quel":
        return "juste" if j == "oui" else "a_tort_prudent"
    return "a_tort_audacieux" if j == "oui" else "juste"


def mode_conversation(canal, derniers_messages, maintenant):
    """Un chat est « chaud » 15 min après son dernier message quand un échange est en cours.

    Échange en cours : un message du titulaire dans la fenêtre (une réponse est attendue), ou un message
    d'autrui dans un chat couvert par un mandat auto (canal["couvert_par_mandat_auto"]). Seulement
    pour les chats (chat_1a1, chat_groupe). Rend {"chaud":bool,"jusqu_a":iso|None}.
    """
    froid = {"chaud": False, "jusqu_a": None}
    if canal.get("type") not in ("chat_1a1", "chat_groupe"):
        return froid
    now = temps.analyser(maintenant)
    fenetre = []
    for m in derniers_messages or []:
        t = temps.analyser(m["recu_le"])
        if t <= now and (now - t).total_seconds() < DUREE_CHAUD_MIN * 60:
            fenetre.append((t, m))
    if not fenetre:
        return froid
    titulaire = any(m.get("de_titulaire") for _, m in fenetre)
    autrui = any(not m.get("de_titulaire") for _, m in fenetre)
    if not (titulaire or (autrui and canal.get("couvert_par_mandat_auto"))):
        return froid
    dernier = max(t for t, _ in fenetre)
    return {"chaud": True, "jusqu_a": temps.vers_utc_iso(dernier + timedelta(minutes=DUREE_CHAUD_MIN))}


def phase_compte_rendu(phase, supervision_mandat):
    """Comptes rendus des envois automatiques -> {"apres_chaque":bool,"quotidien":bool,"hebdo":bool}.

    (Écart au contrat : dict plutôt que « chaque|point|aucun ».) Phase 'adoption' (défaut si inconnue) :
    après chaque envoi ET quotidien. 'croisiere' : hebdomadaire. Le réglage du mandat prime :
    compte_rendu_chaque -> après chaque envoi seul ; compte_rendu_point -> groupé au point du jour (quotidien) ;
    aucun -> rien ; selon_phase / vide -> la phase.
    """
    if supervision_mandat == "compte_rendu_chaque":
        return {"apres_chaque": True, "quotidien": False, "hebdo": False}
    if supervision_mandat == "compte_rendu_point":
        return {"apres_chaque": False, "quotidien": True, "hebdo": False}
    if supervision_mandat == "aucun":
        return {"apres_chaque": False, "quotidien": False, "hebdo": False}
    if phase == "croisiere":
        return {"apres_chaque": False, "quotidien": False, "hebdo": True}
    return {"apres_chaque": True, "quotidien": True, "hebdo": False}
