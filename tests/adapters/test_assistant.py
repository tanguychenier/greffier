"""The first-configuration assistant, with simulated answers."""

import json
import os

import pytest

from greffier.adapters import assistant_terminal as assistant
from greffier.adapters import system_diagnostic as diagnostic


@pytest.fixture(autouse=True)
def isolated_configuration(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "config"))
    for key in list(os.environ):
        if key.startswith("GREFFIER_"):
            monkeypatch.delenv(key)


class ScriptedDialogue:
    """Replays a conversation written in advance, and keeps what was said."""

    def __init__(self, answers=None, confirmations=None, choice=None):
        self.answers = list(answers or [])
        self.confirmations = list(confirmations or [])
        self.choice = list(choice or [])
        self.displayed = []

    def ask(self, _question, defect=""):
        return self.answers.pop(0) if self.answers else defect

    def confirm(self, _question, defect=True):
        return self.confirmations.pop(0) if self.confirmations else defect

    def show(self, text):
        self.displayed.append(text)

    def choose(self, _question, options, defect):
        return self.choice.pop(0) if self.choice else options[defect][0]

    def dialogue(self):
        return assistant.Dialogue(
            ask=self.ask, confirm=self.confirm,
            show=self.show, choose=self.choose,
        )

    @property
    def everything_said(self):
        return "\n".join(self.displayed)


def recorder(memory_=16.0, disk=100.0, system="Darwin"):
    return diagnostic.Recorder(
        system=system, architecture="arm64", memory_gb=memory_,
        free_disk_gb=disk, speedup="metal",
    )


def state(readings=None, **infos):
    return diagnostic.Diagnostic(recorder=recorder(**infos), readings=readings or [])


class TestChoosingTheTranscriptionModel:
    def test_a_comfortable_machine_takes_the_large_model(self):
        assert recorder(memory_=36).advised_model == "large-v3-turbo"

    def test_a_modest_machine_takes_a_smaller_model(self):
        """Offering the biggest everywhere would bog the machine down in a meeting."""
        assert recorder(memory_=6).advised_model == "medium"
        assert recorder(memory_=2).advised_model == "small"

    def test_outside_macos_the_large_model_has_another_name(self):
        assert recorder(memory_=32, system="Linux").advised_model == "large-v3"

    def test_the_chosen_model_lands_in_the_settings(self):
        simulated = ScriptedDialogue()
        answers = assistant.Answers()
        assistant.hardware_step(simulated.dialogue(), state(memory_=4), answers)
        assert answers.values["GREFFIER_TRANSCRIPTION__MODEL"] == "medium"


class TestHowTheMinutesAreDelivered:
    def test_by_email_through_outlook_asks_for_no_password(self, monkeypatch):
        """The account is already signed in: nothing to store, and that is better."""
        monkeypatch.setattr(diagnostic, "outlook_present", lambda: True)
        simulated = ScriptedDialogue(confirmations=[True], answers=["josiane@exemple.fr"])
        answers = assistant.Answers()
        assistant.delivery_step(simulated.dialogue(), state(), answers)
        assert answers.values["GREFFIER_MINUTES__RECIPIENT"] == "josiane@exemple.fr"
        assert "GREFFIER_EMAIL__SERVER" not in answers.values
        assert any("Automatisation" in action for action in answers.to_do)

    def test_by_email_without_outlook_asks_for_the_server(self, monkeypatch):
        monkeypatch.setattr(diagnostic, "outlook_present", lambda: False)
        simulated = ScriptedDialogue(
            confirmations=[True],
            answers=["moi@exemple.fr", "smtp.exemple.fr", "587", "moi@exemple.fr"],
        )
        answers = assistant.Answers()
        assistant.delivery_step(simulated.dialogue(), state(), answers)
        assert answers.values["GREFFIER_EMAIL__SERVER"] == "smtp.exemple.fr"

    def test_the_password_is_never_written_down(self, monkeypatch):
        monkeypatch.setattr(diagnostic, "outlook_present", lambda: False)
        simulated = ScriptedDialogue(
            confirmations=[True],
            answers=["moi@exemple.fr", "smtp.exemple.fr", "587", "moi"],
        )
        answers = assistant.Answers()
        assistant.delivery_step(simulated.dialogue(), state(), answers)
        assert not any("MOT_DE_PASSE" in key for key in answers.values)
        assert "environnement" in simulated.everything_said

    def test_with_no_email_a_folder_is_chosen(self, tmp_path):
        simulated = ScriptedDialogue(confirmations=[False], answers=[str(tmp_path / "cr")])
        answers = assistant.Answers()
        assistant.delivery_step(simulated.dialogue(), state(), answers)
        assert answers.values["GREFFIER_PATHS__DATA"] == str(tmp_path)
        assert answers.values["GREFFIER_MINUTES__RECIPIENT"] == ""


