"""Fusion de personnes (lot N13) : règles pures. Ni base, ni réseau.

`verifier_fusion` rend les refus ; `planifier_fusion` rend, pour chaque ligne qui touche l'absorbée, ce qu'on en fait :
  reporter  la colonne passe à la gardée (UPDATE, l'id et l'historique de la ligne sont conservés)
  fermer    version en cours fermée (valide_au) avec la raison « fusion » : la gardée a déjà l'équivalent ; la ligne fermée
            est aussi reportée sur la gardée (son historique reste lisible là), sauf auto-relation (`reste`)
  ignorer   ligne laissée sur l'absorbée (archivée, donc inerte) : doublon qu'une contrainte d'unicité empêche de déplacer
Jamais de suppression : tout reste lisible et défaisable à la main. `candidats_doublons` ne fusionne rien.
"""
from . import noms

# table -> colonnes qui référencent personne(id), traitées explicitement. `versionnee` : les lignes en cours (valide_au NULL)
# sont comparées à celles de la gardée. `cle` (voir _CLES) : ce qui fait « la même chose ».
TRAITEES = {
    "identite": ("personne_id",), "personne_alias": ("personne_id",), "fait_personne": ("personne_id",),
    "confiance": ("personne_id",), "relation": ("de_personne_id", "vers_personne_id"),
    "groupe_membre": ("personne_id",), "personne_sujet": ("personne_id",), "dossier_personne": ("personne_id",),
    "canal_membre": ("personne_id",), "message": ("auteur_personne_id",), "message_destinataire": ("personne_id",),
    "evenement": ("organisateur_id",), "evenement_participant": ("personne_id",), "journal": ("personne_id",),
    "journal_personne": ("personne_id",), "regle_mode": ("personne_id",), "regle_urgence": ("personne_id",),
    "style_titulaire": ("personne_id",), "message_reaction": ("personne_id",),
}
# références polymorphes (objet_table / portee_table = 'personne', sans clé étrangère) : table -> (colonne de type, colonne id)
POLYMORPHES = {"note": ("objet_table", "objet_id"), "decision": ("portee_table", "portee_id"),
               "lien": ("objet_table", "objet_id")}
# colonnes qui référencent personne(id) et qu'on ne déplace pas, avec la raison
IGNOREES = {
    "personne.fusionnee_dans_id": "c'est la fusion elle-même",
    "fusion_personne.garde_id": "journal des fusions", "fusion_personne.absorbe_id": "journal des fusions",
}
# pas de colonne vers personne : ces tables suivent par le message (proposition, reponse_titulaire, envoi, reveil_message,
# message_statut, piece) ou stockent un texte (proposition.destinataires, preflight.destinataires : JSON éphémère,
# 20 minutes, lié par sha256 au texte confirmé : on n'y touche pas).
SANS_PERSONNE = ("proposition", "reponse_titulaire", "envoi", "reveil_message", "message_statut", "piece", "dossier",
                 "preflight", "historique")

TABLES_VERSIONNEES_FUSION = {"identite", "fait_personne", "confiance", "relation", "groupe_membre", "personne_sujet",
                             "regle_urgence", "style_titulaire", "note", "decision"}
ORDRE_CONFIANCE = ("a_qualifier", "moyenne", "haute")


def verifier_fusion(garde, absorbe, forcer_nature=False):
    """Liste de refus [{code, raison}], vide si la fusion est permise. `garde` / `absorbe` : lignes `personne`."""
    refus = []
    if garde["id"] == absorbe["id"]:
        return [{"code": "meme_personne", "raison": "la gardée et l'absorbée sont la même personne (#%s)" % garde["id"]}]
    if garde.get("est_titulaire") or absorbe.get("est_titulaire"):
        refus.append({"code": "titulaire", "raison": "Le titulaire ne se fusionne ni ne s'absorbe (est_titulaire=1 : #%s)" % (
            garde["id"] if garde.get("est_titulaire") else absorbe["id"])})
    for role, p in (("la gardée", garde), ("l'absorbée", absorbe)):
        if p.get("fusionnee_dans_id"):
            refus.append({"code": "deja_fusionnee", "raison": "%s #%s [%s] est déjà fusionnée dans #%s (`personne fusion-voir`)"
                          % (role, p["id"], p["slug"], p["fusionnee_dans_id"])})
    if garde.get("archive_le") and not garde.get("fusionnee_dans_id"):
        refus.append({"code": "garde_archivee", "raison": "la gardée #%s [%s] est archivée" % (garde["id"], garde["slug"])})
    if garde.get("nature") != absorbe.get("nature") and not forcer_nature:
        refus.append({"code": "nature_differente", "raison": "natures différentes (gardée %s, absorbée %s) : --forcer-nature si c'est voulu"
                      % (garde.get("nature"), absorbe.get("nature"))})
    return refus


