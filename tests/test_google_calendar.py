"""Tests purs du client Google Calendar multi-agendas (`assistant/connecteurs/gmail/agenda.py`).

Aucun réseau (`api._ouvrir` remplacé par un double en mémoire, `urllib.request.urlopen` interdit).
Couvre : scopes OAuth + dégradation propre sans scope `calendar`, découverte & filtrage `calendarList`,
normalisation multi-agendas, collecte mails + agendas, `agenda lister [--agenda]`, et écritures gardées
par pre-flight (`creer`, `reunion`, `modifier`, `supprimer`, `repondre` / RSVP).
"""
import contextlib
import io
import json
import os
import pathlib
import tempfile
import time
import unittest
import urllib.parse
from datetime import datetime, timedelta, timezone
from unittest import mock

from assistant import cli, collecte
from assistant.connecteurs import base, registre
from assistant.connecteurs.gmail import agenda as gagenda, api, auth, connecteur
from assistant.noyau import depot

MOI = "camille.essai@gmail.com"
PARTAGE_ID = "famille-partage@group.calendar.google.com"
PARTAGE_NOM = "Famille"
COMMANDES = cli.charger_commandes()
PARSEUR = cli.construire_parseur(COMMANDES)


class FauxGoogle:
    """Double HTTP en mémoire couvrant Gmail REST et Google Calendar API v3."""

    def __init__(self):
        self.appels = []
        self.agendas = [
            {"id": MOI, "summary": "Camille", "primary": True},
            {"id": PARTAGE_ID, "summary": PARTAGE_NOM, "accessRole": "writer"},
            {"id": "masque@group.calendar.google.com", "summary": "Masqué", "hidden": True},
        ]
        self.evenements = {MOI: {}, PARTAGE_ID: {}}
        self.messages = {}
        self.statut_ecriture = None
        self._seq = 0

    def ajouter_evenement(self, cal_id, ev):
        self.evenements.setdefault(cal_id, {})[ev["id"]] = dict(ev)

    def _cal_reel(self, cal_id):
        return MOI if cal_id == "primary" else cal_id

    def __call__(self, methode, url, entetes, corps):
        u = urllib.parse.urlsplit(url)
        q = dict(urllib.parse.parse_qsl(u.query))
        data = json.loads(corps) if corps else None
        self.appels.append((methode, u.path, q, data))
        if "/calendar/v3/" in u.path:
            rel = u.path.split("/calendar/v3/", 1)[1]
            statut, rep = self._repondre_calendar(methode, rel, q, data)
            return statut, {}, json.dumps(rep).encode() if rep is not None else b""
        if "/gmail/v1/users/me/" in u.path:
            rel = u.path.split("/gmail/v1/users/me/", 1)[1]
            statut, rep = self._repondre_gmail(methode, rel, q, data)
            return statut, {}, json.dumps(rep).encode()
        return 404, {}, json.dumps({"error": {"message": "url inconnue"}}).encode()

    def _repondre_gmail(self, methode, rel, q, data):
        if rel == "profile":
            return 200, {"emailAddress": MOI}
        if rel == "messages":
            return 200, {"messages": [{"id": mid} for mid in self.messages]}
        if rel.startswith("messages/"):
            mid = urllib.parse.unquote(rel.split("/", 1)[1])
            m = self.messages.get(mid)
            return (200, m) if m else (404, {"error": {"message": "Not Found"}})
        return 404, {"error": {"message": "inconnu"}}

    def _repondre_calendar(self, methode, rel, q, data):
        if rel == "users/me/calendarList" and methode == "GET":
            return 200, {"items": list(self.agendas)}
        if rel.startswith("calendars/"):
            morceaux = [urllib.parse.unquote(x) for x in rel.split("/")]
            if len(morceaux) >= 3 and morceaux[2] == "events":
                cal_id = self._cal_reel(morceaux[1])
                cal_evs = self.evenements.setdefault(cal_id, {})
                if len(morceaux) == 3 and methode == "GET":
                    items = list(cal_evs.values())
                    if q.get("iCalUID"):
                        items = [e for e in items if e.get("iCalUID") == q["iCalUID"]]
                    return 200, {"items": items}
                if len(morceaux) == 3 and methode == "POST":
                    if self.statut_ecriture:
                        return self.statut_ecriture, {"error": {"message": "erreur simulée"}}
                    self._seq += 1
                    eid = "gev-%d" % self._seq
                    ev = dict(data or {}, id=eid, iCalUID="%s@google.com" % eid, status="confirmed",
                              organizer={"email": MOI, "displayName": "Camille", "self": True})
                    cal_evs[eid] = ev
                    return 200, ev
                if len(morceaux) == 4:
                    ev_id = morceaux[3]
                    if methode == "GET":
                        ev = cal_evs.get(ev_id)
                        return (200, ev) if ev else (404, {"error": {"message": "Not Found"}})
                    if methode == "PATCH":
                        if self.statut_ecriture:
                            return self.statut_ecriture, {"error": {"message": "erreur simulée"}}
                        ev = cal_evs.get(ev_id)
                        if not ev:
                            return 404, {"error": {"message": "Not Found"}}
                        ev.update(data or {})
                        return 200, ev
                    if methode == "DELETE":
                        if self.statut_ecriture:
                            return self.statut_ecriture, {"error": {"message": "erreur simulée"}}
                        if ev_id not in cal_evs:
                            return 404, {"error": {"message": "Not Found"}}
                        del cal_evs[ev_id]
                        return 204, None
        return 404, {"error": {"message": "route calendar inconnue"}}


