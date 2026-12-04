"""Owner consent (`--parole`): every owner-authorized write requires a verified reference.

`exiger(con, ctx, reference)` is the single verification gate across all services:
- Bridge mode (`[notification] mode = bridge`): `fil N msg M` / `thread N msg M` / `channel N msg M` / `N/M`,
  verified via `pont.read(conf, channel, message_id)` against `[bridge] owner_author` and cached in `parole`.
- Self-notes chat (`notes <id>`): verified locally against the SQLite database without any external bridge,
  stored with `canal_fil=0`, `canal_msg=<message.id>`, `source='notes'`, `ref_externe=<external_ref>`.
"""
from typing import NamedTuple

from . import config, i18n, notification, pont
from .erreurs import ErreurExterne, Refus
from .noyau import depot, regles, temps

SEUIL_ID_GRAPH = 10         # `notes N`: >= 10 digits = external message id; else local `message.id`

_REFUS_PAR_STATUT = {
    "introuvable": ("parole_non_verifiee", "refus.parole.introuvable"),
    "auteur_faux": ("auteur_faux", "refus.parole.auteur_faux"),
}


def refus_pour(statut, auteur=None, auteur_attendu=None):
    """(code, reason) for a non-verified consent status; None if verified. Pure."""
    if statut == "verifiee":
        return None
    if statut == "auteur_faux":
        return "auteur_faux", i18n.t("refus.parole.auteur_faux_detail",
                                     auteur=auteur or "?", attendu=auteur_attendu or "?")
    code, cle = _REFUS_PAR_STATUT.get(statut, ("parole_non_verifiee", "refus.parole.non_verifiee"))
    return code, i18n.t(cle)


def est_notes(parole):
    """True for a consent row coming from the owner's self-notes chat (pure)."""
    return bool(parole) and parole.get("source") == "notes"


def sans_fil(parole):
    """True for a consent row coming from a local/non-bridge channel such as `notes` (pure)."""
    return bool(parole) and parole.get("source") in CANAUX_PAROLE


def libelle(parole):
    """Human-readable consent reference: `fil N msg M`, or `<channel> <external_id>` (pure)."""
    if not parole:
        return None
    if sans_fil(parole):
        return "%s %s" % (parole["source"], parole.get("ref_externe") or parole["canal_msg"])
    return "fil %s msg %s" % (parole["canal_fil"], parole["canal_msg"])


def lire_reference(reference):
    """`fil 10 msg 42` / `thread 10 msg 42` / `10/42` -> (fil, msg); `notes 42` -> ("notes", "42"); else Refus."""
    if reference is None or not str(reference).strip():
        raise Refus("parole_absente", i18n.t("refus.parole.absente"), i18n.t("regle.parole_titulaire"))
    for canal in CANAUX_PAROLE.values():
        ref = canal.analyser(str(reference)) if canal.analyser else None
        if ref is not None:
            return canal.nom, ref
    ref = regles.analyser_reference_parole(str(reference))
    if ref is None:
        raise Refus("parole_absente", i18n.t("refus.parole.illisible", ref=reference),
                    i18n.t("regle.parole_titulaire"))
    return ref


def refuser_fil_sans_pont(conf, reference):
    """Without an active bridge (`[notification] mode != bridge`), thread/channel references are refused."""
    m = notification.mode(conf)
    if m != "bridge":
        raise Refus("parole_hors_mode",
                    i18n.t("refus.parole.hors_mode", ref=str(reference).strip(), mode=m),
                    i18n.t("regle.parole_titulaire"))


