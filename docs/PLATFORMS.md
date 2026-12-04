> 🇫🇷 [Version française](fr/PLATEFORMES.md)

# Visum on Linux, macOS, and Windows

> One codebase. Linux (primary workstation): systemd user units and XDG paths. macOS: same paths as Linux, scheduling via `launchd`. Windows: paths under `%APPDATA%` and `%LOCALAPPDATA%`, `msvcrt` file locks, NTFS ACLs, Task Scheduler.
> Implementation: `assistant/plateforme.py`; sign-in command: `assistant/services_connexion.py`.

## Paths by operating system

| What | Linux and macOS | Windows |
|---|---|---|
| Configuration (`assistant.ini`, no secrets) | `~/.config/assistant/` | `%APPDATA%\assistant\` |
| Microsoft 365 config (`app.env`, `token.json`, `token.lock`) | `~/.config/m365/` | `%APPDATA%\m365\` |
| Database `assistant.db`, locks `*.lock`, `sauvegardes/`, `pieces/` | `~/.local/state/assistant/` | `%LOCALAPPDATA%\assistant\` |
| Write audit log `ecritures.log` | `~/.local/state/m365/` | `%LOCALAPPDATA%\m365\` |
| Scheduler logs | systemd journal (Linux), `~/.local/state/assistant/journaux/` (macOS) | none (see Limitations) |
| Semantic search (venv, models) | `~/.local/share/assistant/` | not supported |

Environment variables always take precedence: `ASSISTANT_CONF` (config file), `ASSISTANT_DB` (database), `ASSISTANT_ECRITURES_LOG`, `ASSISTANT_PIECES`. Next comes `[base] chemin` in `assistant.ini`, then the table default.

On Windows, `assistant.ini` is parsed with `configparser`: a literal `%` must be doubled (`%%`), and environment variables (`%LOCALAPPDATA%`) are **not** expanded. Write an absolute path, or leave the option unset to use the default.

## File protection

- **Linux, macOS**: database, token, backups, locks, and attachments are mode `600`; directories are mode `700` (`plateforme.proteger`). `visum etat` warns if the database is readable by others.
- **Windows**: `chmod` does not protect files. `installer.ps1` applies an NTFS ACL **restricted to the current user** on the four directories (config and state, `assistant` and `m365`): inheritance stripped, full control granted solely to the user's SID, inherited by everything created inside (`icacls <dir> /inheritance:r /grant:r "*<SID>:(OI)(CI)F" /T`).
  `visum etat` re-reads those ACLs (`icacls`) and warns if another account has access or inheritance is still enabled (`base.protection`: `acl réservée au titulaire` or `acl à revoir`).
  Intended consequence: `SYSTEM` and `Administrators` no longer have access (an administrator can still take ownership); a backup agent running as `SYSTEM` will not read these folders.
- **Attachments** (`visum mail … --joindre`): files inside secret or state directories are always refused.
  Linux and macOS: `~/.config`, `~/.ssh`, `~/.gnupg`, `~/.local/state/m365*`, `~/.local/state/assistant` (macOS: case-insensitive, matching APFS). Windows: all of `AppData\Roaming` (equivalent of `~/.config`), `AppData\Local\assistant`, `AppData\Local\m365*`, `.config`, `.ssh`, `.gnupg`, case-insensitive.

## Installing the scheduler

Schedulers run `collecter` every 5 minutes, `collecter --teams` every minute, and `sauvegarder` once a day. The active time window (weekdays, 8:00–20:00 local time) is enforced in code, and each pass acquires a lock so two passes never overlap. No installer **activates** anything: activation is decided with the account holder.

### Linux (systemd user units)

`systemd/installer.sh` installs the user units, then enable them with:

```sh
systemctl --user enable --now assistant-collecte.timer assistant-teams.timer assistant-sauvegarde.timer
```

### macOS (`launchd`)

Prerequisite: Python **3.12 or newer** (python.org or Homebrew; Apple's built-in Python 3.9 is rejected).

```sh
sh plateforme/macos/installer.sh                 # or ASSISTANT_PYTHON=/path/to/python3.12 sh plateforme/macos/installer.sh
```

It creates `~/.config/assistant`, `~/.config/m365`, `~/.local/state/assistant/journaux`, and `~/.local/state/m365` with mode `700`, then installs three LaunchAgents into `~/Library/LaunchAgents` bound to the selected Python and repository path:

| Agent | Command | Interval |
|---|---|---|
| `local.assistant.collecte` | `collecter` | every 5 min (`StartInterval` 300) |
| `local.assistant.teams` | `collecter --teams` | every minute (`StartInterval` 60) |
| `local.assistant.sauvegarde` | `sauvegarder` | daily at 12:30 local time |

Low priority (`Nice` 15, `LowPriorityIO`, `ProcessType` Background), matching the systemd units. Standard output is discarded; standard error goes to `~/.local/state/assistant/journaux/<agent>.log`.

Enable and stop:

```sh
launchctl bootstrap gui/$(id -u) ~/Library/LaunchAgents/local.assistant.collecte.plist   # same for teams, sauvegarde
launchctl bootout gui/$(id -u)/local.assistant.collecte
```

The `bin/visum` launcher (same as on Linux) invokes `python3` from `PATH`: on macOS it must be 3.12+, or invoke `python3.12 -m visum …` from the repository root.

### Windows (Task Scheduler)

Prerequisite: Python **3.12** from python.org, **with the `py` launcher**.

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File plateforme\windows\installer.ps1
```

