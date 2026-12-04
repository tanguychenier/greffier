"""La configuration : valeurs par défaut, .env, environnement, TOML."""

import re
from functools import reduce
from pathlib import Path
from typing import ClassVar

import pytest

from greffier.adapters.configuration import Config


@pytest.fixture(autouse=True)
def without_an_environment(monkeypatch, tmp_path):
    """Isolates every test from the machine it runs on.

    Without it the developer's own settings, the ones living in
    ~/.config/greffier, are read by the TOML source and the tests pass or fail
    depending on the machine.
    """
    import os

    for key in list(os.environ):
        if key.startswith("GREFFIER_"):
            monkeypatch.delenv(key)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("APPDATA", str(tmp_path / "config"))
    monkeypatch.chdir(tmp_path)


class TestTheDefaults:
    def test_a_fresh_configuration_has_no_minutes_writer(self):
        assert Config().minutes.engine == "aucun"

    def test_a_machine_with_no_settings_works(self):
        config = Config()
        assert config.transcription.language == "fr"
        assert config.audio.maximum_length == 14_400
        assert config.speakers.people is None

    def test_an_empty_vocabulary_produces_no_seed(self):
        assert Config().transcription.prompt_seed == ""

    def test_the_vocabulary_becomes_a_seed(self):
        config = Config(transcription={"vocabulaire": ["Jira", "recette"]})
        assert "Jira, recette" in config.transcription.prompt_seed


class TestWhichModelWritesTheMinutes:
    """Which model writes them, and why it is not the most powerful one."""

    def test_claude_takes_the_second_of_the_range_by_default(self):
        """Writing up from an already attributed transcription is summarising: the top of
        the range returns the same document while eating a quota much faster. The
        choice stays open, both ways.
        """
        assert Config(minutes={"moteur": "claude"}).minutes.effective_model == "opus"

    def test_an_explicit_setting_wins(self):
        config = Config(minutes={"moteur": "claude", "modele": "fable"})
        assert config.minutes.effective_model == "fable"

    def test_ollama_has_its_own_default(self):
        """A Claude Code alias means nothing to Ollama, nor the other way round."""
        assert Config(minutes={"moteur": "ollama"}).minutes.effective_model == "qwen3:8b"

    def test_with_no_writer_there_is_no_model(self):
        assert Config(minutes={"moteur": "aucun"}).minutes.effective_model == ""

    def test_the_model_can_be_set_from_the_environment(self):
        """To force it for one command, without touching the file."""
        import os

        os.environ["GREFFIER_MINUTES__MODEL"] = "sonnet"
        try:
            assert Config().minutes.effective_model == "sonnet"
        finally:
            del os.environ["GREFFIER_MINUTES__MODEL"]


class TestTheLanguage:
    """The language code, and what its absence means."""

    def test_french_by_default(self):
        """Announcing it beats making it guess when it is known."""
        assert Config().transcription.language == "fr"

    def test_empty_means_detect_it(self):
        """The same convention as an empty mic: the machine is left to decide."""
        assert Config(transcription={"langue": ""}).transcription.language == ""


class TestTheLookOfTheWindow:
    def test_the_theme_follows_the_system_by_default(self):
        """An application that imposes its taste clashes with the rest of the screen."""
        assert Config().appearance.theme == "systeme"

    def test_the_theme_can_be_forced(self):
        assert Config(appearance={"theme": "sombre"}).appearance.theme == "sombre"


class TestWhereTheSettingsComeFrom:
    def test_the_environment_comes_first(self, monkeypatch):
        monkeypatch.setenv("GREFFIER_MINUTES__ENGINE", "ollama")
        assert Config().minutes.engine == "ollama"

    def test_an_env_file_is_read(self, tmp_path, monkeypatch):
        (tmp_path / ".env").write_text(
            "GREFFIER_MINUTES__RECIPIENT=moi@exemple.fr\n", encoding="utf-8"
        )
        monkeypatch.chdir(tmp_path)
        assert Config().minutes.recipient == "moi@exemple.fr"

    def test_the_environment_wins_over_the_env_file(self, tmp_path, monkeypatch):
        """It must be possible to force a setting for one command."""
        (tmp_path / ".env").write_text("GREFFIER_MINUTES__ENGINE=claude\n", encoding="utf-8")
        monkeypatch.chdir(tmp_path)
        monkeypatch.setenv("GREFFIER_MINUTES__ENGINE", "aucun")
        assert Config().minutes.engine == "aucun"

    def test_lists_are_given_as_json(self, monkeypatch):
        monkeypatch.setenv("GREFFIER_SPEAKERS__NOT_FIRST_NAMES", '["Copernic","Trello"]')
        assert Config().speakers.not_first_names == ["Copernic", "Trello"]

    def test_an_explicit_toml_file_is_read(self, tmp_path):
        file = tmp_path / "config.toml"
        file.write_text(
            '[compte_rendu]\nmoteur = "ollama"\nmodele = "qwen3:8b"\n', encoding="utf-8"
        )
        config = Config.load(file)
        assert (config.minutes.engine, config.minutes.model) == ("ollama", "qwen3:8b")

    def test_a_missing_file_is_not_an_error(self, tmp_path):
        """Cas d'un poste qui vient d'installer."""
        assert Config.load(tmp_path / "nulle-part.toml").minutes.engine == "aucun"

    def test_an_unreadable_file_is_an_error(self, tmp_path):
        """Better to say so than to apply something other than what is written."""
        file = tmp_path / "casse.toml"
        file.write_text("[compte_rendu\nmoteur =", encoding="utf-8")
        with pytest.raises(ValueError, match="illisible"):
            Config.load(file)


