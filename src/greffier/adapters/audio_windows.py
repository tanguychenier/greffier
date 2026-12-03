"""Keep the encoder's standard input open across Windows CLI invocations."""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from pathlib import Path

from greffier.locations import data_folder

WORKER_SWITCH = "--audio-worker"
INSTALL_COMMAND = "winget install --id Gyan.FFmpeg --exact --source winget"
DOWNLOAD_PAGE = "https://ffmpeg.org/download.html#build-windows"
_START_TIMEOUT = 15.0
_FINISH_TIMEOUT = 15.0
_POLL_SECONDS = 0.05
_SHARING_TIMEOUT = 1.0
_WORKERS: dict[int, subprocess.Popen[bytes]] = {}


def missing_tools() -> tuple[str, ...]:
    """The external commands needed to record and inspect audio on Windows."""
    return tuple(tool for tool in ("ffmpeg", "ffprobe") if shutil.which(tool) is None)


def setup_help(missing: tuple[str, ...]) -> str:
    names = ", ".join(f"{name}.exe" for name in missing)
    return (
        f"Outils audio introuvables dans le PATH : {names}.\n\n"
        "Ouvrez PowerShell et lancez cette commande si WinGet est disponible :\n\n"
        f"{INSTALL_COMMAND}\n\n"
        "Sinon, choisissez un paquet Windows contenant les deux outils ici :\n"
        f"{DOWNLOAD_PAGE}\n"
        "Les étapes figurent dans LISEZ-MOI.txt, à côté de Greffier.exe.\n\n"
        "Après installation, vérifiez « ffmpeg -version » et « ffprobe -version » "
        "dans un nouveau PowerShell, puis relancez Greffier."
    )


def _control_root() -> Path:
    return data_folder("Windows") / "capture"


def _after_shared_access[T](operation: Callable[[], T]) -> T:
    """Win32 can deny a file operation while another stopper closes its handle."""
    deadline = time.monotonic() + _SHARING_TIMEOUT
    while True:
        try:
            return operation()
        except PermissionError as trouble:
            if getattr(trouble, "winerror", None) not in (5, 32, 33):
                raise
            if time.monotonic() >= deadline:
                raise
            time.sleep(_POLL_SECONDS)


def process_alive(pid: int | None) -> bool:
    """A signal of zero terminates a process on Windows. Wait on a read-only handle."""
    if pid is None or pid <= 0:
        return False
    if sys.platform != "win32":
        try:
            os.kill(pid, 0)
        except OSError:
            return False
        return True

    import ctypes
    from ctypes import wintypes

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel.OpenProcess.restype = wintypes.HANDLE
    kernel.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    kernel.WaitForSingleObject.restype = wintypes.DWORD
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = kernel.OpenProcess(0x00100000, False, pid)  # SYNCHRONIZE
    if not handle:
        return False
    try:
        return kernel.WaitForSingleObject(handle, 0) == 258  # WAIT_TIMEOUT
    finally:
        kernel.CloseHandle(handle)


def finish_encoder(encoder: subprocess.Popen[bytes], timeout: float = _FINISH_TIMEOUT) -> int:
    """The FFmpeg quit command writes and closes the WAV before exiting."""
    if encoder.poll() is None and encoder.stdin is not None:
        with contextlib.suppress(BrokenPipeError):
            encoder.stdin.write(b"q\n")
            encoder.stdin.flush()
        with contextlib.suppress(BrokenPipeError):
            encoder.stdin.close()
    try:
        return encoder.wait(timeout=timeout)
    except subprocess.TimeoutExpired as stalled:
        encoder.kill()
        encoder.wait()
        raise RuntimeError("FFmpeg n'a pas terminé l'écriture audio à temps.") from stalled


def run_worker(control: Path, destination: Path, arguments: list[str]) -> int:
    """Own the encoder and serve one quit request, including from another invocation."""
    result = 1
    try:
        with subprocess.Popen(
            ["ffmpeg", *arguments], stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        ) as encoder:
            try:
                while encoder.poll() is None:
                    if (control / "stop").exists():
                        result = finish_encoder(encoder)
                        break
                    if destination.exists() and not (control / "ready").exists():
                        (control / "ready").touch()
                    time.sleep(_POLL_SECONDS)
                else:
                    result = encoder.wait()
            finally:
                if encoder.poll() is None:
                    encoder.kill()
    except (OSError, RuntimeError):
        pass
    finally:
        (control / "result.tmp").write_text(str(result), encoding="ascii")
        (control / "result.tmp").replace(control / "result")
    return result


