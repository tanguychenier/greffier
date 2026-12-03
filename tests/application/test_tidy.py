"""Forgetting a meeting: saying what goes, then deleting it."""

from pathlib import Path

import pytest

from greffier.application.tidy import (
    DerivedCopies,
    Places,
    forget,
    pieces_de,
    plan_erasure,
    readable,
)


def locations(root: Path) -> Places:
    where_in = Places(
        meetings=root / "reunions",
        recordings=root / "enregistrements",
        transcripts=root / "transcriptions",
        minutes_folder=root / "comptes-rendus",
        live=root / "direct",
        propositions=root / "propositions",
    )
    for folder in (where_in.meetings, where_in.recordings, where_in.transcripts,
                    where_in.minutes_folder, where_in.live, where_in.propositions):
        folder.mkdir(parents=True, exist_ok=True)
    return where_in


def lay_out_a_meeting(where_in: Places, identifier: str = "2026-09-09_10h05_reunion") -> None:
    (where_in.recordings / f"{identifier}.wav").write_bytes(b"x" * 5000)
    (where_in.meetings / f"{identifier}.json").write_text("{}", encoding="utf-8")
    (where_in.transcripts / f"{identifier}.txt").write_text("bonjour", encoding="utf-8")
    (where_in.minutes_folder / f"{identifier}.md").write_text("# cr", encoding="utf-8")
    (where_in.live / f"{identifier}.jsonl").write_text("{}", encoding="utf-8")
    (where_in.propositions / f"{identifier}.jsonl").write_text("{}", encoding="utf-8")


class TestWhatWillGo:
    """A confirmation that does not say what it deletes is worth nothing.

    Deleting the master file alone left 158 MB of orphaned audio and a set of
    minutes nothing referred to any more.
    """

    def test_every_piece_is_found(self, tmp_path):
        where_in = locations(tmp_path)
        lay_out_a_meeting(where_in)
        what = {p.what for p in pieces_de(where_in, "2026-09-09_10h05_reunion")}
        assert what == {
            "enregistrement audio", "réunion transcrite", "transcription lisible",
            "compte rendu", "fil du direct", "propositions de noms",
        }

    def test_the_audio_comes_first_because_it_weighs(self, tmp_path):
        where_in = locations(tmp_path)
        lay_out_a_meeting(where_in)
        assert pieces_de(where_in, "2026-09-09_10h05_reunion")[0].what == "enregistrement audio"

    def test_an_unknown_meeting_returns_nothing(self, tmp_path):
        assert pieces_de(locations(tmp_path), "jamais-vue") == []

    def test_a_compressed_audio_is_recognised(self, tmp_path):
        """`greffier archiver` replaces the WAV with an Opus: it counts too."""
        where_in = locations(tmp_path)
        (where_in.recordings / "2026-09-09_x.opus").write_bytes(b"x" * 10)
        assert [p.what for p in pieces_de(where_in, "2026-09-09_x")] == ["enregistrement audio"]


