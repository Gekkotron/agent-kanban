# Images on cards — design (T-323)

Status: decided by the worker from the card ("I want to add screenshots on the task, I want to copy/paste images"); defaults posted on the card for the human to override.

## Intent

Attach screenshots to a card, mostly by pasting from the clipboard, so a bug report carries the picture and the agent working the card can look at it.

## Decisions

- **Ways in:** Cmd/Ctrl+V anywhere in an open card or in the New task dialog (a text-only paste behaves as before), dropping image files on the dialog, and an "Add image" file picker (several at once). In the New task dialog the images wait in the browser and upload right after the card is created.
- **Showing them:** an Images section under Acceptance criteria with thumbnails; a click opens the full image in a new tab; the x button removes it after a second click within 3 s (no browser dialogs). The board card shows a quiet `🖼 N` chip, not a thumbnail, to keep columns dense.
- **Storage:** files on disk at `<attachments dir>/<task id>/<random id>.<ext>`, metadata in a `task_attachments` table (schema v9). The directory defaults to `kanban_data/attachments` next to the database, so a throwaway database (tests, a second board) never writes into the real board's folder; `KANBAN_ATTACHMENTS_DIR` overrides it.
- **Limits:** PNG, JPEG, GIF, WebP only, detected from the file's signature (not its name or Content-Type); no SVG, which can carry script. 10 MB per image, 20 per card. Served with `nosniff` and the stored type.
- **History:** `attach` / `detach` rows with the file name, so the card's activity shows who added or removed what, and the live feed refreshes other open views.
- **Agents:** `GET /api/tasks/{id}` and MCP `kanban_get` return `attachments[]` with `url` and the absolute `path`; the worker brief lists the paths so a worker opens them with its Read tool. The raw-bytes endpoints are left out of the HTTP MCP bridge.

## API

- `POST /api/tasks/{id}/attachments?filename=…` with the image as the raw request body → 201 attachment; 400 wrong type or card full; 413 too large; 404 unknown card.
- `GET /api/tasks/{id}/attachments/{aid}` → the image.
- `DELETE /api/tasks/{id}/attachments/{aid}` → `{ok: true}`.
- `GET /api/board` cards carry `attachments`: the count.

No new dependency: a raw body avoids `python-multipart`.

## Not done

- No inline images inside the description text; no image editing or annotation.
- Archiving a card keeps its images; nothing deletes cards today, so there is no orphan clean-up.
