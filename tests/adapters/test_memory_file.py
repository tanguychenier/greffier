"""The file that carries what earlier meetings left."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Event

from greffier.adapters import memory_file
from greffier.domain.memory import Trace


def _trace(number: int) -> Trace:
    return Trace(
        identifier=f"2026-09-{number:02d}_reunion",
        title=f"réunion {number}",
        held_on=f"2026-09-{number:02d}",
        decisions=(f"décision {number}",),
    )


class TestOneLinePerMeeting:
    def test_what_is_written_is_read_back(self, tmp_path):
        file = memory_file.file_in(tmp_path)
        memory_file.remember(file, _trace(11))
        (reread_one,) = memory_file.recall(file)
        assert reread_one == _trace(11)

    def test_a_meeting_that_left_nothing_is_not_filed(self, tmp_path):
        file = memory_file.file_in(tmp_path)
        memory_file.remember(file, Trace(identifier="x", title="rien"))
        assert memory_file.recall(file) == []

    def test_the_most_recent_comes_first(self, tmp_path):
        """The writer reads from the top: the last meeting matters most."""
        file = memory_file.file_in(tmp_path)
        for number in (9, 10, 11):
            memory_file.remember(file, _trace(number))
        assert [t.title for t in memory_file.recall(file)] == [
            "réunion 11", "réunion 10", "réunion 9",
        ]

    def test_only_the_last_ones_are_read_back(self, tmp_path):
        file = memory_file.file_in(tmp_path)
        for number in range(1, 20):
            memory_file.remember(file, _trace(number))
        assert len(memory_file.recall(file, limit=3)) == 3

    def test_a_line_a_person_broke_is_passed_over(self, tmp_path):
        """The file is meant to be opened and corrected by hand."""
        file = memory_file.file_in(tmp_path)
        memory_file.remember(file, _trace(11))
        with file.open("a", encoding="utf-8") as output_:
            output_.write("{ceci n'est pas du json\n\n")
        memory_file.remember(file, _trace(12))
        assert [t.title for t in memory_file.recall(file)] == ["réunion 12", "réunion 11"]

    def test_no_file_is_not_an_error(self, tmp_path):
        assert memory_file.recall(tmp_path / "rien.jsonl") == []

    def test_the_accents_survive_the_round_trip(self, tmp_path):
        file = memory_file.file_in(tmp_path)
        memory_file.remember(file, Trace(
            identifier="x", title="réunion", decisions=("décalé à jeudi",)))
        assert memory_file.recall(file)[0].decisions == ("décalé à jeudi",)
        assert "décalé" in file.read_text(encoding="utf-8"), "lisible à l'œil nu"


class TestForgettingAMeeting:
    def test_the_exact_identifier_removes_every_duplicate_without_touching_other_lines(
        self, tmp_path,
    ):
        file = memory_file.file_in(tmp_path)
        traces = [
            Trace("recette", "Recette", decisions=("garder pour jeudi\u2028puis relire",)),
            Trace("recette-suite", "Suite", decisions=("cette réunion reste",)),
            Trace("recette", "Recette", decisions=("dernier avis",)),
        ]
        for trace in traces:
            memory_file.remember(file, trace)
        with file.open("a", encoding="utf-8") as stream:
            stream.write("{ligne illisible laissée par un éditeur\n")
        unrelated_lines = (
            file.read_text(encoding="utf-8").split("\n")[1] +
            "\n{ligne illisible laissée par un éditeur\n"
        )
        assert memory_file.has_meeting(file, "recette")
        assert memory_file.forget_meeting(file, "recette", unindex=lambda _: True) == (True, True)
        assert memory_file.recall(file) == [traces[1]]
        assert file.read_text(encoding="utf-8") == unrelated_lines
        assert not memory_file.has_meeting(file, "recette")
        retried = memory_file.forget_meeting(file, "recette", unindex=lambda _: False)
        assert retried == (False, False)

    def test_index_only_meetings_can_also_be_forgotten(self, tmp_path):
        file = memory_file.file_in(tmp_path)
        actual = []
        assert not memory_file.has_meeting(file, "réunion")
        memory_file.remember(file, Trace("réunion", ""), index=actual.append)
        assert [trace.identifier for trace in actual] == ["réunion"]
        assert not file.exists()
        assert memory_file.forget_meeting(file, "réunion", unindex=lambda _: True) == (False, True)

    def test_remembering_elsewhere_does_not_get_overwritten_by_erasure(self, tmp_path, monkeypatch):
        file = memory_file.file_in(tmp_path)
        removing = _trace(11)
        keeping = _trace(12)
        memory_file.remember(file, removing)
        ready_to_replace = Event()
        may_replace = Event()
        append_started = Event()
        append_finished = Event()
        write = memory_file.write_private_text

        def delayed_replace(target, content):
            ready_to_replace.set()
            assert may_replace.wait(5)
            write(target, content)

        def append():
            append_started.set()
            memory_file.remember(file, keeping)
            append_finished.set()

        monkeypatch.setattr(memory_file, "write_private_text", delayed_replace)
        with ThreadPoolExecutor(2) as workers:
            deletion = workers.submit(
                memory_file.forget_meeting, file, removing.identifier, unindex=lambda _: False,
            )
            try:
                assert ready_to_replace.wait(5)
                joining = workers.submit(append)
                assert append_started.wait(5)
                assert not append_finished.wait(0.1)
            finally:
                may_replace.set()
            assert deletion.result(timeout=5) == (True, False)
            joining.result(timeout=5)

        assert memory_file.recall(file) == [keeping]
