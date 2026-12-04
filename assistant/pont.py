"""Generic external control-channel bridge (`ChannelBridge`) over JSON stdin/stdout.

Config (`assistant.ini`):
    [bridge]
    cmd = /path/to/bridge-script        # executable + optional args (parsed via shlex, never shell=True)
    channel = ...                       # wake/control channel id (optional)
    owner_channel = ...                 # owner channel id (consent, questions, reports)
    owner_author = ...                  # expected owner handle for consent verification
    timeout_s = 60                      # subprocess timeout in seconds (default 60)

JSON contract on stdin -> stdout (4 actions):
    1. {"action": "wake", "text": "..."}
       -> {"ok": true} | {"ok": false, "error": "..."}
    2. {"action": "post", "channel": "...", "text": "...", "summary": "...", "reply_to": ...}
       -> {"ok": true, "message_id": ...}
    3. {"action": "ask", "channel": "...", "text": "...", "options": [...], "recommended": 1,
        "summary": "...", "to": "..."}
       -> {"ok": true, "message_id": ...}
    4. {"action": "read", "channel": "...", "message_id": ...}
       -> {"ok": true, "message": {"id": ..., "author": ..., "text": ..., "created_at": ...}}
          (or {"ok": true, "message": null})
"""
import json
import os
import shlex
import subprocess

from .erreurs import ErreurExterne, ErreurUsage

DELAI_DEFAUT_S = 60
SIGNE_MAX = 200
RESUME_MAX = 200
LANCEUR_DEFAUT = None     # injectable for tests: lanceur(argv: list[str], entree: str, timeout: int) -> (code, stdout, stderr)


def commande_pont(conf):
    """Parse `[bridge] cmd` (fallback `[notification] bridge_cmd`) without invoking a shell."""
    brut = (conf.get("bridge", "cmd", fallback="") or "").strip()
    if not brut:
        brut = (conf.get("notification", "bridge_cmd", fallback="") or "").strip()
    if not brut:
        raise ErreurUsage("missing [bridge] cmd setting: configure the external bridge executable")
    try:
        argv = shlex.split(brut)
    except ValueError as e:
        raise ErreurUsage("invalid [bridge] cmd setting (%s)" % e)
    if not argv:
        raise ErreurUsage("missing [bridge] cmd setting: configure the external bridge executable")
    argv[0] = os.path.expanduser(argv[0])
    return argv


def delai_pont(conf):
    brut = (conf.get("bridge", "timeout_s", fallback="") or "").strip()
    if not brut:
        return DELAI_DEFAUT_S
    try:
        return max(1, int(brut))
    except ValueError:
        raise ErreurUsage("invalid [bridge] timeout_s: expected positive integer")


def lanceur_reel(argv, entree, timeout=DELAI_DEFAUT_S):
    """Run `argv` with JSON `entree` on stdin; return (code, stdout, stderr)."""
    try:
        p = subprocess.run(argv, input=entree, capture_output=True, text=True, timeout=timeout, shell=False)
    except FileNotFoundError:
        raise ErreurExterne("bridge executable not found: %s" % argv[0])
    except subprocess.TimeoutExpired:
        raise ErreurExterne("bridge command timed out after %d s" % timeout)
    except OSError as e:
        raise ErreurExterne("failed to launch bridge command: %s" % e)
    return p.returncode, p.stdout, p.stderr


def _lanceur(lanceur):
    return lanceur or LANCEUR_DEFAUT or lanceur_reel


