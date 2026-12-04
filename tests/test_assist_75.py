"""internationalisation i18n (EN par défaut + catalogue FR). Tests purs, sans base ni réseau."""
import configparser
import io
import os
import string
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

from assistant import cli, config, i18n, notification, paroles, services_accueil
from assistant.erreurs import CODE_USAGE, ErreurUsage, Refus


def _placeholders(texte):
    return {champ for _, champ, _, _ in string.Formatter().parse(texte) if champ is not None}


class _IsoleLangue(unittest.TestCase):
    """Isole `ASSISTANT_LANG`, `ASSISTANT_CONF` et l'état interne d'`i18n` pour chaque test."""

    def setUp(self):
        self._env_lang = os.environ.pop(i18n.VAR_ENV, None)
        self._env_conf = os.environ.pop("ASSISTANT_CONF", None)
        i18n.reinitialiser()

    def tearDown(self):
        i18n.reinitialiser()
        if self._env_lang is None:
            os.environ.pop(i18n.VAR_ENV, None)
        else:
            os.environ[i18n.VAR_ENV] = self._env_lang
        if self._env_conf is None:
            os.environ.pop("ASSISTANT_CONF", None)
        else:
            os.environ["ASSISTANT_CONF"] = self._env_conf


class TestCataloguesParite(_IsoleLangue):
    def test_parite_stricte_des_cles_en_fr(self):
        en = i18n.charger_catalogue("en")
        fr = i18n.charger_catalogue("fr")
        self.assertTrue(en)
        self.assertEqual(set(en.keys()), set(fr.keys()),
                         "différence de clés EN/FR : %r" % (set(en.keys()) ^ set(fr.keys()),))

    def test_valeurs_non_vides_et_placeholders_identiques(self):
        en = i18n.charger_catalogue("en")
        fr = i18n.charger_catalogue("fr")
        for cle in sorted(en):
            self.assertIsInstance(en[cle], str, cle)
            self.assertIsInstance(fr[cle], str, cle)
            self.assertTrue(en[cle].strip(), "valeur EN vide : %s" % cle)
            self.assertTrue(fr[cle].strip(), "valeur FR vide : %s" % cle)
            self.assertEqual(_placeholders(en[cle]), _placeholders(fr[cle]),
                             "placeholders divergents pour %s" % cle)

    def test_toutes_les_commandes_cli_ont_leur_cle(self):
        en = i18n.charger_catalogue("en")
        fr = i18n.charger_catalogue("fr")
        for nom in sorted(cli.charger_commandes()):
            cle = "cmd." + nom
            self.assertIn(cle, en, "commande absente de en.json : %s" % nom)
            self.assertIn(cle, fr, "commande absente de fr.json : %s" % nom)


class TestResolutionLangue(_IsoleLangue):
    def test_defaut_anglais(self):
        self.assertEqual(i18n.langue(), "en")
        self.assertIn("Personal assistant", i18n.t("cli.description"))

    def test_bascule_en_fr(self):
        self.assertEqual(i18n.configurer("fr"), "fr")
        self.assertIn("assistant personnel", i18n.t("cli.description").lower())
        self.assertEqual(i18n.configurer("en"), "en")
        self.assertIn("personal assistant", i18n.t("cli.description").lower())

    def test_normalisation_posix(self):
        self.assertEqual(i18n.normaliser("FR"), "fr")
        self.assertEqual(i18n.normaliser("fr_FR.UTF-8"), "fr")
        self.assertEqual(i18n.normaliser("en-US"), "en")
        self.assertIsNone(i18n.normaliser(""))
        self.assertIsNone(i18n.normaliser(None))
        with self.assertRaises(ValueError):
            i18n.normaliser("de")

    def test_variable_env_prioritaire(self):
        i18n.configurer("fr")
        self.assertEqual(i18n.langue(), "fr")
        os.environ[i18n.VAR_ENV] = "en"
        self.assertEqual(i18n.langue(), "en")
        os.environ[i18n.VAR_ENV] = "fr_FR.UTF-8"
        self.assertEqual(i18n.langue(), "fr")

    def test_repli_cle_absente(self):
        self.assertEqual(i18n.t("cle.inexistante"), "cle.inexistante")
        self.assertEqual(i18n.t_ou("cle.inexistante", "texte repli"), "texte repli")


