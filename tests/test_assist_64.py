"""Tests purs: mode réactif temporaire d'une discussion — son réveil n'attend pas le calme de 2 min (lot N18).
Ni base (même en mémoire), ni réseau, ni horloge réelle."""
import contextlib
import io
import unittest
from datetime import datetime, timedelta, timezone

from assistant import cli, collecte
from assistant.noyau import regles, schema, temps

T0 = datetime(2026, 11, 25, 16, 0, 0, tzinfo=timezone.utc)      # 17h00 Paris, un mercredi, dans le créneau


def iso(secondes=0, base=T0):
    return temps.vers_utc_iso(base + timedelta(seconds=secondes))


def etat(maintenant, **kw):
    e = {"maintenant": maintenant, "messages_nouveaux": [], "messages_reportes": [], "reveil_ouvert": None,
         "reveil_titulaire_ouvert": None, "point_du_jour": None, "hors_creneau": False, "calme_min": regles.CALME_MIN,
         "en_attente_pour_point": {"non_urgents": 0, "relances_dues": 0, "mandats_proposes": 0, "comptes_rendus": 0},
         "sante": {"collecte_echecs_consecutifs": 0, "jeton_valide": True, "signe_refuse": False,
                   "derniere_alerte_sante": None}}
    e.update(kw)
    return e


def info(id, s, canal=1, **kw):
    m = {"id": id, "canal_id": canal, "canal_type": "chat_1a1", "urgence": "aucune", "couvert_par_mandat_auto": False,
         "sujet_a_cadrer": False, "message_entrant": True, "recu_le": iso(s), "de_titulaire": False}
    m.update(kw)
    return m


def raf(canal, *paires):
    return {canal: [{"id": i, "recu_le": iso(s)} for i, s in paires]}


def emis(plan):
    return [(r["motif"], r["message_ids"]) for r in plan["reveils"]]


class TestFinModeReactif(unittest.TestCase):
    def test_activation_duree_par_defaut_30_min(self):
        self.assertEqual(regles.REACTIF_MIN_DEFAUT, 30)
        self.assertEqual(regles.fin_mode_reactif(None, iso(0)), iso(1800))
        self.assertEqual(regles.fin_mode_reactif(None, iso(0), 30), iso(1800))

    def test_duree_choisie(self):
        self.assertEqual(regles.fin_mode_reactif(None, iso(0), 45), iso(2700))
        self.assertEqual(regles.fin_mode_reactif(None, iso(600), 5), iso(900))

    def test_bornes_1_a_120(self):
        self.assertEqual(regles.REACTIF_MIN_MAX, 120)
        self.assertEqual(regles.fin_mode_reactif(None, iso(0), 1), iso(60))
        self.assertEqual(regles.fin_mode_reactif(None, iso(0), 120), iso(7200))

    def test_duree_hors_bornes_refusee(self):
        for minutes in (0, -5, 121, 600):
            with self.assertRaises(ValueError, msg=str(minutes)):
                regles.fin_mode_reactif(None, iso(0), minutes)

    def test_prolonge_sans_raccourcir(self):
        actif = iso(1800)                                   # fenêtre posée à T0, valable jusqu'à T+30 min
        # à T+10 min, on redemande 5 min : la fenêtre en cours va plus loin, rien ne bouge
        self.assertEqual(regles.fin_mode_reactif(actif, iso(600), 5), actif)
        # à T+10 min, on redemande 30 min : prolongée jusqu'à T+40 min
        self.assertEqual(regles.fin_mode_reactif(actif, iso(600), 30), iso(2400))
        # à T+10 min, on redemande 20 min : même fin, rien ne bouge
        self.assertEqual(regles.fin_mode_reactif(actif, iso(600), 20), actif)

    def test_fenetre_expiree_remplacee(self):
        self.assertEqual(regles.fin_mode_reactif(iso(-60), iso(0), 10), iso(600))

    def test_retirer_rend_none(self):
        self.assertIsNone(regles.fin_mode_reactif(iso(1800), iso(600), None))
        self.assertIsNone(regles.fin_mode_reactif(iso(-60), iso(0), None))
        self.assertIsNone(regles.fin_mode_reactif(None, iso(0), None))