class TestWhoWritesTheMinutes:
    def test_a_missing_writer_is_offered_for_installation(self, monkeypatch):
        monkeypatch.setattr(diagnostic, "claude_installed", lambda: False)
        monkeypatch.setattr(diagnostic, "claude_signed_in", lambda: False)
        simulated = ScriptedDialogue(choice=["claude"])
        answers = assistant.Answers()
        assistant.writer_step(simulated.dialogue(), state(), answers)
        assert any("install" in action for action in answers.to_do)
        assert answers.installations == []

    def test_a_writer_installed_but_not_signed_in_is_flagged(self, monkeypatch):
        """Without this check the failure would come after an hour of transcription, at
        the worst possible moment.
        """
        monkeypatch.setattr(diagnostic, "claude_installed", lambda: True)
        monkeypatch.setattr(diagnostic, "claude_signed_in", lambda: False)
        simulated = ScriptedDialogue(choice=["claude"])
        answers = assistant.Answers()
        assistant.writer_step(simulated.dialogue(), state(), answers)
        assert "aucune session" in simulated.everything_said
        assert any("claude" in action for action in answers.to_do)

    def test_a_ready_claude_session_does_not_activate_the_writer(self, monkeypatch):
        monkeypatch.setattr(diagnostic, "claude_installed", lambda: True)
        monkeypatch.setattr(diagnostic, "claude_signed_in", lambda: True)
        simulated = ScriptedDialogue()
        answers = assistant.Answers()
        assistant.writer_step(simulated.dialogue(), state(), answers)
        assert answers.values["GREFFIER_MINUTES__ENGINE"] == "aucun"
        assert not answers.to_do
        assert not answers.installations

    @pytest.mark.parametrize(("engine", "model"), [("claude", "claude-custom"),
                                                   ("ollama", "a-local-model")])
    def test_an_existing_writer_and_model_remain_selected(self, monkeypatch, engine, model):
        monkeypatch.setenv("GREFFIER_MINUTES__ENGINE", engine)
        monkeypatch.setenv("GREFFIER_MINUTES__MODEL", model)
        monkeypatch.setattr(diagnostic, "claude_installed", lambda: True)
        monkeypatch.setattr(diagnostic, "claude_signed_in", lambda: True)
        monkeypatch.setattr(assistant, "available_models", lambda: ["qwen3:8b"])
        answers = assistant.Answers()
        assistant.writer_step(ScriptedDialogue().dialogue(), state(), answers)
        assert answers.values["GREFFIER_MINUTES__ENGINE"] == engine
        assert answers.values["GREFFIER_MINUTES__MODEL"] == model

    def test_the_model_is_asked_for_and_defaults_to_opus(self, monkeypatch):
        """The second of the range, not the first: writing up from an already attributed
        transcription is summarising, and the top of the range returns the same
        document while eating a quota much faster.
        """
        monkeypatch.setattr(diagnostic, "claude_installed", lambda: True)
        monkeypatch.setattr(diagnostic, "claude_signed_in", lambda: True)
        simulated = ScriptedDialogue(choice=["claude"])
        answers = assistant.Answers()
        assistant.writer_step(simulated.dialogue(), state(), answers)
        assert answers.values["GREFFIER_MINUTES__MODEL"] == "opus"
        assert assistant.CLAUDE_MODELS[0][0] == "opus", "le défaut est le premier proposé"

    def test_another_model_can_be_chosen(self, monkeypatch):
        monkeypatch.setattr(diagnostic, "claude_installed", lambda: True)
        monkeypatch.setattr(diagnostic, "claude_signed_in", lambda: True)
        simulated = ScriptedDialogue(choice=["claude", "haiku"])
        answers = assistant.Answers()
        assistant.writer_step(simulated.dialogue(), state(), answers)
        assert answers.values["GREFFIER_MINUTES__MODEL"] == "haiku"

    def test_with_no_writer_no_model_is_written_down(self, monkeypatch):
        monkeypatch.setattr(diagnostic, "claude_installed", lambda: False)
        monkeypatch.setattr(diagnostic, "claude_signed_in", lambda: False)
        simulated = ScriptedDialogue(confirmations=[False], choice=["aucun"])
        answers = assistant.Answers()
        assistant.writer_step(simulated.dialogue(), state(), answers)
        assert "GREFFIER_MINUTES__MODEL" not in answers.values

    def test_the_models_offered_are_aliases_the_tool_accepts(self):
        """`claude --model` expects an alias (fable, opus, sonnet) or a full name; a
        convenience label passed as it is would make the call fail.
        """
        for key, label_text in assistant.CLAUDE_MODELS:
            assert key == key.lower() and " " not in key
            assert label_text.lower().startswith(key)


class TestTheVocabularyAsked:
    def test_the_vocabulary_doubles_as_an_exclusion_list(self):
        """Sans cela, « merci Copernic » créerait un participant."""
        simulated = ScriptedDialogue(answers=["Copernic, Kanban , Trello"])
        answers = assistant.Answers()
        assistant.vocabulary_step(simulated.dialogue(), state(), answers)
        words = json.loads(answers.values["GREFFIER_TRANSCRIPTION__VOCABULARY"])
        assert words == ["Copernic", "Kanban", "Trello"]
        assert json.loads(answers.values["GREFFIER_SPEAKERS__NOT_FIRST_NAMES"]) == words

    def test_it_can_be_skipped(self):
        simulated = ScriptedDialogue(answers=[""])
        answers = assistant.Answers()
        assistant.vocabulary_step(simulated.dialogue(), state(), answers)
        assert "GREFFIER_TRANSCRIPTION__VOCABULARY" not in answers.values


