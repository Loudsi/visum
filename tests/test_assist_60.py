"""Tests purs d' : répondre dans un chat de groupe Teams existant (empreinte des membres liée au pre-flight).

Un chat de groupe SANS garde `membres_exacts` n'a aucun membre « attendu » déclarable : ses membres sont relus à Graph
au pre-flight (`ouvrir` les montre, `confirmer` stocke leur empreinte sha256 dans `contexte`, liste triée casse repliée) ;
à l'envoi ou à la réaction, attendus = membres confirmés + titulaire, et un membre apparu depuis la confirmation =
refus `membre_inattendu` (libellé de règle propre, pas celui de la garde). Un pre-flight sans empreinte = refus explicite
« membres non confirmés : rouvrir le pre-flight ». Le canal À garde (Canal automatique) garde son chemin strict,
INCHANGÉ. Sans base ni réseau.
"""
import unittest

from assistant import services_envoi as se
from assistant.noyau import preflight as pfl, regles, temps

MAINTENANT = "2026-11-20T12:00:00Z"
REGLE_PRE_FLIGHT = "pre-flight : membres confirmés"
REGLE_GARDE = "canal_garde membres_exacts"


# --------------------------------------------------------------------- empreinte (pur)

class TestEmpreinteMembres(unittest.TestCase):
    def test_tri_et_casse(self):
        self.assertEqual(pfl.empreinte_membres(["B@x.fr", "a@x.fr"]), pfl.empreinte_membres(["a@x.fr", "B@X.FR"]))

    def test_espaces_et_doublons(self):
        self.assertEqual(pfl.empreinte_membres([" a@x.fr ", "A@X.FR"]), pfl.empreinte_membres(["a@x.fr"]))

    def test_format_sha256(self):
        import re
        self.assertTrue(re.fullmatch(r"[0-9a-f]{64}", pfl.empreinte_membres(["a@x.fr"]) or ""))

    def test_membre_sans_adresse_compte_et_differe(self):
        sans = pfl.empreinte_membres(["Ulrich (sans adresse)"])
        self.assertIsNotNone(sans)
        self.assertNotEqual(sans, pfl.empreinte_membres(["stephane@x.fr"]))

    def test_vide_ou_rien_aucune_empreinte(self):
        self.assertIsNone(pfl.empreinte_membres(None))
        self.assertIsNone(pfl.empreinte_membres([]))
        self.assertIsNone(pfl.empreinte_membres(["  ", None]))

    def test_membres_confirmes_lus_du_contexte(self):
        membres, emp = pfl.membres_confirmes({"contexte": {"membres_chat": ["B@x.fr", "a@x.fr"],
                                                           "empreinte_membres": pfl.empreinte_membres(["a@x.fr", "b@x.fr"])}})
        self.assertEqual(membres, ["a@x.fr", "b@x.fr"])       # normalisés (tri, casse)
        self.assertEqual(emp, pfl.empreinte_membres(["a@x.fr", "b@x.fr"]))

    def test_membres_confirmes_absents(self):
        for pf in (None, {}, {"contexte": {}}, {"contexte": {"membres_chat": None}},
                   {"contexte": {"membres_chat": []}}):     # pre-flight d' ou membres non relus
            self.assertEqual(pfl.membres_confirmes(pf), (None, None))


# --------------------------------------------------------------------- _refus_membres (pur)

def mode(envoi="proposition"):
    return {"envoi": envoi, "marque": "ninja", "texte_marque": None, "regle_mode_id": None, "mandat_id": None,
            "explication": []}


def demande_envoi(**kw):
    """Demande d'`envoyer` minimale et valide (proposition décidée, parole vérifiée)."""
    d = {"mode": mode(), "auto_suspendu": False, "type_cible": "chat", "proposition": {"etat": "decidee", "parole_id": 1},
         "parole": {"statut_verif": "verifiee"}, "mandat": None, "message_cible_mail_titulaire": False,
         "membres_vus": None, "membres_attendus": None, "termes_interdits": [], "texte": "Bonjour",
         "pieces_non_lues": 0, "maintenant": MAINTENANT}
    d.update(kw)
    return d


def demande_reaction(**kw):
    d = {"mode": mode(), "auto_suspendu": False, "parole": {"statut_verif": "verifiee"}, "mandat": None,
         "type_cible": "chat", "chat_individuel": False, "membres_vus": None, "membres_attendus": None,
         "maintenant": MAINTENANT}
    d.update(kw)
    return d


