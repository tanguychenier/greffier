"""The state machine of a recording.

One state file, read by every process. It survives a crash, which is the whole
reason it exists rather than a variable in memory.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

from greffier.domain.models import Phase
from greffier.domain.texts import short_voiceprint
from greffier.ports import outbound

_ASSEMBLING = "Assemblage de l'enregistrement…"


def _identifier(name: str, horodatage: datetime) -> str:
    """A readable, sortable file name: the date first."""
    stripped = unicodedata.normalize("NFD", name)
    without_accents = "".join(c for c in stripped if unicodedata.category(c) != "Mn")
    reduced = re.sub(r"[^a-zA-Z0-9]+", "-", without_accents).strip("-").lower()
    return f"{horodatage:%Y-%m-%d_%Hh%M}_{reduced or short_voiceprint(name)}"

def _kill_tree(pid: int) -> None:
    """Stops a process and its descendants."""
    import signal
    import subprocess

    try:
        children = subprocess.run(
            ["pgrep", "-P", str(pid)], capture_output=True, text=True, check=False
        ).stdout.split()
    except (OSError, subprocess.SubprocessError):
        children = []
    for child in children:
        _kill_tree(int(child))
    with contextlib.suppress(ProcessLookupError, PermissionError, OSError):
        os.kill(pid, signal.SIGTERM)

def _alive(pid: int | None) -> bool:
    if not pid:
        return False
    try:
        os.kill(pid, 0)
    except (ProcessLookupError, PermissionError, OSError):
        return False
    return True

@dataclass
class RecorderState:
    """What the interface needs to know, without computing anything."""

    phase: Phase = Phase.REST
    message: str = ""
    name: str = ""
    identifier: str = ""
    audio: Path | None = None
    start: datetime | None = None
    pid: int | None = None
    chunks: list[Path] = field(default_factory=list)
    events: list[str] = field(default_factory=list)
    suspended_at: datetime | None = None
    total_pause: float = 0.0
    ended_at: datetime | None = None
    previous_output: str = ""

    @property
    def seconds(self) -> float:
        """Time actually recorded, pauses deducted."""
        if self.start is None:
            return 0.0
        elapsed = (datetime.now(UTC) - self.start).total_seconds() - self.total_pause
        if self.suspended_at is not None:
            elapsed -= (datetime.now(UTC) - self.suspended_at).total_seconds()
        return max(0.0, elapsed)

@dataclass
class StateLog:
    """Publishes progress, but only for the meeting the state carries."""

    state: Recording
    identifier: str

    def publish(self, phase: str, message: str = "") -> None:
        try:
            current = self.state.read()
        except (OSError, ValueError):
            return
        if current.identifier and current.identifier != self.identifier:
            return
        self.state.publish(phase, message)

class Recording:
    """Starts, stops, and can say where things stand."""

    def __init__(
        self,
        audio_recorder: outbound.AudioRecorder,
        audio_folder: Path,
        state_file: Path,
        *, process_alive: Callable[[int | None], bool] | None = None,
    ) -> None:
        self.audio_recorder = audio_recorder
        self.audio_folder = audio_folder
        self.state_file = state_file
        self._process_alive = process_alive

    def _is_alive(self, pid: int | None) -> bool:
        return (self._process_alive or _alive)(pid)

    def _saved_state(self) -> RecorderState:
        if not self.state_file.exists():
            return RecorderState()
        try:
            content = json.loads(self.state_file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            return RecorderState()
        return RecorderState(
            phase=Phase(content.get("phase", Phase.REST.value)),
            message=content.get("message", ""),
            name=content.get("nom", ""),
            identifier=content.get("identifiant", ""),
            audio=Path(content["audio"]) if content.get("audio") else None,
            start=datetime.fromisoformat(content["debut"]) if content.get("debut") else None,
            pid=content.get("pid"),
            chunks=[Path(x) for x in content.get("morceaux", [])],
            events=list(content.get("evenements", [])),
            suspended_at=(
                datetime.fromisoformat(content["suspendu_le"])
                if content.get("suspendu_le") else None
            ),
            total_pause=float(content.get("pause_totale", 0.0)),
            ended_at=(
                datetime.fromisoformat(content["terminee_le"])
                if content.get("terminee_le") else None
            ),
            previous_output=content.get("sortie_precedente", ""),
        )

    def read(self) -> RecorderState:
        state = self._saved_state()
        if state.phase.in_progress and not self._is_alive(state.pid):
            was_recording = state.phase in (Phase.RECORDING, Phase.PAUSE)
            state.phase = Phase.FAILURE
            state.message = (
                "Enregistrement interrompu (redémarrage ?). L'audio est conservé."
                if was_recording
                else "Traitement interrompu (fermeture, veille ?). La "
                     "transcription est gardée : « Rédiger » reprend."
            )
        return state

    def write(self, state: RecorderState) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        content = {
            "phase": state.phase.value,
            "message": state.message,
            "nom": state.name,
            "identifiant": state.identifier,
            "audio": str(state.audio) if state.audio else "",
            "debut": state.start.isoformat() if state.start else "",
            "pid": state.pid,
            "morceaux": [str(x) for x in state.chunks],
            "evenements": state.events,
            "suspendu_le": state.suspended_at.isoformat() if state.suspended_at else "",
            "pause_totale": state.total_pause,
            "terminee_le": state.ended_at.isoformat() if state.ended_at else "",
            "sortie_precedente": state.previous_output,
        }
        temporary = self.state_file.with_suffix(".json.partiel")
        temporary.write_text(json.dumps(content, ensure_ascii=False), encoding="utf-8")
        temporary.replace(self.state_file)

    def publish(self, phase: str, message: str = "") -> None:
        """Serves as StateJournal: the processing chain publishes its phases here."""
        state = self.read()
        state.phase = Phase(phase)
        state.message = message
        state.pid = os.getpid()
        self.write(state)

    def pour(self, identifier: str) -> StateLog:
        """A log that writes **only** if the state carries this meeting.

        Without that, a processing run started during a recording published its own
        phases through to "done", the window concluded the meeting was over, and
        capture stopped. A whole meeting was lost that way.
        """
        return StateLog(self, identifier)

    def abandon(self) -> RecorderState:
        """Stops the processing under way. The audio is kept."""
        state = self.read()
        pid = state.pid
        if not state.phase.in_progress or not self._is_alive(pid) or pid is None:
            raise RuntimeError("Aucun traitement en cours.")
        _kill_tree(pid)
        state.phase = Phase.INTERRUPTED
        state.message = "Traitement interrompu. L'audio est conservé."
        state.pid = None
        self.write(state)
        return state

    def pause(self) -> RecorderState:
        """Suspends the recording without closing the meeting."""
        state = self.read()
        if state.phase is not Phase.RECORDING:
            raise RuntimeError("Aucun enregistrement en cours.")
        if state.pid is not None and self._is_alive(state.pid):
            self.audio_recorder.stop_recording(state.pid)
        state.phase = Phase.PAUSE
        state.pid = None
        state.message = "En pause. Ce qui a été capté est conservé."
        state.suspended_at = datetime.now(UTC)
        self.write(state)
        return state

    def resume(self) -> RecorderState:
        """Starts again after a pause, on one more chunk."""
        state = self.read()
        if state.phase is not Phase.PAUSE:
            raise RuntimeError("L'enregistrement n'est pas en pause.")
        following = self.audio_folder / f"{state.identifier}-{len(state.chunks) + 1:02d}.wav"
        state.pid = self.audio_recorder.start_recording(following)
        state.chunks.append(following)
        state.phase = Phase.RECORDING
        state.message = "Enregistrement en cours."
        if state.suspended_at is not None:
            state.total_pause += (datetime.now(UTC) - state.suspended_at).total_seconds()
            state.suspended_at = None
        self.write(state)
        return state

    def resume_(self, because: str) -> RecorderState:
        """Closes the current chunk and starts the next."""
        state = self.read()
        if state.phase is not Phase.RECORDING or state.audio is None:
            raise RuntimeError("Aucun enregistrement en cours.")
        if state.pid is not None and self._is_alive(state.pid):
            self.audio_recorder.stop_recording(state.pid)
        following = self.audio_folder / f"{state.identifier}-{len(state.chunks) + 1:02d}.wav"
        state.pid = self.audio_recorder.start_recording(following)
        state.chunks.append(following)
        state.events.append(because)
        state.message = because
        self.write(state)
        return state

    def report(self, warning: str) -> RecorderState:
        """Notes an observation about the hardware without touching capture."""
        state = self.read()
        state.events.append(warning)
        state.message = warning
        self.write(state)
        return state

    def start_recording(self, name: str = "reunion", previous_output: str = "") -> RecorderState:
        in_progress = self.read()
        if in_progress.phase is Phase.RECORDING:
            raise RuntimeError(
                f"Un enregistrement est déjà en cours depuis "
                f"{in_progress.seconds / 60:.0f} min. « greffier arreter » d'abord."
            )
        horodatage = datetime.now(UTC).astimezone()
        identifier = _identifier(name, horodatage)
        audio = self.audio_folder / f"{identifier}.wav"
        first = self.audio_folder / f"{identifier}-01.wav"
        pid = self.audio_recorder.start_recording(first)
        state = RecorderState(
            phase=Phase.RECORDING, name=name, identifier=identifier,
            audio=audio, start=datetime.now(UTC), pid=pid,
            chunks=[first],
            previous_output=previous_output,
            message="Enregistrement en cours.",
        )
        self.write(state)
        return state

    def stop_recording(self) -> RecorderState:
        state = self._saved_state()
        if state.audio is None:
            raise RuntimeError("Aucun enregistrement à arrêter.")
        retry = (state.phase is Phase.FINALISING and state.pid is None
                 and state.message == _ASSEMBLING)
        # Published before the wait, not after. Stopping the encoder cleanly
        # takes as long as it takes -- it has to close its own file, or the wav
        # is left without a header -- and up to fifteen seconds were measured.
        # Until this line moved, every reader of the state, the window first,
        # went on showing a meeting being recorded throughout: the click seemed
        # not to have been taken. A meeting ends when the button is pressed,
        # not when the encoder has caught up.
        state.phase = Phase.FINALISING
        if not retry:
            state.message = "Fin de la réunion, écriture du fichier…"
        state.ended_at = state.ended_at or datetime.now(UTC)
        self.write(state)
        if state.pid is not None and self._is_alive(state.pid):
            self.audio_recorder.stop_recording(state.pid)
        state.pid = None
        chunks = [m for m in (state.chunks or [state.audio]) if m is not None]
        useful_ones = [m for m in chunks if m.exists() and m.stat().st_size > 0]
        # A single chunk is renamed, so only its intended destination may remain.
        if (retry and not any(chunk.exists() for chunk in chunks) and state.audio not in chunks
                and state.audio.is_file() and state.audio.stat().st_size > 0):
            useful_ones = [state.audio]
        if not useful_ones:
            self.write(state)
            raise RuntimeError(
                f"{state.audio} est vide. Vérifie l'autorisation micro et le "
                "périphérique d'entrée."
            )
        if useful_ones != [state.audio]:
            state.message = _ASSEMBLING
            self.write(state)
            self.audio_recorder.wire_up(useful_ones, state.audio)
        # A retry must use the full WAV even if removing its source chunks is interrupted.
        state.message = (f"Enregistrement arrêté, {len(useful_ones)} morceaux recollés."
                         if len(useful_ones) > 1 else "Enregistrement arrêté.")
        state.chunks = [state.audio]
        try:
            self.write(state)
        except OSError as trouble:
            raise RuntimeError(
                f"L'enregistrement est conservé dans « {state.audio} ». "
                f"Impossible d'enregistrer son état : {trouble.strerror or trouble}"
            ) from trouble
        for chunk in chunks:
            if chunk != state.audio:
                try:
                    chunk.unlink(missing_ok=True)
                except OSError as trouble:
                    raise RuntimeError(
                        f"L'enregistrement est conservé dans « {state.audio} ». "
                        f"Impossible de supprimer « {chunk.name} » : {trouble.strerror or trouble}"
                    ) from trouble
        return state
