"""Both primary adapters export a separate note from the existing transcript."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from typer.testing import CliRunner

from greffier.adapters.store_files import FileStore
from greffier.cli import application
from greffier.domain.meeting import StoredMeeting
from greffier.domain.models import Span, Utterance
from greffier.interface import asking
from greffier.interface.window import Window

_MINUTES = "# Compte rendu validé\n"
_IDENTIFIER = "2026-09-10_recette"


@pytest.fixture
def processed(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("GREFFIER_MINUTES__ENGINE", "aucun")
    data = tmp_path / "data"
    settings = tmp_path / "config.toml"
    settings.write_text(
        f'[chemins]\ndonnees = "{data.as_posix()}"\n[transcription]\nlangue = "fr"\n',
        encoding="utf-8",
    )
    saved = FileStore(data / "reunions")
    saved.record(StoredMeeting(
        identifier=_IDENTIFIER,
        audio=data / "recording.wav",
        processed_at=datetime(2026, 9, 10, 10, 0, tzinfo=UTC),
        duration=6,
        utterances=[Utterance(Span(2, 5), "On retient l'option B.", voice="v1")],
        turns=[],
        names={"v1": "Jacques"},
        propositions={},
        warnings=[],
    ))
    minutes = data / "comptes-rendus" / f"{_IDENTIFIER}.md"
    minutes.parent.mkdir()
    minutes.write_text(_MINUTES, encoding="utf-8")
    return settings, saved, minutes


def test_cli_stdout_needs_no_writer_and_writes_no_files(processed):
    settings, saved, minutes = processed
    before = sorted(path for path in minutes.parents[1].rglob("*"))
    result = CliRunner().invoke(application, ["releve", "--config", str(settings)])

    assert result.exit_code == 0, result.output
    assert result.stdout.startswith("# Relevé local")
    assert "00:00:02 · Jacques (locuteur)** — « On retient l'option B. »" in result.stdout
    assert saved.list_() == [_IDENTIFIER]
    assert minutes.read_text(encoding="utf-8") == _MINUTES
    assert sorted(path for path in minutes.parents[1].rglob("*")) == before


def test_cli_refuses_destinations_inside_greffiers_data(processed):
    settings, _, minutes = processed
    result = CliRunner().invoke(
        application, ["releve", "--config", str(settings), "--vers", str(minutes)]
    )

    assert result.exit_code == 1
    assert "en dehors du dossier de données de Greffier" in result.stderr
    assert minutes.read_text(encoding="utf-8") == _MINUTES


def test_cli_writes_an_explicit_file_outside_the_data_folder(processed, tmp_path):
    settings, _, minutes = processed
    target = tmp_path / "partage" / "releve.md"
    result = CliRunner().invoke(
        application, ["releve", "--config", str(settings), "--vers", str(target)]
    )

    assert result.exit_code == 0, result.output
    assert "Relevé local enregistré" in result.stdout
    assert "On retient l'option B." in target.read_text(encoding="utf-8")
    assert minutes.read_text(encoding="utf-8") == _MINUTES


def test_window_offers_a_separate_markdown_file(processed, monkeypatch, tmp_path):
    _, saved, minutes = processed
    target = tmp_path / "releve.md"
    window = SimpleNamespace(
        _selection=lambda: _IDENTIFIER,
        store=saved,
        status_line=Mock(),
        root=object(),
        config=SimpleNamespace(
            paths=SimpleNamespace(data=minutes.parents[1]),
            transcription=SimpleNamespace(language="fr"),
        ),
        says=lambda key, **_parts: key,
    )

    def choose(_title, *, initialfile, filetypes, parent):
        assert initialfile == f"{_IDENTIFIER}-releve.md"
        assert filetypes == (("Markdown", "*.md"),)
        assert parent is window.root
        return str(target)

    monkeypatch.setattr(asking, "where_to_save", choose)
    Window._save_local_recap(window)

    assert "On retient l'option B." in target.read_text(encoding="utf-8")
    assert minutes.read_text(encoding="utf-8") == _MINUTES
    window.status_line.configure.assert_called_once_with(text="reunions.releve_ecrit")
