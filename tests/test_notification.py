"""Tests purs d' : adaptateur de notification (bridge | notes | commande). Ni base, ni Bridge, ni M365."""
import configparser
import subprocess
import unittest

from assistant import pont, config, notification, paroles, services_collecte
try:
    from assistant import services_routage
except ImportError:
    services_routage = None
from assistant.cli import Contexte
from assistant.erreurs import ErreurExterne, ErreurUsage, Refus


def conf(mode=None, **reglages):
    c = configparser.ConfigParser()
    c.read_dict(config.DEFAUTS)
    if mode:
        c.set("notification", "mode", mode)
    for cle, val in reglages.items():
        section, nom = cle.split("__")
        c.set(section, nom, val)
    return c


def conf_bridge():
    return conf("bridge", bridge__cmd="/usr/local/bin/my-bridge",
                bridge__channel="11", bridge__owner_channel="10", bridge__owner_author="camille@bridge")


class Piege:
    """Connexion ou connecteur qui échoue à tout usage : prouve qu'on n'y touche pas."""

    def __init__(self):
        self.appels = []

    def __getattr__(self, nom):
        self.appels.append(nom)
        raise AssertionError("usage interdit : %s" % nom)


class Faux:
    """Faux lanceur Bridge : enregistre les appels, rend la réponse JSON programmée."""

    def __init__(self, code=0, out='{"ok": true, "message_id": 4242}', err=""):
        self.appels, self.rep = [], (code, out, err)

    def __call__(self, cmd, entree=None, timeout=60):
        self.appels.append((cmd, entree))
        return self.rep


class AvecFauxPont(unittest.TestCase):
    def setUp(self):
        self._l = pont.LANCEUR_DEFAUT
        self.faux = pont.LANCEUR_DEFAUT = Faux()

    def tearDown(self):
        pont.LANCEUR_DEFAUT = self._l


class TestReglages(unittest.TestCase):
    def test_defaut_notes(self):
        self.assertEqual(notification.mode(conf()), "notes")
        c = configparser.ConfigParser()          # une config sans section [notification] : notes par défaut
        self.assertEqual(notification.mode(c), "notes")

    def test_mode_inconnu_refuse(self):
        with self.assertRaises(ErreurUsage):
            notification.mode(conf("slack"))

    def test_bridge_exige_seulement_en_mode_bridge(self):
        self.assertIsNone(notification.fil_titulaire(conf("notes")))
        self.assertIsNone(notification.fil_titulaire(conf("command")))
        self.assertIsNone(notification.fil_titulaire(conf("commande")))
        with self.assertRaises(ErreurUsage):
            notification.fil_titulaire(conf("bridge"))
        self.assertEqual(notification.fil_titulaire(conf_bridge()), "10")

    def test_ref_notes(self):
        self.assertEqual(notification.ref_notes(conf("notes", collecte__chats_notes=" 48:notes , 12:notes")), "48:notes")
        with self.assertRaises(ErreurUsage):
            notification.ref_notes(conf("notes", collecte__chats_notes=""))


class TestDecisions(unittest.TestCase):
    def test_suspendu_rien_ne_part(self):
        d = notification.decider(True, 0, 20)
        self.assertFalse(d["envoyer"])
        self.assertIn("suspendu", d["raison"])

    def test_plafond(self):
        self.assertTrue(notification.decider(False, 19, 20)["envoyer"])
        d = notification.decider(False, 20, 20)
        self.assertFalse(d["envoyer"])
        self.assertTrue(d["raison"].startswith(notification.RETOUR_RETENU))

    def test_retenues_en_une_ligne(self):
        self.assertEqual(notification.texte_avec_retenues("réveil 3 : titulaire", 0), "réveil 3 : titulaire")
        t = notification.texte_avec_retenues("réveil 3 : titulaire", 4)
        self.assertEqual(t.splitlines()[0][:2], "4 ")
        self.assertEqual(t.splitlines()[1], "réveil 3 : titulaire")

    def test_carte(self):
        t = notification.texte_carte("Proposition #7 — réponse à X", ["Envoyer", "Corriger"], 1)
        self.assertIn("Proposition #7", t)
        self.assertIn("1. Envoyer (recommandé)", t)
        self.assertIn("2. Corriger", t)
        self.assertIn("notes <id>", t)
        self.assertNotIn("🤖", t)          # la marque est posée par la porte, jamais deux fois


