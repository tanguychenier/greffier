"""What the installer decides, checked for all three systems.

Nobody has a Mac, a Linux machine and a Windows machine to hand. These tests
force the detected system and check what the installer deduces from it: paths,
package manager, autostart file. They therefore run everywhere and cover
Windows from a Mac.

The installer is a standalone script, since it has to work before the package
is installed, hence the import by path rather than by module name.
"""

import importlib.util
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import ClassVar

import pytest

RACINE = Path(__file__).resolve().parents[2]


def load_the_installer():
    specification = importlib.util.spec_from_file_location(
        "installeur", RACINE / "tools" / "install.py"
    )
    module = importlib.util.module_from_spec(specification)
    specification.loader.exec_module(module)
    return module


@pytest.fixture
def the_installer():
    return load_the_installer()


@pytest.fixture
def under(the_installer, monkeypatch):
    """Makes the installer believe it is running on the system asked for."""

    def switch(system, **variables):
        monkeypatch.setattr(the_installer, "SYSTEM", system)
        for key, value in variables.items():
            monkeypatch.setenv(key, value)
        return the_installer

    return switch


class TestWhereThingsLive:
    def test_linux_follows_the_xdg_conventions(self, under, tmp_path):
        module = under("Linux", XDG_CONFIG_HOME=str(tmp_path / "config"))
        assert module.config_folder() == tmp_path / "config" / "greffier"

    def test_macos_uses_application_support(self, under, monkeypatch, tmp_path):
        """Not XDG: the hidden folders of an account are watched by the machine's
        guards, which asked for permission again on every access.
        """
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
        monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
        module = under("Darwin")
        expected = tmp_path / "Library/Application Support/Greffier"
        assert module.config_folder() == expected
        assert module.data_folder() == expected

    def test_the_installer_and_the_application_say_the_same_thing(
        self, under, monkeypatch, tmp_path
    ):
        """One definition of the locations: otherwise the installer looks for the models
        where the application does not put them, and downloads them again.
        """
        from greffier import locations

        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
        module = under("Darwin")
        assert module.data_folder() == locations.data_folder("Darwin")

    def test_windows_uses_appdata(self, under, tmp_path):
        module = under("Windows", APPDATA=str(tmp_path / "Roaming"),
                      LOCALAPPDATA=str(tmp_path / "Local"))
        assert module.config_folder() == tmp_path / "Roaming" / "greffier"
        assert module.data_folder() == tmp_path / "Local" / "greffier"


class TestThePackageManager:
    def test_windows_prefers_winget_to_scoop(self, under, monkeypatch):
        module = under("Windows")
        monkeypatch.setattr(module.shutil, "which", lambda _tool: "C:\\\\winget.exe")
        tool, _ = module.package_manager()
        assert tool == "winget"

    def test_windows_with_no_manager_does_not_crash(self, under, monkeypatch):
        module = under("Windows")
        monkeypatch.setattr(module.shutil, "which", lambda _tool: None)
        assert module.package_manager() is None

    def test_linux_recognises_apt(self, under, monkeypatch):
        module = under("Linux")
        monkeypatch.setattr(module.shutil, "which", lambda tool: "/usr/bin/apt-get"
                            if tool == "apt-get" else None)
        tool, command = module.package_manager()
        assert tool == "apt-get" and "install" in command

    def test_root_does_not_call_sudo(self, under, monkeypatch):
        """In a container and in continuous integration, sudo is not installed."""
        module = under("Linux")
        monkeypatch.setattr(module.shutil, "which", lambda tool: "/usr/bin/apt-get"
                            if tool == "apt-get" else None)
        monkeypatch.setattr(module.os, "geteuid", lambda: 0, raising=False)
        _, command = module.package_manager()
        assert "sudo" not in command

    def test_an_ordinary_user_goes_through_sudo(self, under, monkeypatch):
        module = under("Linux")
        monkeypatch.setattr(module.shutil, "which", lambda tool: "/usr/bin/apt-get"
                            if tool == "apt-get" else None)
        monkeypatch.setattr(module.os, "geteuid", lambda: 501, raising=False)
        _, command = module.package_manager()
        assert command[0] == "sudo"

    def test_ffmpeg_is_known_to_every_manager(self, the_installer):
        """The only tool that is truly indispensable: it has to install everywhere."""
        expected = {"brew", "apt-get", "dnf", "pacman", "zypper", "apk", "winget", "scoop"}
        assert expected <= set(the_installer.PACKAGES["ffmpeg"])


class TestFittingIntoTheDesktop:
    """What gets laid down to start Greffier when the session opens."""

    def test_macos_gets_a_launch_agent(self, under, monkeypatch, tmp_path):
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
        module = under("Darwin")
        file = module.integrate_with_desktop("/Applications/Greffier.app")
        assert file.parent == tmp_path / "Library/LaunchAgents"
        content = file.read_text(encoding="utf-8")
        assert "com.reunions.greffier" in content and "RunAtLoad" in content

    def test_linux_gets_a_desktop_entry(self, under, tmp_path):
        module = under("Linux", XDG_CONFIG_HOME=str(tmp_path / "config"))
        file = module.integrate_with_desktop("/usr/local/bin/greffier")
        assert file == tmp_path / "config/autostart/greffier.desktop"
        content = file.read_text(encoding="utf-8")
        assert content.startswith("[Desktop Entry]")
        assert "Exec=/usr/local/bin/greffier" in content

    def test_windows_gets_a_startup_script(self, under, tmp_path):
        module = under("Windows", APPDATA=str(tmp_path / "Roaming"))
        file = module.integrate_with_desktop(r"C:\\Greffier\\greffier.exe")
        assert file.parent.name == "Startup"
        content = file.read_text(encoding="utf-8")
        # A .cmd and not a .lnk: a Windows shortcut is a binary format that
        # demands PowerShell and COM, for the same outcome.
        assert file.suffix == ".cmd" and "start" in content

    def test_an_unknown_system_does_not_crash(self, under):
        module = under("Haiku")
        assert module.integrate_with_desktop("/quelque/part") is None


