"""Mails écrits par l'outil (lot N19) : `mail transferer | repondre | creer`, et `mail dedoublonner`
(nettoyage des doublons laissés par les mails déplacés).

Sur proposition validée par le titulaire (ou parole vérifiée du titulaire) l'outil écrit à qui il faut ; SEUL le mode automatique garde
ses limites (aucun mandat n'ouvre l'envoi automatique d'un mail). Chaîne : `preflight ouvrir --action mail --mail-operation …`
(destinataires EXACTS, alertes de domaine, pièces) -> `preflight confirmer PF-N --texte … --objet …` (lie texte, objet, to/cc,
pièces) -> `mail … --preflight PF-N (--proposition ID | --parole …)`.

Les règles pures sont dans `noyau/mail.py`, la construction des corps Graph et le Markdown dans `connecteurs/m365/analyse.py`,
les appels Graph dans `connecteurs/m365/connecteur.py` (brouillon -> relu -> comparé -> envoyé). Ce module lit la base, réserve
l'envoi (une seule fois, jamais de rejeu après incertain), appelle le connecteur et trace.
"""
import json
import mimetypes
import os
import sqlite3

from . import collecte, notification, paroles, services_envoi as se, services_preflight as sp, services_regles as sr
from .connecteurs import base as base_connecteur, registre
from .connecteurs.base import ErreurDestinatairesEcart, ErreurPiecesEcart
from .erreurs import ErreurExterne, ErreurUsage, Refus
from .noyau import depot, mail as mp, preflight as pfl, recherche as rch, regles, temps, texte as mise_en_forme
from .services_memoire import p, resoudre_personne

CANAL_NOUVEAU_REF = "mail-nouveau"
CANAL_NOUVEAU_TITRE = "Nouveaux mails (assistant)"


# ====================================================================== lecture en base et configuration

def canal_nouveau(con, creer=False, systeme=None, compte_id=None, espace_id=None):
    """Canal pseudo des mails sans message d'origine (`creer`) : type `conversation_mail`, ref `mail-nouveau`. Créé par
    `preflight ouvrir` seulement (écriture)."""
    sys_nom = systeme or registre.systeme()
    if compte_id is not None:
        c = depot.un(con, "SELECT * FROM canal WHERE systeme=? AND compte_id=? AND ref_externe=?",
                     (sys_nom, compte_id, CANAL_NOUVEAU_REF))
    else:
        c = depot.un(con, "SELECT * FROM canal WHERE systeme=? AND ref_externe=? ORDER BY id LIMIT 1",
                     (sys_nom, CANAL_NOUVEAU_REF))
    if c is None and creer:
        from .noyau import espaces as esp_pur
        cid = depot.inserer(con, "canal", {
            "systeme": sys_nom, "type": "conversation_mail", "ref_externe": CANAL_NOUVEAU_REF,
            "titre": CANAL_NOUVEAU_TITRE, "compte_id": compte_id, "espace_id": espace_id,
            "outil": esp_pur.outil_de(sys_nom, "conversation_mail"),
        }, par="code", tracer=True)
        c = depot.un(con, "SELECT * FROM canal WHERE id=?", (cid,))
    return c


def reglages(ctx):
    """(liste noire, extensions interdites) depuis assistant.ini ([mail])."""
    return (mp.lire_liste_noire(ctx.conf.get("mail", "jamais_ecrire", fallback="")),
            mp.lire_extensions(ctx.conf.get("mail", "extensions_interdites", fallback="")))


def adresses_de_titulaire(con, conn, ctx):
    """Adresses du compte du titulaire : `connecteur.moi()` (lecture `/me`, une fois par processus), sinon les identités mail de sa
    fiche. Rend (adresses, domaine ou None)."""
    adresses = []
    try:
        moi = getattr(conn, "moi", None)
        adresses = list((moi() or {}).get("adresses") or []) if callable(moi) else []
    except ErreurExterne as e:
        ctx.avertir("adresse du compte non lue à Graph (%s) : repli sur la fiche du titulaire" % e)
    if not adresses:
        adresses = [r["valeur"].lower() for r in depot.tous(
            con, "SELECT i.valeur FROM identite i JOIN personne pe ON pe.id=i.personne_id WHERE pe.est_titulaire=1 AND "
                 "i.type='mail' AND i.valide_au IS NULL")]
    if not adresses:
        ctx.avertir("adresse du titulaire inconnue : tous les destinataires sont signalés comme hors domaine")
    propre = getattr(conn, "domaine_interne", None)        # boîte grand public = aucun domaine interne
    if callable(propre):
        try:
            return adresses, propre()
        except ErreurExterne:
            return adresses, None
    return adresses, (mp.domaine(adresses[0]) if adresses else None)


def _personne_de_adresse(con, adresse):
    r = depot.un(con, "SELECT i.personne_id, pe.nom FROM identite i JOIN personne pe ON pe.id=i.personne_id "
                      "WHERE i.type='mail' AND lower(i.valeur)=? AND i.valide_au IS NULL AND pe.archive_le IS NULL "
                      "ORDER BY i.id LIMIT 1", (adresse,))
    return (r["personne_id"], r["nom"]) if r else (None, None)


def resoudre_destinataire(con, ref):
    """Un `--to` / `--cc` : une ADRESSE (contient @) ou une PERSONNE (id, slug, nom exact) -> son identité mail. Une personne sans
    adresse connue est une erreur claire, jamais devinée. Rend {"adresse","personne_id","nom"}."""
    ref = str(ref).strip()
    if "@" in ref:
        a = mp.normaliser_adresse(ref)
        if a is None:
            raise ErreurUsage("adresse illisible : %r" % ref)
        pid, nom = _personne_de_adresse(con, a)
        return {"adresse": a, "personne_id": pid, "nom": nom or a}
    pe = resoudre_personne(con, ref, None, exact=True)
    adresses = sorted({r["valeur"].strip().lower() for r in depot.tous(
        con, "SELECT valeur FROM identite WHERE personne_id=? AND type='mail' AND valide_au IS NULL", (pe["id"],))})
    if not adresses:
        raise ErreurUsage("%s (#%s) n'a aucune adresse mail connue : donner l'adresse (--to prenom.nom@domaine), elle n'est "
                          "jamais devinée" % (pe["nom"], pe["id"]))
    if len(adresses) > 1:
        raise ErreurUsage("%s (#%s) a plusieurs adresses (%s) : donner l'adresse voulue" % (pe["nom"], pe["id"],
                                                                                          ", ".join(adresses)))
    return {"adresse": adresses[0], "personne_id": pe["id"], "nom": pe["nom"]}


def resoudre_listes(con, to, cc):
    """Les références --to / --cc -> (adresses to, adresses cc, détail par adresse {adresse: {personne_id, nom}})."""
    detail, a_to, a_cc = {}, [], []
    for refs, cible in ((to, a_to), (cc, a_cc)):
        for ref in refs or []:
            r = resoudre_destinataire(con, ref)
            detail[r["adresse"]] = r
            cible.append(r["adresse"])
    return a_to, a_cc, detail


