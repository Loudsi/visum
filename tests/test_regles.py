import unittest

from assistant.noyau import regles


def regle(id, envoi="proposition", marque="ninja", mandat_id=None, mandat_etat=None, defaut=0, **kw):
    r = {"id": id, "envoi": envoi, "marque": marque, "mandat_id": mandat_id, "mandat_etat": mandat_etat,
         "defaut_systeme": defaut, "canal_id": None, "canal_type": None, "personne_id": None,
         "groupe_id": None, "sujet_id": None, "texte_marque": None, "mandat_titre": None}
    r.update(kw)
    return r


def ctx(personnes=((1, ()),), canal_id=10, canal_type="chat_groupe", sujet_id=5):
    return {"canal_id": canal_id, "canal_type": canal_type, "sujet_id": sujet_id,
            "interlocuteurs": [{"personne_id": p, "groupes": list(g)} for p, g in personnes]}


DEFAUT = regle(1, defaut=1)


class TestResolution(unittest.TestCase):
    def test_aucune_regle(self):
        m = regles.resoudre_mode([], ctx())
        self.assertEqual((m["envoi"], m["marque"], m["regle_mode_id"]), ("proposition", "marquee", None))

    def test_marque_defaut_configurable(self):
        self.addCleanup(regles.configurer_marque_defaut, "")
        self.assertEqual(regles.marque_defaut(), "marquee")
        regles.configurer_marque_defaut("ninja")
        m = regles.resoudre_mode([], ctx())
        self.assertEqual((m["envoi"], m["marque"], m["regle_mode_id"]), ("proposition", "ninja", None))
        regles.configurer_marque_defaut("marquee")
        m_chat = regles.resoudre_mode([], ctx())
        self.assertEqual(m_chat["marque"], "marquee")
        m_mail = regles.sans_marque_mail(m_chat)
        self.assertEqual(m_mail["marque"], "ninja")
        with self.assertRaises(ValueError):
            regles.configurer_marque_defaut("invalide")

    def test_defaut_seul(self):
        m = regles.resoudre_mode([DEFAUT], ctx())
        self.assertEqual((m["envoi"], m["regle_mode_id"]), ("proposition", 1))
        self.assertTrue(m["explication"])

    def test_canal_precis_bat_type(self):
        rs = [DEFAUT, regle(2, "auto", canal_type="chat_groupe", mandat_id=1, mandat_etat="actif"),
              regle(3, "proposition", "marquee", canal_id=10, mandat_id=2, mandat_etat="actif")]
        m = regles.resoudre_mode(rs, ctx())
        self.assertEqual(m["regle_mode_id"], 3)
        self.assertEqual(m["marque"], "marquee")

    def test_personne_bat_groupe(self):
        rs = [regle(2, "auto", groupe_id=7, mandat_id=1, mandat_etat="actif"),
              regle(3, "proposition", personne_id=1, mandat_id=1, mandat_etat="actif")]
        m = regles.resoudre_mode(rs, ctx(personnes=[(1, (7,))]))
        self.assertEqual(m["regle_mode_id"], 3)

    def test_sujet_precis_bat_tout(self):
        rs = [regle(2, "auto", canal_id=10, mandat_id=1, mandat_etat="actif"),
              regle(3, "jamais", sujet_id=5, mandat_id=2, mandat_etat="actif")]
        m = regles.resoudre_mode(rs, ctx())
        self.assertEqual((m["regle_mode_id"], m["envoi"]), (3, "jamais"))

    def test_sujet_different_ne_correspond_pas(self):
        rs = [DEFAUT, regle(3, "jamais", sujet_id=99, mandat_id=2, mandat_etat="actif")]
        self.assertEqual(regles.resoudre_mode(rs, ctx())["regle_mode_id"], 1)

    def test_egalite_prudente_envoi(self):
        rs = [regle(2, "auto", canal_id=10, mandat_id=1, mandat_etat="actif"),
              regle(3, "proposition", canal_id=10, mandat_id=2, mandat_etat="actif")]
        m = regles.resoudre_mode(rs, ctx())
        self.assertEqual(m["envoi"], "proposition")
        self.assertTrue(any("conservative" in l for l in m["explication"]))

    def test_egalite_prudente_marque(self):
        rs = [regle(2, "auto", "ninja", canal_id=10, mandat_id=1, mandat_etat="actif"),
              regle(3, "auto", "marquee", canal_id=10, mandat_id=2, mandat_etat="actif", texte_marque="🤖 Test")]
        m = regles.resoudre_mode(rs, ctx())
        self.assertEqual((m["marque"], m["texte_marque"]), ("marquee", "🤖 Test"))

    def test_plusieurs_interlocuteurs_le_plus_prudent(self):
        rs = [DEFAUT,
              regle(2, "auto", personne_id=1, mandat_id=1, mandat_etat="actif"),
              regle(3, "jamais", personne_id=2, mandat_id=2, mandat_etat="actif")]
        m = regles.resoudre_mode(rs, ctx(personnes=[(1, ()), (2, ())]))
        self.assertEqual((m["envoi"], m["regle_mode_id"]), ("jamais", 3))
        self.assertTrue(any("most conservative" in l for l in m["explication"]))
        # seul le premier : auto
        self.assertEqual(regles.resoudre_mode(rs, ctx(personnes=[(1, ())]))["envoi"], "auto")

    def test_mandat_non_actif_ignore(self):
        for etat in ("propose", "revoque", "expire", "refuse", None):
            rs = [DEFAUT, regle(2, "auto", canal_id=10, mandat_id=1, mandat_etat=etat)]
            m = regles.resoudre_mode(rs, ctx())
            self.assertEqual(m["envoi"], "proposition", etat)
            self.assertEqual(m["regle_mode_id"], 1)

    def test_defaut_systeme_actif_d_office(self):
        r = regle(5, "jamais", defaut=1, mandat_id=9, mandat_etat="revoque")
        self.assertEqual(regles.resoudre_mode([r], ctx())["envoi"], "jamais")

    def test_explication_mentionne_mandat_et_perdantes(self):
        rs = [DEFAUT, regle(2, "auto", canal_id=10, mandat_id=4, mandat_etat="actif", mandat_titre="Canal auto")]
        m = regles.resoudre_mode(rs, ctx())
        self.assertEqual(m["mandat_id"], 4)
        txt = "\n".join(m["explication"])
        self.assertIn("rule 2", txt)
        self.assertIn("mandate #4", txt)
        self.assertIn("less specific", txt)


