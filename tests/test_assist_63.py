"""Tests: signaux proactifs d'apprentissage (noyau pur, migration 18, CLI, preflight ouvrir, accueil)."""
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

from assistant import cli, config as cfg
from assistant import services_accueil, services_apprentissage, services_preflight
from assistant.erreurs import ErreurUsage
from assistant.noyau import apprentissage as appr, depot, temps


NOW = "2026-11-25T10:00:00Z"


def _iso(now, days=0, hours=0):
    return temps.vers_utc_iso(temps.analyser(now) + timedelta(days=days, hours=hours))


def _ctx(now=NOW, conf=None):
    return cli.Contexte(conf or cfg.charger(), par="assistant", maintenant=lambda: now)


def _base_temp():
    fd, chemin = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    con = depot.ouvrir(chemin)
    return con, chemin


class TestNoyauPur(unittest.TestCase):
    def test_sujets_techniques_et_cles(self):
        self.assertTrue(appr.est_sujet_technique("agenda : repondre"))
        self.assertTrue(appr.est_sujet_technique("  Agenda: creer"))
        self.assertTrue(appr.est_sujet_technique("   "))
        self.assertFalse(appr.est_sujet_technique("lacroix"))
        self.assertEqual(appr.cle_sujet_libre("  Naval Group — Point IA "), "sujet:naval-group-point-ia")
        self.assertEqual(appr.famille_depuis_cle("confiance:personne:12"), "confiance")
        self.assertEqual(appr.famille_depuis_cle("mandat:1:2:3"), "mandat")
        self.assertIsNone(appr.famille_depuis_cle("inconnu:1"))
        self.assertIsNone(appr.famille_depuis_cle("sansdeuxpoints"))

    def test_detecter_personnes_seuils_et_familles(self):
        personnes = [
            # Inactif (4 msgs, 2 pf) -> ignoré
            {"id": 1, "slug": "inactif", "nom": "Inactif", "messages": 4, "preflights": 2, "jours": 2,
             "confiance": "a_qualifier", "nb_faits": 0, "faits_supposes": [], "style_statut": "aucun", "style_ids": []},
            # Actif par messages (5 msgs) : confiance + fiche vide + style aucun
            {"id": 2, "slug": "zelie", "nom": "Zélie", "messages": 5, "preflights": 0, "jours": 3,
             "confiance": "a_qualifier", "nb_faits": 0, "faits_supposes": [], "style_statut": "aucun", "style_ids": []},
            # Actif par preflights (1 msg, 3 pf) : confiance moyenne (ok), faits supposés, style propose
            {"id": 3, "slug": "bob", "nom": "Bob", "messages": 1, "preflights": 3, "jours": 2,
             "confiance": "moyenne", "nb_faits": 2, "faits_supposes": ["style_ton"], "style_statut": "propose", "style_ids": [12]},
            # Actif complet -> aucun signal
            {"id": 4, "slug": "carol", "nom": "Carol", "messages": 20, "preflights": 5, "jours": 8,
             "confiance": "haute", "nb_faits": 3, "faits_supposes": [], "style_statut": "valide", "style_ids": []},
        ]
        sigs = appr.detecter_personnes(personnes)
        cles = {s["cle"] for s in sigs}
        self.assertEqual(cles, {
            "confiance:personne:2", "fiche:personne:2", "style:personne:2",
            "fiche:personne:3", "style:personne:3",
        })
        # Bob a des faits supposés (+10) et style propose (+5)
        par_cle = {s["cle"]: s for s in sigs}
        self.assertEqual(par_cle["fiche:personne:3"]["score"], 1 + 9 + 10)
        self.assertEqual(par_cle["style:personne:3"]["score"], 1 + 9 + 5)

    def test_detecter_sujets(self):
        pfs = [
            # Technique -> exclu
            {"sujet_texte": "agenda : repondre", "jour": "2026-11-20"},
            {"sujet_texte": "agenda : repondre", "jour": "2026-11-21"},
            {"sujet_texte": "agenda : repondre", "jour": "2026-11-22"},
            # 3 fois mais 1 seul jour -> exclu
            {"sujet_texte": "ponctuel", "jour": "2026-11-20"},
            {"sujet_texte": "ponctuel", "jour": "2026-11-20"},
            {"sujet_texte": "ponctuel", "jour": "2026-11-20"},
            # Déjà connu -> exclu
            {"sujet_texte": "Projet Boréal", "jour": "2026-11-20"},
            {"sujet_texte": "projet boréal", "jour": "2026-11-21"},
            {"sujet_texte": "projet boréal", "jour": "2026-11-22"},
            # Valide : 3 fois sur 2 jours
            {"sujet_texte": "Lacroix", "jour": "2026-11-20"},
            {"sujet_texte": "lacroix", "jour": "2026-11-20"},
            {"sujet_texte": "LACROIX", "jour": "2026-11-24"},
        ]
        sigs = appr.detecter_sujets(pfs, sujets_connus_slugs=("projet-boreal",))
        self.assertEqual([s["cle"] for s in sigs], ["sujet:lacroix"])
        self.assertEqual(sigs[0]["metriques"], {"preflights": 3, "jours": 2})

    def test_detecter_dossiers(self):
        dossiers = [
            {"id": 1, "titre": "Échu", "etat": "ouvert", "echeance": _iso(NOW, days=-5), "derniere_activite": _iso(NOW, days=-2)},
            {"id": 2, "titre": "Dormant", "etat": "attente_tiers", "echeance": None, "derniere_activite": _iso(NOW, days=-35)},
            {"id": 3, "titre": "Actif", "etat": "ouvert", "echeance": _iso(NOW, days=10), "derniere_activite": _iso(NOW, days=-3)},
            {"id": 4, "titre": "Clos", "etat": "clos", "echeance": _iso(NOW, days=-20), "derniere_activite": _iso(NOW, days=-50)},
        ]
        sigs = appr.detecter_dossiers(dossiers, NOW)
        self.assertEqual([s["cle"] for s in sigs], ["dossier:1", "dossier:2"])
        self.assertGreater(sigs[0]["score"], sigs[1]["score"])

    def test_detecter_mandats(self):
        candidats = [
            {"canal_id": 10, "canal_titre": "Chat A", "personne_id": 2, "personne_nom": "Zélie",
             "sujet_id": None, "sujet_libelle": None, "propositions": 7, "validees_telles_quelles": 6,
             "corrigees": 1, "refusees": 0, "deja_couvert": False},
            {"canal_id": 11, "canal_titre": "Chat B", "personne_id": 3, "personne_nom": "Bob",
             "sujet_id": None, "sujet_libelle": None, "propositions": 8, "validees_telles_quelles": 7,
             "corrigees": 0, "refusees": 1, "deja_couvert": False},   # 1 refus -> exclu
            {"canal_id": 12, "canal_titre": "Chat C", "personne_id": 4, "personne_nom": "Carol",
             "sujet_id": None, "sujet_libelle": None, "propositions": 10, "validees_telles_quelles": 9,
             "corrigees": 0, "refusees": 0, "deja_couvert": True},    # déjà couvert -> exclu
        ]
        sigs = appr.detecter_mandats(candidats)
        self.assertEqual([s["cle"] for s in sigs], ["mandat:10:2:0"])

    def test_selectionner_masquage_plafond_et_bloc_proactif(self):
        signaux = [
            {"cle": f"confiance:personne:{i}", "famille": "confiance", "score": i * 10,
             "titre": f"P{i}", "raison": "r", "action": "a", "cible": {}, "metriques": {}}
            for i in range(1, 9)
        ]
        suivis = {
            "confiance:personne:8": {"etat": "ignore", "jusqu_a": None, "raison": "non"},
            "confiance:personne:7": {"etat": "emis", "jusqu_a": _iso(NOW, days=5), "emis_le": _iso(NOW, days=-9)},
            "confiance:personne:6": {"etat": "reporte", "jusqu_a": _iso(NOW, days=-1), "raison": "expiré"},
        }
        res = appr.selectionner(signaux, suivis, NOW, limite=5)
        self.assertEqual(len(res["actifs"]), 6)
        self.assertEqual(len(res["masques"]), 2)
        self.assertEqual([s["cle"] for s in res["selection"]],
                         ["confiance:personne:6", "confiance:personne:5", "confiance:personne:4",
                          "confiance:personne:3", "confiance:personne:2"])

        # Jamais entretenu -> du=True
        b1 = appr.bloc_proactif(res, None, NOW, intervalle_jours=3)
        self.assertTrue(b1["du"])
        self.assertEqual(len(b1["signaux"]), 5)
        self.assertIsNotNone(b1["consigne"])

        # Entretenu il y a 2 jours -> du=False
        b2 = appr.bloc_proactif(res, _iso(NOW, days=-2), NOW, intervalle_jours=3)
        self.assertFalse(b2["du"])
        self.assertEqual(b2["signaux"], [])
        self.assertIsNone(b2["consigne"])

        # Entretenu il y a 3 jours -> du=True
        b3 = appr.bloc_proactif(res, _iso(NOW, days=-3), NOW, intervalle_jours=3)
        self.assertTrue(b3["du"])

        # Aucun signal actif -> du=False même si jamais entretenu
        vide = appr.selectionner([], {}, NOW)
        b4 = appr.bloc_proactif(vide, None, NOW, intervalle_jours=3)
        self.assertFalse(b4["du"])


