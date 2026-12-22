# Architecture

Since **1.8.0**, Zoom MyNotes Sync reads your notes from Zoom's **My Notes data API**, using the signed-in browser session. Earlier versions **scraped the web page**: they clicked through the notes list and copied text out of the screen. This document describes how the sync works now, and why it moved away from page scraping.

## At a glance

```
Obsidian plugin (TypeScript, main.js)
 ├─ Deploy wizard: Python venv, pip install, writes the bundled backend
 ├─ Commands / ribbon / auto-sync timer ──► runs backend/sync.py
 └─ Settings ──► ZOOM_* environment for the backend

Python backend (bundled in main.js, written to <vault>/.obsidian/zoom-mynotes-backend)
 sync.py ── lock, isolated worker, auth check, index, logging, exit codes
   ├─ login.py      visible browser for SSO sign-in (Okta, etc.); saves storage_state.json
   ├─ api_sync.py   1.8.0+: notes list, note body and transcript via the My Notes API
   └─ zoom_notes.py legacy page scraper (ZOOM_LEGACY_UI=1)
```

## How a sync works (1.8.0+)

1. **Session.** `sync.py` starts a headless browser (Chrome on macOS, Edge on Windows, Chromium on Linux) with the saved sign-in state and opens `https://mynotes.zoom.us/home`. If the session has expired, `login.py` opens a visible window for the sign-in. Single sign-on (Okta, SAML) needs a real browser and the user, so this step stays browser-based.
2. **Borrow the app's credentials.** The My Notes web app loads its own data from JSON endpoints and attaches a short-lived `Authorization: Bearer …` token plus a few `x-zm-*` headers. `api_sync.py` waits for the app's first notes-list request and copies those headers.
3. **Call the API from inside the page.** Requests run through `fetch()` inside the signed-in page (`page.evaluate`). Cookies, origin and TLS are therefore exactly the browser's, and no token handling is reimplemented in Python.
4. **Read, convert and write.** For every note that is due, it fetches the body and the transcript, converts them to Markdown, and writes one file per note into the vault.

### Endpoints used (all lookups)

| Endpoint | Returns |
|---|---|
| `GET /api/file/meeting_notes/my_notes?pageSize=50&meetingInfoRequired=true&timeType=modified&asc=false&pageToken=…` | Notes list (paged by `nextPageToken`). Each entry has the note ID, title and last-updated time; the meeting topic, number, host and start/end times; participants with join status; and the note's Zoom tags. |
| `GET /api/page/{id}/content?returnEncodedData=true&fileId={id}` | Note body: base64-encoded JSON blocks (headings, bullets, paragraphs, dividers) |
| `GET /api/bridge/meeting/transcripts/v2?meetingId=&fileId={id}` | Transcript lines (text, start, end, speaker ID) and the speaker list |
| `POST /api/hub/files/batch_get_meeting_assets` | The meeting's AI summary doc. Only looked up when the note itself has no body. The host may not have shared it (HTTP 403) |

The sync **never calls write endpoints itself**. It doesn't star, delete, comment or share.

### Generated summaries (opt-in)

With **Generate missing summaries** on, a note that has a transcript of at least 100 words but no summary is opened in the headless page, and the sync presses Zoom's own **Generate summary** button. Zoom's page streams the text and saves it into the note, so the page stays open until the saved text can be read back. Calling the streaming endpoint directly would not save anything in Zoom.

It waits until 2 hours after the meeting ended, checks that the note is still empty just before pressing the button, and tries at most twice per note. The file gets `summary_generated_by_sync: true`.

### What gets written

```markdown
---
title: "Weekly Team Sync"
date: 2026-01-12
start: 2026-01-12T10:00-05:00
end: 2026-01-12T11:00-05:00
meeting_number: "12345678901"
host: "Jane Doe"
participants:
  - "Jane Doe"
  - "John Roe"
participant_count: 6
tags:
  - zoom-notes
  - zoom/weekly-team-sync
zoom_tags:
  - "Weekly Team Sync"
has_summary: true
has_transcript: true
has_recording: false
zoom_note_id: "AbCdEfGhIjKlMnOpQrStUv"
zoom_url: "https://mynotes.zoom.us/AbCdEfGhIjKlMnOpQrStUv"
---

# Weekly Team Sync

## Summary

### Key Outcomes
…note body as Markdown…

## Transcript

**Jane Doe** [00:00:10]
Hey, John.
```

Files go to `<output folder>/YYYY-MM/YYYY-MM-DD-<title>__z_<zoom note id>.md`, dated by the meeting's real start time.

### When a note is synced

