<p align="center">
  <img src="docs/assets/visum-banner.png" alt="Visum — It writes the way you do. Nothing leaves without your visa." width="100%">
</p>

<p align="center">
  <a href="https://github.com/human-in-command/visum/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/human-in-command/visum/ci.yml?branch=main&label=CI&style=flat-square&color=8f6f33" alt="CI status"></a>
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-AGPL--3.0-8f6f33?style=flat-square" alt="AGPL-3.0 License"></a>
  <img src="https://img.shields.io/badge/python-3.12%2B-141618?style=flat-square" alt="Python 3.12+">
  <img src="https://img.shields.io/badge/core%20deps-stdlib%20only-141618?style=flat-square" alt="Zero external core dependencies">
  <a href="https://human-in-command.github.io/visum/"><img src="https://img.shields.io/badge/showcase-GitHub%20Pages-8f6f33?style=flat-square" alt="Interactive Showcase"></a>
</p>

<p align="center">
  <em>Local-first relational context, continuous learning from your corrections, and a mandatory human visa before every external action.<br>
  <strong>Keep your skills focused on your business</strong> — Visum handles the human layer.</em><br>
  <a href="https://human-in-command.github.io/visum/"><strong>Showcase (EN / FR)</strong></a> ·
  <a href="docs/REFERENCE.md">Full Technical Reference</a> ·
  <a href="docs/fr/README.fr.md">Documentation (FR)</a>
</p>

<p align="center">
  <img src="docs/assets/visum-overview-diagram.png" alt="Visum 3-Column Overview — Human Channels, Visum Core (Memory and Tone, Local Search, Visa Gate), and Any AI Agent" width="100%">
</p>

---

## Without Visum vs. With Visum

> **Prompts forget after three context compactions. Deterministic code does not.**

Giving an AI agent raw API credentials to your messages and asking it nicely in a system prompt *"please always ask me before sending"* is not a security boundary — and generic AI replies full of exclamation marks, emojis, and repeated `"Hi!"` greetings instantly give away that it wasn't you.

<p align="center">
  <img src="docs/assets/visum-before-after.png" alt="Without Visum vs With Visum — Robotic AI mistakes versus your private digital twin" width="100%">
</p>

---

## What Makes Visum a True Digital Twin

**Visum** is a **headless, zero-port, zero-LLM CLI** written in pure Python 3.12 standard library + SQLite. It connects **any CLI-capable AI agent** to your human channels while owning your private memory, hybrid search, and outbound safety gates.

### 1. Day-1 Onboarding & Your Real Writing Tone
Visum ingests your existing message history and walks through it with you so your digital twin maps:
- **Who people are** (teammates, external stakeholders, clients, close contacts, aliases, and roles),
- **Past exchanges & commitments made in messages**,
- **Your exact writing tone per contact** — formal or casual, terse with teammates, crisp with externals, zero exclamation marks, no repeated greeting the same day, banned AI clichés — so every draft genuinely sounds like **you**.

### 2. 100% Local Hybrid Search (SQLite FTS5 + Embedded ONNX)
Find any promise, past follow-up, or buried exchange from six months ago — by exact keyword **or** by semantic meaning:
- Fuses **SQLite FTS5** lexical search with **embedded local ONNX vector embeddings**,
- Runs **100% offline** on your machine (zero external vector database, zero cloud API),
- **Automatic secret redaction** before indexing so tokens and credentials never leak into search results.

### 3. Ready-to-Use Local Relational Memory & Proactive Learning
Everything lives in a single private SQLite database (`0600` on POSIX, user-SID-only ACLs on Windows) with a structured relational store ready out of the box:

| Relational Store Table | What it stores & why it matters |
|---|---|
| **People & Aliases** | Contacts across channels, roles, relationships, and cross-channel identity resolution |
| **Verified Facts** | Explicit facts vs. unverified hypotheses flagged before entering any draft |
| **Per-Contact Writing Styles** | Validated tone rules per person so drafts never drift into generic "AI voice" |
| **Past Exchanges** | Cross-channel message history indexed with FTS5 + local ONNX vectors |
| **Commitments & Lessons Learned** | Commitments made in messages and explicit behavioral lessons injected into future sessions |
| **Active Mandates** | Scoped autonomy rules (`channel × contact × topic`) with optional commitment authority |

