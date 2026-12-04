"""The first-run configuration assistant.

It observes the machine rather than asking about it, and says what follows.
Every question it does ask is one no observation can answer.
"""

from __future__ import annotations

import contextlib
import json
import os
import platform
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from pathlib import Path

from greffier.adapters import system_diagnostic as diagnostic
from greffier.adapters.configuration import CLAUDE_MODELS, Config, Minutes, save_settings
from greffier.adapters.private_files import write_private_text
from greffier.adapters.writer_ollama import available_models
from greffier.domain.languages import LANGUAGES, label_text, name_of, proven
from greffier.domain.recorder import Diagnostic
from greffier.locations import config_folder, data_folder

SYSTEM = platform.system()
WRITER_ENGINE = "GREFFIER_MINUTES__ENGINE"
WRITER_MODEL = "GREFFIER_MINUTES__MODEL"

@dataclass
class Answers:
    """What the assistant retained, ready to become a configuration."""

    values: dict[str, str] = field(default_factory=dict)
    settings: dict[str, dict[str, str]] = field(default_factory=dict)
    to_do: list[str] = field(default_factory=list)
    installations: list[str] = field(default_factory=list)

    def place(self, key: str, value: str) -> None:
        self.values[key] = value

    def set_up(self, section: str, field: str, value: str) -> None:
        """A setting the window must be able to change afterwards."""
        self.settings.setdefault(section, {})[field] = value

    def render_env(self) -> str:
        lines = [
            "# Configuration de Greffier, écrite par « greffier configurer ».",
            "# Relance cette commande à tout moment pour la revoir.",
            "",
        ]
        for key, value in self.values.items():
            lines.append(f"{key}={value}")
        return "\n".join(lines) + "\n"

@dataclass
class Dialogue:
    """The assistant's input and output, replaceable for the tests."""

    ask: Callable[[str, str], str]
    confirm: Callable[[str, bool], bool]
    show: Callable[[str], None]
    choose: Callable[[str, list[tuple[str, str]], int], str]

def language_step(dialogue: Dialogue, _state: Diagnostic, answers: Answers) -> None:
    """Which language meetings are held in, the system's guess first."""
    title = "\nDans quelle langue ?"
    dialogue.show(title)
    defect = _system_language()
    choice = [(code, label_text(code)) for code, _ in LANGUAGES]
    rank = next((i for i, (code, _) in enumerate(choice) if code == defect), 0)
    language = dialogue.choose("Langue des réunions", choice, rank)
    answers.set_up("transcription", "langue", language)

    if language and not proven(language):
        dialogue.show(
            f"\n{name_of(language)} se transcrit et son compte rendu s'écrit, mais la\n"
            "reconnaissance des prénoms n'y est pas éprouvée : elle reste éteinte,\n"
            "et les voix se nomment une fois dans l'onglet Voix. Les motifs\n"
            "français, laissés actifs, n'échoueraient pas, ils inventeraient des\n"
            "participants."
        )

    document = dialogue.choose(
        "Langue du compte rendu",
        [("", "La même que la réunion")] + [(code, name_of(code)) for code, _ in LANGUAGES if code],
        0,
    )
    answers.set_up("compte_rendu", "langue", document)

def _system_language() -> str:
    """The two-letter code the system announces."""
    for variable in ("LC_ALL", "LC_MESSAGES", "LANG"):
        value = os.environ.get(variable, "")
        if value:
            code = value.split(".")[0].split("_")[0].lower()
            if code in dict(LANGUAGES):
                return code
    return "fr"

