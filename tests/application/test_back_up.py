"""Backing up, and above all restoring.

A backup nobody ever restored is a hypothesis. These tests play the journey out
**and** back.
"""

import io
import tarfile
from datetime import UTC, datetime
from pathlib import Path

import pytest

from greffier.application.back_up import do_it, list_, restore


def lay_out_some_data(root):
    """A believable installation: some text, and audio that must not be taken."""
    for folder, file, content in (
        ("banque-de-voix", "sophie.json", '{"nom": "Sophie"}'),
        ("reunions", "2026-09-09_10h05_reunion.json", '{"identifiant": "x"}'),
        ("comptes-rendus", "2026-09-09_10h05_reunion.md", "# Compte rendu"),
        ("transcriptions", "2026-09-09_10h05_reunion.txt", "Bonjour."),
        ("conversations", "2026-09-09_10h05_reunion.jsonl", '{"qui": "moi"}'),
    ):
        (root / folder).mkdir(parents=True, exist_ok=True)
        (root / folder / file).write_text(content, encoding="utf-8")
    (root / "enregistrements").mkdir(parents=True, exist_ok=True)
    (root / "enregistrements" / "gros.wav").write_bytes(b"x" * 200_000)
    (root / "modeles").mkdir(parents=True, exist_ok=True)
    (root / "modeles" / "modele.bin").write_bytes(b"y" * 200_000)
    return root


def lay_out_the_config(root):
    root.mkdir(parents=True, exist_ok=True)
    for file in ("config.toml", "contexte.toml", "sujets.toml"):
        (root / file).write_text(f"# {file}\n", encoding="utf-8")
    return root


def archive_with(path, *entries):
    with tarfile.open(path, "w:gz") as archive:
        for name, value in entries:
            member = tarfile.TarInfo(name)
            member.size = len(value)
            archive.addfile(member, io.BytesIO(value))
    return path


class TestWhatIsCarriedAway:
    def test_the_text_is_taken(self, tmp_path):
        data = lay_out_some_data(tmp_path / "donnees")
        done_one = do_it(data, None, tmp_path / "copies")
        assert "banque-de-voix" in done_one.dossiers
        assert "reunions" in done_one.dossiers
        assert "comptes-rendus" in done_one.dossiers

    def test_the_audio_is_not_taken(self, tmp_path):
        """1.1 GB against 3 MB: it is what makes the backup possible at all."""
        data = lay_out_some_data(tmp_path / "donnees")
        done_one = do_it(data, None, tmp_path / "copies")
        assert "enregistrements" not in done_one.dossiers
        assert done_one.bytes_read < 100_000, "l'archive doit rester légère"

    def test_the_models_are_not_taken(self, tmp_path):
        data = lay_out_some_data(tmp_path / "donnees")
        assert "modeles" not in do_it(data, None, tmp_path / "copies").dossiers

    def test_the_settings_and_the_registers_are_taken(self, tmp_path):
        """They would have to be typed again by hand: that is what to avoid."""
        data = lay_out_some_data(tmp_path / "donnees")
        config = lay_out_the_config(tmp_path / "config")
        done_one = do_it(data, config, tmp_path / "copies")
        assert "configuration" in done_one.dossiers

    def test_a_fresh_installation_does_not_make_it_fail(self, tmp_path):
        """Neither conversations nor questions: that is not an anomaly."""
        empty = tmp_path / "vide"
        empty.mkdir()
        done_one = do_it(empty, None, tmp_path / "copies")
        assert done_one.archive.exists()
        assert done_one.dossiers == ()


