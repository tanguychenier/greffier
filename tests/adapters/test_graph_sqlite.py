"""The index of what the tool knows: one file, rebuilt from everything else."""

from __future__ import annotations

import sqlite3
from contextlib import closing

import pytest

from greffier.adapters import graph_sqlite as the_graph
from greffier.domain.graph import Edge, Kind, Link, Node


@pytest.fixture
def file(tmp_path):
    file = tmp_path / "graphe.sqlite3"
    the_graph.write(
        file,
        [Node(Kind.MEETING, "2026-09-12_recette"), Node(Kind.MEETING, "2026-09-05_recette"),
         Node(Kind.SUBJECT, "recette"), Node(Kind.PERSON, "Jacques"),
         Node(Kind.PERSON, "Sophie"), Node(Kind.DOCUMENT, "cahier.pdf")],
        [Edge(Link.ABOUT, (Kind.MEETING, "2026-09-12_recette"), (Kind.SUBJECT, "recette")),
         Edge(Link.ABOUT, (Kind.MEETING, "2026-09-05_recette"), (Kind.SUBJECT, "recette")),
         Edge(Link.ATTENDED, (Kind.PERSON, "Jacques"), (Kind.MEETING, "2026-09-12_recette")),
         Edge(Link.ATTENDED, (Kind.PERSON, "Sophie"), (Kind.MEETING, "2026-09-05_recette")),
         Edge(Link.LEFT_OPEN, (Kind.MEETING, "2026-09-12_recette"),
              (Kind.OPEN_POINT, "valider les anomalies")),
         Edge(Link.SUPPLIED, (Kind.DOCUMENT, "cahier.pdf"),
              (Kind.MEETING, "2026-09-12_recette"))],
    )
    return file


class TestWhatIsKnownAboutASubject:
    def test_the_meetings_come_back_most_recent_first(self, file):
        assert the_graph.known_about(file, "recette").meetings[0] == "2026-09-12_recette"

    def test_the_people_of_those_meetings(self, file):
        """Who usually attends is what fills « attendus » without typing it."""
        assert set(the_graph.known_about(file, "recette").people) == {"Jacques", "Sophie"}

    def test_what_was_left_open(self, file):
        assert "valider les anomalies" in the_graph.known_about(file, "recette").open_points

    def test_the_documents_that_served(self, file):
        assert "cahier.pdf" in the_graph.known_about(file, "recette").documents

    def test_a_subject_nobody_ever_met_about_is_empty(self, file):
        assert the_graph.known_about(file, "inconnu").empty

    def test_no_file_is_not_an_error(self, tmp_path):
        assert the_graph.known_about(tmp_path / "rien.sqlite3", "recette").empty


class TestForgettingSomebody:
    def test_the_person_and_everything_said_of_them_go(self, file):
        """Article 9 is not a setting: forgetting must forget."""
        assert the_graph.forget_person(file, "Sophie") > 0
        assert "Sophie" not in the_graph.known_about(file, "recette").people

    def test_the_others_stay(self, file):
        the_graph.forget_person(file, "Sophie")
        assert "Jacques" in the_graph.known_about(file, "recette").people

    def test_forgetting_somebody_unknown_is_not_an_error(self, file):
        assert the_graph.forget_person(file, "Personne") == 0


class TestItIsAnIndexAndNotTheTruth:
    def test_it_can_be_emptied_and_built_again(self, file):
        """A graph one cannot throw away is a graph nobody dares feed."""
        the_graph.forget_everything(file)
        assert the_graph.known_about(file, "recette").empty
        the_graph.write(file, [Node(Kind.SUBJECT, "recette"),
                            Node(Kind.MEETING, "2026-09-12_recette")],
                     [Edge(Link.ABOUT, (Kind.MEETING, "2026-09-12_recette"),
                           (Kind.SUBJECT, "recette"))])
        assert the_graph.known_about(file, "recette").meetings

    def test_writing_the_same_fact_twice_says_it_once(self, file):
        the_graph.write(file, [Node(Kind.PERSON, "Jacques")],
                     [Edge(Link.ATTENDED, (Kind.PERSON, "Jacques"),
                           (Kind.MEETING, "2026-09-12_recette"))])
        assert the_graph.known_about(file, "recette").people.count("Jacques") == 1


class TestForgettingAMeeting:
    def test_exact_erasure_keeps_shared_and_unrelated_facts(self, file):
        chosen = "2026-09-12_recette"
        other = "2026-09-05_recette"
        decision = "planifier la recette"
        orphan = "ne jamais publier ce document"
        the_graph.write(
            file,
            [Node(Kind.DECISION, decision), Node(Kind.DOCUMENT, orphan)],
            [Edge(Link.DECIDED, (Kind.MEETING, chosen), (Kind.DECISION, decision)),
             Edge(Link.DECIDED, (Kind.MEETING, other), (Kind.DECISION, decision)),
             Edge(Link.SUPPLIED, (Kind.DOCUMENT, orphan), (Kind.MEETING, chosen))],
        )
        assert the_graph.has_meeting(file, chosen)
        assert the_graph.forget_meeting(file, chosen)
        assert not the_graph.has_meeting(file, chosen)
        assert not the_graph.forget_meeting(file, chosen)
        known = the_graph.known_about(file, "recette")
        assert known.meetings == (other,)
        assert known.people == ("Sophie",)
        assert not known.documents
        assert not known.open_points
        with closing(sqlite3.connect(file)) as index:
            keys = {key for (key,) in index.execute("SELECT cle FROM noeud")}
        assert decision in keys
        assert orphan not in keys
        assert "Jacques" not in keys

    def test_a_missing_graph_is_not_created_to_remove_a_meeting(self, tmp_path):
        file = tmp_path / "graphe.sqlite3"
        assert not the_graph.has_meeting(file, "réunion")
        assert not the_graph.forget_meeting(file, "réunion")
        assert not file.exists()

    def test_an_unreadable_graph_reports_an_error_without_overwriting_it(self, tmp_path):
        file = tmp_path / "graphe.sqlite3"
        file.write_text("pas une base SQLite", encoding="utf-8")
        with pytest.raises(OSError, match="Impossible de lire"):
            the_graph.has_meeting(file, "réunion")
        with pytest.raises(OSError, match="Impossible d'effacer"):
            the_graph.forget_meeting(file, "réunion")
        assert file.read_text(encoding="utf-8") == "pas une base SQLite"