def mode(envoi="proposition", **kw):
    m = {"envoi": envoi, "marque": "ninja", "texte_marque": None, "regle_mode_id": 3, "mandat_id": None,
         "explication": []}
    m.update(kw)
    return m


PAROLE_OK = {"statut_verif": "verifiee"}
PROP_OK = {"etat": "decidee", "parole_id": 1}


def demande(**kw):
    d = {"mode": mode(), "auto_suspendu": False, "type_cible": "chat", "proposition": PROP_OK,
         "parole": PAROLE_OK, "mandat": None, "message_cible_mail_titulaire": False, "membres_vus": None,
         "membres_attendus": None, "termes_interdits": [], "texte": "Bonjour", "pieces_non_lues": 0}
    d.update(kw)
    return d


def codes(d):
    return [r["code"] for r in regles.controler_envoi(d)]


class TestControlerEnvoi(unittest.TestCase):
    def test_proposition_ok(self):
        self.assertEqual(codes(demande()), [])

    def test_refus_porte_code_raison_regle(self):
        r = regles.controler_envoi(demande(mode=mode("jamais")))[0]
        self.assertEqual(set(r), {"code", "raison", "regle"})
        self.assertTrue(r["raison"])

    def test_mode_jamais(self):
        self.assertIn("mode_jamais", codes(demande(mode=mode("jamais"))))

    def test_proposition_absente(self):
        self.assertEqual(codes(demande(proposition=None)), ["proposition_absente"])

    def test_proposition_non_validee(self):
        self.assertEqual(codes(demande(proposition={"etat": "ouverte"})), ["proposition_non_validee"])
        self.assertIn("proposition_non_validee", codes(demande(proposition={"etat": "envoyee"})))
        self.assertIn("proposition_non_validee", codes(demande(proposition={"etat": "decidee", "reponse": "refuse"})))

    def test_parole_non_verifiee(self):
        for p in (None, {"statut_verif": "introuvable"}, {"statut_verif": "auteur_faux"},
                  {"statut_verif": "non_verifiee"}):
            self.assertEqual(codes(demande(parole=p)), ["parole_non_verifiee"])

    def test_tous_les_refus_cumules(self):
        d = demande(mode=mode("proposition"), proposition={"etat": "ouverte"}, parole=None, type_cible="mail",
                    termes_interdits=["Bridge"], texte="via bridge", pieces_non_lues=2)
        self.assertEqual(set(codes(d)), {"proposition_non_validee", "parole_non_verifiee", "mail_hors_titulaire",
                                         "terme_interdit", "pieces_non_lues"})

    def test_auto_ok(self):
        d = demande(mode=mode("auto"), proposition=None, parole=None, mandat={"etat": "actif", "parole_id": 4, "parole_statut": "verifiee"})
        self.assertEqual(codes(d), [])

    def test_auto_mandat_inactif(self):
        for m in (None, {"etat": "revoque", "parole_id": 4, "parole_statut": "verifiee"}, {"etat": "propose", "parole_id": 4, "parole_statut": "verifiee"}):
            d = demande(mode=mode("auto"), proposition=None, parole=None, mandat=m)
            self.assertIn("mandat_inactif", codes(d))

    def test_auto_mandat_expire(self):
        d = demande(mode=mode("auto"), proposition=None, mandat={"etat": "actif", "parole_id": 4,
                                                                  "expire_le": "2026-10-01T00:00:00Z", "parole_statut": "verifiee"},
                    maintenant="2026-10-16T00:00:00Z")
        self.assertEqual(codes(d), ["mandat_inactif"])

    def test_auto_mandat_sans_parole(self):
        d = demande(mode=mode("auto"), proposition=None, parole=None, mandat={"etat": "actif", "parole_id": None})
        self.assertEqual(codes(d), ["mandat_sans_parole"])

    def test_auto_mandat_parole_non_verifiee(self):
        for st in (None, "introuvable", "auteur_faux", "non_verifiee"):
            d = demande(mode=mode("auto"), proposition=None, parole=None,
                        mandat={"etat": "actif", "parole_id": 4, "parole_statut": st})
            self.assertEqual(codes(d), ["mandat_parole_non_verifiee"])

    def test_auto_avec_proposition_ouverte_ou_abandonnee(self):
        m = {"etat": "actif", "parole_id": 4, "parole_statut": "verifiee"}
        for etat in ("ouverte", "abandonnee"):
            d = demande(mode=mode("auto"), proposition={"etat": etat}, parole=None, mandat=m)
            self.assertEqual(codes(d), ["proposition_non_validee"])
        d = demande(mode=mode("auto"), proposition={"etat": "decidee"}, parole=None, mandat=m)
        self.assertEqual(codes(d), [])

    def test_mode_inconnu(self):
        self.assertEqual(codes(demande(mode=mode("n_importe_quoi"))), ["mode_inconnu"])
        self.assertNotIn("mode_inconnu", codes(demande(mode=mode("jamais"))))

    def test_chat_individuel_membres(self):
        d = demande(type_cible="chat", chat_individuel=True, membres_vus=["a@x.fr", "b@x.fr"], membres_attendus=[])
        self.assertEqual(codes(d), [])
        d = demande(type_cible="chat", chat_individuel=True, membres_vus=["a@x.fr", "b@x.fr", "c@x.fr"])
        self.assertEqual(codes(d), ["membre_inattendu"])
        d = demande(type_cible="chat", chat_individuel=True, membres_vus=["a@x.fr"], membres_attendus=["b@x.fr"])
        self.assertEqual(codes(d), ["membre_inattendu"])
        d = demande(type_cible="chat", chat_individuel=True, membres_vus=None)
        self.assertEqual(codes(d), ["membre_inattendu"])
        # chat individuel déclaré groupe par une garde : attendu absent refusé aussi
        d = demande(type_cible="canal_groupe", chat_individuel=True, membres_vus=["a@x.fr"],
                    membres_attendus=["a@x.fr", "B@x.fr"])
        self.assertEqual(codes(d), ["membre_inattendu"])
        # sans chat_individuel, le contrôle ne s'applique pas
        d = demande(type_cible="chat", membres_vus=["a", "b", "c"])
        self.assertEqual(codes(d), [])

    def test_auto_suspendu_bloque_auto(self):
        d = demande(mode=mode("auto"), proposition=None, parole=None, auto_suspendu=True,
                    mandat={"etat": "actif", "parole_id": 4, "parole_statut": "verifiee"})
        self.assertEqual(codes(d), ["auto_suspendu"])

    def test_auto_suspendu_ne_bloque_pas_proposition(self):
        self.assertEqual(codes(demande(auto_suspendu=True)), [])

    def test_auto_suspendu_mais_proposition_validee_part(self):
        d = demande(mode=mode("auto"), auto_suspendu=True, mandat=None)   # proposition OK + parole OK
        self.assertEqual(codes(d), [])

    def test_mail_hors_titulaire(self):
        self.assertEqual(codes(demande(type_cible="mail")), ["mail_hors_titulaire"])
        self.assertEqual(codes(demande(type_cible="mail", message_cible_mail_titulaire=True)), [])

    def test_membre_inattendu(self):
        d = demande(type_cible="canal_groupe", membres_attendus=["a@x.fr", "B@x.fr"], membres_vus=["A@X.fr", "b@x.fr"])
        self.assertEqual(codes(d), [])                                  # casse indifférente
        d = demande(type_cible="canal_groupe", membres_attendus=["a@x.fr"], membres_vus=["a@x.fr", "intrus@x.fr"])
        r = regles.controler_envoi(d)
        self.assertEqual([x["code"] for x in r], ["membre_inattendu"])
        self.assertIn("intrus@x.fr", r[0]["raison"])
        # un membre attendu absent n'est pas un refus
        d = demande(type_cible="canal_groupe", membres_attendus=["a@x.fr", "b@x.fr"], membres_vus=["a@x.fr"])
        self.assertEqual(codes(d), [])
        # non relus : refus par précaution
        d = demande(type_cible="canal_groupe", membres_attendus=["a@x.fr"], membres_vus=None)
        self.assertEqual(codes(d), ["membre_inattendu"])

    def test_terme_interdit(self):
        ti = ["Bridge", "Zorglub"]
        self.assertEqual(codes(demande(termes_interdits=ti, texte="On voit sur bridge")), ["terme_interdit"])
        self.assertEqual(codes(demande(termes_interdits=ti, texte="ZORGLUB est là")), ["terme_interdit"])
        self.assertEqual(codes(demande(termes_interdits=["Élysée"], texte="vu a l'elysee")), ["terme_interdit"])
        self.assertEqual(codes(demande(termes_interdits=ti, texte="Bridge.")), ["terme_interdit"])

    def test_terme_interdit_mot_entier(self):
        self.assertEqual(codes(demande(termes_interdits=["Bridge"], texte="un bridgephobe")), [])
        self.assertEqual(codes(demande(termes_interdits=["Bridge"], texte="cette bridges")), [])
        # terme non-mot : sous-chaîne
        self.assertEqual(codes(demande(termes_interdits=["fil 10"], texte="voir Fil 10 ici")), ["terme_interdit"])

    def test_pieces_non_lues(self):
        self.assertEqual(codes(demande(pieces_non_lues=1)), ["pieces_non_lues"])

    def test_marquer_texte(self):
        self.assertEqual(regles.marquer_texte("Salut", "ninja"), "Salut")
        m = regles.marquer_texte("Salut", "marquee")
        self.assertTrue(m.startswith("🤖 Assistant"))
        self.assertEqual(regles.marquer_texte(m, "marquee"), m)         # une seule fois
        self.assertTrue(regles.marquer_texte("Salut", "marquee", "🤖 X").startswith("🤖 X"))