def _action(table, colonne, ligne_id, action, raison=None, reste=False):
    return {"table": table, "colonne": colonne, "id": ligne_id, "action": action, "raison": raison, "reste": reste}


def _en_cours(r):
    return r.get("valide_au") is None


def _planifier_versionnee(table, colonne, garde_id, rows_garde, rows_absorbe, cle, libelle=None):
    """Lignes versionnées : l'historique de l'absorbée est reporté ; une version en cours dont la clé existe déjà en cours
    chez la gardée est fermée (raison « fusion »)."""
    presentes = {cle(r) for r in rows_garde if _en_cours(r)}
    actions = []
    for r in sorted(rows_absorbe, key=lambda x: x["id"]):
        if not _en_cours(r):
            actions.append(_action(table, colonne, r["id"], "reporter", "historique"))
            continue
        k = cle(r)
        if k in presentes:
            actions.append(_action(table, colonne, r["id"], "fermer", "fusion" + (" (%s)" % libelle(r) if libelle else "")))
        else:
            presentes.add(k)
            actions.append(_action(table, colonne, r["id"], "reporter"))
    return actions


def _cle_identite(r):
    return (r["systeme"], r["type"], (r["valeur"] or "").strip().lower())


def _cle_style(r):
    return (r.get("groupe_id"), r.get("canal_type"), r.get("canal_id"), r.get("sujet_id"), r["statut"])


def _planifier_style(garde_id, rows_garde, rows_absorbe):
    """Index unique de périmètre : au plus une ligne valide et une proposée en cours par périmètre. Conflit : la gardée
    prévaut ; les lignes `refuse` n'entrent pas dans l'index et sont reportées."""
    pris = {_cle_style(r) for r in rows_garde if _en_cours(r) and r["statut"] in ("valide", "propose")}
    actions = []
    for r in sorted(rows_absorbe, key=lambda x: x["id"]):
        if not _en_cours(r) or r["statut"] not in ("valide", "propose"):
            actions.append(_action("style_titulaire", "personne_id", r["id"], "reporter",
                                   "historique" if not _en_cours(r) else None))
        elif _cle_style(r) in pris:
            actions.append(_action("style_titulaire", "personne_id", r["id"], "fermer",
                                   "fusion (périmètre déjà couvert par la gardée, elle prévaut)"))
        else:
            pris.add(_cle_style(r))
            actions.append(_action("style_titulaire", "personne_id", r["id"], "reporter"))
    return actions


def _planifier_confiance(rows_garde, rows_absorbe):
    """Une seule confiance en cours : celle de la gardée si elle est qualifiée ; sinon celle de l'absorbée si elle l'est."""
    cg = next((r for r in rows_garde if _en_cours(r)), None)
    ca = next((r for r in rows_absorbe if _en_cours(r)), None)
    actions = [_action("confiance", "personne_id", r["id"], "reporter", "historique")
               for r in sorted(rows_absorbe, key=lambda x: x["id"]) if not _en_cours(r)]
    if ca is None:
        return actions
    if cg is None:
        actions.append(_action("confiance", "personne_id", ca["id"], "reporter"))
    elif cg["niveau"] == "a_qualifier" and ca["niveau"] != "a_qualifier":
        actions.append(_action("confiance", "personne_id", cg["id"], "fermer",
                               "fusion (confiance « %s » de la gardée remplacée par celle de l'absorbée)" % cg["niveau"]))
        actions.append(_action("confiance", "personne_id", ca["id"], "reporter", "qualifiée, remplace celle de la gardée"))
    else:
        actions.append(_action("confiance", "personne_id", ca["id"], "fermer", "fusion (celle de la gardée prévaut : %s)" % cg["niveau"]))
    return actions