class TestCommande(unittest.TestCase):
    def test_argv_sans_shell(self):
        c = conf("commande", notification__commande_reveil="/opt/bin/reveiller --agent 'mon agent'")
        self.assertEqual(notification.argv_commande(c, "réveil 3 : titulaire ; rm -rf /"),
                         ["/opt/bin/reveiller", "--agent", "mon agent", "réveil 3 : titulaire ; rm -rf /"])

    def test_argv_absente(self):
        with self.assertRaises(ErreurUsage):
            notification.argv_commande(conf("commande"), "x")

    def test_execution(self):
        vus = []

        def ex(argv, **kw):
            vus.append((argv, kw))
            return subprocess.CompletedProcess(argv, 0, "ok", "")
        c = conf("commande", notification__commande_reveil="reveiller", notification__delai_s="7")
        ok, sortie = notification.Commande(ex).signe(c, "réveil 9 : urgent")
        self.assertTrue(ok)
        self.assertEqual(vus[0][0], ["reveiller", "réveil 9 : urgent"])
        self.assertFalse(vus[0][1]["shell"])
        self.assertEqual(vus[0][1]["timeout"], 7)

    def test_echecs(self):
        def lent(argv, **kw):
            raise subprocess.TimeoutExpired(argv, kw["timeout"])

        def absent(argv, **kw):
            raise FileNotFoundError(argv[0])

        def code(argv, **kw):
            return subprocess.CompletedProcess(argv, 2, "", "boum")
        for ex, attendu in ((lent, "arrêtée après 30 s"), (absent, "introuvable"), (code, "code 2")):
            ok, sortie = notification.executer_commande(["x", "l"], 30, ex)
            self.assertFalse(ok)
            self.assertIn(attendu, sortie)

    def test_ligne_vide(self):
        self.assertFalse(notification.Commande(lambda *a, **k: 1 / 0).signe(conf("commande"), " ")[0])


class TestModeBridgeInchange(AvecFauxPont):
    """En mode `bridge`, les appels sont ceux d' ; la porte du chat de notes est inatteignable."""

    def test_reveil_signe_bridge(self):
        import json
        ctx = Contexte(conf_bridge())
        n = services_collecte._notifieur(Piege(), ctx, True)
        self.assertIs(n, pont)
        ok, _ = n.signe(ctx.conf, "réveil 5 : titulaire")
        self.assertTrue(ok)
        self.assertEqual(self.faux.appels[0][0], ["/usr/local/bin/my-bridge"])
        self.assertEqual(json.loads(self.faux.appels[0][1]), {"action": "wake", "text": "réveil 5 : titulaire"})

    def test_pas_de_reveil_a_sec(self):
        self.assertIsNone(services_collecte._notifieur(Piege(), Contexte(conf("notes")), False))

    def test_proposition_question_bridge(self):
        import json
        con, conn = Piege(), Piege()
        r = notification.poser_proposition(con, Contexte(conf_bridge()), "Q", ["A", "B"], 1, "Proposition #1", conn)
        self.assertEqual(r, {"canal": "bridge", "fil": "10", "message_id": 4242})
        cmd, entree = self.faux.appels[0]
        self.assertEqual(cmd, ["/usr/local/bin/my-bridge"])
        self.assertEqual(json.loads(entree), {
            "action": "ask", "channel": "10", "text": "Q",
            "options": ["A", "B"], "recommended": 1, "summary": "Proposition #1",
        })
        self.assertEqual(con.appels + conn.appels, [])

    def test_compte_rendu_bridge(self):
        import json
        con, conn = Piege(), Piege()
        r = notification.compte_rendu(con, Contexte(conf_bridge()), "CR", "Envoi automatique #3", conn)
        self.assertEqual(r["canal"], "bridge")
        self.assertEqual(self.faux.appels[0][0], ["/usr/local/bin/my-bridge"])
        self.assertEqual(json.loads(self.faux.appels[0][1]), {
            "action": "post", "channel": "10", "text": "CR", "summary": "Envoi automatique #3",
        })
        self.assertEqual(con.appels + conn.appels, [])

    def test_porte_notes_inatteignable(self):
        con, conn = Piege(), Piege()
        with self.assertRaises(ErreurUsage):
            notification.ecrire_notes(con, Contexte(conf_bridge()), "texte", "réveil", conn)
        self.assertEqual(con.appels + conn.appels, [])
        self.assertEqual(self.faux.appels, [])

    def test_parole_fil_acceptee_en_bridge(self):
        self.assertIsNone(paroles.refuser_fil_sans_pont(conf_bridge(), "fil 10 msg 43"))

    @unittest.skipIf(services_routage is None, "services_routage excluded from public export")
    def test_routage_passe_en_bridge(self):
        g = services_routage._avec_pont(lambda con, args, ctx: "fait")
        self.assertEqual(g(None, {}, Contexte(conf_bridge())), "fait")