class TestParole(unittest.TestCase):
    def msg(self, **kw):
        m = {"id": 42, "thread_id": 10, "author": {"handle": "titulaire"}, "content": "ok vas-y",
             "created_at": "2026-10-16T09:00:00Z"}
        m.update(kw)
        return m

    def test_verifiee(self):
        r = regles.verifier_parole(self.msg(), 10, "titulaire")
        self.assertEqual((r["statut"], r["auteur"], r["dite_le"], r["citation"]),
                         ("verifiee", "titulaire", "2026-10-16T09:00:00Z", "ok vas-y"))

    def test_auteur_casse(self):
        self.assertEqual(regles.verifier_parole(self.msg(author={"handle": "Camille"}), 10, "camille")["statut"], "verifiee")

    def test_auteur_faux(self):
        r = regles.verifier_parole(self.msg(author={"handle": "opus"}), 10, "titulaire")
        self.assertEqual((r["statut"], r["auteur"]), ("auteur_faux", "opus"))
        self.assertEqual(regles.verifier_parole(self.msg(author=None), 10, "titulaire")["statut"], "auteur_faux")

    def test_introuvable(self):
        r = regles.verifier_parole(None, 10, "titulaire")
        self.assertEqual((r["statut"], r["citation"]), ("introuvable", None))

    def test_fil_faux(self):
        self.assertEqual(regles.verifier_parole(self.msg(thread_id=300), 10, "titulaire")["statut"], "introuvable")

    def test_citation_tronquee(self):
        r = regles.verifier_parole(self.msg(content="x" * 1000), 10, "titulaire")
        self.assertEqual(len(r["citation"]), 300)

    def test_analyser_reference(self):
        a = regles.analyser_reference_parole
        self.assertEqual(a("fil 10 msg 42"), (10, 42))
        self.assertEqual(a("« Fil 10 msgs 44 »"), (10, 44))
        self.assertEqual(a("voir fil 10, msg 42 merci"), (10, 42))
        self.assertEqual(a("10/42"), (10, 42))
        self.assertIsNone(a("le 16/10 vers midi"))
        self.assertIsNone(a("16/10/2026"))
        self.assertIsNone(a("rien"))
        self.assertIsNone(a(""))


