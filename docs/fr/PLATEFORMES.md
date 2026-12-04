> 🇬🇧 [English version](../PLATFORMS.md)

# L'assistant sous Linux, macOS et Windows

> . Un seul code. Linux (le poste d'origine) : **aucun changement** (mêmes chemins,
> mêmes unités systemd). macOS : mêmes chemins que Linux, planification par launchd. Windows : chemins sous
> `%APPDATA%` et `%LOCALAPPDATA%`, verrou `msvcrt`, ACL, Planificateur de tâches.
> Code : `assistant/plateforme.py` ; commande de connexion : `assistant/services_connexion.py`.

## Chemins par système

| Quoi | Linux et macOS | Windows |
|---|---|---|
| configuration (`assistant.ini`, sans secret) | `~/.config/assistant/` | `%APPDATA%\assistant\` |
| configuration Microsoft 365 (`app.env`, `token.json`, `token.lock`) | `~/.config/m365/` | `%APPDATA%\m365\` |
| base `assistant.db`, verrous `*.lock`, `sauvegardes/`, `pieces/` | `~/.local/state/assistant/` | `%LOCALAPPDATA%\assistant\` |
| journal des écritures `ecritures.log` | `~/.local/state/m365/` | `%LOCALAPPDATA%\m365\` |
| journaux de la planification | journal systemd (Linux), `~/.local/state/assistant/journaux/` (macOS) | aucun (voir Limites) |
| recherche sémantique (venv, modèles) | `~/.local/share/assistant/` | non prise en charge |

Les variables d'environnement gardent la priorité partout : `ASSISTANT_CONF` (fichier de configuration),
`ASSISTANT_DB` (base), `ASSISTANT_ECRITURES_LOG`, `ASSISTANT_PIECES`. Puis `[base] chemin` de `assistant.ini`, puis
le défaut du tableau.

Sous Windows, `assistant.ini` est lu par `configparser` : un `%` littéral s'écrit `%%`, et les variables
(`%LOCALAPPDATA%`) ne sont **pas** développées. Écrire un chemin absolu, ou ne rien écrire (défaut).

## Protection des fichiers

- **Linux, macOS** : comme avant, base, jeton, sauvegardes, verrous et pièces en `600`, dossiers en `700`
  (`plateforme.proteger`). `assistant etat` signale une base lisible par d'autres.
- **Windows** : `chmod` ne protège rien. `installer.ps1` pose sur les quatre dossiers (configuration et état, `assistant`
  et `m365`) une ACL **réservée à l'utilisateur courant** : héritage retiré, contrôle total pour son seul SID, hérité par
  tout ce qui est créé dedans (`icacls <dossier> /inheritance:r /grant:r "*<SID>:(OI)(CI)F" /T`).
  `assistant etat` relit ces ACL (`icacls`) et avertit si un autre compte y a accès ou si l'héritage n'est pas retiré
  (`base.protection` : `acl réservée au titulaire` ou `acl à revoir`).
  Conséquence voulue : SYSTEM et Administrateurs n'y ont plus accès (un administrateur peut toujours en reprendre la
  propriété) ; un logiciel de sauvegarde qui tourne en SYSTEM ne lira pas ces dossiers.
- **Pièces jointes** (`assistant mail …`, `--joindre`) : jamais un fichier des dossiers de secrets ou d'état.
  Linux et macOS : `~/.config`, `~/.ssh`, `~/.gnupg`, `~/.local/state/m365*`, `~/.local/state/assistant` (macOS : sans
  tenir compte de la casse, comme APFS). Windows : `AppData\Roaming` entier (l'équivalent de `~/.config`),
  `AppData\Local\assistant`, `AppData\Local\m365*`, `.config`, `.ssh`, `.gnupg`, sans tenir compte de la casse.

## Installer la planification

Les planificateurs lancent `collecter` toutes les 5 min, `collecter --teams` chaque minute et `sauvegarder` une fois
par jour, comme les unités systemd. La fenêtre horaire (jours ouvrés, 8h-20h, heure locale) est décidée par le code, et
chaque passe prend un verrou : deux passes ne se chevauchent jamais. Aucun installateur n'**active** rien :
l'activation est la bascule, décidée avec le titulaire.

### Linux (poste d'origine, inchangé)

`systemd/installer.sh` copie les unités user, puis
`systemctl --user enable --now assistant-collecte.timer assistant-teams.timer assistant-sauvegarde.timer`.

### macOS (launchd)

Prérequis : Python **3.12 ou plus** (python.org ou Homebrew ; le `python3` d'Apple, en 3.9, est refusé).

```sh
sh plateforme/macos/installer.sh                 # ou ASSISTANT_PYTHON=/chemin/python3.12 sh plateforme/macos/installer.sh
```

Il crée `~/.config/assistant`, `~/.config/m365`, `~/.local/state/assistant/journaux` et `~/.local/state/m365` en `700`,
puis copie dans `~/Library/LaunchAgents` les trois agents, avec le chemin du Python retenu et celui du dépôt :

| Agent | Commande | Période |
|---|---|---|
| `local.assistant.collecte` | `collecter` | toutes les 5 min (`StartInterval` 300) |
| `local.assistant.teams` | `collecter --teams` | chaque minute (`StartInterval` 60) |
| `local.assistant.sauvegarde` | `sauvegarder` | chaque jour à 12h30, heure locale |

Priorité basse (`Nice` 15, `LowPriorityIO`, `ProcessType` Background), comme les unités systemd. La sortie standard
est jetée ; la sortie d'erreur va dans `~/.local/state/assistant/journaux/<agent>.log`.

Activer, puis arrêter :

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.assistant.collecte.plist   # idem teams, sauvegarde
launchctl bootout gui/$(id -u)/local.assistant.collecte
```