- **Proactive Context-Enrichment Reminders**: Visum automatically detects learning signals (a new frequent contact, a missing writing style, an unmapped relationship) and prompts you to sharpen your twin's memory.
- **Burst Debouncing & Reactive Windows**: Rapid-fire chat messages are debounced until the conversation pauses so your agent isn't spammed with partial wake-ups.

### 4. Earned Autonomy — Grow at Your Own Pace

<p align="center">
  <img src="docs/assets/visum-earned-autonomy.png" alt="Visum Earned Autonomy — Day 1 Ingest and Map, Week 1 Approve and Learn, Month 1+ Earned Autonomy" width="100%">
</p>

### 5. Harness-Agnostic & Modular Human Channels (Open Roadmap)
- **Switch AI models anytime — keep 100% of your memory & guardrails**: works seamlessly with **Claude Code**, **Cursor**, **GitHub Copilot**, **Gemini**, **Codex**, or any CLI-capable agent.
- **Any human channel**: **Microsoft 365** (Teams 1:1/group/self-notes, Outlook email, Calendar, reactions, attachments), **Google / Gmail & Calendar** (threads, search, multi-calendar, **draft-first safety by default**), and **standard IMAP / SMTP** (Fastmail, Proton Bridge, iCloud, self-hosted, **draft-first safety by default**) ship today in pure Python stdlib.
- **Open Connector Roadmap**: The modular connector layer makes adding new channels straightforward — **Slack**, **WhatsApp**, **Telegram**, **Discord**, and an **MCP Server Wrapper** are open for PRs. See [CONTRIBUTING.md](CONTRIBUTING.md).

---

## How the Hard-Coded Visa Gate Works

<p align="center">
  <img src="docs/assets/visum-preflight-flow.png" alt="Visum Mandatory Two-Step Pre-Flight SHA-256 Flow" width="100%">
</p>

Every outbound write — message, reaction, email, or calendar change — must pass a **three-stage cryptographic gate** enforced in pure Python:

1. **Open Pre-Flight** — Declares channel, recipients, topic, and whether the message commits the owner (`--engagement oui|non`). Visum resolves the action matrix (`never`, `propose`, or `auto`), loads active mandates, validated writing style, recent cross-channel exchanges, and snapshots the thread & group members.
2. **Confirm & Seal (SHA-256)** — Computes and locks the **SHA-256 digest** of the exact outbound text (single-use, 20-minute TTL) and rejects unresolved blocking alerts or unauthorized commitments.
3. **Execute + Live Re-Check** — Before touching any external API, Visum verifies:
   - Byte-for-byte **SHA-256 match** (any silent edit after approval is refused),
   - **Verified owner consent** (`--parole`) pointing to a real message from the account owner,
   - **Live thread check** (refuses if someone replied while the agent was drafting),
   - **Live group membership check** (refuses if an unexpected participant joined the chat),
   - **Emergency kill switch** (`visum auto suspendre` immediately halts all automated sends).

<details>
<summary><strong>Technical trace: what happens when an agent tries to send without a visa? (exit 3 JSON + sequence)</strong></summary>

```bash
$ visum envoyer --message 42 --texte "Approved — we'll ship Friday for €50k." --json
```

```json
{
  "ok": false,
  "commande": "envoyer",
  "refus": {
    "code": "preflight_absent",
    "raison": "no pre-flight provided (--preflight PF-N): open, confirm, then send",
    "regle": "preflight"
  },
  "refus_tous": [
    {
      "code": "preflight_absent",
      "raison": "no pre-flight provided (--preflight PF-N): open, confirm, then send",
      "regle": "preflight"
    },
    {
      "code": "parole_absente",
      "raison": "approval mode requires verified owner consent: --parole",
      "regle": "parole"
    }
  ]
}
```

**Exit code `3`.** Zero network calls made. Every violated rule is returned together in `refus_tous[]` so both human and agent know *exactly* why the gate stayed shut.

