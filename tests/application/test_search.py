"""Search reads the archive as it exists, including meetings saved by older versions."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from greffier.adapters.store_files import FileStore
from greffier.application.search import Match, SearchResult, find, terms
from greffier.domain.meeting import StoredMeeting
from greffier.domain.models import Span, Utterance


def saved_meeting(identifier: str, *utterances: Utterance) -> StoredMeeting:
    return StoredMeeting(
        identifier, Path(f"{identifier}.wav"), datetime.now(UTC), 80.0,
        list(utterances), [], {"v1": "Zoé"}, {}, [], subject="Budget prévisionnel",
    )


def test_search_returns_recent_passages_with_their_original_words_and_sources(tmp_path):
    store = FileStore(tmp_path)
    latest = "2026-09-10_10h02_budget"
    older = "2026-09-02_10h00_revue"
    store.record(saved_meeting(older, Utterance(Span(15, 23), "On révise le budget.")))
    store.record(saved_meeting(
        latest, Utterance(Span(62, 70), "Le budget\n  RÉVISÉ est approuvé.", "v1"),
        Utterance(Span(70, 72), "Budget."), Utterance(Span(72, 76), "À réviser."),
    ))

    result = find(store, terms("RE\u0301VISE budget, révisé"), lambda meeting: meeting.subject)

    assert result == SearchResult([
        Match(latest, "Budget prévisionnel", "Le budget RÉVISÉ est approuvé.", 62, "Zoé"),
        Match(older, "Budget prévisionnel", "On révise le budget.", 15),
    ], 0)


def test_old_and_unreadable_files_and_limit(tmp_path):
    store = FileStore(tmp_path)
    unreadable = {"2026-09-13": "{", "2026-09-12": '{"format": 100}', "2026-09-11": "{}"}
    for identifier, content in unreadable.items():
        (tmp_path / f"{identifier}.json").write_text(content, encoding="utf-8")
    latest = store.record(saved_meeting("2026-09-10"))
    old_format = json.loads(latest.read_text(encoding="utf-8"))
    del old_format["sujet"]
    old_format["format"] = 1
    latest.write_text(json.dumps(old_format), encoding="utf-8")
    store.record(saved_meeting("2026-09-09"))

    result = find(store, terms("budget"), lambda _: "Budget", limit=1)

    assert result == SearchResult([Match("2026-09-10", "Budget", "Budget")], 3, True)
    assert store.delete("2026-09-10")
    assert find(store, terms("budget"), lambda _: "Budget", limit=1) == SearchResult([
        Match("2026-09-09", "Budget", "Budget"),
    ], 3)


def test_empty_query_and_cancelled_scan_leave_the_archive_unread(tmp_path):
    store = FileStore(tmp_path)
    (tmp_path / "2026-09-13.json").write_text("{}", encoding="utf-8")

    assert find(store, terms("..."), lambda meeting: meeting.subject) == SearchResult([], 0)
    assert find(store, terms("budget"), lambda meeting: meeting.subject,
                cancelled=lambda: True) == SearchResult([], 0)