class TestUrgence(unittest.TestCase):
    def msg(self, **kw):
        m = {"auteur_personne_id": 2, "auteur_nom": "X", "objet": "Bonjour", "corps_texte": "rien de spécial",
             "type": "mail", "de_titulaire": False}
        m.update(kw)
        return m

    def test_rien(self):
        self.assertEqual(regles.evaluer_urgence(self.msg(), [], [])["urgence"], "aucune")

    def test_titulaire_lui_meme(self):
        rs = [{"id": 1, "type": "personne", "personne_id": 2, "motif": "", "effet": "reveil_immediat"}]
        self.assertEqual(regles.evaluer_urgence(self.msg(de_titulaire=True), rs, [2])["urgence"], "aucune")

    def test_regle_personne(self):
        rs = [{"id": 1, "type": "personne", "personne_id": 2, "motif": "DSI", "effet": "reveil_immediat"}]
        r = regles.evaluer_urgence(self.msg(), rs, [])
        self.assertEqual((r["urgence"], r["regle_urgence_id"]), ("immediate", 1))
        self.assertEqual(regles.evaluer_urgence(self.msg(auteur_personne_id=3), rs, [])["urgence"], "aucune")

    def test_regle_mot(self):
        rs = [{"id": 4, "type": "mot", "personne_id": None, "motif": "Urgent", "effet": "reveil_immediat"}]
        r = regles.evaluer_urgence(self.msg(objet="URGENT : panne"), rs, [])
        self.assertEqual((r["urgence"], r["regle_urgence_id"]), ("immediate", 4))
        self.assertEqual(regles.evaluer_urgence(self.msg(corps_texte="c'est urgentissime"), rs, [])["urgence"], "aucune")

    def test_mot_sans_accent(self):
        rs = [{"id": 4, "type": "mot", "personne_id": None, "motif": "échéance", "effet": "point_suivant"}]
        self.assertEqual(regles.evaluer_urgence(self.msg(corps_texte="Echeance vendredi"), rs, [])["urgence"], "point")

    def test_personnes_urgentes(self):
        r = regles.evaluer_urgence(self.msg(), [], [2])
        self.assertEqual((r["urgence"], r["regle_urgence_id"]), ("immediate", None))

    def test_ignorer_gagne(self):
        rs = [{"id": 1, "type": "personne", "personne_id": 2, "motif": "", "effet": "ignorer"},
              {"id": 2, "type": "mot", "personne_id": None, "motif": "urgent", "effet": "reveil_immediat"}]
        r = regles.evaluer_urgence(self.msg(objet="urgent"), rs, [2])
        self.assertEqual((r["urgence"], r["regle_urgence_id"]), ("aucune", 1))

    def test_changement_agenda(self):
        rs = [{"id": 5, "type": "changement", "personne_id": None, "motif": "annulation", "effet": "reveil_immediat"}]
        self.assertEqual(regles.evaluer_urgence(self.msg(type="agenda_annule"), rs, [])["urgence"], "immediate")
        self.assertEqual(regles.evaluer_urgence(self.msg(type="agenda_modifie"), rs, [])["urgence"], "aucune")
        self.assertEqual(regles.evaluer_urgence(self.msg(type="mail"), rs, [])["urgence"], "aucune")


