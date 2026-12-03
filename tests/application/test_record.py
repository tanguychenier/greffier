"""The state machine of a recording, with no sound card."""

import os
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from greffier.application.record import RecorderState, Recording, _identifier
from greffier.domain.models import Phase


class FakeRecorder:
    def __init__(self, pid=4242):
        self.pid = pid
        self.started = []
        self.stopped = []
        self.assembles = []

    def start_recording(self, destination):
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"RIFF----WAVEfmt ")
        self.started.append(destination)
        return self.pid

    def stop_recording(self, process_id):
        self.stopped.append(process_id)

    def wire_up(self, chunks, destination):
        self.assembles.append(list(chunks))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(b"RIFF----WAVEfmt " * len(chunks))
        return destination

    def levels(self, _audio):
        return [-30.0]


@pytest.fixture
def audio_recorder():
    return FakeRecorder()


@pytest.fixture
def recorder(tmp_path, monkeypatch, audio_recorder):
    # The fake PID has to look alive: it is what decides whether a
    # recording is under way. The test process's too, since it is the one
    # carrying the processing when the chain publishes its progress.
    import os

    monkeypatch.setattr(
        "greffier.application.record._alive",
        lambda pid: pid in (4242, os.getpid()),
    )
    return Recording(
        audio_recorder=audio_recorder,
        audio_folder=tmp_path / "enregistrements",
        state_file=tmp_path / "etat.json",
    )


class TestTheMeetingIdentifier:
    def test_the_date_first_so_that_it_sorts(self):
        when = datetime(2026, 8, 24, 14, 30)  # noqa: DTZ001  # naive like _identifier's input
        assert _identifier("Point Copernic", when) == "2026-08-24_14h30_point-copernic"

    def test_accents_and_symbols_disappear(self):
        when = datetime(2026, 8, 24, 9, 5)  # noqa: DTZ001  # naive like _identifier's input
        assert _identifier("Réunion #4 (été)", when) == "2026-08-24_09h05_reunion-4-ete"

    def test_an_empty_name_stays_usable(self):
        """And two different names stay two meetings.

        This test used to expect the "_reunion" suffix, which was the defect itself:
        every subject with no ASCII letter returned that value, so two meetings held
        in the same minute carried the same identifier and one overwrote the other.
        The intention held, the assertion betrayed it.
        """
        minuit = datetime(2026, 1, 1, 0, 0)  # noqa: DTZ001  # naive like _identifier's input
        assert _identifier("???", minuit).startswith("2026-01-01_00h00_")
        assert _identifier("???", minuit) != _identifier("!!!", minuit)

    def test_two_non_latin_subjects_do_not_overwrite_each_other(self):
        minuit = datetime(2026, 1, 1, 0, 0)  # noqa: DTZ001  # naive like _identifier's input
        assert _identifier("点検会議", minuit) != _identifier("Совещание", minuit)