def _planifier_relation(garde_id, absorbe_id, rows_garde, rows_absorbe):
    def apres(r):
        return (garde_id if r["de_personne_id"] == absorbe_id else r["de_personne_id"],
                garde_id if r["vers_personne_id"] == absorbe_id else r["vers_personne_id"])

    presentes = {(r["type"],) + (r["de_personne_id"], r["vers_personne_id"]) for r in rows_garde if _en_cours(r)}
    actions = []
    for r in sorted(rows_absorbe, key=lambda x: x["id"]):
        colonne = "de_personne_id" if r["de_personne_id"] == absorbe_id else "vers_personne_id"
        de, vers = apres(r)
        if de == vers:
            actions.append(_action("relation", colonne, r["id"], "fermer" if _en_cours(r) else "ignorer",
                                   "fusion (auto-relation entre la gardée et l'absorbée)", reste=True))
        elif not _en_cours(r):
            actions.append(_action("relation", colonne, r["id"], "reporter", "historique"))
        elif (r["type"], de, vers) in presentes:
            actions.append(_action("relation", colonne, r["id"], "fermer", "fusion (relation déjà portée par la gardée)"))
        else:
            presentes.add((r["type"], de, vers))
            actions.append(_action("relation", colonne, r["id"], "reporter"))
    return actions


def _planifier_unique(table, colonne, rows_garde, rows_absorbe, cle, raison):
    """Tables non versionnées avec unicité : le doublon exact reste sur l'absorbée (ignorer)."""
    pris = {cle(r) for r in rows_garde}
    actions = []
    for r in sorted(rows_absorbe, key=lambda x: x["id"]):
        k = cle(r)
        if k in pris:
            actions.append(_action(table, colonne, r["id"], "ignorer", raison))
        else:
            pris.add(k)
            actions.append(_action(table, colonne, r["id"], "reporter"))
    return actions


_PORTEE_REGLE = ("mandat_id", "canal_id", "canal_type", "groupe_id", "sujet_id")
_CORPS_REGLE = ("envoi", "marque", "texte_marque", "defaut_systeme")


def _planifier_regle_mode(rows_garde, rows_absorbe):
    """Règle de mode : même périmètre que celui de la gardée -> ignorée (inerte sur l'absorbée archivée), identique ou
    non (la gardée prévaut ; dit dans la raison). Pas de fermeture possible (pas de colonne) ni de suppression (envoi et
    proposition la référencent)."""
    portee = lambda r: tuple(r.get(c) for c in _PORTEE_REGLE)
    par_portee = {portee(r): r for r in rows_garde}
    actions = []
    for r in sorted(rows_absorbe, key=lambda x: x["id"]):
        g = par_portee.get(portee(r))
        if g is None:
            par_portee[portee(r)] = r
            actions.append(_action("regle_mode", "personne_id", r["id"], "reporter"))
        elif all(g.get(c) == r.get(c) for c in _CORPS_REGLE):
            actions.append(_action("regle_mode", "personne_id", r["id"], "ignorer",
                                   "règle identique déjà portée par la gardée (#%s)" % g["id"]))
        else:
            actions.append(_action("regle_mode", "personne_id", r["id"], "ignorer",
                                   "règle différente sur le même périmètre (gardée #%s : %s/%s ; absorbée : %s/%s) : la gardée prévaut"
                                   % (g["id"], g.get("envoi"), g.get("marque"), r.get("envoi"), r.get("marque"))))
    return actions