It:
1. checks Python 3.12 (`py -3.12`, or `-Python C:\…\python.exe`) and the configured timezone: without `[general] fuseau`, Windows local time is used; with an IANA name, since Windows has no timezone database readable by Python, it installs **`tzdata`** (`pip install --user tzdata`) if needed;
2. creates `%APPDATA%\assistant`, `%APPDATA%\m365`, `%LOCALAPPDATA%\assistant`, `%LOCALAPPDATA%\m365` and applies the ACL;
3. creates, **disabled**, the tasks under `\Assistant\` in Task Scheduler:

| Task | Command | Interval | Max duration |
|---|---|---|---|
| `\Assistant\collecte` | `collecter` | every 5 min | 8 min |
| `\Assistant\teams` | `collecter --teams` | every minute | 3 min |
| `\Assistant\sauvegarde` | `sauvegarder` | daily at 12:30 (runs on catch-up if off) | 30 min |

They run `pythonw.exe -X utf8 -m assistant …` (no console window), working directory = repository root, low priority, single instance, and only while the user is logged in. Enable and stop:

```powershell
Enable-ScheduledTask -TaskPath '\Assistant\' -TaskName collecte     # same for teams, sauvegarde
Disable-ScheduledTask -TaskPath '\Assistant\' -TaskName collecte
```

The CLI launcher is `bin\visum.cmd` (`py -3.12 -m visum`, UTF-8).
The installer is idempotent: re-running it reapplies ACLs and recreates the tasks in disabled state.

## Connecting to Microsoft 365

1. Place `app.env` in the M365 config folder (table above): `TENANT_ID=…` and `CLIENT_ID=…`, obtained through a secure channel.
2. Run `visum connexion` (Windows: `bin\visum.cmd connexion`): prints a URL (`https://microsoft.com/devicelogin`) and a code to enter in a browser with the account holder's account; waits up to 15 minutes and writes `token.json` atomically with restricted permissions.
3. Run `visum connexion --etat`: validity, expiration, and granted scopes (reads the file, no network call).

Sign-in requests a **fixed** list of scopes (`auth.SCOPES_CONNEXION`): `SCOPES_DEFAUT` plus `Calendars.ReadWrite` and `Mail.ReadWrite`, nothing more (corporate tenants often disable user consent: any scope outside admin consent blocks sign-in). Access tokens, refresh tokens, and device codes are never printed or returned; a Microsoft refusal returns its `AADSTS…` code and message.
The token refreshes automatically afterward; if it expires permanently, re-run `visum connexion`.

Recommended order: installer (secured folders) → `app.env` and `assistant.ini` → `connexion` → `etat` (scopes, file protection) → enable scheduling.

## Limitations

- **Semantic search**: Linux and macOS only. On Windows, `[recherche] actif` defaults to `0`, `recherche installer` refuses with a clear message, and exact-word FTS5 search remains available.
- **Windows logs**: `pythonw` has no console, so task stdout/stderr is discarded. Failed passes remain visible in the database via `visum collecte etat` and `visum etat` (`echecs_recents`).
- **Windows session**: tasks only run while the user is logged in (same as a macOS user LaunchAgent).
- **Windows token under `%APPDATA%`**: with an enterprise roaming profile, this folder syncs to the domain server; on a standalone or non-roaming Azure AD machine, nothing leaves the host.
- **Windows redirected `AppData`**: attachment-blocked directories are checked under `%USERPROFILE%`; redirection outside the profile is not covered.
- **macOS**: `StartInterval` does not replay passes missed during sleep (the next pass catches up); a missed daily backup runs on wake, not if the Mac was powered off. Error logs (`journaux/*.log`) do not rotate automatically. macOS displays a "Background Items Added" notification on activation.
- **Without a control bridge**: set `[notification] mode = notes` or `command` in `assistant.ini`.

## Verification status across platforms

The codebase was developed and verified on Linux (pure unit tests with simulated OS, CLI tested in a temporary `HOME`, `installer.sh` tested for template substitution and folder creation). Items to verify on a real macOS / Windows machine:

- **macOS**: `installer.sh` (`plutil -lint`, `launchctl bootstrap`), the three LaunchAgents (intervals, `Nice`, error logs), `collecter` under `launchd`.
- **Windows**:
  - `installer.ps1` under Windows PowerShell 5.1 (unbounded repetition without `-RepetitionDuration`);
  - SID-based ACL creation and read-back in `visum etat` (`icacls` output under OEM code page, `AzureAD\name` accounts);
  - `msvcrt` locking across concurrent passes (`collecter --teams` concurrency and blocking lock during token refresh);
  - `os.replace` of the token and backup files while another process reads them;
  - `bin\visum.cmd` Unicode handling and `pythonw` inside scheduled tasks;
  - `tzdata` installation by the installer.
- **Both**: live `visum connexion` against Microsoft (tested with a fake HTTP client).