class TestTheRecordingCycle:
    def test_at_rest_nothing_is_under_way(self, recorder):
        assert recorder.read().phase is Phase.REST

    def test_start_then_stop(self, recorder):
        state = recorder.start_recording("point recette")
        assert state.phase is Phase.RECORDING
        assert recorder.read().phase is Phase.RECORDING
        stopped_one = recorder.stop_recording()
        assert stopped_one.phase is Phase.FINALISING
        assert recorder.audio_recorder.stopped == [4242]

    def test_the_end_is_published_before_the_encoder_is_waited_for(self, recorder):
        """The click is what ends a meeting, not the encoder catching up.

        Stopping cleanly can take fifteen seconds -- the encoder has to close
        its own file. Published afterwards, the state said « recording » for all
        that time, and the window with it: pressing the button looked like
        pressing nothing.
        """
        vu = []
        stop = recorder.audio_recorder.stop_recording

        def look_while_stopping(process_id):
            vu.append(recorder.read().phase)
            return stop(process_id)

        recorder.audio_recorder.stop_recording = look_while_stopping
        recorder.start_recording("point recette")
        recorder.stop_recording()
        assert vu == [Phase.FINALISING], "l'état doit déjà dire la fin pendant l'attente"

    def test_the_state_survives_another_process(self, recorder, tmp_path):
        """Two commands an hour apart: the state is on disk."""
        recorder.start_recording("copil")
        other = Recording(
            audio_recorder=FakeRecorder(),
            audio_folder=tmp_path / "enregistrements",
            state_file=tmp_path / "etat.json",
        )
        assert other.read().name == "copil"
        assert other.read().phase is Phase.RECORDING

    def test_two_recordings_at_once_are_refused(self, recorder):
        recorder.start_recording("premier")
        with pytest.raises(RuntimeError, match="déjà en cours"):
            recorder.start_recording("second")

    def test_stopping_with_nothing_recording_is_an_error(self, recorder):
        with pytest.raises(RuntimeError, match="Aucun enregistrement"):
            recorder.stop_recording()

    def test_an_empty_recording_is_flagged(self, recorder):
        recorder.start_recording("muet")
        state = recorder.read()
        # The captured audio lives in the chunks: that is where to look.
        for chunk in state.chunks:
            chunk.write_bytes(b"")
        with pytest.raises(RuntimeError, match="vide"):
            recorder.stop_recording()

    def test_the_first_piece_is_numbered(self, recorder):
        state = recorder.start_recording("point")
        assert len(state.chunks) == 1
        assert state.chunks[0].name.endswith("-01.wav")
        assert state.chunks[0] != state.audio