def inspecter_piece(chemin, extensions, home=None, avec_contenu=True):
    """UNE pièce locale -> (info, octets ou None, refus). info : chemin, nom, taille, sha256, mime. Le contenu est lu UNE fois :
    le sha256 est celui des octets qui partiront."""
    home = home or os.path.expanduser("~")
    absolu = os.path.abspath(os.path.expanduser(str(chemin)))
    existe = os.path.lexists(absolu)
    reel = os.path.realpath(absolu) if existe else absolu
    info = {"chemin": absolu, "reel": reel, "nom": os.path.basename(absolu), "existe": existe,
            "est_lien": existe and os.path.islink(absolu), "est_fichier": existe and os.path.isfile(reel),
            "taille": os.path.getsize(reel) if existe and os.path.isfile(reel) else 0}
    refus = mp.controler_piece(info, home, extensions)
    octets = None
    if not refus and avec_contenu:
        try:
            with open(absolu, "rb") as f:
                octets = f.read(mp.PIECE_MAX + 1)
        except OSError as e:
            refus.append({"code": "piece_interdite", "regle": "pièces jointes", "raison": "%s : illisible (%s)" % (absolu, e)})
        else:
            if len(octets) > mp.PIECE_MAX:
                refus.append({"code": "piece_interdite", "regle": "pièces jointes",
                              "raison": "%s : trop gros : à joindre à la main" % absolu})
    if refus:
        return info, None, refus
    mime = mimetypes.guess_type(info["nom"])[0] or "application/octet-stream"
    return {"chemin": absolu, "nom": info["nom"], "taille": len(octets) if octets is not None else info["taille"],
            "sha256": mp.sha256_octets(octets) if octets is not None else None, "mime": mime}, octets, []


def inspecter_pieces(chemins, extensions, home=None):
    """Toutes les pièces -> (infos, contenus {nom: octets}, refus). Un nom de fichier en double est refusé."""
    infos, contenus, refus = [], {}, []
    for c in chemins or []:
        info, octets, r = inspecter_piece(c, extensions, home)
        refus += r
        if not r:
            if info["nom"] in contenus:
                refus.append({"code": "piece_interdite", "regle": "pièces jointes",
                              "raison": "deux pièces portent le nom %s" % info["nom"]})
            else:
                infos.append(info)
                contenus[info["nom"]] = octets
    if not refus:
        refus += mp.controler_total_pieces([i["taille"] for i in infos])
    return infos, contenus, refus


def _refus_dur(refus):
    if refus:
        raise Refus(refus[0]["code"], refus[0]["raison"], refus[0].get("regle"), refus=refus)


def rafraichir_ref_message(con, ctx, m):
    """`m` (ligne de `message`) porte un id Graph qui ne répond plus (404/ErrorItemNotFound : le mail a
    changé de dossier et, ancien, la collecte ne le reverra jamais). Il est retrouvé en LECTURE SEULE par son
    `internet_message_id` (`connecteur.retrouver_mail` puis `lire_mail`), et la base prend le nouvel id Graph —
    message et pièces — exactement comme la collecte (`collecte._deplacer_mail` : trace `message_statut`, ni urgence
    ni réveil). Rend la ligne `message` relue. `ErreurExterne` claire si le mail ne peut pas être retrouvé : sans
    internet message id en base, ou 0 ou plusieurs résultats — jamais de devinette."""
    if not (m["internet_message_id"] or "").strip():
        raise ErreurExterne("mail #%s : id Graph périmé sans internet message id en base : le mail déplacé ne peut pas "
                            "être retrouvé" % m["id"])
    conn = se._connecteur()
    bruts = conn.retrouver_mail(m["internet_message_id"])
    try:
        nouveau = registre.capacite("mail_retrouve")(bruts).get("id")
    except ValueError as e:
        raise ErreurExterne("mail #%s : %s (internet message id %s)" % (m["id"], e, m["internet_message_id"])) from e
    if not nouveau:
        raise ErreurExterne("mail #%s : Graph n'a pas rendu d'id pour le mail retrouvé (internet message id %s)"
                            % (m["id"], m["internet_message_id"]))
    frais = conn.lire_mail(nouveau)
    with depot.transaction(con):
        collecte._deplacer_mail(con, m["id"], frais, ctx.maintenant())
    return depot.un(con, "SELECT * FROM message WHERE id=?", (m["id"],))


def lire_mail_avec_rattrapage(con, ctx, m, lecture):
    """rend (résultat, ligne `message` à jour). `lecture(ref_message)` est exécutée ; si l'id Graph ne
    répond plus (404/ErrorItemNotFound : mail déplacé), le mail est retrouvé par son internet_message_id, la base prend
    le nouvel id (`rafraichir_ref_message`) et `lecture` est refaite UNE seule fois avec. Toute autre erreur remonte telle
    quelle."""
    try:
        return lecture(m["ref_message"]), m
    except Exception as e:      # noqa: BLE001 : seul l'id Graph périmé déclenche le rattrapage
        if not registre.capacite("id_perime")(e):
            raise
    frais = rafraichir_ref_message(con, ctx, m)
    return lecture(frais["ref_message"]), frais


def pieces_origine(con, ctx, conn, message):
    """Pièces (hors images inline) du mail d'origine, relues à Graph : ([{"nom","taille"}], ligne `message` à jour).
: id Graph périmé (mail déplacé) → mail retrouvé par son internet_message_id, base mise à jour, listage
    refait UNE fois ; l'envoi qui suit part du nouvel id."""
    def lister(gid):
        return [{"nom": x.get("nom"), "taille": x.get("taille")} for x in conn.lister_pieces(gid)]
    return lire_mail_avec_rattrapage(con, ctx, message, lister)


def mode_mail(con, ctx, canal, message, personnes_ids):
    """Mode de la matrice pour un mail : interlocuteurs = les DESTINATAIRES déclarés (personnes connues), sujet explicite du
    message d'origine, défaut `conversation_mail -> jamais` écarté. Rend le mode brut (`auto` possible : jamais exécuté)."""
    sr.expirer_echus(con, ctx)
    sujet_id = message.get("sujet_id") if message and message.get("sujet_source") == "explicite" else None
    inter = [{"personne_id": i, "groupes": sr.groupes_de(con, i)} for i in personnes_ids] or \
        [{"personne_id": None, "groupes": []}]
    return regles.sans_marque_mail(regles.resoudre_mode(regles.sans_defaut_mail(sr.charger_matrice(con)), {
        "canal_id": canal["id"], "canal_type": canal["type"], "sujet_id": sujet_id, "interlocuteurs": inter}))