class TestGoogleCalendar(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = pathlib.Path(tmp.name)
        self.google = FauxGoogle()
        interdit = mock.Mock(side_effect=AssertionError("aucun réseau dans les tests"))
        self.conf_path = self.tmp / "gmail.ini"
        self.db_path = self.tmp / "gmail.db"
        self.conf_path.write_text(
            "[connecteur]\nmodule = gmail\n\n"
            "[base]\nchemin = %s\n\n"
            "[gmail]\nagendas = *\n\n"
            "[notification]\nmode = notes\n" % self.db_path,
            encoding="utf-8",
        )
        for patcher in (
            mock.patch.object(auth, "DOSSIER", str(self.tmp)),
            mock.patch.object(api, "_ouvrir", self.google),
            mock.patch("urllib.request.urlopen", interdit),
            mock.patch.dict(connecteur._cache, {"moi": None}),
            mock.patch.dict(os.environ, {
                "ASSISTANT_CONF": str(self.conf_path),
                "ASSISTANT_DB": str(self.db_path),
                "ASSISTANT_ECRITURES_LOG": str(self.tmp / "ecritures.log"),
            }),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self._ecrire_jeton(auth.SCOPES)
        registre.configurer("gmail")
        self.addCleanup(lambda: registre.configurer("m365"))

    def _ecrire_jeton(self, scopes):
        auth.ecrire_jeton({
            "access_token": "jeton-factice",
            "refresh_token": "refresh-factice",
            "expires_at": time.time() + 3600,
            "scope": " ".join(scopes),
        })

    def _cli(self, *argv):
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = cli.main(["--json", *argv])
        return code, json.loads(buf.getvalue())

    def test_scopes_et_degradation_propre_sans_calendar(self):
        self.assertIn(auth.SCOPE_CALENDAR, auth.SCOPES)
        d_ok = auth.droits()
        self.assertTrue(d_ok["valide"])
        self.assertTrue(d_ok["agenda_actif"])
        self.assertNotIn("avertissement", d_ok)

        # Ancien jeton sans scope calendar : avertissement propre, collecte mails sans planter
        self._ecrire_jeton(auth.SCOPES[:2])
        d_old = auth.droits()
        self.assertTrue(d_old["valide"])
        self.assertFalse(d_old["agenda_actif"])
        self.assertIn("Calendar", d_old["avertissement"])

        res = connecteur.collecter({}, {"top_mails": 10, "jours_agenda": 7})
        self.assertEqual(res["evenements"], [])
        self.assertEqual(res["sections_en_echec"], [])
        self.assertTrue(any("Google Calendar" in a for a in res["avertissements"]))
        # Aucun appel HTTP vers calendar/v3 quand le scope est absent
        self.assertFalse(any("/calendar/v3/" in path for _, path, _, _ in self.google.appels))

    def test_filtrage_et_resolution_agendas(self):
        tous = gagenda.lister_agendas("*")
        self.assertEqual([c["id"] for c in tous], [MOI, PARTAGE_ID])  # le masqué est ignoré

        seulement_partage = gagenda.lister_agendas(PARTAGE_NOM)
        self.assertEqual([c["id"] for c in seulement_partage], [PARTAGE_ID])

        self.assertEqual(gagenda.resoudre_agenda(None), "primary")
        self.assertEqual(gagenda.resoudre_agenda("primary"), "primary")
        self.assertEqual(gagenda.resoudre_agenda("famille"), PARTAGE_ID)
        self.assertEqual(gagenda.resoudre_agenda(PARTAGE_ID), PARTAGE_ID)
        with self.assertRaises(base.ErreurConnecteur):
            gagenda.resoudre_agenda("Agenda Inconnu")

    def test_collecte_multi_agendas_et_agenda_lister(self):
        demain = (datetime.now(timezone.utc) + timedelta(days=1)).replace(hour=9, minute=0, second=0, microsecond=0)
        self.google.ajouter_evenement(MOI, {
            "id": "ev-perso",
            "iCalUID": "ev-perso@google.com",
            "summary": "Point projet",
            "start": {"dateTime": demain.strftime("%Y-%m-%dT%H:%M:%SZ")},
            "end": {"dateTime": (demain + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")},
            "organizer": {"email": MOI, "displayName": "Camille", "self": True},
            "hangoutLink": "https://meet.google.com/abc-defg-hij",
        })
        self.google.ajouter_evenement(PARTAGE_ID, {
            "id": "ev-famille",
            "iCalUID": "ev-famille@google.com",
            "summary": "Dîner anniversaire",
            "start": {"dateTime": (demain + timedelta(hours=10)).strftime("%Y-%m-%dT%H:%M:%SZ")},
            "end": {"dateTime": (demain + timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%SZ")},
            "organizer": {"email": "alex@exemple.test", "displayName": "Alex"},
            "attendees": [
                {"email": MOI, "displayName": "Camille", "self": True, "responseStatus": "needsAction"},
                {"email": "alex@exemple.test", "displayName": "Alex", "responseStatus": "accepted"},
            ],
        })

        code, out = self._cli("collecter", "--force")
        self.assertEqual(code, 0, out)
        # Plus d'avertissement « ni agenda ni chat » quand le scope calendar est actif
        averts = " ".join(out.get("avertissements") or [])
        self.assertNotIn("ni agenda", averts)

        code, listed = self._cli("agenda", "lister", "--jours", "7")
        self.assertEqual(code, 0, listed)
        evs = listed["donnees"]["evenements"]
        self.assertEqual(len(evs), 2)
        par_sujet = {e["sujet"]: e for e in evs}
        self.assertEqual(par_sujet["Point projet"]["agenda"], "Camille")
        self.assertEqual(par_sujet["Point projet"]["agenda_id"], "primary")
        self.assertEqual(par_sujet["Dîner anniversaire"]["agenda"], PARTAGE_NOM)
        self.assertEqual(par_sujet["Dîner anniversaire"]["agenda_id"], PARTAGE_ID)
        self.assertEqual(par_sujet["Dîner anniversaire"]["reponse_titulaire"], "notResponded")

        # Filtre --agenda Famille
        code, filtree = self._cli("agenda", "lister", "--jours", "7", "--agenda", PARTAGE_NOM)
        self.assertEqual(code, 0)
        self.assertEqual([e["sujet"] for e in filtree["donnees"]["evenements"]], ["Dîner anniversaire"])

    def test_ecriture_refusee_sans_autorisation_preflight(self):
        with self.assertRaises(base.ErreurAutorisation):
            connecteur.creer_evenement("Test", "2026-12-10T10:00:00Z", "2026-12-10T11:00:00Z")
        with self.assertRaises(base.ErreurAutorisation):
            connecteur.modifier_evenement("ev-1", {"sujet": "Nouveau"})
        with self.assertRaises(base.ErreurAutorisation):
            connecteur.supprimer_evenement("ev-1")
        with self.assertRaises(base.ErreurAutorisation):
            connecteur.repondre_evenement("ev-1", "accepter")

    def test_flux_complet_preflight_creer_modifier_supprimer_et_rsvp(self):
        # Préparer base + fiche titulaire + parole en notes + mandat agenda avec engagement via CLI
        con = depot.ouvrir(str(self.db_path))
        depot.inserer(con, "personne", {"nom": "Camille Essai", "slug": "camille-essai", "est_titulaire": 1})
        cid_notes = depot.inserer(con, "canal", {
            "systeme": "gmail", "type": "notes", "ref_externe": "48:notes", "titre": "Notes",
        })
        now_iso = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        mid_notes = depot.inserer(con, "message", {
            "canal_id": cid_notes, "ref_message": "n1", "auteur_nom": "Camille",
            "de_titulaire": 1, "recu_le": now_iso, "corps_texte": "Ok pour l'agenda", "statut": "clos",
        })
        con.close()
        code, mp = self._cli(
            "mandat", "poser", "--titre", "Agenda Google", "--canal-type", "agenda",
            "--envoi", "proposition", "--marque", "ninja", "--engagement",
            "--parole", "notes %d" % mid_notes,
        )
        self.assertEqual(code, 0, mp)

        demain = (datetime.now(timezone.utc) + timedelta(days=2)).strftime("%Y-%m-%d")
        deb, fin = "%sT10:00" % demain, "%sT11:00" % demain

        # 1. Pre-flight + simulation (zéro appel POST) + création sur l'agenda partagé "Famille"
        code, pf = self._cli(
            "preflight", "ouvrir", "--action", "agenda", "--operation", "creer",
            "--agenda", PARTAGE_NOM, "--debut", deb, "--fin", fin, "--engagement", "oui",
        )
        self.assertEqual(code, 0, pf)
        ref_pf = pf["donnees"]["reference"]

        code, conf = self._cli(
            "agenda", "confirmer", ref_pf, "--sujet", "Dentiste", "--agenda", PARTAGE_NOM,
            "--debut", deb, "--fin", fin,
        )
        self.assertEqual(code, 0, conf)

        code, sim = self._cli(
            "agenda", "creer", "--sujet", "Dentiste", "--agenda", PARTAGE_NOM,
            "--debut", deb, "--fin", fin, "--preflight", ref_pf, "--parole", "notes %d" % mid_notes, "--simuler",
        )
        self.assertEqual(code, 0, sim)
        self.assertTrue(sim["donnees"]["autorise"])
        self.assertIn(PARTAGE_NOM, sim["donnees"]["appel_prevu"]["chemin"])
        self.assertFalse(any(m == "POST" for m, _, _, _ in self.google.appels))

        code, cree = self._cli(
            "agenda", "creer", "--sujet", "Dentiste", "--agenda", PARTAGE_NOM,
            "--debut", deb, "--fin", fin, "--preflight", ref_pf, "--parole", "notes %d" % mid_notes,
        )
        self.assertEqual(code, 0, cree)
        self.assertTrue(cree["donnees"]["envoye"])
        ref_cree = cree["donnees"]["ref_evenement"]
        self.assertTrue(ref_cree.startswith(PARTAGE_ID + "::"))
        self.assertEqual(len(self.google.evenements[PARTAGE_ID]), 1)

        # 2. Collecte puis modification + suppression sur l'agenda partagé
        self.assertEqual(self._cli("collecter", "--force")[0], 0)
        code, pf2 = self._cli(
            "preflight", "ouvrir", "--action", "agenda", "--operation", "modifier",
            "--evenement", ref_cree, "--champs", "lieu", "--engagement", "non",
        )
        self.assertEqual(code, 0, pf2)
        ref_pf2 = pf2["donnees"]["reference"]
        self.assertEqual(self._cli("agenda", "confirmer", ref_pf2, "--lieu", "Cabinet Centre")[0], 0)
        code, mod = self._cli(
            "agenda", "modifier", ref_cree, "--lieu", "Cabinet Centre",
            "--preflight", ref_pf2, "--parole", "notes %d" % mid_notes,
        )
        self.assertEqual(code, 0, mod)
        ev_id_brut = ref_cree.split("::", 1)[1]
        self.assertEqual(self.google.evenements[PARTAGE_ID][ev_id_brut]["location"], "Cabinet Centre")

        code, pf3 = self._cli(
            "preflight", "ouvrir", "--action", "agenda", "--operation", "supprimer",
            "--evenement", ref_cree, "--engagement", "non",
        )
        self.assertEqual(code, 0, pf3)
        ref_pf3 = pf3["donnees"]["reference"]
        self.assertEqual(self._cli("agenda", "confirmer", ref_pf3)[0], 0)
        code, sup = self._cli(
            "agenda", "supprimer", ref_cree, "--preflight", ref_pf3, "--parole", "notes %d" % mid_notes,
        )
        self.assertEqual(code, 0, sup)
        self.assertEqual(len(self.google.evenements[PARTAGE_ID]), 0)

        # 3. RSVP (`repondre`) sur une invitation de l'agenda principal
        self.google.ajouter_evenement(MOI, {
            "id": "ev-invit",
            "iCalUID": "ev-invit@google.com",
            "summary": "Déjeuner équipe",
            "start": {"dateTime": "%sT12:00:00Z" % demain},
            "end": {"dateTime": "%sT13:00:00Z" % demain},
            "organizer": {"email": "alex@exemple.test", "displayName": "Alex"},
            "attendees": [
                {"email": MOI, "displayName": "Camille", "self": True, "responseStatus": "needsAction"},
                {"email": "alex@exemple.test", "displayName": "Alex", "responseStatus": "accepted"},
            ],
        })
        self.assertEqual(self._cli("collecter", "--force")[0], 0)
        code, pf4 = self._cli(
            "preflight", "ouvrir", "--action", "agenda", "--operation", "repondre",
            "--evenement", "ev-invit", "--reponse", "decliner", "--engagement", "non",
        )
        self.assertEqual(code, 0, pf4)
        ref_pf4 = pf4["donnees"]["reference"]
        self.assertEqual(self._cli("agenda", "confirmer", ref_pf4, "--reponse", "decliner", "--commentaire", "Indisponible")[0], 0)
        code, rsvp = self._cli(
            "agenda", "repondre", "ev-invit", "--reponse", "decliner", "--commentaire", "Indisponible",
            "--preflight", ref_pf4, "--parole", "notes %d" % mid_notes,
        )
        self.assertEqual(code, 0, rsvp)
        att_moi = next(a for a in self.google.evenements[MOI]["ev-invit"]["attendees"] if a["email"] == MOI)
        self.assertEqual(att_moi["responseStatus"], "declined")
        self.assertEqual(att_moi["comment"], "Indisponible")

    def test_erreur_500_ecriture_leve_envoi_incertain(self):
        self.google.statut_ecriture = 503
        aut = base.creer_autorisation(1, "agenda", base.canal_agenda_ref())
        with self.assertRaises(base.ErreurEnvoiIncertain):
            connecteur.creer_evenement("Test 503", "2026-12-10T10:00:00Z", "2026-12-10T11:00:00Z", autorisation=aut)


if __name__ == "__main__":
    unittest.main()