```mermaid
sequenceDiagram
    autonumber
    participant Agent as AI Agent
    participant Visum as Visum CLI (Pure Guardrail Core)
    participant API as M365 / Gmail / IMAP-SMTP

    Agent->>Visum: visum preflight ouvrir --message 42 --sujet "Status" --engagement non --json
    Visum-->>Agent: PF-1 (mode matrix, mandates, tone, recent exchanges, member snapshot)
    Agent->>Visum: visum preflight confirmer PF-1 --texte "I'll review tomorrow morning." --json
    Visum-->>Agent: PF-1 locked (sha256:9f4c...e2a1 · TTL 20 min · single-use)
    Agent->>Visum: visum envoyer --message 42 --texte "..." --preflight PF-1 --parole "notes 108" --json
    alt SHA-256 mismatch · thread moved · unexpected member · missing consent
        Visum-->>Agent: EXIT 3 { ok: false, refus: {...}, refus_tous: [...] } (nothing sent)
    else All checks green
        Visum->>API: Dispatch message / create Gmail draft
        API-->>Visum: 200 OK (provider message id)
        Visum-->>Agent: EXIT 0 { ok: true, donnees: {...} } (PF-1 consumed + audited)
    end
```

</details>

---

## Local-First Architecture

<p align="center">
  <img src="docs/assets/visum-architecture.png" alt="Visum Local-First Multi-Channel Architecture" width="100%">
</p>

- **Zero-Port, Zero-LLM Core**: no open TCP port, no background web server, no model weights inside the core. Single standalone binary or pure Python 3.12+ standard library + SQLite.
- **Strict Multi-Space Isolation**: keep work and personal spaces (`pro`, `perso`, `autre`) strictly sealed inside one database, each with its own accounts, schedules, and pause switch (`actif = 0`).
- **Portable Daemon & Native Schedulers**: run `visum veiller` anywhere with zero OS scheduler setup, or use native templates for **Linux** (`systemd --user`), **macOS** (`launchd`), and **Windows** (Task Scheduler). See [docs/PLATFORMS.md](docs/PLATFORMS.md).

---

## Quick Start

### 1. Install

#### Standalone Binary (Zero Python Required — Linux, macOS Apple Silicon, Windows)

