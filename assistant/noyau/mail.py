"""Mails écrits par l'outil (lot N19) : règles PURES (ni base, ni réseau, ni disque, ni horloge).

Trois opérations : `transferer` (un mail reçu, avec un texte d'introduction), `repondre` (réponse par mail, objet
modifiable) et `creer` (un nouveau mail). Règle du titulaire : sur proposition validée par
le titulaire (ou sa parole vérifiée) l'outil écrit à qui il faut ; SEUL le mode automatique garde ses limites (aucun mandat
n'ouvre l'envoi automatique d'un mail). Prudence extrême sur les destinataires :

- seuls les destinataires `to` / `cc` DÉCLARÉS au pre-flight reçoivent le mail ; jamais ceux du mail d'origine, jamais de
  copie cachée (`bcc` vide, toujours posé explicitement) ;
- le brouillon créé chez Graph est RELU avant l'envoi et comparé à la déclaration (`comparer_destinataires`,
  `comparer_pieces`) : tout écart = aucun envoi ;
- une liste noire configurable (`[mail] jamais_ecrire`) est un refus dur.
"""
import hashlib
import ntpath
import os
import posixpath
import re

from .. import i18n, plateforme

OPERATIONS = ("transferer", "repondre", "creer")
TYPES_JOURNAL = {"transferer": "mail-transfert", "repondre": "mail-reponse", "creer": "mail-nouveau"}

PIECE_DIRECTE_MAX = 3 * 1024 * 1024  # au plus : fileAttachment en un seul POST ; au-delà, session d'envoi
PIECE_MAX = 150 * 1024 * 1024        # octets par pièce : la limite de Microsoft Graph pour une session d'envoi ; au-delà : « à joindre à la main »
PIECES_TOTAL_MAX = 150 * 1024 * 1024  # octets au total pour les pièces ajoutées par l'outil
PIECES_TOTAL_AVERTIR = 20 * 1024 * 1024  # au-delà : avertissement au pre-flight (pas un refus)
MORCEAU = 12 * 327680                # 3 932 160 octets : multiple de 320 Kio exigé par Graph, sous les 4 Mo conseillés
EXTENSIONS_INTERDITES_DEFAUT = ("exe", "bat", "cmd", "com", "scr", "msi", "ps1", "vbs", "jar", "dll", "lnk", "apk")
# dossiers (relatifs à $HOME) dont aucun fichier ne se joint : secrets, jetons, base et sauvegardes
DOSSIERS_INTERDITS = (".config", ".ssh", ".gnupg", ".local/state/m365", ".local/state/assistant")
# , Windows : %APPDATA% entier (comme ~/.config : configuration M365, jeton, assistant.ini, et les secrets des
# autres logiciels), l'état sous %LOCALAPPDATA% (base, sauvegardes, pièces, ecritures.log), .ssh, .gnupg, .config
DOSSIERS_INTERDITS_WINDOWS = ("AppData/Roaming", "AppData/Local/assistant", "AppData/Local/m365", ".config", ".ssh", ".gnupg")
# dossiers interdits aussi comme préfixe de nom (`m365*` : m365, m365-watch…, comme ~/.local/state/m365*/ dans AGENTS.md)
_PREFIXES_INTERDITS = (".local/state/m365", "AppData/Local/m365")
_NOM_SUSPECT = re.compile(r"(?i)(token|\.env\b|^\.env|id_rsa|id_ed25519|credential|\.key$|\.pem$|\.p12$|\.pfx$)")
_ADRESSE = re.compile(r"^[^@\s<>,;\"']+@[^@\s<>,;\"']+\.[^@\s<>,;\"']+$")


# ====================================================================== adresses et destinataires

def normaliser_adresse(adresse):
    """Adresse en minuscules sans espaces ; None si ce n'est pas une adresse plausible."""
    a = (adresse or "").strip().lower()
    return a if _ADRESSE.match(a) else None


def _liste(adresses):
    """Adresses normalisées, sans doublon, ordre conservé. Une adresse illisible lève ValueError."""
    sortie = []
    for brute in adresses or []:
        a = normaliser_adresse(brute)
        if a is None:
            raise ValueError("adresse illisible : %r" % (brute,))
        if a not in sortie:
            sortie.append(a)
    return sortie


