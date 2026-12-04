"""Non-regression tests: zero French text in default EN mode across guardrails, pre-flight, and primary CLI helps."""
import io
import os
import re
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from assistant import cli, i18n
from assistant.noyau import agenda, mail, preflight, regles

_FRENCH_MARKERS = re.compile(r"[éèêëàâäîïôöùûüçÉÈÊËÀÂÄÎÏÔÖÙÛÜÇ«»]")


class TestI18nEnGuardrails(unittest.TestCase):
    def setUp(self):
        self._env_backup = {k: os.environ.get(k) for k in ("VISUM_LANG", "ASSISTANT_LANG")}
        os.environ.pop("VISUM_LANG", None)
        os.environ.pop("ASSISTANT_LANG", None)
        i18n.reinitialiser()

    def tearDown(self):
        i18n.reinitialiser()
        for k, v in self._env_backup.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _assert_no_french(self, text, context=""):
        self.assertIsNone(_FRENCH_MARKERS.search(text), f"French text leaked in EN mode ({context}): {text!r}")

    def test_visum_lang_priority_and_default_en(self):
        self.assertEqual(i18n.langue(), "en")
        with patch.dict(os.environ, {"ASSISTANT_LANG": "fr", "VISUM_LANG": "en"}):
            self.assertEqual(i18n.langue(), "en")
        with patch.dict(os.environ, {"VISUM_LANG": "fr"}):
            self.assertEqual(i18n.langue(), "fr")

    def test_catalog_en_fr_parity_and_en_clean(self):
        en = i18n.charger_catalogue("en")
        fr = i18n.charger_catalogue("fr")
        self.assertEqual(set(en), set(fr))
        for k, v in en.items():
            self._assert_no_french(v, f"en.json[{k}]")

    def test_core_guardrail_refusals_english_by_default_and_french_when_configured(self):
        # regles.controler_envoi
        refus = regles.controler_envoi({
            "mode": {"envoi": "proposition", "regle_mode_id": None},
            "type_cible": "canal_groupe",
            "membres_pre_flight": True,
            "membres_attendus": None,
            "termes_interdits": ["secret"],
            "texte": "this is secret",
            "pieces_non_lues": 2,
        })
        self.assertTrue(refus)
        for r in refus:
            self._assert_no_french(r["raison"], f"regles:{r['code']}")

        # preflight.controler_engagement & verifier_consommation & raison_bouge
        eng = preflight.controler_engagement("oui", False)
        self._assert_no_french(eng[0]["raison"], "preflight:engagement")
        self._assert_no_french(eng[0]["regle"], "preflight:engagement_regle")
        pf_abs = preflight.verifier_consommation(None, {}, "2026-12-01T12:00:00Z")
        self._assert_no_french(pf_abs[0]["raison"], "preflight:absent")
        self._assert_no_french(preflight.raison_bouge([], True), "preflight:bouge")

        # mail.controler_mail & verifier_liaison
        m_refus = mail.controler_mail({
            "operation": "transferer",
            "mode": {"envoi": "auto"},
            "auto_suspendu": True,
            "destinataires": {"to": [], "bcc": ["x@example.com"]},
            "pieces_non_lues": 1,
        })
        for r in m_refus:
            self._assert_no_french(r["raison"], f"mail:{r['code']}")

        # agenda.engagement_requis & mode_agenda
        for op, kwargs in (("repondre", {"reponse": "accepter"}), ("creer", {"champs": {"montre_comme": "free"}}),
                           ("reunion", {"champs": {"invites": ["a@example.com"]}}), ("supprimer", {})):
            self._assert_no_french(agenda.engagement_requis(op, **kwargs)["raison"], f"agenda:{op}")

        # regles.phrase_marque & resoudre_mode
        self._assert_no_french(regles.phrase_marque("marquee"), "phrase_marque:marquee")
        self._assert_no_french(regles.phrase_marque("ninja"), "phrase_marque:ninja")
        self._assert_no_french(regles.phrase_marque("marquee", mail=True), "phrase_marque:mail")
        mode = regles.resoudre_mode([], {"canal_id": 1, "canal_type": "chat_1a1", "interlocuteurs": [{"personne_id": 1, "groupes": []}]})
        for line in mode["explication"]:
            self._assert_no_french(line, "resoudre_mode:explication")

        # Switching to FR yields French text
        i18n.configurer("fr")
        self.assertIn("MARQUÉE", regles.phrase_marque("marquee"))
        self.assertIn("engagement", preflight.controler_engagement("oui", False)[0]["raison"])

    def test_primary_cli_helps_have_no_french_in_en_mode(self):
        cmds = cli.charger_commandes()
        p = cli.construire_parseur(cmds)
        for argv in (
            ["--help"],
            ["preflight", "ouvrir", "--help"],
            ["preflight", "confirmer", "--help"],
            ["envoyer", "--help"],
            ["reagir", "--help"],
            ["mail", "creer", "--help"],
            ["agenda", "creer", "--help"],
            ["mandat", "poser", "--help"],
            ["mode", "matrice", "--help"],
            ["auto", "suspendre", "--help"],
            ["collecter", "--help"],
            ["etat", "--help"],
            ["accueil", "--help"],
        ):
            buf = io.StringIO()
            with redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
                p.parse_args(argv)
            self.assertEqual(cm.exception.code, 0)
            self._assert_no_french(buf.getvalue(), " ".join(argv))


if __name__ == "__main__":
    unittest.main()
