"""Ontologie relationnelle pure : espaces, comptes, outils et filtrage CLI.

Parse `[espace.<slug>]` et `[compte.<slug>]` dans `assistant.ini`, tout en restant 100 % rétrocompatible
avec une configuration mono-connecteur (`[connecteur] module = m365|gmail`) ou `[connecteurs] actifs = m365, gmail`.
Aucun I/O, aucun appel réseau : fonctions pures testables isolément.
"""
CATEGORIES_ESPACE = ("perso", "pro", "autre")
MODES_ENVOI = ("brouillon", "direct")
OUTILS_PAR_PROVIDER = {
    "m365": ("outlook", "teams", "outlook_cal"),
    "gmail": ("gmail", "gcal"),
}


def _bool_ini(valeur, defaut=True):
    if valeur is None or str(valeur).strip() == "":
        return defaut
    return str(valeur).strip().lower() not in ("0", "false", "non", "no", "off")


def _int_ini_opt(valeur):
    if valeur is None or str(valeur).strip() == "":
        return None
    return int(str(valeur).strip())


def outil_de(provider, canal_type):
    """Dérive le nom d'outil canonique depuis `(provider, canal_type)`."""
    p = (provider or "").strip().lower()
    t = (canal_type or "").strip().lower()
    if p == "gmail":
        return "gcal" if t == "agenda" else "gmail"
    if p == "m365":
        if t == "conversation_mail":
            return "outlook"
        if t == "agenda":
            return "outlook_cal"
        return "teams"
    return p or "autre"


def lire_config(conf):
    """Extrait `(espaces, comptes)` depuis un `ConfigParser` (rétrocompatible mono- et multi-connecteurs).

    - Si des sections `[espace.<slug>]` ou `[compte.<slug>]` existent : elles font foi.
    - Sinon : crée un espace `defaut` (catégorie `pro`) et un compte par provider actif dans `[connecteurs] actifs`
      (ou `[connecteur] module` si `[connecteurs]` est absent).
    """
    espaces = {}
    comptes = []

    for section in conf.sections():
        if section.startswith("espace."):
            slug = section.split(".", 1)[1].strip()
            if not slug:
                continue
            cat = (conf.get(section, "categorie", fallback="pro") or "pro").strip().lower()
            if cat not in CATEGORIES_ESPACE:
                raise ValueError("espace.%s : catégorie inconnue « %s » (%s)"
                                 % (slug, cat, "|".join(CATEGORIES_ESPACE)))
            jo_raw = conf.get(section, "jours_ouvres_seulement", fallback="")
            espaces[slug] = {
                "slug": slug,
                "nom": (conf.get(section, "nom", fallback=slug) or slug).strip(),
                "categorie": cat,
                "actif": _bool_ini(conf.get(section, "actif", fallback="1"), True),
                "heure_debut": _int_ini_opt(conf.get(section, "heure_debut", fallback="")),
                "heure_fin": _int_ini_opt(conf.get(section, "heure_fin", fallback="")),
                "jours_ouvres_seulement": None if not str(jo_raw).strip() else _bool_ini(jo_raw, True),
            }

    for section in conf.sections():
        if section.startswith("compte."):
            slug = section.split(".", 1)[1].strip()
            if not slug:
                continue
            esp_slug = (conf.get(section, "espace", fallback="defaut") or "defaut").strip()
            if esp_slug not in espaces:
                espaces[esp_slug] = {"slug": esp_slug, "nom": esp_slug.capitalize(), "categorie": "pro", "actif": True}
            provider = (conf.get(section, "provider", fallback="m365") or "m365").strip()
            envoi_def = "direct" if provider == "m365" else "brouillon"
            envoi_mode = (conf.get(section, "envoi_mode", fallback=envoi_def) or envoi_def).strip().lower()
            if envoi_mode not in MODES_ENVOI:
                raise ValueError("compte.%s : envoi_mode inconnu « %s » (%s)"
                                 % (slug, envoi_mode, "|".join(MODES_ENVOI)))
            comptes.append({
                "slug": slug,
                "espace": esp_slug,
                "provider": provider,
                "identifiant": (conf.get(section, "identifiant", fallback="") or "").strip() or None,
                "envoi_mode": envoi_mode,
                "actif": _bool_ini(conf.get(section, "actif", fallback="1"), True),
                "dossier": (conf.get(section, "dossier", fallback="") or "").strip() or None,
                "agendas": (conf.get(section, "agendas", fallback="") or "").strip() or None,
                "chats_notes": (conf.get(section, "chats_notes", fallback="") or "").strip() or None,
            })

    if not comptes:
        if "defaut" not in espaces:
            espaces["defaut"] = {"slug": "defaut", "nom": "Défaut", "categorie": "pro", "actif": True}
        actifs_csv = ""
        if conf.has_option("connecteurs", "actifs"):
            actifs_csv = (conf.get("connecteurs", "actifs") or "").strip()
        if actifs_csv:
            providers = [x.strip() for x in actifs_csv.split(",") if x.strip()]
        else:
            providers = [(conf.get("connecteur", "module", fallback="m365") or "m365").strip()]
        vus = set()
        for prov in providers:
            if prov in vus:
                continue
            vus.add(prov)
            comptes.append({
                "slug": prov,
                "espace": "defaut",
                "provider": prov,
                "identifiant": None,
                "envoi_mode": "direct" if prov == "m365" else "brouillon",
                "actif": True,
                "dossier": None,
                "agendas": conf.get("gmail", "agendas", fallback="*") if prov == "gmail" else None,
                "chats_notes": None,
            })

    return list(espaces.values()), comptes


def filtrer_comptes(comptes, espaces_par_slug, *, espace=None, categorie=None, compte=None,
                    outil=None, connecteur=None, seulement_actifs=True):
    """Filtre une liste de comptes selon les options CLI (`--espace`, `--categorie`, `--compte`, `--outil`, `--connecteur`)."""
    out = []
    f_esp = (espace or "").strip().casefold()
    f_cat = (categorie or "").strip().casefold()
    f_cpt = (compte or "").strip().casefold()
    f_out = (outil or "").strip().casefold()
    f_con = (connecteur or "").strip().casefold()

    for c in comptes:
        esp = espaces_par_slug.get(c["espace"]) or {"slug": c["espace"], "categorie": "pro", "actif": True}
        if seulement_actifs and (not c.get("actif", True) or not esp.get("actif", True)):
            continue
        if f_esp and c["espace"].casefold() != f_esp and (esp.get("nom") or "").casefold() != f_esp:
            continue
        if f_cat and (esp.get("categorie") or "").casefold() != f_cat:
            continue
        if f_cpt and c["slug"].casefold() != f_cpt and (c.get("identifiant") or "").casefold() != f_cpt:
            continue
        if f_con and c["provider"].casefold() != f_con and c["slug"].casefold() != f_con:
            continue
        if f_out:
            outils_connus = OUTILS_PAR_PROVIDER.get(c["provider"].casefold(), (c["provider"].casefold(),))
            if f_out not in outils_connus:
                continue
        out.append(c)
    return out
