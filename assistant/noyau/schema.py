"""Initial SQLite schema for Visum (clean public release v1).

Applied transactionally by `depot.migrer` via `PRAGMA user_version`.
"""

MIGRATIONS = {}

MIGRATIONS[1] = """
CREATE TABLE personne (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  slug TEXT NOT NULL UNIQUE, nom TEXT NOT NULL,
  nature TEXT NOT NULL DEFAULT 'humain' CHECK (nature IN ('humain','machine','liste')),
  categorie TEXT, est_titulaire INTEGER NOT NULL DEFAULT 0, archive_le TEXT
, fusionnee_dans_id INTEGER REFERENCES personne(id));

CREATE TABLE relation (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  de_personne_id INTEGER NOT NULL REFERENCES personne(id), vers_personne_id INTEGER NOT NULL REFERENCES personne(id),
  type TEXT NOT NULL, source TEXT NOT NULL DEFAULT 'suppose', parole_id INTEGER REFERENCES parole(id),
  valide_du TEXT NOT NULL, valide_au TEXT, remplace_id INTEGER REFERENCES relation(id)
);

CREATE TABLE confiance (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  personne_id INTEGER NOT NULL REFERENCES personne(id),
  niveau TEXT NOT NULL CHECK (niveau IN ('a_qualifier','moyenne','haute')),
  raison TEXT, source TEXT NOT NULL DEFAULT 'suppose', parole_id INTEGER REFERENCES parole(id),
  valide_du TEXT NOT NULL, valide_au TEXT, remplace_id INTEGER REFERENCES confiance(id)
);

CREATE TABLE groupe (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  slug TEXT NOT NULL UNIQUE, nom TEXT NOT NULL
);

CREATE TABLE groupe_membre (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  groupe_id INTEGER NOT NULL REFERENCES groupe(id), personne_id INTEGER NOT NULL REFERENCES personne(id),
  parole_id INTEGER REFERENCES parole(id),
  valide_du TEXT NOT NULL, valide_au TEXT, remplace_id INTEGER REFERENCES groupe_membre(id)
);

CREATE TABLE depot (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  nom TEXT NOT NULL UNIQUE, chemin TEXT, traite TEXT, indices TEXT,
  valide_du TEXT, valide_au TEXT, remplace_id INTEGER REFERENCES depot(id)
, statut_routage TEXT NOT NULL DEFAULT 'a_qualifier'
  CHECK (statut_routage IN ('qualifie','a_qualifier')));

CREATE TABLE personne_sujet (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  personne_id INTEGER NOT NULL REFERENCES personne(id), sujet_id INTEGER NOT NULL REFERENCES sujet(id),
  role TEXT, source TEXT NOT NULL DEFAULT 'import',
  valide_du TEXT NOT NULL, valide_au TEXT, remplace_id INTEGER REFERENCES personne_sujet(id)
);

CREATE TABLE dossier_personne (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  dossier_id INTEGER NOT NULL REFERENCES dossier(id), personne_id INTEGER NOT NULL REFERENCES personne(id), role TEXT,
  UNIQUE (dossier_id, personne_id)
);

CREATE TABLE canal_membre (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  canal_id INTEGER NOT NULL REFERENCES canal(id), personne_id INTEGER REFERENCES personne(id),
  mail TEXT, nom TEXT, attendu INTEGER NOT NULL DEFAULT 0, vu_le TEXT, parti_le TEXT
);

CREATE TABLE passe (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  debut TEXT NOT NULL, fin TEXT, connecteur TEXT NOT NULL, nouveaux INTEGER NOT NULL DEFAULT 0,
  erreurs TEXT, mode TEXT NOT NULL DEFAULT 'reel' CHECK (mode IN ('ombre','reel','a_sec'))
, compte_id INTEGER REFERENCES compte(id));

CREATE VIRTUAL TABLE message_fts USING fts5 (objet, corps_texte, content='message', content_rowid='id');

CREATE TABLE message_statut (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  message_id INTEGER NOT NULL REFERENCES message(id),
  statut TEXT NOT NULL CHECK (statut IN ('nouveau','a_lire','a_repondre','propose','envoye','clos','ignore')),
  le TEXT NOT NULL, par TEXT NOT NULL DEFAULT 'code', raison TEXT, parole_id INTEGER REFERENCES parole(id)
);

CREATE TABLE piece (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  message_id INTEGER NOT NULL REFERENCES message(id), ref_piece TEXT, nom TEXT, type TEXT, taille INTEGER,
  lue_le TEXT
, genre TEXT NOT NULL DEFAULT 'fichier' CHECK (genre IN ('fichier','image')));

CREATE TABLE evenement_participant (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  evenement_id INTEGER NOT NULL REFERENCES evenement(id), personne_id INTEGER REFERENCES personne(id),
  nom TEXT, mail TEXT, reponse TEXT
, role TEXT CHECK (role IS NULL OR role IN ('requis','facultatif','ressource')));

CREATE TABLE journal (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  le TEXT NOT NULL,
  type TEXT NOT NULL CHECK (type IN ('interaction','correction','lecon','operation','audit')),
  titre TEXT NOT NULL, texte TEXT, personne_id INTEGER REFERENCES personne(id), dossier_id INTEGER REFERENCES dossier(id),
  sujet_id INTEGER REFERENCES sujet(id), message_id INTEGER REFERENCES message(id),
  parole_id INTEGER REFERENCES parole(id), ticket TEXT
);

CREATE TABLE journal_personne (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  journal_id INTEGER NOT NULL REFERENCES journal(id), personne_id INTEGER NOT NULL REFERENCES personne(id),
  UNIQUE (journal_id, personne_id)
);

CREATE TABLE lecon (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  texte TEXT NOT NULL,
  categorie TEXT NOT NULL DEFAULT 'pattern' CHECK (categorie IN ('outil','tri','ton','fuseau','verification','pattern')),
  journal_id INTEGER REFERENCES journal(id), parole_id INTEGER REFERENCES parole(id),
  statut TEXT NOT NULL DEFAULT 'active' CHECK (statut IN ('active','obsolete')), obsolete_le TEXT
);

CREATE TABLE decision (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  texte TEXT NOT NULL,
  categorie TEXT NOT NULL DEFAULT 'conduite' CHECK (categorie IN ('conduite','organisation','outil','relation')),
  portee_table TEXT, portee_id INTEGER, parole_id INTEGER REFERENCES parole(id), ticket TEXT, dite_le TEXT,
  valide_du TEXT NOT NULL, valide_au TEXT, remplace_id INTEGER REFERENCES decision(id)
);

CREATE TABLE reveil_message (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  reveil_id INTEGER NOT NULL REFERENCES reveil(id), message_id INTEGER NOT NULL REFERENCES message(id),
  UNIQUE (reveil_id, message_id)
);

CREATE TABLE mandat_etat (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  mandat_id INTEGER NOT NULL REFERENCES mandat(id),
  etat TEXT NOT NULL CHECK (etat IN ('propose','actif','refuse','revoque','expire')),
  le TEXT NOT NULL, par TEXT NOT NULL DEFAULT 'assistant', parole_id INTEGER REFERENCES parole(id), raison TEXT
);

CREATE TABLE regle_mode (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  mandat_id INTEGER REFERENCES mandat(id),     -- NULL = défaut système (actif d'office)
  canal_id INTEGER REFERENCES canal(id), canal_type TEXT,
  personne_id INTEGER REFERENCES personne(id), groupe_id INTEGER REFERENCES groupe(id),
  sujet_id INTEGER REFERENCES sujet(id),
  envoi TEXT NOT NULL CHECK (envoi IN ('auto','proposition','jamais')),
  marque TEXT NOT NULL DEFAULT 'marquee' CHECK (marque IN ('marquee','ninja')),
  texte_marque TEXT, defaut_systeme INTEGER NOT NULL DEFAULT 0
, compte_id INTEGER REFERENCES compte(id), espace_id INTEGER REFERENCES espace(id), outil TEXT);

CREATE TABLE canal_garde (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  canal_id INTEGER NOT NULL REFERENCES canal(id),
  type TEXT NOT NULL CHECK (type IN ('membres_exacts','terme_interdit')), valeur TEXT NOT NULL,
  parole_id INTEGER REFERENCES parole(id),
  valide_du TEXT NOT NULL, valide_au TEXT, remplace_id INTEGER REFERENCES canal_garde(id)
);

CREATE TABLE regle_urgence (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  type TEXT NOT NULL CHECK (type IN ('personne','mot','changement')),
  personne_id INTEGER REFERENCES personne(id), motif TEXT NOT NULL,
  effet TEXT NOT NULL DEFAULT 'reveil_immediat' CHECK (effet IN ('reveil_immediat','point_suivant','ignorer')),
  parole_id INTEGER REFERENCES parole(id),
  valide_du TEXT NOT NULL, valide_au TEXT, remplace_id INTEGER REFERENCES regle_urgence(id)
);

CREATE TABLE reglage (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  cle TEXT NOT NULL UNIQUE, valeur TEXT, maj_le TEXT, parole_id INTEGER REFERENCES parole(id)
);

CREATE TABLE proposition (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  message_id INTEGER REFERENCES message(id), canal_id INTEGER REFERENCES canal(id),
  destinataires TEXT, texte TEXT, options TEXT,
  regle_mode_id INTEGER REFERENCES regle_mode(id), envoi_calcule TEXT, marque_calculee TEXT,
  jugement_auto TEXT CHECK (jugement_auto IN ('oui','non')), jugement_raison TEXT,
  action TEXT NOT NULL DEFAULT 'rien' CHECK (action IN ('rien','propose','envoye')),
  canal_fil INTEGER, canal_msg INTEGER,
  etat TEXT NOT NULL DEFAULT 'ouverte' CHECK (etat IN ('ouverte','decidee','envoyee','abandonnee'))
);

CREATE TABLE "reponse_titulaire" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  proposition_id INTEGER NOT NULL REFERENCES proposition(id),
  reponse TEXT NOT NULL CHECK (reponse IN ('valide_tel_quel','corrige','refuse','sans_suite')),
  texte_final TEXT, parole_id INTEGER REFERENCES parole(id),
  verdict TEXT NOT NULL DEFAULT 'a_constater' CHECK (verdict IN ('juste','a_tort_prudent','a_tort_audacieux','a_constater')),
  remarque TEXT
);

CREATE TABLE preflight (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  expire_le TEXT NOT NULL,
  action TEXT NOT NULL CHECK (action IN ('message','mail','agenda','reaction')),
  canal_id INTEGER NOT NULL REFERENCES canal(id),
  destinataires TEXT NOT NULL CHECK (json_valid(destinataires)),
  sujet_id INTEGER REFERENCES sujet(id), sujet_texte TEXT NOT NULL,
  engagement TEXT NOT NULL CHECK (engagement IN ('oui','non')),
  message_id INTEGER REFERENCES message(id),
  contexte TEXT CHECK (contexte IS NULL OR json_valid(contexte)),
  mode TEXT CHECK (mode IS NULL OR json_valid(mode)),
  etat TEXT NOT NULL DEFAULT 'ouvert' CHECK (etat IN ('ouvert','confirme','consomme','expire','annule')),
  texte_sha256 TEXT, texte_confirme TEXT, confirme_le TEXT, consomme_le TEXT,
  envoi_id INTEGER REFERENCES envoi(id),
  par TEXT NOT NULL DEFAULT 'assistant', evenement_id INTEGER REFERENCES evenement(id), messages_vus TEXT CHECK (messages_vus IS NULL OR json_valid(messages_vus)), relu_le TEXT, a_reconfirmer INTEGER NOT NULL DEFAULT 0 CHECK (a_reconfirmer IN (0,1)), mail_operation TEXT
  CHECK (mail_operation IS NULL OR mail_operation IN ('transferer','repondre','creer')), destinataires_mail TEXT CHECK (destinataires_mail IS NULL OR json_valid(destinataires_mail)), objet_confirme TEXT, pieces_jointes TEXT CHECK (pieces_jointes IS NULL OR json_valid(pieces_jointes)), mail_sha256 TEXT, compte_id INTEGER REFERENCES compte(id), espace_id INTEGER REFERENCES espace(id),
  CHECK (etat NOT IN ('confirme','consomme') OR texte_sha256 IS NOT NULL)
);

CREATE TABLE message_destinataire (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  message_id INTEGER NOT NULL REFERENCES message(id), personne_id INTEGER REFERENCES personne(id),
  nom TEXT, mail TEXT, role TEXT NOT NULL CHECK (role IN ('to','cc'))
);

CREATE TABLE agenda_lien (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  bloc_evenement_id INTEGER NOT NULL REFERENCES evenement(id),
  invitation_evenement_id INTEGER NOT NULL REFERENCES evenement(id),
  statut TEXT NOT NULL DEFAULT 'propose' CHECK (statut IN ('propose','confirme')),
  retrait_propose_le TEXT, retire_le TEXT, raison TEXT, parole_id INTEGER REFERENCES parole(id),
  par TEXT NOT NULL DEFAULT 'assistant',
  CHECK (bloc_evenement_id <> invitation_evenement_id),
  CHECK (statut <> 'confirme' OR parole_id IS NOT NULL)
);

CREATE TABLE fusion_personne (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  garde_id INTEGER NOT NULL REFERENCES personne(id), absorbe_id INTEGER NOT NULL REFERENCES personne(id),
  par TEXT NOT NULL DEFAULT 'assistant', parole_id INTEGER REFERENCES parole(id),
  a_sec INTEGER NOT NULL DEFAULT 0 CHECK (a_sec IN (0,1)),
  deplacements TEXT NOT NULL CHECK (json_valid(deplacements))
);

CREATE TABLE embedding (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  objet_table TEXT NOT NULL, objet_id INTEGER NOT NULL, modele TEXT NOT NULL, dim INTEGER NOT NULL,
  hash_texte TEXT NOT NULL, vecteur BLOB NOT NULL, maj_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE embedding_etat (
  cle TEXT PRIMARY KEY, valeur TEXT, maj_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE "envoi" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  proposition_id INTEGER REFERENCES proposition(id), message_id INTEGER REFERENCES message(id),
  canal_id INTEGER REFERENCES canal(id), ref_message TEXT,
  mode TEXT NOT NULL CHECK (mode IN ('auto','valide')), marque TEXT,
  mandat_id INTEGER REFERENCES mandat(id), regle_mode_id INTEGER REFERENCES regle_mode(id),
  parole_id INTEGER REFERENCES parole(id), taille INTEGER, http INTEGER, le TEXT NOT NULL,
  simule INTEGER NOT NULL DEFAULT 0,
  type TEXT NOT NULL DEFAULT 'message' CHECK (type IN ('message','reaction','agenda','mail')),
  evenement_id INTEGER REFERENCES evenement(id), operation TEXT
    CHECK (operation IS NULL OR operation IN ('repondre','creer','modifier','supprimer','transferer')),
  cle_agenda TEXT,
  cle_mail TEXT
, compte_id INTEGER REFERENCES compte(id), espace_id INTEGER REFERENCES espace(id));

CREATE TABLE signal_apprentissage (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  cle TEXT NOT NULL UNIQUE,
  famille TEXT NOT NULL CHECK (famille IN ('confiance','fiche','style','sujet','dossier','mandat')),
  etat TEXT NOT NULL CHECK (etat IN ('emis','reporte','ignore')),
  jusqu_a TEXT,
  raison TEXT,
  emis_le TEXT,
  maj_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now'))
);

CREATE TABLE "personne_alias" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  personne_id INTEGER NOT NULL REFERENCES personne(id), alias TEXT NOT NULL, alias_normalise TEXT NOT NULL,
  origine TEXT NOT NULL DEFAULT 'signature' CHECK (origine IN ('dictee','annuaire','signature','correction_titulaire','import')),
  parole_id INTEGER REFERENCES parole(id),
  UNIQUE (personne_id, alias_normalise)
);

CREATE TABLE "fait_personne" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  personne_id INTEGER NOT NULL REFERENCES personne(id), attribut TEXT NOT NULL, valeur TEXT NOT NULL,
  source TEXT NOT NULL CHECK (source IN ('dit_titulaire','referentiel','observe','deduit','suppose')),
  preuve TEXT, parole_id INTEGER REFERENCES parole(id),
  valide_du TEXT NOT NULL, valide_au TEXT, remplace_id INTEGER REFERENCES fait_personne(id)
);

CREATE TABLE "sujet" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  slug TEXT NOT NULL UNIQUE, libelle TEXT NOT NULL, depot_id INTEGER REFERENCES depot(id),
  perimetre TEXT NOT NULL DEFAULT 'assistant'
    CHECK (perimetre IN ('assistant','agent_de_projet','titulaire_seul','ne_pas_traiter')),
  projet_tracker TEXT, mots_cles TEXT
);

CREATE TABLE "dossier" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  titre TEXT NOT NULL, sujet_id INTEGER REFERENCES sujet(id),
  etat TEXT NOT NULL DEFAULT 'ouvert' CHECK (etat IN ('ouvert','attente_titulaire','attente_tiers','clos','abandonne')),
  echeance TEXT, ne_jamais_relancer INTEGER NOT NULL DEFAULT 0, ouvert_le TEXT, clos_le TEXT
);

CREATE TABLE "dossier_etat" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  dossier_id INTEGER NOT NULL REFERENCES dossier(id),
  etat TEXT NOT NULL CHECK (etat IN ('ouvert','attente_titulaire','attente_tiers','clos','abandonne')),
  le TEXT NOT NULL, par TEXT NOT NULL DEFAULT 'assistant', raison TEXT, parole_id INTEGER REFERENCES parole(id)
);

CREATE TABLE "message" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  canal_id INTEGER NOT NULL REFERENCES canal(id),
  ref_message TEXT UNIQUE, ref_conversation TEXT, internet_message_id TEXT,
  repond_a_id INTEGER REFERENCES message(id),
  auteur_personne_id INTEGER REFERENCES personne(id), auteur_nom TEXT, auteur_mail TEXT,
  de_titulaire INTEGER NOT NULL DEFAULT 0, recu_le TEXT NOT NULL, objet TEXT, corps_texte TEXT,
  a_pieces INTEGER NOT NULL DEFAULT 0, sujet_id INTEGER REFERENCES sujet(id), dossier_id INTEGER REFERENCES dossier(id),
  urgence TEXT NOT NULL DEFAULT 'aucune' CHECK (urgence IN ('immediate','point','aucune')),
  regle_urgence_id INTEGER, statut TEXT NOT NULL DEFAULT 'nouveau'
    CHECK (statut IN ('nouveau','a_lire','a_repondre','propose','envoye','clos','ignore')),
  echeance_relance TEXT, passe_id INTEGER REFERENCES passe(id)
, sujet_source TEXT CHECK (sujet_source IN ('herite','explicite')), emetteur TEXT
  CHECK (emetteur IS NULL OR emetteur IN ('titulaire','assistant','assistant_presume','autrui')), reveil_reporte_le TEXT, reveil_reporte_info TEXT CHECK (reveil_reporte_info IS NULL OR json_valid(reveil_reporte_info)));

CREATE TABLE "note" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  objet_table TEXT NOT NULL, objet_id INTEGER NOT NULL, texte TEXT NOT NULL,
  auteur TEXT NOT NULL DEFAULT 'assistant' CHECK (auteur IN ('assistant','titulaire')),
  source TEXT, parole_id INTEGER REFERENCES parole(id),
  valide_du TEXT NOT NULL, valide_au TEXT, remplace_id INTEGER REFERENCES note(id)
);

CREATE TABLE "historique" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  table_nom TEXT NOT NULL, ligne_id INTEGER NOT NULL, champ TEXT NOT NULL, avant TEXT, apres TEXT,
  par TEXT NOT NULL DEFAULT 'code' CHECK (par IN ('code','assistant','titulaire')),
  parole_id INTEGER REFERENCES parole(id), le TEXT NOT NULL
);

CREATE TABLE "mandat" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  titre TEXT NOT NULL, texte TEXT,
  origine TEXT NOT NULL CHECK (origine IN ('titulaire','suggere','assistant','import')),
  etat TEXT NOT NULL DEFAULT 'propose' CHECK (etat IN ('propose','actif','refuse','revoque','expire')),
  parole_id INTEGER REFERENCES parole(id), actif_du TEXT, expire_le TEXT,
  supervision TEXT NOT NULL DEFAULT 'compte_rendu_chaque'
    CHECK (supervision IN ('compte_rendu_chaque','compte_rendu_point','aucun','selon_phase')),
  justification TEXT, ticket TEXT
, engagement INTEGER NOT NULL DEFAULT 0 CHECK (engagement IN (0,1)));

CREATE TABLE "reveil" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  le TEXT NOT NULL, agent TEXT NOT NULL,
  motif TEXT NOT NULL CHECK (motif IN ('titulaire','canal_auto','urgent','message_entrant','sujet_a_cadrer','point','sante','relance')),
  detail TEXT, notify_ok INTEGER, notify_detail TEXT, pris_en_compte_le TEXT,
  suite TEXT CHECK (suite IN ('agi','rien'))
);

CREATE TABLE "style_titulaire" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  personne_id INTEGER REFERENCES personne(id), groupe_id INTEGER REFERENCES groupe(id),
  canal_type TEXT CHECK (canal_type IS NULL OR canal_type IN
    ('conversation_mail','chat_1a1','chat_groupe','canal_equipe','notes','agenda')),
  canal_id INTEGER REFERENCES canal(id), sujet_id INTEGER REFERENCES sujet(id),
  tutoiement TEXT NOT NULL DEFAULT 'inconnu' CHECK (tutoiement IN ('tu','vous','variable','inconnu')),
  registre TEXT NOT NULL DEFAULT 'inconnu'
    CHECK (registre IN ('familier','cordial','neutre','formel','technique','inconnu')),
  longueur TEXT NOT NULL DEFAULT 'inconnu' CHECK (longueur IN ('courte','moyenne','detaillee','variable','inconnu')),
  ouverture TEXT, cloture TEXT,
  emojis TEXT NOT NULL DEFAULT 'inconnu' CHECK (emojis IN ('jamais','rare','frequent','inconnu')),
  langue TEXT, notes TEXT,
  exemples TEXT CHECK (exemples IS NULL OR json_valid(exemples)),
  confiance TEXT NOT NULL DEFAULT 'faible' CHECK (confiance IN ('faible','moyenne','haute')),
  source TEXT NOT NULL CHECK (source IN ('observe','deduit','suppose','dit_titulaire')),
  statut TEXT NOT NULL DEFAULT 'propose' CHECK (statut IN ('propose','valide','refuse')),
  parole_id INTEGER REFERENCES parole(id),
  valide_du TEXT NOT NULL, valide_au TEXT, remplace_id INTEGER REFERENCES "style_titulaire"(id),
  CHECK (source <> 'dit_titulaire' OR parole_id IS NOT NULL),
  CHECK (statut <> 'valide' OR (source = 'dit_titulaire' AND parole_id IS NOT NULL))
);

CREATE TABLE "reunion_decision" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  cle TEXT NOT NULL, evenement_id INTEGER REFERENCES evenement(id), ical_uid TEXT,
  decision TEXT NOT NULL CHECK (decision IN
    ('j_y_vais','je_n_y_vais_pas_sans_repondre','je_decline','je_delegue','a_decider','provisoire')),
  raison TEXT,
  source TEXT NOT NULL CHECK (source IN ('dit_titulaire','assistant')),
  parole_id INTEGER REFERENCES parole(id),
  valide_du TEXT NOT NULL, valide_au TEXT, remplace_id INTEGER REFERENCES reunion_decision(id),
  CHECK (evenement_id IS NOT NULL OR ical_uid IS NOT NULL),
  CHECK (source <> 'dit_titulaire' OR parole_id IS NOT NULL)
);

CREATE TABLE "message_reaction" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  message_id INTEGER NOT NULL REFERENCES message(id),
  reaction TEXT NOT NULL, compte_id TEXT NOT NULL, nom TEXT, personne_id INTEGER REFERENCES personne(id),
  emetteur TEXT NOT NULL CHECK (emetteur IN ('titulaire','assistant','autrui')),
  le TEXT, vu_le TEXT NOT NULL, retiree_le TEXT,
  UNIQUE (message_id, compte_id, reaction)
);

CREATE TABLE "lien" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  objet_table TEXT NOT NULL, objet_id INTEGER NOT NULL,
  systeme TEXT NOT NULL,
  type TEXT NOT NULL, valeur TEXT NOT NULL, libelle TEXT
);

CREATE TABLE "parole" (
  id INTEGER PRIMARY KEY, cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
  canal_fil INTEGER NOT NULL, canal_msg INTEGER NOT NULL, auteur TEXT, dite_le TEXT,
  citation TEXT,
  statut_verif TEXT NOT NULL CHECK (statut_verif IN ('verifiee','introuvable','auteur_faux','non_verifiee')),
  verifiee_le TEXT, source TEXT NOT NULL DEFAULT 'bridge', ref_externe TEXT,
  UNIQUE (canal_fil, canal_msg)
);

CREATE TABLE espace (
          id INTEGER PRIMARY KEY,
          cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
          slug TEXT NOT NULL UNIQUE,
          nom TEXT NOT NULL,
          categorie TEXT NOT NULL DEFAULT 'pro' CHECK (categorie IN ('perso','pro','autre')),
          actif INTEGER NOT NULL DEFAULT 1 CHECK (actif IN (0,1))
        );

CREATE TABLE compte (
          id INTEGER PRIMARY KEY,
          cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
          slug TEXT NOT NULL UNIQUE,
          espace_id INTEGER NOT NULL REFERENCES espace(id),
          provider TEXT NOT NULL,
          identifiant TEXT,
          envoi_mode TEXT NOT NULL DEFAULT 'brouillon' CHECK (envoi_mode IN ('brouillon','direct')),
          actif INTEGER NOT NULL DEFAULT 1 CHECK (actif IN (0,1))
        );

CREATE TABLE "identite" (
          id INTEGER PRIMARY KEY,
          cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
          personne_id INTEGER NOT NULL REFERENCES personne(id),
          systeme TEXT NOT NULL,
          type TEXT NOT NULL,
          valeur TEXT NOT NULL,
          valide_du TEXT NOT NULL,
          valide_au TEXT,
          remplace_id INTEGER REFERENCES identite(id),
          outil TEXT,
          espace_id INTEGER REFERENCES espace(id)
        );

CREATE TABLE "canal" (
          id INTEGER PRIMARY KEY,
          cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
          systeme TEXT NOT NULL,
          type TEXT NOT NULL CHECK (type IN ('conversation_mail','chat_1a1','chat_groupe','canal_equipe','notes','agenda')),
          ref_externe TEXT NOT NULL,
          titre TEXT,
          chaud_jusqu_a TEXT,
          reactif_jusqu_a TEXT,
          compte_id INTEGER REFERENCES compte(id),
          espace_id INTEGER REFERENCES espace(id),
          outil TEXT,
          droits TEXT NOT NULL DEFAULT 'ecriture' CHECK (droits IN ('lecture','ecriture')),
          UNIQUE (systeme, compte_id, ref_externe)
        );

CREATE TABLE "evenement" (
          id INTEGER PRIMARY KEY,
          cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
          ref_evenement TEXT NOT NULL,
          ical_uid TEXT,
          sujet TEXT,
          debut TEXT,
          fin TEXT,
          organisateur_id INTEGER REFERENCES personne(id),
          organisateur_nom TEXT,
          en_ligne INTEGER NOT NULL DEFAULT 0,
          annule INTEGER NOT NULL DEFAULT 0,
          modifie_source_le TEXT,
          dossier_id INTEGER REFERENCES dossier(id),
          signature TEXT,
          reponse_titulaire TEXT
            CHECK (reponse_titulaire IS NULL OR reponse_titulaire IN ('none','organizer','tentativelyAccepted','accepted','declined','notResponded')),
          est_organisateur INTEGER NOT NULL DEFAULT 0 CHECK (est_organisateur IN (0,1)),
          montre_comme TEXT,
          toute_journee INTEGER NOT NULL DEFAULT 0 CHECK (toute_journee IN (0,1)),
          type_evenement TEXT,
          signature_agenda TEXT,
          bloc INTEGER NOT NULL DEFAULT 0 CHECK (bloc IN (0,1)),
          vu_le TEXT,
          agenda_id TEXT,
          agenda_nom TEXT,
          canal_id INTEGER REFERENCES canal(id),
          compte_id INTEGER REFERENCES compte(id),
          espace_id INTEGER REFERENCES espace(id),
          UNIQUE (canal_id, ref_evenement)
        );

CREATE TABLE "curseur" (
          id INTEGER PRIMARY KEY,
          cree_le TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
          systeme TEXT NOT NULL,
          cle TEXT NOT NULL,
          valeur TEXT,
          maj_le TEXT,
          compte_id INTEGER NOT NULL DEFAULT 0,
          UNIQUE (systeme, compte_id, cle)
        );

CREATE INDEX confiance_pers ON confiance (personne_id);

CREATE INDEX canal_membre_c ON canal_membre (canal_id);

CREATE INDEX message_statut_m ON message_statut (message_id);

CREATE INDEX preflight_etat ON preflight (etat, expire_le);

CREATE UNIQUE INDEX preflight_envoi ON preflight (envoi_id) WHERE envoi_id IS NOT NULL;

CREATE INDEX message_destinataire_m ON message_destinataire (message_id);

CREATE INDEX message_destinataire_p ON message_destinataire (personne_id);

CREATE UNIQUE INDEX message_destinataire_u ON message_destinataire (message_id, COALESCE(lower(mail),''), COALESCE(nom,''), role);

CREATE UNIQUE INDEX agenda_lien_u ON agenda_lien (bloc_evenement_id, invitation_evenement_id);

CREATE INDEX agenda_lien_inv ON agenda_lien (invitation_evenement_id);

CREATE INDEX fusion_personne_absorbe ON fusion_personne (absorbe_id);

CREATE UNIQUE INDEX embedding_u ON embedding (objet_table, objet_id, modele);

CREATE INDEX embedding_modele ON embedding (modele, objet_table);

CREATE UNIQUE INDEX envoi_reel_unique ON envoi (proposition_id)
  WHERE simule=0 AND proposition_id IS NOT NULL AND type='message';

CREATE UNIQUE INDEX envoi_agenda_en_cours ON envoi (cle_agenda)
  WHERE type='agenda' AND simule=0 AND http IS NULL AND cle_agenda IS NOT NULL;

CREATE INDEX envoi_agenda_evt ON envoi (evenement_id) WHERE type='agenda';

CREATE UNIQUE INDEX envoi_mail_en_cours ON envoi (cle_mail)
  WHERE type='mail' AND simule=0 AND http IS NULL AND cle_mail IS NOT NULL;

CREATE INDEX envoi_mail_cle ON envoi (cle_mail) WHERE type='mail';

CREATE INDEX signal_apprentissage_etat ON signal_apprentissage (etat, jusqu_a);

CREATE INDEX alias_norm ON personne_alias (alias_normalise);

CREATE INDEX fait_pers ON fait_personne (personne_id, attribut);

CREATE INDEX message_canal ON message (canal_id, recu_le);

CREATE INDEX message_statut_i ON message (statut);

CREATE INDEX message_conv ON message (ref_conversation);

CREATE INDEX message_emetteur_i ON message (emetteur);

CREATE INDEX message_reporte ON message (reveil_reporte_info) WHERE reveil_reporte_info IS NOT NULL;

CREATE INDEX note_objet ON note (objet_table, objet_id);

CREATE INDEX historique_l ON historique (table_nom, ligne_id);

CREATE INDEX style_titulaire_personne ON "style_titulaire" (personne_id);

CREATE INDEX style_titulaire_en_cours ON "style_titulaire" (valide_au);

CREATE UNIQUE INDEX style_titulaire_perimetre ON "style_titulaire" (
  COALESCE(personne_id,0), COALESCE(groupe_id,0), COALESCE(canal_type,''), COALESCE(canal_id,0),
  COALESCE(sujet_id,0), statut) WHERE valide_au IS NULL AND statut IN ('valide','propose');

CREATE INDEX reunion_decision_cle ON reunion_decision (cle, valide_au);

CREATE INDEX reunion_decision_evt ON reunion_decision (evenement_id);

CREATE INDEX message_reaction_m ON message_reaction (message_id);

CREATE INDEX envoi_ref ON envoi (ref_message);

CREATE INDEX lien_objet ON lien (objet_table, objet_id);

CREATE INDEX lien_valeur ON lien (systeme, valeur);

CREATE INDEX compte_espace ON compte (espace_id);

CREATE INDEX identite_val ON identite (systeme, type, valeur);

CREATE INDEX canal_compte ON canal (compte_id);

CREATE INDEX canal_espace ON canal (espace_id);

CREATE INDEX evenement_canal ON evenement (canal_id);

CREATE INDEX evenement_espace ON evenement (espace_id);

CREATE VIEW v_index AS
  SELECT p.id AS personne_id, p.slug, p.nom, p.categorie,
    (SELECT valeur FROM fait_personne f WHERE f.personne_id=p.id AND f.attribut='fonction' AND f.valide_au IS NULL) AS fonction,
    (SELECT valeur FROM fait_personne f WHERE f.personne_id=p.id AND f.attribut='organisation' AND f.valide_au IS NULL) AS organisation,
    (SELECT niveau FROM confiance c WHERE c.personne_id=p.id AND c.valide_au IS NULL) AS confiance,
    (SELECT COUNT(*) FROM dossier_personne dp JOIN dossier d ON d.id=dp.dossier_id
       WHERE dp.personne_id=p.id AND d.etat NOT IN ('clos','abandonne')) AS dossiers_ouverts,
    (SELECT COUNT(*) FROM message m WHERE m.auteur_personne_id=p.id AND m.statut='a_repondre') AS a_repondre,
    (SELECT le FROM v_derniere_interaction v WHERE v.personne_id=p.id) AS derniere_interaction
  FROM personne p WHERE p.archive_le IS NULL;

CREATE VIEW v_registre AS
  SELECT pr.id AS proposition_id, pr.cree_le, pr.message_id, pr.canal_id, pr.destinataires,
    pr.jugement_auto, pr.jugement_raison, pr.action, pr.envoi_calcule,
    r.reponse, r.verdict, r.remarque, r.parole_id AS parole_reponse,
    m.auteur_personne_id AS personne_id, m.sujet_id AS sujet_id
  FROM proposition pr
  LEFT JOIN "reponse_titulaire" r ON r.proposition_id = pr.id
  LEFT JOIN message m ON m.id = pr.message_id;

CREATE VIEW v_candidats AS   -- Q3 : les chiffres, sans règle fixe ; la suggestion relève de l'agent
  SELECT canal_id, personne_id, sujet_id,
    COUNT(*) AS propositions,
    SUM(reponse='valide_tel_quel') AS validees_telles_quelles,
    SUM(reponse='corrige') AS corrigees,
    SUM(reponse='refuse') AS refusees,
    SUM(verdict='juste') AS justes,
    SUM(verdict IN ('a_tort_prudent','a_tort_audacieux')) AS a_tort,
    MAX(cree_le) AS derniere
  FROM v_registre WHERE reponse IS NOT NULL GROUP BY canal_id, personne_id, sujet_id;

CREATE VIEW v_a_reevaluer AS
  SELECT p.id AS personne_id, p.slug, c.niveau, c.valide_du,
    (SELECT le FROM v_derniere_interaction v WHERE v.personne_id=p.id) AS derniere_interaction
  FROM personne p JOIN confiance c ON c.personne_id=p.id AND c.valide_au IS NULL
  WHERE c.niveau='a_qualifier' AND p.archive_le IS NULL;

CREATE VIEW v_matrice AS
  SELECT rm.*, m.titre AS mandat_titre, m.etat AS mandat_etat, m.parole_id AS mandat_parole_id
  FROM regle_mode rm LEFT JOIN mandat m ON m.id = rm.mandat_id
  WHERE rm.mandat_id IS NULL OR m.etat = 'actif';

CREATE VIEW v_derniere_interaction AS
  SELECT personne_id, MAX(le) AS le FROM (
    SELECT personne_id, le FROM journal WHERE personne_id IS NOT NULL AND type='interaction'
    UNION ALL SELECT jp.personne_id, j.le FROM journal_personne jp JOIN journal j ON j.id=jp.journal_id
    UNION ALL SELECT auteur_personne_id, recu_le FROM message
      WHERE auteur_personne_id IS NOT NULL AND COALESCE(emetteur,'') NOT IN ('assistant','assistant_presume')
  ) GROUP BY personne_id;

CREATE TRIGGER message_ai AFTER INSERT ON message BEGIN
  INSERT INTO message_fts (rowid, objet, corps_texte) VALUES (new.id, new.objet, new.corps_texte);
END;

CREATE TRIGGER message_au AFTER UPDATE OF objet, corps_texte ON message BEGIN
  INSERT INTO message_fts (message_fts, rowid, objet, corps_texte) VALUES ('delete', old.id, old.objet, old.corps_texte);
  INSERT INTO message_fts (rowid, objet, corps_texte) VALUES (new.id, new.objet, new.corps_texte);
END;
"""