class TestTheRepairSkill:
    """The skill that teaches a coding assistant to repair an installation.

    Greffier depends on an authenticated assistant to write the minutes: it is
    what one turns to when something breaks, and without this document it misses
    the essentials: the native locations, the stable signature, the default model
    chosen on purpose.
    """

    def test_the_skill_ships_with_the_repository(self):
        source = RACINE / "skills/greffier/SKILL.md"
        assert source.exists(), "le skill doit vivre dans le dépôt, pas seulement sur un poste"
        text = source.read_text(encoding="utf-8")
        assert text.startswith("---\nname: greffier\n"), "en-tête de skill attendu"
        assert "description:" in text.split("---")[1]

    def test_the_skill_says_where_to_look(self):
        """A skill that names neither the logs nor the diagnostic leaves it groping."""
        text = (RACINE / "skills/greffier/SKILL.md").read_text(encoding="utf-8")
        for index in ("greffier diagnostic", "Application Support",
                       "Library/Logs/Greffier.log", "greffier rediger", "opus"):
            assert index in text, index

    def test_every_skill_in_the_repository_has_a_header(self):
        """A skill with no header is not loaded, and nothing says so."""
        found = sorted((RACINE / "skills").glob("*/SKILL.md"))
        assert len(found) >= 2, "le dépôt porte le dépannage et l'assistance"
        for path in found:
            text = path.read_text(encoding="utf-8")
            assert text.startswith(f"---\nname: {path.parent.name}\n"), path
            assert "description:" in text.split("---")[1], path

    def test_the_meeting_skill_says_what_must_not_be_done(self):
        """Being proactive with no guard rail is a nuisance in a meeting."""
        text = (RACINE / "skills/assister-une-reunion/SKILL.md").read_text(
            encoding="utf-8")
        flattened = " ".join(text.split())
        assert "Rien ne surgit" in flattened
        assert "jamais la phrase de la réunion" in flattened
        assert "Ne jamais effacer ce qu'un humain a posé" in flattened

    def test_it_is_laid_where_the_assistant_looks_for_it(self, under, monkeypatch, tmp_path):
        module = under("Darwin")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
        assert module.skills_folder() == tmp_path / ".claude/skills"

    def test_a_copy_and_not_a_link(self, under, monkeypatch, tmp_path):
        """The repository may be moved: a link would point into the void."""
        module = under("Darwin")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
        monkeypatch.setattr(module.shutil, "which", lambda _tool: "/usr/local/bin/claude")

        class Context:
            yes = True
            check_only = False
            to_do: ClassVar[list[str]] = []

            def ask(self, _question):
                return True

        module.skill_step(Context())
        pose = tmp_path / ".claude/skills/greffier/SKILL.md"
        assert pose.is_file() and not pose.is_symlink()
        assert pose.read_text(encoding="utf-8") == (
            RACINE / "skills/greffier/SKILL.md").read_text(encoding="utf-8")

    def test_a_dead_link_where_the_skills_go_does_not_stop_the_install(
            self, under, monkeypatch, tmp_path):
        """`~/.claude/skills` pointing into a repository since moved.

        The name is taken, so mkdir refuses; it is taken by nothing, so there
        is nothing to protect. The installer used to stop on a stack trace
        here, after the models and the dependencies were already in place.
        """
        module = under("Linux")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
        monkeypatch.setattr(module.shutil, "which", lambda _tool: "/usr/bin/claude")
        (tmp_path / ".claude").mkdir()
        (tmp_path / ".claude/skills").symlink_to(tmp_path / "gone/skills")

        class Context:
            yes = True
            check_only = False
            to_do: ClassVar[list[str]] = []

            def ask(self, _question):
                return True

        module.skill_step(Context())
        pose = tmp_path / ".claude/skills/greffier/SKILL.md"
        assert pose.is_file(), "the skill goes down once the dead link is out of the way"

    def test_with_no_coding_assistant_nothing_is_laid_down(self, under, monkeypatch, tmp_path):
        module = under("Darwin")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
        monkeypatch.setattr(module.shutil, "which", lambda _tool: None)

        class Context:
            yes = True
            check_only = False
            to_do: ClassVar[list[str]] = []

            def ask(self, _question):
                return True

        module.skill_step(Context())
        assert not (tmp_path / ".claude").exists()


