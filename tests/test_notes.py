"""Tests purs du lot N : chat de notes de Camille (48:notes) — réveils `titulaire`, auteur, parole, curseur, boucle."""
import unittest

from assistant import collecte, paroles, services_collecte, services_envoi
from assistant.connecteurs.m365 import analyse
from assistant.noyau import regles

NOW = "2026-10-16T10:00:00Z"


def etat(**kw):
    e = {"maintenant": NOW, "messages_nouveaux": [], "reveil_ouvert": None, "reveil_titulaire_ouvert": None,
         "point_du_jour": None,
         "en_attente_pour_point": {"non_urgents": 0, "relances_dues": 0, "mandats_proposes": 0, "comptes_rendus": 0},
         "sante": {"collecte_echecs_consecutifs": 0, "jeton_valide": True, "signe_refuse": False,
                   "derniere_alerte_sante": None},
         "hors_creneau": False}
    e.update(kw)
    return e


def msg(id, **kw):
    m = {"id": id, "canal_id": 1, "canal_type": "chat_groupe", "urgence": "aucune", "couvert_par_mandat_auto": False,
         "sujet_a_cadrer": False, "recu_le": NOW}
    m.update(kw)
    return m


def titulaire(id, canal=7):
    return msg(id, canal_id=canal, canal_type="notes", de_titulaire=True, notes_titulaire=True)


class TestReveilTitulaire(unittest.TestCase):
    def test_motif_titulaire_prioritaire(self):
        e = etat(messages_nouveaux=[msg(1, couvert_par_mandat_auto=True), msg(2, urgence="immediate"), titulaire(3)])
        r = regles.planifier_reveils(e)
        self.assertEqual([x["motif"] for x in r], ["titulaire", "canal_auto", "urgent"])
        self.assertEqual(r[0]["message_ids"], [3])

    def test_titulaire_ni_a_cadrer_ni_urgence(self):
        m = dict(titulaire(1), urgence="immediate", sujet_a_cadrer=True, couvert_par_mandat_auto=True)
        r = regles.planifier_reveils(etat(messages_nouveaux=[m]))
        self.assertEqual([(x["motif"], x["message_ids"]) for x in r], [("titulaire", [1])])

    def test_plusieurs_messages_un_reveil(self):
        r = regles.planifier_reveils(etat(messages_nouveaux=[titulaire(1), titulaire(2), titulaire(3)]))
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["message_ids"], [1, 2, 3])

    def test_hors_creneau_seul_titulaire_reveille(self):
        e = etat(hors_creneau=True, messages_nouveaux=[msg(1, urgence="immediate"), titulaire(2)],
                 sante={"collecte_echecs_consecutifs": 9, "jeton_valide": False, "signe_refuse": True,
                        "derniere_alerte_sante": None}, point_du_jour="8h",
                 en_attente_pour_point={"non_urgents": 3})
        r = regles.planifier_reveils(e)
        self.assertEqual([(x["motif"], x["message_ids"]) for x in r], [("titulaire", [2])])

    def test_hors_creneau_sans_titulaire_rien(self):
        self.assertEqual(regles.planifier_reveils(etat(hors_creneau=True, messages_nouveaux=[msg(1, urgence="immediate")])), [])

    def test_fusion_dans_reveil_titulaire_seulement(self):
        autre = {"id": 40, "motif": "point"}
        lo = {"id": 41, "motif": "titulaire"}
        r = regles.planifier_reveils(etat(messages_nouveaux=[titulaire(1), msg(2, urgence="immediate")],
                                          reveil_ouvert=autre, reveil_titulaire_ouvert=lo))
        self.assertEqual({x["motif"]: x["fusionner_dans"] for x in r}, {"titulaire": 41, "urgent": 40})

    def test_titulaire_sans_reveil_titulaire_ouvert_ne_fusionne_pas_ailleurs(self):
        r = regles.planifier_reveils(etat(messages_nouveaux=[titulaire(1)], reveil_ouvert={"id": 40, "motif": "urgent"}))
        self.assertIsNone(r[0]["fusionner_dans"])

    def test_priorite_et_delais(self):
        self.assertEqual(collecte.PRIORITE_MOTIFS[0], "titulaire")
        self.assertEqual(collecte.motif_principal(["urgent", "titulaire", "point"]), "titulaire")
        self.assertEqual(collecte.delai_resigne_min("titulaire"), 2)
        self.assertEqual(collecte.delai_resigne_min("urgent"), 10)

    def test_signe_titulaire_deux_minutes(self):
        d = collecte.delai_resigne_min("titulaire")
        self.assertFalse(collecte.doit_signer("2026-10-16T09:59:00Z", NOW, 0, d))
        self.assertTrue(collecte.doit_signer("2026-10-16T09:58:00Z", NOW, 0, d))
        self.assertFalse(collecte.doit_signer("2026-10-16T09:58:00Z", NOW, 0))       # défaut : 10 min
        self.assertFalse(collecte.doit_signer("2026-10-16T09:00:00Z", NOW, 3, d))    # 3 échecs : on arrête

    def test_ligne_de_signe_sans_contenu(self):
        self.assertEqual(regles.ligne_signe(12, "titulaire"), "réveil 12 : titulaire")


