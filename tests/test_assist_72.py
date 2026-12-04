"""connecteurs modulaires. Un connecteur factice s'enregistre et le cœur l'atteint sans Microsoft 365.
Pur : ni base ni réseau (la traversée avec une base et la migration 21 se recettent à part, sur une copie)."""
import ast
import configparser
import os
import pathlib
import subprocess
import sys
import tempfile
import types
import unittest

from assistant import cli, collecte, config, paroles, services_collecte, services_connexion, services_envoi
try:
    from assistant import compat
except ImportError:
    compat = None
from assistant import services_etat, services_memoire
from assistant.connecteurs import base, registre
from assistant.erreurs import ErreurExterne, ErreurUsage
from assistant.noyau import schema, texte

RACINE = pathlib.Path(__file__).resolve().parents[1]


def factice(nom="factice", **plus):
    """Un connecteur minimal : le contrat, rien d'autre."""
    m = types.ModuleType("connecteur_" + nom)
    m.NOM = nom
    for f in base.FONCTIONS_CONTRAT:
        setattr(m, f, lambda *a, **k: {})
    m.moi = lambda: {"mail": "camille@exemple.test", "adresses": ["Camille@Exemple.test"], "nom": "  Camille Test "}
    for cle, valeur in plus.items():
        setattr(m, cle, valeur)
    return m


class AvecFactice(unittest.TestCase):
    def setUp(self):
        self.addCleanup(registre.configurer, registre.systeme())
        self.addCleanup(registre.retirer, "factice")
        self.mock = factice()
        registre.enregistrer("factice", self.mock)
        registre.configurer("factice")


class TestRegistre(unittest.TestCase):
    def test_defaut_m365_tient_le_contrat(self):
        module = registre.charger("m365")
        self.assertEqual((registre.DEFAUT, module.NOM, base.manque_au_contrat(module)), ("m365", "m365", []))

    def test_inconnu_et_incomplet_refuses(self):
        with self.assertRaises(ErreurUsage):
            registre.configurer("inexistant")
        registre.enregistrer("creux", types.ModuleType("creux"))
        self.addCleanup(registre.retirer, "creux")
        with self.assertRaisesRegex(ErreurUsage, "incomplet"):
            registre.charger("creux")

    def test_module_nomme_dans_la_configuration(self):
        sys.modules["paquet_factice.connecteur"] = factice("ailleurs")
        sys.modules["paquet_factice"] = types.ModuleType("paquet_factice")
        sys.modules["paquet_factice"].connecteur = sys.modules["paquet_factice.connecteur"]
        self.addCleanup(sys.modules.pop, "paquet_factice", None)
        self.addCleanup(sys.modules.pop, "paquet_factice.connecteur", None)
        self.addCleanup(registre.configurer, registre.systeme())
        self.addCleanup(registre.retirer, "ailleurs")
        with tempfile.NamedTemporaryFile("w", suffix=".ini", delete=False) as f:
            f.write("[connecteur]\nmodule = paquet_factice.connecteur\n")
        self.addCleanup(os.unlink, f.name)
        config.charger(f.name)
        self.assertEqual(registre.systeme(), "ailleurs")


class TestLeCoeurPasseParLeRegistre(AvecFactice):
    def test_les_services_recoivent_le_connecteur_actif(self):
        for service in (services_envoi, services_collecte, services_etat):
            self.assertIs(service._connecteur(), self.mock)
        self.assertEqual(collecte.adresses_titulaire(self.mock), {"camille@exemple.test"})
        self.assertEqual(collecte.nom_titulaire(self.mock), "Camille Test")

    def test_connexion_appartient_au_connecteur(self):
        self.mock.connexion = lambda etat=False: {"factice": True, "etat": etat}
        self.assertEqual(services_connexion.cmd_connexion(None, {"etat": True}, None), {"factice": True, "etat": True})

    def test_aide_absente_refus_clair(self):
        with self.assertRaisesRegex(ErreurExterne, "factice.*valider_reaction"):
            registre.capacite("valider_reaction")
        self.assertEqual((registre.libelle(), registre.systeme()), ("factice", "factice"))

    def test_liens_vers_un_connecteur(self):
        self.assertIn("factice", services_memoire.systemes_lien())
        self.assertEqual(services_memoire.cle_lien("factice", None), "message")
        with self.assertRaises(ErreurUsage):
            services_memoire.exiger_systeme_lien("inconnu")


class TestIndependanceDeM365(unittest.TestCase):
    def test_aucun_import_direct_hors_du_connecteur(self):
        fautes = []
        for f in (RACINE / "assistant").rglob("*.py"):
            if "m365" in f.relative_to(RACINE).parts:
                continue
            for n in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
                if isinstance(n, ast.ImportFrom):
                    noms = ["%s.%s" % (n.module or "", a.name) for a in n.names]
                elif isinstance(n, ast.Import):
                    noms = [a.name for a in n.names]
                else:
                    continue
                fautes += ["%s : %s" % (f.name, x) for x in noms if "m365" in x.split(".")]
        self.assertEqual(fautes, [])

    def test_toutes_les_commandes_se_chargent_sans_m365(self):
        # processus à part : bloquer le paquet ici fausserait les imports des autres tests
        code = ("import sys; sys.modules['assistant.connecteurs.m365'] = None\n"
                "from assistant import cli, config\n"
                "cli.construire_parseur(cli.charger_commandes()); config.charger('/inexistant')\n"
                "print([m for m in sys.modules if m.startswith('assistant.connecteurs.m365.')])")
        p = subprocess.run([sys.executable, "-c", code], cwd=str(RACINE), capture_output=True, text=True, timeout=60)
        self.assertEqual((p.returncode, p.stdout.strip()), (0, "[]"), p.stderr)


