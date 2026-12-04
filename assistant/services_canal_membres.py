"""Rattachement des membres de chat à leur personne (lot N11).

`canal membres-rattacher [--a-sec]` répare `canal_membre.personne_id` sur l'existant : (1) mail connu (identité) -> la
personne, adresse du titulaire -> le titulaire ; (2) chat 1-à-1 restant : repli sur l'unique auteur `autrui` du canal
(`noyau/membres.decider_repli`) ; (3) sinon, 1-à-1 où personne d'autre que le titulaire n'a écrit : personne `a_qualifier` créée
avec son mail. Jamais de comparaison de noms. Rejouable, non destructif (ne remplace jamais un rattachement existant).
Groupes : identité (mail) seulement, ni repli ni création. La cause est corrigée à la source : `collecte.rattacher_membres`."""
from .connecteurs import registre
from . import collecte
from .noyau import depot, membres as membres_mod


class _ASec(Exception):
    pass


def adresses_titulaire_en_base(con):
    """Adresses du titulaire connues de la base : identités de la personne `est_titulaire` et mails des messages `emetteur='titulaire'`
    (posé par le connecteur à partir du compte, jamais par le nom)."""
    a = {r["valeur"].lower() for r in depot.tous(
        con, """SELECT i.valeur FROM identite i JOIN personne p ON p.id=i.personne_id
                WHERE p.est_titulaire=1 AND i.type='mail' AND i.valide_au IS NULL""")}
    a |= {r["auteur_mail"].lower() for r in depot.tous(
        con, "SELECT DISTINCT auteur_mail FROM message WHERE emetteur='titulaire' AND auteur_mail IS NOT NULL")}
    return a


def membres_libres_par_canal(con, adresses):
    """{canal_id: n} membres non rattachés d'un chat 1-à-1 qui ne sont pas le titulaire."""
    sortie = {}
    for r in depot.tous(con, """SELECT cm.canal_id, cm.mail FROM canal_membre cm JOIN canal c ON c.id=cm.canal_id
            WHERE c.type='chat_1a1' AND cm.personne_id IS NULL AND cm.parti_le IS NULL"""):
        if (r["mail"] or "").lower() not in adresses:
            sortie[r["canal_id"]] = sortie.get(r["canal_id"], 0) + 1
    return sortie


def _comptes(con, adresses):
    """Comptes (lecture) : membres des chats 1-à-1 et messages du titulaire attribués à un interlocuteur rattaché."""
    un = lambda sql: con.execute(sql).fetchone()[0]
    base = "FROM canal_membre cm JOIN canal c ON c.id=cm.canal_id WHERE c.type='chat_1a1' AND cm.parti_le IS NULL"
    libres = sum(membres_libres_par_canal(con, adresses).values())
    titulaire = {r["id"] for r in depot.tous(con, "SELECT id FROM personne WHERE est_titulaire=1")}
    marques = ",".join(str(i) for i in titulaire) or "NULL"
    return {
        "membres_1a1": un("SELECT COUNT(*) " + base),
        "membres_1a1_rattaches": un("SELECT COUNT(*) " + base + " AND cm.personne_id IS NOT NULL"),
        "interlocuteurs_non_rattaches": libres,
        "messages_titulaire_1a1": un("SELECT COUNT(*) FROM message m JOIN canal c ON c.id=m.canal_id "
                                 "WHERE c.type='chat_1a1' AND m.emetteur='titulaire'"),
        "messages_titulaire_1a1_avec_interlocuteur": un(
            "SELECT COUNT(*) FROM message m JOIN canal c ON c.id=m.canal_id WHERE c.type='chat_1a1' AND m.emetteur='titulaire' "
            "AND EXISTS (SELECT 1 FROM canal_membre cm WHERE cm.canal_id=c.id AND cm.parti_le IS NULL "
            "AND cm.personne_id IS NOT NULL AND cm.personne_id NOT IN (%s))" % marques),
        "groupes_membres_non_rattaches": un(
            "SELECT COUNT(*) FROM canal_membre cm JOIN canal c ON c.id=cm.canal_id WHERE c.type IN ('chat_groupe','canal_equipe') "
            "AND cm.personne_id IS NULL AND cm.parti_le IS NULL"),
    }