class TestAuteurNotes(unittest.TestCase):
    def test_marque_en_tete(self):
        a = regles.auteur_message_notes
        self.assertEqual(a("🤖 Assistant\n\nBonjour"), "assistant")
        self.assertEqual(a("  \n🤖 Assistant : ok"), "assistant")
        self.assertEqual(a(" 🤖Assistant"), "assistant")

    def test_message_de_titulaire(self):
        a = regles.auteur_message_notes
        self.assertEqual(a("Rappelle-moi la réunion de demain"), "titulaire")
        self.assertEqual(a("dis à 🤖 Assistant de faire X"), "titulaire")      # la marque doit être EN TÊTE
        self.assertEqual(a(""), "titulaire")
        self.assertEqual(a(None), "titulaire")

    def test_envoi_de_l_application_sans_marque(self):
        self.assertEqual(regles.auteur_message_notes("texte sans marque", True), "assistant")


class TestReferenceNotes(unittest.TestCase):
    def test_notes(self):
        a = regles.analyser_reference_parole
        self.assertEqual(a("notes 1792147841937"), ("notes", "1792147841937"))
        self.assertEqual(a("Notes #42"), ("notes", "42"))
        self.assertEqual(a("voir notes 1792147841937 merci"), ("notes", "1792147841937"))

    def test_fil_inchange(self):
        a = regles.analyser_reference_parole
        self.assertEqual(a("fil 10 msg 43"), (10, 43))
        self.assertEqual(a("10/43"), (10, 43))
        self.assertIsNone(a("notes"))
        self.assertIsNone(a("mes notes du 16/10"))
        self.assertIsNone(a("denotes 12"))

    def test_lire_reference(self):
        self.assertEqual(paroles.lire_reference("notes 1792147841937"), ("notes", "1792147841937"))


class TestVerifierParoleNotes(unittest.TestCase):
    def ligne(self, **kw):
        m = {"id": 5, "de_titulaire": 1, "corps_texte": "Oui, vas-y", "recu_le": NOW}
        m.update(kw)
        return m

    def test_verifiee(self):
        v = regles.verifier_parole_notes(self.ligne(), "notes", False)
        self.assertEqual(v["statut"], "verifiee")
        self.assertEqual(v["citation"], "Oui, vas-y")
        self.assertEqual(v["dite_le"], NOW)

    def test_citation_tronquee(self):
        self.assertEqual(len(regles.verifier_parole_notes(self.ligne(corps_texte="x" * 900), "notes", False)["citation"]), 300)

    def test_introuvable(self):
        self.assertEqual(regles.verifier_parole_notes(None, None, False)["statut"], "introuvable")

    def test_pas_un_chat_de_notes(self):
        for t in ("chat_groupe", "conversation_mail", None):
            self.assertEqual(regles.verifier_parole_notes(self.ligne(), t, False)["statut"], "auteur_faux")

    def test_pas_de_titulaire(self):
        self.assertEqual(regles.verifier_parole_notes(self.ligne(de_titulaire=0), "notes", False)["statut"], "auteur_faux")

    def test_marque_ou_envoi_application(self):
        self.assertEqual(regles.verifier_parole_notes(self.ligne(corps_texte="🤖 Assistant\nx"), "notes", False)["statut"],
                         "auteur_faux")
        self.assertEqual(regles.verifier_parole_notes(self.ligne(), "notes", True)["statut"], "auteur_faux")


