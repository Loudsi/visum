> 🇫🇷 [Version française](docs/fr/PIEGES_GRAPH.md)

# Microsoft Graph & Tenant Gotchas

Observed in production and already handled in `assistant/connecteurs/m365/connecteur.py`. Keep this reference handy when reading warnings from `visum etat`.

## Teams Chats

- **`lastUpdatedDateTime` on chats is unreliable** (active chats can report timestamps months old). Visum reads `lastMessagePreview` via `$expand=lastMessagePreview,members&$top=50` (paginated, up to 30 pages).
- **Combining `$select` on `/me/chats` fails** (`400 BadRequest`): Visum uses the minimal URL without `$select`.
- **Previews only retain the last message**: if the owner replied last, a preceding message from someone else would be hidden. Whenever a chat moves, Visum reads all messages newer than the cursor.
- **Some chats return `403`**: skipped with a warning while collection continues.
- On some chats, `$select` on messages returns `400` or `500`: Visum falls back to an unfiltered call.
- **Phantom `@odata.nextLink` on the self-notes chat**: Graph sometimes returns a `nextLink` on an incomplete page whose next page fails with `500`. Visum treats any page shorter than `$top` as the last page and gracefully closes on `5xx` with a warning (repeated failures raise a `sante` alert).
- **Self-notes chat (`48:notes`) is special**: `/members` returns `400`; it is collected separately by its well-known ID.
- Chat attachments are SharePoint/OneDrive share links; files not shared with the owner return `403`/`404` and are reported verbatim.

## Team Channels & Meetings

- **Teams channels often return `403`** on locked-down enterprise tenants (not covered; reported once as a warning).
- **Meeting transcripts** are frequently disabled by tenant policy (`403`) and are not used.

## Who Wrote What (`emetteur`)

- **Graph signs every API-posted message with the owner's identity**, even when sent by an agent. Visum distinguishes the owner from the agent using its own `envoi` table, the `🤖 Assistant` prefix, and `ecritures.log`. Always read `emetteur`, never the display name.

## Email & Calendar

- Emails are collected from `/me/messages` (all folders), not just `/mailFolders/inbox`, so rules/folders do not hide notifications.
- Calendar requests send `Prefer: outlook.timezone="UTC"`: Graph returns timestamps without an explicit offset, in UTC.
- Meeting responses made directly in Outlook appear on the next collection pass.

## Rate Limits & Uncertain Writes

- On **`429 Too Many Requests`**, collection backs off automatically — do not retry manually in a tight loop.
- **Never replay an uncertain write** (POST, PATCH, DELETE): verify in Teams/Outlook first, then resolve the outcome with `visum envoi resoudre`.

## Permissions & Admin Consent

- **Tenants that disable user consent** require an Entra administrator to grant admin consent; never attempt workarounds.
- Copy any `AADSTS…` error code **verbatim** into the IT support ticket.
- Inspect actual granted scopes from the local token (`visum connexion --etat`, `visum etat`), never by probing APIs.
