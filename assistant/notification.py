"""Notification adapter: `[notification] mode = notes | command | bridge`, default `notes`.

Three notification gestures route through this module:
- Agent wake-up (`collecte`, via `notifieur`):
  - `notes`: a marked line in the owner's self-notes chat;
  - `command` (FR alias `commande`): runs `[notification] commande_reveil` WITHOUT a shell, wake line as last arg;
  - `bridge`: invokes the external JSON stdin/stdout bridge (`assistant/pont.py`, action `wake`).
- Proposal cards (`services_envoi.proposer`) and automated-send reports:
  - `bridge`: `pont.ask` / `pont.post` on `[bridge] owner_channel`;
  - `notes` and `command`: the owner's self-notes chat.

`ecrire_notes` is the ONLY outbound write the code performs on its own (without an agent). It is safe because:
- single channel: the owner's self-notes chat (type `notes`, listed in `[collecte] chats_notes`);
- always marked (`marquee`): anti-loop guard so the collector recognizes it as an assistant message;
- goes through the exact same pre-flight, audit log, and `envoi` row path;
- respects the `auto suspendre` kill switch and hourly rate limit (`plafond_heure`).
"""
import json
import shlex
import subprocess
from datetime import timedelta

from . import i18n, pont as pont_mod
from .connecteurs import registre
from .erreurs import ErreurExterne, ErreurUsage, Refus
from .noyau import depot, preflight as pfl, regles, temps

MODES = ("notes", "command", "bridge")
_MODE_ALIASES = {"commande": "command"}
DELAI_DEFAUT_S = 30
PLAFOND_DEFAUT = 20
RETOUR_RETENU = "retenu"        # prefix of `reveil.notify_detail` when held by hourly rate limit
MOTIF_HORS_PONT = "sans_pont"


# ====================================================================== settings (pure)

def mode(conf):
    """Owner notification mode; defaults to `notes`. Unknown value raises ErreurUsage (never guessed)."""
    m = (conf.get("notification", "mode", fallback="notes") or "notes").strip().lower()
    m = _MODE_ALIASES.get(m, m)
    if m not in MODES:
        raise ErreurUsage(i18n.t("erreur.notification.mode_inconnu", mode=m, modes=" | ".join(MODES)))
    return m


def avec_pont(conf):
    return mode(conf) == "bridge"


def exiger_pont(conf, quoi):
    """Explicit refusal for features that require an external control-channel bridge."""
    m = mode(conf)
    if m != "bridge":
        raise Refus(MOTIF_HORS_PONT, i18n.t("refus.notification.hors_pont", quoi=quoi, mode=m),
                    "[notification] mode")


def fil_titulaire(conf):
    """Owner control channel id in `bridge` mode (required setting); None otherwise."""
    if not avec_pont(conf):
        return None
    from . import config
    return config.exiger(conf, "bridge", "owner_channel")


def plafond_heure(conf):
    try:
        return max(1, int(conf.get("notification", "plafond_heure", fallback=str(PLAFOND_DEFAUT))))
    except ValueError:
        raise ErreurUsage(i18n.t("erreur.notification.plafond_invalide"))


def ref_notes(conf):
    """Reference of the owner's self-notes chat: first entry of `[collecte] chats_notes`; ErreurUsage if empty."""
    refs = [r.strip() for r in (conf.get("collecte", "chats_notes", fallback="") or "").split(",") if r.strip()]
    if not refs:
        raise ErreurUsage(i18n.t("erreur.notification.chats_notes_vide"))
    return refs[0]


# ====================================================================== pure decisions & formatting

def decider(suspendu, envoyees_heure, plafond):
    """Decide whether to emit a notification: {"envoyer": bool, "raison": str|None} (pure)."""
    if suspendu:
        return {"envoyer": False, "raison": "suspendu : interrupteur `auto suspendre` posé, rien ne part"}
    if envoyees_heure >= plafond:
        return {"envoyer": False, "raison": "%s : plafond de %d notifications par heure atteint" % (RETOUR_RETENU, plafond)}
    return {"envoyer": True, "raison": None}


def texte_avec_retenues(texte, retenues):
    """Prepend a summary line when previous notifications were held by the hourly rate limit (pure)."""
    if not retenues:
        return texte
    return "%d notification(s) retenue(s) par le plafond : voir `visum reveil lister`.\n%s" % (retenues, texte)


def texte_carte(texte_question, options, reco):
    """Format a proposal card for the self-notes chat (pure). Signature mark is applied by `ecrire_notes`."""
    lignes = [texte_question, "", "Options :"]
    for i, o in enumerate(options or [], 1):
        lignes.append("%d. %s%s" % (i, o, " (recommandé)" if reco == i else ""))
    lignes += ["", "Répondre ici même : votre message vaut décision (parole « notes <id> »)."]
    return "\n".join(lignes)


