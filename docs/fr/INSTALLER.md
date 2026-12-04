> 🇬🇧 [English version](../../INSTALL.md)

# Installer l'assistant (Mac et Windows)

> **Titulaire : vous n'avez rien à lire, donnez ce dossier à votre agent.**

Pas à pas, pour toi, l'agent du titulaire : tu mènes l'installation, après avoir lu `AGENTS.md` et `DEMARRER.md`.
Compter 20 minutes. Aucun secret d'application : c'est un client public.

- Ce que tu fais seul : sans marque. Ce que tu demandes au titulaire : **→ demander au titulaire**.
- Avant d'installer un logiciel ou de lancer un script qui demande des droits (installeur Python, script PowerShell,
  planification) : explique au titulaire ce que ça fait, et fais-le valider avant de lancer.

## Alternatives rapides : binaire autonome (zéro Python), `uv tool` / `pipx`, et Docker (GHCR)

Si vous souhaitez exécuter Visum sans installer Python ni configurer de planificateur système :

- **Binaire autonome (zéro Python requis — Linux, macOS Apple Silicon, Windows)** :
  Téléchargez `visum-linux-x86_64`, `visum-macos-arm64` ou `visum-windows-x86_64.exe` depuis la [dernière GitHub Release](https://github.com/human-in-command/visum/releases), vérifiez `SHA256SUMS.txt`, puis lancez :
  ```bash
  ./visum --version
  ./visum veiller --intervalle 300   # démon de veille portable, sans systemd/cron
  ```
- **Installation en une commande (`uv tool` / `pipx`)** :
  ```bash
  uv tool install "git+https://github.com/human-in-command/visum.git"
  # ou : pipx install "git+https://github.com/human-in-command/visum.git"
  # ou depuis une wheel GitHub Release (après vérification de SHA256SUMS.txt) :
  # pipx install visum-*.whl
  visum --version
  ```
- **Docker (GHCR, `linux/amd64` et `linux/arm64`)** : utilisateur non-root `visum` (uid `1000`), `XDG_CONFIG_HOME=/config`, `XDG_STATE_HOME=/data` :
  ```bash
  docker run --rm \
    -v ~/.config/visum:/config \
    -v ~/.local/state/visum:/data \
    ghcr.io/human-in-command/visum:latest --help
  ```

Pour l'installation complète sur poste avec planification native (`launchd` / Planificateur de tâches), suivez les étapes 1 à 9 ci-dessous.

## 1. Python 3.12

Commence par vérifier ce qui est déjà là (`python3 --version`, ou `py -3.12 --version` sous Windows) : seul, sans risque.
S'il faut installer Python : **→ demander au titulaire** son accord (tu dis quoi, d'où, et que ça peut demander son mot
de passe administrateur ou une validation de Windows), puis lance l'installation, ou guide-le s'il doit cliquer.

- **Mac** : Python **3.12 ou plus**, et c'est lui qui doit répondre à `python3` dans le `PATH` : le lanceur `bin/visum`
  appelle `python3`, et le `python3` d'Apple (3.9) est refusé.
  - installer : `brew install python@3.12` ou l'installeur de python.org ;
  - vérifier : `python3 --version` doit dire 3.12 ou plus. Sinon, mets le dossier de ce Python en tête du `PATH`
    (Homebrew : `/opt/homebrew/bin` sur un Mac Apple Silicon), ou lance `python3.12 -m assistant …` depuis la racine du paquet.
- **Windows** : Python **3.12** de python.org, **avec le lanceur `py`** (case cochée par défaut dans l'installeur).
  Vérifie : `py -3.12 --version`.
  - Fuseau horaire : par défaut celui du poste. Pour en imposer un autre : `[general] fuseau = Europe/Paris` (nom IANA)
    dans `assistant.ini`. Windows n'a pas de base de fuseaux lisible par Python : avec ce réglage, il faut le paquet
    **`tzdata`** (`pip install --user tzdata`), que l'installateur du point 6 pose au besoin.
- Aucune autre dépendance : la bibliothèque standard suffit (sauf la recherche sémantique, point 8).

## 2. Décompresser

Seul. Si le paquet est déjà décompressé là où le titulaire l'a ouvert, vérifie que le dossier est stable (pas un
dossier de téléchargements temporaire) ; sinon, propose-lui de le déplacer avant le point 6.