def analyser_reponse(code, sortie, erreur=""):
    """Pure parser for a bridge JSON stdout response -> {"ok", "data", "error"}."""
    sortie = (sortie or "").strip()
    erreur = (erreur or "").strip()
    if code != 0:
        msg = erreur or sortie or ("exit code %s" % code)
        return {"ok": False, "data": None, "error": msg}
    if not sortie:
        return {"ok": False, "data": None, "error": erreur or "empty bridge response"}
    try:
        data = json.loads(sortie)
    except ValueError as e:
        return {"ok": False, "data": None, "error": "invalid JSON from bridge (%s): %s" % (e, sortie[:200])}
    if not isinstance(data, dict):
        return {"ok": False, "data": None, "error": "bridge JSON response must be an object"}
    if not data.get("ok"):
        return {"ok": False, "data": data, "error": str(data.get("error") or erreur or "bridge returned ok=false")}
    return {"ok": True, "data": data, "error": None}


def appeler(conf, payload, lanceur=None):
    """Invoke the configured bridge with JSON `payload` and return parsed dict."""
    argv = commande_pont(conf)
    timeout = delai_pont(conf)
    fn = _lanceur(lanceur)
    entree = json.dumps(payload, ensure_ascii=False)
    try:
        code, out, err = fn(argv, entree, timeout)
    except TypeError:
        code, out, err = fn(argv, entree)
    return analyser_reponse(code, out, err)


def _exiger_ok(res):
    if not res["ok"]:
        raise ErreurExterne(res["error"])
    return res["data"]


# ---------------------------------------------------------------- 4 JSON actions

def wake(conf, text, lanceur=None):
    """Action 1: wake the agent (`{"action": "wake", "text": "..."}`). Returns (ok: bool, detail: str)."""
    ligne = (text or "").strip()
    if not ligne:
        return False, "refused: empty wake text"
    if len(ligne) > SIGNE_MAX:
        return False, "refused: wake text exceeds %d chars (%d)" % (SIGNE_MAX, len(ligne))
    try:
        res = appeler(conf, {"action": "wake", "text": ligne}, lanceur=lanceur)
    except (ErreurUsage, ErreurExterne) as e:
        return False, str(e)
    if res["ok"]:
        return True, str((res["data"] or {}).get("detail") or "ok")
    return False, res["error"] or "bridge wake failed"


# Alias for collector compatibility (`notifieur.signe(conf, texte)`)
signe = wake


def post(conf, channel, text, summary=None, reply_to=None, lanceur=None):
    """Action 2: post a message (`{"action": "post", ...}`). Returns {"ok": True, "message_id": ...}."""
    payload = {"action": "post", "channel": str(channel), "text": text}
    if summary:
        payload["summary"] = summary[:RESUME_MAX]
    if reply_to is not None:
        payload["reply_to"] = reply_to
    data = _exiger_ok(appeler(conf, payload, lanceur=lanceur))
    return {"ok": True, "message_id": data.get("message_id"), "donnees": data}


ecrire = post


def ask(conf, channel, text, options=None, recommended=None, summary=None, to=None, lanceur=None):
    """Action 3: ask the owner (`{"action": "ask", ...}`). Returns {"ok": True, "message_id": ...}."""
    payload = {"action": "ask", "channel": str(channel), "text": text}
    if options:
        payload["options"] = list(options)
    if recommended is not None:
        payload["recommended"] = int(recommended)
    if summary:
        payload["summary"] = summary[:RESUME_MAX]
    if to:
        payload["to"] = to
    data = _exiger_ok(appeler(conf, payload, lanceur=lanceur))
    return {"ok": True, "message_id": data.get("message_id"), "donnees": data}


def question(conf, fil, texte, options=None, recommande=None, resume=None, pour=None, lanceur=None):
    return ask(conf, fil, texte, options=options, recommended=recommande, summary=resume, to=pour, lanceur=lanceur)


def read(conf, channel, message_id, lanceur=None):
    """Action 4: read a message for consent verification (`{"action": "read", ...}`). Returns message dict or None."""
    payload = {"action": "read", "channel": str(channel), "message_id": message_id}
    data = _exiger_ok(appeler(conf, payload, lanceur=lanceur))
    msg = data.get("message")
    if msg is None:
        return None
    if not isinstance(msg, dict):
        raise ErreurExterne("bridge read returned invalid message object")
    return msg


lire_message = read