class TestRestoring:
    """L'aller-retour complet, celui qu'on oublie de vérifier."""

    def test_what_was_backed_up_restores(self, tmp_path):
        data = lay_out_some_data(tmp_path / "donnees")
        done_one = do_it(data, None, tmp_path / "copies")
        elsewhere = tmp_path / "ailleurs"
        handed = restore(done_one.archive, elsewhere)
        assert "reunions" in handed
        assert (elsewhere / "comptes-rendus" / "2026-09-09_10h05_reunion.md").exists()
        assert (elsewhere / "transcriptions" / "2026-09-09_10h05_reunion.txt").read_text(
            encoding="utf-8") == "Bonjour."

    def test_restoring_refuses_to_overwrite_by_default(self, tmp_path):
        """Restoring last week over today would do more damage than the failure being
        repaired.
        """
        data = lay_out_some_data(tmp_path / "donnees")
        done_one = do_it(data, None, tmp_path / "copies")
        with pytest.raises(FileExistsError, match="rien n'a été touché"):
            restore(done_one.archive, data)

    def test_overwriting_stays_possible_when_asked_for(self, tmp_path):
        data = lay_out_some_data(tmp_path / "donnees")
        done_one = do_it(data, None, tmp_path / "copies")
        assert restore(done_one.archive, data, overwrite=True)

    def test_a_missing_archive_says_so(self, tmp_path):
        with pytest.raises(FileNotFoundError, match="introuvable"):
            restore(tmp_path / "jamais.tar.gz", tmp_path / "ailleurs")

    def test_conflicting_file_types_do_not_overwrite_an_earlier_meeting(self, tmp_path):
        data = tmp_path / "donnees"
        original = data / "reunions" / "reunion.json"
        original.parent.mkdir(parents=True)
        original.write_bytes(b"une reunion conservee")
        (data / "transcriptions" / "piece.txt").mkdir(parents=True)
        backup = archive_with(
            tmp_path / "backup.tar.gz",
            ("reunions/reunion.json", b"un remplacement"),
            ("transcriptions/piece.txt", b"une transcription"),
        )
        with pytest.raises(FileExistsError, match="incompatibles"):
            restore(backup, data, overwrite=True)
        assert original.read_bytes() == b"une reunion conservee"
        assert (data / "transcriptions" / "piece.txt").is_dir()
        assert not list(data.glob(".greffier-restauration-*"))

    def test_a_corrupt_gzip_trailer_is_refused_before_replacing_a_file(self, tmp_path):
        data = tmp_path / "donnees"
        original = data / "reunions" / "reunion.json"
        original.parent.mkdir(parents=True)
        original.write_bytes(b"une reunion conservee")
        backup = archive_with(
            tmp_path / "backup.tar.gz", ("reunions/reunion.json", b"un remplacement"),
        )
        compressed = bytearray(backup.read_bytes())
        compressed[-8] ^= 0xFF
        backup.write_bytes(compressed)
        with pytest.raises(OSError, match="Archive illisible ou incomplète"):
            restore(backup, data, overwrite=True)
        assert original.read_bytes() == b"une reunion conservee"
        assert not list(data.glob(".greffier-restauration-*"))

    def test_a_late_write_failure_restores_old_files_and_removes_new_ones(
        self, tmp_path, monkeypatch,
    ):
        data = tmp_path / "donnees"
        first = data / "reunions" / "a.json"
        last = data / "transcriptions" / "z.txt"
        for path in (first, last):
            path.parent.mkdir(parents=True)
            path.write_bytes(b"avant")
        backup = archive_with(
            tmp_path / "backup.tar.gz",
            ("conversations/nouvelle.jsonl", b"neuve"),
            ("reunions/a.json", b"apres"),
            ("transcriptions/z.txt", b"apres"),
        )
        replace = Path.replace

        def refusing(source, target):
            if source.parent.parent.name == "archive" and target == last:
                raise OSError("disque indisponible")
            return replace(source, target)

        monkeypatch.setattr(Path, "replace", refusing)
        with pytest.raises(OSError, match="disque indisponible"):
            restore(backup, data, overwrite=True)
        assert first.read_bytes() == last.read_bytes() == b"avant"
        assert not (data / "conversations").exists()
        assert not list(data.glob(".greffier-restauration-*"))

    def test_an_incomplete_rollback_keeps_the_recovery_copy(self, tmp_path, monkeypatch):
        data = tmp_path / "donnees"
        old = data / "reunions" / "a.json"
        old.parent.mkdir(parents=True)
        old.write_bytes(b"avant")
        backup = archive_with(
            tmp_path / "backup.tar.gz",
            ("reunions/a.json", b"apres"),
            ("reunions/z.json", b"neuve"),
        )
        replace = Path.replace

        def refusing(source, target):
            if target == old.with_name("z.json") or source.parent.parent.name == "originaux":
                raise OSError("disque indisponible")
            return replace(source, target)

        monkeypatch.setattr(Path, "replace", refusing)
        with pytest.raises(OSError, match="Copies conservées"):
            restore(backup, data, overwrite=True)
        (workspace,) = data.glob(".greffier-restauration-*")
        assert (workspace / "originaux" / "reunions" / "a.json").read_bytes() == b"avant"

    def test_overwriting_keeps_files_absent_from_the_backup(self, tmp_path):
        data = tmp_path / "donnees"
        restored = data / "reunions" / "restauree.json"
        untouched = data / "reunions" / "autre.json"
        restored.parent.mkdir(parents=True)
        restored.write_bytes(b"avant")
        untouched.write_bytes(b"une autre reunion")
        backup = archive_with(
            tmp_path / "backup.tar.gz", ("reunions/restauree.json", b"apres"),
        )
        assert restore(backup, data, overwrite=True) == ["reunions"]
        assert restored.read_bytes() == b"apres"
        assert untouched.read_bytes() == b"une autre reunion"

    def test_an_existing_top_level_file_is_also_protected_without_overwrite(self, tmp_path):
        data = tmp_path / "donnees"
        data.mkdir()
        old = data / "note.txt"
        old.write_bytes(b"avant")
        backup = archive_with(tmp_path / "backup.tar.gz", ("note.txt", b"apres"))
        with pytest.raises(FileExistsError, match="rien n'a été touché"):
            restore(backup, data)
        assert old.read_bytes() == b"avant"