class TestEstReactif(unittest.TestCase):
    def test_futur_strict(self):
        self.assertTrue(regles.est_reactif(iso(1), iso(0)))
        self.assertFalse(regles.est_reactif(iso(0), iso(0)))         # arrivée à échéance : terminé
        self.assertFalse(regles.est_reactif(iso(-1), iso(0)))

    def test_absent(self):
        self.assertFalse(regles.est_reactif(None, iso(0)))
        self.assertFalse(regles.est_reactif("", iso(0)))


class TestPlanifierReactif(unittest.TestCase):
    """`etat["reactifs"]` : {canal_id: reactif_jusqu_a}, lu en base par la collecte."""

    def test_pendant_la_fenetre_un_message_frais_part_sans_attendre(self):
        # sans mode réactif : deux messages en 20 s -> reporté (règle du lot N18)
        msgs = [info(1, 0), info(2, 20)]
        self.assertEqual(emis(regles.planifier(etat(iso(30), messages_nouveaux=msgs, rafales=raf(1, (1, 0), (2, 20))))), [])
        plan = regles.planifier(etat(iso(30), messages_nouveaux=msgs, rafales=raf(1, (1, 0), (2, 20)), reactifs={1: iso(1800)}))
        self.assertEqual(emis(plan), [("message_entrant", [1, 2])])
        self.assertEqual(plan["reportes"], [])

    def test_message_deja_reporte_libere(self):
        # reporté à T+100 ; à T+120 le calme n'est pas atteint : il attendrait encore
        reportes = [dict(info(1, 90), reporte_le=iso(100))]
        self.assertEqual(len(regles.planifier(etat(iso(120), messages_reportes=reportes, rafales=raf(1, (1, 90))))["reportes"]), 1)
        plan = regles.planifier(etat(iso(120), messages_reportes=reportes, rafales=raf(1, (1, 90)), reactifs={1: iso(1800)}))
        self.assertEqual(emis(plan), [("message_entrant", [1])])
        self.assertEqual(plan["reportes"], [])

    def test_reporte_et_nouveau_partent_ensemble(self):
        reportes = [dict(info(1, 90), reporte_le=iso(100))]
        plan = regles.planifier(etat(iso(130), messages_reportes=reportes, messages_nouveaux=[info(2, 125)],
                                     rafales=raf(1, (1, 90), (2, 125)), reactifs={1: iso(1800)}))
        self.assertEqual(emis(plan), [("message_entrant", [1, 2])])

    def test_expiration_retour_au_calme(self):
        # fenêtre jusqu'à T+600 ; un message reçu à T+590 part tout de suite, un message reçu à T+650 attend
        plan = regles.planifier(etat(iso(599), messages_nouveaux=[info(1, 590)], rafales=raf(1, (1, 590)), reactifs={1: iso(600)}))
        self.assertEqual(emis(plan), [("message_entrant", [1])])
        plan = regles.planifier(etat(iso(655), messages_nouveaux=[info(2, 650)], rafales=raf(1, (1, 590), (2, 650)),
                                     reactifs={1: iso(600)}))
        self.assertEqual(emis(plan), [])
        self.assertEqual(plan["reportes"][0]["message_ids"], [2])
        # même échéance atteinte à la seconde près
        plan = regles.planifier(etat(iso(600), messages_nouveaux=[info(1, 590)], rafales=raf(1, (1, 590)), reactifs={1: iso(600)}))
        self.assertEqual(emis(plan), [])

    def test_retrait_retour_au_calme(self):
        # avant le retrait la fenêtre était active ; `--retirer` pose NULL, la collecte ne le lit plus
        e = etat(iso(30), messages_nouveaux=[info(1, 0)], rafales=raf(1, (1, 0)), reactifs={})
        self.assertEqual(emis(regles.planifier(e)), [])
        self.assertEqual(len(regles.planifier(e)["reportes"]), 1)
        e = etat(iso(30), messages_nouveaux=[info(1, 0)], rafales=raf(1, (1, 0)), reactifs={1: None})
        self.assertEqual(emis(regles.planifier(e)), [])

    def test_seul_le_canal_concerne(self):
        e = etat(iso(30), messages_nouveaux=[info(1, 0, canal=1), info(2, 5, canal=2)],
                 rafales={**raf(1, (1, 0)), **raf(2, (2, 5))}, reactifs={1: iso(1800)})
        plan = regles.planifier(e)
        self.assertEqual(emis(plan), [("message_entrant", [1])])
        self.assertEqual([r["canal_id"] for r in plan["reportes"]], [2])

    def test_les_autres_motifs_sont_emis_immediatement(self):
        msgs = [info(1, 0, couvert_par_mandat_auto=True), info(2, 1, urgence="immediate"), info(3, 2)]
        plan = regles.planifier(etat(iso(10), messages_nouveaux=msgs, rafales=raf(1, (1, 0), (2, 1), (3, 2)), reactifs={1: iso(1800)}))
        self.assertEqual(emis(plan), [("canal_auto", [1, 2, 3])])

    def test_calme_deja_atteint_rien_ne_change(self):
        # canal réactif, mais le dernier message a plus de 2 min : il partait déjà, sans mention du mode
        plan = regles.planifier(etat(iso(400), messages_nouveaux=[info(1, 0)], rafales=raf(1, (1, 0)), reactifs={1: iso(1800)}))
        self.assertEqual(emis(plan), [("message_entrant", [1])])
        self.assertNotIn("réactif", plan["reveils"][0]["detail"])

    def test_le_detail_dit_le_mode_reactif(self):
        plan = regles.planifier(etat(iso(30), messages_nouveaux=[info(1, 0)], rafales=raf(1, (1, 0)), reactifs={1: iso(1800)}))
        self.assertIn("réactif", plan["reveils"][0]["detail"])
        # un canal réactif et un autre qui attend : le réveil ne porte que le premier
        plan = regles.planifier(etat(iso(30), messages_nouveaux=[info(1, 0, canal=1), info(2, 5, canal=2)],
                                    rafales={**raf(1, (1, 0)), **raf(2, (2, 5))}, reactifs={1: iso(1800)}))
        self.assertIn("réactif", plan["reveils"][0]["detail"])

    def test_sans_le_drapeau_comportement_du_lot_n18(self):
        msgs = [info(1, 0), info(2, 45), info(3, 90)]
        plan = regles.planifier(etat(iso(100), messages_nouveaux=msgs, rafales=raf(1, (1, 0), (2, 45), (3, 90))))
        self.assertEqual(plan["reveils"], [])
        self.assertEqual(plan["reportes"][0]["message_ids"], [1, 2, 3])

    def test_sans_calme_min_rien_ne_change(self):
        e = etat(iso(1), messages_nouveaux=[info(1, 0)], rafales=raf(1, (1, 0)), reactifs={1: iso(1800)})
        e.pop("calme_min")
        plan = regles.planifier(e)
        self.assertEqual([(r["motif"], r["message_ids"]) for r in plan["reveils"]], [("message_entrant", [1])])
        self.assertNotIn("réactif", plan["reveils"][0]["detail"])

    def test_notes_du_titulaire_inchange(self):
        m = info(9, 99, canal=7, canal_type="notes", de_titulaire=True, notes_titulaire=True, message_entrant=False)
        plan = regles.planifier(etat(iso(100), messages_nouveaux=[m], reactifs={7: iso(1800)}))
        self.assertEqual(emis(plan), [("titulaire", [9])])
        self.assertNotIn("réactif", plan["reveils"][0]["detail"])

    def test_hors_creneau_inchange(self):
        e = etat(iso(10), hors_creneau=True, messages_nouveaux=[info(1, 0)], rafales=raf(1, (1, 0)), reactifs={1: iso(1800)})
        self.assertEqual(regles.planifier(e), {"reveils": [], "reportes": []})

    def test_fusion_dans_un_reveil_ouvert_inchangee(self):
        ouvert = {"id": 12, "motif": "message_entrant"}
        plan = regles.planifier(etat(iso(30), messages_nouveaux=[info(1, 0)], rafales=raf(1, (1, 0)), reveil_ouvert=ouvert,
                                  reactifs={1: iso(1800)}))
        self.assertEqual([(r["motif"], r["message_ids"], r["fusionner_dans"]) for r in plan["reveils"]],
                         [("message_entrant", [1], 12)])

    def test_un_report_deja_vieux_de_4_min_part_comme_avant(self):
        # hors mode réactif : le report de T+100 a 4 min à T+340, il part même si la discussion bouge
        reportes = [dict(info(1, 90), reporte_le=iso(100))]
        plan = regles.planifier(etat(iso(340), messages_reportes=reportes, messages_nouveaux=[info(2, 335)],
                                     rafales=raf(1, (1, 90), (2, 335))))
        self.assertEqual(emis(plan), [("message_entrant", [1, 2])])