def refus_envoi(**kw):
    return regles.controler_envoi(demande_envoi(**kw))


GROUPE = dict(type_cible="canal_groupe", membres_pre_flight=True)


class TestRefusMembresGroupeSansGarde(unittest.TestCase):
    CONFIRMES = ["a@x.fr", "b@x.fr", "titulaire@x.fr"]            # membres confirmés au pre-flight, titulaire compris

    def test_composition_confirmee_passe(self):
        self.assertEqual([r["code"] for r in refus_envoi(**GROUPE, membres_attendus=self.CONFIRMES,
                                                         membres_vus=["a@x.fr", "B@X.fr", "titulaire@x.fr"])], [])

    def test_membre_apparu_depuis_confirmation_refuse(self):
        r = refus_envoi(**GROUPE, membres_attendus=self.CONFIRMES,
                        membres_vus=["a@x.fr", "b@x.fr", "titulaire@x.fr", "intrus@x.fr"])
        self.assertEqual([x["code"] for x in r], ["membre_inattendu"])
        self.assertEqual(r[0]["regle"], REGLE_PRE_FLIGHT)
        self.assertIn("intrus@x.fr", r[0]["raison"])

    def test_membre_parti_nest_pas_un_refus_de_membres(self):
        # même sémantique que la garde : un attendu absent n'est pas un refus (l'empreinte, elle, est comparée à la
        # consommation — voir TestVerifierConsommationEmpreinte)
        self.assertEqual([r["code"] for r in refus_envoi(**GROUPE, membres_attendus=self.CONFIRMES,
                                                         membres_vus=["a@x.fr", "titulaire@x.fr"])], [])

    def test_sans_empreinte_refus_explicite(self):
        r = refus_envoi(**GROUPE, membres_attendus=None, membres_vus=["a@x.fr", "b@x.fr", "titulaire@x.fr"])
        self.assertEqual([x["code"] for x in r], ["membres_non_confirmes"])
        self.assertEqual(r[0]["regle"], REGLE_PRE_FLIGHT)
        self.assertIn("reopen pre-flight", r[0]["raison"])

    def test_sans_empreinte_meme_non_relus_refus_explicite(self):
        self.assertEqual([r["code"] for r in refus_envoi(**GROUPE, membres_attendus=None, membres_vus=None)],
                         ["membres_non_confirmes"])

    def test_non_relus_refus_par_precaution(self):
        r = refus_envoi(**GROUPE, membres_attendus=self.CONFIRMES, membres_vus=None)
        self.assertEqual([x["code"] for x in r], ["membre_inattendu"])
        self.assertEqual(r[0]["regle"], REGLE_PRE_FLIGHT)


class TestCanalAvecGardeInchange(unittest.TestCase):
    """Le chemin strict du Canal automatique (canal 1, garde `membres_exacts`) ne bouge pas : sans la clé
    `membres_pre_flight`, mêmes refus, mêmes libellés qu'."""

    def test_type_cible_inchange(self):
        self.assertEqual(se.type_cible("chat_groupe", True), "canal_groupe")
        self.assertEqual(se.type_cible("chat_groupe", False), "canal_groupe")
        self.assertEqual(se.type_cible("chat_1a1", False), "chat")
        self.assertEqual(se.type_cible("chat_1a1", True), "canal_groupe")

    def test_libelle_de_regle_garde(self):
        r = refus_envoi(type_cible="canal_groupe", membres_attendus=["a@x.fr"],
                        membres_vus=["a@x.fr", "intrus@x.fr"])
        self.assertEqual([x["code"] for x in r], ["membre_inattendu"])
        self.assertEqual(r[0]["regle"], REGLE_GARDE)

    def test_attendu_absent_pas_un_refus(self):
        self.assertEqual([r["code"] for r in refus_envoi(type_cible="canal_groupe", membres_attendus=["a@x.fr", "b@x.fr"],
                                                         membres_vus=["a@x.fr"])], [])

    def test_non_relus_refus_par_precaution(self):
        r = refus_envoi(type_cible="canal_groupe", membres_attendus=["a@x.fr"], membres_vus=None)
        self.assertEqual([x["code"] for x in r], ["membre_inattendu"])
        self.assertEqual(r[0]["regle"], REGLE_GARDE)

    def test_attendus_absents_traites_comme_vides(self):
        # une demande sans `membres_pre_flight` et sans attendus (None) reste l'ancien comportement : tout membre lu
        # est inattendu, jamais le refus « membres non confirmés »
        r = refus_envoi(type_cible="canal_groupe", membres_attendus=None, membres_vus=["a@x.fr"])
        self.assertEqual([x["code"] for x in r], ["membre_inattendu"])
        self.assertEqual(r[0]["regle"], REGLE_GARDE)


