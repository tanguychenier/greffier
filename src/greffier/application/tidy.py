"""Forgetting a meeting, and knowing what that erases before doing it."""

from __future__ import annotations

import contextlib
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from greffier.domain.retention import Gesture, Rule

_RECORDINGS = {
    **dict.fromkeys((".wav", ".opus", ".m4a", ".mp3", ".flac", ".ogg"), "enregistrement audio"),
    **dict.fromkeys((".mp4", ".mkv", ".webm"), "vidéo importée"),
}


@dataclass(frozen=True, slots=True)
class Places:
    """Where the pieces of a meeting live."""

    meetings: Path
    recordings: Path
    transcripts: Path
    minutes_folder: Path
    live: Path
    propositions: Path
    questions: Path | None = None
    conversations: Path | None = None
    pieces: Path | None = None

@dataclass(frozen=True, slots=True)
class Attachment:
    path: Path
    what: str

    @property
    def bytes_read(self) -> int:
        try:
            return self.path.lstat().st_size
        except OSError:
            return 0


def _validate_identifier(identifier: str) -> None:
    if identifier in ("", ".", "..") or any(mark in identifier for mark in "/\\:\0"):
        raise ValueError("Identifiant de réunion invalide.")


def _has_exact_name(path: Path) -> bool:
    if not (path.exists() or path.is_symlink()):
        return False
    # A case-insensitive filesystem may open someone else's file under an ID
    # the memory and index do not recognise.
    if not any(entry.name == path.name for entry in path.parent.iterdir()):
        raise ValueError("Utilisez l'identifiant exact affiché dans la liste des réunions.")
    return True


def pieces_de(where_: Places, identifier: str) -> list[Attachment]:
    """Everything that exists for this meeting, heaviest first."""
    _validate_identifier(identifier)
    candidates_ = [
        (where_.meetings, ("json",), "réunion transcrite"),
        (where_.transcripts, ("txt",), "transcription lisible"),
        (where_.transcripts, ("srt", "vtt", "csv"), "export local de transcription"),
        (where_.minutes_folder, ("md",), "compte rendu"),
        (where_.live, ("jsonl",), "fil du direct"),
        (where_.propositions, ("jsonl",), "propositions de noms"),
        (where_.questions, ("jsonl",), "questions posées"),
        (where_.conversations, ("jsonl",), "conversation avec l'assistant"),
    ]
    found = [
        Attachment(path, what)
        for folder, suffixes, what in candidates_
        if folder is not None
        for the_suffix in suffixes
        if _has_exact_name(path := folder / f"{identifier}.{the_suffix}")
    ]
    if where_.recordings.is_dir():
        found += [
            Attachment(path, what)
            for path in where_.recordings.iterdir()
            if path.stem == identifier and (what := _RECORDINGS.get(path.suffix.lower()))
        ]
    found += [
        Attachment(document, f"document fourni ({document.stem})")
        for document in _supplied_documents(where_, identifier)
    ]
    return sorted(found, key=lambda p: -p.bytes_read)

def _supplied_documents(where_: Places, identifier: str) -> list[Path]:
    """The documents dropped during the meeting."""
    if where_.pieces is None:
        return []
    folder = where_.pieces / identifier
    if not _has_exact_name(folder) or folder.is_symlink() or not folder.is_dir():
        return []
    return sorted(folder.glob("*.txt"))


@dataclass(frozen=True, slots=True)
class DerivedCopies:
    """The memory and index kept outside any single meeting's files."""

    find: Callable[[str], tuple[str, ...]]
    erase: Callable[[str], tuple[str, ...]]


@dataclass(frozen=True, slots=True)
class ErasurePlan:
    files: list[Attachment]
    derived: tuple[str, ...] = ()

    @property
    def empty(self) -> bool:
        return not (self.files or self.derived)

    def description(self) -> str:
        rows = [f"  {readable(piece.bytes_read):>8}  {piece.what}" for piece in self.files]
        rows.extend(f"            {copy}" for copy in self.derived)
        amount = readable(sum(piece.bytes_read for piece in self.files))
        rows.append(
            f"{amount} en fichiers. Gérez séparément les sauvegardes et les copies externes."
        )
        return "\n".join(rows)