def membres_rattacher(con, args, ctx):
    a_sec = bool(args.get("a_sec"))
    now = ctx.maintenant()
    adresses = adresses_titulaire_en_base(con)
    titulaire = depot.un(con, "SELECT id FROM personne WHERE est_titulaire=1 ORDER BY id LIMIT 1")
    titulaire_id = titulaire["id"] if titulaire else None
    avant = _comptes(con, adresses)
    fait = {"titulaire": 0, "par_mail": 0, "par_repli": 0, "personnes_creees": 0}
    non_resolus = []
    try:
        with depot.transaction(con):
            lot = collecte._nouveau_lot(con, registre.systeme(), now, None)
            lot["adresses_titulaire"] = adresses
            lignes = depot.tous(con, """SELECT cm.id, cm.canal_id, cm.mail, cm.nom, c.type, c.titre FROM canal_membre cm
                JOIN canal c ON c.id=cm.canal_id WHERE cm.personne_id IS NULL AND cm.parti_le IS NULL
                AND c.type IN ('chat_1a1','chat_groupe','canal_equipe') ORDER BY cm.canal_id, cm.id""")
            reste = {}
            for r in lignes:
                mail = (r["mail"] or "").lower()
                pid = None
                if mail and mail in adresses and titulaire_id is not None:
                    pid, cle = titulaire_id, "titulaire"
                elif mail:
                    pid, cle = collecte._par_identite(con, "mail", mail), "par_mail"
                if pid is not None:
                    con.execute("UPDATE canal_membre SET personne_id=? WHERE id=?", (pid, r["id"]))
                    fait[cle] += 1
                elif r["type"] == "chat_1a1":
                    reste.setdefault(r["canal_id"], []).append(r)
            for canal_id, libres in reste.items():
                rattaches = {x["personne_id"] for x in depot.tous(
                    con, "SELECT personne_id FROM canal_membre WHERE canal_id=? AND parti_le IS NULL AND personne_id IS NOT NULL",
                    (canal_id,))}
                auteurs = [x["auteur_personne_id"] for x in depot.tous(
                    con, "SELECT DISTINCT auteur_personne_id FROM message WHERE canal_id=? AND emetteur='autrui'", (canal_id,))]
                etat, v = membres_mod.decider_repli(auteurs, titulaire_id, rattaches - {titulaire_id}, len(libres))
                r = libres[0]
                if etat == "ok":
                    con.execute("UPDATE canal_membre SET personne_id=? WHERE id=?", (v, r["id"]))
                    fait["par_repli"] += 1
                elif v == "aucun_auteur_autrui" and len(libres) == 1 and (r["mail"] or "").strip():
                    pid, _ = collecte._creer_personne(con, lot, r["nom"], r["mail"], None, now)
                    con.execute("UPDATE canal_membre SET personne_id=? WHERE id=?", (pid, r["id"]))
                    fait["personnes_creees"] += 1
                else:
                    for x in libres:
                        non_resolus.append({"canal": x["canal_id"], "titre": x["titre"], "mail": x["mail"],
                                            "raison": v, "detail": membres_mod.RAISONS[v]})
            # chats 1-à-1 où le titulaire a écrit mais qu'aucun membre rattaché (hors le titulaire) n'identifie : le repli au calcul (inventaire)
            # les couvre s'il y a un auteur unique ; sinon ils restent sans interlocuteur
            for c in depot.tous(con, """SELECT c.id, c.titre, COUNT(*) AS n FROM canal c JOIN message m ON m.canal_id=c.id
                    WHERE c.type='chat_1a1' AND m.emetteur='titulaire' AND NOT EXISTS (SELECT 1 FROM canal_membre cm
                    WHERE cm.canal_id=c.id AND cm.parti_le IS NULL AND cm.personne_id IS NOT NULL AND cm.personne_id<>?)
                    GROUP BY c.id""", (titulaire_id or 0,)):
                auteurs = [x["auteur_personne_id"] for x in depot.tous(
                    con, "SELECT DISTINCT auteur_personne_id FROM message WHERE canal_id=? AND emetteur='autrui'", (c["id"],))]
                etat, v = membres_mod.decider_repli(auteurs, titulaire_id)
                if etat != "ok":
                    non_resolus.append({"canal": c["id"], "titre": c["titre"], "mail": None, "messages_titulaire": c["n"],
                                        "raison": "aucun_membre_enregistre" if v == "aucun_auteur_autrui" else v,
                                        "detail": membres_mod.RAISONS["aucun_membre_enregistre" if v == "aucun_auteur_autrui" else v]})
            apres = _comptes(con, adresses)
            if a_sec:
                raise _ASec()
    except _ASec:
        pass
    return {"a_sec": a_sec, "avant": avant, "apres": apres, "rattachements": fait, "non_resolus": non_resolus}


COMMANDES = [
    {"nom": "canal membres-rattacher",
     "aide": "rattache les membres de chat à leur personne (mail, puis repli sur l'unique auteur d'un 1-à-1, sinon création "
             "à qualifier) ; comptes avant/après et cas non résolus ; rejouable, jamais de comparaison de noms",
     "args": [("--a-sec", {"action": "store_true", "help": "ne rien écrire"})], "fn": membres_rattacher},
]