MAINTENANT = "2026-10-16T09:00:00Z"   # vendredi 11h Paris


def etat(**kw):
    e = {"maintenant": MAINTENANT, "messages_nouveaux": [], "reveil_ouvert": None, "point_du_jour": None,
         "en_attente_pour_point": {"non_urgents": 0, "relances_dues": 0, "mandats_proposes": 0, "comptes_rendus": 0},
         "sante": {"collecte_echecs_consecutifs": 0, "jeton_valide": True, "signe_refuse": False,
                   "derniere_alerte_sante": None},
         "hors_creneau": False}
    e.update(kw)
    return e


def mn(id, canal=1, **kw):
    m = {"id": id, "canal_id": canal, "canal_type": "chat_groupe", "urgence": "aucune",
         "couvert_par_mandat_auto": False, "sujet_a_cadrer": False, "recu_le": MAINTENANT}
    m.update(kw)
    return m


class TestReveils(unittest.TestCase):
    def motifs(self, e):
        return [r["motif"] for r in regles.planifier_reveils(e)]

    def test_rien(self):
        self.assertEqual(regles.planifier_reveils(etat(messages_nouveaux=[mn(1)])), [])   # non urgent : attend le point

    def test_hors_creneau(self):
        e = etat(hors_creneau=True, messages_nouveaux=[mn(1, urgence="immediate")],
                 sante={"collecte_echecs_consecutifs": 5, "jeton_valide": False, "signe_refuse": True,
                        "derniere_alerte_sante": None})
        self.assertEqual(regles.planifier_reveils(e), [])

    def test_motifs_immediats(self):
        e = etat(messages_nouveaux=[mn(1, couvert_par_mandat_auto=True), mn(2, urgence="immediate"),
                                    mn(3, sujet_a_cadrer=True), mn(4)])
        r = regles.planifier_reveils(e)
        self.assertEqual([x["motif"] for x in r], ["canal_auto", "urgent", "sujet_a_cadrer"])
        self.assertEqual([x["message_ids"] for x in r], [[1], [2], [3]])
        self.assertTrue(all(x["fusionner_dans"] is None for x in r))

    def test_message_un_seul_motif(self):
        e = etat(messages_nouveaux=[mn(1, couvert_par_mandat_auto=True, urgence="immediate", sujet_a_cadrer=True)])
        r = regles.planifier_reveils(e)
        self.assertEqual([(x["motif"], x["message_ids"]) for x in r], [("canal_auto", [1])])

    def test_plusieurs_messages_meme_canal_un_motif(self):
        e = etat(messages_nouveaux=[mn(1, couvert_par_mandat_auto=True), mn(2, couvert_par_mandat_auto=True),
                                    mn(3, couvert_par_mandat_auto=True)])
        r = regles.planifier_reveils(e)
        self.assertEqual(len(r), 1)
        self.assertEqual(r[0]["message_ids"], [1, 2, 3])

    def test_regroupement_dans_reveil_ouvert(self):
        e = etat(messages_nouveaux=[mn(7, urgence="immediate")], reveil_ouvert={"id": 412, "motifs": ["canal_auto"]})
        r = regles.planifier_reveils(e)
        self.assertEqual([(x["motif"], x["fusionner_dans"]) for x in r], [("urgent", 412)])

    def test_point_sans_rien_en_attente(self):
        self.assertEqual(regles.planifier_reveils(etat(point_du_jour="8h")), [])

    def test_point_avec_attente(self):
        for cle in ("non_urgents", "relances_dues", "mandats_proposes", "comptes_rendus"):
            att = {"non_urgents": 0, "relances_dues": 0, "mandats_proposes": 0, "comptes_rendus": 0, cle: 2}
            r = regles.planifier_reveils(etat(point_du_jour="13h", en_attente_pour_point=att))
            self.assertEqual([x["motif"] for x in r], ["point"], cle)
            self.assertEqual(r[0]["message_ids"], [])

    def test_point_deja_emis(self):
        att = {"non_urgents": 3, "relances_dues": 0, "mandats_proposes": 0, "comptes_rendus": 0}
        self.assertEqual(self.motifs(etat(point_du_jour="8h", en_attente_pour_point=att, points_emis=["8h"])), [])

    def test_urgent_n_attend_pas_le_point(self):
        att = {"non_urgents": 3, "relances_dues": 0, "mandats_proposes": 0, "comptes_rendus": 0}
        m = self.motifs(etat(point_du_jour="17h", en_attente_pour_point=att,
                             messages_nouveaux=[mn(1, urgence="immediate")]))
        self.assertEqual(m, ["urgent", "point"])

    def test_pas_de_motif_relance(self):
        att = {"non_urgents": 0, "relances_dues": 4, "mandats_proposes": 0, "comptes_rendus": 0}
        self.assertNotIn("relance", self.motifs(etat(en_attente_pour_point=att)))
        self.assertEqual(self.motifs(etat(en_attente_pour_point=att)), [])

    def sante(self, **kw):
        s = {"collecte_echecs_consecutifs": 0, "jeton_valide": True, "signe_refuse": False,
             "derniere_alerte_sante": None}
        s.update(kw)
        return etat(sante=s)

    def test_sante_causes(self):
        self.assertEqual(self.motifs(self.sante(collecte_echecs_consecutifs=3)), ["sante"])
        self.assertEqual(self.motifs(self.sante(collecte_echecs_consecutifs=2)), [])
        self.assertEqual(self.motifs(self.sante(jeton_valide=False)), ["sante"])
        self.assertEqual(self.motifs(self.sante(signe_refuse=True)), ["sante"])

    def test_sante_une_fois_par_jour(self):
        # déjà alerté ce matin (Paris) -> rien ; alerté hier -> alerte
        self.assertEqual(self.motifs(self.sante(jeton_valide=False, derniere_alerte_sante="2026-10-16T06:10:00Z")), [])
        self.assertEqual(self.motifs(self.sante(jeton_valide=False, derniere_alerte_sante="2026-10-15T15:00:00Z")), ["sante"])

    def test_ligne_signe(self):
        self.assertEqual(regles.ligne_signe(412, "canal_auto"), "réveil 412 : canal_auto")
        self.assertLessEqual(len(regles.ligne_signe(1, "x" * 500)), 200)


