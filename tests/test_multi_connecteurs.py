"""Tests purs de l'ontologie relationnelle multi-espaces / multi-comptes / multi-connecteurs.

Couvre :
1. Migration sans perte v22 -> v23 sur une base peuplée (personnes, identités, faits, leçons, canaux, messages,
   événements, preflights, envois, passes, curseurs, embeddings) + ouverture d'`identite.type`.
2. Config `[espace.*]` + `[compte.*]` (dont pause d'un espace `actif = 0`) + rétrocompatibilité `[connecteurs]`/`[connecteur]`.
3. Cohabitation `m365` + `gmail` + Google Calendar dans UNE seule base SQLite (`assistant.db`) sans collision,
   vue unifiée `agenda lister` + détection de conflits croisés pro/perso + filtres CLI.
4. Isolation d'erreur en collecte multi-comptes (un compte en panne n'empêche pas le suivant de tourner).
5. Cloisonnement strict du Pre-Flight par `espace_id` (zéro fuite d'échanges entre espaces pour une même personne).
6. Routage automatique sans `--connecteur` sur `mail fil`, `piece lire`, `agenda modifier` / `repondre`.
"""
import configparser
import contextlib
import io
import json
import os
import pathlib
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from unittest import mock

from assistant import cli, connecteurs
from assistant.connecteurs import base, registre
from assistant.noyau import depot, espaces as esp_pur, preflight as pfl, schema


def _creer_base_v22(chemin):
    """Construit une base SQLite exactement en v22 (avant migration 23)."""
    con = sqlite3.connect(chemin, isolation_level=None)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys=OFF")
    for n in sorted(schema.MIGRATIONS):
        if n < 23:
            m = schema.MIGRATIONS[n]
            if callable(m):
                m(con)
            else:
                for stmt in depot._instructions(m):
                    con.execute(stmt)
    con.execute("PRAGMA user_version=22")
    con.execute("PRAGMA foreign_keys=ON")
    return con


class _FauxConnecteur:
    """Connecteur factice en mémoire conforme au contrat `connecteurs/base.py`."""

    def __init__(self, nom, mail_moi, *, messages=(), evenements=(), canaux=(), erreur_collecte=None,
                 fil=(), piece_contenu=b"contenu-piece"):
        self.NOM = nom
        self.LIBELLE = nom.upper()
        self.BROUILLONS = (nom == "gmail")
        self._mail = mail_moi
        self._messages = list(messages)
        self._evenements = list(evenements)
        self._canaux = list(canaux)
        self._erreur_collecte = erreur_collecte
        self._fil = list(fil)
        self._piece_contenu = piece_contenu
        self.appels = []

    def moi(self):
        return {"mail": self._mail, "adresses": [self._mail], "compte_id": None, "nom": "Camille"}

    def domaine_interne(self):
        return self._mail.split("@", 1)[1] if self.NOM == "m365" else None

    def droits(self):
        return {"valide": True, "expire_le": "2099-01-01T00:00:00Z", "scopes": ["all"], "erreur": None}

    def reinitialiser_statistiques(self):
        pass

    def statistiques(self):
        return {"appels": len(self.appels), "par_statut": {200: len(self.appels)}, "http_429": 0}

    def collecter(self, curseurs, options):
        self.appels.append(("collecter", options))
        if self._erreur_collecte:
            raise self._erreur_collecte
        return {
            "canaux": list(self._canaux),
            "messages": list(self._messages),
            "evenements": list(self._evenements),
            "reactions": [],
            "avertissements": [],
            "curseurs": dict(curseurs or {}, v=1, derniere=self.NOM),
            "sections_initiales": ["mails", "agenda"],
            "sections_en_echec": [],
            "premiere_passe": not bool(curseurs),
        }

    def lire_chat(self, *a, **k):
        return []

    def lire_mail(self, ref_message):
        self.appels.append(("lire_mail", ref_message))
        return self._messages[0]

    def lire_conversation(self, ref_conv, apres_iso=None, top=30):
        self.appels.append(("lire_conversation", ref_conv))
        return list(self._fil)

    def membres_chat(self, *a, **k):
        return []

    def lister_pieces(self, *a, **k):
        return []

    def voie_piece(self, canal_type):
        return "mail"

    def id_perime(self, err):
        return False

    def telecharger_piece(self, ref_msg, piece_id, dossier):
        return self.telecharger_piece_detail(ref_msg, piece_id, dossier)[0]

    def telecharger_piece_detail(self, ref_msg, piece_id, dossier):
        self.appels.append(("telecharger_piece_detail", ref_msg, piece_id))
        chemin = os.path.join(dossier, "piece-%s.txt" % piece_id)
        with open(chemin, "wb") as f:
            f.write(self._piece_contenu)
        return chemin, None

    def envoyer_chat(self, *a, **k):
        return {"http": 200, "ref_message": "c1"}

    def envoyer_mail_titulaire(self, *a, **k):
        return {"http": 200, "ref_message": "m1"}

    def modifier_evenement(self, event_id, champs, *, autorisation=None):
        base.exiger_autorisation(autorisation, "agenda", base.canal_agenda_ref(event_id))
        self.appels.append(("modifier_evenement", event_id, champs))
        return {"http": 200}

    def requete_agenda(self, operation, reponse, commentaire, envoyer_reponse, champs):
        return {"methode": "PATCH", "chemin": "/%s/events/{id}" % self.NOM, "corps": champs}


