"""What the window computes before showing anything, covered with no screen.

What touches Tk is not tested here: Tk does not start on a continuous
integration runner. What can be tested is what the window computes before
showing, and that is precisely where the misreadings happen.
"""

from __future__ import annotations

import platform
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

from greffier.interface.readable import button_grid as _grille
from greffier.interface.readable import clock as _clock
from greffier.interface.readable import dot_marker as _mark
from greffier.interface.readable import live_state_line as _live_state_line
from greffier.interface.readable import readable_subject as _readable_subject


@pytest.mark.parametrize(("system", "asset", "instruction"), [
    ("Windows", "Greffier-windows.zip", "Greffier.exe"),
    ("Linux", "Greffier-x86_64.AppImage", "remplacez l'ancien AppImage"),
    ("Linux", "Greffier-linux.tar.gz", "python3 tools/install.py"),
])
def test_staged_updates_are_described_as_manual(monkeypatch, system, asset, instruction):
    pytest.importorskip("tkinter")
    from greffier.adapters.updates import Verdict
    from greffier.interface import asking
    from greffier.interface.window import Window

    prompts = []
    messages = []
    closed = []

    def confirm(_title, message):
        prompts.append(message)
        return True

    monkeypatch.setattr(platform, "system", lambda: system)
    monkeypatch.setattr(asking, "ask_yes_no", confirm)
    fake = SimpleNamespace(
        NOTHING_IS_LOST="",
        _paint_the_turn=lambda _who, message: messages.append(message),
        _close_for_the_update=lambda: closed.append(True),
        _run_job=lambda job: job.done((True, "/test/update"), None),
    )
    verdict = Verdict(installed="0.3.0", available="0.4.0", artefact_name=asset)
    Window._install_from_the_binary(fake, verdict)
    assert "manuellement" in prompts[0]
    assert "se relancer" not in prompts[0]
    assert instruction in messages[0] and "/test/update" in messages[0]
    assert not closed


class TestTheClock:
    def test_under_an_hour_it_shows_minutes_and_seconds(self) -> None:
        assert _clock(0) == "0:00"
        assert _clock(65) == "1:05"
        assert _clock(3599) == "59:59"

    def test_past_an_hour_the_hours_are_added(self) -> None:
        assert _clock(3600) == "1:00:00"
        assert _clock(3725) == "1:02:05"

    def test_a_negative_length_produces_nothing_monstrous(self) -> None:
        # The length is computed by taking the paused time out: an inconsistent
        # state must not show "-1:-1" in large type in the middle of the window.
        assert _clock(-5).startswith("0:") or _clock(-5) == "0:00"


class TestASubjectAPersonCanRead:
    def test_the_title_of_the_minutes_replaces_the_timestamp(self, tmp_path: Path) -> None:
        # « 2026-08-25_14h33_reunion » says nothing of what happened.
        minutes = tmp_path / "cr.md"
        minutes.write_text("# Compte rendu : bug photos et signature Fast\n")
        assert _readable_subject("2026-08-25_14h33_reunion", minutes) == (
            "bug photos et signature Fast"
        )

    def test_with_no_minutes_the_identifier_stays(self, tmp_path: Path) -> None:
        assert _readable_subject("2026-08-25_14h33_x", tmp_path / "absent.md") == (
            "2026-08-25_14h33_x"
        )

    def test_a_title_with_no_colon_is_kept_whole(self, tmp_path: Path) -> None:
        minutes = tmp_path / "cr.md"
        minutes.write_text("# Point hebdomadaire\n")
        assert _readable_subject("id", minutes) == "Point hebdomadaire"

    def test_minutes_with_no_title_leave_the_identifier(self, tmp_path: Path) -> None:
        minutes = tmp_path / "cr.md"
        minutes.write_text("Du texte, mais pas de titre.\n")
        assert _readable_subject("mon-id", minutes) == "mon-id"

    def test_a_title_of_nothing_but_a_colon_does_not_empty_the_column(
        self, tmp_path: Path
    ) -> None:
        minutes = tmp_path / "cr.md"
        minutes.write_text("# Compte rendu :\n")
        assert _readable_subject("mon-id", minutes) == "Compte rendu :"