class TestRegistre(unittest.TestCase):
    def test_verdict(self):
        v = regles.calculer_verdict
        self.assertEqual(v("oui", "valide_tel_quel"), "juste")
        self.assertEqual(v("oui", "corrige"), "a_tort_audacieux")
        self.assertEqual(v("oui", "refuse"), "a_tort_audacieux")
        self.assertEqual(v("non", "corrige"), "juste")
        self.assertEqual(v("non", "refuse"), "juste")
        self.assertEqual(v("non", "valide_tel_quel"), "a_tort_prudent")
        self.assertEqual(v("oui", "sans_suite"), "a_constater")
        self.assertEqual(v("non", "sans_suite"), "a_constater")
        self.assertEqual(v(None, "corrige"), "a_constater")


class TestConversation(unittest.TestCase):
    def test_chaud_apres_message_de_titulaire(self):
        c = {"type": "chat_1a1"}
        r = regles.mode_conversation(c, [{"recu_le": "2026-10-16T08:50:00Z", "de_titulaire": True}], MAINTENANT)
        self.assertEqual(r, {"chaud": True, "jusqu_a": "2026-10-16T09:05:00Z"})

    def test_froid_apres_15_min(self):
        c = {"type": "chat_1a1"}
        r = regles.mode_conversation(c, [{"recu_le": "2026-10-16T08:44:00Z", "de_titulaire": True}], MAINTENANT)
        self.assertEqual(r, {"chaud": False, "jusqu_a": None})

    def test_autrui_sans_mandat_froid_avec_mandat_chaud(self):
        msgs = [{"recu_le": "2026-10-16T08:58:00Z", "de_titulaire": False}]
        self.assertFalse(regles.mode_conversation({"type": "chat_groupe"}, msgs, MAINTENANT)["chaud"])
        r = regles.mode_conversation({"type": "chat_groupe", "couvert_par_mandat_auto": True}, msgs, MAINTENANT)
        self.assertEqual((r["chaud"], r["jusqu_a"]), (True, "2026-10-16T09:13:00Z"))

    def test_mail_jamais_chaud(self):
        msgs = [{"recu_le": "2026-10-16T08:58:00Z", "de_titulaire": True}]
        self.assertFalse(regles.mode_conversation({"type": "conversation_mail"}, msgs, MAINTENANT)["chaud"])

    def test_aucun_message(self):
        self.assertFalse(regles.mode_conversation({"type": "chat_1a1"}, [], MAINTENANT)["chaud"])