def calculer_destinataires(operation, original, to, cc, moi):
    """Destinataires EXACTS d'un mail -> {"to","cc","bcc":[],"erreurs":[…],"retires":[…]}.

    original : le mail d'origine ({"auteur_mail","de_titulaire"}) ou None ; moi : adresse(s) du titulaire.
    - jamais les autres destinataires du mail d'origine, jamais de copie cachée ;
    - `repondre` sans `to` : l'expéditeur d'origine (sauf s'il est le titulaire : `--to` obligatoire) ;
    - `transferer` et `creer` : `to` obligatoire ;
    - l'adresse du titulaire n'est jamais ajoutée en copie (retirée de `cc`, signalée dans `retires`) ;
    - une adresse en `to` et en `cc` n'est gardée qu'en `to`."""
    erreurs, retires = [], []
    if operation not in OPERATIONS:
        return {"to": [], "cc": [], "bcc": [], "erreurs": ["opération inconnue %r" % operation], "retires": []}
    mes = {m.strip().lower() for m in ([moi] if isinstance(moi, str) else (moi or [])) if m}
    try:
        a_to, a_cc = _liste(to), _liste(cc)
    except ValueError as e:
        return {"to": [], "cc": [], "bcc": [], "erreurs": [str(e)], "retires": []}
    if operation == "repondre" and not a_to:
        origine = normaliser_adresse((original or {}).get("auteur_mail"))
        if not origine or (original or {}).get("de_titulaire") or origine in mes:
            erreurs.append("réponse sans --to : l'expéditeur d'origine n'est pas un destinataire possible (mail du titulaire ou "
                           "adresse inconnue) : donner --to explicitement")
        else:
            a_to = [origine]
    if not a_to and not erreurs:
        erreurs.append("--to obligatoire : au moins un destinataire explicite")
    for a in list(a_cc):
        if a in mes:
            a_cc.remove(a)
            retires.append("%s retiré de la copie (l'adresse du titulaire n'est jamais ajoutée en copie)" % a)
        elif a in a_to:
            a_cc.remove(a)
            retires.append("%s déjà en destinataire principal : retiré de la copie" % a)
    return {"to": a_to, "cc": a_cc, "bcc": [], "erreurs": erreurs, "retires": retires}


def domaine(adresse):
    a = normaliser_adresse(adresse)
    return a.rsplit("@", 1)[1] if a else None


def alertes_domaine(destinataires, domaine_titulaire):
    """Destinataires HORS du domaine du titulaire -> [{"adresse","role"}] (AVERTISSEMENT au pre-flight, jamais un blocage).
    `domaine_titulaire` inconnu (None) : tous sont signalés."""
    d = (domaine_titulaire or "").strip().lower().lstrip("@")
    sortie = []
    for role in ("to", "cc", "bcc"):
        for a in destinataires.get(role) or []:
            if not d or domaine(a) != d:
                sortie.append({"adresse": a, "role": role})
    return sortie


def liste_noire(destinataires, motifs):
    """Destinataires présents dans la liste noire `[mail] jamais_ecrire` -> [{"adresse","motif"}]. Un motif est une
    adresse exacte ou un domaine (`@fournisseur.example`, `fournisseur.example` : ce domaine et ses sous-domaines)."""
    motifs = [m.strip().lower() for m in motifs if m and m.strip()]
    trouves = []
    for role in ("to", "cc", "bcc"):
        for a in destinataires.get(role) or []:
            for m in motifs:
                if "@" in m.lstrip("@"):
                    ok = a == m
                else:
                    dom = m.lstrip("@")
                    d = domaine(a) or ""
                    ok = d == dom or d.endswith("." + dom)
                if ok:
                    trouves.append({"adresse": a, "motif": m})
                    break
    return trouves


def lire_liste_noire(texte):
    """Valeur de `[mail] jamais_ecrire` (séparateurs virgule, point-virgule, espaces) -> liste de motifs."""
    return [m for m in re.split(r"[,;\s]+", (texte or "").strip().lower()) if m]


def refus_liste_noire(trouves):
    return [{"code": "destinataire_interdit", "regle": "[mail] jamais_ecrire (liste noire de sécurité)",
             "raison": "%s figure dans la liste noire (%s) : refus dur, aucun mail ne part à cette adresse"
                       % (t["adresse"], t["motif"])} for t in trouves]