def controler(con, ctx, fil, msg, lanceur=None):
    """Verify a bridge consent (unless already cached as `verifiee`), store and return the `parole` row."""
    existante = depot.un(con, "SELECT * FROM parole WHERE canal_fil=? AND canal_msg=?", (fil, msg))
    if existante and existante["statut_verif"] == "verifiee":
        return existante
    conf = ctx.conf
    auteur_attendu = config.exiger(conf, "bridge", "owner_author")
    try:
        message = pont.read(conf, fil, msg, lanceur=lanceur)
    except ErreurExterne as e:
        if "refus" in str(e).lower() or "denied" in str(e).lower():
            raise Refus("parole_non_verifiable",
                        i18n.t("refus.parole.pont_refus", fil=fil, detail=str(e).strip()[:200]),
                        i18n.t("regle.parole_titulaire"))
        raise
    v = regles.verifier_parole(message, fil, auteur_attendu)
    maintenant = ctx.maintenant()
    valeurs = {"auteur": v["auteur"], "dite_le": v["dite_le"], "citation": v["citation"],
               "statut_verif": v["statut"], "verifiee_le": maintenant}
    if existante:
        con.execute("UPDATE parole SET auteur=?, dite_le=?, citation=?, statut_verif=?, verifiee_le=? WHERE id=?",
                    (valeurs["auteur"], valeurs["dite_le"], valeurs["citation"], valeurs["statut_verif"],
                     valeurs["verifiee_le"], existante["id"]))
        pid = existante["id"]
    else:
        pid = depot.inserer(con, "parole", dict(valeurs, canal_fil=fil, canal_msg=msg, source="bridge"))
    return depot.un(con, "SELECT * FROM parole WHERE id=?", (pid,))


def controler_notes(con, ctx, ref):
    """Verify a consent from the owner's self-notes chat locally in SQLite (no external bridge)."""
    ref = str(ref)
    message = None
    if len(ref) >= SEUIL_ID_GRAPH:
        message = depot.un(con, "SELECT * FROM message WHERE ref_message=?", (ref,))
    if message is None and len(ref) < SEUIL_ID_GRAPH:
        message = depot.un(con, "SELECT * FROM message WHERE id=?", (int(ref),))
    canal = depot.un(con, "SELECT type FROM canal WHERE id=?", (message["canal_id"],)) if message else None
    envoye = bool(message and message.get("ref_message") and depot.un(
        con, "SELECT 1 AS x FROM envoi WHERE ref_message=?", (message["ref_message"],)))
    v = regles.verifier_parole_notes(message, canal and canal["type"], envoye)
    if v["statut"] != "verifiee":
        code = "parole_non_verifiee" if v["statut"] == "introuvable" else "auteur_faux"
        raise Refus(code, i18n.t("refus.parole.notes_refusee", ref=ref, raison=v["raison"]),
                    i18n.t("regle.parole_notes"))
    existante = depot.un(con, "SELECT * FROM parole WHERE canal_fil=0 AND canal_msg=?", (message["id"],))
    if existante and existante["statut_verif"] == "verifiee" and existante.get("source") == "notes":
        return existante
    valeurs = {"auteur": "titulaire (notes)", "dite_le": v["dite_le"], "citation": v["citation"],
               "statut_verif": "verifiee", "verifiee_le": ctx.maintenant(), "source": "notes",
               "ref_externe": message["ref_message"]}
    pid = depot.inserer(con, "parole", dict(valeurs, canal_fil=0, canal_msg=message["id"]))
    return depot.un(con, "SELECT * FROM parole WHERE id=?", (pid,))


# ---------------------------------------------------------------- consent channels
# `bridge` is the external control channel (`fil N msg M` / `thread N msg M`). Any registered local consent
# channel designates an owner message already in SQLite (`canal_fil=0`, `canal_msg=message.id`, `source=name`).

class CanalParole(NamedTuple):
    nom: str
    controler: object          # (con, ctx, reference) -> verified `parole` row, or Refus
    analyser: object = None    # (text) -> reference | None; None uses `regles.analyser_reference_parole`


CANAUX_PAROLE = {}


def enregistrer_canal_parole(nom, controler, analyser=None):
    if nom == "bridge":
        raise ValueError("`bridge` is the default external control channel and cannot be overridden")
    CANAUX_PAROLE[nom] = CanalParole(nom, controler, analyser)


