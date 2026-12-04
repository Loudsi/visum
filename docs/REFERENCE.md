> 🇫🇷 [Version française](fr/README.fr.md)

# Visum — Technical Reference & CLI Catalog

*(CLI command: `visum` or `python3 -m visum`; the internal Python package `assistant` is retained for compatibility.)*

> **Role of this file**: complete operating reference and code map for Visum.
> For agent conduct and judgment, read [`guides/ASSISTANT.md`](../guides/ASSISTANT.md).
> **Action rules** (who may receive what, with what mark, on what user authorization) live in the code and local SQLite database — never in prose guides: the tool refuses and explains why.

Visum is a **headless, zero-port, zero-LLM** application. Its operator is a coding/assistant agent; the account holder interacts through their Teams self-chat ("notes chat") or an optional external control bridge (`ChannelBridge`). Written in Python 3.12 using only the standard library and SQLite.

**The account holder** (`titulaire` in the code, schema, and CLI) is the person whose messaging and calendar Visum manages. **A control bridge (`ChannelBridge`)** is an optional external messaging/thread CLI configured under `[bridge]` (`[notification] mode = bridge`); an account holder without a control bridge uses `[notification] mode = notes` (or `command`).

## Core Architecture

1. **Two scheduled passes**: `assistant-teams.timer` (**every minute**, 24/7) runs `visum collecter --teams` (Teams chats + notes chat + hot chats); `assistant-collecte.timer` (every 5 minutes) runs `visum collecter` (mail + calendar + indexing). Each pass has its own lock, 429 backoff, and cursor sections. During business hours (weekdays 8:00–20:00 local time), Visum reads Microsoft 365, stores everything in SQLite, evaluates urgency rules, and **only wakes the agent for 6 reasons**: `titulaire` (account holder message in notes chat), `canal_auto`, `urgent`, `sujet_a_cadrer`, `point` (8:00, 13:00, 17:00 — only if items exist), and `sante` (health alert). Outside business hours (nights, weekends), only the notes chat is polled (single Graph call, every 5 minutes) and only `titulaire` wakes are emitted (`collecte.notes_hors_creneau = 0` disables even that). **Conversation wakes wait for calm** (2 minutes of silence, max 1 deferral of 4 minutes, except in reactive mode).
2. **Signal-only wakes**: a wake notification carries only a wake ID and a reason (`wake N: reason`), never a summary. The code signals; the agent always reads the full source text.
3. **Full source reading**: the agent runs `visum reveil voir N --json` to retrieve full message text, context, and computed send mode.
4. **Notes chat (`48:notes`)**: the account holder's Teams self-chat is their direct channel to the assistant. Microsoft Graph signs every message in it under the account holder's name: messages prefixed with `🤖 Assistant` (or whose Graph ID is in `envoi.ref_message`) are classified as assistant (`de_titulaire=0`, closed, never wake); everything else is the account holder (`de_titulaire=1`, status `nouveau`, immediate `titulaire` wake). A message from the account holder in `48:notes` also serves as authorization proof: `--parole "notes <id>"`.
5. **Proposal & send pipeline**: `visum proposer` → `visum proposition decider` → `visum envoyer`. Nothing leaves the machine without passing both the policy matrix (`regles.controler_envoi`) **and** a confirmed pre-flight.
6. **Pre-flight write gate**: every external write (Teams message, reaction, email, calendar) is first **declared** (`preflight ouvrir`: channel, recipients, subject, `--engagement oui|non`, all mandatory). Visum returns all relevant context: applicable mode/mandate/mark, validated communication style, contact facts (including `suppose`/`deduit`/`a_qualifier` uncertainties), related decisions and lessons, recent channel messages, FTS5/semantic nearby context, and **each recipient's 3–4 most recent exchanges with the account holder across all channels in full text** (`echanges_personne`, `[preflight] echanges_n = 4`). The agent drafts its text and **confirms** (`preflight confirmer PF-N --texte …`), binding the exact payload via **SHA-256**. `envoyer`, `reagir`, `mail …`, and `agenda …` require `--preflight PF-N` (valid 20 minutes, **single-use**, atomically consumed in the send reservation transaction).
   - **Group chat member fingerprint**: for unguarded group chats, `preflight ouvrir` fetches live members (`GET /chats/{id}/members`) and displays them; `preflight confirmer` fetches them again and binds their SHA-256 fingerprint. Any member joining or leaving before send triggers a refusal (`membre_inattendu` or `preflight_membres_differents`).
   - **Thread moved mid-draft (`discussion_a_bouge`)**: at `preflight confirmer`, `envoyer`, and `reagir`, Visum re-reads the channel live (read-only) and refuses with exit code 3 + full text of any unseen incoming messages from others since pre-flight opened, forcing reconfirmation.
   - **Commitments (`--engagement oui|non`)**: never commit on the account holder's behalf (staffing, numbers, costs, meetings, ownership) without a mandate that explicitly enables `engagement` (`mandat poser --engagement`). `--engagement oui` without such a mandate is refused (`engagement_sans_mandat`).
   - **Just-in-time qualification (`qualification_requise`)**: whenever `preflight ouvrir` targets an unknown/unqualified recipient (missing trust level or role/relationship fact) or an unframed topic, Visum automatically deduces pre-filled proposals from existing signals (internal vs. external email domain, shared surname, observed `tu`/`vous` in prior exchanges, `pro`/`perso` space) and returns `qualification_requise` (pre-filled fields, factual clues, concise human confirmation questions, and ready-to-run commands). When `[preflight] qualification_a_chaud = 1` (or per-space under `[espace.<slug>]`), `preflight ouvrir` blocks with exit code `3` (`code: "qualification_requise"`) until confirmed — with `--qualifier-plus-tard` as an explicit escape hatch that logs a warning.
