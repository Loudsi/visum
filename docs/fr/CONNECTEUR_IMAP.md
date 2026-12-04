> 🇬🇧 [English version](../IMAP_CONNECTOR.md)

# Connecteur IMAP / SMTP : activation

Accède à toute boîte mail standard via **IMAP** (`imaplib`) et **SMTP** (`smtplib`), en pure bibliothèque standard Python — compatible Fastmail, Proton Mail Bridge, iCloud Mail, Infomaniak, OVH, Postfix/Dovecot et tout fournisseur conforme RFC-5322.

Mêmes garde-fous `preflight` (SHA-256), mêmes paroles vérifiées (`--parole`), mêmes mandats et styles d'écriture.
Aucun mail ne part seul, et **par défaut rien ne part du tout** : Visum dépose uniquement un brouillon dans le dossier Brouillons IMAP (`APPEND \Draft`).

## 1. Configuration unifiée multi-espaces / multi-comptes

Visum gère **tous vos espaces, comptes et connecteurs dans une seule base SQLite (`assistant.db`) et un seul `assistant.ini`**, avec cloisonnement strict du Pre-Flight par espace.

`~/.config/assistant/assistant.ini` (Windows : `%APPDATA%\assistant\assistant.ini`) :

```ini
[espace.perso]
nom = Personnel
categorie = perso
actif = 1

[compte.mail-perso]
espace = perso
provider = imap
identifiant = vous@exemple.org
envoi_mode = brouillon

[notification]
mode = notes
```

> **Rétrocompatibilité** : les configurations mono-connecteur (`[connecteur] module = imap`) ou multi-connecteurs simples (`[connecteurs] actifs = m365, gmail, imap`) restent 100 % prises en charge. Passez `actif = 0` sous `[espace.<slug>]` pour mettre en pause tout un espace.

Cibler ce compte depuis la CLI :

```bash
visum connexion --compte mail-perso
visum collecter --compte mail-perso
visum collecter                      # collecte tous les comptes actifs (isolation d'erreur par compte)
```

*(Toute opération sur un objet existant — `mail fil --message ID`, `mail repondre`, `piece lire` — route automatiquement vers le bon compte/connecteur sans avoir à préciser `--compte`.)*

## 2. Identifiants hors dépôt (`app.env`)

Créer `~/.config/imap/app.env` (dossier en `0700`, fichier en `0600` ; Windows : `%APPDATA%\imap\app.env`, ACL utilisateur). Le chemin est personnalisable via `VISUM_IMAP_ENV` (ou `IMAP_ENV`).

```ini
IMAP_HOST=imap.exemple.org
IMAP_USER=vous@exemple.org
IMAP_PASSWORD=votre-mot-de-passe-application

# Optionnels — valeurs par défaut ci-dessous
IMAP_SSL=1                 # 1 = IMAPS (993), starttls = STARTTLS (143), 0 = clair (déconseillé)
IMAP_PORT=993
IMAP_FOLDER=INBOX
IMAP_DRAFTS_FOLDER=Drafts
IMAP_SENT_FOLDER=          # ex. Sent — si renseigné, aussi collecté et reçoit la copie des envois SMTP

SMTP_HOST=smtp.exemple.org # défaut : IMAP_HOST
SMTP_USER=vous@exemple.org # défaut : IMAP_USER
SMTP_PASSWORD=             # défaut : IMAP_PASSWORD
SMTP_SSL=1                 # 1 = SMTPS (465), starttls = STARTTLS (587), 0 = clair (déconseillé)
SMTP_PORT=465

FROM_EMAIL=vous@exemple.org # défaut : IMAP_USER
ENVOI=brouillon             # brouillon (défaut sûr) | direct (uniquement sur ordre explicite)
```

> **Sécurité** : `IMAP_PASSWORD` et `SMTP_PASSWORD` ne sont jamais renvoyés par `visum connexion --etat`, jamais journalisés et jamais inclus dans un message d'erreur. Utilisez toujours un **mot de passe d'application** dédié plutôt que le mot de passe principal. Ne committez jamais `app.env`.

### Exemples de fournisseurs courants

