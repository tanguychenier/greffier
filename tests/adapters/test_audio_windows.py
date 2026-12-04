"""Exercise the Windows control path using real FFmpeg and synthetic inputs."""

from __future__ import annotations

import array
import json
import os
import shutil
import subprocess
import sys
import time
import wave
from itertools import pairwise
from pathlib import Path

import pytest

from greffier.adapters import audio_windows, dictation_ffmpeg
from greffier.adapters.audio_dshow import MEETING_CHANNELS

has_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="ffmpeg absent")


def _lavfi(hz: int) -> list[str]:
    return ["-re", "-f", "lavfi", "-i", f"sine=frequency={hz}:sample_rate=16000"]


def _wait_for_audio(path, *, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not path.exists() or path.stat().st_size < 4096:
        if time.monotonic() >= deadline:
            pytest.fail("FFmpeg did not produce audio")
        time.sleep(0.05)


def _frequency(channel: array.array, rate: int) -> float:
    rises = sum(left <= 0 < right for left, right in pairwise(channel))
    return rises * rate / len(channel)


@has_ffmpeg
def test_recording_outlives_the_starter_and_can_be_finalized_elsewhere(monkeypatch, tmp_path):
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path))
    arguments = [*_lavfi(440), *_lavfi(880), "-filter_complex", MEETING_CHANNELS,
                 "-map", "[meeting]", "-flush_packets", "1"]
    path = tmp_path / "meeting.wav"
    starter_code = """
import json
import sys
from pathlib import Path
from greffier.adapters import audio_ffmpeg
audio_ffmpeg.SYSTEM = 'Windows'
audio_ffmpeg.FfmpegRecorder._input = lambda _: json.loads(sys.argv[2])
print(audio_ffmpeg.FfmpegRecorder('USB mic', maximum_length=30, loopback='Stereo Mix')
      .start_recording(Path(sys.argv[1])))
"""
    starter = subprocess.run(
        [sys.executable, "-c", starter_code, str(path), json.dumps(arguments)],
        timeout=30, capture_output=True, check=True, text=True,
    )
    worker = int(starter.stdout.strip())
    try:
        assert audio_windows.process_alive(worker)
        assert audio_windows.process_alive(worker), "checking liveness must not terminate it"
        _wait_for_audio(path)
        command = [sys.executable, "-c",
                   "from greffier.adapters.audio_windows import stop; import sys; "
                   "stop(int(sys.argv[1]))", str(worker)]
        stoppers = [subprocess.Popen(command, stderr=subprocess.PIPE, text=True) for _ in range(2)]
        try:
            for stopper in stoppers:
                _, error = stopper.communicate(timeout=25)
                assert stopper.returncode == 0, error
        finally:
            for stopper in stoppers:
                if stopper.poll() is None:
                    stopper.kill()
                    stopper.wait()
        with wave.open(str(path), "rb") as captured:
            assert captured.getnchannels() == 2
            assert captured.getframerate() == 16_000
            assert 800 <= captured.getnframes() < 30 * 16_000
            samples = array.array("h", captured.readframes(16_000))
        if sys.byteorder != "little":
            samples.byteswap()
        assert _frequency(samples[::2], 16_000) == pytest.approx(440, abs=20)
        assert _frequency(samples[1::2], 16_000) == pytest.approx(880, abs=20)
        assert not list((tmp_path / "greffier/capture").iterdir())
    finally:
        if (tmp_path / "greffier/capture" / str(worker)).exists():
            audio_windows.stop(worker)


@has_ffmpeg
def test_dictation_closes_its_mono_wav_with_ffmpegs_quit_command(monkeypatch, tmp_path):
    monkeypatch.setattr(dictation_ffmpeg, "SYSTEM", "Windows")
    monkeypatch.setattr(dictation_ffmpeg, "_input", lambda _: [*_lavfi(550), "-flush_packets", "1"])
    sentence = dictation_ffmpeg.Dictation(maximum=30)
    path = tmp_path / "sentence.wav"
    sentence.start(path)
    try:
        _wait_for_audio(path)
    finally:
        saved = sentence.stop()
    assert saved == path
    with wave.open(str(path), "rb") as captured:
        assert (captured.getnchannels(), captured.getframerate()) == (1, 16_000)
        assert 800 <= captured.getnframes() < 30 * 16_000


def test_a_recording_does_not_overwrite_an_existing_windows_destination(tmp_path):
    path = tmp_path / "meeting.wav"
    path.write_bytes(b"existing audio")
    with pytest.raises(FileExistsError):
        audio_windows.start(["cannot be executed"], path)
    assert path.read_bytes() == b"existing audio"