class TestChatsReactifs(unittest.TestCase):
    """Collecte : un chat réactif est relu comme un chat chaud (passe et boucle de conversation)."""

    def test_chats_reactifs(self):
        canaux = [
            {"ref_externe": "a", "type": "chat_1a1", "reactif_jusqu_a": "2026-10-16T10:05:00Z"},
            {"ref_externe": "b", "type": "chat_groupe", "reactif_jusqu_a": "2026-10-16T10:00:00Z"},      # échéance atteinte
            {"ref_externe": "c", "type": "conversation_mail", "reactif_jusqu_a": "2026-10-16T10:30:00Z"},  # pas un chat
            {"ref_externe": "d", "type": "notes", "reactif_jusqu_a": "2026-10-16T10:30:00Z"},
            {"ref_externe": "e", "type": "chat_1a1", "reactif_jusqu_a": None},
        ]
        self.assertEqual(collecte.chats_reactifs(canaux, "2026-10-16T10:00:00Z"), ["a"])

    def test_relecture_chauds_et_reactifs_sans_doublon(self):
        canaux = [{"ref_externe": "a", "type": "chat_1a1", "chaud_jusqu_a": "2026-10-16T10:05:00Z", "reactif_jusqu_a": None},
                  {"ref_externe": "b", "type": "chat_1a1", "chaud_jusqu_a": None, "reactif_jusqu_a": "2026-10-16T10:05:00Z"},
                  {"ref_externe": "c", "type": "chat_groupe", "chaud_jusqu_a": "2026-10-16T10:05:00Z",
                   "reactif_jusqu_a": "2026-10-16T10:05:00Z"}]
        now = "2026-10-16T10:00:00Z"
        refs = collecte.refs_boucle(collecte.chats_chauds(canaux, now) + collecte.chats_reactifs(canaux, now), ["48:notes"])
        self.assertEqual(refs, ["a", "c", "b", "48:notes"])

    def test_la_boucle_continue_pour_un_seul_chat_reactif(self):
        self.assertTrue(collecte.continuer_boucle(0, collecte.refs_boucle([], ["b"]), 15))
        self.assertFalse(collecte.continuer_boucle(0, collecte.refs_boucle([], []), 15))


