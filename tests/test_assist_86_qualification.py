"""Tests purs de la qualification à chaud dans `preflight ouvrir` (Just-in-Time Onboarding).

Couvre :
1. Déductions pures (`noyau/qualification.py`) : domaine interne, domaine externe, même nom de famille,
   observation `tu`/`vous` dans les échanges existants, espace perso, sujet nouveau, zéro friction si déjà qualifié.
2. Intégration CLI `preflight ouvrir` :
   - Blocage `exit 3` (`code: "qualification_requise"`) quand `qualification_a_chaud = 1` avec pré-remplissages + questions + commandes ;
   - Confirmation via `personne confiance` + `personne fait` + `sujet ajouter`, puis réouverture verte sans blocage ;
   - Soupape d'urgence `--qualifier-plus-tard` : laisse passer le Pre-Flight avec avertissement explicite et `qualification_differee: true` ;
   - Destinataire déjà qualifié + sujet connu : zéro friction (`qualification_requise` absent).
"""
import contextlib
import io
import json
import os
import pathlib
import tempfile
import unittest
from unittest import mock

from assistant import cli
from assistant.noyau import depot, qualification as qual


class TestQualificationPure(unittest.TestCase):
    def test_deduction_domaine_externe_et_observation_tutoiement(self):
        fiche = {
            "id": 10, "slug": "nadia-externe", "nom": "Nadia Essai",
            "adresses": ["nadia@partenaire-ext.test"], "est_titulaire": False,
            "nature": "humain", "confiance": None, "faits": [], "style_validation": None,
        }
        # Sans échanges : domaine externe -> vouvoiement + prudence
        r1 = qual.deduire_personne(fiche, domaine_interne="entreprise-a.test")
        self.assertIsNotNone(r1)
        self.assertEqual(r1["propositions_pre_remplies"]["ton"], "vouvoiement")
        self.assertEqual(r1["propositions_pre_remplies"]["confiance"], "moyenne")
        self.assertIn("domaine externe", r1["propositions_pre_remplies"]["indice"])
        self.assertEqual(r1["champs_manquants"], ["lien_role", "confiance", "ton"])

        # Avec échanges en tutoiement : l'observation des échanges prime sur le domaine externe
        r2 = qual.deduire_personne(
            fiche,
            domaine_interne="entreprise-a.test",
            echanges=[{"sens": "de_la_personne", "texte": "Salut, tu peux m'envoyer ton retour demain ?"}],
        )
        self.assertEqual(r2["propositions_pre_remplies"]["ton"], "tutoiement")
        self.assertIn("tutoiement observé", r2["propositions_pre_remplies"]["indice"])

    def test_deduction_domaine_interne_et_famille(self):
        collegue = {
            "id": 11, "slug": "paul-collegue", "nom": "Paul Essai",
            "adresses": ["paul@entreprise-a.test"], "est_titulaire": False,
            "nature": "humain", "confiance": "a_qualifier", "faits": [], "style_validation": None,
        }
        rc = qual.deduire_personne(collegue, domaine_interne="entreprise-a.test", nom_titulaire="Camille Dupont")
        self.assertIn("collègue", rc["propositions_pre_remplies"]["lien_role"])
        self.assertEqual(rc["propositions_pre_remplies"]["confiance"], "moyenne")

        famille = {
            "id": 12, "slug": "leo-dupont", "nom": "Léo Dupont",
            "adresses": ["leo@gmail.com"], "est_titulaire": False,
            "nature": "humain", "confiance": None, "faits": [], "style_validation": None,
        }
        rf = qual.deduire_personne(famille, domaine_interne="entreprise-a.test", nom_titulaire="Camille Dupont")
        self.assertEqual(rf["propositions_pre_remplies"]["lien_role"], "famille")
        self.assertEqual(rf["propositions_pre_remplies"]["confiance"], "haute")
        self.assertEqual(rf["propositions_pre_remplies"]["ton"], "tutoiement")

    def test_zero_friction_si_deja_qualifie_et_sujet_connu(self):
        qualifie = {
            "id": 13, "slug": "sam-ok", "nom": "Sam Essai",
            "adresses": ["sam@entreprise-a.test"], "est_titulaire": False,
            "nature": "humain", "confiance": "moyenne",
            "faits": [{"attribut": "lien_titulaire", "valeur": "collègue"}],
            "style_validation": "valide",
        }
        res = qual.evaluer_qualification(
            [qualifie],
            {"slug": "budget", "libelle": "Budget", "perimetre": "pro"},
            domaine_interne="entreprise-a.test",
        )
        self.assertIsNone(res)