class TestCanalDeParole(unittest.TestCase):
    def setUp(self):
        paroles.enregistrer_canal_parole("sms", lambda con, ctx, ref: {"id": 7},
                                         analyser=lambda t: t[4:] if t.startswith("sms ") else None)
        self.addCleanup(paroles.retirer_canal_parole, "sms")

    def test_reference_et_libelle(self):
        self.assertEqual(paroles.lire_reference("sms 1700.42"), ("sms", "1700.42"))
        self.assertEqual(paroles.exiger(None, None, "sms 1700.42"), 7)
        self.assertEqual(paroles.libelle({"source": "sms", "ref_externe": "1700.42", "canal_msg": 3}), "sms 1700.42")

    def test_bridge_et_notes_inchanges(self):
        self.assertEqual(paroles.lire_reference("fil 10 msg 42"), (10, 42))
        self.assertEqual(paroles.lire_reference("notes 42"), ("notes", "42"))
        self.assertEqual(paroles.libelle({"source": "bridge", "canal_fil": 10, "canal_msg": 42}), "fil 10 msg 42")
        with self.assertRaises(ValueError):
            paroles.enregistrer_canal_parole("bridge", lambda *a: None)

    def test_hors_bridge_on_compare_les_heures(self):
        parole = {"source": "sms", "canal_fil": 0, "canal_msg": 3, "dite_le": "2026-10-16T09:00:00Z"}
        refus = paroles.refus_liaison_decision(parole, "10", 99, False, question_le="2026-10-16T10:00:00Z")
        self.assertEqual([r["code"] for r in refus], ["parole_anterieure"])
        self.assertEqual(paroles.refus_liaison_surcharge(parole, "10", False), [])


class TestCompatibilite(unittest.TestCase):
    def _parse(self, *argv):
        return cli.construire_parseur(cli.charger_commandes()).parse_args(list(argv))

    @unittest.skipIf(compat is None, "compat module excluded from public export")
    def test_sorties_sous_les_deux_noms(self):
        rendu = compat.avec_alias({"messages": [{"ref_message": "a", "compte_id": "b"}]})["messages"][0]
        self.assertEqual((rendu["graph_message_id"], rendu["aad_id"]), ("a", "b"))

    def test_anciennes_options(self):
        for option in ("--lire-source", "--lire-graph"):
            self.assertTrue(self._parse("agenda", "lister", option).lire_source)
        for option in ("--ref-message", "--graph-message-id"):
            self.assertEqual(self._parse("envoi", "resoudre", "1", "--issue", "envoye", option, "x").ref_message, "x")
        if compat is not None:
            self.assertEqual(self._parse("lien", "chercher", "graph", "x").systeme, "m365")


class TestPartageEtMigration(unittest.TestCase):
    def test_texte_partage_reexporte_par_m365(self):
        from assistant.connecteurs.m365 import analyse
        for nom in ("texte_vers_html", "markdown_vers_html", "est_bloc", "sujet_de_bloc", "MARQUE_BLOC", "MONTRE_COMME"):
            self.assertIs(getattr(analyse, nom), getattr(texte, nom), nom)

    def test_simulation_de_mail_avec_pieces(self):
        # défaut trouvé en déplaçant `--simuler` dans le connecteur : un nom non importé, qu'aucun test ne voyait
        pieces = [{"nom": "p.txt", "taille": 5, "mime": "text/plain"},
                  {"nom": "g.bin", "taille": 9 * 1024 * 1024, "mime": "application/octet-stream"}]
        calc = {"to": ["a@exemple.test"], "cc": []}
        for operation in ("transferer", "repondre", "creer"):
            appels = registre.charger("m365").requetes_mail(operation, calc, "Objet", "<p>x</p>", pieces)
            self.assertEqual(appels[0]["methode"], "POST")
            self.assertIn("PUT", [x["methode"] for x in appels])

    def test_exceptions_du_contrat(self):
        from assistant.connecteurs.m365 import connecteur, graph
        self.assertIs(graph.ErreurEnvoiIncertain, base.ErreurEnvoiIncertain)
        self.assertIs(connecteur.ErreurMembresEcart, base.ErreurMembresEcart)

    @unittest.skipIf(len(schema.MIGRATIONS) == 1, "squashed public schema")
    def test_migration_21_en_place(self):
        self.assertTrue(callable(schema.MIGRATIONS[21]))
        self.assertEqual(sorted(schema.MIGRATIONS), list(range(1, max(schema.MIGRATIONS) + 1)))


if __name__ == "__main__":
    unittest.main()
