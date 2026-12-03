"""Recording and measuring sound, through ffmpeg."""

from __future__ import annotations

import platform
import re
import signal
import subprocess
import tempfile
from pathlib import Path

SYSTEM = platform.system()

DIGITAL_SILENCE = -120.0

_LEVEL = re.compile(r"RMS level dB: (-?[\d.]+|-inf)")

#: What may stand in for the microphone.
REPLAYABLE = frozenset({".wav", ".flac", ".mp3", ".m4a", ".ogg", ".opus", ".mp4", ".mkv", ".webm"})

#: The encoders this process started, by pid. The command and the window build
#: a recorder for the start and another for the stop, so the handle lives
#: here rather than on an instance: whoever stops an encoder started in this
#: process waits for it, and none is left a zombie or finalised while running
#: (a Popen collected with its process alive is a ResourceWarning). A stop
#: from another process has only the pid, and polls it.
_STARTED: dict[int, subprocess.Popen[bytes]] = {}


def replay_finished(pid: int) -> bool:
    """Poll the child through its owning handle and release it when it exits."""
    if SYSTEM == "Windows":
        from greffier.adapters.audio_windows import replay_finished as worker_finished

        return worker_finished(pid)
    encoder = _STARTED.get(pid)
    if encoder is not None and encoder.poll() is None:
        return False
    _STARTED.pop(pid, None)
    return True