class TestQualificationCLI(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.db_path = self.tmp / "assistant.db"
        self.conf_path = self.tmp / "assistant.ini"
        self.conf_path.write_text(
            "[base]\nchemin = %s\n\n"
            "[notification]\nmode = notes\n\n"
            "[preflight]\nqualification_a_chaud = 1\n" % self.db_path,
            encoding="utf-8",
        )
        patch = mock.patch.dict(os.environ, {
            "ASSISTANT_CONF": str(self.conf_path),
            "ASSISTANT_DB": str(self.db_path),
        })
        patch.start()
        self.addCleanup(patch.stop)

        con = depot.ouvrir(str(self.db_path))
        now = "2026-12-04T09:00:00Z"
        depot.poser_reglage(con, "adresses_titulaire", "camille@entreprise-a.test", par="code")
        depot.poser_reglage(con, "titulaire_nom", "Camille Dupont", par="code")
        esp_id = depot.inserer(con, "espace", {"slug": "pro", "nom": "Entreprise A", "categorie": "pro", "actif": 1})
        cpt_id = depot.inserer(con, "compte", {"slug": "m365-pro", "espace_id": esp_id, "provider": "m365", "envoi_mode": "direct"})
        self.pid_inconnu = depot.inserer(con, "personne", {"nom": "Nadia Essai", "slug": "nadia-essai"})
        depot.inserer(con, "identite", {
            "personne_id": self.pid_inconnu, "systeme": "m365", "type": "mail",
            "valeur": "nadia@partenaire-ext.test", "valide_du": now,
        })
        self.cid = depot.inserer(con, "canal", {
            "systeme": "m365", "type": "chat_1a1", "ref_externe": "chat-nadia", "titre": "Nadia Essai",
            "compte_id": cpt_id, "espace_id": esp_id, "outil": "teams",
        })
        depot.inserer(con, "message", {
            "canal_id": self.cid, "ref_message": "m-nadia-1", "auteur_personne_id": self.pid_inconnu,
            "auteur_nom": "Nadia Essai", "de_titulaire": 0, "recu_le": now,
            "corps_texte": "Bonjour, pouvez-vous me confirmer votre disponibilité ?", "statut": "nouveau",
        })
        con.close()

    def _cli(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["--json", *argv])
        return code, json.loads(buf.getvalue())

    def test_blocage_exit_3_puis_confirmation_et_reouverture_verte(self):
        # 1. Destinataire inconnu + sujet nouveau -> exit 3 avec `qualification_requise`
        code, out = self._cli(
            "preflight", "ouvrir", "--canal", str(self.cid),
            "--destinataire", "nadia-essai", "--sujet", "Partenariat Hiver", "--engagement", "non",
        )
        self.assertEqual(code, 3, out)
        self.assertEqual(out["refus"]["code"], "qualification_requise")
        q = out["refus"]["qualification_requise"]
        self.assertEqual(len(q["personnes_a_qualifier"]), 1)
        p0 = q["personnes_a_qualifier"][0]
        self.assertEqual(p0["slug"], "nadia-essai")
        self.assertEqual(p0["propositions_pre_remplies"]["ton"], "vouvoiement")
        self.assertIn("vouvoiement observé", p0["propositions_pre_remplies"]["indice"])
        self.assertIsNotNone(q["sujet_a_cadrer"])
        self.assertEqual(q["sujet_a_cadrer"]["nom"], "Partenariat Hiver")
        self.assertTrue(q["commandes_suivantes"])

        # 2. Soupape d'urgence --qualifier-plus-tard : laisse passer avec avertissement explicite
        code_bypass, out_bypass = self._cli(
            "preflight", "ouvrir", "--canal", str(self.cid),
            "--destinataire", "nadia-essai", "--sujet", "Partenariat Hiver",
            "--engagement", "non", "--qualifier-plus-tard",
        )
        self.assertEqual(code_bypass, 0, out_bypass)
        self.assertTrue(out_bypass["donnees"]["qualification_differee"])
        self.assertIn("qualification_requise", out_bypass["donnees"])
        self.assertTrue(any("différée" in a for a in out_bypass.get("avertissements") or []))

        # 3. Confirmation de la personne + cadrage du sujet -> réouverture 100 % verte, zéro friction
        con = depot.ouvrir(str(self.db_path))
        now = "2026-12-04T09:05:00Z"
        depot.inserer(con, "confiance", {
            "personne_id": self.pid_inconnu, "niveau": "moyenne", "source": "dit_titulaire",
            "valide_du": now, "raison": "partenaire externe",
        })
        depot.inserer(con, "fait_personne", {
            "personne_id": self.pid_inconnu, "attribut": "lien_titulaire", "valeur": "contact externe",
            "source": "dit_titulaire", "valide_du": now,
        })
        depot.inserer(con, "sujet", {
            "slug": "partenariat-hiver", "libelle": "Partenariat Hiver", "perimetre": "assistant",
        })
        con.close()

        code_ok, out_ok = self._cli(
            "preflight", "ouvrir", "--canal", str(self.cid),
            "--destinataire", "nadia-essai", "--sujet", "partenariat-hiver", "--engagement", "non",
        )
        self.assertEqual(code_ok, 0, out_ok)
        self.assertNotIn("qualification_requise", out_ok["donnees"])


if __name__ == "__main__":
    unittest.main()