class TestForgettingAMeeting:
    def test_everything_is_deleted(self, tmp_path):
        where_in = locations(tmp_path)
        lay_out_a_meeting(where_in)
        planned = sum(piece.bytes_read for piece in pieces_de(where_in, "2026-09-09_10h05_reunion"))
        erased = forget(where_in, "2026-09-09_10h05_reunion")
        assert erased.files == 6
        assert erased.freed_bytes == planned
        assert not erased.failures
        assert pieces_de(where_in, "2026-09-09_10h05_reunion") == []

    def test_the_other_meetings_are_untouched(self, tmp_path):
        where_in = locations(tmp_path)
        lay_out_a_meeting(where_in, "2026-09-09_10h05_reunion")
        lay_out_a_meeting(where_in, "2026-09-02_17h37_reunion")
        forget(where_in, "2026-09-09_10h05_reunion")
        assert len(pieces_de(where_in, "2026-09-02_17h37_reunion")) == 6

    def test_forgetting_twice_raises_nothing(self, tmp_path):
        where_in = locations(tmp_path)
        lay_out_a_meeting(where_in)
        forget(where_in, "2026-09-09_10h05_reunion")
        erased = forget(where_in, "2026-09-09_10h05_reunion")
        assert not erased.files and not erased.freed_bytes and not erased.failures

    def test_preview_includes_derived_copies_and_never_touches_them(self, tmp_path):
        copies = {"reunion": ("mémoire des réunions",)}
        derived = DerivedCopies(copies.__getitem__, copies.pop)
        plan = plan_erasure(locations(tmp_path), "reunion", derived)
        assert not plan.empty
        assert not plan.files
        assert "mémoire des réunions" in plan.description()
        assert "sauvegardes" in plan.description()
        assert "reunion" in copies

    def test_a_failed_derived_erasure_keeps_the_meeting_available_to_retry(self, tmp_path):
        where_in = locations(tmp_path)
        lay_out_a_meeting(where_in, "réunion")

        def refused(_identifier):
            raise OSError("index inutilisable")

        result = forget(where_in, "réunion", DerivedCopies(lambda _: (), refused))
        assert result.failures == ["index inutilisable"]
        assert result.files == 0
        assert len(pieces_de(where_in, "réunion")) == 6

    def test_a_failed_file_erasure_preserves_the_master_for_a_retry(self, tmp_path):
        where_in = locations(tmp_path)
        lay_out_a_meeting(where_in, "réunion")
        path = where_in.transcripts / "réunion.srt"
        path.mkdir()  # A non-file with an otherwise managed name cannot be unlinked.
        result = forget(where_in, "réunion")
        assert result.files == 5
        assert len(result.failures) == 1
        assert "réunion.srt" in result.failures[0]
        assert (where_in.meetings / "réunion.json").exists()

    @pytest.mark.parametrize("name", ["", ".", "..", "un/deux", "un\\deux", "C:réunion"])
    def test_only_a_meeting_identifier_may_be_used_for_erasure(self, tmp_path, name):
        with pytest.raises(ValueError, match="Identifiant"):
            forget(locations(tmp_path), name)

    def test_a_case_alias_is_refused_before_any_file_is_removed(self, tmp_path, monkeypatch):
        where_in = locations(tmp_path)
        lay_out_a_meeting(where_in, "Recette")
        alias = where_in.meetings / "RECETTE.json"
        actual_exists = Path.exists
        monkeypatch.setattr(Path, "exists", lambda path: path == alias or actual_exists(path))
        with pytest.raises(ValueError, match="identifiant exact"):
            forget(where_in, "RECETTE")
        assert (where_in.meetings / "Recette.json").is_file()

    def test_owned_video_and_exports_are_erased_with_the_meeting(self, tmp_path):
        where_in = locations(tmp_path)
        paths = [
            where_in.recordings / "réunion.WebM",
            where_in.transcripts / "réunion.srt",
            where_in.transcripts / "réunion.vtt",
            where_in.transcripts / "réunion.csv",
        ]
        for path in paths:
            path.write_bytes(b"synthetic")
        result = forget(where_in, "réunion")
        assert result.files == len(paths)
        assert not any(path.exists() for path in paths)


class TestAWeightAPersonCanRead:
    def test_the_orders_of_magnitude(self):
        assert readable(512) == "512 o"
        assert readable(2048) == "2 Ko"
        assert readable(158137446) == "151 Mo"
        assert readable(3 * 1024**3) == "3.0 Go"