Le lanceur `bin/assistant` (le même que sous Linux) appelle le `python3` du `PATH` : sur un Mac, il doit être en
3.12 ou plus, sinon appeler `python3.12 -m assistant …` depuis la racine du dépôt.

### Windows (Planificateur de tâches)

Prérequis : Python **3.12** de python.org, **avec le lanceur `py`**.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File plateforme\windows\installer.ps1
```

Il :
1. vérifie Python 3.12 (`py -3.12`, ou `-Python C:\…\python.exe`) et le fuseau réglé : sans `[general] fuseau`, l'heure
   de Windows est suivie ; avec un nom IANA, Windows n'ayant pas de base de fuseaux lisible par Python, il installe au
   besoin le paquet **`tzdata`** (`pip install --user tzdata`) ;
2. crée `%APPDATA%\assistant`, `%APPDATA%\m365`, `%LOCALAPPDATA%\assistant`, `%LOCALAPPDATA%\m365` et y pose l'ACL ;
3. crée, **désactivées**, les tâches du dossier `\Assistant\` du Planificateur :

| Tâche | Commande | Période | Durée au plus |
|---|---|---|---|
| `\Assistant\collecte` | `collecter` | toutes les 5 min | 8 min |
| `\Assistant\teams` | `collecter --teams` | chaque minute | 3 min |
| `\Assistant\sauvegarde` | `sauvegarder` | chaque jour à 12h30 (rattrapée si le poste était éteint) | 30 min |

Elles lancent `pythonw.exe -X utf8 -m assistant …` (aucune fenêtre), répertoire de travail = racine du dépôt, priorité
basse, une seule instance à la fois, et seulement quand l'utilisateur a ouvert sa session. Activer, puis arrêter :

```powershell
Enable-ScheduledTask -TaskPath '\Assistant\' -TaskName collecte     # idem teams, sauvegarde
Disable-ScheduledTask -TaskPath '\Assistant\' -TaskName collecte
```

Le lanceur en ligne de commande est `bin\assistant.cmd` (`py -3.12 -m assistant`, en UTF-8).
L'installateur est rejouable : il repose l'ACL et recrée les tâches, désactivées.

## Se connecter à Microsoft 365

L'application a sa propre commande de connexion (l'ancien `m365/m365.py login`, hors du paquet, reste sur le poste d'origine pour le retour
arrière) :

1. poser `app.env` dans le dossier de configuration M365 (tableau ci-dessus) : `TENANT_ID=…` et `CLIENT_ID=…`,
   reçus par un canal sûr ;
2. `assistant connexion` (Windows : `bin\assistant.cmd connexion`) : la commande affiche une adresse
   (`https://microsoft.com/devicelogin`) et un code, à saisir dans le navigateur avec le compte du titulaire ; elle
   attend la validation (15 min au plus) puis écrit `token.json` (atomique, protégé) ;