class TestSchemaEtCli(unittest.TestCase):
    @unittest.skipIf(len(schema.MIGRATIONS) == 1, "squashed public schema")
    def test_migration_19(self):
        self.assertTrue(19 in schema.MIGRATIONS, "migration 19 absente")
        self.assertIn("ALTER TABLE canal ADD COLUMN reactif_jusqu_a TEXT;", schema.MIGRATIONS[19])

    def _parse(self, *argv):
        p = cli.construire_parseur(cli.charger_commandes())
        return p.parse_args(list(argv))

    def test_canal_reactif_activate(self):
        ns = self._parse("canal", "reactif", "12")
        self.assertEqual((ns._nom, ns.canal, ns.minutes, ns.retirer), ("canal reactif", "12", 30, False))
        ns = self._parse("canal", "reactif", "Calage express", "--minutes", "45")
        self.assertEqual((ns.canal, ns.minutes, ns.retirer), ("Calage express", 45, False))

    def test_canal_reactif_retirer(self):
        ns = self._parse("canal", "reactif", "48:notes", "--retirer")
        self.assertEqual((ns._nom, ns.canal, ns.retirer), ("canal reactif", "48:notes", True))

    def test_canal_reactifs_liste(self):
        ns = self._parse("canal", "reactifs")
        self.assertEqual(ns._nom, "canal reactifs")
        self.assertFalse(hasattr(ns, "canal"))

    def test_canal_reactif_sans_canal_refuse(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit) as cm:
            self._parse("canal", "reactif")
        self.assertEqual(cm.exception.code, 2)
