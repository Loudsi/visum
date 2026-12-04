"""Accès base : SQL seul, seul chemin d'écriture, alimente `historique`.

Aucune règle métier ici (elles vivent dans regles.py, pur). Toutes les heures sont en UTC ISO.
"""
import os
import sqlite3
from datetime import datetime, timezone

from .. import plateforme
from . import schema

CHEMIN_DEFAUT = plateforme.chemin_base()   # Windows : %LOCALAPPDATA%\\assistant\\assistant.db

REGLAGES_DEFAUT = {
    "auto_suspendu": "0",          # interrupteur général (auto suspendre / reprendre)
    "phase": "adoption",           # adoption | croisiere : décide des comptes rendus (Q5)
    "mode_collecte": "reel",       # ombre | reel
    "reveil_message_entrant": "1", # lot N12 : en phase d'adoption, chaque message d'autrui concerné réveille (0 = non)
}

TABLES_VERSIONNEES = {
    "identite", "fait_personne", "relation", "confiance", "groupe_membre", "personne_sujet",
    "note", "decision", "canal_garde", "regle_urgence", "depot", "style_titulaire",
    "depot_poste", "depot_agent", "sujet_depot", "reunion_decision",
}


def maintenant():
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def ouvrir(chemin=None):
    """Connexion à la base (créée en 0600 si absente ; Windows : ACL du dossier), migrations appliquées."""
    chemin = chemin or os.environ.get("ASSISTANT_DB") or CHEMIN_DEFAUT
    dossier = os.path.dirname(chemin)
    os.makedirs(dossier, mode=0o700, exist_ok=True)
    neuf = not os.path.exists(chemin)
    if neuf:
        old = os.umask(0o077)
        try:
            open(chemin, "a").close()
        finally:
            os.umask(old)
        plateforme.proteger(chemin)
    con = sqlite3.connect(chemin, timeout=30, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA journal_mode=WAL")
    con.execute("PRAGMA busy_timeout=30000")
    con.execute("PRAGMA foreign_keys=ON")
    migrer(con)
    return con


def migrer(con):
    version = con.execute("PRAGMA user_version").fetchone()[0]
    for n in sorted(schema.MIGRATIONS):
        if n > version:
            # clés étrangères coupées HORS transaction (sans effet dedans) : une migration peut reconstruire une
            # table parente (DROP + RENAME) sans casser ses enfants ; le contrôle complet est fait avant COMMIT
            con.execute("PRAGMA foreign_keys=OFF")
            con.execute("BEGIN IMMEDIATE")      # deux passes lancées ensemble : une seule migre, l'autre attend
            try:
                if con.execute("PRAGMA user_version").fetchone()[0] >= n:
                    con.execute("COMMIT")
                    continue
                avant = len(con.execute("PRAGMA foreign_key_check").fetchall())
                migration = schema.MIGRATIONS[n]
                if callable(migration):
                    migration(con)
                else:
                    for instr in _instructions(migration):
                        con.execute(instr)
                apres = len(con.execute("PRAGMA foreign_key_check").fetchall())
                if apres > avant:       # la migration ne doit pas en créer (l'existant, lui, n'est pas son affaire)
                    raise sqlite3.IntegrityError("migration %d : %d violation(s) de clé étrangère de plus"
                                                 % (n, apres - avant))
                con.execute("PRAGMA user_version=%d" % n)
                con.execute("COMMIT")
            except Exception:
                con.execute("ROLLBACK")
                raise
            finally:
                con.execute("PRAGMA foreign_keys=ON")
    _normaliser_colonnes_pont(con)
    for cle, val in REGLAGES_DEFAUT.items():
        con.execute("INSERT OR IGNORE INTO reglage (cle, valeur, maj_le) VALUES (?,?,?)", (cle, val, maintenant()))


def _normaliser_colonnes_pont(con):
    """Renomme silencieusement les colonnes historiques de notification/canal de contrôle vers leurs noms génériques."""
    regles_renommage = (
        ("reveil", "_ok", "notify_ok"),
        ("reveil", "_retour", "notify_detail"),
        ("parole", "_fil", "canal_fil"),
        ("parole", "_msg", "canal_msg"),
        ("proposition", "_fil", "canal_fil"),
        ("proposition", "_msg", "canal_msg"),
    )
    for table, suffixe, cible in regles_renommage:
        cols = [r[1] for r in con.execute("PRAGMA table_info(%s)" % table).fetchall()]
        if not cols or cible in cols:
            continue
        for col in cols:
            if col.endswith(suffixe) and col != cible:
                con.execute("ALTER TABLE %s RENAME COLUMN %s TO %s" % (table, col, cible))
                break


def _instructions(script):
    """Découpe un script SQL en instructions (sqlite3.complete_statement gère les triggers)."""
    morceau = ""
    for ligne in script.splitlines(keepends=True):
        morceau += ligne
        if sqlite3.complete_statement(morceau):
            if morceau.strip():
                yield morceau
            morceau = ""
    if morceau.strip():
        yield morceau


class Transaction:
    """with depot.transaction(con): … — BEGIN IMMEDIATE / COMMIT / ROLLBACK."""

    def __init__(self, con):
        self.con = con

    def __enter__(self):
        self.con.execute("BEGIN IMMEDIATE")
        return self.con

    def __exit__(self, exc_type, exc, tb):
        self.con.execute("ROLLBACK" if exc_type else "COMMIT")
        return False


def transaction(con):
    return Transaction(con)


def _hors_transaction(con):
    return not con.in_transaction


# ---------------------------------------------------------------- lecture
def un(con, sql, params=()):
    """Une ligne (dict) ou None."""
    r = con.execute(sql, params).fetchone()
    return dict(r) if r else None


def tous(con, sql, params=()):
    return [dict(r) for r in con.execute(sql, params).fetchall()]


def reglage(con, cle, defaut=None):
    r = con.execute("SELECT valeur FROM reglage WHERE cle=?", (cle,)).fetchone()
    return r[0] if r else defaut


def poser_reglage(con, cle, valeur, parole_id=None, par="assistant"):
    avant = reglage(con, cle)
    con.execute(
        "INSERT INTO reglage (cle, valeur, maj_le, parole_id) VALUES (?,?,?,?) "
        "ON CONFLICT(cle) DO UPDATE SET valeur=excluded.valeur, maj_le=excluded.maj_le, parole_id=excluded.parole_id",
        (cle, valeur, maintenant(), parole_id))
    historiser(con, "reglage", 0, cle, avant, valeur, par, parole_id)


# ---------------------------------------------------------------- écriture
def historiser(con, table, ligne_id, champ, avant, apres, par="code", parole_id=None):
    con.execute(
        "INSERT INTO historique (table_nom, ligne_id, champ, avant, apres, par, parole_id, le) VALUES (?,?,?,?,?,?,?,?)",
        (table, ligne_id, champ, None if avant is None else str(avant), None if apres is None else str(apres),
         par, parole_id, maintenant()))


def inserer(con, table, valeurs, par="code", parole_id=None, tracer=False):
    """INSERT d'un dict ; rend l'id. `tracer=True` : une ligne d'historique par champ (tables de référence)."""
    cols = list(valeurs)
    cur = con.execute("INSERT INTO %s (%s) VALUES (%s)" % (table, ",".join(cols), ",".join("?" * len(cols))),
                      [valeurs[c] for c in cols])
    if tracer:
        for c in cols:
            historiser(con, table, cur.lastrowid, c, None, valeurs[c], par, parole_id)
    return cur.lastrowid


def modifier(con, table, ligne_id, changements, par="code", parole_id=None):
    """UPDATE des champs d'une table de RÉFÉRENCE (personne, sujet, dossier, canal…) ; chaque
    champ réellement changé laisse une ligne d'historique. Rend la liste des champs changés."""
    avant = un(con, "SELECT * FROM %s WHERE id=?" % table, (ligne_id,))
    if avant is None:
        raise KeyError("%s #%s introuvable" % (table, ligne_id))
    changes = [c for c in changements if str(avant.get(c)) != str(changements[c])]
    if not changes:
        return []
    con.execute("UPDATE %s SET %s WHERE id=?" % (table, ",".join("%s=?" % c for c in changes)),
                [changements[c] for c in changes] + [ligne_id])
    for c in changes:
        historiser(con, table, ligne_id, c, avant.get(c), changements[c], par, parole_id)
    return changes


def versionner(con, table, cle, valeurs, le=None, par="code", parole_id=None):
    """Nouvelle version d'une ligne d'une table versionnée.

    `cle` : dict qui identifie la « même chose » (ex. {'personne_id': 3, 'attribut': 'fonction'}).
    La version en cours (valide_au IS NULL) est fermée si elle existe et si une valeur change ;
    la nouvelle pointe sur elle par remplace_id. Si rien ne change, ne fait rien et rend l'id en cours.
    Rend (id_courant, cree: bool)."""
    if table not in TABLES_VERSIONNEES:
        raise ValueError("table non versionnée : %s" % table)
    le = le or maintenant()
    ou = " AND ".join("%s=?" % c for c in cle)
    courant = un(con, "SELECT * FROM %s WHERE %s AND valide_au IS NULL ORDER BY id DESC LIMIT 1" % (table, ou),
                 list(cle.values()))
    if courant and all(str(courant.get(c)) == str(v) for c, v in valeurs.items()):
        return courant["id"], False
    remplace = None
    if courant:
        con.execute("UPDATE %s SET valide_au=? WHERE id=?" % table, (le, courant["id"]))
        remplace = courant["id"]
    tout = dict(cle)
    tout.update(valeurs)
    tout["valide_du"] = le
    tout["remplace_id"] = remplace
    if parole_id is not None and "parole_id" in _colonnes(con, table):
        tout.setdefault("parole_id", parole_id)
    nouvel = inserer(con, table, tout)
    for c, v in valeurs.items():
        historiser(con, table, nouvel, c, courant.get(c) if courant else None, v, par, parole_id)
    return nouvel, True



def _colonnes(con, table):
    return {r[1] for r in con.execute("PRAGMA table_info(%s)" % table)}


def clore(con, table, ligne_id, le=None):
    """Ferme une version (valide_au) sans en ouvrir de nouvelle (retrait)."""
    con.execute("UPDATE %s SET valide_au=? WHERE id=? AND valide_au IS NULL" % table, (le or maintenant(), ligne_id))


def ajouter_etat(con, table_etat, cle_objet, objet_id, etat, par="assistant", raison=None, parole_id=None, le=None):
    """Ajoute une ligne au journal d'états (dossier_etat, message_statut, mandat_etat) et met à jour le cache
    (colonne etat/statut de l'objet). Table_etat : 'dossier_etat'|'message_statut'|'mandat_etat'."""
    le = le or maintenant()
    colonne = "statut" if table_etat == "message_statut" else "etat"
    objet = {"dossier_etat": "dossier", "message_statut": "message", "mandat_etat": "mandat"}[table_etat]
    con.execute("INSERT INTO %s (%s, %s, le, par, raison, parole_id) VALUES (?,?,?,?,?,?)" % (table_etat, cle_objet, colonne),
                (objet_id, etat, le, par, raison, parole_id))
    con.execute("UPDATE %s SET %s=? WHERE id=?" % (objet, colonne), (etat, objet_id))


def expirer_mandats_echus(con, maintenant):
    """ÉCRITURE : mandats actifs dont `expire_le` est atteint -> 'expire' (journal d'états). Appelée seulement par la
    collecte et l'envoi ; les lectures calculent l'état « expiré » sans écrire (`matrice_a`). Rend les ids expirés."""
    echus = tous(con, "SELECT id FROM mandat WHERE etat='actif' AND expire_le IS NOT NULL AND expire_le<=?", (maintenant,))
    for m in echus:
        ajouter_etat(con, "mandat_etat", "mandat_id", m["id"], "expire", par="code",
                     raison="date de fin atteinte", le=maintenant)
    return [m["id"] for m in echus]


def matrice_a(con, maintenant):
    """LECTURE : lignes de `v_matrice` comme si les mandats échus à `maintenant` étaient déjà expirés (rien n'est écrit)."""
    return tous(con, "SELECT * FROM v_matrice WHERE mandat_id IS NULL OR mandat_id NOT IN "
                     "(SELECT id FROM mandat WHERE expire_le IS NOT NULL AND expire_le<=?) ORDER BY id", (maintenant,))


def poser_curseur(con, systeme, cle, valeur, compte_id=0):
    """Curseur de synchronisation : état technique, sans trace d'historique."""
    cid = int(compte_id or 0)
    con.execute(
        "INSERT INTO curseur (systeme, compte_id, cle, valeur, maj_le) VALUES (?,?,?,?,?) "
        "ON CONFLICT(systeme, compte_id, cle) DO UPDATE SET valeur=excluded.valeur, maj_le=excluded.maj_le",
        (systeme, cid, cle, valeur, maintenant()))


def lire_curseur(con, systeme, cle, defaut=None, compte_id=0):
    cid = int(compte_id or 0)
    r = con.execute("SELECT valeur FROM curseur WHERE systeme=? AND compte_id=? AND cle=?",
                    (systeme, cid, cle)).fetchone()
    if r is None and cid != 0:
        r = con.execute("SELECT valeur FROM curseur WHERE systeme=? AND compte_id=0 AND cle=?",
                        (systeme, cle)).fetchone()
    return r[0] if r else defaut


def envois_auto_non_rapportes(con):
    """UNE définition de « envois automatiques non encore rapportés au titulaire » : mode auto, non simulés,
    hors chat de notes, hors réactions (type 'reaction'), sans lien compte_rendu. Sert au compteur du réveil, au bilan du point
    (`a-traiter --point`) et à `envoi compte-rendu` : les trois voient donc la même liste."""
    return tous(con, """
      SELECT e.id, e.le, e.mandat_id, e.canal_id, e.message_id, e.marque, e.taille, e.ref_message,
             e.simule, e.http, c.titre AS canal, m.titre AS mandat, m.supervision AS supervision,
             pr.destinataires, pr.texte
      FROM envoi e LEFT JOIN canal c ON c.id=e.canal_id LEFT JOIN mandat m ON m.id=e.mandat_id
      LEFT JOIN proposition pr ON pr.id=e.proposition_id
      WHERE e.mode='auto' AND e.simule=0 AND e.type='message' AND COALESCE(c.type,'')<>'notes' AND NOT EXISTS
        (SELECT 1 FROM lien l WHERE l.objet_table='envoi' AND l.objet_id=e.id AND l.type='compte_rendu') ORDER BY e.id""")


def lier(con, objet_table, objet_id, systeme, type_, valeur, libelle=None):
    """Un lien externe, sans doublon exact."""
    r = con.execute("SELECT id FROM lien WHERE objet_table=? AND objet_id=? AND systeme=? AND type=? AND valeur=?",
                    (objet_table, objet_id, systeme, type_, valeur)).fetchone()
    if r:
        return r[0]
    return inserer(con, "lien", {"objet_table": objet_table, "objet_id": objet_id, "systeme": systeme,
                                 "type": type_, "valeur": valeur, "libelle": libelle})