class TestTidyingByTheRetentionRule:
    """Look first: deleting a recording cannot be taken back."""

    def the_usual_rule(self):
        from greffier.domain.retention import Rule

        return Rule(compress_after=7, erase_after=0)

    def test_looking_touches_nothing(self, tmp_path):
        from greffier.application.tidy import tidy

        where_in = locations(tmp_path)
        lay_out_a_meeting(where_in, "2026-08-01_09h00_vieille")
        audio = where_in.recordings / "2026-08-01_09h00_vieille.wav"
        done_ones = tidy(where_in, self.the_usual_rule(),
                       [("2026-08-01_09h00_vieille", 40.0, True)],
                       compress=lambda path: path)
        assert [f.the_gesture for f in done_ones] == ["compresser"]
        assert audio.exists(), "rien ne doit bouger sans --faire"

    def test_applying_it_compresses(self, tmp_path):
        from greffier.application.tidy import tidy

        where_in = locations(tmp_path)
        lay_out_a_meeting(where_in, "2026-08-01_09h00_vieille")
        compresses = []

        def compress(path):
            compresses.append(path)
            product = path.with_suffix(".opus")
            product.write_bytes(b"x" * 100)
            path.unlink()
            return product

        done_ones = tidy(where_in, self.the_usual_rule(),
                       [("2026-08-01_09h00_vieille", 40.0, True)],
                       compress=compress, for_real=True)
        assert compresses, "la compression doit être appelée"
        assert done_ones[0].gained > 0

    def test_a_recent_meeting_is_left_alone(self, tmp_path):
        from greffier.application.tidy import tidy

        where_in = locations(tmp_path)
        lay_out_a_meeting(where_in, "2026-09-09_10h05_reunion")
        assert tidy(where_in, self.the_usual_rule(),
                      [("2026-09-09_10h05_reunion", 1.0, True)],
                      compress=lambda c: c) == []

    def test_a_meeting_not_yet_transcribed_is_untouchable(self, tmp_path):
        """Its audio is all that exists of it."""
        from greffier.application.tidy import tidy

        where_in = locations(tmp_path)
        lay_out_a_meeting(where_in, "2026-08-01_09h00_jamais-traitee")
        assert tidy(where_in, self.the_usual_rule(),
                      [("2026-08-01_09h00_jamais-traitee", 365.0, False)],
                      compress=lambda c: c) == []

    def test_a_compression_that_fails_is_reported(self, tmp_path):
        """A missing ffmpeg must not stop the others being tidied."""
        from greffier.application.tidy import tidy

        where_in = locations(tmp_path)
        lay_out_a_meeting(where_in, "2026-08-01_09h00_vieille")

        def fall(_path):
            raise OSError("ffmpeg introuvable")

        done_ones = tidy(where_in, self.the_usual_rule(),
                       [("2026-08-01_09h00_vieille", 40.0, True)],
                       compress=fall, for_real=True)
        assert done_ones[0].trouble
        assert (where_in.recordings / "2026-08-01_09h00_vieille.wav").exists()

    def test_deleting_frees_all_the_audio(self, tmp_path):
        from greffier.application.tidy import tidy
        from greffier.domain.retention import Rule

        where_in = locations(tmp_path)
        lay_out_a_meeting(where_in, "2026-01-01_09h00_ancienne")
        audio = where_in.recordings / "2026-01-01_09h00_ancienne.wav"
        done_ones = tidy(where_in, Rule(compress_after=7, erase_after=90),
                       [("2026-01-01_09h00_ancienne", 200.0, True)],
                       compress=lambda c: c, for_real=True)
        assert done_ones[0].the_gesture == "effacer"
        assert not audio.exists()
        assert (where_in.transcripts / "2026-01-01_09h00_ancienne.txt").exists(), (
            "la transcription porte le travail : elle reste"
        )


class TestEverythingThatBelongsToTheMeeting:
    """Deleting a meeting has to take everything, or data is left behind.

    The questions asked, the conversation held and the documents handed in lived
    outside the enumeration: "forget" left behind the most talkative things the
    meeting had produced.
    """

    def place(self, tmp_path, identifier="reunion-1"):
        from greffier.application.tidy import Places

        for name in ("enregistrements", "reunions", "transcriptions",
                    "comptes-rendus", "direct", "propositions", "questions",
                    "conversations", "pieces"):
            (tmp_path / name).mkdir()
        (tmp_path / "questions" / f"{identifier}.jsonl").write_text("{}\n")
        (tmp_path / "conversations" / f"{identifier}.jsonl").write_text("{}\n")
        (tmp_path / "pieces" / identifier).mkdir()
        (tmp_path / "pieces" / identifier / "ordre-du-jour.txt").write_text("x")
        return Places(
            meetings=tmp_path / "reunions",
            recordings=tmp_path / "enregistrements",
            transcripts=tmp_path / "transcriptions",
            minutes_folder=tmp_path / "comptes-rendus",
            live=tmp_path / "direct",
            propositions=tmp_path / "propositions",
            questions=tmp_path / "questions",
            conversations=tmp_path / "conversations",
            pieces=tmp_path / "pieces",
        )

    def test_the_questions_and_the_conversation_are_counted(self, tmp_path):
        from greffier.application.tidy import pieces_de

        what = {p.what for p in pieces_de(self.place(tmp_path), "reunion-1")}
        assert "questions posées" in what
        assert "conversation avec l'assistant" in what

    def test_the_documents_handed_in_are_counted(self, tmp_path):
        from greffier.application.tidy import pieces_de

        found = pieces_de(self.place(tmp_path), "reunion-1")
        assert any("document fourni" in p.what for p in found)

    def test_forgetting_removes_the_documents_folder_too(self, tmp_path):
        """Un dossier vide laisse croire qu'il reste quelque chose."""
        from greffier.application.tidy import forget

        where_in = self.place(tmp_path)
        forget(where_in, "reunion-1")
        assert not (tmp_path / "pieces" / "reunion-1").exists()
        assert not (tmp_path / "questions" / "reunion-1.jsonl").exists()

    def test_the_optional_places_stay_optional(self, tmp_path):
        """The existing calls build six fields, not nine."""
        from greffier.application.tidy import Places, pieces_de

        where_in = Places(
            meetings=tmp_path, recordings=tmp_path, transcripts=tmp_path,
            minutes_folder=tmp_path, live=tmp_path, propositions=tmp_path,
        )
        assert pieces_de(where_in, "reunion-1") == []