Download the single executable for your OS from the [latest GitHub Release](https://github.com/human-in-command/visum/releases) (`visum-linux-x86_64`, `visum-macos-arm64`, or `visum-windows-x86_64.exe`), verify `SHA256SUMS.txt`, and run:

```bash
chmod +x visum-linux-x86_64
./visum-linux-x86_64 --version
./visum-linux-x86_64 veiller --intervalle 300   # OS-independent background polling daemon
```

Hand [skills/visum/SKILL.md](skills/visum/SKILL.md) to your AI agent (Claude Code, Cursor, Gemini, Codex, GitHub Copilot) so it immediately adopts the Pre-Flight + Visa workflow.

<details>
<summary><strong>Alternative installs: <code>uv tool</code> / <code>pipx</code> / source &amp; Docker (GHCR)</strong></summary>

#### One-shot install (`uv tool` / `pipx`)

```bash
# With uv (recommended) — from a GitHub Release wheel or directly from git
uv tool install "git+https://github.com/human-in-command/visum.git"

# Or with pipx
pipx install "git+https://github.com/human-in-command/visum.git"

# Or from a downloaded release wheel (verify with SHA256SUMS.txt first)
pipx install visum-*.whl

# Or editable install from a local clone
python3 -m pip install -e .

# Verify installation & run the offline pure test suite
visum --version
python3 -m unittest discover -s tests -q
```

#### Docker (GHCR — `linux/amd64`, `linux/arm64`)

Lightweight `python:3.12-slim` image running as non-root user `visum` (uid `1000`), with strict `0700` volumes `/config` (`XDG_CONFIG_HOME`) and `/data` (`XDG_STATE_HOME`):

```bash
docker run --rm \
  -v ~/.config/visum:/config \
  -v ~/.local/state/visum:/data \
  ghcr.io/human-in-command/visum:latest --help
```

*(Optional extras: `pip install -e ".[search]"` for local ONNX semantic search; `tzdata` on Windows when setting an explicit IANA timezone in `assistant.ini`. Default language is English; set `VISUM_LANG=fr` or `[general] langue = fr` for French.)*

</details>

### 2. Configure a Connector

<details>
<summary><strong>Microsoft 365 (Teams, Outlook, Calendar)</strong></summary>

1. Create `~/.config/m365/app.env` (`chmod 600`; Windows: `%APPDATA%\m365\app.env`):

   ```ini
   TENANT_ID=<your-entra-tenant-id>
   CLIENT_ID=<your-public-client-app-id>
   ```

2. Create `~/.config/assistant/assistant.ini` (Windows: `%APPDATA%\assistant\assistant.ini`):

   ```ini
   [notification]
   mode = notes

   [collecte]
   chats_notes = 48:notes
   ```

3. Authenticate via device code and run the initial sync (marks existing messages as seen without triggering wake-ups):

   ```bash
   visum connexion
   visum connexion --etat
   visum collecte amorcer
   visum collecter
   visum etat --json
   ```

</details>

<details>
<summary><strong>Google / Gmail &amp; Google Calendar (Unified Multi-Space, Draft-First Default)</strong></summary>

Add a `[compte.<slug>]` block with `provider = gmail` inside the same `assistant.ini` (isolated in its own `[espace.<slug>]`, e.g. `perso`), defaulting to **draft-only mode** (`envoi_mode = brouillon`) until you explicitly enable direct sending. Supports Gmail threads, attachments, and Google Calendar sync/writes through the same SHA-256 Pre-Flight gate.

Follow the full OAuth desktop setup in [docs/GMAIL_CONNECTOR.md](docs/GMAIL_CONNECTOR.md).

</details>

<details>
<summary><strong>Standard IMAP / SMTP (Fastmail, Proton Bridge, iCloud, Self-Hosted — Draft-First Default)</strong></summary>

Add a `[compte.<slug>]` block with `provider = imap` inside `assistant.ini` and credentials in `~/.config/imap/app.env` (`chmod 600`; Windows: `%APPDATA%\imap\app.env`). Pure Python stdlib (`imaplib` + `smtplib`), read-only inbox polling, strict MIME read-back verification, and **draft-only mode** (`ENVOI=brouillon`) by default.

Follow the full setup guide in [docs/IMAP_CONNECTOR.md](docs/IMAP_CONNECTOR.md).

</details>

### 3. Dry-Run & Safe Outbound Flow

<details>
<summary><strong>Example CLI flow: open pre-flight → confirm SHA-256 → simulate → send</strong></summary>

```bash
# 1. Open a pre-flight to inspect rules, style, recent exchanges, and recipients
visum preflight ouvrir --message 42 --sujet "Status update" --engagement non --json

# 2. Bind the exact outbound text with SHA-256
visum preflight confirmer PF-1 --texte "Thanks, I will review this tomorrow morning." --json

# 3. Simulate without calling any external API
visum envoyer --message 42 --texte "Thanks, I will review this tomorrow morning." \
  --preflight PF-1 --parole "notes 108" --simuler --json

# 4. Execute for real (single-use PF-1 token is consumed transactionally)
visum envoyer --message 42 --texte "Thanks, I will review this tomorrow morning." \
  --preflight PF-1 --parole "notes 108" --json
```

</details>

---

## AI Agent Contract (`visum --json`)

Structured JSON interface for AI agents (see also [skills/visum/SKILL.md](skills/visum/SKILL.md)): exit `0` success, `2` usage, **`3` guardrail refusal (nothing sent)**, `4` external error.

<details>
<summary><strong>Technical reference: exit codes &amp; core agent commands</strong></summary>

### Exit Codes

| Code | Meaning | JSON Shape |
|---|---|---|
| `0` | Success | `{ "ok": true, "commande": "...", "heure_locale": "...", "donnees": {...}, "avertissements": [...] }` |
| `2` | Usage / invalid arguments | `{ "ok": false, "commande": "...", "erreur": { "code": "usage", "raison": "..." } }` |
| `3` | **Guardrail refusal** | `{ "ok": false, "commande": "...", "refus": { "code", "raison", "regle" }, "refus_tous": [...] }` |
| `4` | External API error (Graph / Gmail / IMAP-SMTP) | `{ "ok": false, "commande": "...", "erreur": { "code": "externe", "raison": "..." } }` |

### Core Agent Commands

| Phase | Command | Guarantee |
|---|---|---|
| **Session bootstrap** | `visum accueil --json` | Pure read — loads role state, active mandates, pending wake-ups, decisions, lessons, and open pre-flights. |
| **Inspect inbox** | `visum a-traiter --json` · `visum echanges <person> --json` | Pure read — never mutates database state or marks messages read remotely. |
| **Hybrid search** | `visum recherche "<query>" --json` | Pure read — fuses SQLite FTS5 + local ONNX vectors across memory and exchanges. |
| **Propose to owner** | `visum proposer --message <id> --texte "..." --json` | Freezes mode, transitions message to `propose`, awaits verified owner approval. |
| **Pre-flight & send** | `visum preflight ouvrir` → `preflight confirmer PF-N` → `envoyer --preflight PF-N [--parole "..."]` | Mandatory SHA-256 binding (text, attachments, calendar), 20-min single-use TTL, live thread & member re-checks. |
| **Dry-run any write** | Add `--simuler` to `envoyer`, `reagir`, or calendar writes | Evaluates every guardrail and returns planned actions with zero external side effects. |
| **Portable daemon** | `visum veiller --intervalle 300` | OS-independent polling loop respecting per-space schedules (no `systemd`/`cron` needed). |
| **Emergency kill switch** | `visum auto suspendre` / `visum auto reprendre --parole "..."` | Immediately halts all automated sends across every channel. |

</details>

---

## Documentation

| Document | Description |
|---|---|
| [Showcase (EN / FR)](https://human-in-command.github.io/visum/) | Visual walkthrough of Visum's five real-world situations, memory dossier, and visa gate |
| [skills/visum/SKILL.md](skills/visum/SKILL.md) | Ready-to-use Agent Skill for Claude Code, Cursor, Gemini, Codex, and GitHub Copilot |
| [docs/REFERENCE.md](docs/REFERENCE.md) | Full technical reference, complete CLI catalog, and internal architecture ([FR](docs/fr/README.fr.md)) |
| [GETTING_STARTED.md](GETTING_STARTED.md) | Day-1 onboarding, progressive adoption, and mandate workflow ([FR](docs/fr/DEMARRER.md)) |
| [INSTALL.md](INSTALL.md) | Step-by-step installation for macOS & Windows + Entra ID IT request template ([FR](docs/fr/INSTALLER.md)) |
| [TRIGGERS.md](TRIGGERS.md) | Wake-up modes (`notes`, `command`, `bridge` JSON contract) and scheduling ([FR](docs/fr/DECLENCHEMENT.md)) |
| [GRAPH_GOTCHAS.md](GRAPH_GOTCHAS.md) | Known Microsoft Graph & tenant caveats ([FR](docs/fr/PIEGES_GRAPH.md)) |
| [AGENTS.md](AGENTS.md) & [guides/ASSISTANT.md](guides/ASSISTANT.md) | AI agent entry point and role conduct rules ([FR](docs/fr/AGENTS.fr.md) · [FR](docs/fr/ASSISTANT.fr.md)) |
| [docs/GMAIL_CONNECTOR.md](docs/GMAIL_CONNECTOR.md) | Gmail & Google Calendar connector setup, OAuth scopes, draft-first mode, and limits ([FR](docs/fr/CONNECTEUR_GMAIL.md)) |
| [docs/IMAP_CONNECTOR.md](docs/IMAP_CONNECTOR.md) | Standard IMAP / SMTP connector setup, TLS/STARTTLS presets, draft-first mode, and limits ([FR](docs/fr/CONNECTEUR_IMAP.md)) |
| [docs/PLATFORMS.md](docs/PLATFORMS.md) | Linux, macOS, and Windows paths, user-only ACLs, and schedulers ([FR](docs/fr/PLATEFORMES.md)) |
| [SECURITY.md](SECURITY.md) | Security model, hard-coded guardrails, and private vulnerability reporting |
| [ACCESSIBILITY.md](ACCESSIBILITY.md) | Accessibility commitments, supported environments, and barrier reporting |
| [CONTRIBUTING.md](CONTRIBUTING.md) | Contribution guidelines, connector roadmap, pure testing rules, and privacy hygiene |
| [CODE_OF_CONDUCT.md](CODE_OF_CONDUCT.md) | Contributor Covenant Code of Conduct |

---

## License

**Visum** is licensed under the **GNU Affero General Public License v3.0 (AGPL-3.0)** — see [LICENSE](LICENSE) for the full text.