class TestMigrationV23SansPerte(unittest.TestCase):
    def test_schema_neuf_ontologie_et_identite_ouverte(self):
        with tempfile.TemporaryDirectory() as d:
            con = depot.ouvrir(os.path.join(d, "neuf.db"))
            try:
                now = "2026-12-03T10:00:00Z"
                eid = depot.inserer(con, "espace", {"slug": "pro", "nom": "Entreprise A", "categorie": "pro", "actif": 1})
                cid = depot.inserer(con, "compte", {"slug": "m365-pro", "espace_id": eid, "provider": "m365", "envoi_mode": "direct"})
                pid = depot.inserer(con, "personne", {"nom": "Claire Essai", "slug": "claire-essai"})
                for typ, val in (("profil_pro", "in/claire-essai"), ("telephone", "+33600000000"), ("identifiant_court", "@claire")):
                    depot.inserer(con, "identite", {
                        "personne_id": pid, "systeme": typ, "type": typ, "valeur": val,
                        "valide_du": now, "outil": typ, "espace_id": eid,
                    })
                self.assertEqual(depot.un(con, "SELECT COUNT(*) AS n FROM identite WHERE personne_id=?", (pid,))["n"], 3)
                self.assertEqual(depot.un(con, "SELECT espace_id FROM compte WHERE id=?", (cid,))["espace_id"], eid)
            finally:
                con.close()

    @unittest.skipUnless(23 in schema.MIGRATIONS, "migration v22->v23 testée sur le schéma historique")
    def test_migration_v22_peuplee_vers_v23_et_identite_ouverte(self):
        with tempfile.TemporaryDirectory() as d:
            db = os.path.join(d, "base-v22.db")
            con = _creer_base_v22(db)
            now = "2026-12-03T10:00:00Z"
            pid = depot.inserer(con, "personne", {"nom": "Claire Essai", "slug": "claire-essai"})
            depot.inserer(con, "identite", {
                "personne_id": pid, "systeme": "m365", "type": "mail", "valeur": "claire@entreprise.test", "valide_du": now,
            })
            depot.inserer(con, "fait_personne", {
                "personne_id": pid, "attribut": "role", "valeur": "Tech Lead", "source": "observe", "valide_du": now,
            })
            depot.inserer(con, "lecon", {"texte": "Rester bref"})
            cid_mail = depot.inserer(con, "canal", {
                "systeme": "m365", "type": "conversation_mail", "ref_externe": "conv-1", "titre": "Sujet A",
            })
            mid = depot.inserer(con, "message", {
                "canal_id": cid_mail, "ref_message": "m-1", "auteur_personne_id": pid, "auteur_nom": "Claire Essai",
                "de_titulaire": 0, "recu_le": now, "objet": "Sujet A", "corps_texte": "Bonjour", "statut": "nouveau",
            })
            eid = depot.inserer(con, "evenement", {
                "ref_evenement": "ev-legacy-1", "sujet": "Comité", "debut": "2026-12-04T09:00:00Z",
                "fin": "2026-12-04T10:00:00Z", "signature": "sig1",
            })
            pf_id = depot.inserer(con, "preflight", {
                "cree_le": now, "expire_le": "2026-12-03T10:20:00Z", "action": "message", "canal_id": cid_mail,
                "destinataires": "[]", "sujet_texte": "Sujet A", "engagement": "non", "contexte": "{}",
                "mode": "{}", "etat": "ouvert",
            })
            depot.inserer(con, "passe", {"debut": now, "connecteur": "m365", "mode": "reel"})
            con.execute("INSERT INTO curseur (systeme, cle, valeur, maj_le) VALUES ('m365', 'etat', '{\"v\":1}', ?)", (now,))
            con.execute("INSERT INTO embedding (objet_table, objet_id, modele, dim, hash_texte, vecteur, maj_le) "
                        "VALUES ('message', ?, 'test', 2, 'h1', X'0000', ?)", (mid, now))
            con.close()

            # Migration transparente v22 -> v23
            con2 = depot.ouvrir(db)
            self.addCleanup(con2.close)
            self.assertEqual(con2.execute("PRAGMA user_version").fetchone()[0], 23)
            self.assertEqual(con2.execute("PRAGMA foreign_key_check").fetchall(), [])

            # Zéro perte
            self.assertEqual(depot.un(con2, "SELECT COUNT(*) AS n FROM message")["n"], 1)
            self.assertEqual(depot.un(con2, "SELECT COUNT(*) AS n FROM evenement")["n"], 1)
            self.assertEqual(depot.un(con2, "SELECT COUNT(*) AS n FROM embedding")["n"], 1)
            self.assertEqual(depot.un(con2, "SELECT COUNT(*) AS n FROM fait_personne")["n"], 1)
            self.assertEqual(depot.un(con2, "SELECT COUNT(*) AS n FROM lecon")["n"], 1)

            # Ontologie peuplée automatiquement
            esp = depot.un(con2, "SELECT * FROM espace WHERE slug='defaut'")
            cpt = depot.un(con2, "SELECT * FROM compte WHERE slug='m365'")
            self.assertIsNotNone(esp)
            self.assertIsNotNone(cpt)
            c_row = depot.un(con2, "SELECT * FROM canal WHERE id=?", (cid_mail,))
            self.assertEqual(c_row["compte_id"], cpt["id"])
            self.assertEqual(c_row["espace_id"], esp["id"])
            self.assertEqual(c_row["outil"], "outlook")

            ev_row = depot.un(con2, "SELECT * FROM evenement WHERE id=?", (eid,))
            self.assertIsNotNone(ev_row["canal_id"])
            self.assertEqual(ev_row["compte_id"], cpt["id"])
            self.assertEqual(ev_row["espace_id"], esp["id"])

            pf_row = depot.un(con2, "SELECT * FROM preflight WHERE id=?", (pf_id,))
            self.assertEqual(pf_row["compte_id"], cpt["id"])
            self.assertEqual(pf_row["espace_id"], esp["id"])

            # `identite.type` ouvert : profil_pro, telephone, identifiant_court acceptés
            for typ, val in (("profil_pro", "in/claire-essai"), ("telephone", "+33600000000"), ("identifiant_court", "@claire")):
                depot.inserer(con2, "identite", {
                    "personne_id": pid, "systeme": typ, "type": typ, "valeur": val,
                    "valide_du": now, "outil": typ, "espace_id": esp["id"],
                })
            self.assertEqual(depot.un(con2, "SELECT COUNT(*) AS n FROM identite WHERE personne_id=?", (pid,))["n"], 4)