class TestAFileOnTheMachineAndAVariable:
    """The header written into every config.toml promises the variable wins.

    It did not. The file spells a setting in French -- `compte_rendu.moteur` --
    and `GREFFIER_MINUTES__ENGINE` spells the same one in English: two keys that
    never met, so the file won whatever the order of the sources, and forcing a
    setting for one command was impossible on any machine already configured.
    """

    @staticmethod
    def _a_file(tmp_path: Path, contents: str) -> None:
        folder = tmp_path / "config/greffier"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "config.toml").write_text(contents, encoding="utf-8")

    def test_the_variable_wins_over_the_file(self, tmp_path, monkeypatch):
        self._a_file(tmp_path, '[compte_rendu]\nmoteur = "claude"\n')
        monkeypatch.setenv("GREFFIER_MINUTES__ENGINE", "ollama")
        assert Config().minutes.engine == "ollama"

    def test_what_the_file_alone_carries_is_kept(self, tmp_path, monkeypatch):
        """Forcing one setting must not drop the rest of its section."""
        self._a_file(
            tmp_path,
            '[compte_rendu]\nmoteur = "claude"\ndestinataire = "equipe@exemple.fr"\n',
        )
        monkeypatch.setenv("GREFFIER_MINUTES__ENGINE", "ollama")
        config = Config()
        assert config.minutes.engine == "ollama"
        assert config.minutes.recipient == "equipe@exemple.fr"

    def test_the_file_on_its_own_is_still_read(self, tmp_path):
        """The French keys are the ones machines have already written."""
        self._a_file(tmp_path, '[transcription]\nlangue = "en"\nmoteur = "whisper.cpp"\n')
        config = Config()
        assert config.transcription.language == "en"
        assert config.transcription.engine == "whisper.cpp"

    def test_a_key_that_matches_no_field_is_left_alone(self, tmp_path):
        """A setting from a later version: ignored, never a crash."""
        self._a_file(tmp_path, '[compte_rendu]\nmoteur = "ollama"\ninvente = 3\n')
        assert Config().minutes.engine == "ollama"


class TestWhereThingsLive:
    def test_the_subfolders_follow_from_the_data_folder(self, tmp_path):
        config = Config(paths={"donnees": tmp_path})
        assert config.paths.recordings == tmp_path / "enregistrements"
        assert config.paths.voice_bank == tmp_path / "banque-de-voix"

    def test_the_data_path_is_a_setting(self, monkeypatch):
        monkeypatch.setenv("GREFFIER_PATHS__DATA", "/ailleurs")
        assert Config().paths.data == Path("/ailleurs")


class TestTheAssistantIsOnByDefault:
    """It follows the meeting and answers: that is its job.

    The day the window stopped exposing this setting, keeping one button for the
    voice alone, nothing could switch it on any more. The assistant did not answer
    and nobody could know why. Found out during a meeting, which is the worst
    moment.
    """

    def test_it_is_on_with_nothing_set(self):
        from greffier.adapters.configuration import Config

        assert Config().assistant.active

    def test_but_it_does_not_speak_of_its_own_accord(self):
        """Answering carries no risk; speaking unprompted is a decision."""
        from greffier.adapters.configuration import Config

        assistant = Config().assistant
        assert not assistant.initiative
        assert not assistant.demander_les_voix