class TestConfigLangue(_IsoleLangue):
    def _charger(self, texte):
        with tempfile.TemporaryDirectory() as d:
            chemin = os.path.join(d, "assistant.ini")
            with open(chemin, "w", encoding="utf-8") as f:
                f.write(texte)
            return config.charger(chemin)

    def test_defaut_et_reglage_langue(self):
        self.assertEqual(config.DEFAUTS["general"]["langue"], "en")
        conf = self._charger("")
        self.assertEqual(conf.get("general", "langue"), "en")
        self.assertEqual(i18n.langue(), "en")

        conf_fr = self._charger("[general]\nlangue = fr\n")
        self.assertEqual(conf_fr.get("general", "langue"), "fr")
        self.assertEqual(i18n.langue(), "fr")

    def test_alias_lang(self):
        conf = self._charger("[general]\nlang = fr\n")
        self.assertEqual(conf.get("general", "langue"), "fr")
        self.assertEqual(i18n.langue(), "fr")

        # si `langue` est explicitement posé, il prime sur `lang`
        conf2 = self._charger("[general]\nlangue = en\nlang = fr\n")
        self.assertEqual(conf2.get("general", "langue"), "en")
        self.assertEqual(i18n.langue(), "en")

    def test_env_prime_sur_fichier(self):
        os.environ[i18n.VAR_ENV] = "fr"
        self._charger("[general]\nlangue = en\n")
        self.assertEqual(i18n.langue(), "fr")

    def test_langue_invalide_refusee(self):
        with self.assertRaises(ErreurUsage):
            self._charger("[general]\nlangue = xx\n")
        with self.assertRaises(ErreurUsage):
            self._charger("[general]\nlang = xx\n")
        os.environ[i18n.VAR_ENV] = "xx"
        with self.assertRaises(ErreurUsage):
            self._charger("")

    def test_exiger_traduit(self):
        c = configparser.ConfigParser()
        c.read_dict(config.DEFAUTS)
        i18n.configurer("en")
        with self.assertRaises(ErreurUsage) as e_en:
            config.exiger(c, "bridge", "owner_channel")
        self.assertIn("missing setting", str(e_en.exception))

        i18n.configurer("fr")
        with self.assertRaises(ErreurUsage) as e_fr:
            config.exiger(c, "bridge", "owner_channel")
        self.assertIn("absent", str(e_fr.exception))


class TestBasculeCLIEtMessages(_IsoleLangue):
    def test_aide_cli_en_et_fr(self):
        commandes = cli.charger_commandes()

        i18n.configurer("en")
        aide_en = cli.construire_parseur(commandes).format_help()
        self.assertIn("Personal assistant CLI", aide_en)
        self.assertIn("single JSON envelope output", aide_en)
        self.assertIn("open messages sorted by urgency", aide_en)

        i18n.configurer("fr")
        aide_fr = cli.construire_parseur(commandes).format_help()
        self.assertIn("L'assistant personnel du titulaire", aide_fr)
        self.assertIn("enveloppe JSON unique", aide_fr)
        self.assertIn("messages non clos par urgence", aide_fr)

    def test_cli_main_help_lit_config_et_env(self):
        with tempfile.TemporaryDirectory() as d:
            chemin = os.path.join(d, "assistant.ini")
            with open(chemin, "w", encoding="utf-8") as f:
                f.write("[general]\nlangue = fr\n")
            os.environ["ASSISTANT_CONF"] = chemin
            out = io.StringIO()
            with redirect_stdout(out):
                code = cli.main(["--help"])
            self.assertEqual(code, 0)
            self.assertIn("L'assistant personnel du titulaire", out.getvalue())

            os.environ[i18n.VAR_ENV] = "en"
            out2 = io.StringIO()
            with redirect_stdout(out2):
                code2 = cli.main(["--help"])
            self.assertEqual(code2, 0)
            self.assertIn("Personal assistant CLI", out2.getvalue())

    def test_refus_parole_et_notification_bascule(self):
        i18n.configurer("en")
        with self.assertRaises(Refus) as r_en:
            paroles.lire_reference("")
        self.assertEqual(r_en.exception.code, "parole_absente")
        self.assertIn("requires the owner's word", r_en.exception.raison)

        code_en, raison_en = paroles.refus_pour("auteur_faux", "bot@bridge", "owner@bridge")
        self.assertEqual(code_en, "auteur_faux")
        self.assertIn("not from the owner", raison_en)

        i18n.configurer("fr")
        with self.assertRaises(Refus) as r_fr:
            paroles.lire_reference("")
        self.assertEqual(r_fr.exception.code, "parole_absente")
        self.assertIn("exige la parole du titulaire", r_fr.exception.raison)

        code_fr, raison_fr = paroles.refus_pour("auteur_faux", "bot@bridge", "owner@bridge")
        self.assertEqual(code_fr, "auteur_faux")
        self.assertIn("n'est pas du titulaire", raison_fr)

        c = configparser.ConfigParser()
        c.read_dict(config.DEFAUTS)
        c.set("notification", "mode", "notes")
        i18n.configurer("en")
        with self.assertRaises(Refus) as n_en:
            notification.exiger_pont(c, "router")
        self.assertEqual(n_en.exception.code, notification.MOTIF_HORS_PONT)
        self.assertIn("only available with control bridge", n_en.exception.raison)

        i18n.configurer("fr")
        with self.assertRaises(Refus) as n_fr:
            notification.exiger_pont(c, "router")
        self.assertEqual(n_fr.exception.code, notification.MOTIF_HORS_PONT)
        self.assertIn("n'existe qu'avec le pont de contrôle", n_fr.exception.raison)

    def test_accueil_bascule(self):
        ligne = {"canal": "Projet", "envoi": "auto", "marque": "marquee"}
        i18n.configurer("en")
        self.assertIn("can reply ALONE", services_accueil.phrase_ligne(ligne))
        self.assertIn("personal assistant of Alex", services_accueil.role("Alex")[0])

        i18n.configurer("fr")
        self.assertIn("peut répondre SEUL", services_accueil.phrase_ligne(ligne))
        self.assertIn("Assistant personnel de Alex", services_accueil.role("Alex")[0])


