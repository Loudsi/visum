# Accessibility Statement — Visum

Visum is committed to being usable by everyone, including developers, operators, and account holders who rely on assistive technologies.

## Design Commitments

### 1. Command-Line Interface (`visum`)
- **Plain text & structured JSON first**: every command outputs clean UTF-8 plain text by default and supports `--json` for deterministic, machine-readable envelopes (`{ok, commande, heure_locale, donnees, avertissements}` or `{ok: false, refus: {...}}`). Both formats work smoothly with screen readers, braille displays, and terminal magnifiers.
- **No color-only meaning**: Visum does not rely on ANSI colors, ASCII art, or visual-only spinners to convey status, warnings, or guardrail refusals. Every outcome is communicated through explicit text labels and standardized exit codes (`0` success, `2` usage, `3` guardrail refusal, `4` external system error).
- **Predictable output**: read commands are side-effect-free and non-interactive, avoiding TUI cursor hijacking or full-screen terminal redraws.
- **Internationalization**: English is the default (`VISUM_LANG=en`), with French (`VISUM_LANG=fr`) supported for primary help and guardrail messages.

### 2. Showcase & Documentation Website (`site/`)
- **Light & dark themes**: supports manual theme toggling and respects system contrast expectations.
- **Keyboard navigation**: interactive controls (language switcher, theme toggle, example tabs, live Pre-Flight simulator) are operable via keyboard (`Tab`, `Enter`, `Space`) with visible focus indicators and proper `scroll-margin-top` offsets for anchored sections.
- **Semantic HTML & text alternatives**: uses structured headings, landmarks, and descriptive `alt` attributes on diagrams and illustrations.
- **Bilingual content**: full English and French parity across the showcase page and documentation (`docs/fr/`).

## Supported Environments

- **CLI**: Linux, macOS, and Windows terminals (UTF-8) with Python 3.12+, plus Docker containers (`ghcr.io/human-in-command/visum`).
- **Showcase site**: modern desktop and mobile browsers (Chromium, Firefox, Safari) with keyboard navigation and screen readers (NVDA, VoiceOver, Orca).

## Known Limitations

- **Microsoft 365 / Gmail initial OAuth sign-in**: device-code and browser OAuth consent screens are hosted by Microsoft Entra ID and Google respectively, outside Visum's control.
- **SVG architecture diagrams (`docs/assets/*.svg`)**: while embedded with descriptive `alt` text, complex diagrams may be easier to inspect via the accompanying prose in [`README.md`](README.md) and [`docs/REFERENCE.md`](docs/REFERENCE.md).
- **Legacy CLI subcommand names**: some internal subcommand verbs remain in French for backward compatibility; plain-English descriptions are shown in `visum --help`.

## Reporting an Accessibility Barrier

If you encounter an accessibility barrier in the CLI, documentation, or showcase website:

1. Open an issue using the [Bug Report](https://github.com/human-in-command/visum/issues/new?template=bug_report.yml) or [Feature Request](https://github.com/human-in-command/visum/issues/new?template=feature_request.yml) template (select **Accessibility / Internationalization**).
2. Include the assistive technology, terminal or browser, and OS you are using, along with the command or page section affected.

We treat accessibility barriers as high-priority usability bugs and aim to respond promptly.