class TestTheFirstNamesThatWereTested:
    """A list and not a free text field.

    A first name typed at random is not necessarily returned by the transcription
    model, and nothing would tell whoever typed it: they would be calling into the
    void. Each of these passed four trials, two turns of phrase and two synthetic
    voices, and five traps, sentences without the name.
    """

    def test_every_first_name_carries_a_voice(self):
        from greffier.adapters.configuration import FIRST_NAMES, KINDS

        assert FIRST_NAMES, "la liste est vide"
        assert all(speaker_index in KINDS for speaker_index in FIRST_NAMES.values())

    def test_both_genders_are_offered(self):
        """Otherwise the choice is not one."""
        from greffier.adapters.configuration import FIRST_NAMES

        assert set(FIRST_NAMES.values()) == {0, 1}

    def test_the_first_name_sets_its_voice(self):
        from greffier.adapters.configuration import AssistantSettings

        assert AssistantSettings(name="Lucie").effective_speaker == 0
        assert AssistantSettings(name="Martin").effective_speaker == 1

    def test_a_name_outside_the_list_keeps_the_setting(self):
        """Le fichier de configuration autorise un prénom libre."""
        from greffier.adapters.configuration import AssistantSettings

        assert AssistantSettings(name="Aurélien", speaker_index=1).effective_speaker == 1

    def test_no_dropped_name_lingers_in_the_list(self):
        """"Élise" fires on "elle a lu ci et ça", measured.

        "Greffier" itself is dropped for the same reason: "le greffe du tribunal" was
        enough to call it.
        """
        from greffier.adapters.configuration import FIRST_NAMES

        assert "Élise" not in FIRST_NAMES
        assert "Greffier" not in FIRST_NAMES

    def test_every_first_name_recognises_itself(self):
        """The minimal check: the calling rule has to see it in a sentence."""
        from greffier.adapters.configuration import FIRST_NAMES
        from greffier.domain.participation import called_by_name

        for first_name in FIRST_NAMES:
            assert called_by_name(f"{first_name}, tu peux noter ça ?", first_name), first_name

    def test_no_first_name_fires_on_an_ordinary_sentence(self):
        from greffier.adapters.configuration import FIRST_NAMES
        from greffier.domain.participation import called_by_name

        traps = [
            "on passe au point suivant, la recette est terminée",
            "il faut qu'on parle du budget et des livraisons",
            "le sprint avance bien, la merge request est prête",
            "elle a lu ci et ça dans la documentation",
            "on a vu ça lundi avec l'équipe de Bordeaux",
        ]
        for first_name in FIRST_NAMES:
            for trap in traps:
                assert not called_by_name(trap, first_name), f"{first_name} sur « {trap} »"


class TestTheKeysOfTheFileNeverMove:
    """The settings file on a machine has to stay readable.

    Every field carries a `validation_alias`: the name of the field in Python can
    move to English without the key in the file changing. An update that made a
    machine's `config.toml` unreadable would wipe its settings in silence, and
    there is no reason to put anybody through that.
    """

    #: A file as a machine carries one today.
    EXISTING = """
[audio]
micro = "Micro MacBook Pro"

[transcription]
moteur = "whisper.cpp"
modele = "large-v3"
vocabulaire = ["Jira", "recette"]

[compte_rendu]
moteur = "claude"
destinataire = "moi@exemple.fr"
delai = 1800

[assistant]
actif = true
nom = "Lucie"
voix = "kokoro"
initiative = false

[apparence]
theme = "sombre"
"""

    def _config_in(self, tmp_path):
        from greffier.adapters.configuration import Config

        file = tmp_path / "config.toml"
        file.write_text(self.EXISTING, encoding="utf-8")
        return Config.load(file)

    def test_every_section_is_read_back(self, tmp_path):
        config = self._config_in(tmp_path)
        assert config.audio.mic == "Micro MacBook Pro"
        assert config.transcription.model == "large-v3"
        assert config.transcription.vocabulary == ["Jira", "recette"]
        assert config.minutes.recipient == "moi@exemple.fr"
        assert config.minutes.timeout == 1800
        assert config.assistant.name == "Lucie"
        assert config.assistant.voice == "kokoro"
        assert config.assistant.active is True
        assert config.assistant.initiative is False
        assert config.appearance.theme == "sombre"

    def test_the_keys_written_back_are_the_same(self, tmp_path):
        """What is written back has to be readable again: that is the real cycle."""
        from greffier.adapters.configuration import Config, render

        rendered = render(self._config_in(tmp_path))
        second = tmp_path / "encore.toml"
        second.write_text(rendered, encoding="utf-8")
        reread_one = Config.load(second)
        assert reread_one.assistant.name == "Lucie"
        assert reread_one.minutes.recipient == "moi@exemple.fr"
        assert reread_one.appearance.theme == "sombre"

    def test_an_unknown_key_does_not_bring_it_down(self, tmp_path):
        """A setting removed from one version to the next must break nothing."""
        from greffier.adapters.configuration import Config

        file = tmp_path / "config.toml"
        file.write_text('[assistant]\nnom = "Alice"\nreglage_disparu = 3\n',
                           encoding="utf-8")
        assert Config.load(file).assistant.name == "Alice"