class TestSansPont(AvecFauxPont):
    def test_notifieurs(self):
        self.assertIsInstance(services_collecte._notifieur(None, Contexte(conf("notes")), True), notification.Notes)
        self.assertIsInstance(services_collecte._notifieur(None, Contexte(conf("commande")), True), notification.Commande)

    def test_parole_fil_refusee(self):
        for m in ("notes", "commande"):
            ctx = Contexte(conf(m))
            with self.assertRaises(Refus) as e:
                paroles.exiger(Piege(), ctx, "fil 10 msg 45")
            self.assertEqual(e.exception.code, "parole_hors_mode")
            self.assertIn("notes <id>", e.exception.raison)
        self.assertEqual(self.faux.appels, [])

    @unittest.skipIf(services_routage is None, "services_routage excluded from public export")
    def test_routage_refuse(self):
        noms = {"router", "depot lister", "depot voir", "depot qualifier", "depot completer", "routage couverture",
                "sujet depot"}
        for c in services_routage.COMMANDES:
            if c["nom"] in noms:
                with self.assertRaises(Refus) as e:
                    c["fn"](Piege(), {}, Contexte(conf("notes")))
                self.assertEqual(e.exception.code, notification.MOTIF_HORS_PONT)
        self.assertEqual(self.faux.appels, [])

    def test_proposition_echec_sans_pont(self):
        """Mode notes : la carte passe par la porte ; un refus de la porte devient ErreurExterne, Bridge jamais appelé."""
        sauve = notification.ecrire_notes
        vus = []

        def porte(con, ctx, texte, nature, connecteur=None):
            vus.append((texte, nature))
            return {"ok": False, "raison": "suspendu : interrupteur", "envoi_id": None, "ref_message": None}
        notification.ecrire_notes = porte
        try:
            with self.assertRaises(ErreurExterne):
                notification.poser_proposition(None, Contexte(conf("notes")), "Q", ["A"], 1, "Proposition #2")
            ok, sortie = notification.Notes(None, Contexte(conf("notes"))).signe(None, "réveil 1 : titulaire")
        finally:
            notification.ecrire_notes = sauve
        self.assertIn("1. A (recommandé)", vus[0][0])
        self.assertEqual(vus[0][1], "Proposition #2")
        self.assertEqual((ok, sortie), (False, "suspendu : interrupteur"))
        self.assertEqual(self.faux.appels, [])


if __name__ == "__main__":
    unittest.main()
