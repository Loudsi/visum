"""Tests purs d' : démarrer un chat Teams à deux (premier message, pas de discussion existante) ;: contrôle
des membres relus d'une nouvelle discussion à plusieurs.

Règles pures (`noyau/chat.py`), corps Graph (`analyse.corps_creation_chat_1a1`) et enchaînement du connecteur
(`connecteur.envoyer_nouveau_chat`, Graph remplacé) : création -> membres relus -> message. Sans base ni réseau.
"""
import unittest
from unittest import mock

from assistant import services_envoi as se
from assistant import services_preflight as sp
from assistant.connecteurs import base
from assistant.connecteurs.m365 import analyse, connecteur, graph
from assistant.noyau import chat

MOI = {"mail": "titulaire@exemple.fr", "adresses": ["titulaire@exemple.fr"], "compte_id": "aad-moi", "nom": "Titulaire"}
CIBLE = {"utilisateur": "aad-sacha", "par": "compte_id", "compte_id": "aad-sacha", "mail": "sacha.kervadec@exemple.fr"}


def autorisation(ref, action="message"):
    return sp.autorisation_envoi({"id": 1, "action": action, "etat": "confirme", "expire_le": "2999-01-01T00:00:00Z"},
                                 ref, "2026-11-02T10:00:00Z")


class TestReferencePseudo(unittest.TestCase):
    def test_aller_retour(self):
        ref = chat.ref_pseudo(105)
        self.assertEqual(ref, "chat-nouveau:105")
        self.assertTrue(chat.est_ref_pseudo(ref))
        self.assertEqual(chat.personne_de_ref(ref), 105)

    def test_vrais_chats_ne_sont_pas_pseudo(self):
        for ref in ("19:abc@unq.gbl.spaces", "48:notes", "mail-nouveau", "", None, "chat-nouveau:", "chat-nouveau:x"):
            self.assertFalse(chat.est_ref_pseudo(ref), ref)
            self.assertIsNone(chat.personne_de_ref(ref), ref)


class TestChoisirChatExistant(unittest.TestCase):
    """Un chat 1-à-1 connu dont le SEUL membre autre que le titulaire est la personne : réutilisé, jamais doublé."""
    def canal(self, cid, membres, type_="chat_1a1", ref=None, dernier=None):
        return {"id": cid, "type": type_, "ref_externe": ref or "19:%d@unq.gbl.spaces" % cid, "membres": membres,
                "dernier": dernier}

    def test_aucun(self):
        self.assertIsNone(chat.choisir_chat_existant([], 105, {1})["canal_id"])

    def test_un_seul(self):
        r = chat.choisir_chat_existant([self.canal(7, [1, 105]), self.canal(8, [1, 92])], 105, {1})
        self.assertEqual(r["canal_id"], 7)
        self.assertEqual(r["ecartes"], [])

    def test_membre_seul_sans_le_titulaire_suffit(self):
        # la collecte ne voit parfois que l'autre membre : un 1-à-1 où il est seul (hors titulaire) compte
        self.assertEqual(chat.choisir_chat_existant([self.canal(7, [105])], 105, {1})["canal_id"], 7)

    def test_groupe_et_tiers_exclus(self):
        r = chat.choisir_chat_existant([self.canal(7, [1, 105, 92], type_="chat_groupe"),
                                        self.canal(8, [1, 105, 92])], 105, {1})
        self.assertIsNone(r["canal_id"])

    def test_pseudo_exclu(self):
        r = chat.choisir_chat_existant([self.canal(9, [], ref=chat.ref_pseudo(105))], 105, {1})
        self.assertIsNone(r["canal_id"])

    def test_plusieurs_le_plus_recent(self):
        r = chat.choisir_chat_existant([self.canal(7, [1, 105], dernier="2026-10-01T10:00:00Z"),
                                        self.canal(8, [1, 105], dernier="2026-10-20T10:00:00Z"),
                                        self.canal(9, [105], dernier=None)], 105, {1})
        self.assertEqual(r["canal_id"], 8)
        self.assertEqual(sorted(r["ecartes"]), [7, 9])