def start(arguments: list[str], destination: Path) -> int:
    if destination.exists():
        raise FileExistsError(f"Le fichier audio « {destination.name} » existe déjà.")
    root = _control_root()
    root.mkdir(parents=True, exist_ok=True)
    control = Path(tempfile.mkdtemp(prefix="encoder-", dir=root))
    for pid, stopped in tuple(_WORKERS.items()):
        if stopped.poll() is not None:
            _WORKERS.pop(pid)
    try:
        worker = subprocess.Popen(
            [sys.executable, "-m", "greffier", WORKER_SWITCH, str(control),
             str(destination.resolve()), *arguments],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except OSError:
        shutil.rmtree(control)
        raise

    registration = root / str(worker.pid)
    try:
        registration.write_text(control.name, encoding="ascii")
        deadline = time.monotonic() + _START_TIMEOUT
        while worker.poll() is None and time.monotonic() < deadline:
            if (control / "ready").exists():
                _WORKERS[worker.pid] = worker
                return worker.pid
            time.sleep(_POLL_SECONDS)
        raise RuntimeError(
            "FFmpeg n'a pas ouvert l'enregistrement. Vérifie les entrées DirectShow et ffmpeg."
        )
    except (OSError, RuntimeError):
        if worker.poll() is None:
            with contextlib.suppress(OSError):
                (control / "stop").touch()
            try:
                worker.wait(timeout=_FINISH_TIMEOUT + 1)
            except subprocess.TimeoutExpired:
                worker.kill()
                worker.wait()
        registration.unlink(missing_ok=True)
        shutil.rmtree(control)
        raise


def replay_finished(pid: int) -> bool:
    """A naturally completed replay still has a recording result to collect."""
    worker = _WORKERS.get(pid)
    if worker is not None and worker.poll() is None:
        return False
    _WORKERS.pop(pid, None)
    stop(pid)
    return True


def stop(pid: int) -> None:
    root = _control_root()
    registration = root / str(pid)
    try:
        name = _after_shared_access(lambda: registration.read_text(encoding="ascii"))
    except FileNotFoundError:
        # A listener can have removed the registration just as its worker exits.
        deadline = time.monotonic() + 1
        while process_alive(pid):
            if time.monotonic() >= deadline:
                raise RuntimeError("Commande d'arrêt de l'enregistrement introuvable.") from None
            time.sleep(_POLL_SECONDS)
        return
    control = root / name
    if Path(name).name != name or not name.startswith("encoder-"):
        raise RuntimeError("Commande d'arrêt de cet enregistrement Windows invalide.")
    result = control / "result"
    try:
        if not _after_shared_access(result.exists):
            _after_shared_access((control / "stop").touch)
            deadline = time.monotonic() + _FINISH_TIMEOUT + 1
            while not _after_shared_access(result.exists):
                if not _after_shared_access(registration.exists):
                    return
                if time.monotonic() >= deadline or not process_alive(pid):
                    break
                time.sleep(_POLL_SECONDS)
        status = _after_shared_access(lambda: result.read_text(encoding="ascii"))
    except FileNotFoundError:
        if not _after_shared_access(registration.exists):
            return  # Another caller collected a successful result first.
        raise RuntimeError("Impossible de confirmer la fin de l'écriture audio.") from None

    worker = _WORKERS.pop(pid, None)
    if worker is not None:
        worker.wait(timeout=2)
    if status != "0":
        raise RuntimeError("FFmpeg n'a pas terminé l'écriture du fichier audio correctement.")

    def remove_control_files() -> None:
        registration.unlink(missing_ok=True)
        shutil.rmtree(control)

    # A verified success is still valid if Windows keeps these files open.
    with contextlib.suppress(OSError):
        _after_shared_access(remove_control_files)