7. **Stateless session bootstrap**: `visum accueil [--court]` loads everything a fresh agent session needs strictly from the database (role, phase, kill switch, plain-language mandates, wakes, pending items, decisions, lessons, key people, styles pending validation, uncertain sends, urgency rules, pre-flight instructions). Read-only.

## Using the CLI

```
visum [--json] <object> <verb> [options]
```

(`--json` may appear anywhere in the command.)

**Exit codes**:
- `0` — success
- `2` — usage / configuration error
- `3` — **guardrail refusal** (policy, pre-flight, stale thread, missing authorization, etc.)
- `4` — external system error (Microsoft Graph, Gmail, or `ChannelBridge`)

With `--json`, every command emits a uniform envelope:
- Success: `{ok: true, commande, heure_locale, donnees, avertissements}`
- Refusal: `{ok: false, refus: {code, raison, regle}, refus_tous: […]}`

All timestamps are displayed in local time (`[general] fuseau` in `assistant.ini`, IANA name, or system timezone if empty); SQLite stores UTC.

### Command Catalog

| Area | Commands |
|---|---|
| **Status & digests** | `etat` (live token scopes, collection status, mandates, wakes), `a-traiter [--point [8h\|13h\|17h]]` (pure read), `point clore [--point 8h\|13h\|17h]` |
| **Wakes** | `reveil voir N` (marks acknowledged on first call; returns full text), `reveil clore N --suite agi\|rien`, `reveil lister`, `reveil tire [--message M]`, `reveil tire-bilan [--depuis YYYY-MM-DD]` |
| **Reading** | `message voir ID [--frais]`, `message chercher TEXT`, `piece lire ID`, `contexte message\|personne\|dossier ID` |
| **Classification** | `message qualifier ID --statut … --sujet … --dossier … --relance …` |
| **People & contacts** | `personne chercher TEXT` (phonetic/dictation tolerant), `voir`, `ajouter`, `alias`, `fait`, `confiance`, `sujet PERSON TOPIC [--role …] [--source …] [--retirer]` |
| **Inventory & dedup** | `personne inventaire [--tri volume\|recent\|nom] [--statut …] [--min-messages N] [--limite N] [--resume]`, `personne doublons [--limite N]`, `personne fusionner KEEP ABSORB [--a-sec] [--forcer-nature]`, `personne fusion-voir ID [--ids]` |
| **Exchanges** | `echanges --personne P [--n N \| --depuis 7j\|30j\|YYYY-MM-DD] [--canal ID\|TITLE\|TYPE]` (chronological full-text history across all channels, secrets redacted) |
| **Memory & topics** | `dossier ouvrir\|voir\|etat\|lister\|lier`, `journal`, `lecon`, `note`, `note lister [--sur table:id] [--tous]`, `note retirer ID --parole …`, `decision`, `lien chercher`, `sujet` |
| **Pre-flight (required for all writes)** | `preflight ouvrir [--canal C] --destinataire P --sujet S --engagement oui\|non [--message ID] [--action message\|reaction\|mail\|agenda]`, `preflight confirmer PF-N --texte T [--vu …]`, `preflight voir\|annuler\|lister`, `accueil [--court]` |
| **Messaging & reactions** | `registre noter`, `proposer [--exact]`, `proposer --personne P`, `envoyer --personne P`, `proposition decider\|lister\|voir`, `envoyer --preflight PF-N [--simuler] [--marque]`, `reagir --message ID --reaction 👍 --preflight PF-N [--retirer] [--parole …] [--simuler]` |
| **Email** | `preflight ouvrir --action mail --mail-operation transferer\|repondre\|creer --to ADDR\|PERSON [--cc …] [--joindre F] --sujet S --engagement oui\|non [--message ID]`, `preflight confirmer PF-N --texte T --objet O [--joindre F]`, `mail transferer\|repondre --message ID` / `mail creer --to … --objet O` (with `--texte\|--fichier --preflight PF-N (--proposition ID \| --parole …) [--brouillon] [--simuler]`), `mail chercher QUERY`, `mail fil --message ID` |
| **Calendar** | Reads: `agenda lister [--jours 7] [--du --au] [--conflits] [--sans-reponse] [--lire-source]`, `agenda conflits [--jours 14]`, `agenda en-attente`, `agenda decisions`, `agenda blocs [--tous]`. Local decisions: `agenda decision EVT --decision … [--raison] [--parole] [--serie]`, `agenda bloc lier\|proposer-retrait`. M365 writes (pre-flight required): `preflight ouvrir --action agenda --operation repondre\|creer\|reunion\|modifier\|supprimer …`, `agenda confirmer PF-N …`, `agenda repondre\|creer\|reunion\|modifier\|supprimer`, `agenda bloc retirer` |
| **Policy & mandates** | `mode voir`, `mode matrice`, `mandat poser\|confirmer\|refuser\|revoquer\|revoir\|lister\|suggestions`, `urgence`, `auto suspendre\|reprendre\|etat`, `phase`, `reveil entrants etat\|activer\|desactiver` |
| **Style** | `style importer --fichier props.json [--a-sec]`, `style amorcer`, `style a-valider`, `style valider\|refuser ID --parole …`, `style lister\|voir\|resoudre --personne X [--canal Y\|--canal-type T] [--sujet S]` |
| **Reactive channels & members** | `canal reactif CANAL [--minutes 30] [--retirer]`, `canal reactifs`, `canal lister`, `canal membres-rattacher [--a-sec]` |
| **Sender attribution** | `message emetteur-reprendre [--a-sec]`, `message emetteur ID --valeur titulaire\|assistant\|autrui [--parole …]` |
| **Hybrid search** | `recherche "<query>" [--types …] [--limite 10] [--depuis DD/MM] [--personne P] [--avec-automates]`, `recherche indexer [--budget-secondes N] [--tout] [--a-sec]`, `recherche etat`, `recherche installer [--a-sec] [--forcer]` |
| **Proactive learning** | `apprentissage signaux [--limite N] [--fenetre J] [--famille F] [--tous]`, `apprentissage marquer-fait`, `apprentissage reporter\|ignorer\|reinitialiser KEY` |
| **Routing (bridge mode)** | `router --personne P --sujet S`, `router --message ID`, `depot lister\|voir\|qualifier\|completer`, `routage couverture`, `sujet depot` |
| **Authorization & ops** | `parole verifier CHANNEL MSG`, `collecte amorcer\|historique\|etat`, `collecter [--teams]`, `connexion [--etat]`, `sauvegarder`, `envoi incertains\|resoudre`, `registre voir\|bilan`, `candidats`, `compte-rendu envois [--lecture]` |