class TestWhatTheLiveTabSays:
    """What the thread tab says when it has nothing to show.

    An empty tab reads as "nobody is speaking" when it often means "nothing is
    listening": a missing model, a process never started. The difference is
    between waiting and losing your meeting.
    """

    def test_outside_a_meeting_it_explains_what_the_tab_is_for(self) -> None:
        said = _live_state_line(in_a_meeting=False, announcement="", sentences=0)
        assert "Aucune réunion en cours" in said

    def test_a_missing_model_is_named_rather_than_shown_as_a_blank(self) -> None:
        said = _live_state_line(
            in_a_meeting=True, announcement="Aucun modèle de transcription : le fil restera vide.",
            sentences=0,
        )
        assert "Aucun modèle" in said

    def test_before_the_first_slice_it_says_it_is_waiting(self) -> None:
        assert "attente" in _live_state_line(in_a_meeting=True, announcement="", sentences=0)

    def test_as_soon_as_there_is_text_it_says_how_to_correct(self) -> None:
        said = _live_state_line(in_a_meeting=True, announcement="", sentences=14)
        assert "14 phrase(s)" in said
        assert "corriger" in said


class TestTheBadgeOnATab:
    """The count put on a tab nobody is looking at.

    Asked for in use, on the model of a shop's basket: one has to know there is
    something to see without being on the tab, and without a window popping up in
    the middle of a meeting.
    """

    def test_nothing_to_report_draws_nothing(self) -> None:
        assert _mark(0) == ""
        assert _mark(-1) == ""

    def test_the_count_shows_as_it_is(self) -> None:
        assert _mark(1) == "1"
        assert _mark(9) == "9"

    def test_past_nine_the_exact_number_helps_nobody(self) -> None:
        """Two digits would spill out of the disc, and « many » is enough."""
        assert _mark(10) == "9+"
        assert _mark(42) == "9+"


class TestTheRowOfButtons:
    """The seventh button of the Meetings tab fell outside the window.

    Invisible and unreachable, the very defect the appearance module warns about
    at the top of its file, concerning a button pushed out of the frame. Then,
    once it wrapped, the spread was wrong: five buttons against two, and edges
    that did not line up.
    """

    #: The widths asked for in the Meetings tab, in order.
    #: « Envoyer par courriel » vaut 180 : le libellé complet, parce que
    #: « Envoyer » alone does not say what is sent.
    MEETINGS: ClassVar[list[int]] = [100, 100, 96, 180, 116, 110, 110, 116]

    def test_everything_fits_on_one_row_when_there_is_room(self) -> None:
        by_rank, _ = _grille(self.MEETINGS, 2000)
        assert by_rank == len(self.MEETINGS)

    def test_missing_room_wraps_to_the_next_line(self) -> None:
        by_rank, _ = _grille(self.MEETINGS, 500)
        assert by_rank < 7

    def test_the_rows_are_balanced(self) -> None:
        """Eight buttons over two rows give 4 and 4, never 6 and 2.

        A full first row against an almost empty second one is the most visible defect
        of a bar that wraps.
        """
        by_rank, _ = _grille(self.MEETINGS, 775)
        assert by_rank == 4
        assert len(self.MEETINGS) - by_rank == 4

    def test_every_column_has_the_same_width(self) -> None:
        """Edges that do not line up read as sloppy."""
        _, the_column = _grille(self.MEETINGS, 775)
        assert the_column >= max(self.MEETINGS), "au moins la largeur du plus large"

    def test_the_stretching_is_capped(self) -> None:
        """Filling without a limit gave 290 px buttons for an "Ouvrir" that needs 96,
        stretched over nothing. A button out of proportion is as badly laid out as one
        that overflows.
        """
        from greffier.interface.readable import MAXIMUM_STRETCH

        _, the_column = _grille(self.MEETINGS, 2000)
        assert the_column <= max(self.MEETINGS) * MAXIMUM_STRETCH

    def test_the_longest_label_fits_the_minimum_width(self) -> None:
        """This is what keeps "Envoyer par courriel" whole: four columns of 187 px fit
        inside the 775 px available.
        """
        by_rank, the_column = _grille(self.MEETINGS, 775)
        assert by_rank == 4
        assert the_column >= max(self.MEETINGS)

    def test_nothing_ever_sticks_out_of_the_width(self) -> None:
        for offered in range(200, 1500, 17):
            by_rank, the_column = _grille(self.MEETINGS, offered)
            total_width = by_rank * the_column + (by_rank - 1) * 9
            assert by_rank >= 1
            if by_rank > 1:
                assert total_width <= offered, offered

    def test_squeezed_down_one_column_is_left(self) -> None:
        """Zéro colonne ferait disparaître la barre entière."""
        by_rank, the_column = _grille(self.MEETINGS, 10)
        assert by_rank == 1
        assert the_column == max(self.MEETINGS), "le bouton garde sa largeur minimale"

    def test_with_no_button_the_computation_does_not_raise(self) -> None:
        assert _grille([], 800) == (1, 0)