class TestWritingTheSettingsFile:
    def test_the_regular_wizard_writes_the_writer_where_the_window_can_change_it(
        self, monkeypatch
    ):
        from greffier.adapters.configuration import Config, save_settings

        path = assistant.config_folder() / ".env"
        path.parent.mkdir(parents=True)
        path.write_text("GREFFIER_MINUTES__ENGINE=claude\n", encoding="utf-8")
        monkeypatch.setitem(Config.model_config, "env_file", (".env", str(path)))
        assert Config.load().minutes.engine == "claude"

        answers = assistant.Answers()
        answers.place("GREFFIER_MINUTES__ENGINE", "claude")
        answers.place("GREFFIER_MINUTES__MODEL", "sonnet")
        assert assistant.write(answers) == path

        assert "GREFFIER_MINUTES__ENGINE" not in path.read_text(encoding="utf-8")
        previous = path.with_name(".env.precedent")
        assert "GREFFIER_MINUTES__ENGINE=claude" in previous.read_text(encoding="utf-8")
        chosen = Config.load()
        assert (chosen.minutes.engine, chosen.minutes.model) == ("claude", "sonnet")
        chosen.minutes.engine = "aucun"
        chosen.minutes.model = ""
        save_settings(chosen)
        assert Config.load().minutes.engine == "aucun"

    def test_the_file_produced_is_readable_by_the_settings(self, tmp_path, monkeypatch):
        """The whole loop: the assistant writes, the configuration reads back."""
        from greffier.adapters.configuration import Config

        answers = assistant.Answers()
        answers.place("GREFFIER_MINUTES__ENGINE", "ollama")
        answers.place("GREFFIER_MINUTES__RECIPIENT", "moi@exemple.fr")
        target = assistant.write(answers, tmp_path / ".env")

        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "vide"))
        config = Config()
        assert config.minutes.engine == "ollama"
        assert config.minutes.recipient == "moi@exemple.fr"
        assert target.exists()

    def test_existing_settings_are_kept(self, tmp_path):
        """Nobody's settings are destroyed without a trace."""
        target = tmp_path / ".env"
        target.write_text("GREFFIER_ANCIEN=1\n", encoding="utf-8")
        assistant.write(assistant.Answers(), target)
        assert (tmp_path / ".env.precedent").read_text().strip() == "GREFFIER_ANCIEN=1"


class TestTheWholeWalkthrough:
    def test_from_start_to_end_without_installing_anything(self, monkeypatch):
        monkeypatch.setattr(diagnostic, "claude_installed", lambda: True)
        monkeypatch.setattr(diagnostic, "claude_signed_in", lambda: True)
        monkeypatch.setattr(diagnostic, "outlook_present", lambda: True)
        simulated = ScriptedDialogue(
            confirmations=[True],
            answers=["josiane@exemple.fr", "Copernic, OASIS"],
        )
        answers = assistant.run_chain(simulated.dialogue(), state())
        assert answers.values["GREFFIER_MINUTES__ENGINE"] == "aucun"
        assert answers.values["GREFFIER_MINUTES__RECIPIENT"] == "josiane@exemple.fr"
        assert answers.values["GREFFIER_TRANSCRIPTION__ENGINE"] == "whisper.cpp"
        assert "Copernic" in answers.values["GREFFIER_SPEAKERS__NOT_FIRST_NAMES"]

    def test_a_blocking_gap_is_announced_before_anything_else(self):
        lack = diagnostic.Reading(
            name="ffmpeg", present=False, detail="absent",
            remedy="brew install ffmpeg", is_blocking=True,
        )
        simulated = ScriptedDialogue(confirmations=[False], answers=[""])
        answers = assistant.run_chain(simulated.dialogue(), state(readings=[lack]))
        assert "brew install ffmpeg" in answers.to_do


class TestTheEmailAddress:
    def test_an_invalid_address_is_asked_for_again(self, monkeypatch):
        monkeypatch.setattr(diagnostic, "outlook_present", lambda: True)
        simulated = ScriptedDialogue(confirmations=[True], answers=["pas-une-adresse", "moi@ex.fr"])
        answers = assistant.Answers()
        assistant.delivery_step(simulated.dialogue(), state(), answers)
        assert answers.values["GREFFIER_MINUTES__RECIPIENT"] == "moi@ex.fr"

    def test_with_no_address_it_does_not_claim_it_will_send(self, monkeypatch):
        """Saying "yes to email" then typing nothing produced settings that promised a
        sending and sent nothing.
        """
        monkeypatch.setattr(diagnostic, "outlook_present", lambda: True)
        simulated = ScriptedDialogue(confirmations=[True], answers=["", "", ""])
        answers = assistant.Answers()
        assistant.delivery_step(simulated.dialogue(), state(), answers)
        assert answers.values["GREFFIER_MINUTES__RECIPIENT"] == ""
        assert "restera simplement sur le disque" in simulated.everything_said
