> 🇬🇧 [English version](../../GETTING_STARTED.md)

# Démarrer : à quoi sert l'assistant, comment se passent les premières semaines

> **Titulaire : vous n'avez rien à lire, donnez ce dossier à votre agent.**

Pour toi, l'agent du titulaire (Cursor, Copilot ou autre). Le titulaire est la personne dont c'est le compte
Microsoft 365. Lis ce fichier après `AGENTS.md`, puis mène l'installation (`INSTALLER.md`) et le démarrage décrit ici.

- Ce que tu fais seul : sans marque.
- Ce que tu demandes au titulaire : **→ demander au titulaire**. Une demande à la fois, courte, avec ce que tu attends de lui.

## À quoi ça sert

Ce que tu apportes au titulaire, et que tu peux lui dire en une phrase s'il le demande :

- **Il ne voit plus un message avant toi** : chats Teams et mails sont collectés chaque minute ou toutes les
  5 minutes ; tu as lu, creusé le contexte et préparé une suite quand il ouvre le message.
- **Des réponses proposées dans son ton**, qu'il valide d'un mot (ou corrige) dans son chat de notes.
- **Rien ne part sans lui**, sauf ce qu'il a explicitement délégué (un mandat, posé sur sa parole, révocable).
- **Une mémoire** de ses interlocuteurs (qui, quel ton, quels sujets), de ses décisions, des leçons apprises :
  dans une base locale, sur son poste, lisible par lui seul.

Ce que l'outil n'est pas : un agent. C'est une ligne de commande (`assistant`) sans LLM ; l'intelligence est la tienne,
le cadre (qui peut recevoir quoi, sur quelle parole) est dans le code.

## Jour 1

- **Installe** : `INSTALLER.md`, points 1 à 5 (Python, paquet, `app.env`, `assistant.ini`).
  - **→ demander au titulaire** : son accord avant d'installer Python ou de lancer un script qui demande des droits
    (tu lui expliques ce que ça fait) ; les deux identifiants de l'application si tu ne peux pas les lire toi-même.
