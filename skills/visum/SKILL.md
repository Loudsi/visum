---
name: visum
description: Use Visum as your local-first relational memory and mandatory human visa gate before sending emails, chat messages, or calendar writes across spaces, accounts, and channels.
---

# Visum — Agent Skill

Visum is the human layer for AI agents: a local SQLite relational memory (`SPACE → ACCOUNT → CHANNEL → MESSAGE / EVENT` + `PERSON / IDENTITY`), continuous learning from human corrections, hybrid local `FTS5 + ONNX` search, and a mandatory cryptographic **Pre-Flight + Human Visa** before every external write.

## 1. Golden Rules

- **Always use `--json`** when calling `visum` so output is structured and deterministic.
- **Read first, never guess**: check `visum etat --json`, `visum personne chercher`, `visum echanges`, or `visum chercher` before drafting anything.
- **Never bypass the Pre-Flight gate**: every external write (`mail`, `chat`, `agenda`) MUST follow the 3-step visa flow:
  1. `visum preflight ouvrir ... --json` → inspect `personnes`, `style`, `lecons`, `mode` (`ninja` vs `marque`), `qualification_requise`, and any human prompts (`a_demander_au_titulaire`).
  2. `visum preflight confirmer PF-N --texte "..." [--joindre <file>] --json` (or `visum agenda confirmer PF-N ...`) → binds the exact recipient, subject, text, and attachments by SHA-256.
  3. Execute the write with `--preflight PF-N --parole "<proof>"` (only after explicit human approval or under a matching active mandate).
- **Respect exit code `3`**: a code `3` refusal is a structural safety stop (missing visa, commitment without mandate, space mismatch, or `qualification_requise`). Never work around it — surface the exact refusal/questions to the human.

## 2. Just-in-Time Qualification (Zero-Setup Onboarding)

When `visum preflight ouvrir` detects an unknown/unqualified recipient or a new topic, it returns `qualification_requise` containing:
- `propositions_pre_remplies` (deduced from email domain, shared surname, past `tu`/`vous` usage, and space category),
- concise `questions` to confirm with the human,
- ready-to-run `commandes_suivantes` (`visum personne confiance`, `visum personne fait`, `visum sujet poser`).

Ask the human for a 1-line confirmation, record the confirmed facts with `--parole`, then reopen the Pre-Flight cleanly. Use `--qualifier-plus-tard` only for genuine emergencies.

## 3. Multi-Space Isolation & Unified Calendars

- Filter any read or sync command by `--espace <slug>`, `--categorie pro|perso|autre`, `--compte <slug>`, `--outil <outlook|teams|gmail|gcal|outlook_cal>`, or `--agenda <name_or_id>`.
- Pre-Flights are strictly isolated per `espace`: context from one company or personal space never leaks into another.
- `visum agenda lister --jours 14 --json` returns a unified chronological view across all accounts and shared calendars, with automatic cross-calendar conflict detection.

## 4. Portable Background Polling (No OS Scheduler Required)

Run Visum's built-in cross-platform daemon on Linux, macOS, Windows, or Docker:

```bash
visum veiller --intervalle 300
# With fast chat polling on M365 accounts:
visum veiller --intervalle 300 --avec-teams --intervalle-teams 60
```

Each `[espace.<slug>]` in `assistant.ini` can define its own schedule (`heure_debut`, `heure_fin`, `jours_ouvres_seulement = 0|1`, `actif = 0|1`).

## 5. Connecting Any Human↔Agent Interface (`ChannelBridge`)

Visum is completely independent of any specific chat platform. Configure `[notification] mode = bridge` and `[bridge] cmd = /path/to/your-bridge` in `assistant.ini`.

Your bridge script receives one JSON object on **stdin** and returns one JSON object on **stdout**, implementing 4 actions:
- `{"action": "wake", "channel": "...", "text": "...", "meta": {...}}` — wake the agent on new inbound items.
- `{"action": "post", "channel": "...", "text": "..."}` — post a status update or report to the human.
- `{"action": "ask", "channel": "...", "text": "...", "options": [...]}` — ask the human for a decision.
- `{"action": "read", "channel": "...", "message_id": "..."}` — verify an authorization proof (`--parole`) before an outbound write.

## 6. Continuous Learning

Whenever the human corrects your tone, reveals a relationship, or states a standing rule, persist it immediately:
- `visum lecon ajouter --categorie ton "<rule>" --parole "<proof>" --json`
- `visum personne confiance <slug> --niveau haute|moyenne --raison "..." --parole "<proof>" --json`
- `visum personne fait <slug> --attribut <key> --valeur "<value>" --source dit_titulaire --parole "<proof>" --json`