class TestCibleGraph(unittest.TestCase):
    def test_aad_d_abord(self):
        c = chat.cible_connecteur([{"type": "mail", "valeur": "S.Kervadec@Exemple.fr"}, {"type": "compte_id", "valeur": "aad-sacha"}])
        self.assertEqual(c["utilisateur"], "aad-sacha")
        self.assertEqual(c["par"], "compte_id")
        self.assertEqual(c["mail"], "s.kervadec@exemple.fr")
        self.assertEqual(c["compte_id"], "aad-sacha")
        self.assertIsNone(c["avertissement"])

    def test_repli_mail_avertit(self):
        c = chat.cible_connecteur([{"type": "mail", "valeur": "s.kervadec@exemple.fr"}])
        self.assertEqual((c["utilisateur"], c["par"]), ("s.kervadec@exemple.fr", "mail"))
        self.assertIn("supposée", c["avertissement"])

    def test_plusieurs_aad_refus(self):
        c = chat.cible_connecteur([{"type": "compte_id", "valeur": "a"}, {"type": "compte_id", "valeur": "b"}])
        self.assertIsNone(c["utilisateur"])
        self.assertIn("plusieurs", c["refus"])

    def test_plusieurs_mails_sans_aad_refus(self):
        c = chat.cible_connecteur([{"type": "mail", "valeur": "a@x.fr"}, {"type": "mail", "valeur": "b@x.fr"}])
        self.assertIsNone(c["utilisateur"])

    def test_rien(self):
        c = chat.cible_connecteur([{"type": "bridge", "valeur": "x"}])
        self.assertIsNone(c["utilisateur"])
        self.assertIn("aucune identité", c["refus"])


class TestEcartMembres(unittest.TestCase):
    def m(self, aad, mail=None):
        return {"nom": "?", "compte_id": aad, "mail": mail}

    def test_exact(self):
        self.assertEqual(chat.ecart_membres([self.m("aad-moi"), self.m("aad-sacha")], MOI, CIBLE), [])

    def test_par_mail_quand_aad_absent(self):
        cible = {"compte_id": None, "mail": "sacha.kervadec@exemple.fr"}
        self.assertEqual(chat.ecart_membres([self.m(None, "TITULAIRE@exemple.fr"), self.m("x", "sacha.kervadec@exemple.fr")],
                                            MOI, cible), [])

    def test_trois_membres(self):
        e = chat.ecart_membres([self.m("aad-moi"), self.m("aad-sacha"), self.m("aad-autre")], MOI, CIBLE)
        self.assertTrue(any("3 membres" in x for x in e))

    def test_autre_personne(self):
        e = chat.ecart_membres([self.m("aad-moi"), self.m("aad-autre", "autre@exemple.fr")], MOI, CIBLE)
        self.assertTrue(any("absent" in x for x in e))

    def test_titulaire_absent(self):
        e = chat.ecart_membres([self.m("aad-sacha"), self.m("aad-x")], MOI, CIBLE)
        self.assertTrue(any("titulaire" in x for x in e))


