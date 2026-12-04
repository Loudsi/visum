> 🇬🇧 [English version](../REFERENCE.md)

# Visum — l'application de l'assistant personnel du titulaire

*(Commande CLI : `visum` ou `python3 -m visum` ; le paquet Python interne `assistant` reste conservé pour compatibilité.)*

> **Rôle de ce fichier** : mode d'emploi et carte du code de l'application. Conception : `docs/conception/` (dépôt
> d'origine, hors paquet). Règles du rôle (savoir-être) : le guide du rôle (dans le paquet : `guides/ASSISTANT.md`).
> Les **règles d'action** (qui peut envoyer quoi, à qui, avec quelle marque) vivent dans
> le code et dans la base, pas dans les guides : l'outil refuse et dit pourquoi.

Application **sans front, sans port, sans LLM**. Son utilisateur est l'agent « Assistant personnel » (un agent de code) ; le titulaire
lui parle via le pont de contrôle ou par son chat de notes (voir « Notification : avec ou sans pont de contrôle »). Python 3.12, bibliothèque standard seulement, SQLite.

**Le titulaire** est la personne dont l'assistant gère la messagerie et l'agenda. Dans le code, la base et la
CLI, il s'appelle `titulaire`. **un pont de contrôle (`ChannelBridge`)** est l'outil de fils de discussion entre agents et humains
(section `[bridge]`, mode de notification `bridge`) ; un titulaire sans pont de contrôle s'en passe (`[notification] mode = notes`).

## Le principe

1. **Deux timers** : `assistant-teams.timer` (**chaque minute**, 24h/24) lance
   `assistant collecter --teams` (chats Teams + chat de notes + chats chauds), `assistant-collecte.timer` (toutes les 5 min)
   lance `assistant collecter` (mails + agenda + indexation). Chaque passe a son verrou, son recul sur 429 et ses sections de
   curseurs (voir « Teams chaque minute »). Dans le créneau (jours ouvrés 8h-20h, heure locale) le code lit Microsoft 365, range
   tout en base, applique les règles d'urgence et **ne réveille l'agent que pour 6 motifs** : `titulaire` (message du titulaire dans
   son chat de notes), `canal_auto`, `urgent`, `sujet_a_cadrer`, `point` (8h, 13h, 17h, seulement s'il y a quelque chose),
   `sante`. Hors créneau (nuit, week-end), la passe ne lit **que** le chat de notes (un appel Graph) et ne réveille que
   pour `titulaire` (`collecte.notes_hors_creneau = 0` : rien hors créneau). **Le réveil d'une discussion attend son calme**
   (lot N18 ; sauf en « mode réactif ») : voir « Le réveil attend le calme » plus bas.
   **`canal_auto` et mandat par sujet** : seul un sujet posé par `message qualifier --sujet` engage la matrice
   (un sujet hérité de la discussion, non) ; dans un canal où le mandat porte sur des sujets (« tout autre sujet -> jamais »),
   le message arrive donc en `jamais`. Le réveil `canal_auto` part quand même si qualifier le sujet le rendrait automatique
   sous mandat, avec « sujet à qualifier avant tout envoi (auto si qualifié : #…) » ; le mode lu (`message voir`,
   `a-traiter`) porte alors `sujet_a_qualifier` (sujet hérité, ce que donnerait chaque sujet). Le code ne qualifie rien et
   n'envoie rien : l'agent juge le sujet, le qualifie, puis envoie. Un tel canal devient aussi « chaud » quand autrui écrit.
2. Le réveil est un **signe un pont de contrôle (`ChannelBridge`) qui ne porte qu'un numéro et un motif** (« réveil N : motif »), jamais un résumé
   (le code signale, l'agent lit tout à la source).
3. L'agent lance `assistant reveil voir N --json` : texte intégral des messages, contexte, mode d'envoi calculé.
4. **Le chat de notes du titulaire** (`48:notes`, son chat avec lui-même) est le canal par lequel il parle à l'assistant. Graph
   signe TOUS ses messages du nom du titulaire : le texte qui commence par « 🤖 Assistant » (ou dont l'id est dans
   `envoi.ref_message`) est de l'assistant (`de_titulaire=0`, clos, jamais de réveil), le reste est du titulaire
   (`de_titulaire=1`, statut `nouveau`, réveil `titulaire`). Le chat est collecté à part (`collecte.chats_notes`, curseur propre,
   hors `/me/chats`), relu toutes les 15 s pendant le créneau, et l'assistant y répond **sans proposition, marqué**
   (mandat « Chat de notes du titulaire », ligne `canal` = ce chat, `auto/marquee` ; la marque y est imposée et `--marque ninja`
   refusé ; pas de compte rendu au titulaire). Un message du titulaire dans ce chat vaut aussi **parole** : `--parole "notes <id>"`.
5. Pour répondre : `assistant proposer` (le titulaire valide via le pont de contrôle), `assistant proposition decider`, `assistant envoyer`.
   Rien ne part sans passer par la matrice (`regles.controler_envoi`) **ni sans pre-flight** (ci-dessous).
6. **Pre-flight d'écriture** : toute action vers l'extérieur (message, mail, agenda, réaction)
   est d'abord **déclarée** (`preflight ouvrir` : canal, destinataires, sujet, `--engagement oui|non`, tous obligatoires) ;
   le code rend tout ce qui est pertinent (règles d'usage : mode, mandat, marque ; ton et style du titulaire pour ces
   interlocuteurs, avec `validation` valide / non_validee / aucun ; faits sur les personnes, dont les points d'interrogation
   `suppose` / `deduit` / confiance `a_qualifier` ; décisions et leçons liées ; derniers échanges du canal, FTS5 ; **pour chaque destinataire, ses 3 à 4 derniers échanges avec le titulaire tous canaux confondus, texte entier** (bloc `echanges_personne`, lot N17, `[preflight] echanges_n` = 4 dans assistant.ini : à lire AVANT de choisir un ton ; il informe, il ne bloque rien) ; alertes et questions
   à poser au titulaire) ; l'agent adapte son texte puis **confirme** (`preflight confirmer` lie le texte exact par sha256) ;
   `envoyer` et `reagir` exigent `--preflight PF-N` : même texte, même canal, mêmes destinataires, même action, valable
   20 minutes, **une seule fois** (consommé dans la transaction de réservation de l'envoi). Pour une **discussion de
   groupe sans garde** : les membres sont relus à Graph à l'ouverture — montrés dans le contexte et dans la
   question au titulaire — et une dernière fois à la confirmation, qui lie leur **empreinte** (voir « Les règles
   codées »). **La discussion a bougé**
   (lot N18, indicatif, jamais définitif) : à `preflight confirmer`, `envoyer` et `reagir`, le code relit Graph (lecture) et
   montre les messages d'AUTRUI arrivés depuis l'ouverture du pre-flight (pour `envoyer --proposition` : depuis la création
   de la proposition) que l'agent n'a pas encore vus ; il faut alors reconfirmer (voir plus bas). Les anciens chemins sont fermés
   (`m365.py envoyer-mail|envoyer-teams|creer-chat|repondre-canal` refusent sans appeler Graph ; `envoyer_chat`,
   `envoyer_mail_titulaire` et `reagir` du connecteur exigent une `autorisation` créée seulement par un pre-flight confirmé).
   **Engagement** : jamais d'engagement en son nom (staffing, chiffres, coûts, réunion, prise en charge
   d'un sujet) sans mandat fort et explicite ; `--engagement oui` est refusé (`engagement_sans_mandat`) sauf si le mandat
   qui porte la règle de mode applicable a `engagement` (`mandat poser --engagement`, jamais par défaut, activation par
   parole vérifiée) ; répondre, préciser, aider reste libre. Pas de détection automatique d'engagement (aucune n'est fiable) :
   la déclaration est celle de l'agent, revérifiée à l'envoi contre le mandat.
   **Qualification à chaud (`qualification_requise`)** : lorsqu'un `preflight ouvrir` vise un interlocuteur inconnu ou non qualifié (confiance absente / `a_qualifier` ou aucun fait de rôle/lien) ou un sujet nouveau non cadré, Visum déduit et pré-remplit des propositions à partir des indices déjà en base (domaine interne/externe, même nom de famille, `tu`/`vous` observé dans les échanges, espace `pro`/`perso`) et rend `qualification_requise` (propositions, questions concises et commandes prêtes). Avec `[preflight] qualification_a_chaud = 1` (ou par espace sous `[espace.<slug>]`), `preflight ouvrir` bloque en code de sortie `3` (`code: "qualification_requise"`) jusqu'à confirmation — sauf soupape d'urgence `--qualifier-plus-tard` (trace un avertissement explicite).
7. **Une session neuve part de la base seule** : `assistant accueil [--court]` (rôle, phase, interrupteur, mandats en langage
   clair, réveils, à-traiter, décisions, leçons, personnes clés, styles à valider, envois incertains, règles d'urgence,
   mode d'emploi du pre-flight). Lecture pure. Le titulaire y est nommé par son compte (`/me`, réglage `titulaire_nom`
   posé par la collecte), jamais par une constante.

## Utiliser la CLI

`assistant [--json] <objet> <verbe> [options]` (`--json` peut aussi se mettre après). Codes de sortie : 0 succès,
2 usage, 3 **refus d'un garde-fou**, 4 système externe (Graph, un pont de contrôle (`ChannelBridge`)). `--json` : une enveloppe unique
`{ok, commande, heure_locale, donnees, avertissements}` ou `{ok:false, refus:{code, raison, regle}, refus_tous:[…]}`.
Toutes les heures sortent en heure locale ; la base stocke l'UTC.

**Fuseau** : `[general] fuseau` dans `assistant.ini` (nom IANA, ex. `Europe/Paris`) ; vide = fuseau du système.
Il règle l'affichage, les heures saisies sans décalage, le créneau de collecte, les points 8h/13h/17h et les journées
entières. Un serveur réglé en UTC doit donc le poser. Dans `--json`, chaque clé `*_paris` est doublée d'une clé générique
(`recu_paris` et `recu_local`, `heure_paris` et `heure_locale`) : l'ancienne reste pour compatibilité et ne dit plus que
« heure locale ». Les mentions « Paris » plus bas supposent ce réglage.

| Besoin | Commandes |
|---|---|
| Où en est-on | `etat` (droits réels du jeton, collecte, mandats, réveils), `a-traiter [--point [8h\|13h\|17h]]` (lecture pure), `point clore [--point 8h\|13h\|17h]` |
| Après un réveil | `reveil voir N` (premier appel ; motif `titulaire` : les messages du titulaire dans le chat de notes, texte intégral, à qui répondre par `envoyer --message ID --texte …`, marqué), `reveil clore N --suite agi\|rien` (sur un réveil `point` : clôt aussi le point), `reveil lister` |
| Essai du réveil tiré | `reveil tire [--message M]` : **en premier** à chaque échéance du réveil périodique d'essai (fil « Réveils de l'assistant (essai) ») ; classe une fois chaque réveil de la collecte de plus de 2 min : `vu_par_signe` (déjà pris en compte) ou `rate_par_signe` (pas encore, avec son âge = le retard rattrapé) ; l'échéance prend la pire issue (`rien` sinon) et rend les réveils à lire. Écrit une ligne `historique` (`reveil_tire`), ne touche aucun réveil. `reveil tire-bilan [--depuis AAAA-MM-JJ]` (lecture pure) : issues, ratés, délai du signe quand il a suffi, échéances manquées (plus de 15 min d'écart dans le créneau). `accueil` rend `essai_reveil_tire` (dernière échéance, `a_verifier`). Le signe ne change pas. Module pur `noyau/tire.py`, service `services_tire.py` |
| Lire | `message voir ID [--frais]`, `message chercher TEXTE`, `piece lire ID`, `contexte message\|personne\|dossier ID` |
| Qualifier | `message qualifier ID --statut … --sujet … --dossier … --relance …` |
| Personnes | `personne chercher TEXTE` (dictée tolérée), `voir`, `ajouter`, `alias`, `fait`, `confiance` |
| Sujets d'une personne | `personne sujet PERSONNE SUJET [--role …] [--source …] [--retirer]` (lien personne ↔ sujet, historisé ; alimente l'inventaire et le routage) |
| Notes | `note lister [--sur table:id] [--tous]`, `note retirer ID --parole …` (ferme une note fausse, rien n'est effacé) |
| Dossiers, mémoire | `dossier ouvrir\|voir\|etat\|lister\|lier`, `journal`, `lecon`, `note`, `decision`, `lien chercher`, `sujet` |
| **D'abord** (toute écriture) | `preflight ouvrir [--canal C, déduit de --message] --destinataire P (répétable) --sujet S --engagement oui\|non [--message ID] [--action message\|reaction\|mail\|agenda]`, `preflight confirmer PF-N --texte T [--vu …]`, `preflight voir\|annuler\|lister` ; `accueil [--court]` (entrée d'une session neuve) |
| Mails (lot N19) | `preflight ouvrir --action mail --mail-operation transferer\|repondre\|creer --to ADRESSE\|PERSONNE (répétable) [--cc …] [--joindre F] --sujet S --engagement oui\|non [--message ID]`, `preflight confirmer PF-N --texte T --objet O [--joindre F]`, `mail transferer\|repondre --message ID [--to … --cc …]` / `mail creer --to … --cc … --objet O`, chacun `(--texte T \| --fichier F) [--objet O] [--joindre F] --preflight PF-N (--proposition ID \| --parole …) [--simuler]` |
| Répondre | `registre noter` (même sans action), `proposer [--exact]` (vise le dernier message de la rafale), `proposer --personne P` / `envoyer --personne P` (premier message, chat à deux :), `proposition decider\|lister\|voir`, `envoyer --preflight PF-N [--simuler] [--marque]`, `reagir --message ID --reaction 👍 --preflight PF-N [--retirer] [--parole …] [--simuler]` (vraie réaction Teams, sans message : mêmes garde-fous qu'un envoi, `auto` = mandat actif, `proposition` = `--parole` du titulaire, `jamais` refuse ; ligne `envoi` de type `reaction`, ignorée par `compte-rendu envois`) |
| Règles | `mode voir` (explique la ligne gagnante), `mode matrice`, `mandat poser\|confirmer\|refuser\|revoquer\|revoir\|lister\|suggestions`, `urgence`, `auto suspendre\|reprendre\|etat`, `phase`, `reveil entrants etat\|activer\|desactiver` (parole pour les deux derniers) |
| Bilans | `registre voir\|bilan`, `candidats`, `compte-rendu envois` |
| Style du titulaire | `style importer --fichier props.json [--a-sec]` (propositions d'analyse -> lignes `propose`, rejouable, rejets listés), `style amorcer` (depuis les faits `style_*`), `style a-valider` (texte prêt pour le pont de contrôle (`ask`)), `style valider ID --parole … [--corrige champ=valeur]`, `style refuser ID --parole …`, `style lister\|voir\|resoudre --personne X [--canal Y\|--canal-type T] [--sujet S]` (pre-flight : personne > groupe, sujet > tous, canal > type > tous ; `validation` = `valide`\|`non_validee`\|`aucun`). Table `style_titulaire` (migration 5, versionnée) ; module pur `noyau/style.py` |
| Router (où démarrer une session) | `router --personne P --sujet S` ou `router --message ID` : **données** seulement (dépôt, chemin, postes `ordre` 1 = principal puis replis, `coche_bridge`, outil, agent habituel `{role, adresse, fil}`, raison, `qualifie`, mention « à qualifier »), **jamais une commande de lancement** (un pont de contrôle (`ChannelBridge`) évolue : l'agent compose la commande avec l'outil du moment). `depot lister\|voir [--statut]`, `depot qualifier DEPOT --poste … --ordre … --chemin … --nom-bridge … --coche-bridge 0\|1 --outil … --role … --adresse … --fil … --source referentiel\|dit_titulaire\|suppose [--parole]` (`dit_titulaire` exige une parole vérifiée ; sans `--source` : `suppose`), `depot completer [--a-sec]` (remplit depuis `bridge postes --json` et les dossiers `.git` de `~/projects`, sans rien inventer, rejouable, ne touche pas une ligne `dit_titulaire` ; plus de lobby `~/projects/LOBBY.md`, supprimé le 07/11 : le sujet et le dépôt se posent à la main par `sujet depot`, au besoin informés par l'annuaire des dépôts, MCP `annuaire-depots`), `routage couverture` (sujets sans dépôt, dépôts sans poste / agent / sujet), `sujet depot SUJET DEPOT --rang N --raison …`. Tables `depot_poste`, `depot_agent`, `sujet_depot`, colonne `depot.statut_routage` (migration 7, versionnées) ; module pur `noyau/routage.py` |
| Qui a écrit (lot N8) | `message emetteur-reprendre [--a-sec]` (pose `message.emetteur` sur l'existant : `assistant` = envoi de l'application ou marque « 🤖 Assistant », `assistant_presume` = message du titulaire à ±3 min d'une écriture Teams de `ecritures.log` vers ce canal, `titulaire`, `autrui` ; rend les comptes et liste les présumés à confirmer ; rejouable, jamais destructif), `message emetteur ID --valeur titulaire\|assistant\|autrui [--parole …]` (correction ; parole vérifiée seulement pour `titulaire`). `emetteur` est la source de vérité de « qui a écrit » (`de_titulaire` reste, par compatibilité) ; `message voir\|chercher`, `contexte *` et les « derniers échanges » du pre-flight l'affichent, étiquette « [agent] », et ces messages ne comptent pas comme du titulaire (style, `derniere_interaction`). Migration 8 ; module pur `noyau/emetteur.py` |
| Rattrapage et inventaire (lot N9) | `collecte historique [--jours 120] [--chat REF (répétable)\|--personne P\|--tout] [--seulement mails\|chats] [--budget-secondes N] [--reprendre] [--a-sec] [--pause S] [--progression] [--etat]` (LECTURE SEULE de M365 ; section « Rattrapage historique » ci-dessous), `personne inventaire [--tri volume\|recent\|nom] [--statut jamais_presente\|sans_fiche\|style_non_valide\|sans_mandat\|a_qualifier] [--min-messages N] [--limite N] [--resume]` (tous les interlocuteurs humains : `recu` / `envoye` / `envoye_groupes`, `premier` / `dernier` échange, `canaux`, `sujets`, `fiche`, `confiance`, `style` + `style_propre`, `mandat`, `urgence`, `presente_au_titulaire` ; lecture pure). Table `message_destinataire` (migration 9) |
| Agenda (lot N10) | lectures : `agenda lister [--jours 7] [--du --au] [--conflits] [--sans-reponse] [--lire-source]` (`--lire-source` : lit la fenêtre dans Graph, lecture seule, 62 jours au plus, pour retrouver un id au-delà des 14 jours de la collecte), `agenda conflits [--jours 14]`, `agenda en-attente`, `agenda decisions [--evenement] [--historique]`, `agenda blocs [--tous]`, `a-traiter --point 8h` (ajoute `agenda_8h`) ; écritures en base : `agenda decision EVT --decision j_y_vais\|je_n_y_vais_pas_sans_repondre\|je_decline\|je_delegue\|a_decider\|provisoire [--raison] [--parole] [--serie]`, `agenda bloc lier BLOC INVITATION`, `agenda bloc proposer-retrait BLOC` ; **écritures vers Microsoft 365** (pre-flight obligatoire) : `preflight ouvrir --action agenda --operation repondre\|creer\|reunion\|modifier\|supprimer [--evenement E] [--reponse …] [--invite … --facultatif …] --engagement oui\|non`, `agenda confirmer PF-N [--reponse --commentaire --sujet --debut --fin …]`, puis `agenda repondre E --reponse accepter\|decliner\|provisoire [--commentaire] [--sans-envoyer-reponse]`, `agenda creer --sujet (--debut --fin | --journee AAAA-MM-JJ[..AAAA-MM-JJ]) [--prive]`, `agenda reunion --sujet --debut --fin --invite P [--invite …] [--facultatif …] [--corps] [--lieu] [--sans-teams]` (vraie réunion, invités et lien Teams), `agenda modifier E …`, `agenda supprimer E`, `agenda bloc retirer BLOC` (tous : `--preflight PF-N [--parole] [--simuler]`). Section « Agenda » ci-dessous |
| Membres de chat (lot N11) | `canal membres-rattacher [--a-sec]` (rattache `canal_membre.personne_id` : mail connu, sinon repli sur l'unique auteur `autrui` d'un 1-à-1, sinon personne `a_qualifier` créée ; comptes avant/après et cas non résolus ; rejouable ; la collecte et `collecte historique` rattachent désormais à l'écriture, `collecte.rattacher_membres`) ; `personne inventaire` applique le même repli au calcul et rend `non_rattaches` |
| Mode réactif d'une discussion | `canal reactif CANAL [--minutes 30]` (CANAL = id, référence externe ou titre exact ; **active ou prolonge** une fenêtre de 1 à 120 min, défaut 30, sans jamais raccourcir celle en cours : le réveil de cette discussion **n'attend plus le calme de 2 min**, et un chat en est relu toutes les 15 s comme un chat chaud ; un message déjà reporté est libéré à la passe suivante, `reportes_en_attente` le dit), `canal reactif CANAL --retirer` (coupe avant terme), `canal reactifs` (lecture pure : fenêtres ouvertes, temps restant, messages reportés en attente). `canal lister` porte `reactif` ; `etat` et `collecte etat` nomment les canaux en mode réactif (`canaux_reactifs`). Refusés (code 2) : le chat de notes (réveil `titulaire` déjà immédiat), un agenda (aucun message), une durée hors 1 à 120. Sans parole : fenêtre courte et bornée, demandée pour un échange en cours. Seul chemin d'écriture de `canal.reactif_jusqu_a` (migration 19), tracé dans `historique` ; la collecte ne fait que le lire. Règle : « Mode réactif d'une discussion » ci-dessous ; fonctions pures `noyau/regles.py` (`est_reactif`, `fin_mode_reactif`, `planifier`), `collecte.chats_a_relire`, service `services_canal.py` ; test `tests/test_assist_64.py` |
| Doublons et fusion (lot N13) | `personne doublons [--limite N]` (candidats : même nom, alias partagé, slug proche, identité partagée ; lecture pure, **jamais de fusion automatique**), `personne fusionner GARDE ABSORBE [--a-sec] [--forcer-nature]` (id, slug ou nom exact ; UNE transaction : reporte identités, alias, faits, confiance, relations, groupes, sujets, dossiers, membres de canal, auteurs et destinataires de messages, événements, journal, notes, décisions, liens, règles de mode / d'urgence, styles ; un doublon exact est fermé « fusion » ou laissé sur l'absorbée, la gardée prévaut ; l'absorbée est archivée et `fusionnee_dans_id` posé ; refus : le titulaire, même personne, déjà fusionnée, natures différentes ; `--a-sec` rend le plan et les comptes avant / après sans rien écrire), `personne fusion-voir ID [--ids]` (détail par table et colonne, de quoi défaire à la main ; pas d'annulation automatique). Migration 12 (`fusion_personne`, `personne.fusionnee_dans_id`) ; règles pures `noyau/fusion.py`, service `services_fusion.py` ; un test échoue si une table référençant `personne` n'est ni traitée ni ignorée explicitement |
| Échanges avec une personne (lot N17) | `echanges --personne P [--n N \| --depuis 7j\|30j\|AAAA-MM-JJ] [--canal ID\|TITRE\|TYPE] [--json]` (lecture pure, n'écrit rien) : fil chronologique (le plus ancien d'abord) des derniers messages avec la personne, **tous canaux confondus**, texte **entier** (borne de sécurité 6 000 car. avec la mention `message voir ID`), secrets masqués (`masquer_secrets`) ; chaque échange : `id`, `quand_paris`, `canal`, `canal_type`, `sens` (`de_titulaire` \| `de_la_personne` \| `de_agent` : un message `assistant` / `assistant_presume` est de l'agent, jamais du titulaire), `emetteur`, `texte`, `tronque` ; `--n` défaut 10 (50 avec `--depuis`) ; personne résolue comme `personne voir` (avertissement « résolu depuis… », refus si plusieurs). **Sélection** : ses messages (auteur) ; les messages du titulaire dans son chat 1-à-1 ; les mails du titulaire dont elle est destinataire ; **groupes** : ses messages, plus ceux du titulaire qui lui répondent = après un de ses messages ET (dans les 24 h qui suivent OU avant un message suivant d'elle). Une personne `machine` / `liste` : ses propres messages sont écartés. Le code ne qualifie jamais le ton : il rend les textes. Règles pures `noyau/echanges.py`, service `services_echanges.py` |
| Recherche sémantique (lot N15) | `recherche "<texte>" [--types message,personne,sujet,dossier,decision,lecon,note,evenement] [--limite 10] [--depuis JJ/MM] [--personne P]` (lecture pure, **indicatif**), `recherche indexer [--budget-secondes N] [--tout] [--a-sec]`, `recherche etat`, `recherche installer [--a-sec] [--forcer]`. Section « Recherche sémantique » ci-dessous ; migration 13 (`embedding`, `embedding_etat`) ; règles pures `noyau/recherche.py`, adaptateur `embeddings.py`, processus enfant `embeddings_travailleur.py`, service `services_recherche.py` |
| Apprentissage proactif | `apprentissage signaux [--limite N] [--fenetre J] [--famille F] [--tous]` (lecture pure ; 6 familles scorées par activité récente sur 30 j : `confiance`, `fiche`, `style`, `sujet`, `dossier`, `mandat`, plafond 5), `apprentissage marquer-fait [--jours-cooldown N] [--sans-cooldown]` (clôt la passe : remet le délai d'entretien à zéro et pose un cooldown de 14 j sur les signaux non résolus du lot), `apprentissage reporter CLE [--jours N] [--raison …]`, `apprentissage ignorer CLE [--raison …]`, `apprentissage reinitialiser CLE`. **Découplé du pont de contrôle** : quand le délai d'entretien (`[apprentissage] intervalle_jours = 3`) est échu et qu'il existe ≥ 1 signal actif hors cooldown, `preflight ouvrir` et `accueil` rendent le bloc `apprentissage` (`du: true`, top 5 signaux, consigne). Table `signal_apprentissage` (migration 18) ; règles pures `noyau/apprentissage.py`, service `services_apprentissage.py` |
| Paroles | `parole verifier FIL MSG` (vérifiée via le pont de contrôle : le message existe et son auteur est le titulaire) |
| Exploitation | `collecter`, `collecte etat`, `sauvegarder`, `importer apprentissage\|verifier` |

**Une lecture ne change jamais l'état** (lot N4) : toute commande de lecture (`etat`, `a-traiter` avec ou sans `--point`,
`reveil lister`, `message voir|chercher` (avec `--frais` aussi), `contexte *`, `personne chercher|voir`, `dossier voir|lister`,
`mode voir|matrice`, `mandat lister|suggestions`, `registre voir|bilan`, `candidats`, `proposition lister|voir`, `canal lister`, `canal reactifs`,
`compte-rendu envois --lecture`, `parole lister`, `urgence lister`, `auto etat`, `phase voir`, `collecte etat`…) est rejouable
à l'infini : aucune écriture en base. Exceptions voulues, les seules :
- `reveil voir N` : le premier appel écrit « pris en compte » (`pris_en_compte_le`) ;
- `piece lire ID` : télécharge le fichier et écrit `lue_le`. **Mail** : pièce `fileAttachment` du message. **Chat Teams** : fichier
  partagé (pièce `reference`) lu par `GET /me/chats/{chat}/messages/{msg}` → `attachments[].contentUrl` → `GET /shares/u!{lien}/driveItem` →
  `@microsoft.graph.downloadUrl` pré-authentifiée (aucun jeton envoyé), **lecture seule** (droits `Files.Read.All`, `Sites.Read.All`).
  **Images collées** : repérées à la collecte — Teams : `<img …/hostedContents/{id}/$value>` du HTML ; mail : pièces « inline »
  référencées par `cid:` (le listage des pièces d'un mail se déclenche aussi sur un `cid:` du corps : `hasAttachments` ne compte pas les
  pièces « inline ») — enregistrées comme pièces (`piece.genre='image'`, migration 17) **sans contenu téléchargé**, le texte gardant un
  repère « [image 1] » à leur place ; une image Teams se télécharge par `GET /chats/{chat}/messages/{msg}/hostedContents/{id}/$value`
  (jeton du titulaire, `Chat.Read` déjà accordé ; l'extension du fichier vient du type MIME de la réponse). `reveil voir`, `message voir`
  (et le pre-flight) les signalent : « 1 image : `assistant piece lire 812` ». Aucun nouveau droit Microsoft.
  **Mail joint à un mail** : une pièce `itemAttachment` de type message se télécharge en `.eml` (`GET …/attachments/{id}/$value`,
  MIME d'un élément joint ; type de l'élément lu par `$expand=microsoft.graph.itemattachment/item`) ; `piece lire` rend en plus `mail_joint`
  (`expediteur`, `date`, `date_paris`, `objet`, `texte`, `pieces` imbriquées, qui restent dans le `.eml`, sans ligne `piece`). Un événement,
  un contact (« élément joint de type … ») et une référence cloud restent refusés, chacun avec sa phrase. Aucun nouveau droit.
  **Mail déplacé** : un id Graph qui ne répond plus (404 : le mail a changé de dossier, et un mail ancien n'est jamais revu par
  la collecte) fait retrouver le mail par son `internetMessageId` (`GET /me/messages?$filter=…`, lecture seule) ; l'id Graph du message et
  ceux de ses pièces sont mis à jour en base (trace `message_statut`), puis la lecture est refaite une seule fois ; 0 ou plusieurs résultats
  = erreur claire, sans devinette. Même rattrapage pour `message voir --frais` et les pièces d'origine d'un transfert.
  Même dossier `~/.local/state/assistant/pieces` (0700), fichier 0600, jamais écrasé ; 100 Mo au plus ; un dossier ou un élément sans
  fichier est refusé. Un fichier **non partagé avec le titulaire** (403/404 sur le lien) est dit tel quel, sans contournement ;
- `message voir ID --frais` : sur un id Graph périmé seulement, la remise à jour de l'id décrite ci-dessus écrit en base ;
- `compte-rendu envois` **sans** `--lecture` : marque les envois rapportés (avec `--lecture` : lecture pure) ;
- `reveil tire` : écrit la trace de l'échéance (`historique`, `reveil_tire`), rien d'autre ;
- la première ouverture d'une base d'un schéma plus ancien applique les migrations (`PRAGMA user_version`), une fois.

Gestes d'écriture explicites qui remplacent les écritures cachées : `point clore [--point 8h|13h|17h]` (défaut : le point courant)
avance le curseur `point_precedent` et marque rapportés les envois automatiques listés par `a-traiter --point` (lien
`bridge/compte_rendu`), puis rend ce qui a été clos ; `reveil clore N` d'un réveil de motif `point` fait la même chose (une seule
fonction, `clore_point`). Un second `point clore` du même point (jour de Paris + heure, curseur `point_clos`) est sans effet et
le dit (`deja_clos`). **L'expiration d'un mandat** dont `expire_le` est passé est pilotée par le temps : elle s'écrit à la
collecte et à l'envoi seulement ; les lectures (`mode voir|matrice`, `mandat lister|suggestions`, `etat`, `auto etat`, mode
calculé des messages) calculent l'état « expiré » sans l'écrire (`mandat lister` montre `etat: expire`, `expire_calcule: true`).
Preuve : script d'empreinte (lignes, max(id) et hash du contenu de chaque table, `historique` compris) avant/après chaque lecture,
deux tours, sur une copie de la base : 0 écart sur 42 commandes.

**La parole du titulaire** (`--parole "fil N msg M"`) est vérifiée via le pont de contrôle par `bridge lire … --json` (`author.handle`).
Elle ne se vérifie que **depuis une session participante du fil** (la session de l'assistant, participante du fil du titulaire).
`--parole "notes <id>"` (id Graph à 13 chiffres, ou id de la ligne `message`) est la parole prise dans le chat de notes :
vérifiée **en base seulement** (le message existe, canal de type `notes`, `de_titulaire=1`, sans la marque, pas un envoi de
l'application) ; la ligne `parole` porte `canal_fil=0`, `canal_msg=` id de la ligne `message`, `source='notes'`. Pour décider
une proposition posée via le pont de contrôle, elle doit être postérieure à `proposition.cree_le`. Sur `mandat poser|confirmer|revoir|
revoquer`, elle est acceptée mais journalisée (`historique`, champ `parole_notes`), avec un avertissement si le mandat ouvre
`auto` hors du chat de notes. Les règles initiales (défauts de la matrice, mandats) vivent **en base seulement** : plus
d'amorce dans le code ; une base neuve sans règle retombe sur `proposition`/`marquee` (défaut codé, configurable via `[general] marque_defaut = marquee|ninja`), et chaque
règle se pose par `mandat poser` avec la parole du titulaire.

**Limite de `emetteur`** : Graph ne distingue pas l'auteur réel (tout message posté avec le jeton du titulaire est signé le nom du titulaire, agent compris). L'application ne reconnaît que ses propres envois (id Graph dans `envoi`), la marque « 🤖 Assistant » et, en présumé, les écritures listées dans `ecritures.log` ; un agent qui écrit sans trace ni marque reste vu comme `titulaire`.

## Les règles codées (`assistant/noyau/regles.py`, pur)

- **Matrice des modes** : discussion × interlocuteur × sujet → `envoi` (`auto`, `proposition`, `jamais`) et `marque`
  (`marquee` = « 🤖 Assistant » en tête, imposée par le code ; `ninja` = sous le nom du titulaire). Ligne la plus spécifique,
  à égalité la plus prudente. Défaut : `proposition`, `marquee` (configurable via `[general] marque_defaut`). `envoyer --marque` surcharge, tracé ; passer à `ninja`
  quand la matrice dit `marquee` exige une parole du titulaire, et c'est interdit dans le canal automatique.
- **Mandats** : seule façon d'ouvrir `auto`. Cycle `propose → actif → revoqué|expire|refusé`, activation par parole vérifiée,
  pas de fin par défaut, revue mensuelle. Pas de règle fixe qui en fabrique : `mandat suggestions` donne des chiffres.
- **Envoi** : interrupteur général, mode, proposition validée, parole vérifiée (postérieure à la question, au fil du
  titulaire, non réutilisée), mandat actif à parole vérifiée, membres relus à Graph à chaque envoi (un groupe sans
  garde attend les membres confirmés au pre-flight ci-dessous), termes interdits,
  mail (sur proposition validée ou parole du titulaire : à qui il faut ; **jamais en automatique**, voir « Mails » ci-dessous), pièces lues, envoi unique par réservation en base (`envoi`), jamais de rejeu d'un POST.
- **Registre de décision** : une ligne `proposition` par message qui appelle une réponse, même sans action ;
  `reponse_titulaire` et le verdict (`juste`, `a_tort_prudent`, `a_tort_audacieux`) se calculent.
- **Comptes rendus** : phase `adoption` (actuelle) → un compte rendu après chaque envoi automatique et un quotidien ;
  `croisiere` → hebdomadaire. Ils sont portés par les points de 8h/13h/17h.
- **Réveil sur chaque message entrant** (lot N12) : en phase `adoption`
  ET réglage `reveil_message_entrant` = 1, chaque **nouveau** message d'autrui réveille l'assistant (motif `message_entrant`,
  sous `titulaire`, `canal_auto`, `urgent`, au-dessus de `sujet_a_cadrer` et `point` ; un seul réveil par passe, fusion et re-signe
  à 10 min comme les autres ; signe « réveil N : message_entrant », sans contenu). Périmètre (`regles.message_entrant_concerne`) :

  | Canal | Réveille |
  |---|---|
  | Chat 1-à-1 | tout message d'autrui, sauf automate (noreply, notification, newsletter…) ou auteur de nature `machine` |
  | Mail | le titulaire en destinataire direct `to` (ni copie, ni liste), hors automate reconnu et hors `inferenceClassification='other'` |
  | Groupe | le titulaire ou l'assistant y a écrit dans les 120 derniers jours, ou le titulaire y est mentionné nommément (`mentions` de Graph) |
  | Autres (notes, agenda, canaux d'équipe) | non : le chat de notes garde `titulaire` |

  Hors créneau (8h-20h, jours ouvrés), ils n'éveillent rien : le prochain point les liste. Les points ne changent pas, mais
  `a-traiter --point` marque chaque message `deja_signale` (lié à un réveil autre que `point`). Réglage :
  `reveil entrants etat|activer|desactiver --parole « fil N msg M »` ; `phase poser croisiere` le désactive de fait.
- **Le réveil attend le calme** (lot N18 ; cas d'origine : trois messages d'une
  même personne en deux minutes, une proposition sur le premier seul). Règle exacte (`regles.planifier`, `doit_reporter`,
  `rafale`, purs) :
  - les messages candidats d'une discussion (nouveaux de la passe + ceux déjà **reportés**) forment UN groupe ; si le dernier
    message d'autrui de la discussion a **moins de 2 minutes**, le réveil du groupe est **reporté** : rien n'est émis, les messages
    restent `nouveau`, rien n'est perdu (`message.reveil_reporte_le`, `reveil_reporte_info`, migration 14) ;
  - **un seul report** : il n'est jamais prolongé ni renouvelé. Le groupe part dès que la discussion est calme (≥ 2 min) ou que
    le report a **4 minutes** (la passe suivante du timer de 5 min tombe donc toujours après), même si la discussion bouge encore.
    Dans la boucle de conversation (15 s), la même règle se rejoue à chaque tour ;
  - le réveil **regroupe toute la rafale** : tous les messages d'autrui de la discussion depuis la dernière réponse du titulaire ou de
    l'agent (`emetteur` titulaire / assistant / assistant_presume) encore `nouveau` / `a_lire` / `a_repondre`, pas seulement ceux de
    la passe (`reveil_message` les lie tous) ; le motif est le plus prioritaire du groupe ;
  - **exceptions** : le chat de notes du titulaire (réveil `titulaire` immédiat) ; les urgences (`urgent`, `canal_auto`) gardent leur
    priorité de motif mais sont regroupées et reportées de la même façon (décision du titulaire) ; hors créneau, rien ne change.
  La passe rapporte `reportes` ([{canal_id, messages, reporte_le}], sans texte).
- **Mode réactif d'une discussion** (; cas d'origine : un calage express sur Teams, où 2 min de calme sont trop
  longues). `canal reactif CANAL [--minutes N]` pose `canal.reactif_jusqu_a` (UTC) ; tant que cet instant est dans le futur
  (`regles.est_reactif`, pur) :
  - **le report est court-circuité** (`regles.planifier`, clé `etat["reactifs"]` = {canal_id: reactif_jusqu_a}, lue par la
    collecte) : tout message candidat de la discussion — nouveau ou **déjà reporté** — est émis à la passe en cours, avec le
    motif le plus prioritaire et toute sa rafale ; le `detail` du réveil le dit (« mode réactif : N discussion(s) sans attendre
    le calme ») : la rafale peut continuer, `proposer` vise toujours son dernier message ;
  - **le chat est relu comme un chat chaud** (`collecte.chats_a_relire`) : à chaque passe, même si son aperçu n'a pas bougé,
    et à chaque tour de la boucle (15 s). Un message écrit entre deux tours est lu au tour suivant et réveille aussitôt ;
  - **échéance atteinte ou `--retirer`** : retour au comportement normal, sans rien écrire (la collecte ne lit que les
    fenêtres ouvertes) ; `--minutes` prolonge une fenêtre ouverte sans jamais la raccourcir (la fin la plus tardive l'emporte)
    et remplace une fenêtre échue ;
  - **inchangé** : les autres discussions attendent ; le chat de notes (motif `titulaire`) ; hors créneau (rien n'est émis ni
    reporté, le chat n'est pas relu : le mode ne prend effet que dans le créneau, un avertissement le dit à l'activation) ; la
    fusion dans un réveil **ouvert** (pas encore lu par `reveil voir`) et son re-signe à 10 min — la suite y est liée et se lit
    au même `reveil voir` ; un réveil lu, le suivant part dans un réveil neuf, signé aussitôt.
- **La discussion a bougé** (lot N18, indicatif) : `preflight confirmer`, `envoyer` et `reagir` (hors `--simuler`) relisent le canal
  du pre-flight à Graph (`lire_chat`, `lire_conversation` pour un mail ; **lecture seule**) et cherchent les messages d'AUTRUI
  arrivés depuis l'ouverture (reçus après, ou entrés en base après) que l'agent n'a pas déjà vus (`preflight.messages_vus`).
  S'il y en a : refus **`discussion_a_bouge`** (code 3) qui porte leurs **textes entiers** (secrets masqués ; borne de sécurité de
  6 000 caractères par message, signalée), enregistrés comme montrés (`messages_vus`, `relu_le`, `a_reconfirmer`) ; `confirmer`
  ne change alors rien d'autre (état et texte confirmés inchangés). Pour avancer : relancer `preflight confirmer` (mêmes mots ou
  nouveaux) — la nouvelle empreinte remet le pre-flight `confirme` à jour ; `envoyer` / `reagir` refusent tant que le pre-flight
  n'a pas été reconfirmé APRÈS la lecture. C'est un indicatif : l'agent juge, rien d'autre n'est bloqué ; Graph injoignable =
  un avertissement, jamais un blocage ; jamais pour le chat de notes ni un agenda ; `--simuler` relit, rapporte
  (`discussion_a_bouge`) et n'exige ni n'écrit rien. Fonctions pures : `noyau/preflight.py` (`messages_a_montrer`, `decision_bouge`).
- **Membres confirmés au pre-flight** : répondre dans un **chat de groupe existant** (chat de réunion,
  2e message d'une discussion créée par …) n'a aucun membre « attendu » déclarable — aucune commande ne pose
  `attendu=1` et la garde `membres_exacts` ne vaut que pour le Canal automatique (posée à la main à sa mise en
  service). Le pre-flight porte la composition : `preflight ouvrir` (action message ou réaction) relit les membres
  (`GET /chats/{id}/members`, lecture seule) et les **montre** (bloc `membres_discussion` du contexte ; la question du
  titulaire de `proposer` les cite : « Membres de la discussion (relus à l'instant) ») ; `preflight confirmer` les
  relit une dernière fois et stocke dans `contexte` leur **empreinte** — sha256 de la liste triée, casse repliée, un
  membre sans adresse s'écrit « nom (sans adresse) » (`membres_chat` + `empreinte_membres`, colonne JSON existante,
  aucune migration). À l'`envoyer` / `reagir` (membres relus comme toujours) : attendus = membres confirmés + le
  titulaire. Refus : **`membre_inattendu`** (membre apparu depuis la confirmation ; libellé de règle « pre-flight :
  membres confirmés », pas celui de la garde), **`preflight_membres_differents`** (empreinte différente à
  la consommation : composition figée le temps du pre-flight, un ajout OU un départ force à reconfirmer),
  **`membres_non_confirmes`** (pre-flight sans empreinte, p. ex. ouvert  ou membres illisibles :
  rouvrir le pre-flight). Journal `ecritures.log` : type **`teams-groupe`** pour ces discussions (le Canal
  automatique garde `teams-canal-auto`, les chats à deux `teams-chat`). Le canal À garde garde son chemin strict,
  **inchangé**. Fonctions pures : `noyau/preflight.py` (`membres_normalises`, `empreinte_membres`, `membres_confirmes`),
  `noyau/regles.py` (`_refus_membres`) ; test `tests/test_assist_60.py`.
- **`proposer` vise la fin de la rafale** (lot N18) : par défaut la proposition est rattachée au **dernier message de la rafale de
  la même personne** dans la même discussion (la sortie dit « ciblé #X (dernier de la rafale) au lieu de #Y » et liste les
  précédents, qui passent `propose`) ; la question au titulaire cite les messages précédents (id, date de Paris, 200 premiers
  caractères, secrets masqués). `--exact` vise le message demandé (`regles.cible_proposition`).
- **Mode conversation** : un chat où l'échange est en cours est relu toutes les 15 s dans la passe Teams (50 s au plus
  par passe depuis , la passe suivante tombe à la minute), puis repasse au rythme normal après 15 min de silence. Le
  chat de notes du titulaire est **toujours** chaud dans le créneau. Un chat en **mode réactif** est relu de la
  même façon, sans condition d'échange en cours, tant que sa fenêtre est ouverte.

## Teams chaque minute (lot N20)

- **Pourquoi** : avant, une passe complète durait 4 min 30 (la boucle des chats chauds tenait l'exécution) et un message Teams
  d'un chat « froid » attendait la passe suivante (mesuré le 19/10 : écrit à 14h48, capté à 14h50:20).
- **Deux passes** : `collecter --teams` (timer 1 min, `assistant-teams.timer`) lit `/me/chats` (changement d'aperçu), relit les chats
  qui ont bougé, le chat de notes et les chats chauds (15 s, 50 s au plus), puis réveille ; elle n'indexe pas. `collecter` (timer
  5 min) lit les mails et l'agenda, puis indexe (quelques secondes, plus de boucle). Hors créneau : passe Teams limitée au chat de
  notes, **une minute sur cinq** comme avant.
- **Aucun chevauchement, aucun écrasement** : un verrou par passe (`<base>.collecte.lock` mails, `<base>.teams.lock` Teams) ;
  chaque passe n'écrit dans la table des curseurs **que ses sections** (mails+agenda, ou chats+notes), en relisant l'état de la base
  au moment d'écrire (`collecte.fusion_curseurs`) : une passe lente n'écrase jamais l'avancement de l'autre.
- **Mesure** : chaque passe rend `graph` = `{appels, par_statut, http_429, retry_after_max_s, attente_s}` (compteur de
  `connecteurs/m365/graph.py`, sans contenu de message). `assistant collecte etat` liste les passes par `genre` (`teams` ou `mails`).
- **Limitation Microsoft** : une lecture qui reçoit un 429 patiente **une seule fois** si le `Retry-After` ≤ 10 s, sinon ne patiente
  pas ; la boucle des chats chauds s'arrête ; la passe **recule** : 120 s, puis 240, 480, 900 s au plus (jamais sous le
  `Retry-After`), réglages `recul_teams_s` / `recul_teams_jusqua` (idem `mails`), une ligne d'avertissement au journal. Une passe
  réussie remet le recul à zéro. Les écritures (envoi, réaction) gardent leur règle : rejouées sur 429 seulement.
- **Santé** : les échecs consécutifs se comptent par genre ; la passe Teams (une par minute) en exige 5 avant l'alerte `sante`.
- **Chat illisible** : un chat lu hors 403 en échec est noté « chat illisible <ref> » dans les erreurs de la passe ;
  le même chat illisible 5 passes de suite (`SEUIL_CHAT_ILLISIBLE`) déclenche l'alerte `sante` (une par jour au plus). La
  lecture d'un chat ne suit la page suivante que si la page reçue est pleine (`$top` éléments) et entièrement neuve : Graph
  rend parfois un `nextLink` fantôme dont la page répond 500. Un 5xx sur une page **suivante** clôt la lecture sur ce qui est
  déjà lu (avertissement « de plus anciens peuvent manquer ») ; un échec en page 1 reste une erreur de la section.
- `reagir --reaction like|heart|laugh|surprised|sad|angry` : Graph refuse les noms, l'outil les traduit en emoji (👍 ❤️ 😆 😮 😢 😠 ;
  `laugh` à confirmer au réel). Un emoji se passe tel quel.

## Premier message à une personne : chat à deux

Écrire à quelqu'un avec qui le titulaire n'a pas encore de chat à deux (cas du 30/10 : seuls des échanges de groupe). **Mêmes
garde-fous que tout envoi** : matrice (la personne est l'interlocuteur ; sans message d'origine, aucun sujet explicite),
proposition validée ou mandat actif, marque, engagement, interrupteur, pre-flight consommé une fois, réservation avant l'écriture.

- `preflight ouvrir --action message --destinataire P --sujet S --engagement non` **sans `--canal` ni `--message`** (un seul
  destinataire) : si un chat 1-à-1 avec P est connu en base (P seul membre connu hors titulaire, ou autrice d'un message), il est
  **réutilisé** (avertissement) ; sinon un canal **pseudo** est créé en base (type `chat_1a1`, référence `chat-nouveau:<id>`, titre
  « Nouveau chat : P »), et le bloc `nouveau_chat` dit qui sera invité (`compte_id` d'abord ; à défaut l'adresse mail, supposée être son
  compte, avec avertissement ; aucune identité : refus `nouveau_chat_impossible`). **Aucun appel Graph au pre-flight.**
- `proposer --personne P --texte … --jugement … --raison …` : proposition **sans message d'origine** (`message_id` NULL, canal = le
  chat connu ou le pseudo, qui doit exister : le pre-flight le prépare) ; carte « premier message à P ». Puis `proposition decider`,
  `envoyer --proposition ID --preflight PF-N` (`--simuler` montre les appels prévus). Sous mandat seulement :
  `envoyer --personne P --texte … --preflight PF-N`.
- **À l'envoi, chat pseudo** (`connecteur.envoyer_nouveau_chat`) : `POST /chats` oneOnOne (titulaire + P ; Graph rend le chat
  existant s'il y en a déjà un : **jamais de doublon**), le chat rendu doit être `oneOnOne`, membres relus (`GET /chats/{id}/members`) :
  exactement le titulaire et P, sinon **rien ne part** (`membre_inattendu`, réservation libérée) ; puis `POST /chats/{id}/messages`.
  Un échec ou un délai de la création est certain pour le message (rien n'est posté, réservation libérée) ; un délai sur le message est
  incertain (réservation gardée, `envoi resoudre`), et le chat est quand même rattaché. Ensuite le canal pseudo prend l'id réel et le
  nom de P (ou, si ce chat est déjà connu sous un autre canal, l'envoi et la proposition y sont rattachés) ; membres relus enregistrés
  dans `canal_membre` ; la collecte le suit comme tout chat. Un envoi d'issue incertaine dans ce chat bloque tout nouvel envoi (`envoi_incertain`).
- Traces : ligne `envoi` (`message_id` NULL), `ecritures.log` de type `teams-chat` (cible : le nom de P), lien `graph/message`.
- Limites : la matrice n'a pas de sujet (pas de message qualifié) ; `v_registre` n'a pas de `personne_id` pour ces propositions (pas de
  message auteur). Règles pures : `noyau/chat.py` ; service : `services_chat.py`.

## Premier message dans une nouvelle discussion à plusieurs

Ouvrir une **discussion Teams à plusieurs** (chat de groupe, `chatType: group`, sans équipe) avec des personnes choisies et y poster
un premier message au nom du titulaire. **Mêmes garde-fous qu'** : matrice (chaque destinataire est un interlocuteur, le
plus prudent gagne : une personne « marquée » rend tout le message marqué), proposition validée ou mandat, marque, engagement,
interrupteur, pre-flight consommé une fois, réservation avant l'écriture, aucun appel Graph au pre-flight ni au `--simuler`.

- `preflight ouvrir --action message --destinataire A --destinataire B [--titre-discussion "Nom"] --sujet S --engagement non`,
  **sans `--canal` ni `--message`**, 2 destinataires ou plus (le titulaire, toujours membre, est retiré s'il est cité) : canal
  **pseudo** créé en base (type `chat_groupe`, référence `chat-groupe-nouveau:<ids triés>`, titre « Nouvelle discussion : A, B »).
  Le bloc `nouveau_chat` liste **exactement** les membres invités (titulaire, puis chacun par `compte_id`, à défaut son adresse, avec
  avertissement) ; une identité manquante ou ambiguë, ou deux destinataires sur le même compte : refus `nouveau_chat_impossible`.
  Un groupe déjà connu avec exactement ces membres est signalé, **jamais réutilisé** (pour y écrire : `--canal ID`).
  `--titre-discussion` (le `topic` Teams) est lié au pre-flight : l'envoi prend celui-là, jamais un autre.
- `proposer --personne A --personne B --texte|--fichier … --jugement … --raison …`, `proposition decider`, puis
  `envoyer --proposition ID --preflight PF-N` (`--simuler` d'abord : membres, `topic`, appels prévus, `html_teams`, tailles).
  Sous mandat seulement : `envoyer --personne A --personne B --texte … --preflight PF-N`.
- **À l'envoi** (`connecteur.envoyer_nouveau_groupe`) : `POST /chats` group (titulaire et destinataires, tous `owner`, `topic` si
  donné) ; le chat rendu doit être `group` ; membres relus (`GET /chats/{id}/members`) : **exactement** le titulaire et chaque
  destinataire, une fois chacun, personne d'autre (règle pure `noyau.chat.ecart_membres_groupe`), sinon **rien ne part**
  (`membre_inattendu`) ; puis `POST /chats/{id}/messages`.
- ⚠️ **Graph ne réutilise pas un groupe** (contrairement au oneOnOne) : chaque `POST /chats` en crée un nouveau. Donc :
  - création d'issue inconnue (délai, 5xx, réponse sans identifiant) = **incertain** : réservation gardée, aucun rejeu ; vérifier
    Teams (un groupe vide a peut-être été créé), puis `envoi resoudre N --issue non_envoye` ;
  - groupe créé mais **resté sans message** (membres inattendus, membres non relus, message refusé en 4xx) : réservation libérée,
    et le chat est **retenu** sur le canal pseudo (lien `graph/chat_cree`) : le nouvel essai y poste après relecture des membres,
    **sans en créer un autre** (`--simuler` le montre : `chat_deja_cree`) ;
  - délai ou 5xx sur le message : incertain, comme tout envoi (réservation gardée, chat rattaché, `envoi resoudre`).
- Après l'envoi, le canal pseudo prend l'identifiant réel du chat et son titre (le `topic`, sinon les noms) ; les membres relus vont
  dans `canal_membre` (chacun rattaché à sa fiche par `compte_id` ou adresse) ; la collecte le suit comme tout chat de groupe. Traces :
  ligne `envoi` (`message_id` NULL), `ecritures.log` de type `teams-chat` (cible : les noms).
- Service : `services_chat.py` (le même que le chat à deux) ; règles pures : `noyau/chat.py`.

## Réactions relues sur les messages Teams

Cas du 20/10 : le titulaire a réagi « OK » au message d'une personne ; la collecte ne relisait pas les réactions, et l'assistant a
proposé une réponse inutile le 27/10 (proposition 144). Désormais :

- **Lecture** : les messages de chat lus par la collecte portent leurs réactions (`reactions` ajouté au `$select`, aucun appel de
  plus). Une réaction posée sur un message DÉJÀ collecté ne fait pas bouger l'aperçu du chat : la **passe Teams** (dans le créneau)
  relit donc en plus les 10 derniers messages de quelques chats « actifs » (un message d'autrui `nouveau` / `a_lire` /
  `a_repondre` / `propose` reçu depuis `reactions_jours` = 14 jours) : `reactions_par_passe` = 2 appels au plus par passe, chaque
  chat au plus toutes les `reactions_intervalle_min` = 10 min (jamais relu d'abord, puis le plus anciennement relu ; curseurs
  `curseur` système `reactions`) ; arrêt au premier 429 (la passe recule comme avant), une erreur n'interrompt jamais la passe.
  Mesuré sur une copie de la base le 02/11 : 11 chats actifs, chacun relu toutes les 6 min environ, 2 appels de plus par passe.
- **Base** : table `message_reaction` (migration 16) : message × auteur (`compte_id`) × réaction, `emetteur` `titulaire` (compte du
  titulaire, à la main), `assistant` (compte du titulaire, sur un message où l'application a posé une réaction par `reagir`) ou
  `autrui` ; `retiree_le` quand la réaction n'est plus lue.
- **Effet** : une réaction du TITULAIRE (`emetteur` titulaire) sur un message d'autrui encore actif le **clôt** (`message_statut` `clos`,
  par `code`, raison « pris en compte : réaction 👍 du titulaire sur le message #N »), avec les messages actifs de la même rafale
  du même auteur qui le précèdent ; un message clos à la passe même ne réveille pas. Rien n'est rouvert si la réaction est retirée.
  Un message `propose` n'est pas clos (sa proposition reste au titulaire).
- **Lecture par l'agent** : `message voir` rend `reactions` ; `proposer` refuse `reaction_du_titulaire` (« pris en compte, une
  réponse est-elle utile ? ») sauf `--malgre-reaction` ; `preflight ouvrir --message` ajoute l'alerte `reaction_du_titulaire`
  (attention). Règles pures : `noyau/reactions.py`.

## Mise en forme d'un message Teams

- Teams rend le **même Markdown simple que les mails** : `**gras**`, `*italique*`, listes `- `, `[texte](https://…)` (http, https, mailto
  seulement), un retour à la ligne par ligne, une ligne vide = une ligne d'espace. Tout est échappé : aucun HTML libre ne passe.
- **Depuis ** (messages longs mis en forme) : titres `#`, `##`, `###` (`<h1>`..`<h3>` ; `####` et plus en `<h3>`), tableaux
  (`| a | b |` suivi de `|---|---|` : `<table>`, première ligne en en-tête), citations `> ` (leur contenu converti de même, titres
  compris), filet `---` (`<hr>`), listes imbriquées (2 espaces par niveau). Ces blocs absorbent les lignes vides qui les touchent.
  Rendu Teams de ces balises **non encore constaté au réel** (à la première recette).
- **Ce qui reste du texte** : les listes numérotées `1.`, le code. Pas d'interligne en trop autour d'une liste ou d'un bloc.
- **Taille** : Teams refuse un message au-delà d'**environ 28 Ko** (limite approximative, tout le corps HTML compte : « Request Entity
  Too Large »). L'outil mesure le HTML qui partira (`taille_html_octets`, marque comprise) : au-delà de 28 000 octets, refus
  `message_trop_long` dès `preflight confirmer` et à `envoyer` (rien n'est tronqué : découper en plusieurs messages) ; au-delà de
  24 000, un avertissement. Mesuré le 16/11 : un texte de 17 335 octets (titres, 3 tableaux, listes imbriquées) fait 21 067 octets
  de HTML marqué.
- **Voir avant d'envoyer** : `preflight confirmer` rend `html_teams` et `envoyer --simuler` rend `html_teams` (le HTML exact, marque comprise).

## Mails (lot N19)

**Règle** : sur proposition validée par le titulaire (ou sa parole vérifiée) **l'outil écrit à qui il faut** ;
seul le **mode automatique** garde ses limites (aucun mandat n'ouvre l'envoi automatique d'un mail : la matrice dit `jamais`
pour un mail non validé, et un mode `auto` est refusé `mail_auto_interdit`). L'ancien `envoyer --objet` (mail au titulaire seul) continue
de marcher pour le titulaire ; pour tout autre destinataire il renvoie `mail_hors_titulaire` et oriente vers `assistant mail …`.

| Opération | Appel Graph (par la `autorisation` du pre-flight) |
|---|---|
| `transferer` (mail reçu + texte d'introduction, pièces d'origine reprises par Graph) | `POST /me/messages/{id}/createForward` -> `POST /me/messages/{brouillon}/attachments` (pièces locales) -> relecture -> `POST …/send` |
| `repondre` (destinataires explicites, copie, objet modifiable) | `POST /me/messages/{id}/createReply` (jamais `createReplyAll`) -> pièces -> relecture -> `send` |
| `creer` (nouveau mail) | `POST /me/messages` (brouillon HTML) -> pièces -> relecture -> `send` |

**Prudence extrême sur les destinataires** :
- seuls les `to` / `cc` **déclarés au pre-flight** reçoivent le mail ; ceux du mail d'origine ne sont JAMAIS repris ; `toRecipients`,
  `ccRecipients` ET `bccRecipients` sont posés explicitement (`bcc` toujours vide) ; une réponse sans `--to` va à l'expéditeur
  d'origine seul ; l'adresse du titulaire n'est jamais ajoutée en copie ;
- `--to` / `--cc` : une adresse, ou une personne (son identité mail ; sans adresse connue c'est une erreur, jamais devinée) ;
- le pre-flight affiche la liste EXACTE (`mail.partiront_a`) ; un destinataire **hors du domaine du titulaire** est un avertissement
  (`AVERTISSEMENTS_DESTINATAIRES`), pas un blocage ; la liste noire `[mail] jamais_ecrire` (assistant.ini, adresses ou domaines,
  vide par défaut) est un refus dur (`destinataire_interdit`) au pre-flight, à la confirmation, à l'envoi et dans le connecteur ;
- **le brouillon Graph est relu avant `send`** (destinataires, puis pièces) et comparé à la déclaration (adresses normalisées, casse
  ignorée) : tout écart (en trop, en moins, copie cachée) ou relecture impossible = AUCUN envoi, brouillon supprimé, réservation
  libérée, refus `destinataires_ecart` (les deux listes) ou `pieces_ecart`.

**Liaison à la confirmation** : `preflight confirmer` lie le texte, l'objet (`--objet`, modifiable y compris sur une réponse),
les listes to/cc et les pièces (nom, taille, sha256 relu à cet instant) ; changer l'un d'eux ensuite est refusé
(`preflight_texte_different`, `preflight_objet_different`, `preflight_destinataires_differents`, `preflight_pieces_differentes`, y compris
un fichier dont le contenu change à chemin identique). Texte en **Markdown simple** (paragraphes, listes `- `, `**gras**`, `*italique*`,
`[texte](http…)`), converti en HTML échappé (`<script>` neutralisé, seuls http, https et mailto font un lien). **Marque : jamais sur un mail** : le mode est toujours `ninja`, quelle que soit la règle ou le mandat ; la marque « 🤖 Assistant »
ne vaut que pour Teams. Seule la marque change, le mode d'envoi reste celui de la matrice ; `marque_calculee` le dit.

**Pièces jointes** (`--joindre`, répétable ;) : fichier régulier existant (ni lien symbolique, ni répertoire). Jusqu'à 3 Mo,
`fileAttachment` en un POST ; **au-delà, session d'envoi Graph** comme Outlook (`createUploadSession` sur le brouillon, puis `PUT` de
morceaux de ~3,9 Mo vers l'`uploadUrl`, sans jeton, sans reprise : un échec supprime le brouillon, rien ne part). Limites : 150 Mo par
pièce (Graph) et 150 Mo au total, au-delà refus « à joindre à la main » ; **avertissement** (pas un refus) au pre-flight et à `--simuler`
(`avertissement_pieces`) au-delà de 20 Mo au total, car la limite d'envoi du tenant (souvent 25 à 35 Mo) ou la boîte du destinataire peut
refuser le mail. Garde-fous inchangés : sha256 lié à la confirmation, brouillon relu (noms, tailles) avant l'envoi, aucun envoi sur écart ;
refus dur
`piece_interdite` sous `~/.config`, `~/.ssh`, `~/.gnupg`, `~/.local/state/m365*`, `~/.local/state/assistant`, pour un nom évoquant un secret
(`token`, `.env`, `id_rsa`, `*.key`, `*.pem`, `credentials`…) et pour les extensions de `[mail] extensions_interdites` (exécutables). Une archive
chiffrée n'est pas détectée.

**Autorisation et envoi unique** : `--proposition ID` (décidée par le titulaire) OU `--parole "fil N msg M"` / `"notes ID"` (vérifiée, au fil du titulaire,
jamais réutilisée pour un autre mail). Réservation en base AVANT l'écriture (`envoi.type='mail'`, `cle_mail` : opération, message,
destinataires ; index unique tant que l'envoi n'est pas résolu) : un échec CERTAIN avant `send` la libère (brouillon supprimé) ; un échec ou
délai sur `send` est INCERTAIN (brouillon conservé, réservation bloquante : `envoi incertains` / `envoi resoudre`, après vérification dans Outlook).
Traces : ligne `envoi`, statut `envoye` du message d'origine, `ecritures.log` (`mail-transfert`, `mail-reponse`, `mail-nouveau`, sans contenu).
`--simuler` n'écrit rien : opération, destinataires, alertes de domaine, objet final, corps HTML, pièces locales et d'origine, brouillon attendu,
comparaison attendue, appels Graph prévus et refus.

## Rattrapage historique et inventaire (lot N9)

Décision du titulaire : un **inventaire complet** de ses interlocuteurs ; l'assistant ne choisit plus seul qui est important.

- `assistant collecte historique` verse en base 120 jours (`--jours`) de messages Teams (1-à-1, groupes, réunions) et de mails
  **reçus** (`/me/messages`, tous dossiers) et **envoyés** (`/me/mailFolders/sentitems/messages`), **en lecture seule** de
  Microsoft 365 (que des GET). Chaque message est `clos` (raison « historique »), avec `emetteur` décidé comme à la collecte
  (`ecritures.log`, `envoi`), texte complet, liens, et **jamais de réveil** ni de ligne `passe`. Les inconnus sont créés
  « à qualifier » avec leurs identités par les règles de rattachement de la collecte (jamais par le nom seul pour une adresse
  externe : un homonyme à l'adresse inconnue devient donc une personne distincte, à fusionner à la main). **Le titulaire n'est
  jamais reconnu par son nom** (id AAD de `/me`, adresses du compte, `personne.est_titulaire`) : un homonyme (un parent du
  même nom) est un interlocuteur.
- **Reprenable, rejouable, borné** : un curseur par source dans `curseur` (système `historique`, clés `chat:<ref>`,
  `mails:recus`, `mails:envoyes`), écrit dans la même transaction que la page qu'il décrit ; insertion idempotente
  (`ref_message` UNIQUE). `--reprendre` repart des curseurs (sans lui : on repart du haut, rien n'est dupliqué) ;
  `--budget-secondes N` s'arrête proprement entre deux appels (`arret: budget`, `termine: false`) ; un 429 déjà rejoué par la
  couche Graph (`Retry-After`) est retenté une fois après 30 s, puis l'exécution s'arrête (`arret: limite_429`) ; un chat en
  403 est compté à part (`illisibles_403`, curseur `illisible`) et un échec sur un chat n'arrête pas les autres ; une pause de
  0,25 s sépare deux appels (lancer sous `nice`). Les chats dont le dernier message est antérieur à la fenêtre ne sont pas lus
  (`hors_fenetre`). Ordre : chats (les plus récents d'abord), puis mails. `--a-sec` lit et compte sans rien écrire.
  `--etat` rend les sources par état. Sortie JSON : **des comptes seulement** ; `--progression` ajoute une ligne de comptes
  sur stderr toutes les 30 s (arrière-plan : `nice -n 10 assistant collecte historique --reprendre --budget-secondes 3000 --progression --json`).
  Verrou propre (`<base>.historique.lock`) : un seul rattrapage à la fois, sans bloquer la collecte de 5 minutes.
- **Destinataires** : les mails (reçus et envoyés, y compris à la collecte courante, champ `destinataires` du format normalisé)
  enregistrent leurs destinataires `to` / `cc` dans `message_destinataire` ; pour un mail **du titulaire**, les destinataires
  inconnus sont créés « à qualifier » (pas pour un mail reçu : on ne crée pas une personne par adresse en copie). Pour un chat,
  le destinataire se déduit de `canal_membre` (1-à-1 : l'autre membre ; groupe : les membres, comptés à part en `envoye_groupes`).
  Pièces des mails : `a_pieces` seulement (pas d'appel par mail), sans lignes `piece` (images collées comprises) ;
  les images collées des chats relus, elles, s'enregistrent comme à la collecte.
- **`personne inventaire`** : les messages `assistant` / `assistant_presume` ne comptent pas comme du titulaire. `fiche` = a des faits
  en cours ou une confiance déjà qualifiée ; `style` = `style resoudre` (`valide` / `non_validee` / `aucun`), `style_propre` =
  la ligne validée porte sur cette personne ou un de ses groupes (un style par défaut valable pour tous ne suffit pas : statut
  `style_non_valide`) ; `presente_au_titulaire` = une décision, un style validé, une confiance dite par le titulaire, une réponse du titulaire
  à une proposition ou une parole le concerne (sinon `jamais présentée`).
- **`derniere_interaction`** (`v_derniere_interaction`, pre-flight, `personne voir`) : la vue compte les messages **dont la
  personne est l'auteur**, chats compris (vérifié), mais l'amorçage n'a versé que le DERNIER message de chaque chat : tant que le
  rattrapage n'a pas tourné, la dernière interaction est sous-estimée (au mieux le dernier message du chat) ; et un message du
  titulaire à la personne ne compte pas comme une interaction (il n'est pas de la personne).

## La base

`~/.local/state/assistant/assistant.db` (SQLite, WAL, **0600**, hors dépôt) : 45 tables, historisées (`historique`,
versions `valide_du/valide_au`, journaux d'états), FTS5 sur les messages ; schéma et migrations dans
`assistant/noyau/schema.py`. `importer apprentissage|verifier` reprend les fiches Markdown d'un ancien dossier `apprentissage/`
(format propre au poste d'origine, sans objet pour un nouveau titulaire). La mémoire se tient par la CLI. Le texte des messages est gardé sans limite de durée (Q8).
Config sans secret : `~/.config/assistant/assistant.ini` (défauts dans `assistant/config.py`). Secrets Microsoft : inchangés,
`~/.config/m365/`. **Aucun défaut n'est propre à un titulaire** : `[bridge] adresse_assistant`, `fil_reveil`,
`fil_titulaire` (fil du titulaire : paroles, questions) et `auteur_titulaire` (son handle un pont de contrôle (`ChannelBridge`)) se posent dans `assistant.ini` ;
absents, le signe de réveil n'est pas lancé et ce qui en a besoin (parole, question, compte rendu) est refusé
(`config.exiger`, code 2). `session` reste vide : découverte par rôle. Ces réglages `[bridge]` ne sont exigés qu'en
`[notification] mode = bridge` (le défaut ; voir ci-dessous). Config effective, sans base ni réseau :
`python3 -c 'from assistant import config; c = config.charger(); c.write(__import__("sys").stdout)'`.

## Notification : avec ou sans pont de contrôle

Par où l'assistant prévient l'agent (réveil) et le titulaire (carte d'une proposition, compte rendu d'un envoi
automatique) : `assistant/notification.py`, réglé dans `assistant.ini`.

```ini
[notification]
mode = bridge            ; bridge (défaut) | notes | commande
commande_reveil =       ; mode commande : programme et arguments, découpés comme un shell mais SANS shell
delai_s = 30            ; mode commande : délai maximum de la commande de réveil
plafond_heure = 20      ; modes notes et commande : écritures au plus par heure dans le chat de notes
```

| Geste | `bridge` (défaut, inchangé) | `notes` | `commande` |
|---|---|---|---|
| Réveil de l'agent (collecte) | `bridge signe` | une ligne « 🤖 Assistant » dans le chat de notes | `commande_reveil … "<ligne de réveil>"` |
| Carte d'une proposition (`proposer`) | le pont de contrôle (`ask`) au fil du titulaire | la carte (texte exact, message visé, options) dans le chat de notes | comme `notes` |
| Compte rendu d'un envoi automatique | `bridge ecrire` au fil du titulaire | dans le chat de notes | comme `notes` |
| Parole du titulaire | « fil N msg M » ou « notes <id> » | « notes <id> » seulement ; « fil N msg M » refusé (`parole_hors_mode`) | comme `notes` |
| `router`, `depot …`, `routage couverture`, `sujet depot` | inchangés | refus explicite (`sans_pont`) | comme `notes` |
| Réglages `[bridge]` | exigés | non exigés | non exigés |

En mode `bridge`, le code appelle exactement ce qu'il appelait avant (même module, mêmes commandes) ; la porte du chat de
notes y est inatteignable (`tests/test_notification.py`). Sans pont de contrôle, une proposition se décide par une parole du chat de
notes **postérieure** à la carte ; le titulaire répond dans son chat de notes, ce qui réveille l'agent (motif `titulaire`).
Le mode `commande` exige `[collecte] chats_notes` pour les cartes et comptes rendus ; la commande de réveil reçoit la ligne
(« réveil N : motif », 200 caractères au plus) en dernier argument, sa sortie est notée dans `reveil.notify_detail`.

**La seule écriture que le code fait seul** (sans agent) : `notification.ecrire_notes`, dans les modes sans pont de contrôle. Elle
est sûre parce que :
- **un seul canal, celui de soi-même** : le chat de notes du titulaire (type `notes`, référence exacte, la première de
  `[collecte] chats_notes`), qu'il est seul à lire ; aucun autre canal n'est atteignable ;
- **toujours marquée « 🤖 Assistant »** : c'est aussi la garde anti-boucle, la collecte relit ce message comme l'assistant
  (ni parole, ni réveil `titulaire`), doublée par l'id Graph gardé dans `envoi` ;
- **même chemin que tout envoi** : pre-flight créé et confirmé par le code (`par='code'`, engagement `non`, consommé
  aussitôt), autorisation exigée par le connecteur, `ecritures.log` (« notification … (code) ; PF-N »), ligne `envoi`
  (mode `auto`, sans message ni proposition ; hors des comptes rendus, comme tout le chat de notes) ;
- **interrupteur** : `assistant auto suspendre` l'arrête ; rien ne part et le retour est tracé (`reveil.notify_detail`) ;
- **plafond** (`plafond_heure`, 20 par défaut) : au-delà, la notification est retenue (retour « retenu : plafond… »,
  le réveil reste en base et sera re-signé) ; la notification suivante dit en une ligne de tête combien sont retenues.
Un échec certain (refus 4xx) annule le pre-flight et ne garde rien ; un échec incertain garde la réservation
(`envoi resoudre`), comme pour tout envoi.

**Sauvegarde** : copie cohérente quotidienne (API backup de SQLite) vers `~/.local/state/assistant/sauvegardes/` à 01:30 UTC
(`assistant-sauvegarde.timer`, 5 copies gardées), à faire reprendre par la sauvegarde du poste (sur le poste
d'origine : restic, vers 02:03 UTC).

## Carte du code

```
assistant/noyau/      schema.py (migrations)  depot.py (seul chemin d'écriture)  regles.py, temps.py, noms.py, routage.py (purs)
assistant/connecteurs/        base.py (contrat, exceptions)  registre.py (le connecteur actif)
assistant/connecteurs/m365/   auth, connexion, graph, analyse (pur), connecteur (collecter, lire, envoyer_*)
assistant/connecteurs/gmail/  auth, connexion (OAuth PKCE), api, analyse (pur), connecteur (mails seuls)
assistant/noyau/texte.py       Markdown -> HTML et marque des blocs, partagés cœur / connecteurs (pur)
assistant/noyau/preflight.py   règles du pre-flight (pur) : empreinte, expiration, refus à la consommation, alertes, audit, « la discussion a bougé »
assistant/            cli.py  collecte.py  historique.py  pont.py  notification.py  paroles.py  importer.py  sauvegarde.py
                      services_etat|memoire|regles|envoi|reaction|style|preflight|accueil|routage|collecte|inventaire|agenda|import.py (les commandes)
assistant/noyau/echanges.py    sélection, sens, fenêtre de réponse, troncature des échanges d'une personne (pur) ; services_echanges.py
assistant/noyau/inventaire.py   agrégation de l'inventaire (pur)
assistant/noyau/agenda.py      conflits, décisions, engagement, texte canonique, alertes de l'agenda (pur)
assistant/noyau/mail.py        destinataires exacts, liste noire, comparaison du brouillon, pièces, liaison à la confirmation, contrôle d'un mail (pur, lot N19)
assistant/services_mail.py     `mail transferer|repondre|creer` (réservation, brouillon relu, trace) ; pre-flight de mail via `services_preflight`
bin/assistant         enveloppe (lien dans ~/.local/bin)       systemd/   unités user + installer.sh
tests/                tests purs (python3 -m unittest discover -s tests)
```

## Connecteurs

Microsoft 365 est le **premier connecteur**, pas le cœur. Hors de `connecteurs/<nom>/`, aucun module n'en importe un : tout passe
par `connecteurs/registre.py`.

- **Choisir** : `[connecteur] module` dans `assistant.ini` (défaut `m365`) : un nom connu, ou le chemin d'un module qui tient le
  contrat (`connecteurs/base.py`) et porte son `NOM`. Un seul connecteur est actif à la fois.
- **Nom** : `NOM` est la valeur de `canal.systeme`, `identite.systeme`, `lien.systeme` et `curseur.systeme`.
- **Identifiants neutres** (migration 21) : `ref_message`, `ref_conversation`, `ref_evenement`, `ref_piece`,
  `modifie_source_le`, `compte_id`. Pour UNE version (`compat.py`) : les sorties `--json` les rendent AUSSI sous leur ancien nom
  (`graph_message_id`, `aad_id`…), et les anciennes options (`--lire-graph`, `--graph-message-id`, `lien … graph`) restent acceptées.
  Les **valeurs** sont les nouvelles (type d'identité `compte_id`, système `m365`).
- **Canaux de parole** (`paroles.enregistrer_canal_parole`) : un pont de contrôle (`ChannelBridge`) (« fil N msg M ») reste le défaut ; tout autre canal désigne
  un message du titulaire déjà en base (le chat de notes, `notes <id>`, est le premier).
- **Gmail** (`module = gmail`) : second connecteur, mails seuls, sur une instance à part (sa configuration et sa
  base) ; mode brouillon par défaut (rien ne part tant que `ENVOI=direct` n'est pas posé). Activation et limites :
  `docs/CONNECTEUR_GMAIL.md`. Jamais vérifié sur un compte réel.
- **Commandes ajoutées** : `mail … --brouillon` (brouillon relu, non envoyé ; mêmes pre-flight et parole ; connecteur qui le
  propose), `mail chercher` (recherche à la source, Gmail), `mail fil --message ID` (fil lu à la source ; avec Microsoft 365
  c'est une lecture Graph).
- **Pas encore fait** : plusieurs connecteurs actifs dans une même instance ; unicité de `ref_message` et
  `ref_evenement` par système ; messages et aides de la CLI qui nomment encore Teams, Outlook ou Graph.

## Exploitation

- Installer : `bin/assistant` lié dans `~/.local/bin/assistant` ; `systemd/installer.sh` copie les unités (n'active rien) ;
  activer : `systemctl --user enable --now assistant-collecte.timer assistant-teams.timer assistant-sauvegarde.timer`.
- Premier passage : `assistant collecte amorcer` (messages existants marqués `clos`, aucun réveil).
- Voir ce qui tourne : `systemctl --user list-timers 'assistant-*'`, `journalctl --user -u assistant-collecte -u assistant-teams`, `assistant etat`.
- **Arrêt** : `systemctl --user disable --now assistant-collecte.timer assistant-teams.timer` (sur le poste d'origine, les
  anciens `m365-watch/` et `m365/m365.py`, hors paquet, restent dans le dépôt pour le retour arrière).
- Tests : purs et instantanés ; le SQL se prouve sur une copie de la base et à la recette.
- **Mac et Windows** : chemins par système, verrou, planification (launchd, Planificateur de tâches),
  connexion `assistant connexion` (device code) et ce qui reste à vérifier sur un vrai poste : `docs/PLATEFORMES.md`.

## Limites connues

- **Pre-flight : limite honnête**. Le pre-flight ferme les chemins de l'application et du connecteur ; il ne peut pas
  empêcher un agent qui appellerait Graph à la main avec le jeton (`~/.config/m365/token.json`) : ce contournement échappe à
  tout. La parade est la règle de rôle (guide : toute écriture passe par le pre-flight) et l'audit : `ecritures.log` ne compte
  que les envois de l'application ; `assistant etat` (`audit_ecritures`) compare ses lignes des dernières 24 h au nombre
  d'`envoi` réels et avertit d'un écart (ancienne commande, trace manquante). Un appel Graph à la main sans trace ne se voit
  pas dans cet audit. Le sceau de l'`autorisation` du connecteur est une défense en profondeur, pas une barrière contre un
  script qui importerait le module. Les destinataires ne se vérifient que s'ils sont identifiés en base (message ou membres du
  canal) ; sinon le canal exact fait foi.

- Canaux d'équipe Teams : 403 sur ce tenant, non couverts (signalé dans `etat`).
- Transcriptions de réunion : désactivées par le tenant. Images collées d' : jamais rattrapées
  automatiquement (`collecte historique` enregistre celles des CHATS qu'il relit — même analyse —, pas celles des
  mails, dont les pièces ne sont pas listées) ; relire le message dans Teams ou Outlook à la main.
- Un urgent arrivé hors créneau (nuit, week-end) ne réveille qu'au premier point suivant (seul un message du titulaire dans son
  chat de notes réveille hors créneau, au rythme de la passe Teams hors créneau : 5 min).
- **Mode réactif** : il n'avance que le réveil d'une discussion. Un mail reste lu à la passe de 5 min ; un canal
  d'équipe n'est pas collecté (403). Hors créneau, sans effet — la fenêtre dure 2 h au plus, elle est échue à la réouverture.
  Un réveil laissé ouvert (non lu) absorbe la suite sans re-signer avant 10 min (règle commune à tous les motifs) : dans un
  échange rapide, lire chaque réveil dès qu'il arrive (`reveil voir N`), le suivant part alors dans un réveil neuf.
- Le chat de notes n'est pas un `ChatThread` Graph (`/members` répond 400) : son contrôle d'envoi passe par l'identifiant
  exact `N:notes`. Un message qu'une seule personne peut écrire (le titulaire) ne distingue pas l'auteur : la marque en tête fait foi.
- Les identifiants de message du canal de contrôle des questions posées par `proposer` dépendent du format JSON d'le pont de contrôle (`ask`).

## Agenda (lot N10)

**Au-delà des 14 jours de la collecte (lot N22)** : un événement absent de la base, ou qui commence après la fenêtre de la
collecte et n'a pas été lu depuis 5 minutes, est **lu à la demande dans Graph** (lecture seule : `GET /me/events/{id}`, repli sur
`iCalUId`, plus les événements de son jour pour que les conflits soient évalués) puis versé en base, **sans rien signaler** (ni message
ni réveil). Cela vaut pour `preflight ouvrir --action agenda --evenement E`, `agenda repondre|modifier|supprimer`, `agenda decision`,
`agenda bloc lier|retirer|proposer-retrait` : mêmes contrôles ensuite (engagement, décisions du titulaire, conflits, relecture). Un
avertissement le dit. Les événements lointains ne déplacent pas l'ancre de lecture de la collecte (sinon tout l'agenda de la fenêtre
paraîtrait disparu) et restent « vivants » (leur disparition ne se voit pas ; ils sont relus avant toute écriture). Le rythme de la
collecte ne change pas. `agenda lister --lire-source` retrouve un id sans appel direct à Graph.

Demande du titulaire : « tout ce qu'on met en place pour les messages, il faut aussi que tu aies les mêmes choses
côté outils pour les agendas ». Cas vécus le 16/10 : un conflit à 16h tranché à l'oral et tracé nulle part ; une réponse volontairement
non envoyée à une invitation où le client est présent ; un bloc posé par l'assistant en attendant l'invitation officielle (risque de doublon).

- **Ce que la base sait de chaque événement** (migration 10, remplie par la collecte, mise à jour *silencieuse* : aucun réveil) :
  `reponse_titulaire` (`none|organizer|tentativelyAccepted|accepted|declined|notResponded`), `est_organisateur`, `montre_comme` (showAs),
  `toute_journee`, `type_evenement`, `bloc`, `vu_le` ; participants avec `role` (`requis|facultatif|ressource`) et `reponse`. La signature qui pilote
  les réveils (`signature`) est inchangée ; `signature_agenda` couvre les nouveaux champs. Un changement que le titulaire ou l'application vient de faire
  lui-même (organisateur, bloc, écriture de moins de 15 min : curseur `agenda/ecrit:<id>`) n'est pas une « nouvelle ». Les adresses du titulaire sont
  gardées en réglage (`adresses_titulaire`, posées par la collecte) pour le reconnaître parmi les participants sans appel Graph.
- **Conflits** (`agenda conflits`, `lister --conflits`, point de 8h) : chevauchement strict entre événements qui comptent, soit non annulés, non
  déclinés par le titulaire, `showAs` ni `free` ni `workingElsewhere` ; un tout-jour ne compte que s'il bloque (`busy`, `oof` : congés, absence), ramené à
  minuit-minuit heure de Paris (jour de 23 h ou 25 h au changement d'heure) ; un bloc relié à son invitation ne fait pas conflit. Un événement
  **disparu** de l'agenda (supprimé côté Microsoft 365 : la collecte ne supprime rien) est écarté si, à la dernière lecture de l'agenda, il n'a pas été
  revu (`vu_le`). La collecte ne lit l'agenda qu'en journée ouvrée, 14 jours devant : les commandes le disent.
- **Décisions du titulaire** (`agenda decision`, table versionnée `reunion_decision`) : `j_y_vais`, `je_n_y_vais_pas_sans_repondre`, `je_decline`,
  `je_delegue`, `a_decider`, `provisoire`, avec raison, source et historique complet. Clé = la série (`ical_uid`) par défaut, l'occurrence
  (`--serie` pour toute la série d'une occurrence). `dit_titulaire` exige une parole vérifiée (défaut quand `--parole` est donnée) ; une note de
  l'assistant (`--source assistant`) est informative et **ne remplace jamais** une décision dite par le titulaire. `agenda conflits` indique pour
  chaque conflit s'il est tranché par le titulaire.
- **Invitations sans réponse** (`agenda en-attente`) : organisateur, personnes présentes marquées « direction » (catégorie, fait
  `posture_direction`, sinon fonction) ou « client » (faits `lien_titulaire`, `relation`, `fonction`, `organisation`), conflits, décision, bloc lié. Les
  participants d'un événement ne sont pas rattachés à la collecte : on les retrouve à la lecture (adresse du titulaire, identité mail, puis nom exact,
  signalé « par le nom ») ; ce sont des indices, pas des preuves.
- **Blocs** : `agenda creer` pose un bloc (objet marqué `[Bloc assistant]`, **sans invité** : créer ne convoque personne). `agenda bloc lier BLOC
  INVITATION` le relie à l'invitation officielle qui le remplace (table `agenda_lien`, `propose` ou `confirme` avec parole) : `agenda blocs` le
  rend « à proposer au retrait » (`proposer-retrait` note que le titulaire a été sollicité ; `bloc retirer` passe par le pre-flight) ; un bloc sans lien
  liste les invitations candidates (recouvrement). L'appli ne retire jamais un bloc d'elle-même.
- **Bloc privé et journée entière** : `agenda creer` (et `modifier`) acceptent `--prive` (Graph
  `sensitivity: private` : un tiers qui voit l'agenda n'en lit pas le titre) et `--journee AAAA-MM-JJ[..AAAA-MM-JJ]` (`isAllDay: true`, derniers jours
  INCLUS, début et fin à minuit de Paris, fin exclusive = lendemain du dernier jour, fuseau « Romance Standard Time » ; remplace `--debut` et `--fin`,
  qui restent refusés avec `--journee`). `preflight ouvrir --action agenda --operation creer --prive --journee …` les déclare (bloc `declare` du
  contexte) ; ils entrent dans le texte canonique lié par sha256 (changer l'un change l'empreinte), et `agenda creer --simuler` montre le corps Graph
  exact (`sensitivity`, `isAllDay`). Le calcul d'engagement de `creer` ne change pas ; un tout-jour libre ne compte pas comme conflit
  (`--montre-comme free` pour une simple note sans bloquer l'agenda). **À vérifier au réel** : le nom de fuseau et l'acceptation de `isAllDay` par Graph.
- **Réunion avec invités** (; demande du titulaire : « j'aimerais même être capable d'inviter du monde ») :
  `agenda reunion`, une opération **distincte du bloc** (`agenda creer` reste un bloc sans invité, et refuse `--invite`). Elle crée une vraie
  réunion (`POST /me/events`) dont Microsoft envoie l'invitation à chacun :
  - **participants explicites**, comme les destinataires d'un mail (lot N19) : `--invite` (requis) et `--facultatif`, répétables, chacun une
    adresse ou une personne de la base (id, slug, nom exact : son adresse connue, **jamais devinée** ; plusieurs adresses = erreur). Jamais
    déduits ; le titulaire n'est jamais invité à sa propre réunion (retiré, signalé) ; requis l'emporte sur facultatif ; au moins un invité ;
  - **lien Teams** par défaut (`isOnlineMeeting: true`, `onlineMeetingProvider: teamsForBusiness`), `--sans-teams` pour une réunion en
    présentiel (`--lieu`) ; **objet sans marque** (des tiers le voient : un objet marqué `[Bloc assistant]` est refusé) ; `--corps` en Markdown
    simple rendu en HTML échappé (Microsoft ajoute le bloc « Rejoindre » à la suite) ; `--journee` et `--prive` restent des options de bloc ;
  - **pre-flight** : `preflight ouvrir --action agenda --operation reunion --invite … [--facultatif …] [--debut --fin] --engagement oui` rend la
    liste EXACTE des invités (adresse, rôle, nom connu, `hors_domaine`), les alertes `convocation` et `invites_hors_domaine` (**avertissement à
    confirmer, jamais un blocage** ; domaines = ceux des adresses du titulaire, réglage `adresses_titulaire` puis sa fiche, sans appel Graph), les
    présents marqués direction / client et les conflits que la réunion créerait. `agenda confirmer PF-N --sujet --debut --fin --invite …
    [--corps --lieu --sans-teams]` redonne les invités, qui doivent être **exactement** ceux déclarés (sinon : nouveau pre-flight), et lie par
    sha256 le texte canonique (objet, horaires, corps, lieu, Teams, invités triés : l'ordre des options ne change rien) ; elle rend le bloc
    `reunion` à relire (objet, horaire de Paris, participants, corps, lien Teams). `agenda reunion … --preflight PF-N --parole …` le recalcule ;
  - **engagement** : créer une réunion **engage toujours** le titulaire (elle convoque en son nom) : même règle que `agenda creer`, `--engagement
    oui` refusé sans mandat qui le porte ; mode par défaut `jamais` sans règle de la matrice, un mandat `canal-type agenda` avec `engagement`
    l'ouvre (en pratique : mandat ponctuel posé par le titulaire, puis révoqué) ;
  - **trace** : réservation en base avant l'appel (`envoi.type='agenda'`, `operation='creer'` : la table n'a pas changé, une réunion est une
    création ; `cle_agenda` en `reunion:<empreinte>`), `ecritures.log` type `agenda-reunion` (cible `reunion`, sans contenu ;
    `agenda-reunion-incertain` si incertain), parole tracée ; **résultat incertain (5xx, délai) : jamais de rejeu**, vérifier dans Outlook puis
    `envoi resoudre` ; l'événement rendu par Graph est **versé en base aussitôt** (comme une lecture à la demande, sans réveil ; un échec de
    versement n'annule rien : la collecte le versera), et la sortie donne `lien_teams`. Connecteur : `creer_reunion` (écriture gardée par
    l'autorisation du pre-flight). **À vérifier au réel** : le lien Teams rendu dans la réponse du `POST` et la réception de l'invitation.
- **Écritures vers Microsoft 365** : mêmes garde-fous qu'un envoi. Canal pseudo `agenda` (type `agenda`, créé par `preflight ouvrir`) ; mode de la
  matrice, avec comme interlocuteur l'**organisateur** seulement (pas chaque invité) ; **défaut codé quand aucune règle ne s'applique : `jamais`
  pour ce qui engage le titulaire, `proposition` (parole du titulaire) pour le reste** ; un mandat avec ligne `canal-type agenda` ouvre `auto`. **Engagement
  calculé par le code** (la déclaration ne peut pas être plus basse) : accepter, répondre « provisoire », créer un bloc, déplacer un bloc =
  `oui` (refusé sans mandat portant `engagement`) ; décliner, retirer un bloc, ne pas répondre = `non`, sauf décliner alors que la décision dite
  par le titulaire est d'y aller. Une réponse **contraire à une décision dite par le titulaire** (y compris « ne pas répondre ») est refusée.
  Pre-flight d'action `agenda` : `preflight ouvrir --action agenda --operation … --evenement …` rend règles d'usage, présents (direction,
  client), conflits que l'action engagerait ou lèverait, décision en cours, mention « engagement », bloc lié ; `agenda confirmer PF-N` lie par
  sha256 le **texte canonique** (opération, événement, réponse, **commentaire joint**, horaires) ; l'écriture le recalcule : un mot ou une heure
  de différence est refusé. Réservation en base AVANT l'appel (`envoi.type='agenda'`, `operation`, `evenement_id`, index unique partiel
  `envoi_agenda_en_cours`), **jamais de rejeu** après un résultat incertain (POST/PATCH/DELETE : 429 seulement), `ecritures.log` type `agenda-*`
  (`agenda-creer-incertain` si incertain) sans contenu, parole tracée. Un résultat incertain bloque tout nouvel essai sur la cible jusqu'à
  `envoi resoudre ID --issue envoye|non_envoye` (qui annule désormais le pre-flight consommé), après vérification dans Outlook.
  `--simuler` rend l'appel Graph qui partirait (méthode, chemin, corps) et les refus, sans aucun appel ni écriture.
- **Point de 8h** : `a-traiter --point 8h` ajoute `agenda_8h` (conflits du jour et des 2 jours suivants, invitations sans réponse avec les
  présents importants). Aucun motif de réveil nouveau, et l'émission du point reste décidée comme avant (rien d'agenda ne le déclenche seul).
- **Limites** : la réponse du titulaire se lit dans le calendrier (`responseStatus`) ; une réponse donnée dans Outlook est vue à la prochaine collecte.
  `isOnlineMeeting`, salles et pièces jointes ne sont pas gérés. Les écritures d'agenda n'ont été prouvées qu'avec un faux Graph (recette réelle
  par l'Assistant personnel avec l'accord du titulaire) ; seule la lecture de l'agenda a été faite pour de vrai.

## Recherche sémantique (lot N15)

Demande du titulaire : retrouver **par le sens** (FR et EN) ce que la base contient, sans que rien ne sorte du poste.

- **Ce qui est indexé** (table `embedding`, un vecteur float32 de 384 dimensions, norme 1, par objet) : tous les `message` (texte tronqué à 1 500 caractères, y compris clos / historique ; les messages d'agent sont indexés mais **marqués `agent`** dans les résultats, jamais de la parole du titulaire), UN document agrégé par `personne` (voir « Document personne » ci-dessous), `sujet`, `dossier`, `decision` (en cours), `lecon` (actives), `note` (aussi dans la personne), `evenement`. Moins de 8 caractères utiles : non indexé. Le hash sha256 du texte décide : nouveau, modifié (ré-indexé), inchangé ; un objet disparu ou fusionné est purgé.
- **Moteur** : modèle `multilingual-e5-small` (ONNX quantifié, ~118 Mo ; préfixes de tâche `query: ` / `passage: ` ; pooling moyen masqué + L2), lancé **le temps d'un lot dans un processus enfant** (`venv/bin/python -I assistant/embeddings_travailleur.py`, `nice -n 15`, 2 threads, JSON lignes sur stdin / stdout) puis terminé. **Aucun service permanent, aucun port, aucun appel réseau** (le seul réseau est le téléchargement de l'installation). Le programme reste stdlib seulement : numpy, onnxruntime, tokenizers ne vivent que dans le venv (`recherche-requirements.txt`, versions épinglées). Le lanceur est injectable (`embeddings.Moteur(reglages, lanceur=…)`) : un autre moteur qui parle le même protocole le remplace sans toucher au reste.
- **Installation** (une commande, rejouable, idempotente) : `assistant recherche installer [--a-sec] [--forcer]` crée `~/.local/share/assistant/venv`, installe les paquets, télécharge modèle + tokenizer dans `~/.local/share/assistant/modeles/multilingual-e5-small/` (reprise, sha256 vérifié puis noté dans `manifeste.json`), puis test de fumée. Chemins et réglages : `assistant.ini`, section `[recherche]` (`venv`, `modeles`, `modele`, `threads`=2, `nice`=15, `lot`=8, `pause_ms`=100, `budget_passe_s`=20, `timeout_s`, `actif`). Sans installation : l'indexation est reportée (« recherche non installée : `assistant recherche installer` »), la requête et le bloc du pre-flight le disent, rien n'échoue.
- **Indexation** : à la fin de chaque passe de collecte (`collecte.executer`, après le commit du lot, jamais plus de `budget_passe_s` = 20 s, déduit du temps restant de la passe ; hors créneau : seulement les messages du chat de notes, 5 s) ; d'abord les nouveaux et modifiés, puis rattrapage progressif de l'existant, par lots, jusqu'à tout indexer. Un échec du moteur n'interrompt jamais la collecte et diffère la reprise de 15 min. **Une donnée écrite par la CLI** (`decision noter`, `lecon ajouter`, `note ajouter`, `personne fait`…) est reprise à la passe suivante (hash), pas de hook synchrone. À la main : `recherche indexer [--budget-secondes N] [--tout] [--a-sec]`, `recherche etat` (installation, documents / indexés / en attente par type, dernier lot et débit, octets de vecteurs).
- **Requête** : `recherche "<texte>"` embarque la requête, classe par cosinus (produit scalaire, Python pur, `array`) tous les vecteurs du ou des types, et **fusionne** par reciprocal rank fusion (k=60) avec la recherche lexicale FTS5 des messages (mots utiles du texte, OU) pour que les mots exacts gardent leur poids. Chaque résultat : `type`, `id`, `score` (cosinus), `rrf`, `lexical`, `date` (Paris), `personne`, `canal`, `emetteur` / `agent`, `extrait` (≤ 200 caractères, pas plus que `message voir` / `personne voir`), `lien` (la commande de lecture pour le retrouver) ; `personnes` : les interlocuteurs qui ressortent des messages (auteur tiers, ou l'autre membre d'un 1-à-1). Lecture pure.
- **Document personne** (lot N16) : borné à 2 000 caractères, dans l'ordre : identité (nom, nature si non humaine, alias, lien avec le titulaire, fonction, organisation, entité), **tous** les faits en cours avec leur valeur (relation, résumé, contexte, rôle, consignes, ton d'abord, puis le reste), ses sujets avec libellé, slug et rôle, ses notes en cours, ses relations (« parent de X », « manager de Y », avec le nom de l'autre), ses groupes, ses dossiers ouverts (titres), la confiance. Chaque section est plafonnée pour qu'une section bavarde ne chasse pas les suivantes. Tout changement de l'un de ces éléments (`personne sujet`, `personne fait`, `note ajouter`…) change le texte donc le hash : la personne est ré-indexée à la passe suivante (`recherche etat` : `modifies_a_reindexer`). Un changement de constructeur ré-indexe toutes les personnes (≈ 10 s pour 232).
- **Fusion des classements** (lot N16) : quatre listes fusionnées par RRF : sémantique des messages, sémantique des fiches (personnes, sujets, dossiers, décisions, leçons, notes, événements), lexical FTS5 des messages, lexical des fiches (BM25 simplifié sur le texte indexé, mots ramenés à leur racine de 5 lettres, sans accent ; calculé à la volée, aucune table). Sans cela la meilleure fiche est noyée sous des messages courts de cosinus plus haut, et un mot seul (« famille ») est dilué dans un long document.
- **Masquage des secrets** (lot N16) : `masquer_secrets` (pur, `noyau/recherche.py`) remplace par `••••` la valeur qui suit `mot de passe | password | passwd | pwd | mdp | pass | token | secret | api key | clé API` (après `:`, `=`, `est`, `is` ou une espace), un `Bearer X`, `identifiant : X / valeur` (l'identifiant est gardé), `://user:pass@`, les jetons reconnaissables (JWT `eyJ…`, `sk-…`, `ghp_…`, `AKIA…`, `xox?-…`) et les suites hex ou base64 de 32 caractères et plus (hors URL et chemins). L'étiquette est conservée ; les **faux positifs sont préférés aux fuites** (« secret professionnel » donne `secret ••••`). Appliqué à **tout extrait** de `recherche` (`--json` compris), au bloc `contexte_proche` et aux « derniers échanges » du pre-flight, **avant** la troncature de l'extrait. L'identifiant du message reste affiché : `message voir ID` donne le texte complet à qui lit à la source, volontairement. **Le masquage protège les extraits (qui peuvent finir dans un message à un tiers), pas la lecture à la source** ; les vecteurs et le texte indexé ne sont pas masqués (ils ne sortent pas de la base).
- **Automates** (lot N16) : les messages dont l'auteur est une personne de nature `machine` ou `liste`, ou dont le nom ou l'adresse correspond au motif de `regles.est_automate` (noreply, notification, newsletter, mailer-daemon…), sont **déclassés** dans `recherche` (cosinus × 0,5 avant le tri sémantique, rang lexical après les autres ; le `score` affiché reste le cosinus brut, `automate: true` les signale) et **exclus** de `contexte_proche`. `recherche --avec-automates` les remet à plat. La classification Outlook « other » n'est pas gardée en base : elle ne sert pas au tri. Les messages d'agent (`emetteur`) restent étiquetés.
- **Pre-flight** : `preflight ouvrir` ajoute `contexte_proche` (indicatif, 8 résultats au plus, hors « derniers échanges » et hors message auquel on répond ; requête = sujet + destinataires + début du message) ; si la recherche n'est pas installée, le moteur échoue ou l'index est vide : « recherche indisponible (indicatif) », jamais d'erreur ni de refus. `accueil` rend une ligne d'état de l'index.
- **Limites** : indicatif seulement, ne décide rien ; un petit modèle est approximatif (cosinus resserrés entre 0,78 et 0,89, mots rares et requêtes d'un seul mot faibles : la fusion lexicale compense pour les messages, pas pour les fiches) ; les 10 premiers messages contenant un mot exact ne sont pas tous en tête du classement sémantique seul ; une personne n'est retrouvée par « famille » que si sa fiche le dit (fait, relation, sujet lié) ; une personne de nature `machine` (noreply…) peut remonter comme fiche : seuls ses messages sont déclassés. La table `embedding` est dérivée (reconstructible par `recherche indexer --tout`) mais fait partie de la sauvegarde de la base (≈ 1,5 Ko par document).

## Lot N2 (défauts trouvés à l'usage)

- **`a-traiter --point`** : sans valeur, le point courant (dernier de 8h/13h/17h sonné, sinon 8h). « Depuis le point précédent » ne liste que des messages non clos arrivés depuis le curseur `point_precedent`, ou, au premier point, depuis la veille 00:00 Paris (ou la création de la base si plus récente). Le texte et le `--json` sont le même résultat. Depuis le lot N4, `--point` est une lecture pure (il n'avance plus rien : c'est `point clore`) ; avant, chaque appel avançait les curseurs et le second voyait « rien de neuf ». Les envois automatiques non rapportés (compteur `comptes_rendus` du réveil, liste du point, `compte-rendu envois`) viennent d'UNE seule fonction (`depot.envois_auto_non_rapportes` : auto, non simulés, hors chat de notes, sans lien `bridge/compte_rendu`) ; `point clore` les marque rapportés comme `compte-rendu envois`.
- **Identités** : un rattachement par nom exact (Teams) enregistre l'`compte_id` ; un mail est rattaché par nom exact seulement si son domaine est celui du titulaire (`connecteur.moi()["mail"]`), que le nom désigne une seule personne et qu'elle n'a encore aucun mail ; sinon nouvelle personne `a_qualifier`. Chaque rattachement par nom laisse une ligne `historique` (`personne`, `identite_rattachee`, `NULL` -> `graph:<type>`) ; l'adresse n'est que dans `identite.valeur`.
- **Personnes** : `personne voir|fait|confiance|alias`, `contexte personne` résolvent id, slug exact, sinon nom/alias (un seul score >= 0,8 : pris avec avertissement « résolu depuis ... » ; plusieurs : refus qui liste les candidats). Une clé phonétique d'une lettre ne rapproche plus deux noms.