def _message_mail(con, args, operation):
    """(message, canal) d'origine d'un transfert / d'une réponse : un mail reçu, avec son identifiant distant."""
    if not args.get("message"):
        raise ErreurUsage("--message obligatoire pour %s (le mail d'origine, id en base)" % operation)
    m, canal = se._message(con, args["message"])
    if canal["type"] != "conversation_mail":
        raise ErreurUsage("le message #%s n'est pas un mail (canal de type %s)" % (m["id"], canal["type"]))
    if not m.get("ref_message"):
        raise ErreurUsage("le message #%s n'a pas d'identifiant distant : impossible de le %s" % (
            m["id"], "transférer" if operation == "transferer" else "répondre"))
    return m, canal


def _connecteur_pour(con, ctx, *, canal=None, args=None):
    """Résout `(conn, provider, compte_cfg)` par routage automatique (canal -> compte -> options CLI -> défaut)."""
    from . import connecteurs
    prov, cpt_cfg = connecteurs.compte_de_objet(con, ctx.conf, canal=canal, args=args)
    if canal is None and not (args and any(args.get(k) for k in ("compte", "connecteur", "espace", "categorie", "outil"))):
        return se._connecteur(), registre.systeme(), cpt_cfg
    return registre.charger(prov), prov, cpt_cfg


# ====================================================================== pre-flight (appelé par services_preflight)

def preparer_ouverture(con, ctx, args, message, canal):
    """Déclaration d'un pre-flight de mail : destinataires EXACTS, alertes de domaine, liste noire (refus dur), pièces. Rend un
    dict (voir plus bas). Lecture distante : `moi()` et, pour un transfert, `lister_pieces` (lecture seule)."""
    from . import connecteurs
    operation = args["mail_operation"]
    if operation in ("transferer", "repondre"):
        message, canal = _message_mail(con, dict(args, message=args.get("message") or (message and message["id"])), operation)
        conn, prov, cpt_cfg = _connecteur_pour(con, ctx, canal=canal)
    elif args.get("message"):
        raise ErreurUsage("mail creer : pas de --message (un nouveau mail ; pour répondre ou transférer, --mail-operation "
                          "repondre|transferer)")
    else:
        conn, prov, cpt_cfg = _connecteur_pour(con, ctx, args=args)
        cpt_id = esp_id = None
        if cpt_cfg:
            sync = connecteurs.synchroniser_base(con, ctx.conf)
            row = sync["comptes"].get(cpt_cfg["slug"])
            if row:
                cpt_id, esp_id = row["id"], row["espace_id"]
        canal = canal_nouveau(con, creer=True, systeme=prov, compte_id=cpt_id, espace_id=esp_id)
    with connecteurs.avec_compte(cpt_cfg):
        moi, domaine_titulaire = adresses_de_titulaire(con, conn, ctx)
    a_to, a_cc, detail = resoudre_listes(con, args.get("to"), args.get("cc"))
    calc = mp.calculer_destinataires(operation, message and {"auteur_mail": message.get("auteur_mail"),
                                                             "de_titulaire": bool(message.get("de_titulaire"))},
                                     a_to, a_cc, moi)
    if calc["erreurs"]:
        raise ErreurUsage("destinataires : " + " ; ".join(calc["erreurs"]))
    for a in calc["to"] + calc["cc"]:
        if a not in detail:
            pid, nom = _personne_de_adresse(con, a)
            detail[a] = {"adresse": a, "personne_id": pid, "nom": nom or a}
    noirs, extensions = reglages(ctx)
    _refus_dur(mp.refus_liste_noire(mp.liste_noire(calc, noirs)))
    infos, _, refus_pieces = inspecter_pieces(args.get("joindre"), extensions)
    _refus_dur(refus_pieces)
    origine = []
    avert = []
    if operation == "transferer":
        try:
            origine, message = pieces_origine(con, ctx, conn, message)     # ligne à jour si le mail a bougé
        except Exception as e:                      # noqa: BLE001 : lecture seule ; le message dit ce qui manque
            avert.append((registre.capacite("MESSAGE_ID_PERIME") + " : à vérifier avant l'envoi") if registre.capacite("id_perime")(e)
                         else "pièces d'origine non relues à Graph (%s) : à vérifier avant l'envoi"
                         % (str(e)[:200] if isinstance(e, ErreurExterne) else type(e).__name__))
    gros = mp.avertissement_total([i["taille"] for i in infos])
    if gros:
        avert.append(gros)
    alertes = mp.alertes_domaine(calc, domaine_titulaire)
    for a in alertes:
        avert.append("DESTINATAIRE HORS DU DOMAINE DU TITULAIRE : %s (%s) — vérifier que c'est voulu" % (a["adresse"], a["role"]))
    return {"canal": canal, "message": message, "operation": operation, "destinataires": calc, "detail": detail,
            "alertes_domaine": alertes, "pieces": infos, "pieces_origine": origine, "avertissements": avert,
            "objet_defaut": mp.objet_final(operation, None, message and message.get("objet")),
            "domaine_titulaire": domaine_titulaire}


def pids_et_destinataires(prep):
    """(ids de personnes connues hors le titulaire -> pour le mode, lignes `preflight.destinataires`, personnes pour le contexte)."""
    lignes, pids, vus = [], [], set()
    for a in prep["destinataires"]["to"] + prep["destinataires"]["cc"]:
        d = prep["detail"][a]
        lignes.append({"personne_id": d["personne_id"], "nom": d["nom"] if d["personne_id"] is not None else a, "adresse": a})
        if d["personne_id"] is not None and d["personne_id"] not in vus:
            vus.add(d["personne_id"])
            pids.append(d["personne_id"])
    return pids, lignes


def rendu_ouverture(prep):
    """Bloc `mail` du pre-flight rendu à l'agent : listes EXACTES d'abord, alertes, pièces."""
    d = prep["destinataires"]
    return {"operation": prep["operation"],
            "AVERTISSEMENTS_DESTINATAIRES": [a for a in prep["avertissements"] if a.startswith("DESTINATAIRE")],
            "partiront_a": {"to": d["to"], "cc": d["cc"], "bcc": []},
            "jamais_repris": "les destinataires du mail d'origine ne sont JAMAIS repris ; pas de copie cachée ; "
                             "le brouillon Graph est relu et comparé avant l'envoi (écart = aucun envoi)",
            "retires": d["retires"], "objet_par_defaut": prep["objet_defaut"],
            "pieces_jointes": [{k: x[k] for k in ("nom", "taille", "sha256", "mime")} for x in prep["pieces"]],
            "pieces_du_mail_d_origine": [x["nom"] for x in prep["pieces_origine"]] if prep["operation"] == "transferer" else [],
            "autres_avertissements": [a for a in prep["avertissements"] if not a.startswith("DESTINATAIRE")]}


def donnees_pf(prep):
    return {"mail_operation": prep["operation"],
            "destinataires_mail": json.dumps({"to": prep["destinataires"]["to"], "cc": prep["destinataires"]["cc"], "bcc": []}),
            "pieces_jointes": json.dumps(prep["pieces"], ensure_ascii=False)}


