> 🇫🇷 [Version française](fr/CONNECTEUR_IMAP.md)

# IMAP / SMTP Connector: Activation Guide

Accesses any standard mailbox over **IMAP** (`imaplib`) and **SMTP** (`smtplib`) using only the Python standard library — compatible with Fastmail, Proton Mail Bridge, iCloud Mail, Infomaniak, OVH, Postfix/Dovecot, and any RFC-5322 compliant mail provider.

Same SHA-256 Pre-Flight gate, same verified owner consent (`--parole`), same mandates and writing styles.
No email is sent unattended, and **by default nothing is sent at all**: Visum only appends drafts to your IMAP Drafts folder (`APPEND \Draft`).

## 1. Unified Multi-Space / Multi-Account Configuration

Visum manages **all your spaces, accounts, and connectors in a single SQLite database (`assistant.db`) and a single `assistant.ini`**, with strict space-level Pre-Flight isolation.

`~/.config/assistant/assistant.ini` (Windows: `%APPDATA%\assistant\assistant.ini`):

```ini
[espace.perso]
nom = Personal
categorie = perso
actif = 1

[compte.mail-perso]
espace = perso
provider = imap
identifiant = you@example.org
envoi_mode = brouillon

[notification]
mode = notes
```

> **Backward compatibility**: single-connector configs (`[connecteur] module = imap`) and simple multi-provider configs (`[connecteurs] actifs = m365, gmail, imap`) are fully supported. Set `actif = 0` under `[espace.<slug>]` to pause an entire space.

Target this account from the CLI:

```bash
visum connexion --compte mail-perso
visum collecter --compte mail-perso
visum collecter                      # collects all active accounts with per-account error isolation
```

*(Existing objects such as `mail fil --message ID`, `mail repondre`, and `piece lire` automatically route to the right account/connector without needing `--compte`.)*

## 2. Out-of-Repo Credentials (`app.env`)

Create `~/.config/imap/app.env` (folder `0700`, file `0600`; Windows: `%APPDATA%\imap\app.env`, user-SID ACLs). You can override the path with `VISUM_IMAP_ENV` (or `IMAP_ENV`).

```ini
IMAP_HOST=imap.example.org
IMAP_USER=you@example.org
IMAP_PASSWORD=your-app-specific-password

# Optional — defaults shown below
IMAP_SSL=1                 # 1 = IMAPS (993), starttls = STARTTLS (143), 0 = plaintext (not recommended)
IMAP_PORT=993
IMAP_FOLDER=INBOX
IMAP_DRAFTS_FOLDER=Drafts
IMAP_SENT_FOLDER=          # e.g. Sent — if set, also collected and receives copies of sent mail

SMTP_HOST=smtp.example.org # defaults to IMAP_HOST
SMTP_USER=you@example.org  # defaults to IMAP_USER
SMTP_PASSWORD=             # defaults to IMAP_PASSWORD
SMTP_SSL=1                 # 1 = SMTPS (465), starttls = STARTTLS (587), 0 = plaintext (not recommended)
SMTP_PORT=465

FROM_EMAIL=you@example.org # defaults to IMAP_USER
ENVOI=brouillon            # brouillon (safe default) | direct (only on explicit owner instruction)
```

> **Security**: `IMAP_PASSWORD` and `SMTP_PASSWORD` are never returned by `visum connexion --etat`, never logged, and never included in error messages. Always prefer an **app-specific password** over your main account password. Never commit `app.env` to any repository.

### Common Provider Presets

| Provider | `IMAP_HOST` / `IMAP_SSL` / `IMAP_PORT` | `SMTP_HOST` / `SMTP_SSL` / `SMTP_PORT` | Notes |
|---|---|---|---|
| **Fastmail** | `imap.fastmail.com` / `1` / `993` | `smtp.fastmail.com` / `1` / `465` | Use an App Password (`Settings → Privacy & Security`) |
| **iCloud Mail** | `imap.mail.me.com` / `1` / `993` | `smtp.mail.me.com` / `starttls` / `587` | App-specific password required; `IMAP_SENT_FOLDER=Sent Messages` |
| **Infomaniak** | `mail.infomaniak.com` / `1` / `993` | `mail.infomaniak.com` / `1` / `465` | `IMAP_SENT_FOLDER=Sent` |
| **Proton Mail Bridge** | `127.0.0.1` / `starttls` / `1143` | `127.0.0.1` / `starttls` / `1025` | Local bridge password & port from Proton Bridge |
| **Self-hosted (Dovecot/Postfix)** | `mail.yourdomain.org` / `1` / `993` | `mail.yourdomain.org` / `starttls` / `587` | Standard TLS certificate validated by Python `ssl` |

## 3. Connection & First Pass

```bash
visum connexion --etat --compte mail-perso   # offline config check (scopes & send mode, no network)
visum connexion --compte mail-perso          # tests IMAP login & folder access (read-only)
visum collecte amorcer --compte mail-perso   # marks existing messages as "closed", no wake-ups
visum collecter --compte mail-perso          # collects new UIDs without ever marking messages read
```

Collection opens IMAP folders with `SELECT ... (READ-ONLY)` so unread flags on your mailbox are never altered.

## 4. Reading, Searching & Writing

```bash
visum mail chercher "invoice" --compte mail-perso            # live IMAP SEARCH TEXT query
visum mail fil --message ID                                  # full thread (References / In-Reply-To)
visum preflight ouvrir --action mail --mail-operation repondre --message ID --sujet "…" --engagement non
visum preflight confirmer PF-N --texte "…"
visum mail repondre --message ID --texte "…" --preflight PF-N --parole "notes <id>" --brouillon
```

Every write builds the RFC-5322 / MIME payload, **parses it back in memory**, and strictly verifies recipients (including blacklist checks), attachments, and subject **before** any IMAP `APPEND` or SMTP `sendmail` call.

| Action | Requires | Effect |
|---|---|---|
| `… --simuler` | nothing | evaluates guardrails and shows planned calls, writes nothing |
| `… --brouillon` | confirmed pre-flight **and** validated proposal or consent (`--parole`) | MIME verified, appended to `IMAP_DRAFTS_FOLDER` (`\Draft`) — **not sent**; single-use per pre-flight |
| without `--brouillon`, `ENVOI=brouillon` | — | refused with `mode_brouillon` |
| without `--brouillon`, `ENVOI=direct` | confirmed pre-flight **and** validated proposal or consent (`--parole`) | MIME verified, sent via SMTP (and appended to `IMAP_SENT_FOLDER` if configured); never replayed on uncertain error |

`ENVOI=direct` should only be enabled on explicit instruction from the account owner.

## 5. Limitations

- **Email only**: no chat, no message reactions, no calendar (standard IMAP/SMTP only).
- **No historical backfill** (`collecte historique`); the cursor tracks up to the 500 most recent seen UIDs per pass.
- **Public mail domains** (`gmail.com`, `fastmail.com`, `icloud.com`, `proton.me`, `outlook.com`, etc.) have no "internal" domain: every recipient is flagged as external. Custom company/personal domains are automatically recognized as internal.
- **Maximum MIME payload**: 20 MB including attachments.
- **Single primary address** (`FROM_EMAIL`, defaulting to `IMAP_USER`): emails addressed only to unconfigured aliases do not trigger direct-recipient wakes.
- **Forwarding** quotes the original message in plain text and carries over file attachments (not inline HTML-embedded images).
- **Replies** set `In-Reply-To` and `References` headers for proper threading without quoting the original body.