### Pure-Read Guarantee

Every read command (`etat`, `a-traiter`, `reveil lister`, `message voir|chercher`, `contexte *`, `personne *`, `dossier voir|lister`, `mode voir|matrice`, `mandat lister|suggestions`, `registre voir|bilan`, `proposition lister|voir`, `canal lister|reactifs`, `compte-rendu envois --lecture`, `parole lister`, `urgence lister`, `auto etat`, `phase voir`, `collecte etat`, `echanges`, `recherche`) is **100% side-effect-free** and infinitely replayable.

Intentional exceptions (the only ones):
- `reveil voir N`: the first call records `pris_en_compte_le`.
- `piece lire ID`: downloads the attachment (mail `fileAttachment`, `.eml` `itemAttachment`, Teams shared drive item, or inline `hostedContents`/`cid:` image) into `~/.local/state/assistant/pieces/` (`0600`, max 100 MB) and records `lue_le`. If an email was moved to another folder (404), Visum resolves it once via `internetMessageId` and updates the stored Graph ID.
- `message voir ID --frais`: only writes if updating a stale Graph ID of a moved email.
- `compte-rendu envois` (without `--lecture`): marks auto-sends as reported.
- `reveil tire`: records the poll check in `historique`.
- Opening a database from an older schema version applies pending migrations once (`PRAGMA user_version`).

