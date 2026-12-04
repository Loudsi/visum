"""fuseau configurable. Les mêmes fonctions, vues de trois fuseaux (purs, sans base ni réseau)."""
import configparser
import os
import tempfile
import unittest

from assistant import cli, config
try:
    from assistant import compat
except ImportError:
    compat = None
from assistant.connecteurs.m365 import analyse
from assistant.erreurs import ErreurUsage
from assistant.noyau import agenda as ag
from assistant.noyau import temps

# fuseau -> (« 14:00 » saisi le 15/01 -> UTC, heure_locale de 12:00Z, minuit local du 15/01 -> UTC, nom donné à Graph)
CAS = {
    "Europe/Paris": ("2026-01-15T13:00:00Z", "2026-01-15T13:00+01:00", "2026-01-14T23:00:00Z", "Romance Standard Time"),
    "America/Toronto": ("2026-01-15T19:00:00Z", "2026-01-15T07:00-05:00", "2026-01-15T05:00:00Z", "America/Toronto"),
    "UTC": ("2026-01-15T14:00:00Z", "2026-01-15T12:00+00:00", "2026-01-15T00:00:00Z", "UTC"),
}


def tearDownModule():
    temps.configurer(None)


class TestTroisFuseaux(unittest.TestCase):
    def chacun(self):
        for nom, attendu in CAS.items():
            temps.configurer(nom)
            with self.subTest(nom):
                yield attendu

    def test_saisie_et_affichage(self):
        for saisi, affiche, _, _ in self.chacun():
            self.assertEqual(temps.saisie_vers_utc_iso("2026-01-15T14:00"), saisi)
            self.assertEqual(ag.parse_heure("2026-01-15 14:00"), saisi)
            self.assertEqual(temps.heure_locale("2026-01-15T12:00:00Z"), affiche)
            self.assertEqual(temps.paris_iso("2026-01-15T12:00:00Z"), affiche)
            self.assertEqual(temps.saisie_vers_utc_iso("2026-01-15T14:00Z"), "2026-01-15T14:00:00Z")

    def test_journee_entiere(self):
        for _, _, minuit, graph in self.chacun():
            debut, fin = ag.plage_journee("2026-01-15")
            self.assertEqual(debut, minuit)
            self.assertEqual(analyse._horaire_journee(debut), {"dateTime": "2026-01-15T00:00:00", "timeZone": graph})
            self.assertEqual(analyse.fenetre_agenda(1, temps.analyser("2026-01-15T12:00:00Z")), (debut, fin))
            # bornes rendues par Graph à minuit UTC ou à minuit local : même jour partout
            for d, f in ((debut, fin), ("2026-01-15T00:00:00Z", "2026-01-16T00:00:00Z")):
                ev = {"debut": d, "fin": f, "toute_journee": True}
                self.assertEqual(ag.bornes(ev), (temps.analyser(debut).timestamp(), temps.analyser(fin).timestamp()))

    def test_creneau_et_points(self):
        for saisi, _, _, _ in self.chacun():        # jeudi 14:00 locales
            self.assertTrue(temps.en_creneau(temps.analyser(saisi)))
            self.assertEqual(temps.point_courant(saisi), "13h")
            huit = temps.saisie_vers_utc_iso("2026-01-15T08:05")
            self.assertEqual(temps.point_du_jour(temps.analyser(huit)), "8h")
            self.assertFalse(temps.en_creneau(temps.analyser(temps.saisie_vers_utc_iso("2026-01-15T07:59"))))
            self.assertEqual(temps.jour_local(temps.saisie_vers_utc_iso("2026-01-15T23:59")), "2026-01-15")


class TestFuseauSysteme(unittest.TestCase):
    """Réglage vide : le fuseau du système (TZ, POSIX), changement d'heure compris."""

    @unittest.skipUnless(hasattr(__import__("time"), "tzset"), "tzset : POSIX seulement")
    def test_systeme(self):
        import time
        avant = os.environ.get("TZ")
        try:
            os.environ["TZ"] = "America/Toronto"
            time.tzset()
            temps.configurer("")
            self.assertEqual(temps.nom_fuseau(), "America/Toronto")
            self.assertEqual(temps.saisie_vers_utc_iso("2026-01-15T14:00"), "2026-01-15T19:00:00Z")
            self.assertEqual(temps.heure_locale("2026-07-15T12:00:00Z"), "2026-07-15T08:00-04:00")
            # heure murale gardée à travers le passage à l'été (08/03/2026)
            self.assertEqual(temps.ajouter_jours_ouvres("2026-03-06T14:00:00Z", 1), "2026-03-09T13:00:00Z")
            self.assertEqual(temps.borne_depuis_point(None, "2026-03-09T12:00:00Z"), "2026-03-08T05:00:00Z")
        finally:
            os.environ.pop("TZ") if avant is None else os.environ.__setitem__("TZ", avant)
            time.tzset()


class TestReglageEtAlias(unittest.TestCase):
    def charger(self, texte):
        with tempfile.TemporaryDirectory() as d:
            chemin = os.path.join(d, "assistant.ini")
            with open(chemin, "w", encoding="utf-8") as f:
                f.write(texte)
            return config.charger(chemin)

    def test_reglage(self):
        self.assertEqual(config.DEFAUTS["general"]["fuseau"], "")
        self.assertIsInstance(self.charger("[general]\nfuseau = America/Toronto\n"), configparser.ConfigParser)
        self.assertEqual(temps.nom_fuseau(), "America/Toronto")
        with self.assertRaises(ErreurUsage):
            self.charger("[general]\nfuseau = Mars/Olympus\n")

    def test_alias_de_sortie(self):
        temps.configurer("UTC")
        base = temps.avec_cles_locales(cli.enveloppe_ok(
            "x", {"l": [{"recu_paris": "a", "date_paris": "b", "dernier_de_titulaire_paris": "c"}]}, [],
            "2026-01-15T12:00:00Z"))
        sortie = compat.avec_alias(base) if compat is not None else base
        self.assertEqual(sortie["heure_locale"], sortie["heure_paris"])
        ligne = sortie["donnees"]["l"][0]
        self.assertEqual((ligne["recu_local"], ligne["recu_paris"], ligne["date_locale"]), ("a", "a", "b"))
        self.assertEqual(ligne["dernier_de_titulaire_local"], "c")
        if compat is not None:
            self.assertEqual(ligne[compat.CLES_SORTIE["dernier_de_titulaire_paris"]], "c")


if __name__ == "__main__":
    unittest.main()