class TestAWindowThatDoesNotLookLike1989:
    """« Les textes sont bizarres, comme pas net » -- reported on sight.

    The interpreter uv installs carries its own Tk, built without Xft: measured
    on the machine that reported it, `tk::pkgconfig get fontsystem` answers
    `x11` and offers 48 bitmap families, where the distribution's Tk answers
    `xft` and offers 266.
    """

    @staticmethod
    def _answering(module, monkeypatch, answer, code=0):
        class Lu:
            returncode = code
            stdout = answer
            stderr = ""

        monkeypatch.setattr(module.subprocess, "run", lambda *_a, **_k: Lu())

    def test_xft_is_smoothing(self, under, monkeypatch):
        module = under("Linux", DISPLAY=":0")
        self._answering(module, monkeypatch, "xft\n")
        assert module.antialiases("/usr/bin/python3.13") is True

    def test_x11_is_not(self, under, monkeypatch):
        module = under("Linux", DISPLAY=":0")
        self._answering(module, monkeypatch, "x11\n")
        assert module.antialiases("/usr/bin/python3.13") is False

    def test_an_interpreter_that_refuses_answers_nothing(self, under, monkeypatch):
        module = under("Linux", DISPLAY=":0")
        self._answering(module, monkeypatch, "", code=1)
        assert module.antialiases("/usr/bin/python3.13") is None

    def test_over_ssh_the_question_cannot_be_asked(self, under, monkeypatch):
        """No display, no Tk, and no reason to fail the installation for it."""
        module = under("Linux")
        monkeypatch.delenv("DISPLAY", raising=False)
        assert module.antialiases("/usr/bin/python3.13") is None

    def test_the_system_interpreter_is_preferred_when_it_smooths(
            self, under, monkeypatch):
        module = under("Linux", DISPLAY=":0")
        monkeypatch.setattr(module.shutil, "which",
                            lambda name: "/usr/bin/python3.13" if name == "python3.13" else None)
        monkeypatch.setattr(module, "antialiases", lambda _: True)
        assert module.a_smoothing_interpreter() == "/usr/bin/python3.13"

    def test_one_that_does_not_smooth_is_passed_over(self, under, monkeypatch):
        module = under("Linux", DISPLAY=":0")
        monkeypatch.setattr(module.shutil, "which",
                            lambda name: f"/usr/bin/{name}" if name == "python3.13" else None)
        monkeypatch.setattr(module, "antialiases", lambda _: False)
        assert module.a_smoothing_interpreter() is None

    def test_elsewhere_the_shipped_tk_already_smooths(self, under):
        """macOS and Windows: nothing to look for, and nothing to warn about."""
        for system in ("Darwin", "Windows"):
            module = under(system, DISPLAY=":0")
            assert module.a_smoothing_interpreter() is None


class TestTheCommandInThePath:
    """`greffier` lives in the repository's .venv, which no shell knows about.

    The installation announced "greffier fenetre" and the README repeats it;
    typed after an install that had just declared itself finished, the line
    answered "command not found".
    """

    @staticmethod
    def _an_environment(tmp_path):
        folder = tmp_path / "repository/.venv/bin"
        folder.mkdir(parents=True)
        (folder / "python").write_text("")
        launcher = folder / "greffier"
        launcher.write_text("")
        return folder / "python", launcher

    @staticmethod
    def _a_context(check_only=False):
        class Context:
            yes = True
            to_do: ClassVar[list[str]] = []

            def __init__(self):
                self.check_only = check_only

            def ask(self, _question):
                return True

        return Context()

    def test_the_command_is_linked_where_the_shell_looks(self, under, monkeypatch, tmp_path):
        module = under("Linux")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
        python, launcher = self._an_environment(tmp_path)

        module.desktop_step(self._a_context(), python)

        link = tmp_path / ".local/bin/greffier"
        assert link.is_symlink(), "a link, so it follows the repository when the code changes"
        assert link.resolve() == launcher.resolve()

    def test_the_menu_entry_opens_the_window(self, under, monkeypatch, tmp_path):
        module = under("Linux")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
        monkeypatch.delenv("XDG_DATA_HOME", raising=False)
        python, _ = self._an_environment(tmp_path)

        module.desktop_step(self._a_context(), python)

        entry = tmp_path / ".local/share/applications/greffier.desktop"
        assert entry.exists(), "with no menu entry the window only opens from a terminal"
        assert f"Exec={tmp_path}/.local/bin/greffier fenetre" in entry.read_text(encoding="utf-8")

    def test_windows_is_told_where_the_command_is(self, under, monkeypatch, tmp_path, capsys):
        """No ~/.local/bin there, and the session PATH breaks more easily than it mends."""
        module = under("Windows")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
        python, _ = self._an_environment(tmp_path)

        module.desktop_step(self._a_context(), python)

        assert not (tmp_path / ".local/bin").exists()
        assert "PATH" in capsys.readouterr().out

    def test_checking_lays_nothing_down(self, under, monkeypatch, tmp_path):
        module = under("Linux")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
        python, _ = self._an_environment(tmp_path)

        module.desktop_step(self._a_context(check_only=True), python)

        assert not (tmp_path / ".local/bin/greffier").exists()
        assert not (tmp_path / ".local/share/applications/greffier.desktop").exists()

    def test_a_link_left_by_another_clone_is_replaced(self, under, monkeypatch, tmp_path):
        """A repository moved, and the old link points into the void."""
        module = under("Linux")
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
        python, launcher = self._an_environment(tmp_path)
        stale = tmp_path / ".local/bin/greffier"
        stale.parent.mkdir(parents=True)
        stale.symlink_to(tmp_path / "elsewhere/.venv/bin/greffier")

        module.desktop_step(self._a_context(), python)

        assert stale.resolve() == launcher.resolve()


class TestMakingAFolder:
    """A folder is created; a dead link occupying its name is not a folder."""

    def test_a_link_that_leads_nowhere_is_removed(self, the_installer, tmp_path):
        link = tmp_path / "skills"
        link.symlink_to(tmp_path / "gone")
        the_installer.make_folder(link / "greffier")
        assert (link / "greffier").is_dir() and not link.is_symlink()

    def test_a_link_to_a_folder_that_exists_is_left_alone(self, the_installer, tmp_path):
        """It is a choice of the person installing, not a leftover."""
        elsewhere = tmp_path / "elsewhere"
        elsewhere.mkdir()
        link = tmp_path / "skills"
        link.symlink_to(elsewhere)
        the_installer.make_folder(link / "greffier")
        assert link.is_symlink(), "a link that leads somewhere stays"
        assert (elsewhere / "greffier").is_dir()

    def test_an_existing_folder_is_kept_as_it_is(self, the_installer, tmp_path):
        already = tmp_path / "models"
        already.mkdir()
        (already / "titanet.onnx").write_bytes(b"x")
        the_installer.make_folder(already)
        assert (already / "titanet.onnx").exists()


