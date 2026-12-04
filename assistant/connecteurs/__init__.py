"""Fabrique & synchronisation multi-espaces / multi-comptes / multi-connecteurs.

Point d'entrée unifié :
- `espaces(conf)` / `comptes(conf)` : lit `[espace.*]` + `[compte.*]` (ou repli rétrocompatible `[connecteurs]` / `[connecteur]`) ;
- `actifs(conf)` : liste ordonnée des noms de providers actifs ;
- `charger(conf, nom=None)` : charge le connecteur demandé (ou celui d'un compte/provider, défaut = 1er actif) ;
- `synchroniser_base(con, conf)` : upsert idempotent des `espace` et `compte` en SQLite ;
- `avec_compte(compte_cfg)` : contexte qui bascule le dossier d'identifiants d'un compte multi-instance sans fuite.
"""
import contextlib
import os

from . import registre
from ..erreurs import ErreurUsage
from ..noyau import depot, espaces as esp_pur


def espaces(conf):
    return esp_pur.lire_config(conf)[0]


def comptes(conf):
    return esp_pur.lire_config(conf)[1]


def actifs(conf):
    """Liste ordonnée sans doublon des providers actifs selon `conf`."""
    esps, cpts = esp_pur.lire_config(conf)
    esp_map = {e["slug"]: e for e in esps}
    act = esp_pur.filtrer_comptes(cpts, esp_map, seulement_actifs=True)
    vus, out = set(), []
    for c in act:
        if c["provider"] not in vus:
            vus.add(c["provider"])
            out.append(c["provider"])
    return out or [registre.systeme()]


def charger(conf, nom=None):
    """Charge le module connecteur pour `nom` (slug de compte, nom de provider, ou 1er actif si None)."""
    if nom is None:
        if conf is None:
            return registre.actif()
        return registre.charger(actifs(conf)[0])
    cible = str(nom).strip()
    if conf is not None:
        for c in comptes(conf):
            if c["slug"] == cible:
                return registre.charger(c["provider"])
    return registre.charger(cible)


def synchroniser_base(con, conf):
    """Upsert idempotent des espaces et comptes de `conf` en base. Rend `{"espaces": {slug: row}, "comptes": {slug: row}}`."""
    esps, cpts = esp_pur.lire_config(conf)
    esp_rows, cpt_rows = {}, {}
    for e in esps:
        existant = depot.un(con, "SELECT * FROM espace WHERE slug=?", (e["slug"],))
        if existant is None:
            eid = depot.inserer(con, "espace", {
                "slug": e["slug"], "nom": e["nom"], "categorie": e["categorie"], "actif": int(bool(e["actif"])),
            }, tracer=False)
            existant = depot.un(con, "SELECT * FROM espace WHERE id=?", (eid,))
        else:
            con.execute("UPDATE espace SET nom=?, categorie=?, actif=? WHERE id=?",
                        (e["nom"], e["categorie"], int(bool(e["actif"])), existant["id"]))
            existant = depot.un(con, "SELECT * FROM espace WHERE id=?", (existant["id"],))
        esp_rows[e["slug"]] = existant
    for c in cpts:
        esp_id = esp_rows[c["espace"]]["id"]
        existant = depot.un(con, "SELECT * FROM compte WHERE slug=?", (c["slug"],))
        if existant is None:
            cid = depot.inserer(con, "compte", {
                "slug": c["slug"], "espace_id": esp_id, "provider": c["provider"],
                "identifiant": c.get("identifiant"), "envoi_mode": c["envoi_mode"],
                "actif": int(bool(c["actif"])),
            }, tracer=False)
            existant = depot.un(con, "SELECT * FROM compte WHERE id=?", (cid,))
        else:
            con.execute("UPDATE compte SET espace_id=?, provider=?, identifiant=COALESCE(?, identifiant), "
                        "envoi_mode=?, actif=? WHERE id=?",
                        (esp_id, c["provider"], c.get("identifiant"), c["envoi_mode"],
                         int(bool(c["actif"])), existant["id"]))
            existant = depot.un(con, "SELECT * FROM compte WHERE id=?", (existant["id"],))
        cpt_rows[c["slug"]] = dict(existant, dossier=c.get("dossier"), agendas=c.get("agendas"),
                                   chats_notes=c.get("chats_notes"), espace_slug=c["espace"],
                                   espace_categorie=esp_rows[c["espace"]]["categorie"],
                                   espace_actif=bool(esp_rows[c["espace"]]["actif"]))
    return {"espaces": esp_rows, "comptes": cpt_rows}