def retirer_canal_parole(nom):
    if nom != "notes":
        CANAUX_PAROLE.pop(nom, None)


enregistrer_canal_parole("notes", controler_notes)


def exiger(con, ctx, reference, verifier=True, lanceur=None):
    """Return a verified `parole.id`, or raise Refus."""
    fil, msg = lire_reference(reference)
    if fil in CANAUX_PAROLE:
        return CANAUX_PAROLE[fil].controler(con, ctx, msg)["id"]
    refuser_fil_sans_pont(ctx.conf, reference)
    if not verifier:
        existante = depot.un(con, "SELECT * FROM parole WHERE canal_fil=? AND canal_msg=?", (fil, msg))
        if existante:
            return existante["id"]
        return depot.inserer(con, "parole", {"canal_fil": fil, "canal_msg": msg, "source": "bridge", "statut_verif": "non_verifiee"})
    fil_titulaire = config.exiger(ctx.conf, "bridge", "owner_channel")
    if str(fil) != str(fil_titulaire):
        ctx.avertir(i18n.t("warn.parole.hors_fil", fil=fil, fil_titulaire=fil_titulaire))
    ligne = controler(con, ctx, fil, msg, lanceur=lanceur)
    r = refus_pour(ligne["statut_verif"], ligne.get("auteur"), config.exiger(ctx.conf, "bridge", "owner_author"))
    if r:
        raise Refus(r[0], r[1], "parole fil %s msg %s" % (fil, msg))
    return ligne["id"]


def _notes_posterieure(parole, question_le):
    """True if the self-notes consent timestamp is strictly after the question timestamp (pure)."""
    if not question_le or not parole.get("dite_le"):
        return True
    return temps.analyser(parole["dite_le"]) > temps.analyser(question_le)


def refus_liaison_decision(parole, fil_titulaire, canal_msg_proposition, deja_utilisee, question_le=None):
    """Refusals (list) for a consent deciding a proposal (pure)."""
    refus = []
    regle = i18n.t("regle.parole_liaison")
    if canal_msg_proposition is not None:
        if sans_fil(parole):
            if not _notes_posterieure(parole, question_le):
                refus.append({"code": "parole_anterieure", "regle": regle,
                              "raison": i18n.t("refus.parole.anterieure_notes",
                                               dite_le=parole.get("dite_le"), question_le=question_le)})
        elif str(parole["canal_fil"]) != str(fil_titulaire):
            refus.append({"code": "parole_hors_fil", "regle": regle,
                          "raison": i18n.t("refus.parole.hors_fil",
                                           fil=parole["canal_fil"], fil_titulaire=fil_titulaire)})
        elif int(parole["canal_msg"]) <= int(canal_msg_proposition):
            refus.append({"code": "parole_anterieure", "regle": regle,
                          "raison": i18n.t("refus.parole.anterieure_pont",
                                           msg=parole["canal_msg"], question=canal_msg_proposition)})
    if deja_utilisee:
        refus.append({"code": "parole_deja_utilisee", "regle": regle,
                      "raison": i18n.t("refus.parole.deja_utilisee")})
    return refus


def refus_liaison_surcharge(parole, fil_titulaire, deja_utilisee):
    """Refusals (list) for a consent authorizing a signature-mark override (pure)."""
    refus = []
    regle = i18n.t("regle.parole_surcharge")
    if not sans_fil(parole) and str(parole["canal_fil"]) != str(fil_titulaire):
        refus.append({"code": "parole_hors_fil", "regle": regle,
                      "raison": i18n.t("refus.parole.hors_fil_surcharge",
                                       fil=parole["canal_fil"], fil_titulaire=fil_titulaire)})
    if deja_utilisee:
        refus.append({"code": "parole_deja_utilisee", "regle": regle,
                      "raison": i18n.t("refus.parole.deja_utilisee_surcharge")})
    return refus