def hardware_step(dialogue: Dialogue, state: Diagnostic, answers: Answers) -> None:
    """Observes the machine and announces what follows from it."""
    recorder = state.recorder
    dialogue.show(
        f"Machine : {recorder.system} {recorder.architecture}, "
        f"{recorder.memory_gb:.0f} Go de mémoire, calcul « {recorder.speedup} »."
    )
    for the_reading in state.readings:
        mark = "✓" if the_reading.present else ("✗" if the_reading.is_blocking else "⚠")
        dialogue.show(f"  {mark} {the_reading.name}, {the_reading.detail}")

    if state.blocking:
        dialogue.show("\nÀ régler avant de continuer :")
        for the_reading in state.blocking:
            dialogue.show(f"  • {the_reading.name} : {the_reading.remedy}")
            answers.to_do.append(the_reading.remedy)

    answers.place("GREFFIER_TRANSCRIPTION__MODEL", recorder.advised_model)
    answers.place(
        "GREFFIER_TRANSCRIPTION__ENGINE",
        "whisper.cpp" if recorder.system == "Darwin" else "faster-whisper",
    )

def writer_step(dialogue: Dialogue, _state: Diagnostic, answers: Answers) -> None:
    """Select a writer before asking for its account or model."""
    dialogue.show("\nQui rédige le compte rendu")
    current = Minutes()
    with contextlib.suppress(OSError, ValueError):
        current = Config.load().minutes
    choices = [
        ("aucun", "Aucun : transcription et relevé local à la demande"),
        ("claude", "Claude Code : la transcription est envoyée à l'API Anthropic"),
        ("ollama", "Ollama : rédige sur ce poste"),
    ]
    default = next((i for i, (key, _) in enumerate(choices) if key == current.engine), 0)
    engine = dialogue.choose("Rédacteur du compte rendu", choices, default)
    answers.place(WRITER_ENGINE, engine)
    preferred_model = current.model if engine == current.engine else ""

    if engine == "claude":
        _prepare_claude(dialogue, answers)
        answers.place(WRITER_MODEL, _claude_model(dialogue, preferred_model))
    elif engine == "ollama":
        answers.place(WRITER_MODEL, _ollama_model(dialogue, answers, preferred_model))


def _prepare_claude(dialogue: Dialogue, answers: Answers) -> None:
    if not diagnostic.claude_installed():
        dialogue.show("Claude Code doit être installé pour utiliser ce rédacteur.")
        command = diagnostic.CLAUDE_INSTALL_COMMAND.get(SYSTEM, "")
        if command and dialogue.confirm(f"L'installer maintenant ? ({command})", False):
            dialogue.show(f"$ {command}")
            # The fixed platform command uses a pipe and was just confirmed.
            subprocess.run(command, shell=True, check=False)  # noqa: S602
            answers.installations.append("Claude Code")
        elif command:
            answers.to_do.append(command)

    if diagnostic.claude_installed() and not diagnostic.claude_signed_in():
        dialogue.show(
            "Claude Code est installé mais aucune session n'est ouverte.\n"
            "Lancez « claude » et connectez-vous pour activer la rédaction."
        )
        answers.to_do.append("claude   # puis se connecter à l'abonnement")


def _claude_model(dialogue: Dialogue, preferred: str) -> str:
    """Which model Claude Code should write with."""
    choices = list(CLAUDE_MODELS)
    if preferred and preferred not in dict(choices):
        choices.append((preferred, preferred))
    default = next((i for i, (key, _) in enumerate(choices) if key == preferred), 0)
    return dialogue.choose("Modèle qui rédige", choices, default)


def _ollama_model(dialogue: Dialogue, answers: Answers, preferred: str) -> str:
    present_line = available_models()
    if present_line:
        dialogue.show(f"Modèles déjà présents : {', '.join(present_line[:5])}")
        return dialogue.ask("Lequel utiliser", preferred or present_line[0])
    model = preferred or Minutes.OLLAMA_DEFAULT
    answers.to_do.append(f"ollama pull {model}")
    return model

