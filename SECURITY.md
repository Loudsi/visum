# Security Policy — Visum

## Supported Versions

Security fixes for **Visum** ([github.com/human-in-command/visum](https://github.com/human-in-command/visum)) are applied to the latest state of the `main` branch.

| Version | Supported |
|---|---|
| `main` (latest) | Yes |
| Older snapshots | No |

## Reporting a Vulnerability

**Please do not report security vulnerabilities through public issues or pull requests.**

Instead, report them privately using GitHub's **Private Vulnerability Reporting** ([Security Advisories](https://github.com/human-in-command/visum/security/advisories)).

When reporting an issue, please include:

- A clear description of the vulnerability and its potential impact (e.g., guardrail bypass, token exposure, unauthorized outbound action, path traversal, or data leak).
- Minimal steps to reproduce (using synthetic/fictitious data only).
- Any suggested fix or mitigation, if you have one.

Maintainers aim to acknowledge receipt within **72 hours** and will coordinate remediation and disclosure with the reporter.

## Security Model & Guardrails

This application is designed to let an AI coding agent interact with a user's personal messaging, email, and calendar accounts **without trusting the agent with unrestricted write access**. All enforcement lives in Python code and the local SQLite database — not in prompts.

### 1. Local-First, Zero-Port, Zero-LLM Architecture

- **No network listener**: the application exposes no HTTP server, no open port, and no web UI.
- **No built-in LLM**: outbound calls go only to the configured messaging/email APIs (Microsoft Graph or Gmail API).
- **Standard library core**: Python 3.12+ standard library and SQLite only, minimizing supply-chain surface.

### 2. Mandatory Two-Step Pre-Flight (`preflight`)

Every outbound write (chat message, reaction, email draft/send, calendar change) must go through an explicit two-step pre-flight:

1. **`preflight ouvrir`**: declares the channel, recipients, topic, action type, and whether the action carries a commitment (`--engagement oui|non`). Returns full context (action rules, tone/style, recent exchanges, group members).
2. **`preflight confirmer PF-N`**: binds the exact outbound payload (text, subject, attachments) via **SHA-256** and records a **group-membership fingerprint** for group chats.
3. **Execution (`envoyer`, `reagir`, `mail …`, `agenda …`)**: requires `--preflight PF-N`. The pre-flight token is **single-use** (consumed inside the reservation transaction), valid for **20 minutes**, and refuses execution (exit code `3`) if:
   - the text, channel, recipients, or action differs from the confirmed hash;
   - the conversation moved since confirmation (`discussion_a_bouge` live check);
   - group chat membership changed since confirmation (`membre_inattendu`, `preflight_membres_differents`).

### 3. Verified Owner Consent (`--parole`) & Mandates

- **Default-safe mode**: every unconfigured channel/contact/topic defaults to `proposition` (human-in-the-loop) with the explicit `marquee` signature mark (`[general] marque_defaut = marquee|ninja`). Nothing is sent automatically unless an explicit, revocable **mandate** has been activated by the owner.
- **Verified consent (`--parole`)**: granting or modifying mandates, deciding proposals, changing operating phases, or bypassing default restrictions requires a verified reference to an explicit owner message (for example `--parole "notes <id>"` in the owner's self-notes chat).
- **Commitment barrier**: actions declared with `--engagement oui` (staffing, budgets, costs, meetings, taking ownership of a topic) are blocked (`engagement_sans_mandat`) unless the matching mandate explicitly authorizes commitments.
- **Draft-first Gmail**: the Gmail connector defaults to `ENVOI=brouillon` (creates drafts only and refuses direct send unless the owner explicitly enables `ENVOI=direct`).
- **Kill switch**: `assistant auto suspendre` immediately halts all automated sends.

### 4. Secrets, File Permissions & Attachment Guards

- **Secrets strictly out of repository**: OAuth client config (`app.env`), tokens (`token.json`), SQLite databases (`assistant.db`), write logs (`ecritures.log`), and downloaded attachments live exclusively in user profile directories (`~/.config/`, `~/.local/state/` on Linux/macOS; `%APPDATA%`, `%LOCALAPPDATA%` on Windows).
- **Strict file permissions**:
  - Linux / macOS: directories `0700`, databases/tokens/attachments `0600`.
  - Windows: user-SID-only ACLs with inheritance removed (`icacls`).
- **Attachment exfiltration guard**: `--joindre` refuses to attach any file located under secret or state directories (`~/.config`, `~/.ssh`, `~/.gnupg`, `~/.local/state/assistant`, `~/.local/state/m365*`, or their Windows equivalents).
- **Read-only guarantee**: read commands never mutate database state.

### 5. Privacy & Release Hygiene

Before distributing a release or opening a pull request, all source files and test fixtures must remain strictly free of real personal data, email addresses, private domains, tenant/client IDs, tokens, databases, and logs.
