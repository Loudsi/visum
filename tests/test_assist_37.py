"""dans un canal couvert par un mandat automatique PAR SUJET, un message au sujet non qualifié (hérité ou
absent) tombe sur la règle « tout sujet -> jamais ». Le réveil `canal_auto` doit partir quand même si qualifier le sujet
rendrait le message automatique ; la règle « seul l'explicite engage la matrice » ne change pas."""
import unittest

from assistant.noyau import regles
from tests.test_regles import regle, ctx

# le cas du message 4954 : canal 10, sujets 23 et 77 en auto sous mandat 4, tout autre sujet -> jamais
MATRICE = [regle(1, defaut=1),
           regle(5, "auto", "marquee", canal_id=10, sujet_id=77, mandat_id=4, mandat_etat="actif"),
           regle(6, "auto", "marquee", canal_id=10, sujet_id=23, mandat_id=4, mandat_etat="actif"),
           regle(8, "jamais", canal_id=10, mandat_id=4, mandat_etat="actif")]


class TestAutoSiQualifie(unittest.TestCase):
    def test_sans_sujet_jamais_mais_auto_si_qualifie(self):
        c = ctx(sujet_id=None)
        self.assertEqual(regles.resoudre_mode(MATRICE, c)["envoi"], "jamais")    # inchangé
        r = regles.auto_si_qualifie(MATRICE, c)
        self.assertEqual([x["sujet_id"] for x in r], [23, 77])
        self.assertEqual({(x["envoi"], x["marque"], x["mandat_id"]) for x in r}, {("auto", "marquee", 4)})

    def test_sujet_herite_vient_en_premier(self):
        r = regles.auto_si_qualifie(MATRICE, ctx(sujet_id=None), sujet_pressenti=77)
        self.assertEqual([x["sujet_id"] for x in r], [77, 23])

    def test_sujet_explicite_ou_deja_auto_rien_a_qualifier(self):
        self.assertEqual(regles.auto_si_qualifie(MATRICE, ctx(sujet_id=23)), [])
        auto = [regle(2, "auto", canal_id=10, mandat_id=1, mandat_etat="actif")]
        self.assertEqual(regles.auto_si_qualifie(auto, ctx(sujet_id=None)), [])

    def test_mandat_suspendu_ou_autre_canal(self):
        suspendu = [dict(r, mandat_etat="suspendu") if r["mandat_id"] else r for r in MATRICE]
        self.assertEqual(regles.auto_si_qualifie(suspendu, ctx(sujet_id=None)), [])
        self.assertEqual(regles.auto_si_qualifie(MATRICE, ctx(sujet_id=None, canal_id=11)), [])

    def test_plus_prudent_des_interlocuteurs(self):
        m = MATRICE + [regle(9, "jamais", personne_id=2, mandat_id=5, mandat_etat="actif", sujet_id=23)]
        r = regles.auto_si_qualifie(m, ctx(personnes=((1, ()), (2, ())), sujet_id=None))
        self.assertEqual([x["sujet_id"] for x in r], [77])

    def test_motif_canal_auto(self):
        self.assertEqual(regles.motif_message({"couvert_par_mandat_auto": True, "urgence": "immediate"}), "canal_auto")

    def test_detail_du_reveil(self):
        m = {"id": 4954, "canal_id": 10, "recu_le": "2026-10-29T11:21:14Z", "couvert_par_mandat_auto": True,
             "sujets_a_qualifier": [23, 77], "urgence": "immediate"}
        for calme in (None, 2):
            plan = regles.planifier({"maintenant": "2026-10-29T11:30:00Z", "messages_nouveaux": [m], "calme_min": calme})
            r = [x for x in plan["reveils"] if x["motif"] == "canal_auto"]
            self.assertEqual(len(r), 1, calme)
            self.assertIn("sujet à qualifier avant tout envoi (auto si qualifié : #23, #77)", r[0]["detail"])
            self.assertFalse([x for x in plan["reveils"] if x["motif"] == "urgent"])


if __name__ == "__main__":
    unittest.main()