def preparer_confirmation(con, ctx, ligne, args):
    """Confirmation d'un pre-flight de mail : objet, pièces relues (sha256 À CET INSTANT), liste noire. Rend les colonnes à
    écrire en plus du texte et un rendu pour l'agent."""
    operation = ligne["mail_operation"]
    decl = ligne["destinataires_mail"] and json.loads(ligne["destinataires_mail"]) or {"to": [], "cc": [], "bcc": []}
    message = depot.un(con, "SELECT * FROM message WHERE id=?", (ligne["message_id"],)) if ligne["message_id"] else None
    noirs, extensions = reglages(ctx)
    _refus_dur(mp.refus_liste_noire(mp.liste_noire(decl, noirs)))
    objet = mp.objet_final(operation, args.get("objet"), message and message.get("objet"))
    if not objet:
        raise ErreurUsage("--objet obligatoire pour un nouveau mail")
    declarees = json.loads(ligne["pieces_jointes"]) if ligne.get("pieces_jointes") else []
    chemins = args.get("joindre") or [x["chemin"] for x in declarees]
    infos, _, refus_pieces = inspecter_pieces(chemins, extensions)
    _refus_dur(refus_pieces)
    return {"objet_confirme": objet, "pieces_jointes": json.dumps(infos, ensure_ascii=False),
            "mail_sha256": mp.hash_mail(objet, decl, infos)}, \
        {"objet": objet, "partiront_a": decl, "pieces_jointes": [{k: x[k] for k in ("nom", "taille", "sha256", "mime")}
                                                                   for x in infos]}


# ====================================================================== l'envoi

def _liaison_pf(ligne_pf):
    """Ligne `preflight` décodée pour `mp.verifier_liaison` (JSON des colonnes de mail décodés)."""
    if ligne_pf is None:
        return None
    d = dict(ligne_pf)
    d["destinataires_mail"] = json.loads(d["destinataires_mail"]) if isinstance(d.get("destinataires_mail"), str) else \
        d.get("destinataires_mail")
    d["pieces_jointes"] = json.loads(d["pieces_jointes"]) if isinstance(d.get("pieces_jointes"), str) else d.get("pieces_jointes")
    return d


def _incertain(con, cle):
    return depot.un(con, "SELECT * FROM envoi WHERE type='mail' AND simule=0 AND http IS NULL AND cle_mail=? "
                         "ORDER BY id DESC LIMIT 1", (cle,))


def _brouillon_attendu(operation, objet, calc, pieces, origine):
    return {"sujet": objet, "to": calc["to"], "cc": calc["cc"], "bcc": [],
            "pieces": [{"nom": x["nom"], "taille": x["taille"]} for x in pieces] +
                      [{"nom": x["nom"], "taille": x["taille"], "origine": True} for x in origine]}


def _appels_prevus(operation, message, calc, objet, html, pieces, conn=None):
    """Les appels que `--simuler` MONTRE sans les faire (le contenu des pièces n'est pas affiché)."""
    return registre.capacite("requetes_mail", conn)(operation, calc, objet, html, pieces)


