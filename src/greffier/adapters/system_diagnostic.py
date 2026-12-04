"""What the machine can do, and what it is missing."""

from __future__ import annotations

import json
import os
import platform
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from greffier.domain.recorder import (
    DISK_NEEDED_GB,
    Diagnostic,
    Reading,
    Recorder,
)

SYSTEM = platform.system()

def memory_gb() -> float:
    try:
        if SYSTEM == "Darwin":
            bytes_read = subprocess.run(["sysctl", "-n", "hw.memsize"],
                                    capture_output=True, text=True, check=False).stdout
            return int(bytes_read.strip()) / 1024**3
        if SYSTEM == "Linux":
            for line in Path("/proc/meminfo").read_text().splitlines():
                if line.startswith("MemTotal:"):
                    return int(line.split()[1]) / 1024**2
        if SYSTEM == "Windows":
            output = subprocess.run(
                ["wmic", "computersystem", "get", "TotalPhysicalMemory"],
                capture_output=True, text=True, check=False).stdout
            digits = [m for m in output.split() if m.isdigit()]
            if digits:
                return int(digits[0]) / 1024**3
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return 0.0

def sound_server_present() -> bool:
    """Whether the session has a sound server to hook into."""
    if os.environ.get("PULSE_SERVER"):
        return True
    execution = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
    return (Path(execution) / "pulse" / "native").exists()

def speedup() -> str:
    """The compute available for transcription.

    The driver is asked rather than the presence of `nvidia-smi`: a machine can
    carry the tool without a usable card, and a container the card without the
    tool.
    """
    if SYSTEM == "Darwin" and platform.machine() == "arm64":
        return "metal"
    from greffier.adapters import cuda

    return "cuda" if cuda.a_card_answers() else "processeur"

def recorder(data_folder: Path | None = None) -> Recorder:
    target = data_folder or Path.home()
    while not target.exists() and target.parent != target:
        target = target.parent
    try:
        free_space = shutil.disk_usage(target).free / 1024**3
    except OSError:
        free_space = 0.0
    return Recorder(
        system=SYSTEM,
        architecture=platform.machine(),
        memory_gb=round(memory_gb(), 1),
        free_disk_gb=round(free_space, 1),
        speedup=speedup(),
    )

def claude_installed() -> bool:
    return shutil.which("claude") is not None

def claude_version() -> str:
    if not claude_installed():
        return ""
    output = subprocess.run(["claude", "--version"], capture_output=True, text=True,
                            check=False, timeout=20).stdout
    return output.strip().split()[0] if output.strip() else ""