3. `assistant connexion --etat` : validité, expiration et droits du jeton (lecture du fichier, sans appel réseau).

La connexion demande une liste **fixe** de droits (`auth.SCOPES_CONNEXION`) : `SCOPES_DEFAUT` plus
`Calendars.ReadWrite` et `Mail.ReadWrite`, rien de plus (le tenant interdit le consentement utilisateur : un droit hors
du consentement de l'administrateur bloquerait la connexion). Le jeton, le refresh token et le device code ne sont
jamais affichés ni rendus ; un refus de Microsoft rend son code `AADSTS…` et son message.
Le jeton se renouvelle seul ensuite ; s'il meurt, refaire `assistant connexion`.

Ordre conseillé : installateur (dossiers protégés) → `app.env` et `assistant.ini` → `connexion` → `etat` (droits,
protection) → activation de la planification.

## Limites

- **Recherche sémantique** : Linux et macOS seulement. Sous Windows, `[recherche] actif` vaut `0` par défaut,
  `recherche installer` refuse avec un message clair, et la recherche par mots exacts reste disponible.
- **Windows, journaux** : `pythonw` n'a pas de console, la sortie des tâches est perdue. Les passes en échec restent
  visibles dans la base : `assistant collecte etat`, `assistant etat` (`echecs_recents`).
- **Windows, session** : les tâches ne tournent que session ouverte (comme un agent launchd de l'utilisateur).
- **Windows, jeton sous `%APPDATA%`** : avec un profil itinérant (entreprise), ce dossier est copié
  sur le serveur du domaine ; sur un poste personnel ou Azure AD sans itinérance, rien ne sort du poste.
- **Windows, `AppData` redirigé** hors du profil : les dossiers interdits aux pièces jointes sont cherchés sous le
  profil (`%USERPROFILE%`) ; une redirection ailleurs n'est pas couverte.
- **macOS** : `StartInterval` ne rattrape pas les passes manquées pendant la veille (la suivante suffit) ; la
  sauvegarde manquée pendant la veille est lancée au réveil, pas si le Mac était éteint. Les journaux d'erreur
  (`journaux/*.log`) ne tournent pas. macOS affiche une notification « éléments d'arrière-plan ajoutés » à l'activation.
- **Sans pont de contrôle** : un titulaire sans pont de contrôle règle `[notification] mode = notes` ou `commande`.

## Ce qui n'a pu être vérifié que sous Linux

Le code a été écrit et testé sur le poste d'origine (Linux) : tests purs avec système simulé, CLI essayée dans un `HOME`
temporaire, `installer.sh` essayé hors macOS (substitution des gabarits, dossiers). Restent à vérifier sur un vrai poste :

- **macOS** : `installer.sh` (`plutil -lint`, `launchctl bootstrap`), les trois agents (périodes, `Nice`, journal
  d'erreur), `collecter` sous launchd ;
- **Windows** :
  - `installer.ps1` sous Windows PowerShell 5.1 (syntaxe jamais exécutée ici) ; le déclencheur répété sans
    `-RepetitionDuration` doit durer indéfiniment ;
  - l'ACL posée par SID, et sa relecture par `assistant etat` (sortie d'`icacls` en page de code OEM, compte Azure AD
    affiché `AzureAD\nom`) ;
  - le verrou `msvcrt` entre deux passes (une deuxième `collecter --teams` lancée pendant la première doit rendre
    « une autre collecte Teams est en cours ») et le verrou bloquant du renouvellement du jeton ;
  - `os.replace` du jeton et de la sauvegarde pendant qu'un autre processus lit le fichier ;
  - `bin\assistant.cmd` (accents à la console), `pythonw` dans les tâches ;
  - `tzdata` installé par l'installateur ;
- **les deux** : `assistant connexion` contre Microsoft (le flux est celui de `m365.py login`, testé avec un faux
  client HTTP seulement).