class TestServicesEtIntegration(unittest.TestCase):
    def setUp(self):
        self.con, self.chemin = _base_temp()
        self._peupler()

    def tearDown(self):
        self.con.close()
        if os.path.exists(self.chemin):
            os.remove(self.chemin)

    def _peupler(self):
        with depot.transaction(self.con):
            self.titulaire_id = depot.inserer(self.con, "personne", {
                "slug": "titulaire", "nom": "Titulaire", "nature": "humain", "est_titulaire": 1,
            })
            self.zelie_id = depot.inserer(self.con, "personne", {
                "slug": "zelie-brumaire", "nom": "Zélie Brumaire", "nature": "humain", "est_titulaire": 0,
            })
            depot.versionner(self.con, "confiance", {"personne_id": self.zelie_id},
                             {"niveau": "a_qualifier", "source": "observe"}, le=_iso(NOW, days=-20))
            self.canal_id = depot.inserer(self.con, "canal", {
                "systeme": "m365", "type": "chat_1a1", "ref_externe": "19:zelie", "titre": "Zélie Brumaire",
            })
            depot.inserer(self.con, "canal_membre", {
                "canal_id": self.canal_id, "personne_id": self.zelie_id, "nom": "Zélie Brumaire", "mail": "zelie@example.com",
            })
            # 6 messages d'Zélie sur 30j -> actif
            for i in range(6):
                depot.inserer(self.con, "message", {
                    "canal_id": self.canal_id, "ref_message": f"m-{i}",
                    "auteur_personne_id": self.zelie_id, "auteur_nom": "Zélie Brumaire",
                    "de_titulaire": 0, "emetteur": "autrui", "recu_le": _iso(NOW, days=-(i + 1)),
                    "corps_texte": f"hello {i}", "statut": "clos",
                })
            # 3 pre-flights sujet libre 'lacroix' sur 2 jours distincts
            for i, d in enumerate((-5, -5, -2)):
                depot.inserer(self.con, "preflight", {
                    "cree_le": _iso(NOW, days=d), "expire_le": _iso(NOW, days=d, hours=1),
                    "action": "message", "canal_id": self.canal_id,
                    "destinataires": json.dumps([{"personne_id": self.zelie_id, "nom": "Zélie Brumaire"}]),
                    "sujet_id": None, "sujet_texte": "lacroix", "engagement": "non",
                    "etat": "consomme", "texte_sha256": f"sha-{i}",
                })
            # 1 dossier échu
            self.dossier_id = depot.inserer(self.con, "dossier", {
                "titre": "CIR 2026", "etat": "ouvert", "echeance": _iso(NOW, days=-10),
                "ouvert_le": _iso(NOW, days=-40),
            })
            # 5 propositions validées telles quelles sans refus -> candidat mandat
            msg_id = self.con.execute("SELECT id FROM message LIMIT 1").fetchone()[0]
            for i in range(5):
                pr_id = depot.inserer(self.con, "proposition", {
                    "message_id": msg_id, "canal_id": self.canal_id, "texte": f"ok {i}",
                    "jugement_auto": "oui", "action": "propose", "etat": "envoyee",
                })
                depot.inserer(self.con, "reponse_titulaire", {
                    "proposition_id": pr_id, "reponse": "valide_tel_quel", "verdict": "juste",
                })

    def test_migration_18(self):
        from assistant.noyau import schema
        v = self.con.execute("PRAGMA user_version").fetchone()[0]
        if len(schema.MIGRATIONS) > 1:
            self.assertGreaterEqual(v, 18)
        else:
            self.assertEqual(v, 1)
        tbl = self.con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='signal_apprentissage'").fetchone()
        self.assertIsNotNone(tbl)

    def test_signaux_lecture_pure_et_contenu(self):
        avant_hist = self.con.execute("SELECT COUNT(*) FROM historique").fetchone()[0]
        avant_sig = self.con.execute("SELECT COUNT(*) FROM signal_apprentissage").fetchone()[0]
        res = services_apprentissage.cmd_signaux(self.con, {"limite": 0}, _ctx())
        apres_hist = self.con.execute("SELECT COUNT(*) FROM historique").fetchone()[0]
        apres_sig = self.con.execute("SELECT COUNT(*) FROM signal_apprentissage").fetchone()[0]
        self.assertEqual(avant_hist, apres_hist)
        self.assertEqual(avant_sig, apres_sig)

        cles = {s["cle"] for s in res["signaux"]}
        self.assertIn(f"confiance:personne:{self.zelie_id}", cles)
        self.assertIn(f"fiche:personne:{self.zelie_id}", cles)
        self.assertIn(f"style:personne:{self.zelie_id}", cles)
        self.assertIn("sujet:lacroix", cles)
        self.assertIn(f"dossier:{self.dossier_id}", cles)
        self.assertIn(f"mandat:{self.canal_id}:{self.zelie_id}:0", cles)
        self.assertTrue(res["du"])

    def test_marquer_fait_cooldown_et_preflight_ouvrir(self):
        # 1. Avant tout entretien : preflight ouvrir porte le bloc `apprentissage` (du=True)
        pf1 = services_preflight.cmd_ouvrir(self.con, {
            "canal": str(self.canal_id), "destinataire": ["zelie-brumaire"],
            "sujet": "point-test-1", "engagement": "non", "action": "message",
        }, _ctx(NOW))
        self.assertIn("apprentissage", pf1)
        self.assertTrue(pf1["apprentissage"]["du"])
        self.assertLessEqual(len(pf1["apprentissage"]["signaux"]), 5)
        self.assertIn("marquer-fait", pf1["apprentissage"]["consigne"])

        # 2. Clôture de la passe : marquer-fait
        mf = services_apprentissage.cmd_marquer_fait(self.con, {}, _ctx(NOW))
        self.assertEqual(len(mf["signaux_en_cooldown"]), 5)

        # 3. 1 jour plus tard : preflight ouvrir N'A PLUS le bloc `apprentissage`
        pf2 = services_preflight.cmd_ouvrir(self.con, {
            "canal": str(self.canal_id), "destinataire": ["zelie-brumaire"],
            "sujet": "point-test-2", "engagement": "non", "action": "message",
        }, _ctx(_iso(NOW, days=1)))
        self.assertNotIn("apprentissage", pf2)

        # 4. 4 jours plus tard : il reste 1 signal actif hors cooldown (6 signaux au total, 5 mis en cooldown) -> du=True avec ce 6e signal
        pf3 = services_preflight.cmd_ouvrir(self.con, {
            "canal": str(self.canal_id), "destinataire": ["zelie-brumaire"],
            "sujet": "point-test-3", "engagement": "non", "action": "message",
        }, _ctx(_iso(NOW, days=4)))
        self.assertIn("apprentissage", pf3)
        self.assertEqual(pf3["apprentissage"]["nb_signaux"], 1)
        self.assertEqual(pf3["apprentissage"]["nb_masques"], 5)

        # 5. 15 jours plus tard : cooldown expiré ET délai >= 3j -> tous les 6 signaux redeviennent actifs (plafonnés à 5)
        pf4 = services_preflight.cmd_ouvrir(self.con, {
            "canal": str(self.canal_id), "destinataire": ["zelie-brumaire"],
            "sujet": "point-test-4", "engagement": "non", "action": "message",
        }, _ctx(_iso(NOW, days=15)))
        self.assertIn("apprentissage", pf4)
        self.assertTrue(pf4["apprentissage"]["du"])
        self.assertEqual(pf4["apprentissage"]["nb_signaux"], 6)
        self.assertEqual(len(pf4["apprentissage"]["signaux"]), 5)

    def test_reporter_ignorer_reinitialiser(self):
        cle = f"confiance:personne:{self.zelie_id}"
        rep = services_apprentissage.cmd_reporter(self.con, {"cle": cle, "jours": 7, "raison": "plus tard"}, _ctx(NOW))
        self.assertEqual(rep["etat"], "reporte")
        # Masqué à J+3, de retour à J+8
        s3 = services_apprentissage.cmd_signaux(self.con, {"limite": 0}, _ctx(_iso(NOW, days=3)))
        self.assertNotIn(cle, [x["cle"] for x in s3["signaux"]])
        s8 = services_apprentissage.cmd_signaux(self.con, {"limite": 0}, _ctx(_iso(NOW, days=8)))
        self.assertIn(cle, [x["cle"] for x in s8["signaux"]])

        # Ignorer définitivement
        ign = services_apprentissage.cmd_ignorer(self.con, {"cle": cle, "raison": "faux positif"}, _ctx(NOW))
        self.assertEqual(ign["etat"], "ignore")
        s100 = services_apprentissage.cmd_signaux(self.con, {"limite": 0}, _ctx(_iso(NOW, days=20)))
        self.assertNotIn(cle, [x["cle"] for x in s100["signaux"]])
        # Visible avec --tous
        s_tous = services_apprentissage.cmd_signaux(self.con, {"limite": 0, "tous": True}, _ctx(_iso(NOW, days=20)))
        self.assertIn(cle, [x["cle"] for x in s_tous["signaux"]])

        # Réinitialiser
        reinit = services_apprentissage.cmd_reinitialiser(self.con, {"cle": cle}, _ctx(NOW))
        self.assertTrue(reinit["reinitialise"])
        s_apres = services_apprentissage.cmd_signaux(self.con, {"limite": 0}, _ctx(NOW))
        self.assertIn(cle, [x["cle"] for x in s_apres["signaux"]])

        # Erreurs d'usage
        with self.assertRaises(ErreurUsage):
            services_apprentissage.cmd_reporter(self.con, {"cle": "mauvaise_cle", "jours": 5}, _ctx(NOW))
        with self.assertRaises(ErreurUsage):
            services_apprentissage.cmd_reporter(self.con, {"cle": cle, "jours": 0}, _ctx(NOW))
        with self.assertRaises(ErreurUsage):
            services_apprentissage.cmd_reinitialiser(self.con, {"cle": cle}, _ctx(NOW))

    def test_accueil_inclut_apprentissage(self):
        acc = services_accueil.cmd_accueil(self.con, {"court": False}, _ctx(NOW))
        self.assertIn("apprentissage", acc)
        self.assertTrue(acc["apprentissage"]["du"])
        self.assertGreaterEqual(acc["apprentissage"]["nb_signaux"], 5)
        self.assertEqual(len(acc["apprentissage"]["signaux"]), 5)

        acc_court = services_accueil.cmd_accueil(self.con, {"court": True}, _ctx(NOW))
        self.assertIn("apprentissage", acc_court)
        self.assertNotIn("signaux", acc_court["apprentissage"])


if __name__ == "__main__":
    unittest.main()