def test_reading_process_liveness_works_without_signalling_it():
    assert audio_windows.process_alive(os.getpid())
    assert not audio_windows.process_alive(None)


def test_a_stop_can_be_retried_after_the_first_caller_collects_it(monkeypatch, tmp_path):
    monkeypatch.setattr(audio_windows, "_control_root", lambda: tmp_path)
    (tmp_path / "encoder-test").mkdir()
    registration = tmp_path / "41"
    registration.write_text("encoder-test", encoding="ascii")
    result = tmp_path / "encoder-test" / "result"
    result.write_text("0", encoding="ascii")
    read_text = Path.read_text

    def remove_once_the_reader_reaches_the_result(path, **options):
        if path == result:
            registration.unlink()
            shutil.rmtree(result.parent)
        return read_text(path, **options)

    monkeypatch.setattr(Path, "read_text", remove_once_the_reader_reaches_the_result)
    audio_windows.stop(41)
    assert not list(tmp_path.iterdir())


def test_a_failed_finalization_stays_failed_for_repeated_callers(monkeypatch, tmp_path):
    monkeypatch.setattr(audio_windows, "_control_root", lambda: tmp_path)
    child = tmp_path / "encoder-test"
    child.mkdir()
    (tmp_path / "41").write_text(child.name, encoding="ascii")
    (child / "result").write_text("1", encoding="ascii")
    for _ in range(2):
        with pytest.raises(RuntimeError, match="FFmpeg"):
            audio_windows.stop(41)


@pytest.mark.parametrize("winerror", [5, 32])
def test_stop_retries_native_windows_sharing_conflicts(monkeypatch, tmp_path, winerror):
    monkeypatch.setattr(audio_windows, "_control_root", lambda: tmp_path)
    control = tmp_path / "encoder-test"
    control.mkdir()
    registration = tmp_path / "41"
    registration.write_text(control.name, encoding="ascii")
    (control / "result").write_text("0", encoding="ascii")
    unlink = Path.unlink
    conflicts = [False, False]

    def temporarily_open_elsewhere(path, **options):
        if path == registration and conflicts:
            conflicts.pop()
            trouble = PermissionError("file still open by the other stopper")
            trouble.winerror = winerror
            raise trouble
        return unlink(path, **options)

    monkeypatch.setattr(Path, "unlink", temporarily_open_elsewhere)
    audio_windows.stop(41)
    assert not list(tmp_path.iterdir())


def test_stop_keeps_verified_result_if_windows_cannot_remove_registration(monkeypatch, tmp_path):
    monkeypatch.setattr(audio_windows, "_control_root", lambda: tmp_path)
    monkeypatch.setattr(audio_windows, "_SHARING_TIMEOUT", 0)
    control = tmp_path / "encoder-test"
    control.mkdir()
    registration = tmp_path / "41"
    registration.write_text(control.name, encoding="ascii")
    result = control / "result"
    result.write_text("0", encoding="ascii")

    def unavailable(*_args, **_kwargs):
        trouble = PermissionError("file still open by the other stopper")
        trouble.winerror = 5
        raise trouble

    monkeypatch.setattr(Path, "unlink", unavailable)
    audio_windows.stop(41)
    assert registration.read_text(encoding="ascii") == control.name
    assert result.read_text(encoding="ascii") == "0"


@pytest.mark.parametrize("found", [(), ("ffmpeg",), ("ffprobe",), ("ffmpeg", "ffprobe")])
def test_audio_requirements_check_each_tool_separately(monkeypatch, found):
    monkeypatch.setattr(shutil, "which", lambda tool: f"/bin/{tool}" if tool in found else None)
    assert audio_windows.missing_tools() == tuple(
        tool for tool in ("ffmpeg", "ffprobe") if tool not in found
    )


def test_packaged_help_and_dialog_offer_the_same_manual_steps():
    root = Path(__file__).resolve().parents[2]
    manual = (root / "tools/LISEZ-MOI-Windows.txt").read_text(encoding="utf-8")
    release = (root / ".github/workflows/release.yml").read_text(encoding="utf-8")
    help_text = audio_windows.setup_help(("ffprobe",))
    for instruction in (audio_windows.INSTALL_COMMAND, audio_windows.DOWNLOAD_PAGE,
                        "ffmpeg -version", "ffprobe -version"):
        assert instruction in manual and instruction in help_text
    assert "ffprobe.exe" in help_text
    assert "ffmpeg.exe" not in help_text
    assert r"Copy-Item tools\LISEZ-MOI-Windows.txt dist\Greffier\LISEZ-MOI.txt" in release
