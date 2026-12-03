"""The export button routes a chosen HTML document to the meeting report."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

from greffier.domain.meeting import StoredMeeting
from greffier.domain.models import Span, Utterance
from greffier.interface import asking
from greffier.interface.window import Window


def test_exporting_an_html_report_from_the_save_dialog(monkeypatch, tmp_path):
    meeting = StoredMeeting(
        identifier="recette",
        audio=Path("/fixture/recette.wav"),
        processed_at=datetime(2026, 9, 10, 10, 0, tzinfo=UTC),
        duration=6,
        utterances=[Utterance(Span(0, 3), "La recette est prête.", voice="v1")],
        turns=[],
        names={"v1": "Jacques"},
        propositions={},
        warnings=[],
    )
    target = tmp_path / "recette.html"
    window = SimpleNamespace(
        _selection=lambda: meeting.identifier,
        store=Mock(read=Mock(return_value=meeting)),
        status_line=Mock(),
        root=object(),
        config=SimpleNamespace(paths=SimpleNamespace(minutes_folder=tmp_path)),
        says=lambda key: key,
    )

    def choose(_title, *, initialfile, filetypes, parent):
        assert initialfile == "recette.srt"
        assert ("reunions.format_rapport", "*.html") in filetypes
        assert parent is window.root
        return str(target)

    monkeypatch.setattr(asking, "where_to_save", choose)
    Window._export_selection(window)

    report = target.read_text(encoding="utf-8")
    assert report.startswith("<!doctype html>")
    assert "Jacques" in report and "La recette est prête." in report
    assert "Aucun compte rendu enregistré." in report
    window.status_line.configure.assert_called_once()