def cmd_mail(con, args, ctx, operation):
    from . import connecteurs
    maintenant = ctx.maintenant()
    texte = se._texte_arg(args)
    if not texte:
        raise ErreurUsage("--texte ou --fichier : le corps du mail (Markdown simple)")
    if args.get("proposition") and args.get("parole"):
        raise ErreurUsage("--proposition ou --parole, pas les deux")
    if operation == "creer":
        if not args.get("objet"):
            raise ErreurUsage("--objet obligatoire pour un nouveau mail")
        conn, prov, cpt_cfg = _connecteur_pour(con, ctx, args=args)
        cpt_id = None
        if cpt_cfg:
            row = depot.un(con, "SELECT id FROM compte WHERE slug=?", (cpt_cfg["slug"],))
            cpt_id = row["id"] if row else None
        message, canal = None, canal_nouveau(con, systeme=prov, compte_id=cpt_id)
    else:
        message, canal = _message_mail(con, args, operation)
        conn, prov, cpt_cfg = _connecteur_pour(con, ctx, canal=canal)
    refus = []
    if canal is None:
        refus.append({"code": "canal_mail_absent", "regle": "pre-flight",
                      "raison": "aucun canal des nouveaux mails : `preflight ouvrir --action mail --mail-operation creer` le crée"})
    a_to, a_cc, detail = resoudre_listes(con, args.get("to"), args.get("cc"))
    moi, domaine_titulaire = adresses_de_titulaire(con, conn, ctx)
    calc = mp.calculer_destinataires(operation, message and {"auteur_mail": message.get("auteur_mail"),
                                                             "de_titulaire": bool(message.get("de_titulaire"))}, a_to, a_cc, moi)
    for e in calc["erreurs"]:
        refus.append({"code": "destinataires_invalides", "raison": e, "regle": "destinataires explicites"})
    for a in calc["to"] + calc["cc"]:
        if a not in detail:
            pid, nom = _personne_de_adresse(con, a)
            detail[a] = {"adresse": a, "personne_id": pid, "nom": nom or a}
    noirs, extensions = reglages(ctx)
    refus += mp.refus_liste_noire(mp.liste_noire(calc, noirs))
    infos, contenus, refus_pieces = inspecter_pieces(args.get("joindre"), extensions)
    refus += refus_pieces
    objet = mp.objet_final(operation, args.get("objet"), message and message.get("objet"))
    pids = []
    for a in calc["to"] + calc["cc"]:
        pid = detail[a]["personne_id"]
        if pid is not None and pid not in pids and not depot.un(con, "SELECT est_titulaire FROM personne WHERE id=?", (pid,))["est_titulaire"]:
            pids.append(pid)
    mode = mode_mail(con, ctx, canal, message, pids) if canal is not None else \
        {"envoi": "proposition", "marque": "ninja", "texte_marque": None, "regle_mode_id": None, "mandat_id": None,
         "explication": []}
    # ---- autorisation : proposition décidée par le titulaire, ou parole vérifiée
    prop = reponse = parole = None
    parole_id = None
    if args.get("proposition"):
        prop = se._proposition(con, args["proposition"])
        reponse = depot.un(con, "SELECT * FROM reponse_titulaire WHERE proposition_id=? ORDER BY id DESC LIMIT 1", (prop["id"],))
        if reponse:
            parole = depot.un(con, "SELECT * FROM parole WHERE id=?", (reponse["parole_id"],))
            parole_id = reponse["parole_id"]
        if message is not None and prop["message_id"] != message["id"]:
            refus.append({"code": "proposition_autre_message", "regle": "proposition",
                          "raison": "la proposition #%s porte sur le message #%s, pas sur le #%s" % (
                              prop["id"], prop["message_id"], message["id"])})
    elif args.get("parole"):
        try:
            parole_id = paroles.exiger(con, ctx, args["parole"])
            parole = depot.un(con, "SELECT * FROM parole WHERE id=?", (parole_id,))
            deja = depot.un(con, "SELECT 1 AS x FROM envoi WHERE parole_id=? AND type='mail' AND simule=0", (parole_id,)) is not None
            refus += mp.refus_parole_mail(parole, notification.fil_titulaire(ctx.conf), deja)
        except Refus as r:
            refus += r.refus
    demande = {"operation": operation, "mode": mode, "auto_suspendu": depot.reglage(con, "auto_suspendu", "0") == "1",
               "proposition": prop and {"etat": prop["etat"], "reponse": reponse and reponse["reponse"]},
               "parole": parole, "destinataires": calc, "liste_noire": [],
               "pieces_non_lues": se.nb_pieces_non_lues(message["a_pieces"], se._pieces(con, message)) if message else 0}
    refus += mp.controler_mail(demande)
    # ----: brouillon sans envoi (mêmes contrôles), ou envoi fermé par le connecteur
    brouillon = bool(args.get("brouillon"))
    if brouillon and not getattr(conn, "BROUILLONS", False):
        raise ErreurUsage("--brouillon : le connecteur « %s » ne le propose pas" % prov)
    ferme = getattr(conn, "refus_envoi", None)
    if not brouillon and callable(ferme) and ferme():
        refus.append({"code": "mode_brouillon", "regle": "connecteur", "raison": ferme()})
    marque = mode["marque"]
    if marque != "marquee" and texte.lstrip().startswith(regles.MARQUE_PAR_DEFAUT):
        refus.append({"code": "marque_manuelle", "regle": "guide : marque imposée par l'outil",
                      "raison": "la marque « %s » ne s'écrit jamais à la main : elle est posée par l'outil selon la matrice"
                                % regles.MARQUE_PAR_DEFAUT})
    # ---- pre-flight
    ligne_pf = None
    if canal is not None and (args.get("preflight") or not args.get("simuler")):
        ligne_pf, refus_pf = sp.verifier(con, args.get("preflight"), {
            "action": "mail", "canal_id": canal["id"], "compte_id": canal.get("compte_id"),
            "espace_id": canal.get("espace_id"),
            "texte_sha256": pfl.hash_texte(texte), "destinataires_ids": [],
            "ignorer_ids": [], "message_id": message["id"] if message else None,
            "mandat_engagement": sp.engagement_du_mandat(con, mode), "maintenant": maintenant})
        refus += refus_pf
        if ligne_pf is not None:
            refus += mp.verifier_liaison(_liaison_pf(ligne_pf), operation, objet, calc, infos)
    bouge = None
    if ligne_pf is not None and message is not None and pfl.etat_effectif(ligne_pf, maintenant) == "confirme":
        bouge = sp.controle_bouge(con, ctx, conn, ligne_pf, ligne_pf["cree_le"], simule=bool(args.get("simuler")))
        refus += bouge["refus"]
    cle = mp.cle_reservation(operation, message["id"] if message else None, calc, objet, pfl.hash_texte(texte))
    inc = _incertain(con, cle)
    if inc:
        refus.append({"code": "mail_incertain", "regle": "envoi unique",
                      "raison": "un envoi de mail identique (envoi #%s) est en cours ou d'issue INCERTAINE : vérifier les "
                                "éléments envoyés de la messagerie, puis `envoi resoudre %s` avant tout nouvel essai" % (inc["id"], inc["id"])})
    deja_parti = depot.un(con, "SELECT id FROM envoi WHERE type='mail' AND simule=0 AND http IS NOT NULL AND cle_mail=? "
                               "ORDER BY id DESC LIMIT 1", (cle,))
    if deja_parti:
        ctx.avertir("un mail identique (même opération, même message, mêmes destinataires) est déjà parti : envoi #%s" % deja_parti["id"])
    marque_texte = (mode.get("texte_marque") or regles.MARQUE_PAR_DEFAUT) if marque == "marquee" else None
    html = mise_en_forme.markdown_vers_html(texte, marque_texte)
    origine, erreur_origine = [], None
    if operation == "transferer":
        try:
            origine, message = pieces_origine(con, ctx, conn, message)     # ligne à jour si le mail a bougé
        except Exception as e:      # noqa: BLE001 : fail closed — on ne sait pas ce que le brouillon doit contenir
            erreur_origine = e
            if not args.get("simuler"):
                refus.append({"code": "pieces_origine_illisibles", "regle": "relecture du brouillon",
                              "raison": (registre.capacite("MESSAGE_ID_PERIME") + " : aucun transfert") if registre.capacite("id_perime")(e)
                              else "pièces du mail d'origine non relues à Graph (%s) : aucun transfert"
                              % (str(e)[:200] if isinstance(e, ErreurExterne) else type(e).__name__)})
    resume = {"marque_calculee": regles.phrase_marque(marque, mode.get("texte_marque"), mail=True),
              "autorise": not refus, "simule": bool(args.get("simuler")), "operation": operation, "brouillon": brouillon,
              "destinataires": {"to": calc["to"], "cc": calc["cc"], "bcc": []},
              "alertes_domaine": mp.alertes_domaine(calc, domaine_titulaire),
              "objet_final": objet, "corps_html": html, "marque": marque, "mode": mode["envoi"],
              "pieces_jointes": [{k: x[k] for k in ("nom", "taille", "sha256", "mime")} for x in infos],
              "pieces_du_mail_d_origine": [x["nom"] for x in origine],
              "brouillon_attendu": _brouillon_attendu(operation, objet, calc, infos, origine),
              "comparaison_attendue": "le brouillon relu avant l'envoi doit avoir EXACTEMENT ces to / cc, un bcc vide, et "
                                      "exactement ces pièces (noms, tailles) ; tout écart = aucun envoi, brouillon supprimé",
              "appels_graph_prevus": _appels_prevus(operation, message, calc, objet, html, infos, conn=conn),
              "refus": refus, "explication_mode": mode["explication"],
              "preflight": args.get("preflight") or "absent (exigé à l'envoi réel : `preflight ouvrir --action mail …`)"}
    if erreur_origine is not None:
        resume["avertissement_pieces_origine"] = "non relues à Graph : %s" % type(erreur_origine).__name__
    gros = mp.avertissement_total([x["taille"] for x in infos])
    if gros:
        resume["avertissement_pieces"] = gros
        ctx.avertir(gros)
    if bouge is not None and bouge["nouveaux"]:
        resume["discussion_a_bouge"] = bouge["nouveaux"]
    if args.get("simuler"):
        return resume
    if refus:
        raise Refus(refus[0]["code"], refus[0]["raison"], refus[0].get("regle"), refus=refus)
    autorisation = sp.autorisation_envoi(ligne_pf, "mail:%s" % operation, maintenant)

    if brouillon:
        pieces_brouillon = [{"nom": x["nom"], "mime": x["mime"], "contenu": contenus[x["nom"]]} for x in infos]
        with connecteurs.avec_compte(cpt_cfg):
            return _deposer_brouillon(con, ctx, conn, operation, message, calc, objet, html, texte, pieces_brouillon, origine,
                                      noirs, autorisation, ligne_pf, parole, resume)
    # ---- RÉSERVATION atomique AVANT l'écriture : un seul envoi par cible, jamais de rejeu
    parole_trace = parole
    ref_parole = (paroles.libelle(parole_trace) if parole_trace else "-") + " ; %s" % sp.libelle_reference(ligne_pf["id"])
    try:
        with depot.transaction(con):
            envoi_id = depot.inserer(con, "envoi", {
                "type": "mail", "operation": operation, "proposition_id": prop["id"] if prop else None,
                "message_id": message["id"] if message else None, "canal_id": canal["id"],
                "compte_id": canal.get("compte_id"), "espace_id": canal.get("espace_id"),
                "ref_message": None,
                "mode": "valide", "marque": marque, "mandat_id": None, "regle_mode_id": mode.get("regle_mode_id"),
                "parole_id": parole_id, "taille": len(texte), "http": None, "le": maintenant, "simule": 0, "cle_mail": cle},
                par=ctx.par)
            sp.consommer(con, ligne_pf, pfl.hash_texte(texte), maintenant, envoi_id)
    except sqlite3.IntegrityError:
        raise Refus("mail_incertain", "un envoi de mail identique est en cours ou d'issue incertaine (réservation existante)",
                    "envoi unique")
    # ---- écriture distante : seulement ici
    type_journal = mp.TYPES_JOURNAL[operation]
    cible_journal = "msg-%s" % message["id"] if message else "creation"
    pieces_envoi = [{"nom": x["nom"], "mime": x["mime"], "contenu": contenus[x["nom"]]} for x in infos]
    try:
        with connecteurs.avec_compte(cpt_cfg):
            if operation == "transferer":
                res = conn.transferer_mail(message["ref_message"], calc["to"], calc["cc"], html, objet,
                                           autorisation=autorisation, pieces=pieces_envoi, pieces_origine=origine, interdits=noirs)
            elif operation == "repondre":
                res = conn.repondre_mail(message["ref_message"], calc["to"], calc["cc"], html, objet,
                                         autorisation=autorisation, pieces=pieces_envoi, interdits=noirs)
            else:
                res = conn.creer_mail(calc["to"], calc["cc"], objet, html, autorisation=autorisation, pieces=pieces_envoi,
                                      interdits=noirs)
        http = (res or {}).get("http")
        if http and http >= 300:
            if http >= 500:
                raise se.ErreurEnvoiIncertain("%s a répondu HTTP %s à l'envoi" % (registre.libelle(prov), http), statut=http)
            raise ErreurExterne("%s a répondu HTTP %s à l'envoi" % (registre.libelle(prov), http))
    except Exception as e:
        if se.echec_certain(e):
            se._liberer(con, envoi_id)      # la réservation (et le pre-flight consommé) est libérée : rien n'est parti
            if isinstance(e, ErreurDestinatairesEcart):
                raise Refus("destinataires_ecart", str(e), "relecture du brouillon avant l'envoi", refus=[{
                    "code": "destinataires_ecart", "raison": str(e), "regle": "relecture du brouillon avant l'envoi",
                    "declares": e.attendus, "brouillon_relu": e.reels, "ecarts": e.ecarts,
                    "brouillon_supprime": e.brouillon_supprime}])
            if isinstance(e, ErreurPiecesEcart):
                raise Refus("pieces_ecart", str(e), "relecture du brouillon avant l'envoi", refus=[{
                    "code": "pieces_ecart", "raison": str(e), "regle": "relecture du brouillon avant l'envoi",
                    "ecarts": e.ecarts, "brouillon_supprime": e.brouillon_supprime}])
            raise
        se._journaliser(ctx, se._chemin_journal(), maintenant, type_journal + "-incertain", cible_journal, ref_parole, texte)
        raise ErreurExterne("envoi de mail incertain : vérifier les éléments envoyés de la messagerie avant de réessayer ; la réservation "
                            "d'envoi #%d est conservée et bloque tout renvoi, le brouillon N'EST PAS supprimé (%s : %s)"
                            % (envoi_id, type(e).__name__, str(e)[:200]))
    ref_envoyee = (res or {}).get("ref_message")
    se._journaliser(ctx, se._chemin_journal(), maintenant, type_journal, cible_journal, ref_parole, texte)
    with depot.transaction(con):
        con.execute("UPDATE envoi SET ref_message=?, http=?, le=? WHERE id=?",
                    (ref_envoyee, (res or {}).get("http") or 202, maintenant, envoi_id))
        if prop:
            depot.modifier(con, "proposition", prop["id"], {"action": "envoye", "etat": "envoyee"}, par=ctx.par)
        if message:
            depot.ajouter_etat(con, "message_statut", "message_id", message["id"], "envoye", par=ctx.par,
                               raison="envoi de mail #%d (%s)" % (envoi_id, operation), le=maintenant)
        if ref_envoyee:
            depot.lier(con, "envoi", envoi_id, registre.systeme(), "message", ref_envoyee)
    resume.update({"envoye": True, "envoi_id": envoi_id, "http": (res or {}).get("http"), "parole": ref_parole,
                   "message_statut": "envoye" if message else None, "journal": se._chemin_journal(),
                   "verification_brouillon": (res or {}).get("verification")})
    return resume