| Fournisseur | `IMAP_HOST` / `IMAP_SSL` / `IMAP_PORT` | `SMTP_HOST` / `SMTP_SSL` / `SMTP_PORT` | Remarques |
|---|---|---|---|
| **Fastmail** | `imap.fastmail.com` / `1` / `993` | `smtp.fastmail.com` / `1` / `465` | Créer un mot de passe d'application (`Settings → Privacy & Security`) |
| **iCloud Mail** | `imap.mail.me.com` / `1` / `993` | `smtp.mail.me.com` / `starttls` / `587` | Mot de passe d'application requis ; `IMAP_SENT_FOLDER=Sent Messages` |
| **Infomaniak** | `mail.infomaniak.com` / `1` / `993` | `mail.infomaniak.com` / `1` / `465` | `IMAP_SENT_FOLDER=Sent` |
| **Proton Mail Bridge** | `127.0.0.1` / `starttls` / `1143` | `127.0.0.1` / `starttls` / `1025` | Mot de passe et ports locaux fournis par Proton Bridge |
| **Auto-hébergé (Dovecot/Postfix)** | `mail.votredomaine.org` / `1` / `993` | `mail.votredomaine.org` / `starttls` / `587` | Certificat TLS validé par `ssl` de Python |

## 3. Connexion et première passe

```bash
visum connexion --etat --compte mail-perso   # vérification hors ligne (droits et mode d'envoi, sans réseau)
visum connexion --compte mail-perso          # teste la connexion IMAP et l'accès au dossier (lecture seule)
visum collecte amorcer --compte mail-perso   # l'existant est enregistré « clos », aucun réveil
visum collecter --compte mail-perso          # collecte les nouveaux UID sans jamais marquer lu
```

La collecte ouvre les dossiers IMAP en mode `readonly=True` : l'état lu/non lu de votre boîte n'est jamais modifié.

## 4. Lire, chercher et écrire

```bash
visum mail chercher "facture" --compte mail-perso            # recherche IMAP SEARCH TEXT à la source
visum mail fil --message ID                                  # tout le fil (References / In-Reply-To)
visum preflight ouvrir --action mail --mail-operation repondre --message ID --sujet "…" --engagement non
visum preflight confirmer PF-N --texte "…"
visum mail repondre --message ID --texte "…" --preflight PF-N --parole "notes <id>" --brouillon
```

Chaque écriture construit le message RFC-5322 / MIME, **le relit en mémoire** et compare strictement destinataires (avec contrôle de liste noire), pièces jointes et sujet **avant** tout appel IMAP `APPEND` ou SMTP `sendmail`.

| Geste | Exige | Effet |
|---|---|---|
| `… --simuler` | rien | évalue les garde-fous et montre les appels prévus, n'écrit rien |
| `… --brouillon` | pre-flight confirmé **et** proposition validée ou parole (`--parole`) | MIME vérifié, déposé dans `IMAP_DRAFTS_FOLDER` (`\Draft`) — **non envoyé** ; une seule fois par pre-flight |
| sans `--brouillon`, `ENVOI=brouillon` | — | refus `mode_brouillon` |
| sans `--brouillon`, `ENVOI=direct` | pre-flight confirmé **et** proposition validée ou parole (`--parole`) | MIME vérifié, envoyé via SMTP (et archivé dans `IMAP_SENT_FOLDER` si configuré) ; jamais rejoué sur erreur incertaine |

`ENVOI=direct` ne se pose que sur ordre explicite du titulaire.

## 5. Limites

- **Mails seuls** : ni chat, ni réactions, ni agenda (IMAP/SMTP standard uniquement).
- **Pas de rattrapage historique** (`collecte historique`) ; le curseur mémorise jusqu'aux 500 derniers UID vus.
- **Domaines publics** (`gmail.com`, `fastmail.com`, `icloud.com`, `proton.me`, `outlook.com`, etc.) : pas de domaine « interne », tout destinataire est signalé comme externe. Les domaines propres d'entreprise ou personnels sont reconnus comme internes.
- **Taille maximale MIME** : 20 Mo pièces jointes comprises.
- **Une seule adresse principale** (`FROM_EMAIL`, par défaut `IMAP_USER`) : un mail adressé uniquement à un alias non configuré ne déclenche pas de réveil destinataire direct.
- **Un transfert** cite l'original en texte brut et reprend ses pièces jointes (pas les images intégrées dans le corps HTML).
- **Une réponse** renseigne les en-têtes `In-Reply-To` et `References` pour conserver le fil, sans citer le corps du message d'origine.