# --------------------------------------------------------------------- consommation du pre-flight (pur)

class TestVerifierConsommationEmpreinte(unittest.TestCase):
    def preflight(self, empreinte):
        return {"id": 12, "etat": "confirme", "expire_le": "2999-01-01T00:00:00Z", "action": "message",
                "canal_id": 24, "message_id": None, "evenement_id": None, "envoi_id": None, "engagement": "non",
                "texte_sha256": pfl.hash_texte("Bonjour"), "destinataires": [],
                "contexte": ({"empreinte_membres": empreinte} if empreinte is not None else {})}

    def demande(self, empreinte):
        return {"action": "message", "canal_id": 24, "texte_sha256": pfl.hash_texte("Bonjour"),
                "destinataires_ids": [], "ignorer_ids": [], "message_id": None, "mandat_engagement": False,
                "empreinte_membres": empreinte, "maintenant": MAINTENANT}

    def test_empreinte_egale_aucun_refus(self):
        emp = pfl.empreinte_membres(["a@x.fr", "titulaire@x.fr"])
        self.assertEqual(pfl.verifier_consommation(self.preflight(emp), self.demande(emp), MAINTENANT), [])

    def test_empreinte_differente_refusee(self):
        emp_conf = pfl.empreinte_membres(["a@x.fr", "titulaire@x.fr"])
        emp_vus = pfl.empreinte_membres(["a@x.fr", "titulaire@x.fr", "intrus@x.fr"])
        r = pfl.verifier_consommation(self.preflight(emp_conf), self.demande(emp_vus), MAINTENANT)
        self.assertEqual([x["code"] for x in r], ["preflight_membres_differents"])
        self.assertIn("membership", r[0]["raison"])
        self.assertEqual(r[0]["regle"], REGLE_PRE_FLIGHT)

    def test_pre_flight_sans_empreinte_ancien_comportement(self):
        # ouvert: aucune comparaison de membres à la consommation (le refus « membres non
        # confirmés », lui, vient de _refus_membres, qui sait que le canal est un groupe sans garde)
        emp_vus = pfl.empreinte_membres(["a@x.fr", "titulaire@x.fr"])
        self.assertEqual(pfl.verifier_consommation(self.preflight(None), self.demande(emp_vus), MAINTENANT), [])

    def test_demande_sans_empreinte_pas_de_comparaison(self):
        # membres non relus à l'envoi : aucune comparaison ici (le refus « non relus » vient de _refus_membres)
        emp_conf = pfl.empreinte_membres(["a@x.fr", "titulaire@x.fr"])
        self.assertEqual(pfl.verifier_consommation(self.preflight(emp_conf), self.demande(None), MAINTENANT), [])


# --------------------------------------------------------------------- réaction : mêmes refus (pur)

class TestReactionMemesRefus(unittest.TestCase):
    def reaction(self, **kw):
        return regles.controler_reaction(demande_reaction(**kw))

    def test_composition_confirmee_passe(self):
        self.assertEqual([r["code"] for r in self.reaction(
            type_cible="canal_groupe", membres_pre_flight=True, membres_attendus=["a@x.fr", "titulaire@x.fr"],
            membres_vus=["a@x.fr", "titulaire@x.fr"])], [])

    def test_membre_apparu_refuse(self):
        r = self.reaction(type_cible="canal_groupe", membres_pre_flight=True,
                          membres_attendus=["a@x.fr", "titulaire@x.fr"],
                          membres_vus=["a@x.fr", "titulaire@x.fr", "intrus@x.fr"])
        self.assertEqual([x["code"] for x in r], ["membre_inattendu"])
        self.assertEqual(r[0]["regle"], REGLE_PRE_FLIGHT)

    def test_sans_empreinte_refuse(self):
        r = self.reaction(type_cible="canal_groupe", membres_pre_flight=True, membres_attendus=None,
                          membres_vus=["a@x.fr", "titulaire@x.fr"])
        self.assertEqual([x["code"] for x in r], ["membres_non_confirmes"])
        self.assertEqual(r[0]["regle"], REGLE_PRE_FLIGHT)

    def test_canal_avec_garde_inchange(self):
        r = self.reaction(type_cible="canal_groupe", membres_attendus=["a@x.fr"],
                          membres_vus=["a@x.fr", "intrus@x.fr"])
        self.assertEqual([x["code"] for x in r], ["membre_inattendu"])
        self.assertEqual(r[0]["regle"], REGLE_GARDE)


