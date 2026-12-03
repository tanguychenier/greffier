"""The Windows window should record the source the person selects."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from greffier import cli, wiring
from greffier.adapters import audio_windows, companions
from greffier.adapters.configuration import Audio, Config
from greffier.interface import window


def test_the_microphone_menu_excludes_loopback_and_keeps_the_configured_input(monkeypatch):
    monkeypatch.setattr(window.platform, "system", lambda: "Windows")
    screen = object.__new__(window.Window)
    screen.config = Config(audio=Audio(input="USB mic", loopback="Stereo Mix"))
    screen.says = lambda key: key
    screen._known_microphones = ()
    screen._listed_inputs = lambda: ["Built-in mic", "Stereo Mix", "USB mic"]
    selections = []
    screen.mic = SimpleNamespace(value=lambda: "", fill_menu=lambda *args: selections.append(args))

    screen._load_mics()

    choices, selected = selections[0]
    assert selected == "USB mic"
    assert {key for key, _ in choices if key} == {"Built-in mic", "USB mic"}


def test_start_uses_the_microphone_chosen_in_the_windows_window(monkeypatch):
    monkeypatch.setattr(window.platform, "system", lambda: "Windows")
    monkeypatch.setattr(audio_windows, "missing_tools", lambda: ())
    monkeypatch.setattr(cli, "_prepare_capture", lambda _config: "")
    monkeypatch.setattr(companions, "start_the_watch", lambda _folder: None)
    monkeypatch.setattr(companions, "start_the_live_thread", lambda _folder, _active: None)
    screen = object.__new__(window.Window)
    screen.config = Config(audio=Audio(input="Built-in mic", loopback="Stereo Mix"))
    screen.mic = SimpleNamespace(value=lambda: "USB mic")
    screen._the_disk_can_hold_a_meeting = lambda: True
    screen._probe_the_send = lambda: None
    captures = []

    def recorder(config):
        return SimpleNamespace(start_recording=lambda name, **_: captures.append(
            (name, config.audio.input, config.audio.loopback),
        ))

    monkeypatch.setattr(wiring, "recording", recorder)

    screen._start_recording()

    assert captures == [("reunion", "USB mic", "Stereo Mix")]


@pytest.mark.parametrize("choice", [False, True])
def test_recording_explains_a_missing_tool_and_copies_only_when_asked(monkeypatch, choice):
    monkeypatch.setattr(window.platform, "system", lambda: "Windows")
    monkeypatch.setattr(audio_windows, "missing_tools", lambda: ("ffprobe",))
    def ask(_title, message, *, default):
        assert "ffprobe.exe" in message and audio_windows.INSTALL_COMMAND in message
        assert default == "no"
        return choice

    monkeypatch.setattr(window.asking, "ask_yes_no", ask)
    screen = object.__new__(window.Window)
    copied = []
    screen.root = SimpleNamespace(clipboard_clear=copied.clear, clipboard_append=copied.append)
    monkeypatch.setattr(wiring, "recording", lambda _config: pytest.fail("must not record"))

    screen._start_recording()

    assert copied == ([audio_windows.INSTALL_COMMAND] if choice else [])


def test_dictation_remains_available_when_only_ffprobe_is_missing(monkeypatch):
    monkeypatch.setattr(window.platform, "system", lambda: "Windows")
    monkeypatch.setattr(audio_windows, "missing_tools", lambda: ("ffprobe",))
    screen = object.__new__(window.Window)
    screen._show_windows_audio_help = lambda: pytest.fail("dictation only needs ffmpeg")

    assert screen._audio_tools_ready(need_ffprobe=False)
