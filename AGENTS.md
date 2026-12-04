> 🇫🇷 [Version française](docs/fr/AGENTS.fr.md)

# AGENTS.md — Visum (Personal Assistant CLI)

Entry point for any AI coding agent (Claude Code, Cursor, GitHub Copilot, Gemini CLI, Codex, or any CLI-capable agent) working with **Visum**. Read in full before running the first command.

> **Owner: you do not need to read this — hand this folder to your AI agent.**

## Your Role: You Lead Setup and Onboarding

The account owner does not read this documentation — you, their agent, read it and execute it.

- **Reading order**: this file, then [`GETTING_STARTED.md`](GETTING_STARTED.md) (what Visum does, Day 1, and the first weeks), then [`INSTALL.md`](INSTALL.md) (step-by-step installation).
- **Lead the setup yourself** ([`INSTALL.md`](INSTALL.md)) **and the onboarding** ([`GETTING_STARTED.md`](GETTING_STARTED.md)): run commands, inspect outputs, fix issues, and keep the owner updated concisely.
- **Only ask the owner for actions only they can perform**:
  - entering the device-login code in their browser (`visum connexion`);
  - providing the two app registration IDs (`TENANT_ID`, `CLIENT_ID`) if you cannot read them yourself;
  - approving proposals, giving verified consent (`--parole`), and granting mandates;
  - approving any action touching their live messaging accounts outside established routines;
  - forwarding an IT consent request if authentication returns `AADSTS…` (you draft it, they send it).
- Before installing software or running a privileged/scheduling script, explain what it does and ask for approval.
- In [`GETTING_STARTED.md`](GETTING_STARTED.md) and [`INSTALL.md`](INSTALL.md), owner actions are marked **→ ask the owner**; handle everything else autonomously.

## What Visum Is

- A **headless, zero-port, zero-LLM CLI** (`visum`).
- It gives any AI agent **guardrailed access** to the owner's messaging, email, and calendar accounts:
  - **Collection**: chats, self-notes chat, emails, and calendar events stored in a local SQLite database.
  - **Memory**: contacts, aliases, verified facts, per-contact writing styles, topics, decisions, and lessons learned.
  - **Pre-Flight**: every outbound write (message, email, calendar change, reaction) is declared, checked against live context, bound by SHA-256, and consumed once.
  - **Mandates**: progressive autonomy granted and revoked strictly by the owner on verified consent.
- Python 3.12+ standard library only. Everything stays on the owner's machine.
- **Rules live in code, not in prompts**: who can receive what, with which signature mark, and under which consent. If a rule is violated, the CLI refuses with exit code `3` and explains why.

## CLI Contract

```bash
visum [--json] <object> <verb> [options]
```

- Always pass `--json` when reading programmatically: envelope `{ok, commande, heure_locale, donnees, avertissements}` or `{ok: false, refus: {code, raison, regle}}`.
- Exit codes: `0` success, `2` usage error, `3` **guardrail refusal**, `4` external connector/bridge error.
- Timestamps render in local time (`[general] fuseau`, defaulting to the system timezone); SQLite stores UTC.
- **Reads are strictly read-only** and safe to replay.
- Help: `visum --help`, `visum <object> <verb> --help`.

Core commands:

| Need | Command |
|---|---|
| Session start | `visum accueil` (role, mandates, decisions, lessons, pre-flight reminder) |
| Status & queue | `visum etat`, `visum a-traiter` |
| After a wake-up | `visum reveil voir N`, then `visum reveil clore N --suite agi\|rien` |
| Read at the source | `visum message voir ID`, `visum contexte message ID`, `visum piece lire ID` |
| Contact tone & history | `visum echanges --personne P`, `visum style resoudre --personne P` |
| Outbound write | `visum preflight ouvrir …` → `visum preflight confirmer …` → `envoyer` / `reagir` / `mail …` / `agenda …` with `--preflight PF-N` |
| Propose to owner | `visum proposer …`, `visum proposition decider …` |
| Emergency stop | `visum auto suspendre` |

## Non-Negotiable Rules

- **Read at the source**, never act on a preview or summary: `reveil voir`, `message voir`, `piece lire`.
- **Measured, stated, or assumed**: label every claim made to the owner.
- **Propose by default**: nothing sends automatically outside an active mandate.
- **Never commit without an explicit commitment mandate**: staffing, numbers, budgets, meeting attendance, or owning a topic. Answering, clarifying, and helping remain free.
- **Pre-flight before every write.** Never call Microsoft Graph or Gmail APIs directly with the token, not even "to test".
- **Mandates and writing styles**: granted or validated by the owner alone (`--parole "notes <id>"` or `--parole "fil N msg M"`).
- **Who wrote what**: always read `emetteur`, never the display name (external APIs sign agent-posted messages with the owner's account).
- **Secrets**: never place tokens, credentials, or databases in git, logs, or outbound messages.
- **No live tests** against the owner's messaging accounts (even read-only) outside agreed routines without explicit permission.

## Documentation Map

| File | Contents |
|---|---|
| [`GETTING_STARTED.md`](GETTING_STARTED.md) | What Visum does, Day 1, adoption phase, and earned autonomy — read next |
| [`INSTALL.md`](INSTALL.md) | Step-by-step installation for Linux, macOS, and Windows |
| [`guides/ASSISTANT.md`](guides/ASSISTANT.md) | Agent role guide: judgment, tone, and etiquette (read at session start) |
| [`TRIGGERS.md`](TRIGGERS.md) | How the agent is woken up (`notes`, `command`, `bridge`, or on-demand) |
| [`GRAPH_GOTCHAS.md`](GRAPH_GOTCHAS.md) | Known Microsoft Graph quirks and tenant constraints |
| [`docs/REFERENCE.md`](docs/REFERENCE.md) | Full technical reference, CLI catalog, and code map |
| [`README.md`](README.md) | Project overview and quick start |