class TestEcartMembresGroupe(unittest.TestCase):
    """membres relus d'une nouvelle discussion à plusieurs = EXACTEMENT le titulaire et les destinataires."""
    CIBLES = [{"nom": "Sacha", "utilisateur": "aad-sacha", "par": "compte_id", "compte_id": "aad-sacha", "mail": "sacha@exemple.fr"},
              {"nom": "Lou", "utilisateur": "lou@exemple.fr", "par": "mail", "compte_id": None, "mail": None}]

    def m(self, aad, mail=None):
        return {"nom": "?", "compte_id": aad, "mail": mail}

    def bons(self):
        return [self.m("aad-moi"), self.m("aad-sacha"), self.m("aad-lou", "LOU@exemple.fr")]

    def test_exact_par_aad_puis_par_mail(self):
        self.assertEqual(chat.ecart_membres_groupe(self.bons(), MOI, self.CIBLES), [])

    def test_ordre_indifferent(self):
        self.assertEqual(chat.ecart_membres_groupe(list(reversed(self.bons())), MOI, self.CIBLES), [])

    def test_intrus(self):
        e = chat.ecart_membres_groupe(self.bons() + [self.m("aad-x", "x@exemple.fr")], MOI, self.CIBLES)
        self.assertTrue(any("4 membres" in x for x in e))
        self.assertTrue(any("inattendu" in x and "x@exemple.fr" in x for x in e))

    def test_destinataire_manquant(self):
        e = chat.ecart_membres_groupe(self.bons()[:2], MOI, self.CIBLES)
        self.assertTrue(any("Lou est absent" in x for x in e))

    def test_remplace_par_un_autre(self):
        # même nombre de membres, mais l'un n'est pas celui attendu : écart quand même
        e = chat.ecart_membres_groupe([self.m("aad-moi"), self.m("aad-sacha"), self.m("aad-y", "y@exemple.fr")],
                                      MOI, self.CIBLES)
        self.assertTrue(any("Lou est absent" in x for x in e))
        self.assertTrue(any("y@exemple.fr" in x for x in e))

    def test_titulaire_absent(self):
        e = chat.ecart_membres_groupe([self.m("aad-sacha"), self.m("aad-lou", "lou@exemple.fr"), self.m("aad-z")],
                                      MOI, self.CIBLES)
        self.assertTrue(any("titulaire" in x for x in e))

    def test_doublon(self):
        e = chat.ecart_membres_groupe(self.bons() + [self.m("aad-sacha")], MOI, self.CIBLES)
        self.assertTrue(any("Sacha apparaît 2 fois" in x for x in e))

    def test_membre_sans_identite_inattendu(self):
        e = chat.ecart_membres_groupe(self.bons()[:2] + [self.m(None)], MOI, self.CIBLES)
        self.assertTrue(e)

    def test_ref_pseudo_groupe(self):
        ref = chat.ref_pseudo_groupe([27, 12, 27])
        self.assertEqual(ref, "chat-groupe-nouveau:12,27")
        self.assertEqual(chat.personnes_de_ref_groupe(ref), [12, 27])
        self.assertTrue(chat.est_ref_nouveau(ref) and not chat.est_ref_pseudo(ref))
        self.assertIsNone(chat.personnes_de_ref_groupe("chat-groupe-nouveau:12"))
        with self.assertRaises(ValueError):
            chat.ref_pseudo_groupe([12])


class TestCorpsCreation(unittest.TestCase):
    def test_forme(self):
        c = analyse.corps_creation_chat_1a1("aad-moi", "aad-sacha")
        self.assertEqual(c["chatType"], "oneOnOne")
        self.assertEqual(len(c["members"]), 2)
        for m, u in zip(c["members"], ("aad-moi", "aad-sacha")):
            self.assertEqual(m["@odata.type"], "#microsoft.graph.aadUserConversationMember")
            self.assertEqual(m["roles"], ["owner"])
            self.assertEqual(m["user@odata.bind"], "https://graph.microsoft.com/v1.0/users('%s')" % u)

    def test_apostrophe_doublee(self):
        c = analyse.corps_creation_chat_1a1("aad-moi", "o'neil@exemple.fr")
        self.assertTrue(c["members"][1]["user@odata.bind"].endswith("users('o''neil@exemple.fr')"))

    def test_vide_refuse(self):
        with self.assertRaises(ValueError):
            analyse.corps_creation_chat_1a1("aad-moi", "")
        with self.assertRaises(ValueError):
            analyse.corps_creation_chat_1a1(None, "aad-sacha")


class FauxGraph:
    """Graph remplacé : POST /chats, GET members, POST message ; chaque étape réglable."""
    def __init__(self, chat_id="19:neuf@unq.gbl.spaces", membres=None, creation=None, message=None):
        self.appels = []
        self.chat_id = chat_id
        self.membres = membres if membres is not None else [
            {"displayName": "Titulaire", "userId": "aad-moi", "email": "titulaire@exemple.fr"},
            {"displayName": "Sacha", "userId": "aad-sacha", "email": "sacha.kervadec@exemple.fr"}]
        self.creation, self.message = creation, message

    def poster(self, chemin, corps, **kw):
        self.appels.append(("POST", chemin, corps))
        if chemin == "/chats":
            if self.creation:
                raise self.creation
            return 201, {"id": self.chat_id, "chatType": "oneOnOne"}
        if self.message:
            raise self.message
        return 201, {"id": "1792000000000"}

    def pages(self, chemin, max_pages=5, **kw):
        self.appels.append(("GET", chemin, None))
        return [dict(m) for m in self.membres], False