class TestHardwareThatChanges:
    """Plugging a headset in mid-meeting cuts the capture into pieces."""

    def test_resuming_opens_the_next_piece(self, recorder):
        recorder.start_recording("point")
        state = recorder.resume_("Jabra branché en cours de réunion")
        assert len(state.chunks) == 2
        assert state.chunks[1].name.endswith("-02.wav")

    def test_the_reason_is_kept_for_the_minutes(self, recorder):
        recorder.start_recording("point")
        recorder.resume_("Jabra branché en cours de réunion")
        assert recorder.read().events == ["Jabra branché en cours de réunion"]

    def test_the_old_capture_is_stopped_before_the_new_one(self, recorder, audio_recorder):
        recorder.start_recording("point")
        recorder.resume_("changement")
        # An ffmpeg left alive would hold the device and keep the next one
        # from opening it.
        assert len(audio_recorder.stopped) == 1
        assert len(audio_recorder.started) == 2

    def test_several_changes_pile_up(self, recorder):
        recorder.start_recording("point")
        for rank in range(3):
            recorder.resume_(f"changement {rank}")
        state = recorder.read()
        assert len(state.chunks) == 4
        assert state.chunks[-1].name.endswith("-04.wav")
        assert len(state.events) == 3

    def test_stopping_stitches_all_the_pieces(self, recorder, audio_recorder):
        recorder.start_recording("point")
        recorder.resume_("changement")
        state = recorder.stop_recording()
        assert len(audio_recorder.assembles) == 1
        assert len(audio_recorder.assembles[0]) == 2
        assert [m.name for m in audio_recorder.assembles[0]] == [
            f"{state.identifier}-01.wav", f"{state.identifier}-02.wav",
        ]
        # Once stitched, the state only knows one file: the final one.
        assert state.chunks == [state.audio]

    def test_the_pieces_are_deleted_once_stitched(self, recorder):
        recorder.start_recording("point")
        earlier = recorder.resume_("changement").chunks
        recorder.stop_recording()
        assert not any(m.exists() for m in earlier)

    def test_retry_after_interrupted_cleanup_keeps_the_complete_recording(
        self, recorder, monkeypatch,
    ):
        recorder.start_recording("point")
        recorder.pause()
        meeting = recorder.resume()
        first, second = meeting.chunks
        assert meeting.audio is not None
        complete = first.read_bytes() + second.read_bytes()
        unlink = Path.unlink

        def interrupted(path, *args, **kwargs):
            if path == second:
                raise InterruptedError("cleanup interrupted")
            return unlink(path, *args, **kwargs)

        with monkeypatch.context() as fault:
            fault.setattr(Path, "unlink", interrupted)
            with pytest.raises(RuntimeError, match="L'enregistrement est conservé"):
                recorder.stop_recording()

        assert not first.exists() and second.exists()
        assert meeting.audio.read_bytes() == complete
        restarted = Recording(recorder.audio_recorder, recorder.audio_folder, recorder.state_file)
        saved = restarted.read()
        assert saved.chunks == [meeting.audio]
        retried = restarted.stop_recording()
        assert retried.ended_at == saved.ended_at
        assert meeting.audio.read_bytes() == complete
        assert recorder.audio_recorder.assembles == [[first, second]]

    def test_checkpoint_error_leaves_the_original_chunks_available_for_retry(
        self, recorder, monkeypatch,
    ):
        recorder.start_recording("point")
        recorder.pause()
        meeting = recorder.resume()
        assert meeting.audio is not None
        original_chunks = list(meeting.chunks)
        write = recorder.write

        def full_disk(state):
            if state.chunks == [meeting.audio]:
                raise OSError("disk full")
            write(state)

        with monkeypatch.context() as fault:
            fault.setattr(recorder, "write", full_disk)
            with pytest.raises(RuntimeError, match="Impossible d'enregistrer son état"):
                recorder.stop_recording()

        assert recorder.read().chunks == original_chunks
        assert all(chunk.exists() for chunk in original_chunks)
        recorder.stop_recording()
        assert recorder.read().chunks == [meeting.audio]
        assert not any(chunk.exists() for chunk in original_chunks)

    def test_retry_reuses_a_single_chunk_already_renamed_by_the_encoder(
        self, recorder, monkeypatch,
    ):
        meeting = recorder.start_recording("point")
        assert meeting.audio is not None
        first, = meeting.chunks
        complete = first.read_bytes()
        write = recorder.write
        moves = []

        def move_one(chunks, destination):
            moves.append(list(chunks))
            return chunks[0].replace(destination)

        def full_disk(state):
            if state.chunks == [meeting.audio]:
                raise OSError("disk full")
            write(state)

        monkeypatch.setattr(recorder.audio_recorder, "wire_up", move_one)
        with monkeypatch.context() as fault:
            fault.setattr(recorder, "write", full_disk)
            with pytest.raises(RuntimeError, match="Impossible d'enregistrer son état"):
                recorder.stop_recording()

        assert not first.exists() and meeting.audio.read_bytes() == complete
        restarted = Recording(recorder.audio_recorder, recorder.audio_folder, recorder.state_file)
        assert restarted.stop_recording().chunks == [meeting.audio]
        assert meeting.audio.read_bytes() == complete
        assert moves == [[first]]

    def test_retry_does_not_adopt_an_existing_destination_unless_assembly_started(self, recorder):
        meeting = recorder.start_recording("point")
        assert meeting.audio is not None
        first, = meeting.chunks
        first.unlink()
        meeting.audio.write_bytes(b"an older audio file")

        for _ in range(2):
            with pytest.raises(RuntimeError, match="est vide"):
                recorder.stop_recording()
        assert meeting.audio.read_bytes() == b"an older audio file"
        assert not recorder.audio_recorder.assembles

    def test_reporting_opens_no_piece(self, recorder):
        recorder.start_recording("point")
        state = recorder.report("plus aucun micro disponible")
        assert len(state.chunks) == 1
        assert state.events == ["plus aucun micro disponible"]

    def test_resuming_outside_a_recording_is_an_error(self, recorder):
        with pytest.raises(RuntimeError, match="Aucun enregistrement"):
            recorder.resume_("changement")


