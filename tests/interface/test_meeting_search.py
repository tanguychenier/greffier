"""The Meetings tab opens the local search and can return to a found meeting."""

from __future__ import annotations

import time
from datetime import UTC, datetime
from pathlib import Path

from greffier.domain.meeting import StoredMeeting
from greffier.domain.models import Span, Utterance


def test_searching_a_passage_selects_its_meeting(window):
    identifier = "2026-09-10_10h02_budget"
    window.store.record(StoredMeeting(
        identifier, Path("budget.wav"), datetime.now(UTC), 80.0,
        [Utterance(Span(61, 76), "Le budget est révisé.", "v1")],
        [], {"v1": "Zoé"}, {}, [], subject="Budget prévisionnel",
    ))
    window.tabs.reveal("Réunions")
    window._search_library()
    dialog = window._search_dialog
    dialog.query.insert(0, "BUDGET REVISE")
    dialog.button.invoke()
    deadline = time.monotonic() + 3
    while dialog.polling is not None and time.monotonic() < deadline:
        window.root.update()
        window.root.after(20)

    rows = dialog.rows.get_children()
    assert len(rows) == 1
    dialog.rows.selection_set(rows[0])
    window.root.update()
    passage = dialog.passage.get("1.0", "end")
    assert "1:01 · Zoé" in passage
    assert "Le budget est révisé." in passage
    dialog.open_button.invoke()

    assert not dialog.winfo_exists()
    assert window.listing.selection() == (identifier,)