def compte_de_objet(con, conf, *, canal=None, evenement=None, args=None):
    """Routage automatique : déduit `(provider, compte_cfg|None)` depuis un canal, un événement ou les options CLI."""
    args = args or {}
    # 1. Option CLI explicite (--compte ou --connecteur)
    demande = (args.get("compte") or args.get("connecteur") or "").strip()
    if demande:
        if conf is not None:
            esps, cpts = esp_pur.lire_config(conf)
            esp_map = {e["slug"]: e for e in esps}
            filt = esp_pur.filtrer_comptes(
                cpts, esp_map, espace=args.get("espace"), categorie=args.get("categorie"),
                compte=args.get("compte"), outil=args.get("outil"), connecteur=args.get("connecteur"),
                seulement_actifs=False,
            )
            if len(filt) == 1:
                return filt[0]["provider"], filt[0]
            if len(filt) > 1:
                raise ErreurUsage("plusieurs comptes correspondent (%s) : préciser --compte"
                                  % ", ".join(c["slug"] for c in filt))
        return demande, None

    # 2. Depuis un événement existant en base (priorité : compte_id -> canal_id -> systeme)
    if evenement is not None and con is not None:
        if evenement.get("compte_id"):
            cpt = depot.un(con, "SELECT * FROM compte WHERE id=?", (evenement["compte_id"],))
            if cpt:
                return cpt["provider"], _enrichir_cfg(cpt, conf)
        if evenement.get("canal_id"):
            c = depot.un(con, "SELECT * FROM canal WHERE id=?", (evenement["canal_id"],))
            if c and c.get("systeme"):
                return c["systeme"], _cfg_par_id(con, c.get("compte_id"), conf)

    # 3. Depuis un canal existant en base
    if canal is not None and con is not None:
        if canal.get("compte_id"):
            cpt = depot.un(con, "SELECT * FROM compte WHERE id=?", (canal["compte_id"],))
            if cpt:
                return cpt["provider"], _enrichir_cfg(cpt, conf)
        if canal.get("systeme"):
            return canal["systeme"], None

    # 4. Filtres CLI (--espace / --categorie / --outil)
    if conf is not None and any(args.get(k) for k in ("espace", "categorie", "outil")):
        esps, cpts = esp_pur.lire_config(conf)
        esp_map = {e["slug"]: e for e in esps}
        filt = esp_pur.filtrer_comptes(
            cpts, esp_map, espace=args.get("espace"), categorie=args.get("categorie"),
            outil=args.get("outil"), seulement_actifs=True,
        )
        if not filt:
            raise ErreurUsage("aucun compte actif ne correspond aux filtres demandés")
        return filt[0]["provider"], filt[0]

    # 5. Défaut : 1er connecteur actif
    if conf is not None:
        esps, cpts = esp_pur.lire_config(conf)
        esp_map = {e["slug"]: e for e in esps}
        act = esp_pur.filtrer_comptes(cpts, esp_map, seulement_actifs=True)
        if act:
            return act[0]["provider"], act[0]
    return registre.systeme(), None


def _cfg_par_id(con, compte_id, conf):
    if not compte_id:
        return None
    cpt = depot.un(con, "SELECT * FROM compte WHERE id=?", (compte_id,))
    return _enrichir_cfg(cpt, conf) if cpt else None


def _enrichir_cfg(cpt_row, conf):
    d = dict(cpt_row)
    if conf is not None:
        for c in comptes(conf):
            if c["slug"] == cpt_row["slug"]:
                d["dossier"] = c.get("dossier")
                d["agendas"] = c.get("agendas")
                d["chats_notes"] = c.get("chats_notes")
                break
    return d


@contextlib.contextmanager
def avec_compte(compte_cfg):
    """Isole le dossier d'identifiants si `compte_cfg` porte un `dossier` dédié (ex. 2 comptes Gmail)."""
    dossier = (compte_cfg or {}).get("dossier")
    if not dossier:
        yield
        return
    dossier_abs = os.path.expanduser(dossier)
    provider = (compte_cfg or {}).get("provider") or ""
    if provider == "gmail":
        from .gmail import auth as gauth, connecteur as gconn
        ancien_dir = os.environ.get("ASSISTANT_GMAIL_DIR")
        ancien_moi = gconn._cache.get("moi")
        os.environ["ASSISTANT_GMAIL_DIR"] = dossier_abs
        gconn._cache["moi"] = None
        try:
            yield
        finally:
            if ancien_dir is None:
                os.environ.pop("ASSISTANT_GMAIL_DIR", None)
            else:
                os.environ["ASSISTANT_GMAIL_DIR"] = ancien_dir
            gconn._cache["moi"] = ancien_moi
    else:
        yield