class TestWhatTheConsoleCanShow:
    def test_the_symbols_have_an_ascii_fallback(self, the_installer):
        """A Windows console in cp1252 cannot write "✓"."""
        assert set(the_installer.SYMBOLS) == {"ok", "warn", "error"}
        assert all(value for value in the_installer.SYMBOLS.values())

    def test_the_fallback_is_chosen_from_the_encoding(self, the_installer, monkeypatch):
        class NarrowConsole:
            encoding = "cp1252"

        monkeypatch.setattr(the_installer.sys, "stdout", NarrowConsole())
        assert the_installer._printable("✓") is False
        assert the_installer._printable("ok") is True


class TestCapturingSoundOnLinux:
    """What the installer judges the capture of the others' sound on.

    `pactl` records nothing: it queries the sound server, while ffmpeg plugs
    straight into its socket. Judging it absent announced an impossible capture on
    a machine perfectly able to do it, and sent people after a useless package.
    """

    def test_the_server_socket_is_enough(self, under, monkeypatch, tmp_path):
        module = under("Linux", XDG_RUNTIME_DIR=str(tmp_path))
        monkeypatch.delenv("PULSE_SERVER", raising=False)
        monkeypatch.setattr(module.shutil, "which", lambda _tool: None)
        (tmp_path / "pulse").mkdir()
        (tmp_path / "pulse" / "native").touch()

        assert module.sound_server_present()

    def test_with_no_server_there_is_nothing_to_capture(self, under, monkeypatch, tmp_path):
        module = under("Linux", XDG_RUNTIME_DIR=str(tmp_path))
        monkeypatch.delenv("PULSE_SERVER", raising=False)

        assert not module.sound_server_present()

    def test_a_declared_server_is_believed(self, under, monkeypatch, tmp_path):
        """A remote server puts no socket in this session."""
        module = under("Linux", XDG_RUNTIME_DIR=str(tmp_path),
                      PULSE_SERVER="tcp:192.168.1.10:4713")
        monkeypatch.setattr(module.shutil, "which", lambda _tool: None)

        assert module.sound_server_present()


class TestAccelerationByTheCard:
    """An NVIDIA card is not enough to accelerate the transcription.

    CTranslate2 asks for cuBLAS and cuDNN, which no distribution ships with the
    driver. Without them the transcription falls back on the processor, thirteen
    times real time as measured, which is thirteen hours for an hour of meeting.
    The installer therefore has to offer them, and only where they serve.
    """

    def test_a_card_is_recognised(self, under, monkeypatch):
        module = under("Linux")
        monkeypatch.setattr(module.shutil, "which",
                            lambda tool: "/usr/bin/nvidia-smi" if tool == "nvidia-smi" else None)

        assert module.nvidia_card()

    def test_with_no_card_nothing_is_offered(self, under, monkeypatch):
        module = under("Linux")
        monkeypatch.setattr(module.shutil, "which", lambda _tool: None)

        assert not module.nvidia_card()

    def test_macos_is_served_by_metal(self, under, monkeypatch):
        """No NVIDIA card is usable there, and the chip already has Metal."""
        module = under("Darwin")
        monkeypatch.setattr(module.shutil, "which", lambda _tool: "/usr/bin/nvidia-smi")

        assert not module.nvidia_card()


class TestTheLanguageOfTheMachine:
    """The installer carved « fr » into the template, whatever the machine.

    The language the system announces is a free piece of information nothing
    read: a German machine came out set to French, and nobody noticed before
    the first transcription.
    """

    def test_the_announced_language_is_kept(self, under, monkeypatch):
        module = under("Linux", LANG="de_DE.UTF-8")
        monkeypatch.delenv("LC_ALL", raising=False)
        monkeypatch.delenv("LC_MESSAGES", raising=False)

        assert module.system_language() == "de"

    def test_an_unknown_language_falls_back_to_french(self, under, monkeypatch):
        module = under("Linux", LANG="xx_XX.UTF-8")
        monkeypatch.delenv("LC_ALL", raising=False)
        monkeypatch.delenv("LC_MESSAGES", raising=False)

        assert module.system_language() == "fr"

    def test_with_no_variable_french(self, under, monkeypatch):
        module = under("Linux")
        for variable in ("LC_ALL", "LC_MESSAGES", "LANG"):
            monkeypatch.delenv(variable, raising=False)

        assert module.system_language() == "fr"

    def test_the_template_no_longer_hard_codes_a_language(self, the_installer):
        """The first cover of the template: the line could change in silence."""
        assert 'langue = "fr"' not in the_installer.TEMPLATE
        assert "langue = {language!r}" in the_installer.TEMPLATE

    def test_the_configuration_step_writes_a_file_on_a_fresh_machine(
        self, under, tmp_path, monkeypatch
    ):
        """Every placeholder of the template has its argument.

        From 2026-09-10 to 2026-09-16 the arguments were in English and the
        placeholders in French: step 6 died on KeyError('modeles') on any
        machine without a config.toml, that is on every first installation.
        """
        module = under("Linux")
        monkeypatch.setattr(module, "data_folder", lambda: tmp_path / "data")
        context = type("Context", (), {})()
        context.config = tmp_path / "config"
        context.models = tmp_path / "models"
        context.check_only = False
        written = module.configuration_step(
            context, "faster-whisper", {"moteur": "claude", "modele": "opus"}
        )
        text = written.read_text(encoding="utf-8")
        assert f'modeles = {str(tmp_path / "models")!r}' in text
        assert "moteur = 'faster-whisper'" in text
        assert "moteur = 'claude'" in text
        assert "modele = 'opus'" in text
        assert "{" not in text

    def test_the_language_catalogue_loads_without_the_package(self, the_installer):
        """The installer runs before anything at all is installed."""
        languages = the_installer._load_languages()

        assert languages is not None
        assert ("fr", "Français") in languages.LANGUAGES