class TestRetrocompatibilite(_IsoleLangue):
    def test_noms_commandes_et_cles_json_identiques(self):
        i18n.configurer("en")
        cmds_en = sorted(cli.charger_commandes().keys())
        env_ok_en = cli.enveloppe_ok("etat", {"x": 1}, [], "2026-01-15T12:00:00Z")
        env_ref_en = cli.enveloppe_refus("envoyer", [{"code": "c", "raison": "r", "regle": "g"}], "2026-01-15T12:00:00Z")

        i18n.configurer("fr")
        cmds_fr = sorted(cli.charger_commandes().keys())
        env_ok_fr = cli.enveloppe_ok("etat", {"x": 1}, [], "2026-01-15T12:00:00Z")
        env_ref_fr = cli.enveloppe_refus("envoyer", [{"code": "c", "raison": "r", "regle": "g"}], "2026-01-15T12:00:00Z")

        self.assertEqual(cmds_en, cmds_fr)
        self.assertEqual(set(env_ok_en.keys()), set(env_ok_fr.keys()))
        self.assertEqual(set(env_ref_en.keys()), set(env_ref_fr.keys()))

    def test_erreur_config_cli_en_et_fr(self):
        with tempfile.TemporaryDirectory() as d:
            chemin = os.path.join(d, "assistant.ini")
            with open(chemin, "w", encoding="utf-8") as f:
                f.write("[general]\nfuseau = Mars/Olympus\n")
            os.environ["ASSISTANT_CONF"] = chemin
            faux_cmds = {"ping": {"nom": "ping", "aide": "ping", "args": [], "fn": lambda c, a, x: {"ok": 1}}}

            os.environ[i18n.VAR_ENV] = "en"
            err_en = io.StringIO()
            with redirect_stderr(err_en):
                code_en = cli.main(["ping"], commandes=faux_cmds)
            self.assertEqual(code_en, CODE_USAGE)
            self.assertIn("usage: setting [general] fuseau:", err_en.getvalue())

            os.environ[i18n.VAR_ENV] = "fr"
            err_fr = io.StringIO()
            with redirect_stderr(err_fr):
                code_fr = cli.main(["ping"], commandes=faux_cmds)
            self.assertEqual(code_fr, CODE_USAGE)
            self.assertIn("usage : réglage [general] fuseau :", err_fr.getvalue())


if __name__ == "__main__":
    unittest.main()