## Hardcoded Guardrails (`assistant/noyau/regles.py`)

- **Policy matrix**: `channel × person × topic → send_mode (auto | proposition | jamais) + mark (marquee | ninja)`. Most specific matching row wins; ties go to the most conservative rule. Default when no rule matches: `proposition`, `marquee` (configurable via `[general] marque_defaut = marquee|ninja`). Overriding `marquee` to `ninja` requires explicit user authorization and is forbidden on channels with a mandatory mark.
- **Mandates**: the only way to unlock `auto` mode. Lifecycle: `propose → actif → revoque | expire | refuse`. Activated only by verified user authorization (`--parole`). Monthly review via `mandat revoir`.
- **Single-send guarantee**: before any external write POST, Visum reserves a unique row in `envoi`. Certain 4xx failures release the reservation; uncertain failures (timeout, 5xx) keep the reservation locked and block any retry until the operator inspects Teams/Outlook and resolves it with `visum envoi resoudre ID --issue envoye|non_envoye`.
- **Incoming-message wakes**: during `adoption` phase with `reveil_message_entrant = 1`, every new message from a human (1-on-1 chat, direct `to` email, active/mentioned group chat — excluding bots/automates and Outlook `other`) raises a `message_entrant` wake.
- **Burst calm deferral**: candidate messages in a thread are held if the latest message from another person is less than 2 minutes old (single deferral, capped at 4 minutes), then grouped into one wake covering the entire burst. Bypassed for `48:notes` and for channels in **reactive mode** (`visum canal reactif CANAL --minutes 30`).
- **Teams reactions read-back**: the Teams pass periodically re-reads the last 10 messages of active chats (`reactions_par_passe = 2`, every 10 min) and closes messages that the account holder already reacted to (`emetteur = titulaire`), preventing redundant proposals.
- **Teams Markdown & size limit**: simple Markdown (`**bold**`, `*italic*`, `- ` lists, links, headings, tables, blockquotes, `---`) is rendered to escaped HTML. Messages exceeding 28,000 bytes of rendered HTML are refused (`message_trop_long`); warning above 24,000 bytes.

## Email Guardrails (`assistant/noyau/mail.py`, `assistant/services_mail.py`)