def _deposer_brouillon(con, ctx, conn, operation, message, calc, objet, html, texte, pieces, origine, noirs, autorisation,
                       ligne_pf, parole, resume):
    """crée un brouillon relu, SANS envoi. Mêmes contrôles qu'un envoi (pre-flight confirmé, proposition ou
    parole) ; le pre-flight est consommé (une fois). Ni ligne `envoi`, ni statut « envoyé » : rien n'est parti."""
    maintenant = ctx.maintenant()
    with depot.transaction(con):
        sp.consommer(con, ligne_pf, pfl.hash_texte(texte), maintenant, None)
    communs = {"autorisation": autorisation, "pieces": pieces, "interdits": noirs, "envoyer": False}
    try:
        if operation == "transferer":
            res = conn.transferer_mail(message["ref_message"], calc["to"], calc["cc"], html, objet,
                                       pieces_origine=origine, **communs)
        elif operation == "repondre":
            res = conn.repondre_mail(message["ref_message"], calc["to"], calc["cc"], html, objet, **communs)
        else:
            res = conn.creer_mail(calc["to"], calc["cc"], objet, html, **communs)
    except Exception:
        with depot.transaction(con):       # aucun brouillon utilisable, rien n'est parti : le pre-flight redevient confirmé
            con.execute("UPDATE preflight SET etat='confirme', consomme_le=NULL WHERE id=? AND envoi_id IS NULL",
                        (ligne_pf["id"],))
        raise
    reference = (paroles.libelle(parole) if parole else "-") + " ; %s" % sp.libelle_reference(ligne_pf["id"])
    se._journaliser(ctx, se._chemin_journal(), maintenant, "mail-brouillon",
                    "msg-%s" % message["id"] if message else "creation", reference, texte)
    with depot.transaction(con):
        depot.historiser(con, "preflight", ligne_pf["id"], "brouillon", None, res["brouillon_id"], par=ctx.par)
    resume.update({"envoye": False, "brouillon_id": res["brouillon_id"], "parole": reference,
                   "verification_brouillon": res.get("verification"),
                   "suite": "rien n'est parti : le titulaire relit et envoie le brouillon depuis sa messagerie"})
    return resume


