"""Unit tests for api_sync's converters (no browser, no network).

    python backend/tests/test_api_sync.py
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
TMP = Path(tempfile.mkdtemp(prefix="zoomsync-api-"))
os.environ["ZOOM_DATA_DIR"] = str(TMP / "data")
os.environ["ZOOM_LOGS_DIR"] = str(TMP / "logs")
os.environ["ZOOM_TRANSCRIPTS_DIR"] = str(TMP / "out")

import api_sync  # noqa: E402
from index_store import IndexStore  # noqa: E402

START_MS = 1767323045000  # long past, so nothing counts as recent


class FakeApi:
    """Stands in for ZoomApi; `notes` maps id -> dict(updated, body, transcript, summary)."""

    notes: dict = {}
    fetched: list = []
    asked: list = []

    def __init__(self, page):
        pass

    def connect(self):
        pass

    def iter_notes(self, max_pages):
        for nid, n in self.notes.items():
            start = n.get("start", START_MS)
            yield {"notes": {"id": nid, "title": nid, "updatedInfo": {"time": n["updated"]}, "meetingNotes": {}},
                   "meeting": {"topic": nid, "startTime": str(start), "endTime": str(start + 60_000), "meetingId": nid}}

    def content(self, nid):
        self.fetched.append(nid)
        title = self.notes[nid].get("body")
        return {"blocks": {"b": {"id": "b", "parentId": nid, "type": "BLOCK_TYPE_PARAGRAPH", "seq": "a",
                                 "content": {"title": title}}}} if title else {}

    def transcript(self, nid):
        text = self.notes[nid].get("transcript")
        return {"items": [{"text": text, "startTime": "00:00:01.0", "userId": "1"}]} if text else {}

    def generate_summary(self, nid):
        self.asked.append(nid)
        self.notes[nid]["body"] = self.notes[nid].get("will_generate", "")
        return (self.notes[nid]["body"], "generated" if self.notes[nid]["body"] else "timeout")

    def meeting_summary(self, meeting_id, account_id):
        return self.notes[meeting_id].get("summary", ("", "none"))


def _sync(index, backfill=False):
    from sync import RunStats

    FakeApi.fetched = []
    real, api_sync.ZoomApi = api_sync.ZoomApi, FakeApi
    api_sync.config.BACKFILL = backfill
    try:
        code = api_sync.process(None, index, None, RunStats())
    finally:
        api_sync.ZoomApi = real
        api_sync.config.BACKFILL = False
    return code, list(FakeApi.fetched)


def _text(index, nid):
    return Path(index.get("z_" + nid)["file"]).read_text(encoding="utf-8")


def test_stub_is_replaced_when_zoom_fills_it_in() -> None:
    import time

    index = IndexStore(path=TMP / "stub.json")
    FakeApi.notes = {"STUB": {"updated": "t1", "start": int(time.time() * 1000)}}
    _sync(index)
    assert index.get("z_STUB")["status"] == "no_transcript"
    assert "_No summary in Zoom._" in _text(index, "STUB")
    FakeApi.notes["STUB"].update(updated="t2", body="The summary", transcript="Every word")
    _, fetched = _sync(index)  # well inside the 6 h backoff
    assert fetched == ["STUB"], fetched
    text = _text(index, "STUB")
    assert text.index("## Summary") < text.index("The summary") < text.index("## Transcript") < text.index("Every word")


def test_matching_notes_settle_and_backfill_verifies() -> None:
    index = IndexStore(path=TMP / "settle.json")
    FakeApi.notes = {"DONE": {"updated": "t1", "body": "Old", "transcript": "Words"}}
    assert _sync(index)[1] == ["DONE"]
    assert _sync(index)[1] == [] and _sync(index, backfill=True)[1] == []
    # Zoom has more, without a new "updated" time: backfill still catches it.
    FakeApi.notes["DONE"]["body"] = "Old and more"
    index.get("z_DONE")["last_checked"] = "2026-02-01T00:00:00+00:00"
    assert _sync(index)[1] == []
    assert _sync(index, backfill=True)[1] == ["DONE"]
    assert "Old and more" in _text(index, "DONE")


def test_notes_from_older_layout_are_refreshed_once() -> None:
    index = IndexStore(path=TMP / "layout.json")
    FakeApi.notes = {"OLD": {"updated": "t1", "body": "B", "transcript": "T"}}
    _sync(index)
    del index.get("z_OLD")["api_layout"]
    assert _sync(index)[1] == ["OLD"] and _sync(index)[1] == []


def test_meeting_summary_fallback_and_no_access() -> None:
    index = IndexStore(path=TMP / "fallback.json")
    FakeApi.notes = {"A": {"updated": "t", "transcript": "T", "summary": ("AI summary", "ok")},
                     "B": {"updated": "t", "transcript": "T", "summary": ("", "no_access")}}
    _sync(index)
    assert "## Summary\n\nAI summary" in _text(index, "A") and "has_summary: true" in _text(index, "A")
    assert "has not shared it with you" in _text(index, "B") and "has_summary: false" in _text(index, "B")


def test_richer_file_is_kept() -> None:
    index = IndexStore(path=TMP / "keep.json")
    FakeApi.notes = {"K": {"updated": "t1", "body": "Good summary", "transcript": "T"}}
    _sync(index)
    FakeApi.notes["K"].update(updated="t2", body="")
    _sync(index)
    assert "Good summary" in _text(index, "K")
    assert _sync(index)[1] == []  # and it isn't re-read forever
    # An API error in between must not make the sync forget what the file holds.
    good, FakeApi.transcript = FakeApi.transcript, lambda self, nid: 1 / 0
    FakeApi.notes["K"]["updated"] = "t3"
    try:
        assert _sync(index)[0] == 2
    finally:
        FakeApi.transcript = good
    _sync(index)
    assert "Good summary" in _text(index, "K")


def test_generate_summary_rules() -> None:
    import time

    words = "word " * 150
    index = IndexStore(path=TMP / "gen.json")
    FakeApi.asked = []
    FakeApi.notes = {
        "GEN": {"updated": "t", "transcript": words, "will_generate": "Made by Zoom"},
        "HAS": {"updated": "t", "transcript": words, "body": "Mine"},
        "SHORT": {"updated": "t", "transcript": "Hi"},
        "NOTR": {"updated": "t"},
        "FAILS": {"updated": "t", "transcript": words},
        "LIVE": {"updated": "t", "transcript": words, "start": int(time.time() * 1000)},
    }
    _sync(index)
    assert FakeApi.asked == [], "must be off by default"
    api_sync.config.GENERATE_SUMMARIES = True
    try:
        _sync(index)
        assert FakeApi.asked == ["GEN", "FAILS"], FakeApi.asked
        text = _text(index, "GEN")
        assert "Made by Zoom" in text and "summary_generated_by_sync: true" in text
        assert "summary_generated_by_sync" not in _text(index, "HAS")
        _sync(index)
        _sync(index)
        assert FakeApi.asked == ["GEN", "FAILS", "FAILS"], FakeApi.asked  # once if ok, twice at most
        index.get("z_GEN")["last_checked"] = "2026-02-01T00:00:00+00:00"
        _sync(index, backfill=True)
        assert "summary_generated_by_sync: true" in _text(index, "GEN"), "label must survive a re-read"
    finally:
        api_sync.config.GENERATE_SUMMARIES = False


def test_no_permission_does_not_reconnect() -> None:
    class Page:
        def evaluate(self, js, args):
            return [403, '{"reason":"REASON_NO_PERMISSION_TO_ACCESS_BLOCK"}']

    api_sync.REQUEST_GAP_S = 0
    api = api_sync.ZoomApi(Page())
    try:
        api.content("X")
    except api_sync.NoAccessError:
        return
    raise AssertionError("expected NoAccessError")


def _runs(*parts):
    return json.dumps([[0, text, attrs] for text, attrs in parts])


def test_blocks_to_markdown() -> None:
    page = "PAGE1"
    blocks = {
        page: {"id": page, "type": "BLOCK_TYPE_PAGE", "content": {"title": "Demo"}, "seq": "a0"},
        "h": {"id": "h", "parentId": page, "type": "BLOCK_TYPE_HEADING2", "seq": "a1",
              "content": {"title": _runs(("Decisions", "aiGenerated:true"))}},
        "b1": {"id": "b1", "parentId": page, "type": "BLOCK_TYPE_BULLET", "seq": "a2",
               "content": {"title": _runs(("Ship ", "26:\"u\""), ("v2", "8:1|aiGenerated:true"), (" now​", ""))}},
        "b2": {"id": "b2", "parentId": "b1", "type": "BLOCK_TYPE_BULLET", "seq": "a0",
               "content": {"title": _runs(("nested", ""))}},
        "d": {"id": "d", "parentId": page, "type": "BLOCK_TYPE_DIVIDER", "seq": "aJ",
              "content": {"title": json.dumps([[0, {"divider": "solid"}, ""]])}},
        "p": {"id": "p", "parentId": page, "type": "BLOCK_TYPE_PARAGRAPH", "seq": "b0",
              "content": {"title": json.dumps([[0, "See ", ""], [0, {"citation": {"id": "x"}}, ""], [0, "notes", ""]])}},
    }
    md = api_sync.blocks_to_markdown({"blocks": blocks}, page)
    assert md.startswith("### Decisions"), md
    assert "- Ship **v2** now" in md, md
    assert "  - nested" in md, md
    assert "---" in md and md.index("---") > md.index("nested"), md
    assert md.rstrip().endswith("See notes"), md
    assert "​" not in md


def test_transcript_grouping() -> None:
    data = {
        "items": [
            {"text": "Hello", "startTime": "00:00:10.000", "userId": "1"},
            {"text": "there.", "startTime": "00:00:12.000", "userId": "1"},
            {"text": "Hi!", "startTime": "00:00:15.500", "userId": "2"},
            {"text": "Who?", "startTime": "00:00:20.000", "userId": "9"},
        ],
        "speakers": [
            {"userId": "1", "username": "Ana", "speakerName": ""},
            {"userId": "2", "username": "", "speakerName": "Ben"},
        ],
    }
    md = api_sync.transcript_to_markdown(data)
    assert md.startswith("**Ana** [00:00:10]\nHello there."), md
    assert "**Ben** [00:00:15]\nHi!" in md, md
    assert "**Unknown speaker** [00:00:20]\nWho?" in md, md
    assert api_sync.transcript_to_markdown({"items": []}) == ""


def test_meta_and_frontmatter() -> None:
    entry = {
        "notes": {"id": "N1", "title": "Weekly: Sync", "updatedInfo": {"time": "2026-01-02T03:04:05Z"},
                  "meetingNotes": {"tags": [{"name": "Weekly Forecast Call"}, {"name": "2026"}], "hasRecording": True}},
        "meeting": {"topic": "Weekly: Sync", "meetingNumber": "123", "hostInfo": {"displayName": "Ana"},
                    "startTime": "1767323045000", "endTime": "1767326645000"},
        "participants": [{"name": "Ana", "joinStatus": "joined"}, {"name": "Ben", "joinStatus": "joined"},
                         {"name": "Cy", "joinStatus": "not_joined"}, {"name": "Ana", "joinStatus": "joined"}],
        "participantSize": 3,
    }
    meta = api_sync.note_meta(entry)
    assert meta["joined"] == ["Ana", "Ben"] and meta["invited"] == ["Cy"], meta
    doc = api_sync.render_note(meta, "Body", "**Ana** [00:00:01]\nHi")
    fm = doc.split("---\n")[1]
    assert 'title: "Weekly: Sync"' in fm, fm
    assert "meeting_topic" not in fm  # same as title
    assert "  - zoom-notes" in fm and "  - zoom/weekly-forecast-call" in fm and "  - zoom/t-2026" in fm, fm
    assert 'participants:\n  - "Ana"\n  - "Ben"' in fm and 'invited_not_joined:\n  - "Cy"' in fm, fm
    assert "has_transcript: true" in fm and "has_recording: true" in fm, fm
    assert 'zoom_url: "https://mynotes.zoom.us/N1"' in fm, fm
    assert "\n# Weekly: Sync\n" in doc and "## Transcript" in doc
    dest = api_sync._dest(meta, "z_N1")
    assert dest.name.endswith("-Weekly_Sync__z_N1.md") and dest.parent.name == f"{meta['start']:%Y-%m}", dest


if __name__ == "__main__":
    test_blocks_to_markdown()
    test_transcript_grouping()
    test_meta_and_frontmatter()
    test_stub_is_replaced_when_zoom_fills_it_in()
    test_matching_notes_settle_and_backfill_verifies()
    test_notes_from_older_layout_are_refreshed_once()
    test_meeting_summary_fallback_and_no_access()
    test_richer_file_is_kept()
    test_generate_summary_rules()
    test_no_permission_does_not_reconnect()
    print("api_sync converters and sync rules: ok")
