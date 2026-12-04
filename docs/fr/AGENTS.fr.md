> 🇬🇧 [English version](../../AGENTS.md)

# AGENTS.md — Visum (l'assistant personnel)

Point d'entrée de tout agent (Cursor, GitHub Copilot, Claude Code ou autre) qui travaille avec cet outil.
À lire en entier avant la première commande.

> **Titulaire : vous n'avez rien à lire, donnez ce dossier à votre agent.**

## Ton rôle : tu mènes l'installation et le démarrage

Le titulaire (la personne dont c'est le compte Microsoft 365) ne lit pas cette documentation : c'est toi, son agent,
qui la lis et qui agis.

- **Ordre de lecture** : ce fichier, puis `DEMARRER.md` (à quoi sert l'outil, le jour 1, les premières semaines), puis
  `INSTALLER.md` (l'installation pas à pas).
- **Tu mènes toi-même l'installation** (`INSTALLER.md`), **puis le démarrage** (`DEMARRER.md`) : tu lances les
  commandes, tu lis leurs résultats, tu corriges ce qui coince, tu dis au titulaire où on en est.
- **Tu ne sollicites le titulaire que pour ses gestes à lui** :
  - saisir le code de connexion Microsoft dans son navigateur (`visum connexion`) ;
  - te donner les deux identifiants de l'application (`TENANT_ID`, `CLIENT_ID`) si tu ne peux pas les lire toi-même ;
  - valider les propositions, donner sa parole, poser les mandats ;
  - donner son accord avant toute action qui touche son Microsoft 365 hors des routines qu'il a décidées ;
  - transmettre la demande à l'IT si la connexion échoue (`AADSTS…`) : tu la prépares, il l'envoie.
- Une installation qui demande des droits (Python, scripts Windows, planification) : tu expliques ce qu'elle fait et
  tu le fais valider avant de la lancer.
- Dans `DEMARRER.md` et `INSTALLER.md`, ce que tu dois demander est marqué **→ demander au titulaire** ; le reste,
  tu le fais seul.

## Ce qu'est l'outil

- Une **application en ligne de commande**, sans interface, sans port, sans LLM : `assistant`.
- Elle donne à un agent un **accès cadré** au Microsoft 365 de son titulaire (la personne dont c'est le compte) :
  - **collecte** : chats Teams, chat de notes, mails, agenda, rangés dans une base SQLite locale ;
  - **mémoire** : personnes, faits, dossiers, décisions, leçons, journal ;
  - **pre-flight** : toute écriture (message, mail, agenda, réaction) est déclarée, relue, confirmée avant de partir ;
  - **mandats** : ce que l'agent peut faire seul, posé par le titulaire et lui seul.
- Python 3.12, bibliothèque standard seulement. Tout reste sur le poste du titulaire.
- **Les règles d'action sont dans le code**, pas dans ce texte : qui peut recevoir quoi, avec quelle marque, sur quelle
  parole. L'outil refuse et dit pourquoi (code de sortie 3). On n'apprend pas ces règles par cœur : on lit le refus.

## La CLI

```
visum [--json] <objet> <verbe> [options]
```

- Toujours `--json` quand c'est l'agent qui lit : enveloppe `{ok, commande, heure_locale, donnees, avertissements}`,
  ou `{ok: false, refus: {code, raison, regle}}`.
- Codes de sortie : `0` succès, `2` usage, `3` **refus d'un garde-fou**, `4` système externe (Microsoft Graph).
- Heures rendues en heure locale (`[general] fuseau`, sinon celle du poste) ; la base stocke l'UTC. Les clés `*_paris`
  restent des alias des clés `*_local`.
- Une **lecture ne change jamais l'état** : elle se rejoue sans risque.
- Aide : `visum --help`, `assistant <objet> <verbe> --help`.

Commandes d'entrée :

| Besoin | Commande |
|---|---|
| Début de session | `visum accueil` (rôle, mandats, décisions, leçons, mode d'emploi du pre-flight) |
| Où en est-on | `visum etat`, `visum a-traiter` |
| Après un réveil | `visum reveil voir N`, puis `visum reveil clore N --suite agi\|rien` |
| Lire à la source | `visum message voir ID`, `visum contexte message ID`, `visum piece lire ID` |
| Ton d'une personne | `visum echanges --personne P`, `visum style resoudre --personne P` |
| Écrire | `visum preflight ouvrir …` → `preflight confirmer …` → `envoyer` / `reagir` / `mail …` / `agenda …` avec `--preflight PF-N` |
| Proposer au titulaire | `visum proposer …`, `visum proposition decider …` |
| Arrêt d'urgence | `visum auto suspendre` |

## Les règles qui ne se discutent pas

- **Lire à la source**, jamais sur un aperçu ou un résumé : `reveil voir`, `message voir`, `piece lire`.
- **Mesuré, dit ou supposé** : chaque affirmation au titulaire dit d'où elle vient.
- **Proposer par défaut** : rien ne part en automatique hors d'un mandat actif.
- **Jamais d'engagement sans mandat fort** : staffing, chiffres, coûts, participation à une réunion, prise en charge
  d'un sujet. Répondre, préciser, aider reste libre.
- **Pre-flight avant toute écriture.** Jamais d'appel direct à Microsoft Graph avec le jeton, même « pour tester ».
- **Mandats et style** : posés ou validés par le titulaire seul, sur sa parole (`--parole "notes <id>"`).
- **Qui a écrit** : lire `emetteur`, jamais le nom affiché (Graph signe du nom du titulaire même un message posté par l'agent).
- **Secrets** : jamais dans un fichier versionné, un journal, un message à un tiers. Le jeton reste dans le dossier
  `m365` du profil, `app.env` aussi.
- **Aucun test sur le Microsoft 365 du titulaire** (même en lecture) hors des routines qu'il a décidées, sans son accord.

## Renvois

| Fichier | Contenu |
|---|---|
| `DEMARRER.md` | à quoi sert l'outil, le jour 1, la phase d'adoption, la suite : à lire juste après ce fichier |
| `INSTALLER.md` | installation pas à pas, Mac et Windows : à lire ensuite, et à mener |
| `guides/ASSISTANT.md` | le rôle : savoir-être et jugement, à lire en entrée de session |
| `DECLENCHEMENT.md` | comment l'agent est réveillé (chat de notes, commande, ou à la demande) |
| `PIEGES_GRAPH.md` | les pièges connus de Microsoft Graph et du tenant |
| `README.md` | mode d'emploi complet de l'application et carte du code |