- **Never automatic**: no mandate can enable automatic email sending (`mail_auto_interdit`). Every email requires a validated proposal or verified user authorization.
- **Explicit recipients only**: `--to` and `--cc` declared at pre-flight are the exact recipients; original email recipients are never copied implicitly, and BCC is always empty.
- **Draft read-back before send**: every email (`transferer`, `repondre`, `creer`) creates a draft, attaches files (single POST up to 3 MB, Graph upload session up to 150 MB; warning above 20 MB), **reads the draft back from Graph**, compares normalized recipients and attachments against the pre-flight declaration, and aborts + deletes the draft on any mismatch (`destinataires_ecart`, `pieces_ecart`).
- **Blocked attachments**: files under `~/.config`, `~/.ssh`, `~/.gnupg`, `~/.local/state/m365*`, `~/.local/state/assistant` (or Windows equivalents), secret-looking filenames (`token`, `.env`, `id_rsa`, `*.key`, `*.pem`, `credentials`), and executable extensions (`[mail] extensions_interdites`) are strictly refused (`piece_interdite`).
- **Never marked on email**: the `🤖 Assistant` prefix is Teams-only; emails are always sent clean (`ninja`).

## Calendar (`assistant/noyau/agenda.py`, `assistant/services_agenda.py`)

- **Conflict detection**: strict overlap between active, non-declined, non-free events; all-day events count only when `busy` or `oof`.
- **On-demand lookup beyond 14 days**: events outside the 14-day collection window are fetched read-only on demand (`GET /me/events/{id}` or `iCalUId`) along with same-day events for conflict checking.
- **Explicit decisions**: `agenda decision` records `j_y_vais`, `je_n_y_vais_pas_sans_repondre`, `je_decline`, `je_delegue`, `a_decider`, or `provisoire`. Any write contradicting a user-stated decision (including "do not reply") is refused.
- **Blocks vs. meetings**: `agenda creer` creates a `[Bloc assistant]` hold with **zero attendees** (supports `--prive` and `--journee YYYY-MM-DD[..YYYY-MM-DD]`). `agenda reunion` creates a real meeting with explicit `--invite` / `--facultatif` attendees and a Teams link by default (`--sans-teams` for in-person). Accepting, tentative, creating a block, or creating a meeting always counts as `engagement = oui`.

## Notification Modes & `ChannelBridge` (`assistant/notification.py`, `assistant/pont.py`)

Configured in `~/.config/assistant/assistant.ini`:

```ini
[notification]
mode = notes            ; notes | command | bridge
commande_reveil =       ; command mode: executable + args (no shell)
delai_s = 30            ; command mode: timeout in seconds
plafond_heure = 20      ; notes / command modes: max writes/hour to notes chat
```

| Action | `notes` | `command` | `bridge` |
|---|---|---|---|
| Agent wake | `🤖 Assistant` line in `48:notes` | runs `commande_reveil … "<wake line>"` | `ChannelBridge` `wake` action |
| Proposal card (`proposer`) | card in `48:notes` | card in `48:notes` | `ChannelBridge` `ask` action |
| Auto-send report | in `48:notes` | in `48:notes` | `ChannelBridge` `post` action |
| User authorization (`--parole`) | `notes <id>` only | `notes <id>` only | `fil N msg M` (via `bridge` `read`) or `notes <id>` |
| `[bridge]` config required | No | No | Yes |

In `bridge` mode, `assistant/pont.py` invokes an external executable (`[bridge] bridge_cmd`) with a JSON request on stdin and reads a JSON response on stdout supporting 4 actions: `wake`, `post`, `ask`, and `read`. See [`TRIGGERS.md`](../TRIGGERS.md) for the exact JSON contract.

## Hybrid Local Search (`assistant/noyau/recherche.py`, `assistant/embeddings.py`)