# ====================================================================== recherche et fil à la source

def _apercu_source(con, m, entier=False):
    local = depot.un(con, "SELECT id FROM message WHERE ref_message=?", (m["ref_message"],))
    texte_ = m.get("corps_texte") or ""
    return {"message_id": local["id"] if local else None, "ref_message": m["ref_message"],
            "ref_conversation": m.get("ref_conversation"), "auteur": m.get("auteur_nom"), "mail": m.get("auteur_mail"),
            "recu_le": m.get("recu_le"), "objet": m.get("objet"),
            **({"corps_texte": texte_, "destinataires": m.get("destinataires"), "pieces": m.get("pieces")} if entier
               else {"extrait": se.apercu(rch.masquer_secrets(texte_))})}


def cmd_chercher(con, args, ctx):
    from . import connecteurs
    conn, prov, cpt_cfg = _connecteur_pour(con, ctx, args=args)
    with connecteurs.avec_compte(cpt_cfg):
        trouves = registre.capacite("chercher_mails", conn)(args["requete"], args.get("max") or 20)
    return {"requete": args["requete"], "connecteur": prov, "resultats": [_apercu_source(con, m) for m in trouves]}


def cmd_fil(con, args, ctx):
    from . import connecteurs
    m, canal = _message_mail(con, args, "repondre")
    if not m.get("ref_conversation"):
        raise ErreurUsage("message #%s sans fil connu" % m["id"])
    conn, prov, cpt_cfg = _connecteur_pour(con, ctx, canal=canal)
    with connecteurs.avec_compte(cpt_cfg):
        lus = registre.capacite("lire_conversation", conn)(m["ref_conversation"])
    return {"message": m["id"], "connecteur": prov, "messages": [_apercu_source(con, x, entier=True) for x in lus]}


# ====================================================================== doublons de mails déplacés

def paires_doublons(lignes):
    """ (pur) : paires de doublons d'un mail déplacé parmi des lignes de `message` (internet_message_id
    non null, statut <> `ignore`). Rend, par internet_message_id (le groupe du plus ancien message d'abord) :
    {"internet_message_id", "garde" (id du PLUS ANCIEN), "doublons" ([ids, du plus ancien au plus récent]),
    "nouvel_id" (id Graph du plus récent, pour `garde`), "deplacable"} — `deplacable` suit les critères de
    prudence de `collecte.decider_mail_deplace` (même canal ou même conversation, même `recu_le`) : une paire non
    déplacable (mail envoyé à soi-même : un exemplaire dans Envoyés, un dans la Boîte de réception) est listée
    mais jamais traitée par `--appliquer`."""
    groupes = {}
    for l in lignes:
        if l.get("internet_message_id") and l.get("statut") != "ignore" and l.get("ref_message"):
            groupes.setdefault(l["internet_message_id"], []).append(l)
    sortie = []
    for iid, ls in sorted(groupes.items(), key=lambda kv: min(l["recu_le"] for l in kv[1])):
        if len(ls) < 2:
            continue
        ls = sorted(ls, key=lambda l: (l["recu_le"], l["id"]))
        garde, autres = ls[0], ls[1:]
        meme = all((l["canal_id"] == garde["canal_id"]
                    or (garde.get("ref_conversation")
                        and l.get("ref_conversation") == garde["ref_conversation"]))
                   and l["recu_le"] == garde["recu_le"] for l in autres)
        sortie.append({"internet_message_id": iid, "garde": garde["id"], "doublons": [l["id"] for l in autres],
                       "nouvel_id": ls[-1]["ref_message"], "deplacable": meme})
    return sortie


def _id_court(gid):
    """Id Graph tronqué pour l'affichage (les ids de mails sont longs, en base64)."""
    return (gid or "")[:18] + ("…" if gid and len(gid) > 18 else "")


def _absorber_doublon(con, ctx, paire, par_id, maintenant):
    """Traitement d'une paire déplacable, dans la transaction du nettoyage. Rien n'est supprimé : le doublon
    reste en base, clôt « ignore » (raison « doublon de N »), sans id Graph ; le plus ancien garde sa ligne et
    reçoit l'id Graph le plus récent (pièces comprises). Registre et propositions ne sont NI déplacés NI
    fusionnés : la commande les liste pour décision à la main."""
    garde = par_id[paire["garde"]]
    for i in paire["doublons"]:
        depot.modifier(con, "message", i, {"ref_message": None}, par=ctx.par)    # libère l'id pour `garde`
        depot.ajouter_etat(con, "message_statut", "message_id", i, "ignore", par=ctx.par,
                           raison="doublon de %d" % garde["id"], le=maintenant)
    dernier = par_id[paire["doublons"][-1]]
    depot.modifier(con, "message", garde["id"], {"ref_message": paire["nouvel_id"],
                                                 "a_pieces": dernier["a_pieces"]}, par=ctx.par)
    depot.lier(con, "message", garde["id"], registre.systeme(), "message_id", paire["nouvel_id"])
    fraiches = [{"id": x["ref_piece"], "nom": x["nom"], "type": x["type"], "taille": x["taille"],
                 "genre": x["genre"]} for x in depot.tous(
        con, "SELECT ref_piece, nom, type, taille, genre FROM piece WHERE message_id=?", (dernier["id"],))]
    collecte._maj_pieces_deplacees(con, garde["id"], fraiches)
    depot.ajouter_etat(con, "message_statut", "message_id", garde["id"], garde["statut"], par=ctx.par,
                       raison=collecte.RAISON_ID_MAJ, le=maintenant)


