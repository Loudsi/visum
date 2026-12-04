"""Agenda (lot N10) : règles PURES (ni base, ni réseau, ni horloge).

Demande du titulaire : « tout ce qu'on met en place pour les messages, il faut aussi que tu aies les mêmes
choses côté outils pour les agendas ». Ce module décide ; `services_agenda.py` lit et écrit la base.

- conflits entre événements (chevauchement, tout-jour, annulé, décliné, `showAs=free`, changement d'heure) ;
- décisions du titulaire sur une réunion (état courant, contradiction avec une réponse envisagée) ;
- personnes présentes marquées « direction » / « client » ;
- engagement : accepter, répondre « provisoire » ou créer un créneau engage le titulaire ; décliner ou ne pas répondre non, sauf si
  la décision enregistrée dit le contraire ;
- texte canonique d'une écriture d'agenda (c'est LUI que le pre-flight lie par sha256, commentaire joint compris) ;
- alertes du pre-flight d'agenda ; mode par défaut de l'agenda (jamais pour ce qui engage) ; blocs et liens ;
- réunion avec invités (opération `reunion`) : invités explicites normalisés et triés, hors domaine, comparaison avec
  la liste déclarée ; elle engage toujours le titulaire.

Les événements sont des dicts de la table `evenement` (heures en UTC ISO) : id, ref_evenement, ical_uid, sujet, debut, fin,
annule, reponse_titulaire, montre_comme, toute_journee, est_organisateur, bloc, type_evenement, vu_le.
"""
import json
import re
from datetime import datetime, timedelta, timezone

from .. import i18n
from . import temps

DECISIONS = ("j_y_vais", "je_n_y_vais_pas_sans_repondre", "je_decline", "je_delegue", "a_decider", "provisoire")
LIBELLES_DECISION = {
    "j_y_vais": "Le titulaire y va", "je_n_y_vais_pas_sans_repondre": "Le titulaire n'y va pas et ne répond pas",
    "je_decline": "Le titulaire décline", "je_delegue": "Le titulaire délègue", "a_decider": "à décider par le titulaire",
    "provisoire": "provisoire (peut-être)"}
# Réponses compatibles avec une décision du titulaire (`repondre`) ; vide = aucune réponse ne doit partir.
REPONSES_PERMISES = {
    "j_y_vais": {"accepter", "provisoire"}, "provisoire": {"provisoire"}, "je_decline": {"decliner"},
    "je_delegue": {"decliner"}, "je_n_y_vais_pas_sans_repondre": set(), "a_decider": set()}
OPERATIONS = ("repondre", "creer", "modifier", "supprimer", "reunion")
# une réunion est une création (POST /me/events) ; la table `envoi` garde `creer` (pas de migration), la clé de
# réservation et la ligne `ecritures.log` (`agenda-reunion`) la distinguent d'un bloc.
OPERATION_ENVOI = {"reunion": "creer"}
ROLES_INVITE = ("requis", "facultatif")
REPONSES = ("accepter", "decliner", "provisoire")
SANS_BLOC_CONFLIT = ("free", "workingElsewhere")     # showAs qui ne bloque pas le créneau
JOURNEE_QUI_BLOQUE = ("busy", "oof")                 # un tout-jour ne compte que s'il bloque vraiment (congés, absence)


# ====================================================================== heures

def parse_heure(texte, tz_defaut=None):
    """Heure donnée à la main -> UTC ISO. `2026-10-20T14:00` / `2026-10-20 14:00` (heure locale par défaut), ou avec `Z` /
    décalage (+02:00). ValueError si illisible."""
    t = (texte or "").strip().replace(" ", "T", 1)
    if not re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d(:\d\d)?(Z|[+-]\d\d:\d\d)?", t):
        raise ValueError("heure illisible « %s » (AAAA-MM-JJTHH:MM, heure locale, ou avec Z / +02:00)" % texte)
    if t.endswith("Z") or re.search(r"[+-]\d\d:\d\d$", t):
        return temps.vers_utc_iso(temps.analyser(t))
    naif = datetime.fromisoformat(t)
    if tz_defaut is None:
        return temps.vers_utc_iso(temps.localiser(naif))
    from zoneinfo import ZoneInfo
    return temps.vers_utc_iso(naif.replace(tzinfo=ZoneInfo(tz_defaut)))