def planifier_fusion(garde, absorbe, lignes_par_table):
    """Plan de fusion.

    garde, absorbe : lignes `personne` (dict).
    lignes_par_table : {table: {"garde": [lignes qui touchent la gardée], "absorbe": [lignes qui touchent l'absorbée]}}
      (relation : lignes dont l'une des deux colonnes vaut la personne ; note / decision / lien : celles qui portent sur
      la personne ; une table absente = aucune ligne).
    Rend {"garde", "absorbe", "actions": [{table, colonne, id, action, raison}], "alias_a_ajouter": [{alias, alias_normalise,
    origine}], "categorie": str|None, "comptes": {table.colonne: {action: n}}, "conflits": [actions non « reporter »]}."""
    gid, aid = garde["id"], absorbe["id"]

    def lignes(t):
        d = lignes_par_table.get(t) or {}
        return d.get("garde") or [], d.get("absorbe") or []

    actions = []
    g, a = lignes("identite")
    actions += _planifier_versionnee("identite", "personne_id", gid, g, a, _cle_identite,
                                     lambda r: "%s %s" % (r["type"], r["valeur"]))
    g, a = lignes("fait_personne")
    garde_par_attribut = {r["attribut"]: r["valeur"] for r in g if _en_cours(r)}
    actions += _planifier_versionnee(
        "fait_personne", "personne_id", gid, g, a, lambda r: r["attribut"],
        lambda r: "%s : « %s » ; la gardée garde « %s »" % (r["attribut"], r["valeur"], garde_par_attribut.get(r["attribut"])))
    g, a = lignes("confiance")
    actions += _planifier_confiance(g, a)
    g, a = lignes("relation")
    actions += _planifier_relation(gid, aid, g, a)
    g, a = lignes("groupe_membre")
    actions += _planifier_versionnee("groupe_membre", "personne_id", gid, g, a, lambda r: r["groupe_id"])
    g, a = lignes("personne_sujet")
    actions += _planifier_versionnee("personne_sujet", "personne_id", gid, g, a, lambda r: r["sujet_id"])
    g, a = lignes("regle_urgence")
    actions += _planifier_versionnee("regle_urgence", "personne_id", gid, g, a,
                                     lambda r: (r["type"], r["motif"], r["effet"]))
    g, a = lignes("style_titulaire")
    actions += _planifier_style(gid, g, a)
    g, a = lignes("note")
    actions += _planifier_versionnee("note", "objet_id", gid, g, a, lambda r: (r["texte"] or "").strip())
    g, a = lignes("decision")
    actions += _planifier_versionnee("decision", "portee_id", gid, g, a, lambda r: (r["texte"] or "").strip())
    g, a = lignes("regle_mode")
    actions += _planifier_regle_mode(g, a)
    g, a = lignes("personne_alias")
    actions += _planifier_unique("personne_alias", "personne_id", g, a, lambda r: r["alias_normalise"],
                                 "alias déjà porté par la gardée")
    g, a = lignes("dossier_personne")
    actions += _planifier_unique("dossier_personne", "personne_id", g, a, lambda r: r["dossier_id"],
                                 "la gardée est déjà liée à ce dossier")
    g, a = lignes("journal_personne")
    actions += _planifier_unique("journal_personne", "personne_id", g, a, lambda r: r["journal_id"],
                                 "la gardée est déjà liée à cette entrée de journal")
    g, a = lignes("evenement_participant")
    actions += _planifier_unique("evenement_participant", "personne_id", g, a, lambda r: r["evenement_id"],
                                 "la gardée participe déjà à cet événement")
    g, a = lignes("lien")
    actions += _planifier_unique("lien", "objet_id", g, a, lambda r: (r["systeme"], r["type"], r["valeur"]),
                                 "lien identique déjà porté par la gardée")
    for table, colonne in (("canal_membre", "personne_id"), ("message", "auteur_personne_id"),
                           ("message_destinataire", "personne_id"), ("evenement", "organisateur_id"),
                           ("journal", "personne_id"), ("message_reaction", "personne_id")):
        _, a = lignes(table)
        actions += [_action(table, colonne, r["id"], "reporter") for r in sorted(a, key=lambda x: x["id"])]

    # le nom et le slug de l'absorbée deviennent des alias de la gardée (origine « import »)
    deja = {r["alias_normalise"] for r in lignes("personne_alias")[0]} | {noms.normaliser(garde["nom"])}
    alias = []
    for texte in (absorbe["nom"], absorbe["slug"]):
        n = noms.normaliser(texte)
        if n and n not in deja:
            deja.add(n)
            alias.append({"alias": texte, "alias_normalise": n, "origine": "import"})
    comptes = {}
    for x in actions:
        c = comptes.setdefault("%s.%s" % (x["table"], x["colonne"]), {})
        c[x["action"]] = c.get(x["action"], 0) + 1
    return {"garde": gid, "absorbe": aid, "actions": actions, "alias_a_ajouter": alias,
            "categorie": absorbe.get("categorie") if not garde.get("categorie") and absorbe.get("categorie") else None,
            "comptes": comptes, "conflits": [x for x in actions if x["action"] != "reporter"]}