def delivery_step(dialogue: Dialogue, _state: Diagnostic, answers: Answers) -> None:
    """By email, or into a folder?"""
    dialogue.show("\nOù arrive le compte rendu")

    if not dialogue.confirm("Le recevoir par courriel ?", True):
        defect = str(data_folder() / "comptes-rendus")
        folder = dialogue.ask("Dans quel dossier l'enregistrer", defect)
        answers.place("GREFFIER_PATHS__DATA", str(Path(folder).expanduser().parent))
        answers.place("GREFFIER_MINUTES__RECIPIENT", "")
        return

    address = ""
    for _ in range(3):
        address = dialogue.ask("À quelle adresse", "").strip()
        if "@" in address:
            break
        dialogue.show("Il faut une adresse contenant « @ ».")
    if "@" not in address:
        dialogue.show("Sans adresse, le compte rendu restera simplement sur le disque.")
        answers.place("GREFFIER_MINUTES__RECIPIENT", "")
        return
    answers.place("GREFFIER_MINUTES__RECIPIENT", address)

    if diagnostic.outlook_present():
        dialogue.show(
            "Outlook est installé : Greffier passera par lui. Aucun mot de passe\n"
            "à saisir, votre compte est déjà authentifié.\n"
            "macOS demandera une autorisation d'automatisation au premier envoi."
        )
        answers.to_do.append(
            "Autoriser Greffier dans Réglages ▸ Confidentialité ▸ Automatisation ▸ Outlook"
        )
        return

    dialogue.show("Pas d'Outlook détecté : il faut un serveur d'envoi (SMTP).")
    server = dialogue.ask("Serveur SMTP", "smtp.office365.com")
    answers.place("GREFFIER_EMAIL__SERVER", server)
    answers.place("GREFFIER_EMAIL__PORT", dialogue.ask("Port", "587"))
    user = dialogue.ask("Identifiant", address)
    answers.place("GREFFIER_EMAIL__USER", user)
    dialogue.show(
        "Le mot de passe n'est pas écrit dans la configuration. Fournis-le par\n"
        "l'environnement au moment de l'envoi :\n"
        "    export GREFFIER_SMTP_MOT_DE_PASSE='…'"
    )
    answers.to_do.append("export GREFFIER_SMTP_MOT_DE_PASSE='…'")

def vocabulary_step(dialogue: Dialogue, _state: Diagnostic, answers: Answers) -> None:
    """The setting that changes transcription quality the most."""
    dialogue.show("\nVocabulaire de vos réunions")
    dialogue.show(
        "Les noms de projets, d'outils et d'acronymes que le modèle ne connaît pas.\n"
        "C'est ce qui améliore le plus la transcription des termes rares."
    )
    entry = dialogue.ask("Séparés par des virgules (vide pour passer)", "")
    words = [m.strip() for m in entry.split(",") if m.strip()]
    if words:
        answers.place("GREFFIER_TRANSCRIPTION__VOCABULARY", json.dumps(words, ensure_ascii=False))
        answers.place("GREFFIER_SPEAKERS__NOT_FIRST_NAMES",
                       json.dumps(words, ensure_ascii=False))

STEPS = [language_step, hardware_step, writer_step, delivery_step, vocabulary_step]

def run_chain(dialogue: Dialogue, state: Diagnostic | None = None) -> Answers:
    """Runs the assistant and returns what it retained."""
    state = state or diagnostic.examine(data_folder())
    answers = Answers()
    for step in STEPS:
        step(dialogue, state, answers)
    return answers

def write(answers: Answers, file: Path | None = None) -> Path:
    """Files the configuration where every command reads it."""
    target = file or config_folder() / ".env"
    if file is None and WRITER_ENGINE in answers.values:
        values = answers.values.copy()
        engine = values.pop(WRITER_ENGINE)
        model = values.pop(WRITER_MODEL, "")
        answers = replace(answers, values=values, settings={
            **answers.settings,
            "minutes": {**answers.settings.get("minutes", {}), "engine": engine, "model": model},
        })
    apply_settings(answers)
    if target.exists():
        shutil.copy2(target, target.with_name(target.name + ".precedent"))
    write_private_text(target, answers.render_env())
    return target

def apply_settings(answers: Answers) -> None:
    """Writes into config.toml what the window changed."""
    if not answers.settings:
        return
    config = Config.load()
    for section, champs in answers.settings.items():
        subject_line = getattr(config, section, None)
        if subject_line is None:
            continue
        for attribute, value in champs.items():
            if hasattr(subject_line, attribute):
                setattr(subject_line, attribute, value)
    save_settings(config, save_writer="engine" in answers.settings.get("minutes", {}))
