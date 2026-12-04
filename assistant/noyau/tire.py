"""Essai du réveil tiré (pur) : classer une échéance de réveil périodique, en faire le bilan.

À côté du signe (qui reste inchangé), un réveil périodique donne un tour à l'assistant ; il lance alors
`assistant reveil tire`. Chaque réveil de la collecte (hors ombre) assez ancien (`GRACE_S` : le signe a eu le temps
d'arriver) et pas encore classé l'est une fois, à la première échéance qui le voit :
- `vu_par_signe` : déjà pris en compte (`reveil voir` ou `reveil clore`) : le signe a suffi ;
- `rate_par_signe` : pas encore pris en compte : sans le tirer, il attendrait encore.
L'échéance prend l'issue la plus grave : `rate_par_signe` > `vu_par_signe` > `rien`. Aucune horloge : `maintenant` est
toujours un argument (UTC ISO).
"""
from datetime import timedelta

from . import temps

GRACE_S = 120                 # un réveil plus jeune attend l'échéance suivante (le signe part avec la passe)
FENETRE_INITIALE_S = 15 * 60  # première échéance de l'essai : les réveils des 15 dernières minutes
TROU_S = 15 * 60              # deux échéances du même jour plus espacées : au moins une échéance manquée
ISSUES = ("rien", "vu_par_signe", "rate_par_signe")


def _ecart_s(a, b):
    return int((temps.analyser(b) - temps.analyser(a)).total_seconds())


def debut_fenetre(echeances, maintenant):
    """Depuis quand regarder les réveils : 15 min avant la première échéance de l'essai (ou avant maintenant)."""
    premier = min((e["le"] for e in echeances), default=maintenant)
    return temps.vers_utc_iso(temps.analyser(premier) - timedelta(seconds=FENETRE_INITIALE_S))


def classer(reveils, deja_classes, debut, maintenant, grace_s=GRACE_S):
    """Issue d'une échéance. `reveils` : dicts id, le, motif, notify_ok, pris_en_compte_le ; `deja_classes` : ids classés
    par une échéance précédente ; `debut` : UTC ISO, les réveils plus anciens sont ignorés.

    Rend {"issue", "reveils": [{"id","motif","issue","age_s","signe_ok","vu_apres_s"}], "en_attente": [ids]}.
    `age_s` : âge du réveil à l'échéance (pour un raté, le retard qu'a rattrapé le tirer) ; `vu_apres_s` : délai entre le
    réveil et sa prise en compte (vu par le signe) ; `signe_ok` : `notify_ok` (1 émis, 0 refusé, None jamais tenté)."""
    deja = set(deja_classes)
    classes, attente = [], []
    for r in sorted(reveils, key=lambda r: (r["le"], r["id"])):
        if r["id"] in deja or r["le"] < debut or r["le"] > maintenant:
            continue
        age = _ecart_s(r["le"], maintenant)
        pris = r.get("pris_en_compte_le")
        if pris and pris <= maintenant:
            classes.append({"id": r["id"], "motif": r["motif"], "issue": "vu_par_signe", "age_s": age,
                            "signe_ok": r.get("notify_ok"), "vu_apres_s": max(0, _ecart_s(r["le"], pris))})
        elif age < grace_s:
            attente.append(r["id"])
        else:
            classes.append({"id": r["id"], "motif": r["motif"], "issue": "rate_par_signe", "age_s": age,
                            "signe_ok": r.get("notify_ok"), "vu_apres_s": None})
    issue = max((c["issue"] for c in classes), key=ISSUES.index, default="rien")
    return {"issue": issue, "reveils": classes, "en_attente": attente}


def _mediane(valeurs):
    v = sorted(valeurs)
    if not v:
        return None
    m = len(v) // 2
    return v[m] if len(v) % 2 else (v[m - 1] + v[m]) // 2


def bilan(echeances):
    """Bilan de l'essai. `echeances` : dicts le (UTC ISO), issue, reveils (comme `classer`).

    Rend les comptes par issue, les réveils vus et ratés (le détail des ratés), le délai du signe quand il a suffi
    (médiane, max, en secondes) et les trous : deux échéances consécutives du même jour local, toutes deux dans le
    créneau (8h-20h, jours ouvrés), espacées de plus de `TROU_S` (une échéance au moins n'a pas sonné ou pas été notée)."""
    ech = sorted(echeances, key=lambda e: e["le"])
    par_issue = {i: 0 for i in ISSUES}
    vus, rates = [], []
    for e in ech:
        par_issue[e["issue"]] = par_issue.get(e["issue"], 0) + 1
        for r in e.get("reveils") or []:
            (vus if r["issue"] == "vu_par_signe" else rates).append(dict(r, echeance=e["le"]))
    trous = []
    for a, b in zip(ech, ech[1:]):
        if (temps.jour_local(a["le"]) == temps.jour_local(b["le"]) and temps.en_creneau(temps.analyser(a["le"]))
                and temps.en_creneau(temps.analyser(b["le"])) and _ecart_s(a["le"], b["le"]) > TROU_S):
            trous.append({"de": a["le"], "a": b["le"], "minutes": _ecart_s(a["le"], b["le"]) // 60})
    delais = [r["vu_apres_s"] for r in vus if r.get("vu_apres_s") is not None]
    return {"echeances": len(ech), "premiere": ech[0]["le"] if ech else None, "derniere": ech[-1]["le"] if ech else None,
            "par_issue": par_issue, "reveils_vus_par_signe": len(vus), "reveils_rates_par_signe": len(rates),
            "rates": [{"reveil": r["id"], "motif": r["motif"], "retard_s": r["age_s"], "signe_ok": r["signe_ok"],
                       "echeance": r["echeance"]} for r in rates],
            "delai_signe_s": {"mediane": _mediane(delais), "max": max(delais) if delais else None},
            "trous": trous}