def minuit_local(jour):
    """Minuit (heure locale) du `jour` (date) -> UTC ISO. Tient compte du changement d'heure."""
    return temps.vers_utc_iso(temps.localiser(datetime(jour.year, jour.month, jour.day)))


def _jour_de_borne(instant):
    """Jour d'une borne de journée entière : Graph la rend à minuit UTC (la date UTC fait foi, aussi à l'ouest de
    Greenwich) ou à minuit local (la date locale)."""
    if (instant.hour, instant.minute, instant.second) == (0, 0, 0):
        return instant.date()
    return temps.vers_local(instant).date()


def plage_journee(texte, max_jours=366):
    """`AAAA-MM-JJ` ou `AAAA-MM-JJ..AAAA-MM-JJ` (derniers jours INCLUS, heure locale) -> (début, fin) UTC ISO : minuit local du
    premier jour, minuit local du lendemain du dernier (fin EXCLUSIVE, comme Graph exige pour un événement de journée entière).
    ValueError si illisible, à l'envers ou trop longue (pur)."""
    t = (texte or "").strip()
    m = re.fullmatch(r"(\d{4}-\d\d-\d\d)(?:\.\.(\d{4}-\d\d-\d\d))?", t)
    if not m:
        raise ValueError("journée illisible « %s » (AAAA-MM-JJ ou AAAA-MM-JJ..AAAA-MM-JJ)" % texte)
    try:
        d0 = datetime.strptime(m.group(1), "%Y-%m-%d").date()
        d1 = datetime.strptime(m.group(2) or m.group(1), "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("journée illisible « %s » : date inexistante" % texte)
    if d1 < d0:
        raise ValueError("journée : le dernier jour (%s) précède le premier (%s)" % (d1, d0))
    if (d1 - d0).days + 1 > max_jours:
        raise ValueError("journée : %d jours au plus" % max_jours)
    return minuit_local(d0), minuit_local(d1 + timedelta(days=1))


def fenetre_jours(maintenant_iso, jours, decalage=0):
    """(début, fin) UTC ISO : de minuit local du jour courant (+`decalage` jours) à minuit local `jours` jours plus tard
    (arithmétique de dates, pas de 24 h : un jour de changement d'heure dure 23 ou 25 h)."""
    j0 = temps.vers_local(maintenant_iso).date() + timedelta(days=decalage)
    return minuit_local(j0), minuit_local(j0 + timedelta(days=jours))


JOURS_COLLECTE = 14             # fenêtre que lit la collecte (config `collecte.jours_agenda`)
VALIDITE_LECTURE_MIN = 5        # un événement lu à la demande n'est pas relu avant 5 minutes


def hors_fenetre_collecte(debut_iso, maintenant_iso, jours=JOURS_COLLECTE):
    """Cet événement commence-t-il au-delà de la fenêtre que lit la collecte (pur) ? La collecte ne le relit pas :
    sa ligne en base est périmée, ou absente."""
    return bool(debut_iso) and debut_iso >= fenetre_jours(maintenant_iso, jours)[1]


def a_relire(ligne, maintenant_iso, jours=JOURS_COLLECTE, validite_min=VALIDITE_LECTURE_MIN):
    """Faut-il lire cet événement dans Graph à la demande (pur) ? Oui s'il n'est pas en base, ou s'il est hors de la
    fenêtre de la collecte et n'a pas été lu depuis `validite_min` minutes. Un événement DANS la fenêtre est celui de la collecte."""
    if ligne is None:
        return True
    if not hors_fenetre_collecte(ligne.get("debut"), maintenant_iso, jours):
        return False
    vu = ligne.get("vu_le")
    return not vu or (temps.analyser(maintenant_iso) - temps.analyser(vu)).total_seconds() > validite_min * 60


def jour_de(debut_iso):
    """(début, fin) UTC ISO du jour local de cet instant (pur) : sert à relire les voisins d'un événement pour les conflits."""
    jour = temps.jour_local(debut_iso)
    return fenetre_dates(jour, jour)


def fenetre_dates(du, au):
    """`du`, `au` : dates locales AAAA-MM-JJ (au inclus) -> (début, fin) UTC ISO."""
    try:
        d0 = datetime.strptime(du, "%Y-%m-%d").date()
        d1 = datetime.strptime(au, "%Y-%m-%d").date()
    except ValueError:
        raise ValueError("dates attendues au format AAAA-MM-JJ (heure locale)")
    if d1 < d0:
        raise ValueError("--au précède --du")
    return minuit_local(d0), minuit_local(d1 + timedelta(days=1))


def bornes(ev):
    """(début, fin) en secondes (époque) d'un événement. Un tout-jour est ramené à minuit-minuit heure locale, quelle que
    soit la façon dont Graph a rendu ses bornes (00:00 UTC ou minuit local) : on prend le JOUR de chaque borne (voir `_jour_de_borne`)."""
    d, f = temps.analyser(ev["debut"]), temps.analyser(ev["fin"])
    if ev.get("toute_journee"):
        d0 = _jour_de_borne(d)
        d1 = _jour_de_borne(f)
        if d1 <= d0:
            d1 = d0 + timedelta(days=1)
        return (temps.analyser(minuit_local(d0)).timestamp(), temps.analyser(minuit_local(d1)).timestamp())
    return d.timestamp(), f.timestamp()


def vers_iso(epoch):
    return temps.vers_utc_iso(datetime.fromtimestamp(epoch, tz=timezone.utc))


# ====================================================================== conflits

def compte_pour_conflit(ev):
    """Cet événement occupe-t-il le titulaire ? Non si annulé, décliné par le titulaire, `showAs` libre (free, workingElsewhere), ou
    tout-jour qui ne bloque pas (un tout-jour est « libre » par défaut dans Outlook)."""
    if ev.get("annule") or ev.get("reponse_titulaire") == "declined":
        return False
    montre = ev.get("montre_comme")
    if montre in SANS_BLOC_CONFLIT:
        return False
    if ev.get("toute_journee") and montre not in JOURNEE_QUI_BLOQUE:
        return False
    return True


def chevauchement_minutes(a, b):
    """Minutes de chevauchement de deux événements (0 s'ils se touchent seulement). Bornes strictes."""
    a0, a1 = bornes(a)
    b0, b1 = bornes(b)
    debut, fin = max(a0, b0), min(a1, b1)
    return max(0.0, (fin - debut) / 60.0)


def conflits(evenements, liens=()):
    """Paires d'événements qui se chevauchent, parmi ceux qui comptent. `liens` : paires d'ids (bloc, invitation) à ne pas
    compter (un bloc recouvre normalement l'invitation qui le remplace). Rend [{a, b, debut, fin, minutes}] triés par début ;
    `a` commence avant `b` (à égalité, l'id le plus petit)."""
    ignorer = {frozenset(p) for p in liens}
    comptes = sorted((e for e in evenements if compte_pour_conflit(e)), key=lambda e: (bornes(e)[0], e.get("id") or 0))
    sortie = []
    for i, a in enumerate(comptes):
        a0, a1 = bornes(a)
        for b in comptes[i + 1:]:
            b0, b1 = bornes(b)
            if b0 >= a1:
                break
            if frozenset((a.get("id"), b.get("id"))) in ignorer:
                continue
            debut, fin = max(a0, b0), min(a1, b1)
            if fin > debut:
                sortie.append({"a": a, "b": b, "debut": vers_iso(debut), "fin": vers_iso(fin),
                               "minutes": int(round((fin - debut) / 60.0))})
    sortie.sort(key=lambda c: (c["debut"], c["a"].get("id") or 0, c["b"].get("id") or 0))
    return sortie


def evenements_vivants(evenements, ancre_vu_le, fin_fenetre=None):
    """Écarte les événements qui ont DISPARU de l'agenda (supprimés côté Microsoft 365 : la collecte ne supprime rien en
    base). `ancre_vu_le` : la dernière lecture de l'agenda (max de `vu_le`). Un événement du jour de l'ancre ou d'après qui
    n'a pas été revu à cette lecture a disparu ; avant toute lecture (ancre vide), tout est tenu pour vivant. Les événements
    d'avant le jour de l'ancre ne sont plus relus (hors fenêtre) : conservés tels quels. `fin_fenetre` : ceux qui
    commencent AU-DELÀ de la fenêtre de la collecte ne sont lus qu'à la demande : conservés aussi (leur disparition ne se voit pas)."""
    if not ancre_vu_le:
        return list(evenements)
    jour = minuit_local(temps.vers_local(ancre_vu_le).date())
    marge = temps.vers_utc_iso(temps.analyser(ancre_vu_le) - timedelta(minutes=10))
    return [e for e in evenements if (fin_fenetre and e["debut"] >= fin_fenetre) or e["debut"] < jour
            or (e.get("vu_le") and e["vu_le"] >= marge)]


def chevauchements_avec(candidat, autres):
    """Événements de `autres` (qui comptent) qui chevauchent `candidat` : [{evenement, minutes}] — sert aux conflits qu'une
    action engagerait (accepter, créer, déplacer) ou lèverait (décliner, supprimer)."""
    sortie = []
    for e in autres:
        if e.get("id") == candidat.get("id") or not compte_pour_conflit(e):
            continue
        m = chevauchement_minutes(candidat, e)
        if m > 0:
            sortie.append({"evenement": e, "minutes": int(round(m))})
    sortie.sort(key=lambda x: (bornes(x["evenement"])[0], x["evenement"].get("id") or 0))
    return sortie


# ====================================================================== décisions

def cle_decision(ev, serie=None):
    """Clé de la décision : la série (`serie:<ical_uid>`) par défaut, l'occurrence (`evt:<ref_evenement>`) si l'événement est
    une occurrence/exception d'une série et que `serie` n'est pas demandé (ou s'il n'a pas d'ical_uid)."""
    uid = ev.get("ical_uid")
    occurrence = ev.get("type_evenement") in ("occurrence", "exception")
    if uid and (serie or not occurrence):
        return "serie:%s" % uid
    if serie and not uid:
        raise ValueError("cet événement n'a pas d'ical_uid : pas de décision de série possible")
    return "evt:%s" % ev["ref_evenement"]


def cles_possibles(ev):
    """Clés qui peuvent porter une décision sur cet événement, de la plus précise à la plus large."""
    cles = ["evt:%s" % ev["ref_evenement"]]
    if ev.get("ical_uid"):
        cles.append("serie:%s" % ev["ical_uid"])
    return cles


def decision_courante(ev, decisions):
    """Décision en cours (valide_au vide) qui s'applique à l'événement : l'occurrence d'abord, puis la série. None sinon."""
    en_cours = [d for d in decisions if not d.get("valide_au")]
    for cle in cles_possibles(ev):
        for d in sorted((x for x in en_cours if x["cle"] == cle), key=lambda x: x["id"], reverse=True):
            return d
    return None


def decision_du_titulaire(decision):
    """La décision n'engage l'outil que si le titulaire l'a dite (avec parole) ; une note de l'assistant est informative."""
    return decision if decision and decision.get("source") == "dit_titulaire" else None


def contradiction(operation, reponse, decision):
    """Texte du refus si l'opération contredit une décision DITE par le titulaire, sinon None. Seule `repondre` est concernée : une
    réponse à une invitation ne part pas contre ce que le titulaire a décidé (y compris « ne pas répondre »)."""
    d = decision_du_titulaire(decision)
    if not d or operation != "repondre":
        return None
    permises = REPONSES_PERMISES.get(d["decision"], set())
    if reponse in permises:
        return None
    attendu = ("aucune réponse ne doit partir" if not permises
               else "réponse attendue : %s" % " ou ".join(sorted(permises)))
    return ("Le titulaire a décidé « %s »%s (%s) : répondre « %s » la contredit ; %s"
            % (LIBELLES_DECISION[d["decision"]], " — %s" % d["raison"] if d.get("raison") else "",
               "décision #%s" % d["id"], reponse, attendu))


def engagement_requis(operation, reponse=None, decision=None, champs=None):
    """{"requis": "oui"|"non", "raison": texte}. Accepter, répondre « provisoire » ou créer une réunion engage le titulaire ;
    décliner et ne pas répondre non, SAUF si la décision du titulaire dit le contraire (décliner alors qu'il y va) ; supprimer un
    bloc non ; modifier un bloc oui seulement si l'horaire ou l'occupation change."""
    d = decision_du_titulaire(decision)
    if operation == "repondre":
        if reponse in ("accepter", "provisoire"):
            return {"requis": "oui", "raison": i18n.t("agenda.eng_accepter")}
        if reponse == "decliner" and d and d["decision"] == "j_y_vais":
            return {"requis": "oui", "raison": i18n.t("agenda.eng_decliner_decide")}
        return {"requis": "non", "raison": i18n.t("agenda.eng_decliner")}
    if operation == "creer":
        montre = (champs or {}).get("montre_comme")
        visible = {"free": i18n.t("agenda.visible_libre"), "tentative": i18n.t("agenda.visible_provisoire")}.get(
            montre if isinstance(montre, str) else "busy", i18n.t("agenda.visible_occupe"))
        return {"requis": "oui", "raison": i18n.t("agenda.eng_creer", visible=visible)}
    if operation == "reunion":
        n = len((champs or {}).get("invites") or [])
        qui = "%d" % n if n else "attendees"
        return {"requis": "oui", "raison": i18n.t("agenda.eng_reunion", invites=qui)}
    if operation == "modifier":
        if set(champs or {}) & {"debut", "fin", "montre_comme"}:
            return {"requis": "oui", "raison": i18n.t("agenda.eng_modifier_horaire")}
        return {"requis": "non", "raison": i18n.t("agenda.eng_modifier_sans_effet")}
    if operation == "supprimer":
        return {"requis": "non", "raison": i18n.t("agenda.eng_retirer_bloc")}
    raise ValueError("opération inconnue « %s »" % operation)


# ====================================================================== personnes présentes

_RE_CLIENT = re.compile(r"(?i)\bclients?\b")
_RE_DIRECTION = re.compile(r"(?i)\bdirecteur|\bdirectrice|\bchief\b|\bmanaging director\b|\bdsi\b|\brssi\b|\bPDG\b|\bDG\b")
_ATTRIBUTS_CLIENT = ("lien_titulaire", "relation", "fonction", "organisation")


def etiquettes_personne(categorie, faits):
    """Étiquettes d'une personne présente : « direction » (catégorie `direction`, fait `posture_direction`, sinon fonction de
    direction), « client » (un fait lien_titulaire / relation / fonction / organisation parle de client), « externe » (catégorie).
    `faits` : {attribut: valeur}. Indices, jamais une preuve : l'étiquette dit d'où elle vient."""
    faits = faits or {}
    etiquettes = []
    if categorie == "direction" or faits.get("posture_direction"):
        etiquettes.append("direction")
    elif _RE_DIRECTION.search(faits.get("fonction") or ""):
        etiquettes.append("direction (d'après la fonction)")
    if any(_RE_CLIENT.search(faits.get(a) or "") for a in _ATTRIBUTS_CLIENT):
        etiquettes.append("client")
    if categorie == "externe":
        etiquettes.append("externe")
    return etiquettes


def importantes(personnes):
    """Les présents qui comptent pour une décision : direction ou client (hors le titulaire)."""
    return [p for p in personnes if not p.get("est_titulaire")
            and any(e.startswith("direction") or e == "client" for e in p.get("etiquettes") or [])]


# ====================================================================== écriture : texte canonique, mode, alertes

def texte_operation(operation, ref_evenement=None, reponse=None, commentaire=None, envoyer_reponse=True, champs=None):
    """Texte canonique d'une écriture d'agenda : celui que `preflight confirmer` lie par sha256 et que la commande d'écriture
    recalcule. Il contient l'opération, l'événement visé et TOUT ce qui part (commentaire, horaires…) : changer un mot ou une
    heure change l'empreinte."""
    if operation not in OPERATIONS:
        raise ValueError("opération inconnue « %s »" % operation)
    corps = {"operation": operation, "evenement": ref_evenement}
    if operation == "repondre":
        if reponse not in REPONSES:
            raise ValueError("réponse inconnue « %s » (%s)" % (reponse, "|".join(REPONSES)))
        corps.update({"reponse": reponse, "envoyer_reponse": bool(envoyer_reponse),
                      "commentaire": (commentaire or "").strip()})
    elif operation in ("creer", "modifier"):
        corps["champs"] = {k: champs[k] for k in sorted(champs or {}) if champs[k] is not None}
    elif operation == "reunion":
        c = dict(champs or {})
        invites = trier_invites(c.get("invites") or [])
        if not invites:
            raise ValueError("une réunion sans invité n'en est pas une : `agenda creer` pose un bloc")
        c["invites"] = invites
        c["teams"] = bool(c.get("teams"))
        corps["champs"] = {k: c[k] for k in sorted(c) if c[k] is not None}
    return "agenda:" + json.dumps(corps, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def lire_texte_operation(texte):
    """Inverse (pour afficher/contrôler) : dict de l'opération, ou None si le texte n'est pas canonique."""
    if not (texte or "").startswith("agenda:"):
        return None
    try:
        return json.loads(texte[len("agenda:"):])
    except ValueError:
        return None


def cle_reservation(operation, ref_evenement, texte):
    """Clé unique d'une écriture d'agenda en cours : l'événement visé, ou l'empreinte du texte pour une création."""
    import hashlib
    if ref_evenement:
        return "%s:%s" % (operation, ref_evenement)
    return "%s:%s" % (operation, hashlib.sha256(texte.encode("utf-8")).hexdigest()[:24])


def operation_envoi(operation):
    """Valeur de `envoi.operation` en base pour cette opération (une réunion est une création)."""
    return OPERATION_ENVOI.get(operation, operation)


def mode_agenda(mode, engagement):
    """Mode d'envoi pour l'agenda (pur). Aucune règle de la matrice ne s'applique (`regle_mode_id` vide) : **jamais** pour ce qui
    engage le titulaire, `proposition` (parole du titulaire) pour le reste. Une règle posée par mandat (canal agenda) prime."""
    mode = dict(mode, explication=list(mode.get("explication") or []))
    if mode.get("regle_mode_id") is None:
        mode["envoi"] = "jamais" if engagement == "oui" else "proposition"
        mode["explication"].append(i18n.t("agenda.mode_defaut", mode=mode["envoi"]))
    return mode


def alertes(operation, reponse, ev, presents, engages, leves, decision, engagement, lien=None, autres_liens=(), invites=None,
            hors_domaine=None, teams=True):
    """Alertes du pre-flight d'agenda -> (alertes, a_demander). alerte : {code, gravite: bloquant|attention|info, texte}.
    ev : l'événement visé (None pour une création) ; presents : [{nom, role, reponse, etiquettes, est_titulaire, organisateur}] ;
    engages / leves : [{evenement, minutes}] ; decision : la décision en cours ou None ; lien : bloc lié à l'invitation."""
    al, demander = [], []

    def a(code, gravite, texte):
        al.append({"code": code, "gravite": gravite, "texte": texte})

    decrire = lambda c: "« %s » (%s, %d min)" % (c["evenement"].get("sujet") or "sans titre",
                                                  temps.heure_courte(c["evenement"]["debut"]), c["minutes"])
    if ev is not None and ev.get("annule"):
        a("evenement_annule", "bloquant", "l'événement est annulé : rien à faire dessus")
    if operation == "repondre" and ev is not None:
        if ev.get("est_organisateur"):
            a("titulaire_organisateur", "bloquant", "Le titulaire est l'organisateur : il ne répond pas à sa propre réunion")
        elif ev.get("bloc"):
            a("evenement_bloc", "bloquant", "c'est un bloc de l'assistant, pas une invitation")
    if operation in ("modifier", "supprimer") and ev is not None and not ev.get("bloc"):
        a("pas_un_bloc", "bloquant", "seuls les blocs posés par l'assistant se modifient ou se retirent ; une réunion "
                                      "d'autrui se décline (repondre --reponse decliner)")
    contra = contradiction(operation, reponse, decision)
    if contra:
        a("decision_contraire", "bloquant", contra)
    elif decision and operation == "repondre":
        a("decision_en_cours", "info", "décision en cours #%s : %s (%s)%s" % (
            decision["id"], LIBELLES_DECISION[decision["decision"]], decision["source"],
            "" if decision["source"] == "dit_titulaire" else " — note de l'assistant, pas une décision du titulaire"))
    if engagement["requis"] == "oui":
        a("engagement", "attention", "ENGAGE LE TITULAIRE : %s ; `--engagement oui` n'est accepté que sous un mandat qui le porte" %
          engagement["raison"])
    if operation == "reunion":
        a("convocation", "attention", "CONVOQUE au nom du titulaire (l'invitation part à chacun dès la création) : " + " ; ".join(
            "%s (%s)" % (i["adresse"], i["role"]) for i in invites or []))
        if hors_domaine:
            a("invites_hors_domaine", "attention", "invité(s) HORS du domaine du titulaire, à confirmer (pas un blocage) : "
              + ", ".join(i["adresse"] for i in hors_domaine))
        if not teams:
            a("sans_lien_teams", "info", "réunion SANS lien Teams (--sans-teams) : donner un lieu")
    imp = importantes(presents)
    if imp:
        a("personnes_importantes", "attention", "présents à noter : " + " ; ".join(
            "%s (%s)" % (p["nom"], ", ".join(p["etiquettes"])) for p in imp))
    if engages:
        a("conflit_engage", "attention", "cette action engagerait un chevauchement avec : " + " ; ".join(decrire(c) for c in engages))
        if not decision_du_titulaire(decision):
            demander.append("Conflit avec %s : quelle décision du titulaire (j'y vais / je décline / je délègue / je n'y vais pas "
                            "sans répondre) ?" % ", ".join(decrire(c) for c in engages))
    if leves:
        a("conflit_leve", "info", "cette action lèverait le chevauchement avec : " + " ; ".join(decrire(c) for c in leves))
    if lien:
        a("bloc_lie", "info", "le bloc #%s « %s » est relié à cette invitation (à proposer au retrait une fois l'invitation "
                              "acceptée)" % (lien["id"], lien.get("sujet") or "sans titre"))
    if operation == "supprimer" and autres_liens:
        a("bloc_lie_a_invitation", "info", "ce bloc est relié à l'invitation " + ", ".join(
            "#%s « %s » (%s)" % (i["id"], i.get("sujet") or "sans titre", i.get("reponse_titulaire") or "?") for i in autres_liens)
          + " : vérifier qu'elle est acceptée avant de retirer le bloc (sinon le créneau serait libre)")
    ordre = {"bloquant": 0, "attention": 1, "info": 2}
    al.sort(key=lambda x: ordre[x["gravite"]])
    return al, demander


# ====================================================================== réunion avec invités

def trier_invites(invites):
    """Invités en ordre canonique (requis puis facultatifs, adresse) : l'ordre des options ne change pas l'empreinte."""
    return sorted(({"adresse": i["adresse"], "role": i["role"]} for i in invites),
                  key=lambda i: (ROLES_INVITE.index(i["role"]) if i["role"] in ROLES_INVITE else 9, i["adresse"]))


def invites_reunion(requis, facultatifs, moi=()):
    """Participants EXPLICITES d'une réunion (comme les destinataires d'un mail, lot N19 : jamais déduits) ->
    {"invites": [{adresse, role}], "erreurs": [...], "retires": [...]}. Adresses normalisées, sans doublon (requis l'emporte),
    le titulaire n'est jamais invité à sa propre réunion, au moins un invité."""
    from . import mail as mp
    mes = {m.strip().lower() for m in ([moi] if isinstance(moi, str) else (moi or [])) if m}
    erreurs, retires, vus, sortie = [], [], {}, []
    for role, liste in (("requis", requis), ("facultatif", facultatifs)):
        for brute in liste or []:
            a = mp.normaliser_adresse(brute)
            if a is None:
                erreurs.append("adresse illisible : %r" % (brute,))
                continue
            if a in mes:
                retires.append("%s retiré : le titulaire organise, il n'est pas invité" % a)
                continue
            if a in vus:
                if vus[a] != role:
                    retires.append("%s déjà invité (%s) : gardé %s" % (a, vus[a], vus[a]))
                continue
            vus[a] = role
            sortie.append({"adresse": a, "role": role})
    if not sortie and not erreurs:
        erreurs.append("au moins un invité explicite (--invite adresse ou personne) : une réunion sans invité est un bloc "
                       "(`agenda creer`)")
    return {"invites": trier_invites(sortie), "erreurs": erreurs, "retires": retires}


def domaines_de(adresses):
    """Domaines des adresses du titulaire (alias compris) ; les illisibles sont ignorées."""
    from . import mail as mp
    return {d for d in (mp.domaine(a) for a in adresses or []) if d}


def invites_hors_domaine(invites, domaines_titulaire):
    """Invités hors des domaines du titulaire : AVERTISSEMENT à confirmer, jamais un blocage. Domaines inconnus : tous."""
    from . import mail as mp
    doms = {d.strip().lower().lstrip("@") for d in domaines_titulaire or [] if d}
    return [i for i in invites if not doms or mp.domaine(i["adresse"]) not in doms]


def comparer_invites(declares, donnes):
    """Liste déclarée au pre-flight contre celle donnée ensuite -> {"ok", "en_trop", "manquants"} ; un rôle changé compte."""
    cle = lambda i: (i["adresse"], i["role"])
    d, g = {cle(i) for i in declares or []}, {cle(i) for i in donnes or []}
    en_trop = [i for i in trier_invites(donnes or []) if cle(i) not in d]
    manquants = [i for i in trier_invites(declares or []) if cle(i) not in g]
    return {"ok": not en_trop and not manquants, "en_trop": en_trop, "manquants": manquants}


# ====================================================================== blocs

def bloc_a_proposer_au_retrait(lien, invitation, bloc):
    """Un bloc relié à son invitation officielle est « à proposer au retrait » : lien non encore proposé, bloc toujours là,
    invitation non annulée. Rend (vrai/faux, remarque)."""
    if lien.get("retire_le") or bloc.get("annule"):
        return False, "bloc déjà retiré"
    if lien.get("retrait_propose_le"):
        return False, "retrait déjà proposé au titulaire"
    if invitation.get("annule"):
        return False, "l'invitation est annulée : garder le bloc"
    if invitation.get("reponse_titulaire") in ("accepted", "tentativelyAccepted", "organizer"):
        return True, "l'invitation officielle est acceptée : le bloc fait doublon"
    return True, "invitation pas encore acceptée (%s) : proposer le retrait au titulaire, qui décide" % (
        invitation.get("reponse_titulaire") or "?")


minuit_paris = minuit_local      # alias de rétrocompatibilité