class TestChoosingAMinutesWriter:
    @staticmethod
    def _context(module, tmp_path, *, yes=False):
        return module.Context(SimpleNamespace(yes=yes, check=False,
                                               models=tmp_path / "models",
                                               config=tmp_path / "config"))

    @pytest.mark.parametrize("yes", [False, True])
    def test_claude_is_never_enabled_by_accepting_installation_defaults(
        self, under, tmp_path, monkeypatch, yes
    ):
        from greffier.adapters.configuration import Config

        module = under("Linux")
        context = self._context(module, tmp_path, yes=yes)
        asked = []

        def decline(question):
            asked.append(question)
            return False

        monkeypatch.setattr(context, "ask", decline)
        monkeypatch.setattr(module, "data_folder", lambda: tmp_path / "data")
        monkeypatch.setattr(module.shutil, "which", lambda tool: tool if tool == "claude" else None)

        selected = module.writer_step(context)
        file = module.configuration_step(context, "faster-whisper", selected)

        assert Config.load(file).minutes.engine == "aucun"
        if yes:
            assert asked == []
        else:
            assert len(asked) == 1 and "API Anthropic" in asked[0]

    @pytest.mark.parametrize("engine", ["claude", "ollama"])
    def test_interactive_confirmation_selects_a_writer(
        self, under, tmp_path, monkeypatch, engine
    ):
        module = under("Linux")
        context = self._context(module, tmp_path)
        monkeypatch.setattr(context, "ask", lambda _question: True)
        monkeypatch.setattr(module.shutil, "which", lambda tool: tool if tool == engine else None)
        monkeypatch.setattr(module, "ollama_models", lambda: ["qwen3:8b"])

        assert module.writer_step(context) == {
            "moteur": engine, "modele": "qwen3:8b" if engine == "ollama" else ""
        }

    def test_reinstalling_keeps_an_existing_writer(self, under, tmp_path, monkeypatch):
        module = under("Linux")
        context = self._context(module, tmp_path)
        context.config.mkdir()
        settings = context.config / "config.toml"
        contents = '[compte_rendu]\nmoteur = "claude"\nmodele = "haiku"\n'
        settings.write_text(contents, encoding="utf-8")
        monkeypatch.setattr(context, "ask", lambda _question: pytest.fail("prompted on reinstall"))

        selected = module.writer_step(context)
        module.configuration_step(context, "faster-whisper", selected)

        assert settings.read_text(encoding="utf-8") == contents


class TestAnEnvironmentInheritedFromBefore:
    """A `.venv` that came from another machine must not pass for valid.

    The measured case: a Linux image built from a macOS working copy. The `.venv`
    folder was copied, its links led nowhere, and the installer, which only looked
    at whether the folder existed, skipped creating it and then fell over on "No
    such file or directory: .venv/bin/python". The installation stopped there,
    which reads as "nothing works on Linux".
    """

    def _prepare(self, the_installer, tmp_path, monkeypatch, with_uv):
        launched = []
        monkeypatch.setattr(the_installer, "ROOT", tmp_path)
        monkeypatch.setattr(the_installer, "SYSTEM", "Linux")
        monkeypatch.setattr(the_installer.shutil, "which",
                            lambda name: "/usr/bin/uv" if (name == "uv" and with_uv) else None)
        monkeypatch.setattr(the_installer, "run_job",
                            lambda command, **_: launched.append(list(command)))
        monkeypatch.setattr(the_installer, "nvidia_card", lambda: False)
        return launched

    def test_a_venv_with_no_interpreter_is_remade(self, the_installer, tmp_path, monkeypatch):
        launched = self._prepare(the_installer, tmp_path, monkeypatch, with_uv=True)
        # The folder exists, the interpreter does not: exactly the state of a
        # venv copied from one machine to another.
        (tmp_path / ".venv" / "bin").mkdir(parents=True)

        context = type("Ctx", (), {"check_only": False, "to_do": [],
                                    "ask": lambda _self, _q: False})()
        the_installer.environment_step(context, "whisper.cpp")

        assert not (tmp_path / ".venv").exists() or launched, "rien n'a été refait"
        assert any("venv" in " ".join(c) for c in launched), launched

    def test_a_complete_venv_is_not_remade(self, the_installer, tmp_path, monkeypatch):
        """Reinstalling on every launch would cost minutes for nothing."""
        launched = self._prepare(the_installer, tmp_path, monkeypatch, with_uv=True)
        interpreter = tmp_path / ".venv" / "bin" / "python"
        interpreter.parent.mkdir(parents=True)
        interpreter.write_text("")

        context = type("Ctx", (), {"check_only": False, "to_do": [],
                                    "ask": lambda _self, _q: False})()
        the_installer.environment_step(context, "whisper.cpp")

        assert not any(c[:2] == ["uv", "venv"] for c in launched), launched
        assert any("install" in " ".join(c) for c in launched), launched

    def test_with_neither_uv_nor_venv_the_installer_stops_and_says_so(
        self, the_installer, tmp_path, monkeypatch
    ):
        """Three lines further down, the Python traceback would have named no package."""
        self._prepare(the_installer, tmp_path, monkeypatch, with_uv=False)
        context = type("Ctx", (), {"check_only": False, "to_do": [],
                                    "ask": lambda _self, _q: False})()
        with pytest.raises(SystemExit):
            the_installer.environment_step(context, "whisper.cpp")


