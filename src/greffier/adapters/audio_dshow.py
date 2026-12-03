"""Read DirectShow audio device names without opening an audio recording."""

from __future__ import annotations

import re
import subprocess
import time
from functools import lru_cache

from greffier.domain.devices import Device, Hardware

_AUDIO = re.compile(r'"(.+)"\s+\(audio\)\s*$')

# Downmix each device separately so the channel order is always mic, then loopback.
MEETING_CHANNELS = (
    "[0:a]aresample=16000:async=1,aformat=channel_layouts=mono[mic];"
    "[1:a]aresample=16000:async=1,aformat=channel_layouts=mono[loop];"
    "[mic][loop]join=inputs=2:channel_layout=stereo:map=0.0-FL|1.0-FR[meeting]"
)


def devices() -> tuple[str, ...]:
    try:
        found = subprocess.run(
            ["ffmpeg", "-hide_banner", "-list_devices", "true", "-f", "dshow", "-i", "dummy"],
            capture_output=True, encoding="utf-8", errors="replace", check=False, timeout=15,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.SubprocessError):
        return ()
    return tuple(match.group(1) for line in found.stderr.splitlines()
                 if (match := _AUDIO.search(line)))


def input_name(configured: str) -> str:
    if configured and configured != "default":
        return configured
    inputs = devices()
    if len(inputs) == 1:
        return inputs[0]
    if not inputs:
        raise RuntimeError("Aucune entrée audio DirectShow trouvée. Vérifie ffmpeg et ton micro.")
    raise RuntimeError(
        "Plusieurs entrées audio sont disponibles. Choisis leur nom dans « audio.entree » "
        "avant d'enregistrer."
    )


def meeting_inputs(microphone: str, loopback: str) -> list[str]:
    if not loopback:
        return ["-f", "dshow", "-i", f"audio={input_name(microphone)}", "-ac", "1"]
    if not microphone or microphone == "default":
        raise RuntimeError("Choisis le nom du micro dans « audio.entree » pour utiliser la boucle.")
    if microphone == loopback:
        raise RuntimeError("Le micro et la boucle audio Windows doivent être distincts.")
    inputs = devices()
    for selected in (microphone, loopback):
        if inputs.count(selected) != 1:
            raise RuntimeError(f"Entrée DirectShow absente ou ambiguë : « {selected} ».")
    return [
        "-thread_queue_size", "512", "-f", "dshow", "-i", f"audio={microphone}",
        "-thread_queue_size", "512", "-f", "dshow", "-i", f"audio={loopback}",
        "-filter_complex", MEETING_CHANNELS, "-map", "[meeting]",
    ]


@lru_cache(maxsize=1)
def _listed_for(_interval: int) -> tuple[str, ...]:
    return devices()


class DirectShowLister:
    """List selectable inputs without opening them or probing on each redraw."""

    def read(self) -> Hardware:
        names = _listed_for(int(time.monotonic() // 3))
        return Hardware(tuple(Device(name, f"dshow:{name}", entries=1)
                              for name in names if names.count(name) == 1))