100% local semantic + lexical search across messages, people, topics, folders, decisions, lessons, notes, and events:
- **Model**: quantized ONNX `multilingual-e5-small` (~118 MB, 384-dim float32 unit vectors), executed in a short-lived child process (`nice -n 15`, 2 threads, JSON-lines stdin/stdout) inside `~/.local/share/assistant/venv` — zero background daemon, zero open port, zero network calls after install.
- **Install**: `visum recherche installer` (Linux & macOS; optional — Visum runs cleanly without it using FTS5).
- **Ranking**: Reciprocal Rank Fusion (`k=60`) across 4 lists: semantic messages, semantic cards, FTS5 lexical messages, and lightweight lexical cards. Bot/automate messages are demoted (`×0.5` cosine) and excluded from pre-flight `contexte_proche`.
- **Secret redaction**: `masquer_secrets` masks passwords, tokens, bearer headers, JWTs, API keys, and 32+ char hex/base64 strings (`••••`) in all search snippets and pre-flight excerpts before truncation.

## Database & Storage

- **SQLite database**: `~/.local/state/assistant/assistant.db` (WAL mode, `0600`, 45 versioned tables, FTS5 on messages, migrations in `assistant/noyau/schema.py`).
- **Backups**: daily consistent SQLite backup (`visum sauvegarder`, keeps 5 copies in `~/.local/state/assistant/sauvegardes/`).
- **Config & secrets**: `~/.config/assistant/assistant.ini` (no secrets); `~/.config/m365/app.env` and `token.json` (`0600`, out of repo).
- **Per-OS paths & installers**: see [`docs/PLATFORMS.md`](PLATFORMS.md).

## Connectors

Microsoft 365 is the default connector (`[connecteur] module = m365`), isolated behind `assistant/connecteurs/base.py` and `assistant/connecteurs/registre.py`:
- **Microsoft 365** (`m365`): Teams 1-on-1/group chats, notes chat, Outlook mail (read, reply, forward, create, drafts, attachments), Calendar (read, conflicts, respond, blocks, meetings).
- **Gmail** (`gmail`): email-only connector on a separate instance, draft-only by default (`ENVOI=brouillon`). See [`docs/GMAIL_CONNECTOR.md`](GMAIL_CONNECTOR.md).

## Code Map

```text
visum/                         Public CLI entry point (`visum`, `python3 -m visum`)
assistant/noyau/               Pure functional core (no I/O):
                                 schema.py (migrations), depot.py (sole DB write layer),
                                 regles.py, preflight.py, mail.py, agenda.py, chat.py,
                                 reactions.py, echanges.py, style.py, recherche.py,
                                 apprentissage.py, fusion.py, inventaire.py, routage.py,
                                 emetteur.py, texte.py, temps.py, noms.py, tire.py
assistant/connecteurs/         base.py (contract), registre.py (active connector)
assistant/connecteurs/m365/    auth, connexion, graph, analyse (pure), connecteur
assistant/connecteurs/gmail/   auth, connexion (OAuth PKCE), api, analyse (pure), connecteur
assistant/                     cli.py, collecte.py, historique.py, pont.py, notification.py,
                               paroles.py, sauvegarde.py, plateforme.py, embeddings.py,
                               i18n.py, locales/{en,fr}.json, services_*.py (command handlers)
bin/                           visum, visum.cmd (CLI launchers)
systemd/                       Linux systemd user units + installer.sh
plateforme/macos/              macOS launchd agents + installer.sh
plateforme/windows/            Windows Task Scheduler + ACL installer.ps1
tests/                         Pure unit test suite (`python3 -m unittest discover -s tests`)
```

## Known Limitations

- **Pre-flight boundary**: Visum enforces pre-flight across all its own commands and connector methods, and `visum etat` audits `ecritures.log` against DB `envoi` rows over 24 h. It cannot stop an external script that reads `token.json` directly and calls Graph bypassing Visum.
- **Teams channel messages**: often blocked (403) on corporate tenants; reported in `visum etat`.
- **Meeting transcripts**: disabled by most tenants; not collected.
- **Reactive mode**: accelerates Teams thread wakes only (emails remain on the 5-minute pass; inactive outside business hours).
- **Notes chat (`48:notes`)**: Graph `/members` returns 400 on self-chats; send verification uses the exact `N:notes` identifier, and sender attribution relies on the `🤖 Assistant` prefix plus `envoi.ref_message`.