class TestWhetherTheVoiceIsThere:
    """Looking for "model.onnx" only ever held for Kokoro.

    A VITS names its weights after its voice. The installation therefore announced
    the voice as missing when it was in place, and offered to download eighty
    megabytes again on every run.
    """

    def test_a_vits_model_is_recognised(self, the_installer, tmp_path):
        (tmp_path / "fr_FR-upmc-medium.onnx").write_text("")
        (tmp_path / "tokens.txt").write_text("")
        assert the_installer.voice_present(tmp_path)

    def test_a_kokoro_model_is_recognised_too(self, the_installer, tmp_path):
        (tmp_path / "model.onnx").write_text("")
        (tmp_path / "tokens.txt").write_text("")
        assert the_installer.voice_present(tmp_path)

    def test_a_network_without_its_vocabulary_is_not_enough(self, the_installer, tmp_path):
        """The model cannot be built without its tokens: better say so first."""
        (tmp_path / "fr_FR-upmc-medium.onnx").write_text("")
        assert not the_installer.voice_present(tmp_path)

    def test_an_empty_folder_is_not_a_voice(self, the_installer, tmp_path):
        assert not the_installer.voice_present(tmp_path)


class TestTheCudaWheel:
    """Which sherpa-onnx wheel the installation fetches, system by system.

    PyPI's cannot talk to the card, and none on PyPI can. Measured on a 40.7 s
    meeting, same models and same turns returned: 43 s of segmentation on the
    processor, 5.8 s on the card.
    """

    def test_linux_takes_the_wheel_built_with_onnxruntime(self, the_installer):
        url = the_installer.sherpa_cuda_wheel("Linux", "cp313", "x86_64")
        assert url.endswith("onnxruntime1.27.1-cp313-cp313-linux_x86_64.whl")

    def test_windows_takes_another_naming(self, the_installer):
        url = the_installer.sherpa_cuda_wheel("Windows", "cp313", "AMD64")
        assert url.endswith("cuda12.cudnn9-cp313-cp313-win_amd64.whl")

    def test_macos_has_no_nvidia_card(self, the_installer):
        assert the_installer.sherpa_cuda_wheel("Darwin", "cp313", "arm64") is None

    def test_an_arm_machine_has_no_wheel(self, the_installer):
        """A Raspberry or a Graviton server: nothing published for them."""
        assert the_installer.sherpa_cuda_wheel("Linux", "cp313", "aarch64") is None

    def test_the_version_is_the_one_asked_for(self, the_installer):
        url = the_installer.sherpa_cuda_wheel("Linux", "cp313", "x86_64")
        assert f"/{the_installer.SHERPA_CUDA}/" in url
        assert the_installer.SHERPA_CUDA in url.split("sherpa_onnx-")[1]

    def test_the_python_marker_is_carried(self, the_installer):
        url = the_installer.sherpa_cuda_wheel("Linux", "cp314", "x86_64")
        assert "cp314-cp314" in url


class TestTheCardStep:
    @pytest.fixture
    def jobs(self, the_installer, monkeypatch):
        done_ones = []
        monkeypatch.setattr(
            the_installer, "run_job",
            lambda command, **_k: done_ones.append(command) or _Finished(),
        )
        monkeypatch.setattr(the_installer, "_python_tag", lambda _p: ("cp313", "x86_64"))
        return done_ones

    def test_a_machine_without_a_card_installs_nothing(
        self, the_installer, monkeypatch, jobs
    ):
        monkeypatch.setattr(the_installer, "nvidia_card", lambda: False)
        the_installer.card_step(_Request(), "python")
        assert jobs == []

    def test_macos_is_never_asked(self, under, monkeypatch, jobs):
        """Apple stopped supporting NVIDIA with Mojave: there is nothing to speed up."""
        module = under("Darwin")
        monkeypatch.setattr(module, "shutil", _AvecNvidiaSmi())
        module.card_step(_Request(), "python")
        assert jobs == []

    def test_linux_with_a_card_takes_the_wheel(self, under, monkeypatch, jobs):
        module = under("Linux")
        monkeypatch.setattr(module, "nvidia_card", lambda: True)
        module.card_step(_Request(), "python")
        assert len(jobs) == 1
        assert jobs[0][-1].endswith("linux_x86_64.whl")

    def test_windows_with_a_card_takes_its_own(self, under, monkeypatch, jobs):
        module = under("Windows")
        monkeypatch.setattr(module, "nvidia_card", lambda: True)
        module.card_step(_Request(), "python")
        assert jobs[0][-1].endswith("win_amd64.whl")

    def test_an_interpreter_that_will_not_answer_stops_there(
        self, under, monkeypatch, jobs
    ):
        module = under("Linux")
        monkeypatch.setattr(module, "nvidia_card", lambda: True)
        monkeypatch.setattr(module, "_python_tag", lambda _p: (None, None))
        module.card_step(_Request(), "python")
        assert jobs == []

    def test_a_refusal_leaves_the_command_to_run_later(self, under, monkeypatch, jobs):
        module = under("Linux")
        monkeypatch.setattr(module, "nvidia_card", lambda: True)
        request = _Request()
        request.answer = False
        module.card_step(request, "python")
        assert jobs == []
        assert request.to_do and request.to_do[0].startswith("uv pip install")


class _Finished:
    returncode = 0


class _AvecNvidiaSmi:
    """A machine carrying the NVIDIA tool, which is not enough on macOS."""

    @staticmethod
    def which(_name):
        return "/usr/bin/nvidia-smi"


class _Request:
    """What the installation passes as context, reduced to what serves here."""

    check_only = False
    yes = True

    def __init__(self) -> None:
        self.to_do = []
        self.answer = True

    def ask(self, _question):
        return self.answer