| Situation | Action |
|---|---|
| Note not in the index | Sync it |
| Note changed in Zoom since the last sync (`updatedInfo.time` changed) | Sync it again, overwriting the same file |
| Last read before the meeting ended plus 2 hours | Read it again: Zoom creates the note when the meeting starts and fills it in afterwards |
| Summary or transcript missing, and the meeting ended less than 3 days ago | Save the note, then recheck it at most hourly |
| Saved by a version with an older file layout (`API_LAYOUT`) | Read it again once |
| Full backfill | Also re-read notes not checked in the last 12 hours, and rewrite files that differ from Zoom |
| Zoom returns less than the saved file has | Keep the file and log a warning |
| No transcript, older meeting | Save it as final, without a transcript |
| Title or date changed | Write the new file, then remove the old one (only inside the output folder) |

Each run handles up to `ZOOM_MAX_ITEMS` notes (25, or 100 with `--backfill`). A normal run checks the 200 most recently modified notes; a backfill pages through the whole history.

### Resilience

- **Expired token:** HTTP 401/403 triggers one automatic re-capture of the app's headers.
- **Rate limits:** requests are spaced 0.6 s apart, and HTTP 429/5xx are retried after 5, 10 and 15 s.
- **Locking and crashes:** the existing machinery is unchanged: the lock file, the isolated worker process, and the index with atomic writes.

## Why move away from the page scraper

The old design drove the My Notes UI the way a person would: wait for the "My Notes" panel, read the list rows, click a row, open the ⋮ menu, choose "Copy page content", and read the clipboard. It worked, but everything depended on Zoom's page layout. In late 2026 Zoom moved My Notes to its own site, `mynotes.zoom.us`, and redesigned it. That exposed every weakness of scraping at once.

| Problem with scraping | What happened | With the API |
|---|---|---|
| **Coupled to the page layout** | `docs.zoom.us/notes` started redirecting to the Docs home page, the panel the scraper waited for never appeared, and syncs found **0 notes** | The data comes from the endpoints the app itself loads, so visual redesigns don't affect it |
| **No real dates** | New list rows show only a time ("10:31 AM · Hosted by me"), so every file was dated *today* | `meeting.startTime` gives the exact start and end |
| **Title-based matching** | Two meetings with the same name (for example recurring rooms) opened the same note and produced duplicate files | Every note has a permanent ID, used in the filename and the index |
| **Navigation state** | Notes now open as separate pages, so after the first note the list was gone ("Note list disappeared") and later notes failed | No list to navigate: each note is fetched by ID |
| **Clipboard and menus** | Copying via the ⋮ menu depends on menu labels, clipboard permissions and timing | The body arrives as structured blocks, converted to Markdown |
| **Lost structure** | Copied text flattened everything, so there was no reliable participant list, tags or speaker names | Participants, host, Zoom tags and speaker-attributed transcripts come straight from the data |
| **Slow** | Scrolling, clicking "load more" and waiting for menus took seconds per note | About 2 s per note including polite delays; a full history of about 200 notes takes a few minutes |

### Why not drop the browser entirely?

Sign-in goes through the organization's SSO (Okta/SAML), which needs a real browser and the user. The API's Bearer token is issued and refreshed by the web app itself. Keeping one headless page open and borrowing its headers gives all the benefits of the API without reverse-engineering Zoom's token flow, which would be the most fragile piece. A fully browser-free mode could come later if that flow turns out to be stable.

## Trade-offs and caveats

- **Undocumented API.** These are Zoom's internal web endpoints, not a public API. They can change without notice, just as the page layout did. Changes there tend to be less frequent than UI redesigns, and they break loudly (HTTP errors) instead of silently returning wrong or empty data.
- **Legacy fallback.** Set `ZOOM_LEGACY_UI=1` to use the old page scraper (`zoom_notes.py`) if the API changes before a fix ships. Its mock-page tests still run in CI.
- **Your data only, read-only by default.** The sync reads the notes your own signed-in account can see, the same data the My Notes site shows you. Check that this kind of automation fits your organization's policies for its Zoom account.
- **Privacy.** Titles are not logged unless **Log meeting titles** is on. The session (`storage_state.json`) stays in the backend folder.

## Where things live

| Path | Role |
|---|---|
| `backend/api_sync.py` | API client (`ZoomApi`), block → Markdown, transcript and frontmatter rendering, sync loop |
| `backend/sync.py` | Entry point: lock, worker, auth, index; routes to `api_sync.process()` (or the legacy path) |
| `backend/config.py` | Defaults (`ZOOM_NOTES_URL=https://mynotes.zoom.us/home`, allowed hosts) and environment overrides |
| `backend/login.py` | Interactive SSO sign-in; saves `storage_state.json` |
| `backend/zoom_notes.py` | Legacy page scraper |
| `backend/tests/test_api_sync.py` | Converter, frontmatter and filename tests (no browser) |
| `src/provision.ts` | Writes the bundled backend; pins Playwright 1.64.1 on macOS 12 |
| `scripts/bundle-backend.mjs` | Embeds `backend/` into `src/backendBundle.generated.ts` |