def plan_erasure(
    where_: Places, identifier: str, derived: DerivedCopies | None = None,
) -> ErasurePlan:
    files = pieces_de(where_, identifier)
    return ErasurePlan(files, derived.find(identifier) if derived else ())


@dataclass(slots=True)
class Erased:
    files: int = 0
    freed_bytes: int = 0
    derived: tuple[str, ...] = ()
    failures: list[str] = field(default_factory=list)

    def description(self) -> str:
        summary = f"{self.files} fichier(s) effacé(s) pour {readable(self.freed_bytes)}."
        if self.derived:
            summary += f" Retiré aussi de {', '.join(self.derived)}."
        return summary


def forget(
    where_: Places, identifier: str, derived: DerivedCopies | None = None,
) -> Erased:
    """Erases local traces, keeping the meeting listed if any deletion fails."""
    pieces = pieces_de(where_, identifier)
    erased = Erased()
    if derived:
        try:
            erased.derived = derived.erase(identifier)
        except (OSError, ValueError) as trouble:
            erased.failures.append(str(trouble))
            return erased

    master = where_.meetings / f"{identifier}.json"
    for piece in sorted(pieces, key=lambda one: one.path == master):
        if piece.path == master and erased.failures:
            break
        weight = piece.bytes_read
        try:
            piece.path.unlink()
        except FileNotFoundError:
            # The file no longer exists, so there is nothing to retry.
            continue
        except OSError as trouble:
            erased.failures.append(f"{piece.path.name} : {trouble.strerror or trouble}")
            continue
        erased.files += 1
        erased.freed_bytes += weight
    if where_.pieces is not None:
        with contextlib.suppress(OSError):
            (where_.pieces / identifier).rmdir()
    return erased

@dataclass(frozen=True, slots=True)
class Tidying:
    """What a tidying pass did, or would do."""

    identifier: str
    the_gesture: str
    gained: int = 0
    trouble: str = ""

def audio_de(where_: Places, identifier: str) -> Path | None:
    """This meeting's recording, compressed or not."""
    for the_suffix in ("wav", "opus", "m4a", "mp3"):
        path = where_.recordings / f"{identifier}.{the_suffix}"
        if path.exists():
            return path
    return None

def tidy(
    where_: Places,
    rule: Rule,
    meetings: Sequence[tuple[str, float, bool]],
    compress: Callable[[Path], Path],
    for_real: bool = False,
) -> list[Tidying]:
    """Applies the retention rule, or only says what it would do."""
    done_ones: list[Tidying] = []
    for identifier, days, is_transcribed in meetings:
        audio = audio_de(where_, identifier)
        if audio is None:
            continue
        the_gesture = rule.decide(days, is_transcribed, audio.suffix == ".opus")
        if the_gesture is Gesture.NOTHING:
            continue
        earlier = audio.stat().st_size if audio.exists() else 0
        if not for_real:
            gained = earlier if the_gesture is Gesture.ERASE else int(earlier * 0.9)
            done_ones.append(Tidying(identifier, str(the_gesture), gained))
            continue
        try:
            if the_gesture is Gesture.ERASE:
                audio.unlink()
                done_ones.append(Tidying(identifier, str(the_gesture), earlier))
            else:
                product = compress(audio)
                later = product.stat().st_size if product.exists() else 0
                done_ones.append(Tidying(identifier, str(the_gesture), max(0, earlier - later)))
        except (OSError, RuntimeError) as trouble:
            done_ones.append(Tidying(identifier, str(the_gesture), 0, str(trouble)))
    return done_ones

def readable(bytes_read: int) -> str:
    """"151 MB", "34 kB", for a sentence a person reads."""
    if bytes_read >= 1024**3:
        return f"{bytes_read / 1024**3:.1f} Go"
    if bytes_read >= 1024**2:
        return f"{bytes_read / 1024**2:.0f} Mo"
    if bytes_read >= 1024:
        return f"{bytes_read / 1024:.0f} Ko"
    return f"{bytes_read} o"
