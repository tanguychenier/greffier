"""Find passages in the meetings kept on this machine."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterator
from dataclasses import dataclass

from greffier.domain.meeting import StoredMeeting
from greffier.ports.outbound import MeetingStore

DEFAULT_LIMIT = 50
_WORD = re.compile(r"[^\W_]+")


@dataclass(frozen=True, slots=True)
class Match:
    identifier: str
    title: str
    text: str
    start: float | None = None
    speaker: str = ""


@dataclass(frozen=True, slots=True)
class SearchResult:
    matches: list[Match]
    unreadable: int
    truncated: bool = False


def _fold(text: str) -> str:
    return "".join(
        letter for letter in unicodedata.normalize("NFKD", text.casefold())
        if not unicodedata.combining(letter)
    )


def terms(query: str) -> tuple[str, ...]:
    """The searchable words, disregarding accents, case and punctuation."""
    return tuple(dict.fromkeys(_WORD.findall(_fold(query))))


def _in_meeting(
    meeting: StoredMeeting, identifier: str, title: str, words: tuple[str, ...],
) -> Iterator[Match]:
    def contains(text: str) -> bool:
        folded = _fold(text)
        return all(word in folded for word in words)

    if contains(title):
        yield Match(identifier, title, title)
    for passage in meeting.utterances:
        if contains(passage.text):
            voice = passage.voice or ""
            yield Match(identifier, title, " ".join(passage.text.split()),
                        passage.span.start, meeting.names.get(voice, voice))


def find(
    store: MeetingStore, words: tuple[str, ...], subject: Callable[[StoredMeeting], str],
    *, limit: int = DEFAULT_LIMIT, cancelled: Callable[[], bool] = lambda: False,
) -> SearchResult:
    if not words or limit < 1:
        return SearchResult([], 0)
    matches: list[Match] = []
    unreadable = 0
    for identifier in store.list_():
        if cancelled():
            break
        try:
            meeting = store.read(identifier)
        except (OSError, ValueError):
            unreadable += 1
            continue
        for match in _in_meeting(meeting, identifier, subject(meeting), words):
            if len(matches) == limit:
                return SearchResult(matches, unreadable, truncated=True)
            matches.append(match)
    return SearchResult(matches, unreadable)
