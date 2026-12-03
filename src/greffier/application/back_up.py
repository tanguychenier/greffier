"""Making a backup, and knowing how to restore it."""

from __future__ import annotations

import gzip
import shutil
import stat
import tarfile
import tempfile
import zlib
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from greffier.domain.backup import CONTENT, KEPT, BackupName, to_erase


@dataclass(frozen=True, slots=True)
class Made:
    """What a backup carried away."""

    archive: Path
    dossiers: tuple[str, ...]
    files: int
    bytes_read: int
    erased: tuple[str, ...] = ()
    data: Path | None = None

    @property
    def on_the_same_disk(self) -> bool:
        """True when the archive stayed under what it backs up.

        Which protects against a mistake but not against losing the disk, and that is
        worth saying rather than hiding.
        """
        if self.data is None:
            return False
        try:
            self.archive.parent.resolve().relative_to(self.data.resolve())
        except (ValueError, OSError):
            return False
        return True

def do_it(
    data: Path,
    config: Path | None,
    destination: Path,
    kept: int = KEPT,
    when: datetime | None = None,
) -> Made:
    """Writes the archive and applies the rotation."""
    name = BackupName(when or datetime.now(UTC).astimezone())
    destination.mkdir(parents=True, exist_ok=True)
    archive = destination / f"{name}.tar.gz"

    taken: list[str] = []
    files = 0
    temporary = archive.with_suffix(".partiel")
    try:
        with tarfile.open(temporary, "w:gz") as tar:
            for folder in CONTENT:
                source = data / folder
                if not source.exists():
                    continue
                tar.add(source, arcname=folder)
                taken.append(folder)
                files += sum(1 for _ in source.rglob("*") if _.is_file())
            if config is not None and config.exists():
                for file in ("config.toml", "contexte.toml", "sujets.toml"):
                    path = config / file
                    if path.exists():
                        tar.add(path, arcname=f"configuration/{file}")
                        files += 1
                taken.append("configuration")
        temporary.replace(archive)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise

    erased: list[str] = []
    for old_one in to_erase(
        [path.name.removesuffix(".tar.gz")
         for path in destination.glob("greffier-*.tar.gz")],
        kept,
    ):
        path = destination / f"{old_one}.tar.gz"
        try:
            path.unlink()
            erased.append(old_one)
        except OSError:
            continue

    return Made(archive, tuple(taken), files,
                 archive.stat().st_size, tuple(erased), data=data)

class _RecoveryNeeded(OSError):
    """A failed rollback must keep the original files available to recover."""


def _unpack(archive: Path, destination: Path) -> None:
    if not archive.exists():
        raise FileNotFoundError(f"archive introuvable : {archive}")
    try:
        with gzip.open(archive, "rb") as decoded, tarfile.open(fileobj=decoded, mode="r|") as tar:
            tar.extractall(destination, filter="data")
            # Tar can stop at its end marker before gzip has checked its trailer.
            while decoded.read(128 * 1024):
                pass
    except (gzip.BadGzipFile, EOFError, tarfile.TarError, zlib.error) as trouble:
        message = "Archive illisible ou incomplète. Les données en place sont intactes."
        raise OSError(message) from trouble


def _exists(path: Path) -> bool:
    return path.exists() or path.is_symlink() or path.is_junction()


def _folder(path: Path) -> bool:
    return path.is_dir() and not (path.is_symlink() or path.is_junction())


def _validate_type(source: Path, target: Path) -> None:
    if _exists(target) and _folder(source) != _folder(target):
        raise FileExistsError(f"Fichier et dossier incompatibles pour « {target} ».")


def _validate_overlay(staged: Path, data: Path, entries: list[Path], overwrite: bool) -> None:
    if not overwrite:
        already = sorted(path.name for path in staged.iterdir() if _exists(data / path.name))
        if already:
            raise FileExistsError(
                "déjà présent, et rien n'a été touché : "
                + ", ".join(already)
                + ". Relance en demandant explicitement d'écraser."
            )
    for source in entries:
        _validate_type(source, data / source.relative_to(staged))


def _rollback(
    files: list[tuple[Path, Path | None]], folders: list[Path], previous: Path,
) -> None:
    incomplete = False
    for target, original in reversed(files):
        try:
            if original is None:
                target.unlink(missing_ok=True)
            else:
                original.replace(target)
        except OSError:
            incomplete = True
    for folder in reversed(folders):
        with suppress(OSError):
            folder.rmdir()
    if incomplete:
        raise _RecoveryNeeded(
            f"Retour à l'état initial incomplet. Copies conservées dans « {previous.parent} »."
        )


def _apply_overlay(
    staged: Path, data: Path, entries: list[Path], previous: Path, overwrite: bool,
) -> None:
    changed: list[tuple[Path, Path | None]] = []
    created: list[Path] = []
    try:
        if not data.exists():
            data.mkdir(parents=True)
            created.append(data)
        for source in entries:
            relative = source.relative_to(staged)
            target = data / relative
            _validate_type(source, target)
            if _folder(source):
                if not _folder(target):
                    target.mkdir(mode=stat.S_IMODE(source.stat().st_mode))
                    created.append(target)
                elif not overwrite and len(relative.parts) == 1:
                    raise FileExistsError(f"Le dossier « {target} » existe déjà.")
                continue
            original = None
            if _exists(target):
                if not overwrite:
                    raise FileExistsError(f"Le fichier « {target} » existe déjà.")
                original = previous / relative
                original.parent.mkdir(parents=True, exist_ok=True)
                target.replace(original)
                changed.append((target, original))
            source.replace(target)
            if original is None:
                changed.append((target, None))
    except BaseException:
        _rollback(changed, created, previous)
        raise


def restore(archive: Path, data: Path, overwrite: bool = False) -> list[str]:
    """Validates the archive before changing the destination, then restores it."""
    data = data.resolve()
    if data.exists() and not data.is_dir():
        raise NotADirectoryError(f"Le dossier de restauration est un fichier : {data}")
    parent = next(folder for folder in (data, *data.parents) if folder.is_dir())
    workspace = Path(tempfile.mkdtemp(prefix=".greffier-restauration-", dir=parent))
    keep_workspace = False
    try:
        staged = workspace / "archive"
        staged.mkdir()
        _unpack(archive, staged)
        roots = sorted(path.name for path in staged.iterdir())
        entries = sorted(staged.rglob("*"))
        _validate_overlay(staged, data, entries, overwrite)
        _apply_overlay(staged, data, entries, workspace / "originaux", overwrite)
        return roots
    except _RecoveryNeeded:
        keep_workspace = True
        raise
    finally:
        if not keep_workspace:
            shutil.rmtree(workspace, ignore_errors=True)

def list_(destination: Path) -> list[tuple[str, int, datetime]]:
    """The backups present, most recent first."""
    found: list[tuple[str, int, datetime]] = []
    if not destination.exists():
        return found
    for path in destination.glob("greffier-*.tar.gz"):
        when = BackupName.read(path.name.removesuffix(".tar.gz"))
        if when is None:
            continue
        found.append((path.name, path.stat().st_size, when))
    return sorted(found, key=lambda line: line[2], reverse=True)