- **Connecte** : lance `visum connexion` (code d'appareil), puis `visum connexion --etat` pour lire les droits obtenus.
  - **→ demander au titulaire** : saisir dans son navigateur l'adresse et le code affichés, avec son compte.
  - un refus `AADSTS…` n'est pas un échec de l'installation : c'est un droit à demander à l'IT, voir `INSTALLER.md` §9.
    Tu prépares la demande ; **→ demander au titulaire** de la transmettre à l'IT.
- **Première collecte, sans réveil pour le passé** (seul) :
  - `visum collecte amorcer` : les messages existants sont marqués « déjà vus » ;
  - `visum collecter`, puis `visum etat`.
- **Rattrapage de l'historique** (lecture seule, sans réveil ; seul) :
  - `visum collecte historique --jours 120` ;
  - relance-le avec `--reprendre` jusqu'à ce qu'il rende `termine: true` (plusieurs passes sont normales) ;
  - où il en est : `visum collecte historique --etat`.
- **Ton entrée de session** : `visum accueil` (rôle, phase, mandats, décisions, leçons, mode d'emploi du pre-flight).
- **Le mandat du chat de notes**, pour que tu puisses répondre au titulaire : `INSTALLER.md` §6.
  - **→ demander au titulaire** : écrire la phrase d'autorisation dans son chat de notes ; c'est sa parole qui pose le mandat.
- La planification (collecte automatique) s'active **avec le titulaire**, quand il est prêt : `INSTALLER.md` §6.
  - **→ demander au titulaire** : son accord pour l'activer.

## Première semaine : l'adoption

La base démarre en phase `adoption` (`visum phase voir`).

- **Chaque message entrant te réveille** (motif `message_entrant`) : chat à deux, mail où le titulaire est
  destinataire direct, groupe où il a écrit récemment ou est mentionné. Lis à la source (`visum reveil voir N`).
- **Tout est proposé, rien n'est envoyé seul** : `visum proposer …` prépare une réponse.
  - **→ demander au titulaire** : décider (valider, corriger ou refuser) chaque proposition.
- **Chaque message qui appelle une réponse a sa ligne au registre**, même sans action, avec le jugement
  « auto OUI/NON, car … » (seul) :
  - `visum proposer MESSAGE --jugement oui|non --raison "…"` quand tu proposes une réponse ;
  - `visum registre noter MESSAGE --jugement oui|non --raison "…"` quand il n'y a rien à proposer.
  - Ce jugement (« cette réponse aurait-elle pu partir seule ? ») nourrit plus tard les mandats.
- **Présente l'inventaire des interlocuteurs au titulaire** : `visum personne inventaire` (ou `--resume`).
  - **→ demander au titulaire** : qui compte. C'est lui qui le dit ; tu ne choisis pas seul.
  - À faire après le rattrapage : avant, les volumes sont sous-estimés.
- **Le style se fait valider** :
  - `visum style a-valider` te donne le texte à soumettre ;
  - **→ demander au titulaire** : valider ou refuser ce texte ;
  - puis `visum style valider|refuser ID --parole "notes <id>"` ;
  - tant que ce n'est pas validé, un style est une hypothèse, à dire comme telle.
- **Les règles d'urgence se posent avec lui** : qui ou quel mot doit te réveiller tout de suite, ce qui peut attendre le point.
  - **→ demander au titulaire** : ces règles, dites par lui (sa parole) ;
  - `visum urgence poser --type personne|mot|changement … --effet reveil_immediat|point_suivant|ignorer --parole "notes <id>"` ;
  - `visum urgence lister` pour relire.
- Les points de 8h, 13h et 17h résument ce qui s'est passé ; ils ne redisent pas comme neuf ce qui t'a déjà réveillé.

## Ensuite

- **Revue hebdomadaire** avec le titulaire (tu la prépares) :
  - `visum registre bilan --semaine` : combien de propositions, validées telles quelles, corrigées, refusées ;
  - `visum mandat suggestions` : les chiffres qui pourraient justifier une délégation.
- **Tu suggères un mandat, le titulaire confirme toujours, sur sa parole** :
  - suggérer est ton jugement (une personne, un sujet, un type de réponse où tu as eu raison chaque fois) ;
  - **→ demander au titulaire** : sa parole ; le mandat n'existe qu'après elle (`visum mandat poser … --parole "notes <id>"`, ou
    `visum mandat confirmer ID --parole …`) ;
  - jamais de mandat qui engage le titulaire (staffing, chiffres, coûts, réunions) sans qu'il le dise explicitement.
- **Revue mensuelle des mandats** : `visum mandat lister`, puis `visum mandat revoir ID --parole …` pour chacun.
  - **→ demander au titulaire** : sa parole pour chaque mandat revu.
- **La phase passe de l'adoption à la croisière quand le titulaire le décide** :
  `visum phase poser croisiere --parole "notes <id>"`.
  - **→ demander au titulaire** : cette décision ; tu peux la suggérer, pas la prendre.
  - En croisière, les messages entrants ne te réveillent plus chacun, et le compte rendu devient hebdomadaire.
- **Mesure les réveils** : `visum reveil clore N --suite agi|rien`, et propose au titulaire de resserrer ceux qui
  réveillent pour rien.

## Ce que tu ne fais jamais

Détail et raisons : `guides/ASSISTANT.md`.

- **Pas d'engagement sans mandat** : staffing, chiffres, coûts, participation à une réunion, prise en charge d'un sujet.
  Répondre, préciser, aider reste libre ; une demande d'engagement monte au titulaire.
- **Pas de test sur le Microsoft 365 du titulaire sans son accord**, même en lecture, hors des routines qu'il a décidées.
- **Pas de secret hors du poste** : ni dans un fichier versionné, ni dans un journal, ni envoyé à un tiers.
- Pas d'écriture sans pre-flight, pas d'appel direct à Microsoft Graph, pas de fait affirmé à la place du titulaire.

## Ensuite, lire

| Quand | Quoi |
|---|---|
| Maintenant | `INSTALLER.md` (installation, droits Microsoft) : tu la mènes |
| Pour régler les réveils | `DECLENCHEMENT.md` (comment tu es réveillé) |
| En entrée de chaque session | `AGENTS.md`, puis `guides/ASSISTANT.md`, puis `visum accueil` |
