"""The offline review reports source quotations and their limits."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

from greffier.domain.local_recap import render_recap
from greffier.domain.meeting import StoredMeeting
from greffier.domain.models import Span, Utterance
from greffier.domain.profiles import FRENCH, NEUTRAL


def _meeting(*utterances: Utterance) -> StoredMeeting:
    return StoredMeeting(
        identifier="2026-09-10_point",
        audio=Path("/fixture/private/recording.wav"),
        processed_at=datetime(2026, 9, 10, 10, 0, tzinfo=UTC),
        duration=3900,
        utterances=list(utterances),
        turns=[],
        names={"v1": "Élodie"},
        propositions={"v2": "Alex"},
        warnings=[],
        subject="Point <recette>",
    )


def test_quotes_markers_and_questions_without_assigning_action_to_the_speaker():
    meeting = _meeting(
        Utterance(Span(3661.5, 3664), "On retient l'option B.", "v1"),
        Utterance(Span(63, 66), "Est-ce que cela suffit ?", "v2"),
        Utterance(Span(32, 34), "Je prends la relecture.", "v1"),
    )
    note = render_recap(meeting, FRENCH)

    assert note.startswith(r"# Relevé local · Point \<recette\>")
    assert "à vérifier" in note
    assert "00:00:32 · Élodie (locuteur)** — « Je prends la relecture. »" in note
    assert "01:01:01 · Élodie (locuteur)** — « On retient l'option B. »" in note
    assert note.index("00:00:32") < note.index("01:01:01")
    assert "00:01:03 · locuteur non nommé** — « Est-ce que cela suffit ? »" in note
    assert "Alex" not in note
    assert "Échéance" not in note and "Responsable" not in note
    assert str(meeting.audio) not in note


def test_only_detection_never_means_nothing_was_decided():
    note = render_recap(
        _meeting(Utterance(Span(0, 3), "Le dossier est sur la table.", "v1")),
        FRENCH,
    )

    assert "Aucune formulation repérée." in note
    assert "Aucune question repérée." in note
    assert "Le dossier est sur la table" not in note


def test_low_confidence_candidates_are_counted_without_becoming_quotes():
    note = render_recap(
        _meeting(Utterance(Span(0, 3), "On décide d'acheter le serveur.", confidence=0.25)),
        FRENCH,
    )

    assert "Aucune formulation repérée." in note
    assert "Passages écartés pour faible confiance de transcription · 1" in note
    assert "serveur" not in note


def test_other_languages_leave_french_decision_patterns_inactive():
    note = render_recap(
        _meeting(
            Utterance(Span(0, 3), "On retient cette procédure.", "v1"),
            Utterance(Span(3, 5), "When can we start?"),
        ),
        NEUTRAL,
    )

    assert "Aucune formulation repérée." in note
    assert "When can we start?" in note
