"""A meeting's master file: everything known about it, in one place."""

from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path
from typing import Any

from greffier.domain.meeting import Join, StoredMeeting, held_on
from greffier.domain.models import Source, Span, SpeakerTurn, Utterance

FORMAT = 2

class FileStore:
    """Files and reads back the master files, one per meeting."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def _path(self, identifier: str) -> Path:
        return self.folder / f"{identifier}.json"

    def record(self, meeting: StoredMeeting) -> Path:
        self.folder.mkdir(parents=True, exist_ok=True)
        content = {
            "format": FORMAT,
            "identifiant": meeting.identifier,
            "audio": str(meeting.audio),
            "traitee_le": meeting.processed_at.isoformat(),
            "sujet": meeting.subject,
            "commencee_le": meeting.started_at.isoformat() if meeting.started_at else "",
            "terminee_le": meeting.ended_at.isoformat() if meeting.ended_at else "",
            "duree": meeting.duration,
            "noms": meeting.names,
            "propositions": meeting.propositions,
            "avertissements": meeting.warnings,
            "evenements_materiel": meeting.hardware_events,
            "prise_unique": meeting.one_take,
            "couverture": round(meeting.coverage, 4),
            "tours": [
                {"debut": t.span.start, "fin": t.span.end,
                 "voix": t.voice, "source": t.source.value}
                for t in meeting.turns
            ],
            "repliques": [
                {"debut": r.span.start, "fin": r.span.end,
                 "texte": r.text, "voix": r.voice, "source": r.source.value}
                # Absent rather than null where the engine said nothing: a file
                # written before this reads back exactly as it did, and « not
                # judged » stays distinct from « judged and poor ».
                | ({} if r.confidence is None else {"confiance": r.confidence})
                for r in meeting.utterances
            ],
            "fusions": [
                {"absorbee": f.absorbed, "gardee": f.kept,
                 "tours": list(f.turns), "repliques": list(f.utterances),
                 "nom": f.name, "proposition": f.proposition}
                for f in meeting.joins
            ],
        }
        path = self._path(meeting.identifier)
        temporary = path.with_suffix(".json.partiel")
        temporary.write_text(
            json.dumps(content, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        temporary.replace(path)
        return path

    def read(self, identifier: str) -> StoredMeeting:
        path = self._path(identifier)
        if not path.exists():
            raise FileNotFoundError(
                f"Réunion « {identifier} » inconnue. « greffier reunions » les liste."
            )
        content = json.loads(path.read_text(encoding="utf-8"))
        try:
            return self._decode(content, path)
        except (AttributeError, KeyError, OverflowError, TypeError) as trouble:
            raise ValueError(f"La réunion « {identifier} » est illisible.") from trouble

    def _decode(self, content: dict[str, Any], path: Path) -> StoredMeeting:
        if content.get("format", 0) > FORMAT:
            raise ValueError(
                f"{path} vient d'une version plus récente de Greffier (format "
                f"{content['format']}, connu jusqu'à {FORMAT})."
            )
        subject = content.get("sujet", "")
        names = content.get("noms", {})
        if not isinstance(subject, str) or not isinstance(names, dict):
            raise ValueError(f"Le titre ou les noms de la réunion « {path.stem} » sont illisibles.")
        return StoredMeeting(
            identifier=content["identifiant"],
            audio=Path(content["audio"]),
            processed_at=datetime.fromisoformat(content["traitee_le"]),
            subject=subject,
            started_at=(
                datetime.fromisoformat(content["commencee_le"])
                if content.get("commencee_le") else None
            ),
            ended_at=(
                datetime.fromisoformat(content["terminee_le"])
                if content.get("terminee_le") else None
            ),
            duration=content["duree"],
            names=names,
            propositions=content.get("propositions", {}),
            warnings=content.get("avertissements", []),
            hardware_events=content.get("evenements_materiel", []),
            one_take=bool(content.get("prise_unique", False)),
            joins=[
                Join(
                    absorbed=str(f.get("absorbee", "")),
                    kept=str(f.get("gardee", "")),
                    turns=tuple(int(x) for x in f.get("tours", [])),
                    utterances=tuple(int(x) for x in f.get("repliques", [])),
                    name=f.get("nom") or None,
                    proposition=f.get("proposition") or None,
                )
                for f in content.get("fusions", [])
                if isinstance(f, dict) and f.get("absorbee") and f.get("gardee")
            ],
            turns=[
                SpeakerTurn(Span(t["debut"], t["fin"]), t["voix"],
                             Source(t.get("source", "inconnue")))
                for t in content.get("tours", [])
            ],
            utterances=[_utterance(r) for r in content.get("repliques", [])],
        )

    def list_(self) -> list[str]:
        """The meetings, most recently **held** first."""
        if not self.folder.exists():
            return []

        def recency(file: Path) -> tuple[int, tuple[int, ...], float]:
            held = held_on(file.stem)
            if held is None:
                try:
                    modified = file.stat().st_mtime
                except FileNotFoundError:
                    modified = 0.0
                return (0, (0, 0, 0, 0, 0), modified)
            return (1, held, 0.0)

        return [f.stem for f in sorted(self.folder.glob("*.json"),
                                       key=recency, reverse=True)]

    def delete(self, identifier: str) -> bool:
        """Forgets the master file. False when there was none."""
        path = self._path(identifier)
        if not path.exists():
            return False
        path.unlink()
        return True

    def latest(self) -> StoredMeeting | None:
        identifiers = self.list_()
        return self.read(identifiers[0]) if identifiers else None


def _utterance(content: dict[str, Any]) -> Utterance:
    span = Span(content["debut"], content["fin"])
    text = content["texte"]
    voice = content.get("voix")
    if (not isinstance(text, str) or (voice is not None and not isinstance(voice, str))
            or not math.isfinite(span.start) or not math.isfinite(span.end)):
        raise ValueError("Un passage de la transcription est illisible.")
    return Utterance(span, text, voice, Source(content.get("source", "inconnue")),
                     confidence=content.get("confiance"))
