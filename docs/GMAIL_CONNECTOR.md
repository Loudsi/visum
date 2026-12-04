> 🇫🇷 [Version française](fr/CONNECTEUR_GMAIL.md)

# Gmail & Google Calendar Connector: Activation Guide

Accesses a Google account's emails through the Gmail API **and all accessible Google Calendars** (primary + shared calendars) through the Google Calendar API v3, using only the Python standard library. Same pre-flight gate, same authorization proofs (`--parole`), same mandates.
No email is sent unattended, and **by default nothing is sent at all**: the application only creates drafts.

**Not yet verified on a live Google account**: everything is proven by unit tests against an API double. The first live sign-in serves as acceptance testing.

## 1. Unified Multi-Space / Multi-Account Configuration

Visum runs **all your spaces, accounts, and connectors in a single SQLite database (`assistant.db`) and a single `assistant.ini`**, with strict space-level Pre-Flight isolation and cross-calendar conflict detection. You no longer need a separate `gmail.db` instance.

`~/.config/assistant/assistant.ini`:

```ini
[espace.pro]
nom = Company A
categorie = pro
actif = 1

[espace.perso]
nom = Personal
categorie = perso
actif = 1

[compte.m365-pro]
espace = pro
provider = m365
identifiant = you@company-a.example
envoi_mode = direct

[compte.google-perso]
espace = perso
provider = gmail
identifiant = you@gmail.com
envoi_mode = brouillon
; * = all non-hidden Google calendars (primary + shared); or comma-separated names/IDs
agendas = *

[notification]
mode = notes
```

> **Backward compatibility**: single-connector configs (`[connecteur] module = gmail`) and simple multi-provider configs (`[connecteurs] actifs = m365, gmail`) remain 100% supported. You can also pause an entire space (e.g., during holidays) by setting `actif = 0` under `[espace.<slug>]`.

Target or filter any space/account/tool from the CLI:

```bash
visum connexion --compte google-perso
visum collecter --compte google-perso
visum collecter                                  # collects all active accounts with per-account error isolation
visum agenda lister --jours 14                   # unified view + cross-calendar pro/personal conflicts
visum agenda lister --categorie perso --agenda "Family"
```

*(Existing objects such as `mail fil --message ID`, `mail repondre`, `piece lire`, and `agenda modifier` automatically route to the right account/connector without needing `--compte` or `--connecteur`.)*

## 2. Google OAuth client (once, by the account holder)

1. Open [Google Cloud Console](https://console.cloud.google.com/) and create a project.
2. Go to **APIs & Services** → enable **Gmail API** and **Google Calendar API**.
3. OAuth consent screen: type **External**, add your email address as a test user, scopes `gmail.readonly`, `gmail.compose`, and `https://www.googleapis.com/auth/calendar`.
4. Go to **Credentials** → **OAuth client ID** → type **Desktop app**.

These scopes are "restricted/sensitive" at Google: for personal use, clicking through the "unverified app" warning is expected. While the app stays in "Testing" status, Google expires refresh tokens after 7 days; moving it to "Production" avoids that expiration.

> **Upgrading an existing token**: if you already signed in before Google Calendar support was added, mail collection keeps working cleanly with a single warning. Re-run `visum connexion` once to grant the `calendar` scope and activate multi-calendar sync.

## 3. Out-of-repo files

`~/.config/assistant/gmail/app.env` (folder `700`, file `600`; custom directory via `ASSISTANT_GMAIL_DIR`):

```
CLIENT_ID=…
CLIENT_SECRET=…
ENVOI=brouillon
```

The OAuth token (`token.json`, mode `0600`) is written alongside it. None of these files ever go into a repository, ticket, or log.

## 4. Sign in and first pass

```bash
visum connexion          # prints a URL to open in a browser
visum connexion --etat   # granted scopes and send mode, offline
visum collecte amorcer   # marks existing messages as "closed", no wakes
visum collecter          # runs one pass (no --teams pass here)
```

If the browser is on a different device than the workstation: after granting consent, the `http://127.0.0.1:…` redirect page will not load; copy its full URL from the address bar and paste it into the terminal.

No systemd unit is shipped for a second instance: copy the 5-minute collection service and timer under a new name with the two environment variables above.

## 5. Reading and writing

```bash
visum mail chercher "from:paul@example.test newer_than:7d"   # live query
visum mail fil --message ID                                  # full thread
visum preflight ouvrir --action mail --mail-operation repondre --message ID --sujet "…" --engagement non
visum preflight confirmer PF-N --texte "…"
visum mail repondre --message ID --texte "…" --preflight PF-N --parole "notes <id>" --brouillon
```

| Action | Requires | Effect |
|---|---|---|
| `… --simuler` | nothing | shows refusals and planned calls, writes nothing |
| `… --brouillon` | confirmed pre-flight **and** validated proposal or authorization | draft created, read back, and compared — **not sent**; single-use per pre-flight |
| without `--brouillon`, `ENVOI=brouillon` | — | refused with `mode_brouillon` |
| without `--brouillon`, `ENVOI=direct` | confirmed pre-flight and validated proposal or authorization | draft, read-back, send; never replayed |

`ENVOI=direct` is only enabled on explicit instruction from the account holder.

### Multi-calendar Google Calendar commands

```bash
visum agenda lister --jours 14                                   # shows calendar name for shared calendars
visum agenda lister --agenda "Family"                            # filter by calendar name or ID
visum preflight ouvrir --action agenda --operation creer --agenda "Family" \
  --debut 2026-12-10T10:00 --fin 2026-12-10T11:00 --engagement oui
visum agenda confirmer PF-N --sujet "Dentist" --agenda "Family" \
  --debut 2026-12-10T10:00 --fin 2026-12-10T11:00
visum agenda creer --sujet "Dentist" --agenda "Family" \
  --debut 2026-12-10T10:00 --fin 2026-12-10T11:00 --preflight PF-N --parole "notes <id>"
```

All calendar writes (`creer`, `reunion`, `modifier`, `supprimer`, `repondre`) enforce the exact same pre-flight SHA-256 binding, mandate/commitment rules, and `--parole` verification as Microsoft 365. `--agenda` defaults to `primary`.

## 6. Limitations

- Email & Google Calendar only: no Google Chat, no message reactions.
- No historical backfill (`collecte historique`).
- Promotions, Social, Updates, and Forums tabs: collected, without raising wakes.
- A `gmail.com` mailbox has no "internal" domain: every recipient is flagged as external, with no name-based matching.
- Maximum draft size: 5 MB including attachments.
- Only the primary account address is known: an email sent to an alias does not trigger a wake.
- Forwarding quotes the original **in plain text** and carries over attachments, not inline images embedded in the body.
- Replies do not quote the original message; changing the subject splits the message out of the thread.
- Some core refusal messages still refer to "Outlook" or "Microsoft 365".