def comparer_destinataires(attendus, reels):
    """Compare la liste déclarée et le brouillon relu, rôle par rôle (adresses normalisées, casse et doublons ignorés).
    -> {"ok": bool, "ecarts": {role: {"en_trop":[…], "manquants":[…]}}}. Une adresse en copie cachée non déclarée est « en trop »
    dans `bcc`. Une adresse illisible dans le brouillon est comparée telle quelle (minuscules) : elle est « en trop »."""
    def ens(liste):
        return {(normaliser_adresse(a) or str(a).strip().lower()) for a in liste or []}
    ecarts = {}
    for role in ("to", "cc", "bcc"):
        a, r = ens((attendus or {}).get(role)), ens((reels or {}).get(role))
        if a != r:
            ecarts[role] = {"en_trop": sorted(r - a), "manquants": sorted(a - r)}
    return {"ok": not ecarts, "ecarts": ecarts}


def libelle_ecart(attendus, reels):
    """Les deux listes, lisibles (pour le refus `destinataires_ecart`)."""
    def f(d):
        return "to=%s cc=%s bcc=%s" % tuple(",".join(sorted((d or {}).get(r) or [])) or "-" for r in ("to", "cc", "bcc"))
    return "déclarés : %s ; brouillon relu : %s" % (f(attendus), f(reels))


# ====================================================================== pièces jointes

def nom_suspect(nom):
    return bool(_NOM_SUSPECT.search(nom or ""))


def dossiers_interdits(systeme=None):
    return DOSSIERS_INTERDITS_WINDOWS if plateforme.systeme(systeme) == plateforme.WINDOWS else DOSSIERS_INTERDITS


def sous_dossier_interdit(chemin_absolu, home, systeme=None):
    """Le dossier interdit (relatif à `home`) qui contient `chemin_absolu`, ou None (pur, sur les chaînes).

    `systeme` (défaut : le système réel ; simulable) : Linux compare à la casse près (comme avant) ; macOS (APFS) et Windows
    sans la casse, Windows avec ses séparateurs."""
    s = plateforme.systeme(systeme)
    chemins = ntpath if s == plateforme.WINDOWS else posixpath
    if s == plateforme.LINUX:
        def norm(x):
            return chemins.normpath(x)
    else:
        def norm(x):
            return chemins.normcase(chemins.normpath(x)).lower()
    c = norm(chemin_absolu)
    for d in dossiers_interdits(s):
        base = norm(chemins.join(home, d))
        if c == base or c.startswith(base + chemins.sep) or (d in _PREFIXES_INTERDITS and c.startswith(base)):
            return d
    return None


def extension(nom):
    return os.path.splitext(nom or "")[1].lstrip(".").lower()


def lire_extensions(texte):
    """Valeur de `[mail] extensions_interdites` -> liste (vide ou absente : le défaut codé)."""
    liste = [e.lstrip(".*") for e in re.split(r"[,;\s]+", (texte or "").strip().lower()) if e.strip(".*")]
    return liste or list(EXTENSIONS_INTERDITES_DEFAUT)


