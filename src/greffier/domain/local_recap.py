"""A local review of wordings worth checking in a saved transcript."""

from __future__ import annotations

from math import inf, isfinite
from typing import TYPE_CHECKING

from greffier.domain.doubt import is_unsure
from greffier.domain.instructions import decisions_in

if TYPE_CHECKING:
    from greffier.domain.language import LanguageProfile
    from greffier.domain.meeting import StoredMeeting

_MARKDOWN = {ord(mark): f"\\{mark}" for mark in r"\`*_[]<>&"}


def _literal(text: str) -> str:
    """Keep transcribed words and names inside their Markdown paragraph."""
    return " ".join(text.split()).translate(_MARKDOWN)


def _timestamp(seconds: float) -> str:
    if not isfinite(seconds) or seconds < 0:
        return "temps indisponible"
    hours, remainder = divmod(int(seconds), 3600)
    minutes, seconds_part = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds_part:02d}"


def render_recap(meeting: StoredMeeting, profile: LanguageProfile) -> str:
    """Quote source turns without inferring commitments or assigning them."""
    decisions: list[str] = []
    questions: list[str] = []
    excluded = 0
    ordered = sorted(
        meeting.utterances, key=lambda one: (
            one.span.start if isfinite(one.span.start) else inf
        )
    )
    for utterance in ordered:
        text = utterance.text.strip()
        if text.endswith("?"):
            section = questions
        elif decisions_in(text, profile):
            section = decisions
        else:
            continue
        if is_unsure(utterance):
            excluded += 1
            continue
        name = meeting.names.get(utterance.voice) if utterance.voice else None
        speaker = f"{_literal(name)} (locuteur)" if name else "locuteur non nommé"
        section.append(
            f"- **{_timestamp(utterance.span.start)} · {speaker}** — « {_literal(text)} »"
        )

    lines = [
        f"# Relevé local · {_literal(meeting.caption)}",
        "",
        "Passages repérés dans la transcription par leur formulation, à relire "
        "avant tout suivi. Le nom reprend le locuteur indiqué par la transcription.",
        "",
        "## Formulations de décision ou de suivi à vérifier",
        "",
        *(decisions or ["Aucune formulation repérée."]),
        "",
        "## Questions entendues",
        "",
        *(questions or ["Aucune question repérée."]),
    ]
    if excluded:
        lines += ["", f"Passages écartés pour faible confiance de transcription · {excluded}"]
    return "\n".join(lines) + "\n"