class TestWhatMustNotBreak:
    def test_a_dead_process_does_not_pass_for_a_live_one(self, recorder, monkeypatch):
        """Restart during a meeting: the state lies, the processes do not."""
        recorder.start_recording("interrompue")
        monkeypatch.setattr("greffier.application.record._alive", lambda _pid: False)
        state = recorder.read()
        assert state.phase is Phase.FAILURE
        assert "conservé" in state.message

    def test_a_damaged_state_file_does_not_block(self, recorder):
        recorder.state_file.parent.mkdir(parents=True, exist_ok=True)
        recorder.state_file.write_text("{ pas du json", encoding="utf-8")
        assert recorder.read().phase is Phase.REST

    def test_the_chain_publishes_its_progress_in_the_same_file(self, recorder):
        """It is what the icon in the bar reads, computing nothing."""
        recorder.start_recording("copil")
        recorder.publish("transcription", "Transcription…")
        state = recorder.read()
        assert state.phase is Phase.TRANSCRIPTION
        assert state.message == "Transcription…"
        assert state.name == "copil", "publier ne doit pas perdre le reste de l'état"

    def test_the_clock_starts_at_the_beginning(self):
        state = RecorderState(start=datetime.now(UTC) - timedelta(minutes=5))
        assert 290 < state.seconds < 310


class TestInterruptingTheWork:
    def test_the_processing_is_interrupted_not_the_audio(self, recorder, monkeypatch):
        tues = []
        monkeypatch.setattr("greffier.application.record._kill_tree", tues.append)
        recorder.start_recording("copil")
        recorder.publish("transcription", "Transcription…")
        state = recorder.abandon()
        assert state.phase is Phase.INTERRUPTED
        assert "conservé" in state.message
        assert tues, "le processus de traitement doit être arrêté"

    def test_interrupting_with_no_processing_is_an_error(self, recorder):
        with pytest.raises(RuntimeError, match="Aucun traitement"):
            recorder.abandon()

    def test_publishing_records_the_current_process(self, recorder):
        """It is the one carrying the transcription and then the write-up."""
        import os

        recorder.start_recording("copil")
        recorder.publish("redaction", "Rédaction…")
        assert recorder.read().pid == os.getpid()


class TestPausing:
    """An interruption in a meeting must not force the session to be closed.

    With no pause it took stopping, which starts the processing, then starting
    again: two recordings and two sets of minutes for one meeting.
    """

    def test_pausing_stops_the_capture_without_closing_it(self, recorder, audio_recorder):
        recorder.start_recording("point")
        state = recorder.pause()
        assert state.phase is Phase.PAUSE
        assert state.pid is None
        assert len(audio_recorder.stopped) == 1
        # The chunk already captured stays, nothing is stitched for now.
        assert len(state.chunks) == 1

    def test_resuming_opens_one_more_piece(self, recorder):
        recorder.start_recording("point")
        recorder.pause()
        state = recorder.resume()
        assert state.phase is Phase.RECORDING
        assert len(state.chunks) == 2
        assert state.chunks[1].name.endswith("-02.wav")

    def test_the_paused_time_does_not_count_in_the_length(self, recorder):
        from datetime import UTC, datetime, timedelta

        recorder.start_recording("point")
        state = recorder.pause()
        # Five minutes later, off again.
        state.suspended_at = datetime.now(UTC) - timedelta(minutes=5)
        recorder.write(state)
        resumed = recorder.resume()
        assert resumed.total_pause >= 300
        # The stopwatch shows the time recorded, not the time elapsed.
        assert resumed.seconds < 60

    def test_stopping_from_a_pause_stitches_everything(self, recorder, audio_recorder):
        recorder.start_recording("point")
        recorder.pause()
        recorder.resume()
        recorder.pause()
        state = recorder.stop_recording()
        assert len(audio_recorder.assembles[0]) == 2
        assert state.chunks == [state.audio]

    def test_pausing_outside_a_recording_is_an_error(self, recorder):
        with pytest.raises(RuntimeError, match="Aucun enregistrement"):
            recorder.pause()

    def test_resuming_without_a_pause_is_an_error(self, recorder):
        recorder.start_recording("point")
        with pytest.raises(RuntimeError, match="pas en pause"):
            recorder.resume()

    def test_the_pause_survives_rereading_the_state(self, recorder):
        recorder.start_recording("point")
        recorder.pause()
        # The interface reads the file again: the pause has to be in it.
        assert recorder.read().phase is Phase.PAUSE
        assert recorder.read().suspended_at is not None