class TestLiaisonParoleNotes(unittest.TestCase):
    def parole(self, **kw):
        p = {"canal_fil": 0, "canal_msg": 5, "source": "notes", "dite_le": "2026-10-16T10:05:00Z"}
        p.update(kw)
        return p

    def test_notes_posterieure_a_la_question(self):
        self.assertEqual(paroles.refus_liaison_decision(self.parole(), "10", 40, False, "2026-10-16T10:00:00Z"), [])

    def test_notes_anterieure_refusee(self):
        r = paroles.refus_liaison_decision(self.parole(dite_le="2026-10-16T09:59:00Z"), "10", 40, False,
                                           "2026-10-16T10:00:00Z")
        self.assertEqual([x["code"] for x in r], ["parole_anterieure"])

    def test_notes_pas_de_refus_hors_fil(self):
        self.assertEqual(paroles.refus_liaison_decision(self.parole(), "10", 40, False, None), [])

    def test_sans_question_bridge(self):
        self.assertEqual(paroles.refus_liaison_decision(self.parole(dite_le="2000-01-01T00:00:00Z"), "10", None, False,
                                                        NOW), [])

    def test_reutilisation_toujours_refusee(self):
        r = paroles.refus_liaison_decision(self.parole(), "10", None, True)
        self.assertEqual([x["code"] for x in r], ["parole_deja_utilisee"])

    def test_bridge_inchangee(self):
        p = {"canal_fil": 10, "canal_msg": 45, "source": "bridge"}
        self.assertEqual(paroles.refus_liaison_decision(p, "10", 40, False), [])
        self.assertEqual(paroles.refus_liaison_decision(dict(p, canal_msg=40), "10", 40, False)[0]["code"],
                         "parole_anterieure")
        self.assertEqual(paroles.refus_liaison_decision(dict(p, canal_fil=300), "10", 40, False)[0]["code"],
                         "parole_hors_fil")

    def test_surcharge_notes_sans_fil(self):
        self.assertEqual(paroles.refus_liaison_surcharge(self.parole(), "10", False), [])
        self.assertEqual(paroles.refus_liaison_surcharge({"canal_fil": 300, "canal_msg": 1}, "10", False)[0]["code"],
                         "parole_hors_fil")

    def test_libelle(self):
        self.assertEqual(paroles.libelle(self.parole(ref_externe="1792147841937")), "notes 1792147841937")
        self.assertEqual(paroles.libelle({"canal_fil": 10, "canal_msg": 43}), "fil 10 msg 43")
        self.assertIsNone(paroles.libelle(None))


class TestMarqueNotes(unittest.TestCase):
    def test_marque_imposee(self):
        self.assertEqual(services_envoi.marque_imposee("notes", "ninja"), "marquee")
        self.assertEqual(services_envoi.marque_imposee("chat_1a1", "ninja"), "ninja")
        self.assertEqual(services_envoi.marque_imposee("notes", "marquee"), "marquee")

    def test_ninja_interdit_dans_notes(self):
        _, refus, parole = services_envoi.surcharge_marque(None, None, {"marque": "ninja"}, "marquee", (), "notes")
        self.assertEqual([r["code"] for r in refus], ["marque_imposee"])
        self.assertIsNone(parole)

    def test_marquee_ou_defaut_libre(self):
        self.assertEqual(services_envoi.surcharge_marque(None, None, {"marque": "marquee"}, "ninja", (), "notes"),
                         ("marquee", [], None))
        self.assertEqual(services_envoi.surcharge_marque(None, None, {}, "marquee", (), "notes"), (None, [], None))