def argv_commande(conf, ligne):
    """Build wake command argv in `command` mode (parsed via shlex, never shell=True)."""
    brut = (conf.get("notification", "commande_reveil", fallback="") or "").strip()
    if not brut:
        raise ErreurUsage("réglage [notification] commande_reveil absent : rien à lancer pour réveiller l'agent")
    try:
        argv = shlex.split(brut)
    except ValueError as e:
        raise ErreurUsage("réglage [notification] commande_reveil illisible (%s)" % e)
    return argv + [ligne]


def delai_commande(conf):
    try:
        return max(1, int(conf.get("notification", "delai_s", fallback=str(DELAI_DEFAUT_S))))
    except ValueError:
        raise ErreurUsage("réglage [notification] delai_s : un entier attendu")


# ====================================================================== `command` mode

def executer_commande(argv, delai_s, executeur=None):
    """Run `argv` without shell; return (ok, output)."""
    executeur = executeur or subprocess.run
    try:
        p = executeur(argv, capture_output=True, text=True, timeout=delai_s, shell=False)
    except FileNotFoundError:
        return False, "commande de réveil introuvable : %s" % argv[0]
    except subprocess.TimeoutExpired:
        return False, "commande de réveil arrêtée après %d s" % delai_s
    except OSError as e:
        return False, "commande de réveil non lancée : %s" % e
    sortie = ((p.stdout or "") + (p.stderr or "")).strip()
    if p.returncode != 0:
        return False, ("code %s : %s" % (p.returncode, sortie)).strip()
    return True, sortie


class Commande:
    """Wake notifier for `command` mode: same interface as `pont` (`signe(conf, ligne)`)."""

    def __init__(self, executeur=None):
        self.executeur = executeur

    def signe(self, conf, texte):
        ligne = (texte or "").strip()
        if not ligne:
            return False, "refus : ligne de réveil vide"
        return executer_commande(argv_commande(conf, ligne), delai_commande(conf), self.executeur)


# ====================================================================== `notes` mode: single guarded gate

def _connecteur():
    from . import services_envoi
    return services_envoi._connecteur()


def _envoyees_heure(con, canal_id, maintenant):
    depuis = temps.vers_utc_iso(temps.analyser(maintenant) - timedelta(hours=1))
    return depot.un(con, "SELECT COUNT(*) AS n FROM envoi WHERE canal_id=? AND message_id IS NULL AND proposition_id IS NULL "
                         "AND simule=0 AND le>?", (canal_id, depuis))["n"]


def _retenues(con):
    """Wake-ups still held by the hourly rate limit (not yet acknowledged)."""
    return depot.un(con, "SELECT COUNT(*) AS n FROM reveil WHERE notify_ok=0 AND notify_detail LIKE ? "
                         "AND pris_en_compte_le IS NULL", (RETOUR_RETENU + "%",))["n"]