class TestEnvoyerNouveauChat(unittest.TestCase):
    REF = chat.ref_pseudo(105)

    def appeler(self, faux, ref=None, auto=True):
        with mock.patch.object(graph, "poster", faux.poster), mock.patch.object(graph, "pages", faux.pages), \
                mock.patch.object(connecteur, "moi", return_value=MOI):
            return connecteur.envoyer_nouveau_chat(
                self.REF, CIBLE, "<p>Bonjour</p>",
                autorisation=autorisation(ref or self.REF) if auto else None)

    def test_enchainement(self):
        f = FauxGraph()
        r = self.appeler(f)
        self.assertEqual([a[:2] for a in f.appels], [("POST", "/chats"), ("GET", "/chats/19:neuf@unq.gbl.spaces/members"),
                                                     ("POST", "/chats/19:neuf@unq.gbl.spaces/messages")])
        self.assertEqual(f.appels[0][2]["members"][1]["user@odata.bind"],
                         "https://graph.microsoft.com/v1.0/users('aad-sacha')")
        self.assertEqual(f.appels[2][2], {"body": {"contentType": "html", "content": "<p>Bonjour</p>"}})
        self.assertEqual(r["chat_id"], "19:neuf@unq.gbl.spaces")
        self.assertEqual(r["ref_message"], "1792000000000")
        self.assertEqual(r["http"], 201)

    def test_autorisation_exigee(self):
        f = FauxGraph()
        with self.assertRaises(base.ErreurAutorisation):
            self.appeler(f, auto=False)
        with self.assertRaises(base.ErreurAutorisation):
            self.appeler(f, ref=chat.ref_pseudo(92))          # autorisation d'une autre personne
        self.assertEqual(f.appels, [])

    def test_membres_inattendus_rien_ne_part(self):
        f = FauxGraph(membres=[{"displayName": "Titulaire", "userId": "aad-moi"}, {"displayName": "X", "userId": "aad-x"}])
        with self.assertRaises(connecteur.ErreurMembresEcart) as e:
            self.appeler(f)
        self.assertEqual(e.exception.chat_id, "19:neuf@unq.gbl.spaces")
        self.assertFalse(any(a[1].endswith("/messages") for a in f.appels))
        self.assertTrue(se.echec_certain(e.exception))

    def test_creation_incertaine_est_certaine_pour_le_message(self):
        f = FauxGraph(creation=graph.ErreurEnvoiIncertain("HTTP 503", statut=503))
        with self.assertRaises(base.ErreurConnecteur) as e:
            self.appeler(f)
        self.assertTrue(se.echec_certain(e.exception))       # aucun message n'a pu partir : réservation libérée
        self.assertEqual(len(f.appels), 1)

    def test_creation_refusee(self):
        f = FauxGraph(creation=graph.ErreurGraph("Forbidden", statut=403))
        with self.assertRaises(base.ErreurConnecteur) as e:
            self.appeler(f)
        self.assertTrue(se.echec_certain(e.exception))

    def test_message_incertain_garde_le_chat(self):
        f = FauxGraph(message=graph.ErreurEnvoiIncertain("délai dépassé"))
        with self.assertRaises(graph.ErreurEnvoiIncertain) as e:
            self.appeler(f)
        self.assertFalse(se.echec_certain(e.exception))
        self.assertEqual(e.exception.chat_id, "19:neuf@unq.gbl.spaces")

    def test_chat_rendu_pas_a_deux(self):
        f = FauxGraph()
        f.poster_orig = f.poster
        f.poster = lambda chemin, corps, **kw: ((201, {"id": "19:g@thread.v2", "chatType": "group"}) if chemin == "/chats"
                                                else f.poster_orig(chemin, corps))
        with self.assertRaises(connecteur.ErreurMembresEcart):
            self.appeler(f)
        self.assertEqual(f.appels, [])           # seul le POST /chats (remplacé) : ni membres ni message

    def test_reponse_sans_id(self):
        f = FauxGraph(chat_id=None)
        with self.assertRaises(base.ErreurConnecteur) as e:
            self.appeler(f)
        self.assertTrue(se.echec_certain(e.exception))
        self.assertEqual(len(f.appels), 1)


if __name__ == "__main__":
    unittest.main()