class TestTheTranscriptionModelsArePreparedByTheInstaller:
    """The live thread runs the turbo model where the card takes the large
    one, and never fetches it itself: a download of one and a half gigabytes
    is not something a meeting starts. So the installer prepares both.
    """

    class Context:
        check_only = False

    def _prepared(self, module, monkeypatch, tmp_path):
        prepared = []

        def run(command, **_kwargs):
            prepared.append(command[-1])

            class Done:
                returncode = 0
                stderr = ""

            return Done()

        monkeypatch.setattr(module.subprocess, "run", run)
        python = tmp_path / "python"
        python.touch()
        module.whisper_model_step(self.Context(), "faster-whisper", python)
        return prepared

    def test_both_the_large_and_the_turbo_model_are_prepared(
        self, under, monkeypatch, tmp_path
    ):
        module = under("Linux")
        prepared = self._prepared(module, monkeypatch, tmp_path)
        assert len(prepared) == 2
        assert "WhisperModel('large-v3'" in prepared[0]
        assert "WhisperModel('large-v3-turbo'" in prepared[1]

    def test_the_same_model_asked_twice_is_prepared_once(
        self, under, monkeypatch, tmp_path
    ):
        module = under("Linux")
        monkeypatch.setattr(module, "WHISPER_MODEL", "large-v3-turbo")
        assert len(self._prepared(module, monkeypatch, tmp_path)) == 1

    def test_with_whisper_cpp_nothing_is_prepared(self, under, monkeypatch, tmp_path):
        module = under("Darwin")
        called = []
        monkeypatch.setattr(module.subprocess, "run", lambda *a, **_k: called.append(a))
        module.whisper_model_step(self.Context(), "whisper.cpp", tmp_path / "python")
        assert called == []


class TestBlackHoleOnMacOS:
    """The driver that captures the others' sound, installed through sudo."""

    class Context:
        check_only = False

        def __init__(self, consent=True):
            self.consent = consent
            self.to_do: list[str] = []

        def ask(self, _question):
            return self.consent

    def _installed(self, module, monkeypatch, brew_exit):
        """The audio step on a Mac without BlackHole, brew ending with `brew_exit`."""
        launched = []

        class Done:
            def __init__(self, returncode=0, stdout=""):
                self.returncode = returncode
                self.stdout = stdout

        def run(command, **_options):
            launched.append(command)
            if command[0] == "system_profiler":
                return Done(stdout="Audio:\n    Devices:\n        MacBook Pro Microphone:\n")
            return Done(returncode=brew_exit)

        monkeypatch.setattr(module.subprocess, "run", run)
        ctx = self.Context()
        module.audio_step(ctx)
        return ctx, launched

    def test_a_failed_install_is_said_and_left_to_do(self, under, monkeypatch, capsys):
        """Measured: with `--oui` and no terminal, sudo cannot ask for the
        password, the cask fails, and the installation went on in silence."""
        module = under("Darwin")
        ctx, _ = self._installed(module, monkeypatch, brew_exit=1)
        assert ctx.to_do == module.BLACKHOLE
        assert "BlackHole n'a pas pu être installé" in capsys.readouterr().out

    def test_an_install_that_worked_leaves_nothing_to_do(self, under, monkeypatch, capsys):
        module = under("Darwin")
        ctx, launched = self._installed(module, monkeypatch, brew_exit=0)
        assert ["brew", "install", "--cask", "blackhole-2ch"] in launched
        assert ctx.to_do == []
        assert "sudo killall coreaudiod" in capsys.readouterr().out

    def test_a_refusal_installs_nothing_and_says_how(self, under, monkeypatch):
        module = under("Darwin")
        monkeypatch.setattr(module.subprocess, "run", lambda *_a, **_k: type(
            "Done", (), {"returncode": 0, "stdout": ""})())
        ctx = self.Context(consent=False)
        module.audio_step(ctx)
        assert ctx.to_do == module.BLACKHOLE

    def test_a_driver_already_there_asks_nothing(self, under, monkeypatch):
        module = under("Darwin")
        monkeypatch.setattr(module.subprocess, "run", lambda *_a, **_k: type(
            "Done", (), {"returncode": 0, "stdout": "BlackHole 2ch:\n"})())

        class Asked(self.Context):
            def ask(self, question):
                raise AssertionError(f"asked: {question}")

        ctx = Asked()
        module.audio_step(ctx)
        assert ctx.to_do == []


class TestCheckingAMachineWithoutFfmpeg:
    """`--verifier` reports; installing without ffmpeg stops."""

    class Context:
        yes = False

        def __init__(self, check_only):
            self.check_only = check_only
            self.to_do: list[str] = []

        def ask(self, _question):
            return False

    def test_a_check_goes_on_and_says_what_is_missing(self, under, monkeypatch, capsys):
        """Measured on a fresh Mac: the check printed one line and stopped."""
        module = under("Darwin")
        monkeypatch.setattr(module.shutil, "which",
                            lambda tool: "/usr/local/bin/brew" if tool == "brew" else None)
        ctx = self.Context(check_only=True)
        assert module.system_tools_step(ctx) == "faster-whisper"
        assert "brew install ffmpeg" in ctx.to_do
        assert "ffmpeg absent" in capsys.readouterr().out

    def test_an_installation_without_ffmpeg_still_stops(self, under, monkeypatch):
        module = under("Darwin")
        monkeypatch.setattr(module.shutil, "which",
                            lambda tool: "/usr/local/bin/brew" if tool == "brew" else None)
        with pytest.raises(module.Abort):
            module.system_tools_step(self.Context(check_only=False))


