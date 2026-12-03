"""What earlier meetings left, kept in one file next to the meetings themselves.

One line per meeting, appended: a file that is read whole, written by one
process at a time, and that a person can open and correct. A database would
carry no more here, and would not survive being copied from one machine to
another the way this does.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from greffier.adapters.private_files import write_private_text
from greffier.domain.memory import Trace

#: Read back at most this many meetings. What the header can carry is bounded
#: anyway; reading a hundred lines to keep four would only cost disk.
LAST_ONES = 12


def file_in(folder: Path) -> Path:
    return folder / "memoire.jsonl"


@contextmanager
def _writing(file: Path) -> Iterator[None]:
    """Keep an append from being lost during an atomic replacement."""
    file.parent.mkdir(parents=True, exist_ok=True)
    # Lock a stable sidecar because erasure replaces the memory file's inode.
    with file.with_name(f".{file.name}.lock").open("a+b") as lock:
        lock.seek(0)
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(lock.fileno(), msvcrt.LK_LOCK, 1)
        else:
            import fcntl

            fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
        yield


def remember(
    file: Path, trace: Trace, *, index: Callable[[Trace], None] | None = None,
) -> None:
    """Files what a meeting left and updates the index under the same lock."""
    if trace.empty and index is None:
        return
    with _writing(file):
        if not trace.empty:
            line = json.dumps(asdict(trace), ensure_ascii=False)
            with file.open("a", encoding="utf-8") as output_:
                output_.write(line + "\n")
        if index is not None:
            index(trace)


def _belongs_to(line: str, identifier: str) -> bool:
    try:
        entry = json.loads(line)
    except json.JSONDecodeError:
        return False
    return isinstance(entry, dict) and entry.get("identifier") == identifier


def has_meeting(file: Path, identifier: str) -> bool:
    """Whether memory contains a trace for this exact meeting."""
    try:
        stream = file.open(encoding="utf-8")
    except FileNotFoundError:
        return False
    with stream:
        return any(_belongs_to(line, identifier) for line in stream)


def forget_meeting(
    file: Path, identifier: str, *, unindex: Callable[[str], bool],
) -> tuple[bool, bool]:
    """Removes all memory entries for a meeting and its indexed facts."""
    with _writing(file):
        remembered = False
        if file.exists():
            with file.open(encoding="utf-8") as stream:
                lines = stream.readlines()
            kept = [line for line in lines if not _belongs_to(line, identifier)]
            remembered = len(kept) != len(lines)
            if remembered:
                write_private_text(file, "".join(kept))
        return remembered, unindex(identifier)


def recall(file: Path, limit: int = LAST_ONES) -> list[Trace]:
    """The most recent meetings first, the unreadable lines passed over.

    A line that cannot be read is skipped rather than fatal: this file is meant
    to be openable by a person, and a person editing a file makes mistakes.
    """
    if not file.exists():
        return []
    traces: list[Trace] = []
    for raw in file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line:
            continue
        try:
            read_ = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(read_, dict) or "identifier" not in read_:
            continue
        traces.append(Trace(
            identifier=str(read_.get("identifier", "")),
            title=str(read_.get("title", "")),
            held_on=str(read_.get("held_on", "")),
            people=tuple(read_.get("people") or ()),
            decisions=tuple(read_.get("decisions") or ()),
            open_points=tuple(read_.get("open_points") or ()),
            documents=tuple(read_.get("documents") or ()),
        ))
    last_ones = traces[-limit:]
    last_ones.reverse()
    return last_ones
