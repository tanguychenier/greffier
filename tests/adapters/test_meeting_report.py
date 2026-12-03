"""The exported meeting is readable on its own and keeps private inputs out."""

from __future__ import annotations

import os
import stat
from datetime import UTC, datetime
from pathlib import Path

import pytest

from greffier.adapters.meeting_report import render_report, write_report
from greffier.domain.meeting import StoredMeeting
from greffier.domain.models import Span, Utterance


@pytest.fixture
def meeting() -> StoredMeeting:
    return StoredMeeting(
        identifier="2026-09-10_point",
        audio=Path("/fixture/private/recording.wav"),
        processed_at=datetime(2026, 9, 10, 10, 0, tzinfo=UTC),
        started_at=datetime(2026, 9, 10, 9, 30, tzinfo=UTC),
        subject="Recette & validation",
        duration=3604.2,
        utterances=[
            Utterance(Span(61.5, 65.0), "C'est peut-être jeudi.", confidence=0.51),
            Utterance(Span(4.5, 6.0), "La recette est prête.", voice="v1"),
        ],
        turns=[],
        names={"v1": "Élodie"},
        propositions={"v2": "Un prénom proposé"},
        warnings=[],
    )


def test_report_contains_minutes_and_attributed_transcript_in_order(meeting: StoredMeeting):
    report = render_report(meeting, "# Ancien titre\n\n## Décisions\n\n- Recette validée.")

    assert report.startswith("<!doctype html>")
    assert "<h1>Recette &amp; validation</h1>" in report
    assert "Ancien titre" not in report
    assert "10/09/2026 à 09:30" in report
    assert "01:00:04" in report
    assert "Recette validée." in report
    assert "<time>00:00:04</time> <strong>Élodie</strong>" in report
    assert "<time>00:01:01</time> <strong>Indéterminé</strong>" in report
    assert report.index("La recette est prête.") < report.index("C&#x27;est peut-être jeudi.")
    assert report.count("Transcription incertaine") == 1
    assert str(meeting.audio) not in report
    assert "Un prénom proposé" not in report


def test_minutes_and_transcript_remain_inert(meeting: StoredMeeting):
    meeting.subject = ""
    meeting.utterances[1].text = "<b>À vérifier</b>"
    meeting.names["v1"] = "Diane <du bureau>"
    report = render_report(
        meeting, "# Décisions\n\nVoir [la source](https://example.test/fiche). <b>Détail</b>"
    )

    assert "<title>Décisions</title>" in report
    assert 'href="https://example.test/fiche"' not in report
    assert "https://example.test/fiche" in report
    assert "Content-Security-Policy" in report
    assert "&lt;b&gt;Détail&lt;/b&gt;" in report
    assert "&lt;b&gt;À vérifier&lt;/b&gt;" in report
    assert "Diane &lt;du bureau&gt;" in report


def test_missing_minutes_keep_the_export_useful(tmp_path: Path, meeting: StoredMeeting):
    meeting.started_at = None
    meeting.subject = ""
    target = tmp_path / "exports" / "reunion.html"
    write_report(target, meeting, tmp_path / "minutes")

    report = target.read_text(encoding="utf-8")
    assert "<title>2026-09-10_point</title>" in report
    assert "Aucun compte rendu enregistré." in report
    assert "La recette est prête." in report


@pytest.mark.skipif(os.name != "posix", reason="POSIX file modes are not Windows ACLs")
def test_written_report_is_private(tmp_path: Path, meeting: StoredMeeting):
    target = tmp_path / "reunion.html"
    write_report(target, meeting, tmp_path / "minutes")

    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_legacy_meeting_without_words_produces_a_readable_report(meeting: StoredMeeting):
    meeting.utterances.clear()
    report = render_report(meeting, "")
    assert "Aucun passage transcrit." in report