class TestAFailurePublishedToTheState:
    """A failure in the chain must be written into the state, not only on screen.

    The defect, seen on 2026-09-10 on a meeting of one hour forty-two: the chain
    failed at the sending, the failure was reported only through a modal dialogue,
    and the state stayed frozen on "envoi". Screen locked, nobody to click.
    Everything that reads that state: the watch, the command line, rebuilding the
    application, believed a meeting was still being processed, two hours after it
    had ended.
    """

    def _config_in(self, tmp_path: Path):
        from greffier.adapters.configuration import Config

        return Config(paths={"donnees": tmp_path, "modeles": tmp_path / "modeles"})

    def _a_state_under_way(self, tmp_path: Path, identifier: str) -> Path:
        import json

        state = tmp_path / "etat.json"
        state.write_text(json.dumps({
            "phase": "envoi", "message": "Envoi du compte rendu…",
            "nom": "reunion", "identifiant": identifier,
            "audio": str(tmp_path / f"{identifier}.wav"),
        }), encoding="utf-8")
        return state

    def _publish(
        self, tmp_path: Path, identifier: str, trouble: Exception,
        in_the_state: str | None = None,
    ) -> dict:
        import json

        from greffier.interface.window import Window

        state = self._a_state_under_way(tmp_path, in_the_state or identifier)
        # Without Tk: the method only reads `self.config`, and that is precisely
        # what makes it testable without a screen.
        without_a_screen = type("WithoutScreen", (), {"config": self._config_in(tmp_path)})()
        Window._publish_the_failure(without_a_screen, identifier, trouble)
        return json.loads(state.read_text(encoding="utf-8"))

    def test_the_phase_stops_lying(self, tmp_path: Path) -> None:
        state = self._publish(tmp_path, "2026-09-10_10h10_reunion", RuntimeError("boum"))
        assert state["phase"] == "echec", state

    def test_the_reason_is_kept(self, tmp_path: Path) -> None:
        """So that it can be read afterwards, once the modal window has gone."""
        state = self._publish(
            tmp_path, "2026-09-10_10h10_reunion", RuntimeError("Outlook refuse")
        )
        assert "Outlook refuse" in state["message"]

    def test_the_state_of_another_meeting_is_untouched(self, tmp_path: Path) -> None:
        """The rule of the log: it writes only when the state carries this meeting."""
        state = self._publish(
            tmp_path, "2026-09-10_11h00_autre", RuntimeError("boum"),
            in_the_state="2026-09-10_10h10_reunion",
        )
        assert state["phase"] == "envoi"

    def test_an_unreadable_state_reports_nothing(self, tmp_path: Path) -> None:
        """An error is already being handled: a second one here would lose the message of
        the first.
        """
        from greffier.interface.window import Window

        (tmp_path / "etat.json").write_text("{ ceci n'est pas du json", encoding="utf-8")
        without_a_screen = type("WithoutScreen", (), {"config": self._config_in(tmp_path)})()
        Window._publish_the_failure(without_a_screen, "peu-importe", RuntimeError("boum"))