class TestCompteRendu(unittest.TestCase):
    def test_phases(self):
        p = regles.phase_compte_rendu
        self.assertEqual(p("adoption", "selon_phase"), {"apres_chaque": True, "quotidien": True, "hebdo": False})
        self.assertEqual(p("croisiere", "selon_phase"), {"apres_chaque": False, "quotidien": False, "hebdo": True})
        self.assertEqual(p("croisiere", None), {"apres_chaque": False, "quotidien": False, "hebdo": True})

    def test_mandat_force(self):
        p = regles.phase_compte_rendu
        self.assertTrue(p("croisiere", "compte_rendu_chaque")["apres_chaque"])
        self.assertEqual(p("adoption", "compte_rendu_point"), {"apres_chaque": False, "quotidien": True, "hebdo": False})
        self.assertEqual(p("adoption", "aucun"), {"apres_chaque": False, "quotidien": False, "hebdo": False})


class TestRelances(unittest.TestCase):
    def test_ne_jamais_relancer(self):
        m = {"recu_le": MAINTENANT, "statut": "a_repondre"}
        self.assertIsNone(regles.echeance_relance(m, {"ne_jamais_relancer": 1}, MAINTENANT))
        self.assertIsNone(regles.echeance_relance(m, {"etat": "clos"}, MAINTENANT))

    def test_echeance_jours_ouvres(self):
        m = {"recu_le": "2026-10-16T10:00:00Z", "statut": "a_repondre"}   # vendredi
        self.assertEqual(regles.echeance_relance(m, None, MAINTENANT), "2026-10-20T10:00:00Z")

    def test_echeance_manuelle(self):
        m = {"recu_le": MAINTENANT, "statut": "a_repondre", "echeance_relance": "2026-10-30T08:00:00Z"}
        self.assertEqual(regles.echeance_relance(m, {}, MAINTENANT), "2026-10-30T08:00:00Z")

    def test_relances_dues(self):
        ms = [{"id": 1, "echeance_relance": "2026-10-15T00:00:00Z", "statut": "a_repondre"},
              {"id": 2, "echeance_relance": "2026-10-20T00:00:00Z", "statut": "a_repondre"},
              {"id": 3, "echeance_relance": "2026-10-10T00:00:00Z", "statut": "clos"},
              {"id": 4, "echeance_relance": "2026-10-09T00:00:00Z", "statut": "a_repondre", "ne_jamais_relancer": 1},
              {"id": 5, "echeance_relance": "2026-10-14T00:00:00Z", "statut": "a_repondre"},
              {"id": 6, "echeance_relance": None, "statut": "a_repondre"}]
        self.assertEqual([m["id"] for m in regles.relances_dues(ms, MAINTENANT)], [5, 1])