class TestOneLogPerMeeting:
    """There is one state file, and that is what made --quand-meme dangerous: a run
    started while a meeting was recording published "terminé" in it, the window
    concluded the meeting was over, and the capture stopped. A whole meeting was
    lost that way on 2026-09-09.
    """

    def recorder(self, tmp_path, identifier: str = ""):
        from greffier.application.record import RecorderState, Recording
        from greffier.domain.models import Phase

        class SilentRecorder:
            def start_recording(self, _destination):
                return 1

            def stop_recording(self, process_id):
                pass

            def prepare_transcript(self, audio, _destination):
                return audio

            def wire_up(self, _chunks, destination):
                return destination

            def levels(self, _audio):
                return []

        recorder = Recording(
            SilentRecorder(), tmp_path / "audio", tmp_path / "etat.json"
        )
        if identifier:
            # A living process, or reading declares the recording interrupted,
            # a legitimate rule that would make this test wrong.
            recorder.write(RecorderState(
                phase=Phase.RECORDING, identifier=identifier,
                name=identifier, pid=os.getpid(),
                message="Enregistrement en cours.",
            ))
        return recorder

    def test_another_meeting_publishes_nothing(self, tmp_path):
        recorder = self.recorder(tmp_path, "2026-09-09_11h00_en-cours")
        recorder.pour("2026-09-09_10h05_autre").publish("termine", "fini")
        reread_one = recorder.read()
        assert reread_one.identifier == "2026-09-09_11h00_en-cours"
        assert reread_one.phase.value == "enregistrement", (
            "la capture ne doit pas être déclarée finie"
        )
        assert reread_one.message == "Enregistrement en cours.", "rien n'a été publié"

    def test_the_meeting_concerned_publishes(self, tmp_path):
        recorder = self.recorder(tmp_path, "2026-09-09_10h05_reunion")
        recorder.pour("2026-09-09_10h05_reunion").publish("transcription", "en cours")
        assert recorder.read().message == "en cours"

    def test_a_state_at_rest_accepts_any_publication(self, tmp_path):
        """Le cas ordinaire d'un traitement lancé après coup."""
        recorder = self.recorder(tmp_path)
        recorder.pour("2026-09-02_17h37_reunion").publish("transcription", "en cours")
        assert recorder.read().message == "en cours"

    def test_an_unreadable_state_does_not_make_it_fail(self, tmp_path):
        recorder = self.recorder(tmp_path)
        (tmp_path / "etat.json").write_text("pas du JSON", encoding="utf-8")
        recorder.pour("x").publish("transcription", "en cours")


class TestAStateFrozenByADeadProcess:
    """The state file survives anything; the process does not.

    The check only covered recording. An interrupted write-up therefore left the
    state frozen on "Rédaction…" with a dead process, and the window still showed
    it the next morning, measured on 2026-09-09, announcing a meeting under way
    that no longer existed.
    """

    def _state_of(self, tmp_path, phase, pid):
        recorder = Recording(
            audio_recorder=FakeRecorder(),
            audio_folder=tmp_path / "audio",
            state_file=tmp_path / "etat.json",
        )
        depart = recorder.read()
        depart.phase = Phase(phase)
        depart.message = "en cours…"
        depart.pid = pid
        recorder.write(depart)
        return recorder.read()

    def test_a_write_up_whose_process_died_no_longer_holds(self, tmp_path):
        state = self._state_of(tmp_path, "redaction", 999_999)
        assert state.phase is Phase.FAILURE
        assert "Rédiger" in state.message

    def test_a_dead_recording_says_it_differently(self, tmp_path):
        """The two are repaired differently: better not to confuse them."""
        state = self._state_of(tmp_path, "enregistrement", 999_999)
        assert state.phase is Phase.FAILURE
        assert "audio est conservé" in state.message

    def test_a_living_process_is_left_alone(self, tmp_path):
        state = self._state_of(tmp_path, "redaction", os.getpid())
        assert state.phase is Phase.WRITING

    def test_a_finished_phase_is_untouched(self, tmp_path):
        """« Terminé » waits for no process: there is nothing to check."""
        state = self._state_of(tmp_path, "termine", 999_999)
        assert state.phase is Phase.DONE
