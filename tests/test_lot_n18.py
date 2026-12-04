"""Tests purs du lot N18 : le réveil attend le calme d'une discussion, « la discussion a bougé », `proposer` vise
la fin de la rafale. Ni base (même en mémoire), ni réseau, ni horloge réelle."""
import unittest
from datetime import datetime, timedelta, timezone

from assistant import services_envoi as se
from assistant.noyau import preflight as pf, recherche as rch, regles, schema, temps

T0 = datetime(2026, 10, 16, 16, 0, 0, tzinfo=timezone.utc)      # 18h00 Paris, un vendredi, dans le créneau


def iso(secondes=0, base=T0):
    return temps.vers_utc_iso(base + timedelta(seconds=secondes))


def etat(maintenant, **kw):
    e = {"maintenant": maintenant, "messages_nouveaux": [], "reveil_ouvert": None, "reveil_titulaire_ouvert": None,
         "point_du_jour": None, "hors_creneau": False, "calme_min": regles.CALME_MIN,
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


class TestDoitReporter(unittest.TestCase):
    def test_calme_atteint_libere(self):
        self.assertFalse(regles.doit_reporter(iso(0), None, iso(120)))
        self.assertFalse(regles.doit_reporter(iso(0), None, iso(600)))

    def test_pas_encore_calme_reporte_une_premiere_fois(self):
        self.assertTrue(regles.doit_reporter(iso(0), None, iso(119)))
        self.assertTrue(regles.doit_reporter(iso(100), None, iso(110)))

    def test_rafale_qui_continue_reste_reportee_jusqu_a_4_min(self):
        self.assertTrue(regles.doit_reporter(iso(230), iso(100), iso(239)))     # report vieux de 139 s, message vieux de 9 s

    def test_second_report_interdit_a_4_min(self):
        self.assertFalse(regles.doit_reporter(iso(339), iso(100), iso(340)))    # report vieux de 4 min pile, discussion qui bouge
        self.assertFalse(regles.doit_reporter(iso(399), iso(100), iso(400)))

    def test_passe_suivante_du_timer_libere_toujours(self):
        # report à T+100 ; la passe suivante (5 min après) a lieu à T+400 : même si un message vient d'arriver
        self.assertFalse(regles.doit_reporter(iso(399), iso(100), iso(400)))


class TestPlanifierCalme(unittest.TestCase):
    def test_trois_messages_en_90_s_passe_1_reporte(self):
        msgs = [info(1, 0), info(2, 45), info(3, 90)]
        plan = regles.planifier(etat(iso(100), messages_nouveaux=msgs, rafales=raf(1, (1, 0), (2, 45), (3, 90))))
        self.assertEqual(plan["reveils"], [])
        self.assertEqual(len(plan["reportes"]), 1)
        self.assertEqual(plan["reportes"][0]["message_ids"], [1, 2, 3])
        self.assertEqual(plan["reportes"][0]["reporte_le"], iso(100))

    def test_passe_2_emet_un_seul_reveil_qui_lie_les_trois(self):
        reportes = [dict(info(i, s), reporte_le=iso(100)) for i, s in ((1, 0), (2, 45), (3, 90))]
        plan = regles.planifier(etat(iso(400), messages_reportes=reportes, rafales=raf(1, (1, 0), (2, 45), (3, 90))))
        self.assertEqual(plan["reportes"], [])
        self.assertEqual([(r["motif"], r["message_ids"]) for r in plan["reveils"]], [("message_entrant", [1, 2, 3])])

    def test_quatrieme_message_a_la_passe_2_n_empeche_pas_l_emission(self):
        reportes = [dict(info(i, s), reporte_le=iso(100)) for i, s in ((1, 0), (2, 45), (3, 90))]
        e = etat(iso(400), messages_reportes=reportes, messages_nouveaux=[info(4, 395)],
                 rafales=raf(1, (1, 0), (2, 45), (3, 90), (4, 395)))
        plan = regles.planifier(e)
        self.assertEqual(plan["reportes"], [])
        self.assertEqual(plan["reveils"][0]["message_ids"], [1, 2, 3, 4])

    def test_boucle_15_s_calme_suffit(self):
        # report à T+100 ; 20 s plus tard rien de neuf, mais le calme n'est pas atteint : on attend ; à T+211 il l'est
        reportes = [dict(info(1, 90), reporte_le=iso(100))]
        e = lambda n: etat(iso(n), messages_reportes=reportes, rafales=raf(1, (1, 90)))
        self.assertEqual(regles.planifier(e(120))["reveils"], [])
        self.assertEqual(len(regles.planifier(e(120))["reportes"]), 1)
        self.assertEqual(regles.planifier(e(210))["reveils"][0]["message_ids"], [1])

    def test_un_nouveau_message_ne_prolonge_pas_le_report(self):
        # le groupe a été reporté à T+100 ; un message frais arrive à T+330 : au plus tard à T+340 il part quand même
        reportes = [dict(info(1, 90), reporte_le=iso(100))]
        e = etat(iso(340), messages_reportes=reportes, messages_nouveaux=[info(2, 335)],
                 rafales=raf(1, (1, 90), (2, 335)))
        self.assertEqual(regles.planifier(e)["reveils"][0]["message_ids"], [1, 2])

    def test_message_isole_et_calme_part_tout_de_suite(self):
        plan = regles.planifier(etat(iso(200), messages_nouveaux=[info(1, 0)], rafales=raf(1, (1, 0))))
        self.assertEqual(plan["reportes"], [])
        self.assertEqual(plan["reveils"][0]["message_ids"], [1])

    def test_notes_de_titulaire_jamais_reporte(self):
        m = info(9, 99, canal=7, canal_type="notes", de_titulaire=True, notes_titulaire=True, message_entrant=False)
        plan = regles.planifier(etat(iso(100), messages_nouveaux=[m]))
        self.assertEqual([(r["motif"], r["message_ids"]) for r in plan["reveils"]], [("titulaire", [9])])
        self.assertEqual(plan["reportes"], [])

    def test_notes_titulaire_part_alors_que_la_discussion_d_autrui_attend(self):
        notes = info(9, 99, canal=7, canal_type="notes", de_titulaire=True, notes_titulaire=True, message_entrant=False)
        plan = regles.planifier(etat(iso(100), messages_nouveaux=[notes, info(1, 95)], rafales=raf(1, (1, 95))))
        self.assertEqual([r["motif"] for r in plan["reveils"]], ["titulaire"])
        self.assertEqual(len(plan["reportes"]), 1)

    def test_regroupement_depuis_la_derniere_reponse(self):
        # 2 anciens messages d'autrui encore `nouveau` (non concernés par un réveil) + 1 neuf : le réveil lie les trois
        e = etat(iso(300), messages_nouveaux=[info(7, 0)], rafales=raf(1, (5, -4000), (6, -3000), (7, 0)))
        self.assertEqual(regles.planifier(e)["reveils"][0]["message_ids"], [5, 6, 7])

    def test_urgence_regroupee_et_reportee_de_la_meme_facon(self):
        msgs = [info(1, 0, message_entrant=False, urgence="immediate"), info(2, 30)]
        e = etat(iso(60), messages_nouveaux=msgs, rafales=raf(1, (1, 0), (2, 30)))
        self.assertEqual(regles.planifier(e)["reveils"], [])
        e2 = etat(iso(400), messages_reportes=[dict(m, reporte_le=iso(60)) for m in msgs], rafales=raf(1, (1, 0), (2, 30)))
        r = regles.planifier(e2)["reveils"]
        self.assertEqual([(x["motif"], x["message_ids"]) for x in r], [("urgent", [1, 2])])

    def test_motif_le_plus_prioritaire_du_groupe(self):
        msgs = [info(1, 0, couvert_par_mandat_auto=True), info(2, 1, urgence="immediate"), info(3, 2)]
        r = regles.planifier(etat(iso(400), messages_nouveaux=msgs, rafales=raf(1, (1, 0), (2, 1), (3, 2))))["reveils"]
        self.assertEqual([x["motif"] for x in r], ["canal_auto"])
        self.assertEqual(r[0]["message_ids"], [1, 2, 3])

    def test_deux_discussions_sont_independantes(self):
        e = etat(iso(130), messages_nouveaux=[info(1, 0, canal=1), info(2, 125, canal=2)],
                 rafales={**raf(1, (1, 0)), **raf(2, (2, 125))})
        plan = regles.planifier(e)
        self.assertEqual([r["message_ids"] for r in plan["reveils"]], [[1]])
        self.assertEqual([r["canal_id"] for r in plan["reportes"]], [2])

    def test_hors_creneau_inchange(self):
        e = etat(iso(10), hors_creneau=True, messages_nouveaux=[info(1, 0)], rafales=raf(1, (1, 0)))
        self.assertEqual(regles.planifier(e), {"reveils": [], "reportes": []})

    def test_sans_calme_min_comportement_historique(self):
        e = etat(iso(1), messages_nouveaux=[info(1, 0)])
        e.pop("calme_min")
        self.assertEqual(regles.planifier_reveils(e)[0]["message_ids"], [1])

    def test_planifier_reveils_garde_sa_forme(self):
        e = etat(iso(400), messages_nouveaux=[info(1, 0)], rafales=raf(1, (1, 0)))
        self.assertIsInstance(regles.planifier_reveils(e), list)

    def test_message_sans_motif_ne_reveille_pas_seul(self):
        e = etat(iso(400), messages_nouveaux=[info(1, 0, message_entrant=False)], rafales=raf(1, (1, 0)))
        self.assertEqual(regles.planifier(e), {"reveils": [], "reportes": []})


def msg(id, s, emetteur="autrui", statut="nouveau", auteur=5, de_titulaire=0):
    return {"id": id, "recu_le": iso(s), "emetteur": emetteur, "statut": statut, "auteur_personne_id": auteur,
            "de_titulaire": de_titulaire}


class TestRafale(unittest.TestCase):
    def test_depuis_la_derniere_reponse_de_titulaire(self):
        ms = [msg(1, 0), msg(2, 10, "titulaire", "clos", None, 1), msg(3, 20), msg(4, 30)]
        self.assertEqual(regles.rafale(ms), [3, 4])

    def test_la_reponse_de_l_agent_coupe_aussi(self):
        for e in ("assistant", "assistant_presume"):
            self.assertEqual(regles.rafale([msg(1, 0), msg(2, 5, e, "clos", None), msg(3, 9)]), [3], e)

    def test_statuts_actifs_seulement(self):
        ms = [msg(1, 0, statut="clos"), msg(2, 1, statut="a_lire"), msg(3, 2, statut="a_repondre"), msg(4, 3, statut="ignore"),
              msg(5, 4)]
        self.assertEqual(regles.rafale(ms), [2, 3, 5])
        self.assertEqual(regles.rafale(ms, statuts=None), [1, 2, 3, 4, 5])

    def test_ordre_quelconque_et_egalite_departagee_par_id(self):
        self.assertEqual(regles.rafale([msg(3, 5), msg(1, 0), msg(2, 5)]), [1, 2, 3])

    def test_emetteur_absent_de_titulaire(self):
        ms = [msg(1, 0), dict(msg(2, 5, emetteur=None), de_titulaire=1), msg(3, 9)]
        self.assertEqual(regles.rafale(ms), [3])

    def test_rafale_d_une_personne_dans_un_groupe(self):
        ms = [msg(1, 0, auteur=5), msg(2, 1, auteur=6), msg(3, 2, auteur=5)]
        self.assertEqual(regles.rafale(ms, auteur_personne_id=5), [1, 3])

    def test_discussion_sans_message(self):
        self.assertEqual(regles.rafale([]), [])


class TestCibleProposition(unittest.TestCase):
    def test_vise_le_dernier_de_la_rafale_de_la_meme_personne(self):
        ms = [msg(1, 0), msg(2, 1), msg(3, 2)]
        self.assertEqual(regles.cible_proposition(1, ms), (3, [1, 2]))
        self.assertEqual(regles.cible_proposition(2, ms), (3, [1, 2]))

    def test_deja_le_dernier(self):
        self.assertEqual(regles.cible_proposition(3, [msg(1, 0), msg(2, 1), msg(3, 2)]), (3, [1, 2]))
        self.assertEqual(regles.cible_proposition(1, [msg(1, 0)]), (1, []))

    def test_exact_desactive_le_rattachement(self):
        self.assertEqual(regles.cible_proposition(1, [msg(1, 0), msg(2, 1)], exact=True), (1, []))

    def test_message_anterieur_a_une_reponse_de_titulaire_reste_tel_quel(self):
        ms = [msg(1, 0), msg(2, 5, "titulaire", "clos", None, 1), msg(3, 9)]
        self.assertEqual(regles.cible_proposition(1, ms), (1, []))

    def test_autre_personne_dans_un_groupe_ne_compte_pas(self):
        ms = [msg(1, 0, auteur=5), msg(2, 1, auteur=6), msg(3, 2, auteur=5), msg(4, 3, auteur=6)]
        self.assertEqual(regles.cible_proposition(1, ms), (3, [1]))
        self.assertEqual(regles.cible_proposition(2, ms), (4, [2]))

    def test_auteur_inconnu_jamais_rattache(self):
        ms = [msg(1, 0, auteur=None), msg(2, 1, auteur=None)]
        self.assertEqual(regles.cible_proposition(1, ms), (1, []))

    def test_message_de_titulaire_jamais_rattache(self):
        ms = [msg(1, 0, "titulaire", "clos", None, 1), msg(2, 1)]
        self.assertEqual(regles.cible_proposition(1, ms), (1, []))

    def test_message_inconnu(self):
        self.assertEqual(regles.cible_proposition(99, [msg(1, 0)]), (99, []))

    def test_statut_propose_ne_sort_pas_de_la_rafale(self):
        ms = [msg(1, 0, statut="propose"), msg(2, 1)]
        self.assertEqual(regles.cible_proposition(1, ms), (2, [1]))


class TestQuestionRafale(unittest.TestCase):
    def test_citation_ids_dates_200_caracteres_et_masquage(self):
        prec = [{"id": 11, "recu_le": iso(0), "corps_texte": "x" * 500},
                {"id": 12, "recu_le": iso(30), "corps_texte": "mot de passe : Tr0ub4dor&3 merci"}]
        lignes = se.lignes_rafale(prec)
        texte = "\n".join(lignes)
        self.assertIn("#11", texte)
        self.assertIn("#12", texte)
        self.assertIn(temps.paris_iso(iso(0)), texte)
        self.assertNotIn("Tr0ub4dor", texte)
        self.assertIn(rch.MASQUE, texte)
        self.assertLessEqual(max(len(l) for l in lignes if l.startswith("  #11")), 2 + 4 + 28 + 9 + 200 + 3 + 5)
        self.assertNotIn("x" * 201, texte)

    def test_sans_precedent_rien_n_est_ajoute(self):
        self.assertEqual(se.lignes_rafale([]), [])
        self.assertEqual(se.lignes_rafale(None), [])


def graph(gid, s, de_titulaire=False, texte="bonjour"):
    return {"ref_message": gid, "recu_le": iso(s), "de_titulaire": de_titulaire, "auteur_nom": "Gaspard", "corps_texte": texte}


OUVERTURE = iso(0)


class TestMessagesAMontrer(unittest.TestCase):
    def test_autrui_recu_apres_l_ouverture(self):
        r = pf.messages_a_montrer([graph("a", 30), graph("b", -60)], {"a": iso(40), "b": iso(-50)}, OUVERTURE)
        self.assertEqual([m["ref_message"] for m in r], ["a"])

    def test_jamais_titulaire_ni_l_agent(self):
        self.assertEqual(pf.messages_a_montrer([graph("a", 30, de_titulaire=True)], {}, OUVERTURE), [])

    def test_absent_de_la_base(self):
        r = pf.messages_a_montrer([graph("a", -20)], {}, OUVERTURE)
        self.assertEqual([m["ref_message"] for m in r], ["a"])

    def test_recu_avant_mais_collecte_apres_l_ouverture(self):
        r = pf.messages_a_montrer([graph("a", -20)], {"a": iso(15)}, OUVERTURE)
        self.assertEqual([m["ref_message"] for m in r], ["a"])

    def test_deja_en_base_avant_l_ouverture_n_est_pas_nouveau(self):
        self.assertEqual(pf.messages_a_montrer([graph("a", -20)], {"a": iso(-15)}, OUVERTURE), [])

    def test_deja_montre_exclu(self):
        self.assertEqual(pf.messages_a_montrer([graph("a", 30)], {"a": iso(31)}, OUVERTURE, vus=["a"]), [])

    def test_instant_exact_n_est_pas_apres(self):
        self.assertEqual(pf.messages_a_montrer([graph("a", 0)], {"a": iso(-1)}, OUVERTURE), [])

    def test_ordre_chronologique(self):
        r = pf.messages_a_montrer([graph("b", 50), graph("a", 20)], {}, OUVERTURE)
        self.assertEqual([m["ref_message"] for m in r], ["a", "b"])

    def test_depuis_pour_relecture_recule_de_10_min(self):
        self.assertEqual(pf.depuis_pour_relecture(OUVERTURE), iso(-600))


class TestDecisionBouge(unittest.TestCase):
    N = [graph("a", 30)]

    def test_rien_de_nouveau_rien_a_reconfirmer(self):
        self.assertEqual(pf.decision_bouge(False, []), "ok")

    def test_nouveaux_messages_a_montrer(self):
        self.assertEqual(pf.decision_bouge(False, self.N), "montrer")
        self.assertEqual(pf.decision_bouge(True, self.N), "montrer")

    def test_montres_mais_pas_reconfirme(self):
        self.assertEqual(pf.decision_bouge(True, []), "reconfirmer")

    def test_simulation_n_exige_rien(self):
        self.assertEqual(pf.decision_bouge(True, self.N, simule=True), "ok")
        self.assertEqual(pf.decision_bouge(False, self.N, simule=True), "ok")


class TestPresentation(unittest.TestCase):
    def test_texte_entier_secrets_masques(self):
        m = graph("a", 30, texte="Voici : mot de passe : Tr0ub4dor&3 merci " + "y" * 3000)
        r = pf.presenter_nouveaux([m], temps.paris_iso)[0]
        self.assertNotIn("Tr0ub4dor", r["texte"])
        self.assertTrue(r["texte"].endswith("y" * 3000))      # entier : rien coupé sous la borne
        self.assertFalse(r["tronque"])

    def test_borne_de_securite_signalee(self):
        r = pf.presenter_nouveaux([graph("a", 30, texte="z" * 9000)], temps.paris_iso)[0]
        self.assertTrue(r["tronque"])
        self.assertIn("tronqué", r["texte"])
        self.assertLess(len(r["texte"]), 6200)

    def test_raison_contient_les_textes_et_la_consigne(self):
        montres = pf.presenter_nouveaux([graph("a", 30, texte="premier"), graph("b", 40, texte="second")], temps.paris_iso)
        t = pf.raison_bouge(montres)
        self.assertIn("premier", t)
        self.assertIn("second", t)
        self.assertIn("2 new message(s)", t)
        self.assertIn("Review them", t)

    def test_raison_a_reconfirmer_seule(self):
        self.assertIn("reconfirmed", pf.raison_bouge(None, True))


@unittest.skipIf(len(schema.MIGRATIONS) == 1, "squashed public schema")
class TestMigration14(unittest.TestCase):
    def test_additive_et_continue(self):
        self.assertEqual(sorted(schema.MIGRATIONS), list(range(1, max(schema.MIGRATIONS) + 1)))
        sql = schema.MIGRATIONS[14]
        self.assertNotIn("DROP", sql)
        for col in ("reveil_reporte_le", "reveil_reporte_info", "messages_vus", "relu_le", "a_reconfirmer"):
            self.assertIn(col, sql)
        self.assertNotIn("INSERT", sql)
        self.assertNotIn("UPDATE", sql)


if __name__ == "__main__":
    unittest.main()