class FfmpegRecorder:
    def __init__(self, device: str, maximum_length: int = 14_400, *, loopback: str = "") -> None:
        self.device = device
        self.maximum_length = maximum_length
        self.loopback = loopback

    def _input(self) -> list[str]:
        # A file in place of a device: the recording is played at its own
        # pace, and everything downstream (the chunks, the watch, the live
        # thread, the assistant) sees exactly what a microphone would have
        # given. It is how a meeting is replayed without holding one.
        if self.replays_a_file():
            return ["-re", "-i", self.device]
        if SYSTEM == "Darwin":
            return ["-f", "avfoundation", "-i", f":{self._avfoundation_index()}"]
        if SYSTEM == "Linux":
            return ["-f", "pulse", "-i", self.device]
        from greffier.adapters.audio_dshow import meeting_inputs

        return meeting_inputs(self.device, self.loopback)

    def replays_a_file(self) -> bool:
        """Whether the input names a recording rather than a device."""
        return Path(self.device).suffix.lower() in REPLAYABLE and Path(self.device).is_file()

    def _index_of(self, device: str) -> str:
        """The avfoundation index of a named input."""
        output = subprocess.run(
            ["ffmpeg", "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            capture_output=True, text=True, check=False,
        ).stderr
        audio = output.split("AVFoundation audio devices")[-1]
        for line in audio.splitlines():
            found = re.search(r"\[(\d+)\] (.+)$", line)
            if found and found.group(2).strip() == device:
                return found.group(1)
        raise RuntimeError(f"Périphérique « {device} » introuvable.")

    def _avfoundation_index(self) -> str:
        """The device's index in avfoundation's list."""
        output = subprocess.run(
            ["ffmpeg", "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
            capture_output=True, text=True, check=False,
        ).stderr
        audio = output.split("AVFoundation audio devices")[-1]
        for line in audio.splitlines():
            found = re.search(r"\[(\d+)\] (.+)$", line)
            if found and found.group(2).strip() == self.device:
                return found.group(1)
        raise RuntimeError(
            f"Périphérique « {self.device} » introuvable. "
            "Crée-le dans Configuration audio et MIDI, ou change « audio.entree »."
        )

    def start_recording(self, destination: Path) -> int:
        destination.parent.mkdir(parents=True, exist_ok=True)
        globals_ = ["-hide_banner", "-loglevel", "error"]
        arguments = [*self._input(), "-t", str(self.maximum_length),
                     "-ar", "16000", "-c:a", "pcm_s16le", str(destination)]
        if SYSTEM == "Windows":
            from greffier.adapters.audio_windows import start

            return start([*globals_, "-n", *arguments], destination)
        process = subprocess.Popen(
            ["ffmpeg", *globals_, "-nostdin", *arguments],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
        _STARTED[process.pid] = process
        return process.pid

    def stop_recording(self, process_id: int) -> None:
        """Give FFmpeg time to finalize the WAV before reading it."""
        if SYSTEM == "Windows":
            from greffier.adapters.audio_windows import stop

            stop(process_id)
            return
        import os
        import time

        started = _STARTED.pop(process_id, None)
        try:
            os.kill(process_id, signal.SIGINT)
        except ProcessLookupError:
            return
        if started is not None:
            try:
                started.wait(timeout=15)
            except subprocess.TimeoutExpired:
                started.kill()
                started.wait()
            return
        for _ in range(60):
            time.sleep(0.25)
            try:
                os.kill(process_id, 0)
            except ProcessLookupError:
                return
        os.kill(process_id, signal.SIGKILL)

    def prepare_transcript(self, audio: Path, destination: Path) -> Path:
        """Normalises each channel, then mixes them."""
        channels = self._channels(audio) or 1
        if channels == 1:
            filter_ = "loudnorm=I=-20:TP=-1.5:LRA=11"
        else:
            parts = "".join(
                f"[0:a]pan=mono|c0=c{i},loudnorm=I=-20:TP=-1.5:LRA=11[c{i}];"
                for i in range(channels)
            )
            entries = "".join(f"[c{i}]" for i in range(channels))
            filter_ = f"{parts}{entries}amix=inputs={channels}:normalize=0,loudnorm=I=-20:TP=-1.5"
        destination.parent.mkdir(parents=True, exist_ok=True)
        flag = "-filter_complex" if channels > 1 else "-af"
        done = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(audio),
             flag, filter_, "-ar", "16000", "-ac", "1", "-c:a", "pcm_s16le",
             str(destination)],
            capture_output=True, text=True, check=False,
        )
        if done.returncode != 0 or not destination.exists():
            return audio
        return destination

    def wire_up(self, chunks: list[Path], destination: Path) -> Path:
        """Stitches the chunks, making the channel counts uniform."""
        present_line = [m for m in chunks if m.exists() and m.stat().st_size > 0]
        if not present_line:
            raise RuntimeError("aucun morceau exploitable à recoller")
        if len(present_line) == 1:
            if present_line[0] != destination:
                destination.parent.mkdir(parents=True, exist_ok=True)
                present_line[0].replace(destination)
            return destination

        channels = min((self._channels(m) for m in present_line), default=1) or 1
        with tempfile.TemporaryDirectory() as folder:
            atelier = Path(folder)
            uniform: list[Path] = []
            for rank, chunk in enumerate(present_line):
                if self._channels(chunk) == channels:
                    uniform.append(chunk)
                    continue
                converted = atelier / f"{rank:02d}.wav"
                self._run_chain(
                    ["-i", str(chunk), "-ac", str(channels), "-ar", "16000",
                     "-c:a", "pcm_s16le", str(converted)],
                    "conversion d'un morceau impossible",
                )
                uniform.append(converted)

            listing = atelier / "morceaux.txt"
            listing.write_text(
                "".join(f"file '{m.resolve()}'\n" for m in uniform), encoding="utf-8"
            )
            destination.parent.mkdir(parents=True, exist_ok=True)
            # A move from the system temp volume can copy a partial WAV to the final name.
            with tempfile.TemporaryDirectory(dir=destination.parent) as publication:
                stitched_one = Path(publication) / "recolle.wav"
                self._run_chain(
                    ["-f", "concat", "-safe", "0", "-i", str(listing), "-c", "copy",
                     str(stitched_one)],
                    "recollage impossible",
                )
                stitched_one.replace(destination)
        return destination

    def _run_chain(self, arguments: list[str], failure: str) -> None:
        done = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *arguments],
            capture_output=True, text=True, check=False,
        )
        if done.returncode != 0:
            latest = (done.stderr or done.stdout).strip().splitlines()
            raise RuntimeError(failure + (f" : {latest[-1]}" if latest else ""))

    def _channels(self, audio: Path) -> int:
        done = subprocess.run(
            ["ffprobe", "-v", "error", "-select_streams", "a:0",
             "-show_entries", "stream=channels", "-of", "csv=p=0", str(audio)],
            capture_output=True, text=True, check=False,
        )
        try:
            return int(done.stdout.strip().split(",")[0])
        except (ValueError, IndexError):
            return 0

    def try_it(self, device: str, seconds: float = 1.5) -> float:
        """Listens briefly to an input and returns its level."""
        try:
            if SYSTEM == "Darwin":
                arguments = ["-f", "avfoundation", "-i", f":{self._index_of(device)}"]
            elif SYSTEM == "Windows":
                from greffier.adapters.audio_dshow import meeting_inputs

                arguments = meeting_inputs(device, "")
            else:
                return 0.0
        except RuntimeError:
            return DIGITAL_SILENCE
        with tempfile.TemporaryDirectory() as folder:
            trial = Path(folder) / "essai.wav"
            try:
                done = subprocess.run(
                    ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *arguments,
                     "-t", str(seconds), "-ar", "16000", str(trial)],
                    capture_output=True, text=True, check=False, timeout=seconds + 5,
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            except (OSError, subprocess.TimeoutExpired):
                return DIGITAL_SILENCE
            if done.returncode != 0 or not trial.exists():
                return DIGITAL_SILENCE
            measures = self.levels(trial)
        return max(measures) if measures else DIGITAL_SILENCE

    def levels(self, audio: Path) -> list[float]:
        """RMS level of each channel, in dB."""
        output = subprocess.run(
            ["ffmpeg", "-hide_banner", "-nostats", "-v", "info", "-i", str(audio),
             "-af", "astats=measure_overall=none:measure_perchannel=RMS_level",
             "-f", "null", "-"],
            capture_output=True, text=True, check=False,
        ).stderr
        return [
            DIGITAL_SILENCE if value == "-inf" else max(float(value), DIGITAL_SILENCE)
            for value in _LEVEL.findall(output)
        ]

def why_unreadable(audio: Path) -> str:
    """Why this file cannot be a recording, in French, or "" if it can.

    Asked **before** anything heavy starts. A file that is not sound gave an
    `av.error.InvalidDataError` and a page of Python traceback -- after twenty
    seconds spent loading the models, since the chain only met the file once
    everything else was in memory. Reading a header costs milliseconds.
    """
    import soundfile

    if not audio.exists():
        return f"{audio.name} n'existe pas."
    try:
        if audio.stat().st_size == 0:
            return f"{audio.name} est vide."
    except OSError as trouble:
        return f"{audio.name} est illisible : {trouble.strerror or trouble}."
    try:
        details = soundfile.info(str(audio))
    except (RuntimeError, OSError):
        return (
            f"{audio.name} n'est pas un enregistrement lisible : son en-tête ne "
            "dit pas de quel son il s'agit. Le fichier est peut-être incomplet, "
            "ou ce n'est pas un fichier audio."
        )
    if details.frames <= 0:
        return f"{audio.name} ne contient aucun son."
    return ""