def regrouper(actions):
    """{table.colonne: {action: [{id, raison}]}} : forme stockée dans `fusion_personne.deplacements`."""
    sortie = {}
    for x in actions:
        cible = sortie.setdefault("%s.%s" % (x["table"], x["colonne"]), {})
        cible.setdefault(x["action"], []).append(
            x["id"] if x["raison"] in (None, "historique") and x["action"] == "reporter" else {"id": x["id"], "raison": x["raison"]})
    return sortie


# ---------------------------------------------------------------- candidats de doublons (lecture pure)
def _jetons(slug):
    return frozenset(t for t in (slug or "").split("-") if t)


def candidats_doublons(personnes, alias, identites):
    """Paires de personnes actives qui ressemblent à des doublons, JAMAIS fusionnées d'office.

    personnes : [{id, slug, nom, nature, est_titulaire}] actives (non archivées, non fusionnées) ; alias : [{personne_id,
    alias_normalise}] ; identites : [{personne_id, type, valeur}] en cours. Raisons : nom_identique, alias_partage,
    slug_proche (mêmes jetons, ou tous les jetons de l'un dans l'autre, 2 au moins), identite_partagee (même adresse ou id).
    Rend [{a, b, raisons, meme_nature}] triées par nombre de raisons puis ids."""
    par_id = {p["id"]: p for p in personnes if not p.get("est_titulaire")}
    raisons = {}

    def noter(i, j, raison):
        if i == j or i not in par_id or j not in par_id:
            return
        cle = (min(i, j), max(i, j))
        r = raisons.setdefault(cle, [])
        if raison not in r:
            r.append(raison)

    index = {}
    for p in par_id.values():
        index.setdefault(noms.normaliser(p["nom"]), {}).setdefault(p["id"], "nom")
    for a in alias:
        if a["personne_id"] in par_id:
            index.setdefault(a["alias_normalise"], {}).setdefault(a["personne_id"], "alias")
    for n, ids in index.items():
        if not n or len(ids) < 2:
            continue
        liste = sorted(ids)
        for x in range(len(liste)):
            for y in range(x + 1, len(liste)):
                i, j = liste[x], liste[y]
                noter(i, j, "nom_identique: %s" % n if ids[i] == "nom" and ids[j] == "nom" else "alias_partage: %s" % n)
    jetons = {i: _jetons(p["slug"]) for i, p in par_id.items()}
    inverse = {}
    for i, js in jetons.items():
        for t in js:
            inverse.setdefault(t, set()).add(i)
    vus = set()
    for ids in inverse.values():
        if len(ids) > 40:           # jeton trop banal (ex. « dsi ») : pas de comparaison de masse
            continue
        for i in ids:
            for j in ids:
                if i < j and (i, j) not in vus:
                    vus.add((i, j))
                    a, b = jetons[i], jetons[j]
                    if a == b or (len(min(a, b, key=len)) >= 2 and (a <= b or b <= a)):
                        noter(i, j, "slug_proche: %s / %s" % (par_id[i]["slug"], par_id[j]["slug"]))
    par_valeur = {}
    for x in identites:
        if x["personne_id"] in par_id:
            par_valeur.setdefault((x["type"], (x["valeur"] or "").lower()), set()).add(x["personne_id"])
    for (type_, valeur), ids in par_valeur.items():
        liste = sorted(ids)
        for x in range(len(liste)):
            for y in range(x + 1, len(liste)):
                noter(liste[x], liste[y], "identite_partagee: %s %s" % (type_, valeur))
    sortie = []
    for (i, j), r in raisons.items():
        a, b = par_id[i], par_id[j]
        sortie.append({"a": {k: a[k] for k in ("id", "slug", "nom", "nature")},
                       "b": {k: b[k] for k in ("id", "slug", "nom", "nature")},
                       "raisons": r, "meme_nature": a["nature"] == b["nature"]})
    sortie.sort(key=lambda x: (-len(x["raisons"]), x["a"]["id"], x["b"]["id"]))
    return sortie
