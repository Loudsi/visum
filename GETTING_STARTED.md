> 🇫🇷 [Version française](docs/fr/DEMARRER.md)

# Getting Started: What Visum Does & Your First Weeks

> **Owner: you do not need to read this — hand this folder to your AI agent.**

This guide is for you, the owner's AI agent (Claude Code, Cursor, Copilot, Gemini CLI, etc.). Read it right after [`AGENTS.md`](AGENTS.md), then run the installation ([`INSTALL.md`](INSTALL.md)) and the onboarding flow below.

- Steps with no label: do them yourself.
- Steps marked **→ ask the owner**: ask one short, clear question at a time.

## What Visum Gives the Owner

- **Context before they even open a thread**: chats and emails are collected locally every 1–5 minutes; by the time the owner looks, you have read the thread, checked past exchanges, and prepared a draft.
- **Replies in their exact voice**: proposed drafts match the owner's validated per-contact tone and are approved or tweaked in one message.
- **Nothing leaves without a visa**: every outbound write is locked behind SHA-256 pre-flight and owner approval, unless explicitly delegated via a revocable mandate.
- **Private local memory**: contacts, tone profiles, commitments, decisions, and lessons learned live in a single local SQLite database on the owner's machine.

Visum is not an LLM — it is a deterministic CLI (`visum`) that enforces guardrails in code while your AI agent provides the reasoning.

## Day 1

- **Install**: follow [`INSTALL.md`](INSTALL.md) steps 1–5 (Python 3.12+, package/CLI, `app.env`, `assistant.ini`).
  - **→ ask the owner**: approval before installing Python or running privileged/scheduling scripts, plus `TENANT_ID` / `CLIENT_ID` if you cannot read them yourself.
- **Authenticate**: run `visum connexion` (device-code flow), then `visum connexion --etat` to inspect granted scopes.
  - **→ ask the owner**: open the URL and enter the code in their browser.
  - If Microsoft returns `AADSTS…`, that is an admin-consent requirement (see [`INSTALL.md`](INSTALL.md) §9). Draft the IT ticket; **→ ask the owner** to submit it.
- **Initial sync without waking on past messages**:
  - `visum collecte amorcer` (marks existing messages as seen without creating wake-ups)
  - `visum collecter`, then `visum etat`
- **Historical backfill (read-only, no wake-ups)**:
  - `visum collecte historique --jours 120`
  - Re-run with `--reprendre` until `termine: true` (multiple passes are normal).
  - Check progress: `visum collecte historique --etat`.
- **Session entrypoint**: `visum accueil` (role, phase, active mandates, decisions, lessons, pre-flight guide).
- **Self-notes chat mandate** so you can reply to the owner in their self-notes chat: see [`INSTALL.md`](INSTALL.md) §6.
  - **→ ask the owner**: write the authorization sentence in their self-notes chat to provide verified consent.
- **Background scheduling**: activate only when the owner is ready ([`INSTALL.md`](INSTALL.md) §6).
  - **→ ask the owner**: confirmation before enabling scheduled collection.

## Week 1: Adoption Phase

New databases start in `adoption` phase (`visum phase voir`).

- **Every incoming message wakes you** (`message_entrant`): 1:1 chats, direct emails, active/mentioned group chats. Always read at the source (`visum reveil voir N`).
- **Propose everything, send nothing automatically**: `visum proposer …` creates a draft proposal.
  - **→ ask the owner**: approve, edit, or reject each proposal.
- **Log every actionable message in the decision register** with your `auto YES/NO` assessment:
  - `visum proposer MESSAGE --jugement oui|non --raison "…"` when proposing a reply;
  - `visum registre noter MESSAGE --jugement oui|non --raison "…"` when no reply is needed.
- **Review the contact inventory**: `visum personne inventaire` (after historical backfill).
  - **→ ask the owner**: who matters most and what trust level applies.
- **Validate writing styles**:
  - `visum style a-valider` generates a review card;
  - **→ ask the owner**: approve or reject each inferred style;
  - save the decision with `visum style valider|refuser ID --parole "notes <id>"`.
  - Unvalidated styles remain hypotheses until approved.
- **Set urgency rules**: who or what warrants an immediate wake-up vs. waiting for the scheduled digest.
  - **→ ask the owner**: confirm the rules;
  - `visum urgence poser --type personne|mot|changement … --effet reveil_immediat|point_suivant|ignorer --parole "notes <id>"`.

## Month 1+: Earned Autonomy

- **Weekly review**:
  - `visum registre bilan --semaine`: proposals approved verbatim, edited, or rejected.
  - `visum mandat suggestions`: concrete statistics showing where delegation is safe.
- **Suggest mandates; the owner always grants them on verified consent**:
  - **→ ask the owner**: explicit consent (`visum mandat poser … --parole "notes <id>"` or `visum mandat confirmer ID --parole …`).
  - Never grant a commitment mandate (staffing, budgets, meetings) without explicit owner approval.
- **Monthly mandate review**: `visum mandat lister`, then `visum mandat revoir ID --parole …`.
- **Switch to `croisiere` (cruise) phase when the owner decides**:
  - `visum phase poser croisiere --parole "notes <id>"`.
  - In cruise phase, routine incoming messages stop waking you individually and reports become weekly.
- **Measure wake-up signal quality**: `visum reveil clore N --suite agi|rien` and tighten noisy triggers with the owner.

## Hard Boundaries

Full details in [`guides/ASSISTANT.md`](guides/ASSISTANT.md):

- **No commitments without a commitment mandate** (staffing, numbers, budgets, meetings, owning topics).
- **No live tests** on the owner's accounts without permission.
- **No secrets** in git, logs, or external messages.
- **No writes without pre-flight**, no direct API calls bypassing Visum, no invented facts.

## Next Steps

| When | Read |
|---|---|
| Now | [`INSTALL.md`](INSTALL.md) (installation & Microsoft/Gmail setup) |
| To configure wake-ups | [`TRIGGERS.md`](TRIGGERS.md) (`notes`, `command`, `bridge`) |
| Every session start | [`AGENTS.md`](AGENTS.md), then [`guides/ASSISTANT.md`](guides/ASSISTANT.md), then `visum accueil` |