def claude_signed_in() -> bool:
    """Checks that the Claude Code session exists."""
    file = Path.home() / ".claude.json"
    if not file.exists():
        return False
    try:
        content = json.loads(file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return False
    return bool(content.get("oauthAccount") or content.get("userID"))

@dataclass(frozen=True)
class ClaudeAccount:
    """Who writes, as seen from the machine."""

    address: str
    organisation: str
    phrasing: str

    def __str__(self) -> str:
        chunks = [m for m in (self.address, self.organisation) if m]
        return " · ".join(chunks) if chunks else "session ouverte"

def claude_account() -> ClaudeAccount | None:
    """The signed-in Claude Code account, or None."""
    file = Path.home() / ".claude.json"
    try:
        content = json.loads(file.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError):
        return None
    count = content.get("oauthAccount") or {}
    if not (count or content.get("userID")):
        return None
    return ClaudeAccount(
        address=str(count.get("emailAddress") or ""),
        organisation=str(count.get("organizationName") or ""),
        phrasing=str(count.get("seatTier") or count.get("billingType") or ""),
    )

CLAUDE_INSTALL_COMMAND = {
    "Darwin": "curl -fsSL https://claude.ai/install.sh | bash",
    "Linux": "curl -fsSL https://claude.ai/install.sh | bash",
    "Windows": "irm https://claude.ai/install.ps1 | iex",
}

def outlook_present() -> bool:
    if SYSTEM != "Darwin":
        return False
    return Path("/Applications/Microsoft Outlook.app").exists()

def system_capture(loopback: str = "") -> Reading:
    """What it takes to record back what the speakers play."""
    if SYSTEM == "Darwin":
        output = subprocess.run(["system_profiler", "SPAudioDataType"],
                                capture_output=True, text=True, check=False).stdout
        present = "BlackHole" in output
        return Reading(
            name="Capture du son des autres participants",
            present=present,
            detail="BlackHole installé" if present else "BlackHole absent",
            remedy="brew install --cask blackhole-2ch && sudo killall coreaudiod",
        )
    if SYSTEM == "Linux":
        present = sound_server_present()
        return Reading(
            name="Capture du son des autres participants",
            present=present,
            detail="moniteur PipeWire/PulseAudio" if present else "aucun serveur de son",
            remedy="installe « pipewire-pulse » ou « pulseaudio »",
        )
    if loopback:
        from greffier.adapters.audio_dshow import devices

        detected = devices().count(loopback) == 1
        return Reading(
            name="Capture du son des autres participants",
            present=detected,
            detail=(f"entrée DirectShow « {loopback} » détectée, fais un essai d'enregistrement"
                    if detected else f"entrée DirectShow « {loopback} » absente ou ambiguë"),
            remedy="vérifie le nom de l'entrée configurée dans « audio.boucle »",
        )
    return Reading(
        name="Capture du son des autres participants",
        present=False,
        detail="aucune entrée de boucle déclarée, seul le micro sera enregistré",
        remedy="configure « audio.boucle » avec une entrée accessible à FFmpeg DirectShow",
    )

def mic_present() -> Reading:
    detail = ""
    present = False
    if SYSTEM == "Darwin":
        output = subprocess.run(["system_profiler", "SPAudioDataType"],
                                capture_output=True, text=True, check=False).stdout
        present = "Input" in output or "Micro" in output
        detail = "au moins une entrée audio détectée" if present else "aucune entrée audio"
    elif SYSTEM == "Linux":
        present = Path("/proc/asound/cards").exists() or sound_server_present()
        detail = "carte son détectée" if present else "aucune carte son"
    elif SYSTEM == "Windows":
        from greffier.adapters.audio_dshow import devices

        present = bool(devices())
        detail = "entrée audio DirectShow détectée" if present else "aucune entrée audio détectée"
    return Reading(name="Micro", present=present, detail=detail,
                   remedy="branche un micro ou un casque", is_blocking=True)

def models_present(data_folder: Path | None = None) -> Reading:
    """The models the chain loads, which no meeting starts without."""
    from greffier.adapters.model_files import missing, weight
    from greffier.locations import data_folder as where_

    folder = (data_folder or where_()) / "modeles"
    engine = "whisper.cpp" if SYSTEM == "Darwin" else "faster-whisper"
    absent = missing(folder, engine)
    if not absent:
        return Reading(name="Modèles", present=True,
                       detail="transcription, voix et diarisation en place")
    the_names = ", ".join(m.role for m in absent)
    return Reading(
        name="Modèles", present=False,
        detail=f"{len(absent)} manquant(s) : {the_names}, {weight(absent)} à télécharger",
        remedy="python3 tools/install.py",
        is_blocking=any(m.required for m in absent),
    )

def known_voices(data_folder: Path | None = None) -> Reading:
    """How many people the bank already recognises without being told."""
    from greffier.adapters.voice_bank_files import FileVoiceBank
    from greffier.locations import data_folder as where_

    folder = (data_folder or where_()) / "banque-de-voix"
    if not folder.exists():
        return Reading(name="Banque de voix", present=True,
                       detail="vide : les voix se nomment en réunion")
    try:
        known = FileVoiceBank(folder).people()
    except (OSError, ValueError) as trouble:
        return Reading(name="Banque de voix", present=False, detail=str(trouble),
                       remedy="vérifie les droits sur le dossier banque-de-voix")
    if not known:
        return Reading(name="Banque de voix", present=True,
                       detail="vide : les voix se nomment en réunion")
    return Reading(name="Banque de voix", present=True,
                   detail=f"{len(known)} personne(s) reconnue(s) sans rien dire")

def examine(data_folder: Path | None = None, *, loopback: str = "") -> Diagnostic:
    """Everything worth knowing before configuring the tool."""
    infos = recorder(data_folder)
    readings = [
        Reading(
            name="ffmpeg", present=shutil.which("ffmpeg") is not None,
            detail="enregistrement et conversion audio",
            remedy="brew install ffmpeg" if SYSTEM == "Darwin" else "installe ffmpeg",
            is_blocking=True,
        ),
        mic_present(),
        system_capture(loopback),
        Reading(
            name="Claude Code", present=claude_installed(),
            detail=claude_version() or "absent",
            remedy=CLAUDE_INSTALL_COMMAND.get(SYSTEM, ""),
        ),
        Reading(
            name="Session Claude", present=claude_signed_in(),
            detail="authentifiée" if claude_signed_in() else "jamais connectée",
            remedy="lance « claude » une fois et connecte-toi",
        ),
        Reading(
            name="Mémoire vive", present=infos.supports_large_model,
            detail=f"{infos.memory_gb:.0f} Go, modèle conseillé : {infos.advised_model}",
            remedy="un modèle plus petit sera utilisé, la transcription sera moins fine",
        ),
        Reading(
            name="Espace disque", present=infos.free_disk_gb >= DISK_NEEDED_GB,
            detail=(f"{infos.free_disk_gb:.0f} Go libres, "
                    f"{DISK_NEEDED_GB:.0f} Go nécessaires"),
            remedy="libère de la place avant de télécharger les modèles",
            is_blocking=True,
        ),
        models_present(data_folder),
        known_voices(data_folder),
    ]
    return Diagnostic(recorder=infos, readings=readings)