def ecrire_notes(con, ctx, texte, nature, connecteur=None):
    """Write marked `texte` to the owner's self-notes chat. Refuses in `bridge` mode before any I/O."""
    from . import services_envoi as se, services_preflight as sp
    m = mode(ctx.conf)
    if m == "bridge":
        raise ErreurUsage("self-notes notification is only available when [notification] mode is notes or command (not bridge)")
    if not (texte or "").strip():
        return {"ok": False, "raison": "notification vide", "envoi_id": None, "ref_message": None}
    ref = ref_notes(ctx.conf)
    canal = depot.un(con, "SELECT * FROM canal WHERE ref_externe=? AND type='notes' AND systeme=?", (ref, registre.systeme()))
    if canal is None:
        return {"ok": False, "raison": "chat de notes %s inconnu en base (pas encore collecté)" % ref,
                "envoi_id": None, "ref_message": None}
    maintenant = ctx.maintenant()
    d = decider(depot.reglage(con, "auto_suspendu", "0") == "1", _envoyees_heure(con, canal["id"], maintenant),
                plafond_heure(ctx.conf))
    if not d["envoyer"]:
        return {"ok": False, "raison": d["raison"], "envoi_id": None, "ref_message": None}
    texte = texte_avec_retenues(texte.strip(), _retenues(con))
    texte_marque = regles.marquer_texte(texte, "marquee", None)
    html = se.html_message(texte, "marquee")
    with depot.transaction(con):
        pid = depot.inserer(con, "preflight", {
            "expire_le": pfl.calculer_expiration(maintenant), "action": "message", "canal_id": canal["id"],
            "destinataires": "[]", "sujet_texte": "notification : %s" % nature, "engagement": "non",
            "mode": json.dumps({"envoi": "auto", "marque": "marquee", "notification": m}), "etat": "confirme",
            "texte_sha256": pfl.hash_texte(texte), "texte_confirme": texte, "confirme_le": maintenant, "par": "code"})
        ligne_pf = depot.un(con, "SELECT * FROM preflight WHERE id=?", (pid,))
        autorisation = sp.autorisation_envoi(ligne_pf, ref, maintenant)
        envoi_id = depot.inserer(con, "envoi", {
            "canal_id": canal["id"], "mode": "auto", "marque": "marquee", "taille": len(texte_marque),
            "le": maintenant, "simule": 0})
        sp.consommer(con, ligne_pf, pfl.hash_texte(texte), maintenant, envoi_id)
    conn = connecteur or _connecteur()
    parole = "notification %s (code) ; %s" % (nature, sp.libelle_reference(pid))
    try:
        res = conn.envoyer_chat(ref, html, html=True, autorisation=autorisation) or {}
        if (res.get("http") or 0) >= 300:
            raise ErreurExterne("%s a répondu HTTP %s" % (registre.libelle(), res.get("http")))
    except Exception as e:
        if se.echec_certain(e):
            se._liberer(con, envoi_id)
            with depot.transaction(con):
                con.execute("UPDATE preflight SET etat='annule' WHERE id=?", (pid,))
            return {"ok": False, "raison": "notification non partie : %s" % e, "envoi_id": None, "ref_message": None}
        se._journaliser(ctx, se._chemin_journal(), maintenant, "teams-chat-incertain", canal.get("titre") or ref, parole,
                        texte_marque)
        return {"ok": False, "raison": "notification incertaine (envoi #%d gardé) : %s" % (envoi_id, e),
                "envoi_id": envoi_id, "ref_message": None}
    gid = res.get("ref_message")
    se._journaliser(ctx, se._chemin_journal(), maintenant, "teams-chat", canal.get("titre") or ref, parole, texte_marque)
    with depot.transaction(con):
        con.execute("UPDATE envoi SET ref_message=?, http=? WHERE id=?", (gid, res.get("http"), envoi_id))
        if gid:
            depot.lier(con, "envoi", envoi_id, registre.systeme(), "message", gid)
    return {"ok": True, "raison": None, "envoi_id": envoi_id, "ref_message": gid}


class Notes:
    """Wake notifier for `notes` mode: same interface as `pont` (`signe(conf, ligne)`)."""

    def __init__(self, con, ctx, connecteur=None):
        self.con, self.ctx, self.connecteur = con, ctx, connecteur

    def signe(self, conf, texte):
        r = ecrire_notes(self.con, self.ctx, texte, "réveil", self.connecteur)
        return r["ok"], (("envoi #%s" % r["envoi_id"]) if r["ok"] else r["raison"])


# ====================================================================== service entrypoints

def notifieur(con, ctx, connecteur=None, executeur=None):
    """Return the active wake notifier for the collector."""
    m = mode(ctx.conf)
    if m == "bridge":
        return pont_mod
    if m == "command":
        return Commande(executeur)
    return Notes(con, ctx, connecteur)


def poser_proposition(con, ctx, texte_question, options, reco, resume, connecteur=None):
    """Post a proposal card to the owner via the active control channel (`bridge` or `notes`)."""
    if avec_pont(ctx.conf):
        fil = fil_titulaire(ctx.conf)
        res = pont_mod.ask(ctx.conf, fil, texte_question, options=options, recommended=reco, summary=resume)
        return {"canal": "bridge", "fil": fil, "message_id": res["message_id"]}
    r = ecrire_notes(con, ctx, texte_carte(texte_question, options, reco), resume, connecteur)
    if not r["ok"]:
        raise ErreurExterne(r["raison"])
    return {"canal": "notes", "envoi_id": r["envoi_id"], "ref_message": r["ref_message"]}


def compte_rendu(con, ctx, texte, resume, connecteur=None):
    """Post an automated-send report to the owner via the active control channel (`bridge` or `notes`)."""
    if avec_pont(ctx.conf):
        fil = fil_titulaire(ctx.conf)
        r = pont_mod.post(ctx.conf, fil, texte, summary=resume)
        return {"canal": "bridge", "fil": fil, "message_id": r["message_id"]}
    r = ecrire_notes(con, ctx, texte, resume, connecteur)
    if not r["ok"]:
        raise ErreurExterne(r["raison"])
    return {"canal": "notes", "envoi_id": r["envoi_id"], "ref_message": r["ref_message"]}
