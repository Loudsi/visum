> 🇫🇷 [Version française](docs/fr/DECLENCHEMENT.md)

# Triggers: How the Agent Is Woken Up

Collection runs on a schedule (systemd user timers on Linux, LaunchAgents on macOS, Task Scheduler on Windows). It syncs your messaging channels into SQLite and only wakes the agent for explicit reasons:

- `titulaire`: a message from the owner in their self-notes chat;
- `message_entrant`: a new incoming message from another person (during `adoption` phase);
- `urgent`: a matching urgency rule (`visum urgence …`);
- `canal_auto`: a message covered by an active automation mandate;
- `sujet_a_cadrer`, `point` (scheduled digests at 8:00, 13:00, 17:00 when non-empty), `sante` (collection health alert).

A wake-up carries **only a number and a reason** (`reveil N : motif`), never a summary. The agent always reads the full source via `visum reveil voir N --json`.

Outside active hours (nights, weekends), only the self-notes chat is checked.

Configure the notification mode in `assistant.ini` under `[notification]`: **`notes`**, **`command`**, or **`bridge`**.

## 1. Mode `notes` (Default — Zero Extra Infrastructure)

```ini
[notification]
mode = notes

[collecte]
chats_notes = 48:notes
```

- Wake-ups, proposal cards, and automated-send reports are posted in the owner's **self-notes chat** (`48:notes`), prefixed with the signature mark (`🤖 Assistant`).
- The owner replies directly in that chat. Their reply:
  - wakes the agent (`titulaire`);
  - serves as **verified consent** (`--parole "notes <id>"`), verified locally in SQLite (must be authored by the owner, without the assistant prefix, and timestamped after the proposal card).
- No external server or bridge is required.

## 2. Mode `command` (Run a Local Script or Agent CLI)

```ini
[notification]
mode = command
commande_reveil = cursor-agent -p
delai_s = 30

[collecte]
chats_notes = 48:notes
```

- On each wake-up, Visum executes `commande_reveil` with the wake line (`reveil N : motif`, ≤ 200 chars) as the **final argument**.
- Parsed with `shlex.split` and launched with **`shell=False`** (no shell injection, no `|`/`&&`; wrap complex logic in a small script).
- Examples:
  - invoke a headless CLI agent (`claude -p`, `cursor-agent -p`, etc.) that reads `AGENTS.md` and runs `visum reveil voir N --json`;
  - send a desktop notification (macOS `terminal-notifier`, Linux `notify-send`, Windows PowerShell toast).
- `delai_s`: maximum command timeout (default `30` s); exit status and output are recorded in `reveil.notify_detail`.
- Proposal cards and automated-send reports still go to the self-notes chat (`chats_notes`).

## 3. Mode `bridge` (`ChannelBridge` — External JSON Stdin/Stdout Adapter)

```ini
[notification]
mode = bridge

[bridge]
cmd = /path/to/my-control-bridge
channel = 11
owner_channel = 10
owner_author = owner@example.com
timeout_s = 60
```

- Connects Visum to **any external control channel** (Slack bot, Telegram bot, Matrix room, internal orchestrator, etc.) via a simple **JSON stdin/stdout contract** (`assistant/pont.py`):
  1. `{"action": "wake", "text": "..."}` → `{"ok": true}`
  2. `{"action": "post", "channel": "...", "text": "...", "summary": "...", "reply_to": ...}` → `{"ok": true, "message_id": ...}`
  3. `{"action": "ask", "channel": "...", "text": "...", "options": [...], "recommended": 1, "summary": "...", "to": "..."}` → `{"ok": true, "message_id": ...}`
  4. `{"action": "read", "channel": "...", "message_id": ...}` → `{"ok": true, "message": {"id": ..., "author": ..., "text": ..., "created_at": ...}}` (or `null`)
- Verified consents use `--parole "fil N msg M"`, `--parole "thread N msg M"`, or `--parole "channel N msg M"`, verified via action `read` against `[bridge] owner_author`.

## On-Demand Usage (No Wake-Up Needed)

- Keep collection running in the background and open your AI agent whenever you want ("catch me up").
- The agent runs `visum accueil --court`, then `visum a-traiter`, and reads each item at the source before proposing drafts.

## Built-In Safety Guards (Self-Notes Writes)

The self-notes notification is the only write performed by code without an agent, and it is strictly constrained:

- **Single target**: only the owner's private self-notes chat; no other channel is reachable.
- **Always marked** (`🤖 Assistant`): prevents self-triggering wake-up loops.
- **Full pre-flight & audit trail**: recorded in `preflight`, `envoi`, and `ecritures.log`.
- **Hourly rate limit**: `plafond_heure` (default `20`); excess wake-ups stay in SQLite and are summarized on the next notification.
- **Kill switch**: `visum auto suspendre` immediately halts all automated sends and notifications (`visum auto etat`, `visum auto reprendre`).

To silence `message_entrant` wake-ups without changing phase: `visum reveil entrants desactiver --parole "notes <id>"`.