class TestKeepingOnlySoMany:
    def test_the_old_ones_go(self, tmp_path):
        data = lay_out_some_data(tmp_path / "donnees")
        copies = tmp_path / "copies"
        for day in range(1, 6):
            do_it(data, None, copies, kept=3,
                  when=datetime(2026, 9, day, 12, 0, tzinfo=UTC))
        assert len(list_(copies)) == 3

    def test_the_most_recent_one_always_survives(self, tmp_path):
        data = lay_out_some_data(tmp_path / "donnees")
        copies = tmp_path / "copies"
        for day in (1, 2):
            do_it(data, None, copies, kept=0,
                  when=datetime(2026, 9, day, 12, 0, tzinfo=UTC))
        left_over = list_(copies)
        assert len(left_over) == 1
        assert "2026-09-02" in left_over[0][0]


class TestAnArchiveCutShort:
    def test_no_half_written_archive_is_left(self, tmp_path):
        """A truncated archive must not pass for a valid one."""
        data = lay_out_some_data(tmp_path / "donnees")
        copies = tmp_path / "copies"
        do_it(data, None, copies)
        assert not list(copies.glob("*.partiel"))


class TestWhereTheArchiveIsWritten:
    def test_the_same_disk_is_flagged(self, tmp_path):
        """Confusing "a copy exists" with "the work is safe" is the usual way of having no
        backup at all on the day it matters.
        """
        data = lay_out_some_data(tmp_path / "Greffier")
        done_one = do_it(data, None, tmp_path / "Greffier" / "sauvegardes")
        assert done_one.on_the_same_disk is True

    def test_a_folder_elsewhere_is_not(self, tmp_path):
        data = lay_out_some_data(tmp_path / "donnees")
        done_one = do_it(data, None, tmp_path / "disque-externe")
        assert done_one.on_the_same_disk is False

    def test_a_folder_named_after_the_tool_is_not_the_same_disk(
        self, tmp_path
    ):
        """"Greffier-sauvegardes" in a synchronised space holds the word "Greffier":
        looking for the word warned whoever had done the right thing.
        """
        data = lay_out_some_data(tmp_path / "Greffier")
        done_one = do_it(data, None, tmp_path / "nuage" / "Greffier-sauvegardes")
        assert done_one.on_the_same_disk is False
