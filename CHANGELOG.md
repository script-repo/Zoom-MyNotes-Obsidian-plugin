# Changelog

## 1.9.0

### Added
- **Generate missing summaries** (off by default): when a note has a transcript but no summary, the sync has Zoom's AI write one. The summary is added to the note in Zoom and to the file, which is marked `summary_generated_by_sync: true`.

### Fixed
- **Notes saved empty and never filled in.** A note synced while its meeting was starting had no content yet, and later changes in Zoom were ignored during the retry backoff. Changed notes are now always re-read, and recent notes are rechecked until they have a summary and a transcript.
- **Missing summaries.** When a note has no body, the sync now uses the meeting's AI summary if you have access to it. If the host has not shared it, the file says so.

### Changed
- Files are laid out as `## Summary` followed by `## Transcript`, with `has_summary` in the frontmatter. Existing 1.8.0 files are refreshed once.
- "Full backfill sync" also compares existing files with Zoom and updates any that differ. A file is never replaced with one that has less in it.

## 1.8.0

**The sync now reads notes from Zoom's My Notes data API instead of scraping the page.** See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) for how it works and why.

### Changed
- **Syncs from the new Zoom My Notes site.** Zoom moved My Notes from `docs.zoom.us/notes` to `mynotes.zoom.us`, which broke syncing (0 notes found). The sync now uses the site's own JSON endpoints through the signed-in browser session, read-only.
- Note files are named by the **real meeting date** and keyed by Zoom's note ID (`…__z_<id>.md`), so meetings with the same title no longer collide.
- "Full backfill sync" pages through the whole history via the API.

### Added
- **YAML frontmatter**: `title`, `date`, `start`, `end`, `meeting_topic`, `meeting_number`, `host`, `participants`, `invited_not_joined`, `participant_count`, `has_transcript`, `has_recording`, `zoom_note_id`, `zoom_url`.
- **Zoom tags as Obsidian tags** (`zoom/<tag>`), plus `zoom-notes` on every note and the original names in `zoom_tags`.
- **Speaker-attributed transcripts** with timestamps (`**Name** [hh:mm:ss]`).
- The note body as Markdown (headings, bullets, numbered lists, bold, dividers).
- Notes edited in Zoom are re-synced automatically. Recent meetings without a transcript yet are rechecked with backoff.

### Fixed
- **Interactive sign-in never finished** after SSO: the login loop's `time.sleep` stopped Playwright from processing the post-login navigation, so it waited on a stale Okta URL until the timeout.
- **Deploy failed on macOS 12** ("Chrome did not launch and bundled Chromium did not either"): Playwright 1.65+ ships a driver that can't run on Monterey, so 1.64.1 is now installed there.

### Compatibility
- `ZOOM_LEGACY_UI=1` restores the pre-1.8 page scraper.
- Files from 1.7.x are left in place. Run **Deploy** once after updating.
