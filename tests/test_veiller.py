"""Tests purs du démon portable `visum veiller`."""
import configparser
import os
import tempfile
import unittest
from unittest import mock

from assistant import services_collecte
from assistant.noyau import depot, temps


class _Ctx:
    def __init__(self, conf, now="2026-12-04T10:00:00Z"):
        self.conf = conf
        self._now = now
        self.avertissements = []

    def maintenant(self):
        return self._now

    def avertir(self, msg):
        self.avertissements.append(msg)


def _conf():
    c = configparser.ConfigParser()
    c.read_dict({
        "general": {"fuseau": "Europe/Paris"},
        "collecte": {"heure_debut": "8", "heure_fin": "20", "notes_hors_creneau": "0", "chats_notes": ""},
        "espace.perso": {"nom": "Perso", "categorie": "perso", "actif": "1",
                         "heure_debut": "7", "heure_fin": "23", "jours_ouvres_seulement": "0"},
        "compte.google-perso": {"espace": "perso", "provider": "gmail", "actif": "1"},
    })
    return c


class TestVeillerPortable(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.con = depot.ouvrir(os.path.join(self.tmp.name, "test.db"))
        temps.configurer("Europe/Paris")

    def tearDown(self):
        self.con.close()
        self.tmp.cleanup()

    def test_veiller_execute_n_tours_et_isole_erreurs(self):
        appels = []

        def faux_collecter(con, args, ctx):
            appels.append(bool(args.get("teams")))
            if len(appels) == 1:
                raise RuntimeError("panne réseau transitoire")
            return {"fait": True, "ok": True}

        ctx = _Ctx(_conf())
        with mock.patch.object(services_collecte, "cmd_collecter", side_effect=faux_collecter):
            res = services_collecte.cmd_veiller(
                self.con,
                {"intervalle": 0, "tours": 2, "force": True},
                ctx,
            )
        self.assertEqual(res["tours"], 2)
        self.assertEqual(res["erreurs"], 1)
        self.assertEqual(len(appels), 2)
        self.assertTrue(res["dernier"]["fait"])
        self.assertEqual(len(ctx.avertissements), 1)

    def test_creneau_espace_weekend_et_soir(self):
        # Samedi 5 décembre 2026 à 21h30 Paris (20h30 UTC)
        ctx = _Ctx(_conf(), now="2026-12-05T20:30:00Z")
        esp_perso = {"heure_debut": 7, "heure_fin": 23, "jours_ouvres_seulement": False}
        esp_pro = {"heure_debut": 8, "heure_fin": 20, "jours_ouvres_seulement": True}
        self.assertTrue(services_collecte._creneau(ctx, ctx.maintenant(), esp_perso))
        self.assertFalse(services_collecte._creneau(ctx, ctx.maintenant(), esp_pro))


if __name__ == "__main__":
    unittest.main()