class TestPreparingAMeetingFromTheWindow:
    """Talking to her before a meeting, and the window keeping it.

    The conversation refused, outside a meeting, to talk about anything: it
    wanted a meeting that already existed. What was gathered in front of it was
    lost, and the meeting then started from nothing.
    """

    def _window(self, tmp_path, preparation=None, language="fr"):
        """The window without a screen: these methods only read `self`.

        The language is said rather than inherited: the sentences these methods
        produce are translated, and a test that read the machine's language
        would pass here and fail on a runner set to English -- which is exactly
        what it did.
        """
        from greffier.adapters.configuration import Config

        config = Config()
        config.interface.language = language
        config.paths.data = tmp_path
        from greffier.interface.window import Window

        without_screen = type("WithoutScreen", (), {
            "config": config,
            "_preparation": preparation,
            "said_ones": [],
            "requests": [],
            # The same wording the window uses: these methods say things, and a
            # test that stubbed the sentences would check nothing about them.
            "says": Window.says,
        })()
        return without_screen

    def test_a_spoken_question_goes_to_the_preparation_when_there_is_one(
            self, tmp_path):
        from greffier.domain.preparation import Preparation
        from greffier.interface.window import Window

        window = self._window(tmp_path, Preparation(identifier="p", subject="recette"))
        window._answer_while_preparing = window.requests.append
        Window._ask_this(window, "rappelle-moi la dernière")
        assert window.requests == ["rappelle-moi la dernière"]

    def test_without_a_preparation_it_goes_where_it_always_went(self, tmp_path):
        """Preparing must not change what the tab already did."""
        from greffier.interface.window import Window

        window = self._window(tmp_path)
        pose = []

        class Champ:
            def delete(self, *a):
                pass

            def insert(self, _i, text):
                pose.append(text)

        window.question = Champ()
        window._ask = lambda: pose.append("posée")
        Window._ask_this(window, "et le compte rendu ?")
        assert pose == ["et le compte rendu ?", "posée"]

    def test_a_button_merely_tapped_says_so_rather_than_transcribing_nothing(
            self, tmp_path):
        from greffier.interface.window import Window

        window = self._window(tmp_path, language="fr")
        window._dictation = type("Rien", (), {"stop": lambda _self: None})()
        window.speak_button = type("Bouton", (), {"set_caption": lambda _self, _t: None})()
        window._say_while_preparing = lambda _kind, text: window.said_ones.append(text)
        Window._stop_dictating(window)
        assert any("Maintenez le bouton" in said for said in window.said_ones)

    def test_it_says_it_in_the_language_of_the_machine(self, tmp_path):
        """The same refusal, in English, on a machine that reads English."""
        from greffier.interface.window import Window

        window = self._window(tmp_path, language="en")
        window._dictation = type("Rien", (), {"stop": lambda _self: None})()
        window.speak_button = type("Bouton", (), {"set_caption": lambda _self, _t: None})()
        window._say_while_preparing = lambda _kind, text: window.said_ones.append(text)
        Window._stop_dictating(window)
        assert any("Hold the button" in said for said in window.said_ones)

    def test_releasing_without_having_pressed_costs_nothing(self, tmp_path):
        from greffier.interface.window import Window

        window = self._window(tmp_path)
        window._dictation = None
        window.speak_button = type("Bouton", (), {"set_caption": lambda _self, _t: None})()
        Window._stop_dictating(window)