def _setting(config: Config, path: str) -> object:
    """`minutes.engine` read on the config."""
    return reduce(getattr, path.split("."), config)


class TestTheFrenchSpellingOfAVariable:
    """`.env.exemple` says GREFFIER_COMPTE_RENDU__MOTEUR; under the prefix,
    pydantic-settings looked the setting up under GREFFIER_MINUTES__ENGINE
    alone, and the French variable was silently ignored (measured:
    minutes.engine stayed « claude »)."""

    @pytest.mark.parametrize(("variable", "value", "setting", "expected"), [
        ("GREFFIER_COMPTE_RENDU__MOTEUR", "ollama", "minutes.engine", "ollama"),
        ("GREFFIER_TRANSCRIPTION__LANGUE", "en", "transcription.language", "en"),
        ("GREFFIER_CHEMINS__DONNEES", "/ailleurs", "paths.data", Path("/ailleurs")),
        ("GREFFIER_COURRIEL__CERTIFICAT", "/pem/autorite.pem",
         "email.certificate", "/pem/autorite.pem"),
    ])
    def test_a_french_variable_reaches_its_field(
            self, monkeypatch, variable, value, setting, expected):
        monkeypatch.setenv(variable, value)
        assert _setting(Config(), setting) == expected

    def test_the_english_spelling_still_works(self, monkeypatch):
        monkeypatch.setenv("GREFFIER_MINUTES__ENGINE", "ollama")
        monkeypatch.setenv("GREFFIER_EMAIL__CERTIFICATE", "/pem/autorite.pem")
        config = Config()
        assert config.minutes.engine == "ollama"
        assert config.email.certificate == "/pem/autorite.pem"

    def test_an_env_file_in_french_is_read(self, tmp_path):
        (tmp_path / ".env").write_text(
            "GREFFIER_COMPTE_RENDU__MOTEUR=ollama\nGREFFIER_COURRIEL__SERVEUR=smtp.exemple.fr\n",
            encoding="utf-8",
        )
        config = Config()
        assert config.minutes.engine == "ollama"
        assert config.email.server == "smtp.exemple.fr"

    def test_the_environment_wins_over_the_env_file_in_french_too(self, tmp_path, monkeypatch):
        (tmp_path / ".env").write_text("GREFFIER_COMPTE_RENDU__MOTEUR=ollama\n", encoding="utf-8")
        monkeypatch.setenv("GREFFIER_COMPTE_RENDU__MOTEUR", "aucun")
        assert Config().minutes.engine == "aucun"

    def test_given_both_spellings_the_field_name_wins(self, monkeypatch):
        """The English name is the field's own, the French one its translation:
        a translation never overrides the original."""
        monkeypatch.setenv("GREFFIER_MINUTES__ENGINE", "claude")
        monkeypatch.setenv("GREFFIER_COMPTE_RENDU__MOTEUR", "ollama")
        assert Config().minutes.engine == "claude"

    @pytest.mark.parametrize("order", [
        ("GREFFIER_MINUTES__MOTEUR", "GREFFIER_COMPTE_RENDU__MOTEUR"),
        ("GREFFIER_COMPTE_RENDU__MOTEUR", "GREFFIER_MINUTES__MOTEUR"),
    ])
    def test_between_two_translations_the_nearer_to_the_field_names_wins(
            self, monkeypatch, order):
        """Two French spellings of one setting: the section decides before the
        key, so MINUTES__MOTEUR beats COMPTE_RENDU__MOTEUR, and the order the
        environment holds them in has no say (measured before: it had)."""
        values = {"GREFFIER_MINUTES__MOTEUR": "claude", "GREFFIER_COMPTE_RENDU__MOTEUR": "ollama"}
        for name in order:
            monkeypatch.delenv(name, raising=False)
        for name in order:
            monkeypatch.setenv(name, values[name])
        assert Config().minutes.engine == "claude"

    def test_between_sources_the_rank_still_decides(self, tmp_path, monkeypatch):
        """The environment beats the .env file whatever the spelling on either side."""
        (tmp_path / ".env").write_text("GREFFIER_MINUTES__ENGINE=claude\n", encoding="utf-8")
        monkeypatch.setenv("GREFFIER_COMPTE_RENDU__MOTEUR", "ollama")
        assert Config().minutes.engine == "ollama"

    def test_a_variable_naming_no_section_is_left_alone(self, monkeypatch):
        monkeypatch.setenv("GREFFIER_NULLE_PART__X", "1")
        assert Config().minutes.engine == "aucun"


