"""Windows inputs must come from audio devices rather than a fictitious default."""

from __future__ import annotations

import subprocess
from types import SimpleNamespace

import pytest

from greffier.adapters import audio_dshow, audio_ffmpeg, dictation_ffmpeg, system_diagnostic


@pytest.fixture
def listed(monkeypatch):
    output = ('[dshow @ abc] "Webcam" (video)\n'
              '[dshow @ abc] "Microphone (USB)" (audio)\n'
              '[dshow @ abc] Alternative name "@device_cm_{audio}"\n')
    monkeypatch.setattr(audio_dshow.subprocess, "run", lambda *_a, **_kw:
                        SimpleNamespace(stderr=output, returncode=1))


@pytest.mark.usefixtures("listed")
def test_video_and_alternative_names_do_not_become_microphones():
    assert audio_dshow.devices() == ("Microphone (USB)",)


@pytest.mark.usefixtures("listed")
@pytest.mark.parametrize("configured", ["", "default"])
def test_an_unambiguous_input_replaces_the_fictitious_default(configured):
    assert audio_dshow.input_name(configured) == "Microphone (USB)"


def test_a_configured_name_is_not_changed_or_probed(monkeypatch):
    monkeypatch.setattr(audio_dshow, "devices", lambda: pytest.fail("unexpected probe"))
    assert audio_dshow.input_name("CABLE Output") == "CABLE Output"


@pytest.mark.parametrize("inputs", [(), ("USB", "Built-in"), ("USB", "USB")])
def test_absent_or_ambiguous_inputs_are_refused(monkeypatch, inputs):
    monkeypatch.setattr(audio_dshow, "devices", lambda: inputs)
    with pytest.raises(RuntimeError):
        audio_dshow.input_name("default")


@pytest.mark.parametrize("trouble", [FileNotFoundError(), subprocess.TimeoutExpired("ffmpeg", 15)])
def test_a_failed_probe_does_not_invent_an_input(monkeypatch, trouble):
    def fail(*_args, **_kwargs):
        raise trouble
    monkeypatch.setattr(audio_dshow.subprocess, "run", fail)
    assert audio_dshow.devices() == ()


@pytest.mark.usefixtures("listed")
def test_recording_and_dictation_use_the_same_real_input(monkeypatch):
    monkeypatch.setattr(audio_ffmpeg, "SYSTEM", "Windows")
    monkeypatch.setattr(dictation_ffmpeg, "SYSTEM", "Windows")
    expected = ["-f", "dshow", "-i", "audio=Microphone (USB)"]
    assert audio_ffmpeg.FfmpegRecorder("default")._input() == [*expected, "-ac", "1"]
    assert dictation_ffmpeg._input("") == expected


def test_loopback_opens_two_inputs_and_does_not_change_dictation(monkeypatch):
    monkeypatch.setattr(audio_ffmpeg, "SYSTEM", "Windows")
    monkeypatch.setattr(dictation_ffmpeg, "SYSTEM", "Windows")
    monkeypatch.setattr(audio_dshow, "devices", lambda: ("Stereo Mix", "Microphone (USB)"))
    recorder = audio_ffmpeg.FfmpegRecorder("Microphone (USB)", loopback="Stereo Mix")
    args = recorder._input()
    assert [args[index + 1] for index, value in enumerate(args) if value == "-i"] == [
        "audio=Microphone (USB)", "audio=Stereo Mix",
    ]
    assert args[-2:] == ["-map", "[meeting]"]
    assert dictation_ffmpeg._input("Microphone (USB)") == [
        "-f", "dshow", "-i", "audio=Microphone (USB)",
    ]


@pytest.mark.parametrize(("microphone", "loopback", "listed", "message"), [
    ("default", "Stereo Mix", ("Stereo Mix",), "audio.entree"),
    ("Stereo Mix", "Stereo Mix", ("Stereo Mix",), "distincts"),
    ("Mic", "Stereo Mix", ("Mic",), "Stereo Mix"),
    ("Mic", "Stereo Mix", ("Mic", "Mic", "Stereo Mix"), "Mic"),
])
def test_missing_or_ambiguous_loopback_configuration_is_refused(
    monkeypatch, microphone, loopback, listed, message,
):
    monkeypatch.setattr(audio_dshow, "devices", lambda: listed)
    with pytest.raises(RuntimeError, match=message):
        audio_dshow.meeting_inputs(microphone, loopback)


def test_loopback_setting_is_saved_and_wired(monkeypatch, tmp_path):
    from greffier.adapters.configuration import Config, save_settings
    from greffier.wiring import _audio_recorder

    monkeypatch.setenv("GREFFIER_AUDIO__BOUCLE", "Mixage stéréo")
    config = Config()
    path = save_settings(config, tmp_path)
    monkeypatch.delenv("GREFFIER_AUDIO__BOUCLE")
    assert _audio_recorder(Config.load(path)).loopback == "Mixage stéréo"


@pytest.mark.parametrize("inputs", [(), ("USB",)])
def test_the_microphone_diagnostic_uses_detected_inputs(monkeypatch, inputs):
    monkeypatch.setattr(system_diagnostic, "SYSTEM", "Windows")
    monkeypatch.setattr(audio_dshow, "devices", lambda: inputs)
    assert system_diagnostic.mic_present().present == bool(inputs)


def test_native_wasapi_is_not_claimed_as_a_verified_directshow_loopback(monkeypatch):
    monkeypatch.setattr(system_diagnostic, "SYSTEM", "Windows")
    reading = system_diagnostic.system_capture()
    assert not reading.present
    assert not reading.is_blocking
    assert "DirectShow" in reading.remedy


@pytest.mark.parametrize("inputs", [(), ("Stereo Mix",), ("Stereo Mix", "Stereo Mix")])
def test_the_loopback_diagnostic_only_checks_a_unique_device(monkeypatch, inputs):
    monkeypatch.setattr(system_diagnostic, "SYSTEM", "Windows")
    monkeypatch.setattr(audio_dshow, "devices", lambda: inputs)
    reading = system_diagnostic.system_capture("Stereo Mix")
    assert reading.present == (inputs == ("Stereo Mix",))
    assert not reading.is_blocking
