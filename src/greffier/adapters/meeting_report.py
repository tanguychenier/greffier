"""A printable meeting document that opens offline in a browser."""

from __future__ import annotations

from html import escape
from math import isfinite
from typing import TYPE_CHECKING

from greffier.adapters.email_template import as_html
from greffier.adapters.private_files import write_private_text
from greffier.domain.doubt import is_unsure
from greffier.domain.meeting import named_or_unknown
from greffier.domain.minutes import title

if TYPE_CHECKING:
    from pathlib import Path

    from greffier.domain.meeting import StoredMeeting

FORMAT = "html"

_STYLE = """
  :root { color-scheme: light; font-family: system-ui, sans-serif; color: #24242b; }
  body { margin: 0; background: #f7f7f9; }
  main { box-sizing: border-box; max-width: 62rem; margin: auto;
         padding: clamp(1.25rem, 5vw, 3rem); background: white; }
  h1 { margin: 0 0 .4rem; overflow-wrap: anywhere; }
  h2 { margin-top: 2rem; }
  .details, time, .uncertain { color: #555560; }
  nav { display: flex; flex-wrap: wrap; gap: .5rem 1rem; margin: 1.25rem 0; }
  a { color: #2c5aa0; }
  section { overflow-wrap: anywhere; }
  section th { white-space: normal !important; }
  .transcript { list-style: none; margin: 0; padding: 0; }
  .transcript li { border-top: 1px solid #e0e0e6; padding: .8rem 0;
                   break-inside: avoid; }
  .transcript time { font-variant-numeric: tabular-nums; margin-right: .75rem; }
  .transcript p { margin: .25rem 0 0; line-height: 1.55; white-space: pre-wrap; }
  .uncertain { margin-left: .5rem; font-size: .85em; }
  @media print {
    body, main { background: white; }
    main { padding: 0; }
    nav { display: none; }
  }
"""


def _clock(seconds: float) -> str:
    whole = int(max(0, seconds)) if isfinite(seconds) else 0
    hours, remainder = divmod(whole, 3600)
    minutes, seconds_part = divmod(remainder, 60)
    return f"{hours:02d}:{minutes:02d}:{seconds_part:02d}"


def _transcript(meeting: StoredMeeting) -> str:
    speaking = meeting.speaking_time()
    speakers = {
        voice: escape(named_or_unknown(voice, meeting.names, speaking))
        for voice in {utterance.voice for utterance in meeting.utterances}
    }
    rows = []
    for utterance in sorted(meeting.utterances, key=lambda one: one.span.start):
        if not (words := utterance.text.strip()):
            continue
        unsure = (
            '<span class="uncertain">Transcription incertaine</span>'
            if is_unsure(utterance) else ""
        )
        rows.append(
            f"<li><time>{_clock(utterance.span.start)}</time> "
            f"<strong>{speakers[utterance.voice]}</strong>{unsure}"
            f"<p>{escape(words)}</p></li>"
        )
    if not rows:
        return "<p>Aucun passage transcrit.</p>"
    return '<ol class="transcript" role="list">' + "\n".join(rows) + "</ol>"


def render_report(meeting: StoredMeeting, minutes: str) -> str:
    """Include the saved minutes and attributed transcript as inert local content."""
    heading = escape(meeting.subject or title(minutes, meeting.identifier))
    when = meeting.started_at
    date = (
        f'<time datetime="{when.isoformat()}">{when:%d/%m/%Y à %H:%M %Z}</time> · '
        if when is not None else ""
    )
    lines = minutes.strip().splitlines()
    if lines and lines[0].lstrip().startswith("# "):
        lines = lines[1:]
    summary = as_html("\n".join(lines), links=False)
    if not summary:
        summary = "<p>Aucun compte rendu enregistré.</p>"
    return (
        '<!doctype html><html lang="fr"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; '
        "style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'\">"
        f"<title>{heading}</title><style>{_STYLE}</style></head>"
        f'<body><main><header><h1>{heading}</h1><p class="details">{date}'
        f"Durée · {_clock(meeting.duration)}</p></header>"
        '<nav aria-label="Dans ce document"><a href="#minutes">Compte rendu</a>'
        '<a href="#transcript">Transcription</a></nav>'
        f'<section aria-labelledby="minutes"><h2 id="minutes">Compte rendu</h2>{summary}'
        '</section><section aria-labelledby="transcript"><h2 id="transcript">Transcription</h2>'
        f"{_transcript(meeting)}</section></main></body></html>\n"
    )


def write_report(target: Path, meeting: StoredMeeting, minutes_folder: Path) -> None:
    """Write from saved results only. A transcript can be shared before it is written up."""
    try:
        minutes = (minutes_folder / f"{meeting.identifier}.md").read_text(encoding="utf-8")
    except FileNotFoundError:
        minutes = ""
    write_private_text(target, render_report(meeting, minutes))
