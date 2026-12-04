# Contributing to Visum

Thank you for your interest in contributing to **Visum** ([github.com/human-in-command/visum](https://github.com/human-in-command/visum)).

## Core Principles

- **Python 3.12+ standard library only** for the core application (`assistant/`). Do not add mandatory third-party runtime dependencies.
- **Pure functional core**: keep business rules, guardrails, and decision logic in pure modules under `assistant/noyau/` (no I/O, no network, no clock reads, no database calls). Side effects belong in services and connector adapters.
- **Safety by code, not by prompt**: guardrails (`preflight`, `--parole`, mode matrix, mandates, read-only guarantees) must be enforced in code and covered by unit tests.
- **Read-only commands stay read-only**: any read command must be safely replayable without mutating SQLite state.
- **Strict privacy**: never commit real names, email addresses, private domains, tenant/client IDs, tokens, databases, or logs.

## Development Setup

1. Clone the repository and ensure **Python 3.12+** is available:

   ```bash
   python3 --version
   ```

2. Run the full unit test suite (offline, no credentials or local database required):

   ```bash
   python3 -m unittest discover -s tests -q
   ```

   On Windows:

   ```powershell
   py -3.12 -m unittest discover -s tests -q
   ```

## Writing Tests

- Use Python's built-in `unittest` module under `tests/`.
- **Pure tests only**: tests must not make live network requests or depend on any real user account, token, or personal database.
- **Synthetic fixtures only**: use clearly fictitious names, emails (`@example.com` / `@exemple.test`), and identifiers in test fixtures.
- When adding a new connector or guardrail, include negative tests proving that invalid or unconfirmed actions are rejected with exit code `3`.

## Privacy & Repository Hygiene

- **Never commit** `.db`, `.sqlite*`, `.ini`, `.env`, `app.env`, `token*.json`, `.lock`, `.log`, or `pieces/`.
- Keep all test fixtures and documentation examples strictly synthetic (fictitious names, `@example.com` / `@exemple.test` emails, and synthetic identifiers).
- Verify that no secrets, personal data, or machine-specific paths appear in `git diff` before opening a pull request.

## Code Style & Conventions

- Keep functions small, readable, and explicit.
- Prefer structured JSON output (`--json`) with stable envelopes (`{ok, commande, heure_locale, donnees, avertissements}` or `{ok: false, refus: {code, raison, regle}}`).
- Document behavioral changes in `README.md` and/or `docs/`.
- Follow the [Code of Conduct](CODE_OF_CONDUCT.md).

## Database Migrations & Upgrades

Visum uses an embedded, zero-dependency, versioned SQLite migration engine tracked via `PRAGMA user_version` (`assistant/noyau/schema.py`). Every user upgrading Visum must keep 100% of their relational memory, history, and guardrails intact:

- **Never modify a published migration** — once a schema version has been released, treat it as immutable.
- **Always add a new numbered migration (`N + 1`)** in `assistant/noyau/schema.py` when changing tables, columns, indexes, or constraints.
- **Zero-loss & idempotent**: backfill existing rows cleanly, preserve foreign keys (`PRAGMA foreign_key_check` must return `0` rows), and ensure upgrades work safely on populated databases from previous versions.
- **Required upgrade test**: every schema change must include a unit test that builds a populated database at version `N`, runs the upgrade to `N + 1`, and asserts zero data loss and zero foreign-key violations.

## Pull Requests

Before opening a pull request, please verify:

1. `python3 -m unittest discover -s tests -q` passes completely.
2. No external dependencies were added to the core.
3. Any SQLite schema change includes a new numbered migration (`N + 1`) and a zero-loss upgrade test.
4. No personal data, secrets, or environment-specific paths appear in the diff.
5. Your contribution is compatible with the project's [GNU AGPL-3.0](LICENSE) license.