class TestConfigEspaces(unittest.TestCase):
    def test_config_multi_espaces_pause_et_retrocompat(self):
        c = configparser.ConfigParser()
        c.read_string("""
[espace.pro]
nom = Entreprise A
categorie = pro
actif = 1

[espace.perso]
nom = Personnel
categorie = perso
actif = 1

[espace.client-b]
nom = Client B
categorie = pro
actif = 0

[compte.m365-pro]
espace = pro
provider = m365
identifiant = camille@entreprise-a.test
envoi_mode = direct

[compte.google-perso]
espace = perso
provider = gmail
identifiant = camille@gmail.com
envoi_mode = brouillon

[compte.gmail-client-b]
espace = client-b
provider = gmail
identifiant = camille@client-b.test
""")
        esps, cpts = esp_pur.lire_config(c)
        esp_map = {e["slug"]: e for e in esps}
        actifs = esp_pur.filtrer_comptes(cpts, esp_map, seulement_actifs=True)
        # L'espace client-b en pause (actif=0) est automatiquement exclu
        self.assertEqual([x["slug"] for x in actifs], ["m365-pro", "google-perso"])
        self.assertEqual([x["slug"] for x in esp_pur.filtrer_comptes(cpts, esp_map, categorie="perso")], ["google-perso"])
        self.assertEqual([x["slug"] for x in esp_pur.filtrer_comptes(cpts, esp_map, outil="gcal")], ["google-perso"])

        # Rétrocompatibilité [connecteurs] actifs = m365, gmail
        c2 = configparser.ConfigParser()
        c2.read_string("[connecteurs]\nactifs = m365, gmail\n")
        _, cpts2 = esp_pur.lire_config(c2)
        self.assertEqual([x["provider"] for x in cpts2], ["m365", "gmail"])