def controler_piece(info, home, extensions_interdites, systeme=None):
    """Refus (liste de dicts `piece_interdite`) d'UNE pièce locale. info : {"chemin" (donné), "reel" (chemin résolu),
    "nom", "taille", "existe", "est_fichier", "est_lien"}."""
    def refus(raison):
        return {"code": "piece_interdite", "regle": "pièces jointes",
                "raison": "%s : %s" % (info.get("chemin"), raison)}
    r = []
    if not info.get("existe"):
        return [refus("fichier introuvable")]
    if info.get("est_lien"):
        r.append(refus("lien symbolique refusé (donner le chemin réel du fichier)"))
    if not info.get("est_fichier"):
        r.append(refus("ce n'est pas un fichier régulier (répertoire, périphérique…)"))
    for chemin in {info.get("chemin"), info.get("reel")} - {None}:
        d = sous_dossier_interdit(chemin, home, systeme)
        if d:
            r.append(refus("sous ~/%s (secrets, jetons, base) : jamais joint" % d))
            break
    if nom_suspect(info.get("nom")):
        r.append(refus("le nom évoque un secret (token, .env, clé, certificat, identifiants)"))
    if extension(info.get("nom")) in set(extensions_interdites):
        r.append(refus("extension .%s interdite ([mail] extensions_interdites)" % extension(info.get("nom"))))
    if (info.get("taille") or 0) > PIECE_MAX:
        r.append(refus("trop gros (%d Mo > %d Mo) : à joindre à la main" % (info["taille"] // (1024 * 1024),
                                                                          PIECE_MAX // (1024 * 1024))))
    if (info.get("taille") or 0) == 0:
        r.append(refus("fichier vide"))
    return r


def controler_total_pieces(tailles):
    if sum(tailles) > PIECES_TOTAL_MAX:
        return [{"code": "piece_interdite", "regle": "pièces jointes",
                 "raison": "total des pièces trop gros (%d Mo > %d Mo) : à joindre à la main"
                           % (sum(tailles) // (1024 * 1024), PIECES_TOTAL_MAX // (1024 * 1024))}]
    return []


def par_session(taille):
    """Une pièce de cette taille se joint-elle par session d'envoi (et non en un seul POST) ? (pur)"""
    return taille > PIECE_DIRECTE_MAX


def morceaux(taille, morceau=MORCEAU):
    """Découpage d'une pièce en plages d'octets [(debut, fin)] INCLUSIVES, pour les `Content-Range` d'une session (pur)."""
    if taille <= 0:
        return []
    return [(d, min(d + morceau, taille) - 1) for d in range(0, taille, morceau)]


def avertissement_total(tailles):
    """Avertissement (texte) quand le total des pièces dépasse `PIECES_TOTAL_AVERTIR`, sinon None (pur)."""
    total = sum(tailles)
    if total <= PIECES_TOTAL_AVERTIR:
        return None
    return ("PIÈCES : %d Mo au total (au-delà de %d Mo) — la limite d'envoi du tenant (souvent 25 à 35 Mo) ou la boîte du "
            "destinataire peuvent refuser le mail ; un refus avant l'envoi ne laisse rien partir"
            % (total // (1024 * 1024), PIECES_TOTAL_AVERTIR // (1024 * 1024)))


def sha256_octets(octets):
    return hashlib.sha256(octets).hexdigest()


def signature_pieces(pieces):
    """Empreinte stable des pièces locales : [(nom, taille, sha256)] triés."""
    return sorted((p["nom"], int(p["taille"]), p["sha256"]) for p in pieces or [])


def comparer_pieces_fichiers(declarees, actuelles):
    """Pièces confirmées contre pièces lues au moment de l'envoi -> liste d'écarts lisibles (vide = identiques). Même
    nom et même taille mais contenu différent (sha256) = écart."""
    a, b = signature_pieces(declarees), signature_pieces(actuelles)
    if a == b:
        return []
    noms_a, noms_b = {x[0] for x in a}, {x[0] for x in b}
    ecarts = ["pièce ajoutée : %s" % n for n in sorted(noms_b - noms_a)] + \
             ["pièce retirée : %s" % n for n in sorted(noms_a - noms_b)]
    for x in a:
        for y in b:
            if x[0] == y[0] and x != y:
                ecarts.append("pièce modifiée depuis la confirmation : %s" % x[0])
    return ecarts or ["liste de pièces différente"]


def tailles_compatibles(attendue, reelle):
    """Graph rend la taille d'une pièce avec un léger surcoût (en-têtes, encodage) : tolérance de 10 % + 2 Ko."""
    return abs((reelle or 0) - (attendue or 0)) <= 2048 + 0.10 * (attendue or 0)


def comparer_pieces(attendues, reelles):
    """Pièces du brouillon relu contre les pièces annoncées. attendues / reelles : [{"nom","taille"}] (hors images
    « inline » des signatures). -> {"ok": bool, "ecarts": [str]}. Noms comparés comme multiensemble (un doublon compte),
    tailles à la tolérance de `tailles_compatibles`."""
    restantes = list(reelles or [])
    ecarts = []
    for a in attendues or []:
        trouve = next((r for r in restantes if r.get("nom") == a.get("nom")), None)
        if trouve is None:
            ecarts.append("pièce manquante dans le brouillon : %s" % a.get("nom"))
            continue
        restantes.remove(trouve)
        if not tailles_compatibles(a.get("taille"), trouve.get("taille")):
            ecarts.append("taille différente pour %s (annoncée %s, brouillon %s)" % (a.get("nom"), a.get("taille"),
                                                                                    trouve.get("taille")))
    for r in restantes:
        ecarts.append("pièce en trop dans le brouillon : %s" % r.get("nom"))
    return {"ok": not ecarts, "ecarts": ecarts}


# ====================================================================== liaison à la confirmation

def hash_mail(objet, destinataires, pieces):
    """Empreinte liée à la confirmation : objet + to/cc (+ bcc vide) + pièces (nom, taille, sha256)."""
    brut = "\n".join(["objet=" + (objet or ""),
                      "to=" + ",".join(sorted(destinataires.get("to") or [])),
                      "cc=" + ",".join(sorted(destinataires.get("cc") or [])),
                      "bcc=" + ",".join(sorted(destinataires.get("bcc") or []))] +
                     ["piece=%s|%d|%s" % t for t in signature_pieces(pieces)])
    return hashlib.sha256(brut.encode("utf-8")).hexdigest()


def verifier_liaison(preflight, operation, objet, destinataires, pieces):
    """Refus (liste) quand l'objet, les listes to/cc ou les pièces de l'envoi ne sont pas ceux de la confirmation.
    preflight : ligne décodée avec `mail_operation`, `destinataires_mail` ({to,cc,bcc}), `objet_confirme`,
    `pieces_jointes` (liste), `mail_sha256`."""
    refus = []
    if not preflight or not preflight.get("mail_operation"):
        return [{"code": "preflight_pas_mail", "regle": "pre-flight",
                 "raison": i18n.t("mail.preflight_non_mail")}]
    if preflight["mail_operation"] != operation:
        refus.append({"code": "preflight_action_differente", "regle": "pre-flight",
                      "raison": i18n.t("mail.operation_differente", attendu=preflight["mail_operation"], recu=operation)})
    decl = preflight.get("destinataires_mail") or {}
    cmp_ = comparer_destinataires(decl, destinataires)
    if not cmp_["ok"]:
        refus.append({"code": "preflight_destinataires_differents", "regle": "pre-flight",
                      "raison": i18n.t("mail.destinataires_differents", ecart=libelle_ecart(decl, destinataires))})
    if (preflight.get("objet_confirme") or "") != (objet or ""):
        refus.append({"code": "preflight_objet_different", "regle": "pre-flight",
                      "raison": i18n.t("mail.objet_different")})
    ecarts = comparer_pieces_fichiers(preflight.get("pieces_jointes") or [], pieces or [])
    if ecarts:
        refus.append({"code": "preflight_pieces_differentes", "regle": "pre-flight",
                      "raison": i18n.t("mail.pieces_differentes", ecarts=" ; ".join(ecarts))})
    if not refus and preflight.get("mail_sha256") != hash_mail(objet, destinataires, pieces):
        refus.append({"code": "preflight_mail_different", "regle": "pre-flight",
                      "raison": i18n.t("mail.empreinte_differente")})
    return refus


# ====================================================================== contrôle de l'envoi

def controler_mail(demande):
    """Liste de TOUS les refus applicables à un mail (transfert, réponse, création) ; vide = autorisé (pur).

    demande : {operation, mode:{envoi, regle_mode_id}, auto_suspendu, proposition, parole, destinataires:{to,cc,bcc},
               liste_noire:[{adresse,motif}], pieces_non_lues}
    - sur proposition validée par le titulaire OU parole vérifiée, l'outil écrit à qui il faut (plus de limite « mail au titulaire
      seul ») ; la proposition seule ne suffit que décidée, sur une parole vérifiée ;
    - mode `jamais` : seulement s'il vient d'une règle de la matrice (le défaut `mail -> jamais` du type de canal est écarté
      avant, par `regles.sans_defaut_mail`) ;
    - mode `auto` : jamais d'envoi automatique de mail (aucun mandat ne l'ouvre) ; un mail part sur validation du titulaire."""
    def refus(code, raison, regle):
        return {"code": code, "raison": raison, "regle": regle}
    r = []
    mode = demande.get("mode") or {}
    envoi = mode.get("envoi", "proposition")
    prop, parole = demande.get("proposition"), demande.get("parole")
    regle_mode = "regle_mode %s" % mode["regle_mode_id"] if mode.get("regle_mode_id") else i18n.t("regles.matrice_defaut")
    if envoi == "jamais":
        r.append(refus("mode_jamais", i18n.t("mail.mode_jamais"), regle_mode))
    parole_ok = bool(parole) and parole.get("statut_verif") == "verifiee"
    prop_ok = bool(prop) and prop.get("etat") in ("decidee", "validee") and prop.get("reponse") not in ("refuse", "sans_suite") \
        and parole_ok
    if not prop_ok and not (parole_ok and not prop):
        if envoi == "auto":
            r.append(refus("mail_auto_interdit", i18n.t("mail.auto_interdit"), "mail"))
            if demande.get("auto_suspendu"):
                r.append(refus("auto_suspendu", i18n.t("regles.auto_suspendu"), "reglage auto_suspendu"))
        if not prop and not parole:
            r.append(refus("proposition_absente", i18n.t("mail.proposition_absente"), regle_mode))
        elif prop and not prop_ok:
            detail = i18n.t("regles.proposition_deja_envoyee") if prop.get("etat") == "envoyee" else i18n.t("regles.proposition_non_validee_detail")
            r.append(refus("proposition_non_validee", i18n.t("regles.proposition_non_validee", detail=detail), "proposition"))
        if parole and not parole_ok:
            r.append(refus("parole_non_verifiee", i18n.t("mail.parole_non_verifiee"), "parole"))
        elif prop and not parole:
            r.append(refus("parole_non_verifiee", i18n.t("mail.parole_validation_non_verifiee"), "parole"))
    if prop and prop.get("etat") == "envoyee":
        r.append(refus("proposition_non_validee", i18n.t("mail.proposition_deja_envoyee"), "proposition"))
    r += refus_liste_noire(demande.get("liste_noire") or [])
    d = demande.get("destinataires") or {}
    if not (d.get("to") or []):
        r.append(refus("destinataire_absent", i18n.t("mail.destinataire_absent"), "pre-flight"))
    if (d.get("bcc") or []):
        r.append(refus("copie_cachee", i18n.t("mail.copie_cachee"), "destinataires"))
    if demande.get("operation") == "transferer" and (demande.get("pieces_non_lues") or 0) > 0:
        r.append(refus("pieces_non_lues", i18n.t("mail.pieces_non_lues", n=demande["pieces_non_lues"]), "piece.lue_le"))
    # dédoublonnage (même code, même raison)
    vus, sortie = set(), []
    for x in r:
        cle = (x["code"], x["raison"])
        if cle not in vus:
            vus.add(cle)
            sortie.append(x)
    return sortie


def refus_parole_mail(parole, fil_titulaire, deja_utilisee):
    """Refus (liste) de la parole qui autorise SEULE un mail (sans proposition) : au canal de contrôle du titulaire ou dans son chat de notes,
    jamais déjà utilisée pour un autre mail (pur)."""
    refus = []
    if (parole.get("source") or "bridge") != "notes" and str(parole.get("canal_fil")) != str(fil_titulaire):
        refus.append({"code": "parole_hors_fil", "regle": "parole",
                      "raison": i18n.t("mail.parole_hors_fil", fil=parole.get("canal_fil"), attendu=fil_titulaire)})
    if deja_utilisee:
        refus.append({"code": "parole_deja_utilisee", "regle": "parole",
                      "raison": i18n.t("mail.parole_deja_utilisee")})
    return refus


def cle_reservation(operation, message_id, destinataires, objet=None, texte_sha=None):
    """Clé de la réservation d'envoi : opération | message | empreinte des destinataires (to/cc) ; pour une création (aucun
    message), l'objet et l'empreinte du texte y entrent aussi (deux mails différents au même destinataire restent possibles)."""
    d = hashlib.sha256((",".join(sorted(destinataires.get("to") or [])) + "|" +
                        ",".join(sorted(destinataires.get("cc") or []))).encode()).hexdigest()[:24]
    cle = "%s|%s|%s" % (operation, message_id if message_id is not None else "-", d)
    if operation == "creer":
        cle += "|" + hashlib.sha256(((objet or "") + "|" + (texte_sha or "")).encode()).hexdigest()[:16]
    return cle


def objet_final(operation, objet_donne, objet_original):
    """Objet du mail : celui donné (`--objet`, y compris sur une réponse ou un transfert) ; sinon `Re: …` / `TR: …` ;
    `creer` exige un objet."""
    objet = (objet_donne or "").strip()
    if objet:
        return objet
    o = (objet_original or "").strip()
    if operation == "repondre":
        return o if re.match(r"(?i)^(re|réf|rép)\s*:", o) else "Re: %s" % o
    if operation == "transferer":
        return o if re.match(r"(?i)^(tr|fw|fwd)\s*:", o) else "TR: %s" % o
    return ""