EXAMPLE = Path(__file__).resolve().parents[2] / ".env.exemple"


class TestTheExampleEnvFile:
    """Every variable .env.exemple documents is one the code honours."""

    #: What each documented variable sets: a value that is not the default, the
    #: setting it lands on, and what is read back.
    DOCUMENTED: ClassVar[dict[str, tuple[str, str, object]]] = {
        "GREFFIER_COMPTE_RENDU__MOTEUR": ("ollama", "minutes.engine", "ollama"),
        "GREFFIER_COMPTE_RENDU__MODELE": ("qwen3:8b", "minutes.model", "qwen3:8b"),
        "GREFFIER_COMPTE_RENDU__DESTINATAIRE": (
            "moi@exemple.fr", "minutes.recipient", "moi@exemple.fr"),
        "GREFFIER_TRANSCRIPTION__LANGUE": ("en", "transcription.language", "en"),
        "GREFFIER_TRANSCRIPTION__VOCABULAIRE": (
            '["Jira","GitLab"]', "transcription.vocabulary", ["Jira", "GitLab"]),
        "GREFFIER_LOCUTEURS__PAS_DES_PRENOMS": (
            '["Copernic"]', "speakers.not_first_names", ["Copernic"]),
        "GREFFIER_LOCUTEURS__PERSONNES": ("6", "speakers.people", 6),
        "GREFFIER_AUDIO__ENTREE": ("Salle", "audio.input", "Salle"),
        "GREFFIER_AUDIO__SORTIE": ("Casque", "audio.output", "Casque"),
        "GREFFIER_AUDIO__BOUCLE": ("Mixage stéréo", "audio.loopback", "Mixage stéréo"),
        "GREFFIER_COURRIEL__SERVEUR": ("smtp.exemple.fr", "email.server", "smtp.exemple.fr"),
        "GREFFIER_COURRIEL__PORT": ("2525", "email.port", 2525),
        "GREFFIER_COURRIEL__UTILISATEUR": ("moi@exemple.fr", "email.user", "moi@exemple.fr"),
        "GREFFIER_COURRIEL__CERTIFICAT": (
            "/pem/autorite.pem", "email.certificate", "/pem/autorite.pem"),
        "GREFFIER_CHEMINS__MODELES": ("/modeles", "paths.models", Path("/modeles")),
        "GREFFIER_CHEMINS__DONNEES": ("/donnees", "paths.data", Path("/donnees")),
    }

    @pytest.mark.parametrize("configured", [None, "claude", "ollama"])
    def test_the_example_leaves_the_writer_choice_to_settings(self, tmp_path, configured):
        from greffier.locations import config_folder

        (tmp_path / ".env").write_bytes(EXAMPLE.read_bytes())
        if configured:
            folder = config_folder()
            folder.mkdir(parents=True)
            (folder / "config.toml").write_text(
                f'[compte_rendu]\nmoteur = "{configured}"\nmodele = "personnalise"\n',
                encoding="utf-8",
            )
        config = Config.load()
        assert config.minutes.engine == (configured or "aucun")
        assert config.minutes.model == ("personnalise" if configured else "")

    def test_every_documented_variable_has_its_proof_here(self):
        documented = set(re.findall(r"(GREFFIER_[A-Z_]+)=", EXAMPLE.read_text(encoding="utf-8")))
        assert documented == set(self.DOCUMENTED) | {"GREFFIER_SMTP_MOT_DE_PASSE"}

    @pytest.mark.parametrize("variable", sorted(DOCUMENTED))
    def test_a_documented_variable_is_honoured(self, monkeypatch, variable):
        value, setting, expected = self.DOCUMENTED[variable]
        monkeypatch.setenv(variable, value)
        assert _setting(Config(), setting) == expected

    def test_the_password_is_read_by_the_sender(self, monkeypatch):
        from greffier.adapters.email import SmtpSender

        monkeypatch.setenv("GREFFIER_SMTP_MOT_DE_PASSE", "secret")
        assert SmtpSender(server="smtp.exemple.fr").password == "secret"