- Décompresse le paquet dans un dossier stable, par exemple :
  - Mac : `~/assistant`
  - Windows : `%USERPROFILE%\assistant`
- On y trouve, à la racine : `AGENTS.md` (à lire en premier), `DEMARRER.md`, ce fichier, `DECLENCHEMENT.md`, `PIEGES_GRAPH.md`, `README.md`, `guides/`,
  `assistant/` (le code), `bin/`, `plateforme/`, `systemd/` (Linux seulement), `docs/PLATEFORMES.md`, `tests/`.
  Les planificateurs lancent l'application depuis ce dossier : ne pas le déplacer après le point 6 (sinon, rejoue l'installateur).
- Rends la commande accessible :
  - **Mac** : `ln -s ~/assistant/bin/visum ~/.local/bin/visum` (avec `~/.local/bin` dans le `PATH`).
  - **Windows** : ajouter `%USERPROFILE%\assistant\bin` au `PATH` de l'utilisateur ; le lanceur en ligne de commande est
    `bin\visum.cmd` (`py -3.12 -m visum`, en UTF-8).
- Vérifie : `visum --help`. Facultatif : `python3 -m unittest discover -s tests` depuis la racine, sans réseau ni base
  (Windows : `py -3.12 -m unittest discover -s tests`, après l'installateur du point 6 qui pose `tzdata`).

## 3. `app.env` : l'application Microsoft

Deux valeurs, **jamais fournies dans le paquet** :
- `TENANT_ID` : l'identifiant du tenant (Entra ID → Vue d'ensemble) ;
- `CLIENT_ID` : l'identifiant de l'application (Entra ID → Inscriptions d'applications → l'application → « ID d'application (client) »).

Lis-les dans le portail Entra si tu y as accès ; sinon, **→ demander au titulaire** de te les donner (il les a dans le
portail, ou les demande à l'administrateur). Pas de secret client : l'application est un
**client public** (connexion par code d'appareil).

Fichier à créer (seul) :
- Mac : `~/.config/m365/app.env`
- Windows : `%APPDATA%\m365\app.env`

```
TENANT_ID=<à remplir>
CLIENT_ID=<à remplir>
```

- Droits du fichier : lisible par le titulaire seul (Mac : `chmod 600`).
- Ce fichier ne va **jamais** dans un dépôt git.

## 4. Se connecter : `visum connexion`

```
visum connexion
```

- Connexion par **code d'appareil** : la commande affiche une adresse (`https://microsoft.com/devicelogin`) et un code.
  - **→ demander au titulaire** : ouvrir l'adresse dans son navigateur, saisir le code, se connecter avec son compte.
    Donne-lui l'adresse et le code tels quels.
  - La commande attend la validation (15 minutes au plus) : lance-la de façon à lire sa sortie pendant qu'elle attend.
- Un refus `AADSTS…` : voir §9 ; tu prépares la demande à l'IT, le titulaire la transmet.
- Windows, sans `PATH` réglé : `bin\visum.cmd connexion`.
- Le jeton est écrit dans le dossier `m365` du profil (`token.json`, lisible par le titulaire seul) ; il n'est jamais affiché.
- Vérifie les droits obtenus : `visum connexion --etat` (lecture du fichier, sans appel réseau).
- Le jeton se renouvelle seul. Un nouveau `visum connexion` n'est utile que si l'outil dit « un login du titulaire est nécessaire ».

## 5. `assistant.ini` : la configuration, sans pont de contrôle

Seul. Fichier :
- Mac : `~/.config/assistant/assistant.ini`
- Windows : `%APPDATA%\assistant\assistant.ini`

Contenu minimal :

```ini
[notification]
mode = notes

[collecte]
chats_notes = 48:notes
```

- `mode = notes` : réveils, propositions et comptes rendus arrivent dans le **chat Teams avec soi-même**
  (« chat de notes »). Les autres modes : voir `DECLENCHEMENT.md`.
- `48:notes` est l'identifiant Teams générique du chat avec soi-même : le même pour tout compte.
- Aucune section `[bridge]` n'est nécessaire hors du mode `bridge`.
- Config effective, sans réseau : `python3 -c "from assistant import config; c = config.charger(); c.write(__import__('sys').stdout)"`
  (depuis le dossier du paquet).

## 6. Première collecte, puis planification

### Première collecte

Seul.

```
visum collecte amorcer
visum collecter
visum etat
```

- `collecte amorcer` : les messages existants sont marqués « déjà vus » ; aucun réveil pour l'historique.
- `collecter` : une passe (chats, chat de notes, mails, agenda).
- `etat` : droits du jeton, résultat de la passe, avertissements.

Facultatif, pour l'inventaire des interlocuteurs (seul) : `visum collecte historique --jours 120`, à relancer avec
`--reprendre` jusqu'à `termine: true` (lecture seule de Microsoft 365, sans réveil).

### Le mandat du chat de notes

Pour que tu puisses répondre au titulaire dans son chat de notes (marqué « 🤖 Assistant »), le titulaire pose
le mandat **lui-même**, sur sa parole :

1. **→ demander au titulaire** : écrire dans son chat de notes une phrase du type « j'autorise l'assistant à me répondre ici » ;
2. lance `visum collecter`, retrouve l'id du message (`visum a-traiter`) ;
3. puis : `visum mandat poser --titre "Chat de notes" --canal-type notes --envoi auto --marque marquee --parole "notes <id>"`.

Vérifie les options exactes par `visum mandat poser --help`, et le résultat par `visum mode voir --canal-type notes`.

### Planification

Deux passes : Teams chaque minute (`visum collecter --teams`), mails et agenda toutes les 5 minutes
(`visum collecter`), plus une sauvegarde quotidienne. La fenêtre horaire (jours ouvrés, 8h-20h, heure locale) est décidée par
le code ; deux passes ne se chevauchent jamais. **Aucun installateur n'active rien** : l'activation se décide avec le titulaire.

- Lancer l'installateur : **→ demander au titulaire** son accord d'abord (tu lui dis ce qu'il crée, ci-dessous ; sous Windows,
  qu'il lance PowerShell avec `-ExecutionPolicy Bypass` pour ce seul script et pose des ACL sur ses dossiers).
- Activer la planification : **→ demander au titulaire** son accord, quand il est prêt ; puis tu actives.
L'installateur peut aussi se lancer avant le point 3 : il crée et protège les dossiers ; rejoué après, il les reprotège,
contenu compris.

- **Mac** : `sh plateforme/macos/installer.sh` (ou `ASSISTANT_PYTHON=/chemin/python3.12 sh plateforme/macos/installer.sh`)
  - retient le premier Python 3.12 ou plus (`python3.12`, `python3.13`, `python3.14`, puis `python3`) ;
  - crée `~/.config/assistant`, `~/.config/m365`, `~/.local/state/assistant/journaux` et `~/.local/state/m365` (droits 700) ;
  - copie dans `~/Library/LaunchAgents/` trois agents (`local.assistant.collecte`, `local.assistant.teams`,
    `local.assistant.sauvegarde`, celle-ci chaque jour à 12h30), avec le Python retenu et le dossier du paquet ;
  - ne les charge pas. Activer : `launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.assistant.collecte.plist`
    (idem `teams`, `sauvegarde`) ; vérifier : `launchctl list | grep assistant` ;
  - erreurs des passes : `~/.local/state/assistant/journaux/<agent>.log`.
- **Windows** : `powershell -NoProfile -ExecutionPolicy Bypass -File plateforme\windows\installer.ps1`, dans la session du
  titulaire (option `-Python C:\…\python.exe` pour imposer un interpréteur)
  - vérifie Python 3.12 (`py -3.12`) et le fuseau réglé, installe `tzdata` si un nom IANA est réglé et illisible ;
  - crée `%APPDATA%\assistant`, `%APPDATA%\m365`, `%LOCALAPPDATA%\assistant`, `%LOCALAPPDATA%\m365` et y pose une ACL
    réservée au titulaire ;
  - crée, **désactivées**, les tâches `\Assistant\collecte`, `\Assistant\teams` et `\Assistant\sauvegarde` (12h30) ;
    elles lancent `pythonw.exe -X utf8 -m assistant …` (sans fenêtre), depuis le dossier du paquet, session ouverte seulement ;
  - activer : `Enable-ScheduledTask -TaskPath '\Assistant\' -TaskName collecte` (idem `teams`, `sauvegarde`) ;
  - rejouable : il repose l'ACL et recrée les tâches, désactivées.
- Arrêter (seul si le titulaire le demande ou en cas de problème, en le lui disant) : `launchctl bootout gui/$(id -u)/local.assistant.collecte` (idem les autres) ou
  `Disable-ScheduledTask -TaskPath '\Assistant\' -TaskName collecte`. `visum auto suspendre` coupe en plus toute
  écriture automatique.

## 7. Où sont les fichiers

| Quoi | Mac | Windows |
|---|---|---|
| Configuration | `~/.config/assistant/` | `%APPDATA%\assistant\` |
| Application Microsoft, jeton | `~/.config/m365/` | `%APPDATA%\m365\` |
| Base, pièces, sauvegardes, journaux | `~/.local/state/assistant/` | `%LOCALAPPDATA%\assistant\` |
| Journal des écritures (`ecritures.log`) | `~/.local/state/m365/` | `%LOCALAPPDATA%\m365\` |
| Journaux de la planification | `~/.local/state/assistant/journaux/` | aucun (`visum etat`, `visum collecte etat`) |
| Recherche sémantique (venv, modèle) | `~/.local/share/assistant/` | — |

- Les variables d'environnement passent avant ces défauts : `ASSISTANT_CONF`, `ASSISTANT_DB`, `ASSISTANT_ECRITURES_LOG`,
  `ASSISTANT_PIECES`. Sous Windows, `assistant.ini` ne développe pas `%LOCALAPPDATA%` : écrire un chemin absolu ou rien.
- Détail par système et limites : `docs/PLATEFORMES.md`.

- Tout est local, lisible par le titulaire seul. La base contient des données personnelles professionnelles :
  ne jamais la copier dans un dépôt ni un service en ligne.

## 8. Recherche sémantique : Mac seulement pour l'instant

- `visum recherche installer` : crée un venv, installe ses paquets, télécharge un petit modèle (~120 Mo).
- Sans elle, tout fonctionne : la recherche et le pre-flight disent « recherche indisponible », rien n'échoue.
- Windows : non pris en charge à ce jour ; ne l'installe pas.
- **→ demander au titulaire** son accord avant de l'installer (téléchargement d'environ 120 Mo).

## 9. Les droits Microsoft

### Ce qu'il faut

- Une **application inscrite dans Entra** : client public, connexion par code d'appareil, sans secret.
- Le titulaire parmi ses **utilisateurs autorisés** (l'application peut être réservée à des utilisateurs nommés).
- Le **consentement administrateur** sur la liste exacte des droits que demande `visum connexion` : `SCOPES_CONNEXION`
  dans `assistant/connecteurs/m365/auth.py`, soit `SCOPES_DEFAUT` (lecture des mails, chats, agenda, fichiers partagés,
  contacts, présence ; écriture : `Mail.Send`, `Chat.ReadWrite`) **plus `Calendars.ReadWrite` et `Mail.ReadWrite`** :
  l'agenda est demandé en écriture (réponses, blocs, réunions) et les mails en brouillon (transférer, répondre, créer).
- Rien de plus : un droit hors du consentement de l'administrateur bloquerait la connexion. Ne retire jamais un droit à
  la main pour « faire passer » la connexion.
- Ce que tu fais : lire l'erreur, préparer la demande à l'IT (modèle ci-dessous, rempli). Ce que fait le titulaire
  (**→ demander au titulaire**) : la relire, l'envoyer à son IT, te prévenir quand l'approbation arrive.

### Comment ça s'est passé chez le premier titulaire

Le même parcours a de bonnes chances de se répéter : lis-le avant la première connexion.

- L'application a été **inscrite dans Entra par la DSI** : client public, code d'appareil, réservée à des utilisateurs nommés.
- Le tenant **interdit le consentement utilisateur**. Conséquence, à la première connexion :
  - le code d'appareil est bien émis, la page Microsoft l'accepte ;
  - mais **aucun jeton n'est délivré** tant qu'un administrateur n'a pas consenti : `visum connexion` rend un code `AADSTS…`.
- La page de connexion propose d'envoyer une **demande d'approbation** à l'administrateur (le circuit Microsoft de
  « demande de consentement administrateur »). Elle a été envoyée, et elle est **restée en attente**, au statut « soumise » :
  personne ne la traitait.
- Ce qui a débloqué :
  - un **ticket au support IT**, avec les précisions qu'il a demandées : nom et identifiant de l'application, client public,
    code d'appareil, droits demandés, usage (un agent local qui lit l'agenda et les mails pour aider le titulaire) ;
  - l'**équipe Azure** l'a traité ;
  - Microsoft Entra a envoyé un mail « Demande d'accès … approuvée », motif « Admin consent granted » ;
  - la connexion a abouti aussitôt après (un nouveau `visum connexion`).
- Les **droits d'écriture** (envoi de mails, chats, agenda, brouillons) ont fait l'objet du même consentement
  administrateur, demandé ensuite. Aujourd'hui `SCOPES_CONNEXION` demande tout d'un coup : une seule demande suffit.
- Leçons :
  - ne pas attendre la demande d'approbation de la page de connexion : ouvrir **en parallèle** un ticket au support IT ;
  - citer le code `AADSTS` **mot pour mot** ;
  - donner d'emblée la liste exacte des droits et l'usage : c'est ce que l'IT a demandé.

### Une application peut-être déjà approuvée

- Avant toute demande : **→ demander au titulaire** (ou à son IT) si une application Entra est déjà approuvée dans son
  organisation avec ces droits, **droits d'écriture compris**, et s'il peut être ajouté à ses utilisateurs autorisés.
- Si oui : son nom et ses identifiants vont dans `app.env` (point 3) ; s'il manque aux utilisateurs autorisés, c'est le
  cas (a) du modèle ci-dessous.
- `visum connexion --etat` liste ensuite les droits réellement obtenus.

### Lire l'erreur

- Le message exact et le code `AADSTS` sont rendus par `visum connexion` : note-les mot pour mot.
- Un code qui parle d'utilisateur non assigné ou non autorisé pour l'application : cas **(a)**.
- Un code qui parle de consentement requis ou d'approbation administrateur : cas **(b)**.
- Au doute, garde les deux dans la demande : l'IT tranchera.
- **Ne pas contourner** : ni autre application, ni droit retiré, ni essai d'API avec un jeton obtenu ailleurs.

### Modèle de demande à l'IT

Remplis les `<…>` toi-même (tu les trouves dans `app.env` et dans le message d'erreur ; le nom de l'application et
l'adresse du compte : **→ demander au titulaire** si tu ne les as pas) ; garde (a), (b) ou les deux. Puis
**→ demander au titulaire** de copier le texte dans un ticket au support IT, en son nom.

```
Objet : Application Entra « <nom de l'application> » : accès pour <prénom nom>

Bonjour,

J'utilise sur mon poste un agent local qui lit mon agenda, mes mails et mes chats Teams pour m'aider
à les traiter (propositions de réponse que je valide moi-même). Il se connecte par l'application Entra
suivante :

- Nom de l'application : <nom de l'application>
- ID d'application (client) : <CLIENT_ID>
- Tenant : <TENANT_ID>
- Type : client public, connexion par code d'appareil (device code), sans secret
- Droits délégués (au nom de l'utilisateur connecté, jamais en application) :
  openid profile offline_access email User.Read User.ReadBasic.All
  Calendars.Read Calendars.ReadWrite Mail.Read Mail.ReadWrite Mail.Send
  Chat.Read Chat.ReadWrite ChannelMessage.Read.All Channel.ReadBasic.All Team.ReadBasic.All
  Files.Read.All Sites.Read.All Contacts.Read People.Read Tasks.Read Presence.Read Notes.Read

À la connexion, Microsoft refuse le jeton avec l'erreur suivante :
<code AADSTS et message exact>

Pourriez-vous :
(a) m'ajouter comme utilisateur autorisé de cette application (<adresse mail du compte>) ;
(b) accorder le consentement administrateur sur la liste exacte des droits ci-dessus,
    le consentement utilisateur étant interdit sur le tenant.

La demande d'approbation envoyée depuis la page de connexion est au statut « soumise ».

Merci,
<prénom nom>
```

- La liste des droits du modèle est celle de `SCOPES_CONNEXION` à la date du paquet : recopie-la depuis
  `assistant/connecteurs/m365/auth.py` si le code a changé.
- Après l'approbation (souvent un mail de Microsoft Entra « Demande d'accès … approuvée », que le titulaire te signale) :
  relance `visum connexion` (**→ demander au titulaire** de saisir le nouveau code), puis `visum connexion --etat` pour lire les droits réellement accordés ; `visum etat` aussi.

## Après l'installation

- Reprends `DEMARRER.md` (jour 1, puis l'adoption) : tu mènes le démarrage.
- En entrée de chaque session : `AGENTS.md`, puis `guides/ASSISTANT.md`, puis `visum accueil`.
- Comment tu es réveillé : `DECLENCHEMENT.md`.