class TestUvOnAMac:
    """uv fills the application bundle, and Homebrew built it from source.

    Measured on an Intel Mac mini: Homebrew carries no bottle of uv for Intel
    Macs, so it compiled Rust and then uv, and the installation was still on
    that step after more than an hour.
    """

    class Context:
        check_only = False

        def __init__(self, consent=True):
            self.consent = consent
            self.to_do: list[str] = []

        def ask(self, _question):
            return self.consent

    def _install(self, module, monkeypatch, tmp_path, lays_it=True, path="/usr/bin:/bin"):
        """install_uv in a home of its own; the installer lays uv if `lays_it`."""
        monkeypatch.setattr(Path, "home", classmethod(lambda _cls: tmp_path))
        monkeypatch.setenv("PATH", path)
        launched = []

        def run(command, **options):
            launched.append((command, options))
            if lays_it:
                folder = Path(options["env"]["XDG_BIN_HOME"])
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "uv").write_text("")
                (folder / "uv").chmod(0o755)

        monkeypatch.setattr(module, "run_job", run)
        ctx = self.Context()
        return ctx, launched, module.install_uv(ctx, "pour le paquet")

    def test_it_comes_from_astral_and_not_from_homebrew(self, under, monkeypatch, tmp_path):
        module = under("Darwin")
        _, launched, found = self._install(module, monkeypatch, tmp_path)
        assert found
        assert [command for command, _ in launched] == [
            ["sh", "-c", "curl -LsSf https://astral.sh/uv/install.sh | sh"]]

    def test_it_lands_in_the_personal_commands_folder(self, under, monkeypatch, tmp_path):
        module = under("Darwin")
        _, launched, _ = self._install(module, monkeypatch, tmp_path)
        assert launched[0][1]["env"]["XDG_BIN_HOME"] == str(tmp_path / ".local/bin")

    def test_the_rest_of_the_installation_finds_it(self, under, monkeypatch, tmp_path):
        """construire.sh runs in this process's environment, not a new shell's."""
        module = under("Darwin")
        self._install(module, monkeypatch, tmp_path)
        assert module.os.environ["PATH"] == f"{tmp_path / '.local/bin'}:/usr/bin:/bin"

    def test_a_folder_already_in_the_path_is_not_added_again(
        self, under, monkeypatch, tmp_path
    ):
        module = under("Darwin")
        already = f"/usr/bin:{tmp_path / '.local/bin'}:/bin"
        self._install(module, monkeypatch, tmp_path, path=already)
        assert module.os.environ["PATH"] == already

    def test_a_failed_download_is_said_and_left_to_do(
        self, under, monkeypatch, tmp_path, capsys
    ):
        """The pipe ends with the shell's exit code, not curl's."""
        module = under("Darwin")
        ctx, _, found = self._install(module, monkeypatch, tmp_path, lays_it=False)
        assert not found
        assert ctx.to_do == [module.INSTALL_UV]
        assert "uv n'a pas pu être installé" in capsys.readouterr().out

    def test_a_refusal_installs_nothing_and_says_how(self, under, monkeypatch):
        module = under("Darwin")
        launched = []
        monkeypatch.setattr(module, "run_job", lambda command, **_: launched.append(command))
        ctx = self.Context(consent=False)
        assert not module.install_uv(ctx, "pour le paquet")
        assert launched == []
        assert ctx.to_do == [module.INSTALL_UV]

    def test_the_environment_step_takes_this_way(self, under, monkeypatch, tmp_path):
        module = under("Darwin")
        monkeypatch.setattr(module, "ROOT", tmp_path)
        monkeypatch.setattr(module.shutil, "which", lambda _name: None)
        asked = []
        monkeypatch.setattr(module, "install_uv", lambda _ctx, because: asked.append(because))
        monkeypatch.setattr(module, "install_package", lambda *_: pytest.fail("Homebrew"))
        monkeypatch.setattr(module, "run_job", lambda *_a, **_k: None)
        with pytest.raises(SystemExit):
            module.environment_step(self.Context(consent=False), "whisper.cpp")
        assert len(asked) == 1


def _an_interpreter_older_than_310():
    """The Python a Mac ships without Homebrew (3.9), when this machine has it."""
    for candidate in ("/usr/bin/python3", "python3.9"):
        found = shutil.which(candidate)
        if found is None:
            continue
        said = subprocess.run(
            [found, "-c", "import sys; print(sys.version_info < (3, 10))"],
            capture_output=True, text=True, check=False,
        ).stdout.strip()
        if said == "True":
            return found
    return None


class TestOnThePythonAMacShipsWith:
    """The documented command is `python3 tools/install.py`.

    Measured: on a Mac without Homebrew, python3 is Apple's 3.9, and since a
    `bool | None` annotation the installer stopped at import, before printing
    a single line. The macOS runners carry that same 3.9 as /usr/bin/python3.
    """

    def test_the_check_runs_to_its_end(self, tmp_path):
        interpreter = _an_interpreter_older_than_310()
        if interpreter is None:
            pytest.skip("no Python older than 3.10 on this machine")
        # A clone of its own, with no environment. In one that has a .venv the
        # check's last step runs the whole suite, this test included, which
        # runs the check again: measured on the macOS runner, it never ended.
        clone = tmp_path / "clone"
        shutil.copytree(RACINE / "src", clone / "src")
        (clone / "tools").mkdir()
        shutil.copy(RACINE / "tools/install.py", clone / "tools")
        try:
            done = subprocess.run(
                [interpreter, "-I", "-u", str(clone / "tools/install.py"), "--verifier"],
                capture_output=True, text=True, check=False, stdin=subprocess.DEVNULL,
                env={**os.environ, "HOME": str(tmp_path)}, timeout=120,
            )
        except subprocess.TimeoutExpired as stalled:
            # Unbuffered, so what it printed names the step it stopped on.
            pytest.fail(f"--verifier stalled after:\n{stalled.stdout}")
        assert "Traceback" not in done.stderr, done.stderr
        assert "environnement absent : vérification impossible" in done.stdout, done.stdout