# --------------------------------------------------------------------- membres_du_chat (sans base ni réseau)

class _Conn:
    """Connecteur factice : /me et les membres d'un chat, rien d'autre."""

    def __init__(self, membres):
        self._membres = membres

    def moi(self):
        return {"mail": "titulaire@x.fr"}

    def membres_chat(self, ref):
        return self._membres


class _Ctx:
    def __init__(self):
        self.avertissements = []

    def avertir(self, texte):
        self.avertissements.append(texte)


CANAL_GROUPE = {"id": 24, "type": "chat_groupe", "ref_externe": "19:point@unq.gbl.spaces", "titre": "Point Titulaire"}
CANAL_1A1 = {"id": 7, "type": "chat_1a1", "ref_externe": "19:deux@unq.gbl.spaces"}
MEMBRES = [{"nom": "Titulaire", "mail": "titulaire@x.fr"}, {"nom": "Ulrich", "mail": "ulrich.tessard@x.fr"}]


class TestMembresDuChat(unittest.TestCase):
    def test_groupe_sans_garde_attendus_du_pre_flight(self):
        pf = {"contexte": {"membres_chat": ["ulrich.tessard@x.fr", "titulaire@x.fr"],
                           "empreinte_membres": pfl.empreinte_membres(["ulrich.tessard@x.fr", "titulaire@x.fr"])}}
        vus, attendus = se.membres_du_chat(_Conn(MEMBRES), _Ctx(), CANAL_GROUPE, "canal_groupe", [], preflight=pf)
        self.assertEqual(vus, ["titulaire@x.fr", "ulrich.tessard@x.fr"])
        self.assertEqual(sorted(attendus), ["titulaire@x.fr", "ulrich.tessard@x.fr"])   # confirmés + titulaire

    def test_groupe_sans_garde_sans_pre_flight_attendus_indeclarables(self):
        vus, attendus = se.membres_du_chat(_Conn(MEMBRES), _Ctx(), CANAL_GROUPE, "canal_groupe", [], preflight=None)
        self.assertEqual(vus, ["titulaire@x.fr", "ulrich.tessard@x.fr"])
        self.assertIsNone(attendus)

    def test_groupe_avec_garde_chemin_strict_inchange(self):
        # le pre-flight est ignoré : seuls les membres de la garde (+ le titulaire) sont attendus
        pf = {"contexte": {"membres_chat": ["qui@veut@x.fr"]}}
        vus, attendus = se.membres_du_chat(_Conn(MEMBRES), _Ctx(), CANAL_GROUPE, "canal_groupe",
                                           ["eloi.vantaux@x.fr"], preflight=pf)
        self.assertEqual(sorted(attendus), ["eloi.vantaux@x.fr", "titulaire@x.fr"])

    def test_chat_individuel_inchange(self):
        vus, attendus = se.membres_du_chat(_Conn(MEMBRES), _Ctx(), CANAL_1A1, "chat", [], preflight=None)
        self.assertEqual(vus, ["titulaire@x.fr", "ulrich.tessard@x.fr"])
        self.assertEqual(attendus, ["titulaire@x.fr"])


# --------------------------------------------------------------------- la question au titulaire montre les membres (pur)

class TestQuestionMontreLesMembres(unittest.TestCase):
    MESSAGE = {"id": 551, "recu_le": "2026-11-20T10:16:00Z", "auteur_nom": "Ulrich Tessard",
               "corps_texte": "On se voit ce matin ?"}

    def question(self, membres=None):
        mode_ = mode()
        return se.composer_question(476, self.MESSAGE, "Point Titulaire", "Ulrich Tessard", "Oui, à 11h.", mode_,
                                    "oui", "réponse simple", membres_groupe=membres)

    def test_sans_membres_rien_de_nouveau(self):
        self.assertNotIn("Membres", self.question())

    def test_avec_membres_la_question_les_liste(self):
        q = self.question(membres=["titulaire@x.fr", "ulrich.tessard@x.fr"])
        self.assertIn("Membres", q)
        self.assertIn("ulrich.tessard@x.fr", q)


if __name__ == "__main__":
    unittest.main()
