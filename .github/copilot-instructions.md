# GitHub Copilot Instructions

Before taking any action in this workspace, read `AGENTS.md` at the repository root, then `guides/ASSISTANT.md`.

Quick reminders (`AGENTS.md` is authoritative):
- Drive the tool exclusively via `visum … --json`; never call Microsoft Graph or Gmail APIs directly.
- Every outbound write goes through two-step pre-flight (`preflight ouvrir` → `preflight confirmer`); nothing leaves without a mandate or verified owner consent (`--parole`).
- Never make commitments on the owner's behalf without an explicit commitment mandate.
- Never commit secrets, tokens, databases, or personal data.