def cmd_dedoublonner(con, args, ctx):
    """doublons laissés par les mails déplacés avant le correctif de collecte. À SEC par défaut : la
    commande liste les paires (même `internet_message_id`, deux messages) et n'écrit rien ; `--appliquer` traite
    les paires déplacables uniquement (voir `paires_doublons`)."""
    maintenant = ctx.maintenant()
    lignes = depot.tous(con, """SELECT m.id, m.recu_le, m.statut, m.internet_message_id, m.ref_message,
        m.canal_id, m.ref_conversation, m.a_pieces,
        (SELECT COUNT(*) FROM proposition p WHERE p.message_id=m.id) AS propositions,
        (SELECT COUNT(*) FROM envoi e WHERE e.message_id=m.id AND e.simule=0) AS envois,
        (SELECT COUNT(*) FROM reveil_message rm JOIN reveil r ON r.id=rm.reveil_id
           WHERE rm.message_id=m.id AND r.pris_en_compte_le IS NULL) AS reveils_ouverts
        FROM message m WHERE m.internet_message_id IS NOT NULL AND m.statut<>'ignore'
        ORDER BY m.internet_message_id, m.recu_le, m.id""")
    par_id = {l["id"]: l for l in lignes}
    paires = paires_doublons(lignes)
    rendu = [{"internet_message_id": paire["internet_message_id"],
              "garde": {"id": paire["garde"], "recu_le": par_id[paire["garde"]]["recu_le"],
                        "ref_courte": _id_court(par_id[paire["garde"]]["ref_message"])},
              "doublons": [{"id": i, "statut": par_id[i]["statut"], "ref_courte": _id_court(par_id[i]["ref_message"]),
                            "propositions": par_id[i]["propositions"], "envois": par_id[i]["envois"],
                            "reveils_ouverts": par_id[i]["reveils_ouverts"],
                            "charges_a_decider": bool(par_id[i]["propositions"] or par_id[i]["envois"]
                                                      or par_id[i]["reveils_ouverts"])}
                           for i in paire["doublons"]],
              "nouvelle_ref_courte": _id_court(paire["nouvel_id"]), "deplacable": paire["deplacable"]}
             for paire in paires]
    appliquees = []
    if args.get("appliquer"):
        with depot.transaction(con):
            for paire, r in zip(paires, rendu):
                if not paire["deplacable"]:
                    continue
                _absorber_doublon(con, ctx, paire, par_id, maintenant)
                r["appliquee"] = True
                appliquees.append(paire["garde"])
    a_sec = not bool(args.get("appliquer"))
    return {"a_sec": a_sec, "paires": rendu,
            "deplacables": sum(1 for r in rendu if r["deplacable"]),
            "non_deplacables": sum(1 for r in rendu if not r["deplacable"]),
            "appliquees": appliquees,
            "message": ("à sec : rien n'est écrit ; --appliquer traite les %d paire(s) déplacable(s)"
                        % sum(1 for r in rendu if r["deplacable"])) if a_sec
            else ("%d paire(s) traitée(s) : plus ancien gardé (id Graph le plus récent), doublon « ignore » ; "
                  "les charges signalées (propositions, envois, réveils) restent à décider à la main"
                  % len(appliquees))}


# ====================================================================== déclaration

def cmd_transferer(con, args, ctx):
    return cmd_mail(con, args, ctx, "transferer")


def cmd_repondre(con, args, ctx):
    return cmd_mail(con, args, ctx, "repondre")


def cmd_creer(con, args, ctx):
    return cmd_mail(con, args, ctx, "creer")


_COMMUNS = [("--to", {"action": "append", "help": "destinataire principal : adresse ou personne (répétable) ; EXPLICITE, jamais "
                                                  "repris du mail d'origine"}),
            ("--cc", {"action": "append", "help": "copie : adresse ou personne (répétable)"}),
            ("--texte", {"help": "corps en Markdown simple (paragraphes, listes « - », **gras**, *italique*, [texte](url))"}),
            ("--fichier", {}),
            ("--objet", {"help": "objet du mail (modifiable, y compris sur une réponse ou un transfert)"}),
            ("--joindre", {"action": "append", "help": "fichier local à joindre (répétable) ; lié au pre-flight par son sha256"}),
            ("--preflight", {"help": "référence du pre-flight CONFIRMÉ (PF-12) : exigée hors --simuler"}),
            ("--proposition", {"type": int, "help": "proposition décidée par le titulaire (autorisation)"}),
            ("--parole", {"help": "OU la parole vérifiée du titulaire (« fil N msg M » ou « notes ID »), une seule fois"}),
            ("--simuler", {"action": "store_true", "help": "montre le brouillon, la comparaison attendue et les refus ; n'écrit "
                                                           "RIEN chez le fournisseur de messagerie"}),
            ("--brouillon", {"action": "store_true", "help": "crée le brouillon relu SANS l'envoyer (mêmes pre-flight et "
                                                             "parole) ; connecteur Gmail"}),
            ("--sans-pont", {"action": "store_true", "help": "sans effet (aucun compte rendu au titulaire)"})]

_FILTRES_MAIL = [
    ("--espace", {"help": "espace cible (slug ou nom)"}),
    ("--categorie", {"choices": ("perso", "pro", "autre"), "help": "catégorie d'espace"}),
    ("--compte", {"help": "compte cible (slug ou identifiant)"}),
    ("--outil", {"help": "outil cible (ex. outlook, gmail)"}),
    ("--connecteur", {"help": "connecteur cible (ex. m365, gmail)"}),
]

COMMANDES = [
    {"nom": "mail transferer", "aide": "transfère un mail reçu à des destinataires explicites, avec un texte d'introduction",
     "args": [("--message", {"type": int, "required": True, "help": "le mail à transférer (id en base)"}), *_COMMUNS],
     "fn": cmd_transferer},
    {"nom": "mail repondre", "aide": "répond par mail (destinataires explicites, copie possible, objet modifiable)",
     "args": [("--message", {"type": int, "required": True, "help": "le mail auquel on répond (id en base)"}), *_COMMUNS],
     "fn": cmd_repondre},
    {"nom": "mail creer", "aide": "crée et envoie un nouveau mail à des destinataires explicites",
     "args": [*_COMMUNS, *_FILTRES_MAIL], "fn": cmd_creer},
    {"nom": "mail chercher", "aide": "recherche à la source (syntaxe du fournisseur), lecture seule ; connecteur Gmail",
     "args": [("requete", {"help": "ex. « from:paul@exemple.test newer_than:7d »"}), ("--max", {"type": int, "default": 20}),
              *_FILTRES_MAIL],
     "fn": cmd_chercher},
    {"nom": "mail fil", "aide": "lit à la source tout le fil d'un mail connu (lecture seule)",
     "args": [("--message", {"type": int, "required": True, "help": "un mail du fil (id en base)"})], "fn": cmd_fil},
    {"nom": "mail dedoublonner",
     "aide": " : doublons laissés par les mails déplacés (même internet_message_id, deux messages) ; à sec "
             "par défaut (liste seule), --appliquer garde le plus ancien (id Graph le plus récent), clôt le doublon "
             "« ignore » ; registre et propositions jamais fusionnés (charges listées)",
     "args": [("--appliquer", {"action": "store_true",
                               "help": "traite les paires déplacables (même canal/conversation et même recu_le) ; "
                                       "sans ce drapeau : liste seule, rien n'est écrit"})],
     "fn": cmd_dedoublonner},
]