if __name__ == "__main__":
    unittest.main()


class TestPhraseMarque(unittest.TestCase):
    """la marque calculée se lit en clair avant l'envoi."""

    def test_marquee_et_ninja(self):
        self.assertIn("MARKED", regles.phrase_marque("marquee"))
        self.assertIn("🤖 Assistant", regles.phrase_marque("marquee"))
        self.assertIn("Mon texte", regles.phrase_marque("marquee", "Mon texte"))
        self.assertIn("NINJA", regles.phrase_marque("ninja"))


class TestModeMailUnique(unittest.TestCase):
    """`resoudre_mode` applique partout les règles de mail d' (défaut « jamais » écarté) et d'."""

    DEFAUT = dict(regle(1, envoi="jamais", defaut=1), canal_type="conversation_mail")
    CTX = {"canal_id": 7, "canal_type": "conversation_mail", "sujet_id": None,
           "interlocuteurs": [{"personne_id": 3, "groupes": []}]}

    def test_defaut_jamais_ecarte_pour_un_mail(self):
        m = regles.resoudre_mode([self.DEFAUT], self.CTX)
        self.assertEqual((m["envoi"], m["marque"]), ("proposition", "ninja"))

    def test_defaut_jamais_garde_hors_mail(self):
        ctx = dict(self.CTX, canal_type="chat_1a1")
        defaut_chat = dict(self.DEFAUT, canal_type="chat_1a1")
        self.assertEqual(regles.resoudre_mode([defaut_chat], ctx)["envoi"], "jamais")

    def test_regle_de_personne_peut_encore_dire_jamais(self):
        perso = dict(regle(2, envoi="jamais"), personne_id=3)
        self.assertEqual(regles.resoudre_mode([self.DEFAUT, perso], self.CTX)["envoi"], "jamais")

    def test_marquee_devient_ninja_pour_un_mail_seulement(self):
        marquee = dict(regle(3, envoi="auto", marque="marquee"), canal_type="conversation_mail")
        m = regles.resoudre_mode([marquee], self.CTX)
        self.assertEqual((m["envoi"], m["marque"]), ("auto", "ninja"))
        chat = regles.resoudre_mode([dict(marquee, canal_type="chat_1a1")], dict(self.CTX, canal_type="chat_1a1"))
        self.assertEqual(chat["marque"], "marquee")


class TestSansMarqueMail(unittest.TestCase):
    """aucun mail ne porte la marque ; le mode d'envoi ne change pas."""

    def test_marquee_devient_ninja_et_garde_le_mode(self):
        mode = {"envoi": "auto", "marque": "marquee", "texte_marque": "X", "explication": ["règle"]}
        r = regles.sans_marque_mail(mode)
        self.assertEqual((r["envoi"], r["marque"], r["texte_marque"]), ("auto", "ninja", None))
        self.assertIn("signature mark only applies", r["explication"][-1])
        self.assertEqual(mode["marque"], "marquee")

    def test_ninja_inchange_sans_explication_en_plus(self):
        r = regles.sans_marque_mail({"envoi": "proposition", "marque": "ninja", "texte_marque": None, "explication": []})
        self.assertEqual(r["explication"], [])
        self.assertIn("NINJA", regles.phrase_marque("marquee", mail=True))