class TestCurseurNotes(unittest.TestCase):
    def test_dernier_message(self):
        brut = [{"id": "a", "createdDateTime": "2026-10-16T10:00:00.123Z"},
                {"id": "b", "createdDateTime": "2026-10-16T10:01:00.456Z"}]
        self.assertEqual(analyse.curseur_notes_apres(None, brut), ["2026-10-16T10:01:00.456Z", "b"])

    def test_rien_de_neuf(self):
        self.assertEqual(analyse.curseur_notes_apres(["d", "i"], []), ["d", "i"])
        self.assertIsNone(analyse.curseur_notes_apres(None, []))

    def test_erreur_d_ecriture_chat_deja_amorce(self):
        anciens = {"notes": {"48:notes": ["d1", "i1"]}, "chats": {}}
        nouveaux = {"notes": {"48:notes": ["d2", "i2"]}, "chats": {}}
        r = collecte.curseurs_apres_erreurs(anciens, nouveaux, {"48:notes"}, set(), set())
        self.assertEqual(r["notes"], {"48:notes": ["d1", "i1"]})

    def test_erreur_d_ecriture_pendant_l_amorcage_reste_initiale(self):
        r = collecte.curseurs_apres_erreurs({}, {"notes": {"48:notes": ["d2", "i2"]}, "chats": {}}, {"48:notes"}, set(), set())
        self.assertNotIn("notes", r)

    def test_canal_notes(self):
        c = analyse.canal_notes("48:notes")
        self.assertEqual((c["ref"], c["type"], c["membres"]), ("48:notes", "notes", []))


class TestBoucleNotes(unittest.TestCase):
    def test_refs_configurees(self):
        self.assertEqual(collecte.refs_notes_configurees("48:notes, 19:x:notes ,"), ["48:notes", "19:x:notes"])
        self.assertEqual(collecte.refs_notes_configurees(""), [])

    def test_refs_boucle(self):
        self.assertEqual(collecte.refs_boucle(["a", "48:notes"], ["48:notes"]), ["a", "48:notes"])
        self.assertEqual(collecte.refs_boucle([], ["48:notes"]), ["48:notes"])

    def test_notes_garde_la_boucle_ouverte_jusqu_a_285(self):
        refs = collecte.refs_boucle([], ["48:notes"])
        self.assertTrue(collecte.continuer_boucle(0, refs, 15))
        self.assertTrue(collecte.continuer_boucle(269, refs, 15))
        self.assertFalse(collecte.continuer_boucle(271, refs, 15))
        self.assertFalse(collecte.continuer_boucle(0, refs, 15, en_creneau=False))

    def test_apres_pour_lecture(self):
        self.assertEqual(collecte.apres_pour_lecture("2026-10-16T10:00:00Z", ["autre", "x"]), "2026-10-16T10:00:00Z")
        self.assertEqual(collecte.apres_pour_lecture(None, ["2026-10-16T09:00:00.5Z", "x"]), "2026-10-16T09:00:00.5Z")
        self.assertIsNone(collecte.apres_pour_lecture(None, None))

    def test_section_notes(self):
        self.assertEqual(collecte._section_message("notes"), "notes")
        self.assertEqual(collecte._section_message("chat_1a1"), "chats")


class _Conf:
    def __init__(self, hors="1", notes="48:notes"):
        self.d = {"notes_hors_creneau": hors, "chats_notes": notes}

    def getint(self, s, k):
        return int(self.d[k])

    def get(self, s, k):
        return self.d[k]


class TestHorsCreneau(unittest.TestCase):
    def test_voies(self):
        f = services_collecte.mode_hors_creneau
        self.assertEqual(f(_Conf(), True, False), "complete")
        self.assertEqual(f(_Conf(), False, True), "complete")
        self.assertEqual(f(_Conf(), False, False), "notes")
        self.assertEqual(f(_Conf(hors="0"), False, False), "rien")
        self.assertEqual(f(_Conf(notes=""), False, False), "rien")


if __name__ == "__main__":
    unittest.main()