class TestMultiConnecteursUnifie(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.db_path = self.tmp / "assistant.db"
        self.conf_path = self.tmp / "assistant.ini"
        self.conf_path.write_text(
            "[base]\nchemin = %s\n\n"
            "[notification]\nmode = notes\n\n"
            "[espace.pro]\nnom = Entreprise A\ncategorie = pro\nactif = 1\n\n"
            "[espace.perso]\nnom = Perso\ncategorie = perso\nactif = 1\n\n"
            "[compte.m365-pro]\nespace = pro\nprovider = m365\nidentifiant = camille@pro.test\nenvoi_mode = direct\n\n"
            "[compte.google-perso]\nespace = perso\nprovider = gmail\nidentifiant = camille@gmail.com\nenvoi_mode = brouillon\n"
            % self.db_path,
            encoding="utf-8",
        )
        demain = (datetime.now(timezone.utc) + timedelta(days=1)).replace(hour=10, minute=0, second=0, microsecond=0)
        d_iso = demain.strftime("%Y-%m-%dT%H:%M:%SZ")
        f1_iso = (demain + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        d2_iso = (demain + timedelta(minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")
        f2_iso = (demain + timedelta(hours=1, minutes=30)).strftime("%Y-%m-%dT%H:%M:%SZ")

        self.faux_m365 = _FauxConnecteur(
            "m365", "camille@pro.test",
            canaux=[{"ref": "conv-pro-1", "type": "conversation_mail", "titre": "Contrat Q4", "membres": []}],
            messages=[{
                "canal_ref": "conv-pro-1", "ref_message": "m365-msg-1", "ref_conversation": "conv-pro-1",
                "internet_message_id": "<p1@pro.test>", "auteur_nom": "Claire Essai", "auteur_mail": "claire@pro.test",
                "auteur_compte_id": None, "de_titulaire": False, "recu_le": "2026-12-03T09:00:00Z",
                "objet": "Contrat Q4", "corps_texte": "Confidentiel Entreprise A : budget 200k.",
                "a_pieces": False, "pieces": [], "repond_a_ref": None, "destinataires": [],
            }],
            evenements=[{
                "ref_evenement": "ev-commun-id", "agenda_id": "primary", "agenda_nom": "Outlook Pro",
                "ical_uid": "u-pro@pro.test", "sujet": "Comité Direction", "debut": d_iso, "fin": f1_iso,
                "organisateur_nom": "Claire Essai", "organisateur_mail": "claire@pro.test",
                "en_ligne": True, "annule": False, "modifie_source_le": d_iso, "signature": "sig-pro",
                "participants": [], "toute_journee": False, "reponse_titulaire": "accepted",
                "est_organisateur": False, "montre_comme": "busy", "type_evenement": "singleInstance",
                "signature_agenda": "siga-pro",
            }],
        )
        self.faux_gmail = _FauxConnecteur(
            "gmail", "camille@gmail.com",
            canaux=[{"ref": "thread-prive-1", "type": "conversation_mail", "titre": "Vacances été", "membres": []}],
            messages=[{
                "canal_ref": "thread-prive-1", "ref_message": "gmail-msg-1", "ref_conversation": "thread-prive-1",
                "internet_message_id": "<g1@gmail.com>", "auteur_nom": "Claire Essai", "auteur_mail": "claire@perso.test",
                "auteur_compte_id": None, "de_titulaire": False, "recu_le": "2026-12-03T09:30:00Z",
                "objet": "Vacances été", "corps_texte": "Secret Perso : billets réservés pour juillet.",
                "a_pieces": True, "pieces": [{"id": "part-1", "nom": "billets.pdf", "type": "application/pdf", "taille": 42}],
                "repond_a_ref": None, "destinataires": [],
            }],
            evenements=[{
                "ref_evenement": "ev-commun-id", "agenda_id": "famille@group.calendar.google.com",
                "agenda_nom": "Famille", "ical_uid": "u-perso@google.com",
                "sujet": "RDV Pédiatre", "debut": d2_iso, "fin": f2_iso,
                "organisateur_nom": "Camille", "organisateur_mail": "camille@gmail.com",
                "en_ligne": False, "annule": False, "modifie_source_le": d2_iso, "signature": "sig-perso",
                "participants": [], "toute_journee": False, "reponse_titulaire": "organizer",
                "est_organisateur": True, "montre_comme": "busy", "type_evenement": "singleInstance",
                "signature_agenda": "siga-perso",
            }],
            fil=[{
                "ref_message": "gmail-msg-1", "ref_conversation": "thread-prive-1",
                "auteur_nom": "Claire Essai", "auteur_mail": "claire@perso.test",
                "recu_le": "2026-12-03T09:30:00Z", "objet": "Vacances été",
                "corps_texte": "Secret Perso : billets réservés pour juillet.",
            }],
        )

        registre.enregistrer("m365", self.faux_m365)
        registre.enregistrer("gmail", self.faux_gmail)
        self.addCleanup(lambda: (registre.retirer("m365"), registre.retirer("gmail"), registre.configurer("m365")))
        env_patch = mock.patch.dict(os.environ, {
            "ASSISTANT_CONF": str(self.conf_path),
            "ASSISTANT_DB": str(self.db_path),
            "ASSISTANT_ECRITURES_LOG": str(self.tmp / "ecritures.log"),
            "ASSISTANT_PIECES": str(self.tmp / "pieces"),
        })
        env_patch.start()
        self.addCleanup(env_patch.stop)

    def _cli(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["--json", *argv])
        return code, json.loads(buf.getvalue())

    def test_cohabitation_conflits_croises_routage_auto_et_isolation_preflight(self):
        # 1. Collecte unifiée : m365-pro + google-perso dans LA MÊME base (même ref_evenement sans collision !)
        code, col = self._cli("collecter", "--force")
        self.assertEqual(code, 0, col)
        self.assertTrue(col["donnees"]["multi_comptes"])
        self.assertEqual(col["donnees"]["comptes"], ["m365-pro", "google-perso"])

        # 2. Vue unifiée agenda + conflit croisé pro/perso + filtres CLI
        code, ag = self._cli("agenda", "lister", "--jours", "7")
        self.assertEqual(code, 0, ag)
        evs = ag["donnees"]["evenements"]
        self.assertEqual(len(evs), 2)
        self.assertEqual(ag["donnees"]["conflits"], 1)  # Comité Direction (10h-11h) chevauche RDV Pédiatre (10h30-11h30)
        par_sujet = {e["sujet"]: e for e in evs}
        self.assertEqual(par_sujet["Comité Direction"]["espace"], "pro")
        self.assertEqual(par_sujet["Comité Direction"]["outil"], "outlook_cal")
        self.assertEqual(par_sujet["RDV Pédiatre"]["espace"], "perso")
        self.assertEqual(par_sujet["RDV Pédiatre"]["agenda"], "Famille")
        self.assertEqual(par_sujet["RDV Pédiatre"]["outil"], "gcal")
        self.assertTrue(par_sujet["Comité Direction"]["en_conflit_avec"])

        code, ag_perso = self._cli("agenda", "lister", "--jours", "7", "--categorie", "perso")
        self.assertEqual(code, 0)
        self.assertEqual([e["sujet"] for e in ag_perso["donnees"]["evenements"]], ["RDV Pédiatre"])

        # 3. Routage automatique sans --connecteur sur mail fil + piece lire (connecteur défaut = m365, objet = gmail)
        con = depot.ouvrir(str(self.db_path))
        m_gmail = depot.un(con, "SELECT id FROM message WHERE ref_message='gmail-msg-1'")
        pc_gmail = depot.un(con, "SELECT id FROM piece WHERE message_id=?", (m_gmail["id"],))
        # Rattacher les 2 messages de Claire à la MÊME fiche personne (cross-espaces) pour tester l'étanchéité Pre-Flight !
        claire = depot.un(con, "SELECT id FROM personne WHERE slug='claire-essai'")
        claire_id = claire["id"] if claire else depot.inserer(con, "personne", {"nom": "Claire Essai", "slug": "claire-essai"})
        con.execute("UPDATE message SET auteur_personne_id=? WHERE ref_message IN ('m365-msg-1','gmail-msg-1')", (claire_id,))
        con.close()

        code, fil = self._cli("mail", "fil", "--message", str(m_gmail["id"]))
        self.assertEqual(code, 0, fil)
        self.assertEqual(fil["donnees"]["connecteur"], "gmail")
        self.assertTrue(any(a[0] == "lire_conversation" for a in self.faux_gmail.appels))

        code, pc = self._cli("piece", "lire", str(pc_gmail["id"]))
        self.assertEqual(code, 0, pc)
        self.assertTrue(any(a[0] == "telecharger_piece_detail" for a in self.faux_gmail.appels))

        # 4. Règle d'or : Pre-Flight sur le canal PRO ne fuit JAMAIS les échanges PERSO de Claire !
        con = depot.ouvrir(str(self.db_path))
        m_pro = depot.un(con, "SELECT id FROM message WHERE ref_message='m365-msg-1'")
        con.close()
        code, pf = self._cli(
            "preflight", "ouvrir", "--message", str(m_pro["id"]),
            "--destinataire", str(claire_id), "--sujet", "Contrat Q4", "--engagement", "non",
        )
        self.assertEqual(code, 0, pf)
        json_pf = json.dumps(pf["donnees"], ensure_ascii=False)
        self.assertIn("Confidentiel Entreprise A", json_pf)
        self.assertNotIn("Secret Perso", json_pf)
        self.assertNotIn("Vacances été", json_pf)

    def test_isolation_erreur_en_collecte_multi_comptes(self):
        self.faux_m365._erreur_collecte = base.ErreurConnecteur("panne reseau simulee")
        code, col = self._cli("collecter", "--force")
        self.assertEqual(code, 0, col)
        # m365-pro en erreur, mais google-perso a bien tourné et inséré son événement + mail !
        self.assertTrue(col["donnees"]["par_compte"]["m365-pro"]["erreur"])
        self.assertIsNone(col["donnees"]["par_compte"]["google-perso"]["erreur"])
        con = depot.ouvrir(str(self.db_path))
        self.addCleanup(con.close)
        self.assertEqual(depot.un(con, "SELECT COUNT(*) AS n FROM message WHERE ref_message='gmail-msg-1'")["n"], 1)
        self.assertEqual(depot.un(con, "SELECT COUNT(*) AS n FROM evenement WHERE sujet='RDV Pédiatre'")["n"], 1)


if __name__ == "__main__":
    unittest.main()
