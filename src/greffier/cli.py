"""Command line.

The command names and their help text stay in French: they are what someone
types and reads. Everything else here is code.
"""

from __future__ import annotations

import contextlib
import platform
import shutil
import subprocess
import sys
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import typer

from greffier.adapters.configuration import Config
from greffier.adapters.notifications import SystemNotifier
from greffier.adapters.voice_bank_files import FileVoiceBank
from greffier.application import tidy as ranger_module
from greffier.application.name_voice import VoiceToName, extract_audio, voices_to_name
from greffier.application.process import ChainStopped, Outcome
from greffier.application.render import regenerate_minutes
from greffier.domain.minutes import title
from greffier.locations import config_folder
from greffier.wiring import (
    assistant_of,
    assistant_voice,
    context,
    follower,
    light_transcriber,
    list_,
    mapper,
    naming,
    recording,
    somebody_speaking,
    store,
    wire_up,
    writer,
)

if TYPE_CHECKING:
    from greffier.domain.sources import Source

application = typer.Typer(
    add_completion=False, help="Enregistre, transcrit et résume vos réunions."
)

def _resume_the_thread(config: Config, identifier: str, the_follower: Any) -> float:
    """Replays the thread already published, and says how far it goes.

    What makes a watch restarted mid-meeting pick up where it left off rather than
    start from nothing: 646 turns recovered at the fiftieth minute.
    """
    from greffier.application.follow import files, read_from, replay

    log, _ = files(config.paths.live, identifier)
    if not log.exists():
        return 0.0
    try:
        lines, _ = read_from(log)
    except OSError:
        return 0.0
    if not lines:
        return 0.0
    thread = replay(lines, the_follower.thread if the_follower is not None else None)
    if not thread.turns:
        return 0.0
    up_to_where = max(t.span.end for t in thread.turns)
    typer.echo(f"  reprise          : {len(thread.turns)} tours déjà publiés, "
               f"transcription reprise à {up_to_where / 60:.0f} min")
    return up_to_where

def _reread_the_buttons() -> tuple[bool, bool]:
    """Where the live tab's two buttons stand: the voice, the initiative.

    Re-read at every slice: the window and the watch are two processes, and the
    configuration file is the only channel between them. A setting the watch reads
    only at startup is a button with no effect.
    """
    settings = Config().assistant
    return settings.voice != "aucun", settings.initiative

def _live_material(
    config: Config, identifier: str, the_follower: Any
) -> Callable[[], str]:
    """What the assistant has in front of it: the thread, the documents, the sources."""
    from greffier.adapters import attachments_file
    from greffier.wiring import company_sources

    sources = company_sources(config)

    def material() -> str:
        thread = str(the_follower.thread.rendered())
        try:
            documents = attachments_file.material(config.paths.pieces, identifier)
        except OSError:
            documents = ""
        if documents:
            thread = (f"{thread}\n\n--- Documents fournis pour cette réunion ---\n"
                      f"{documents}")
        outside = sources.material()
        return f"{thread}\n\n{outside}" if outside else thread

    return material

def _warm_up_aside(*engines: Any) -> None:
    """Opens the models that answer out loud before anyone has spoken.

    The voice takes five to six seconds to open and the live model about
    ten: paid on the first question of the meeting, they were the whole
    wait. Paid here, in threads, they cost the meeting nothing.
    """
    import threading

    for engine in engines:
        if engine is not None and hasattr(engine, "warm"):
            threading.Thread(target=engine.warm, daemon=True).start()

def _namer(
    the_follower: Any, config: Config, identifier: str
) -> Callable[[str, str], bool]:
    """Gives the assistant the power to put a name on a live voice."""
    from greffier.application.follow import ask, files

    _, requests = files(config.paths.live, identifier)

    def name_voice(voice: str, first_name: str) -> bool:
        turn = next(
            (t for t in reversed(the_follower.thread.turns) if t.voice == voice), None)
        if turn is None:
            return False
        try:
            the_follower.thread.correct(turn.number, first_name, whole_voice=True)
            ask(requests, turn.number, first_name, whole_voice=True)
        except (KeyError, ValueError, OSError):
            return False
        return True

    return name_voice

def _targeted_meeting(config: Config, requested: str | None) -> str:
    """The named meeting, or the last one processed."""
    if requested:
        return requested
    known = store(config).list_()
    if not known:
        typer.secho("Aucune réunion traitée. « greffier traiter <audio> » pour commencer.",
                    fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    return known[0]

def _hours_of(config: Config, audio: Path) -> tuple[datetime | None, datetime | None]:
    """This meeting's clock times, when the state kept them."""
    try:
        state = recording(config).read()
    except (OSError, ValueError):
        return (None, None)
    if state.identifier != audio.stem:
        return (None, None)
    return (state.start, state.ended_at)

def _locations(config: Config) -> ranger_module.Places:
    """Where a meeting's pieces live, according to the configuration."""
    return ranger_module.Places(
        meetings=config.paths.data / "reunions",
        recordings=config.paths.recordings,
        transcripts=config.paths.transcripts,
        minutes_folder=config.paths.minutes_folder,
        live=config.paths.live,
        propositions=config.paths.propositions,
        questions=config.paths.questions,
        conversations=config.paths.conversations,
        pieces=config.paths.pieces,
    )

def _everywhere(config: Config) -> Any:
    """Where a person can have been written down, according to the configuration."""
    from greffier.application.erase_person import Everywhere

    return Everywhere(
        meetings=config.paths.data / "reunions",
        minutes_folder=config.paths.minutes_folder,
        transcripts=config.paths.transcripts,
        live=config.paths.live,
        propositions=config.paths.propositions,
        questions=config.paths.questions,
        conversations=config.paths.conversations,
        preparations=config.paths.preparations,
        memory=config.paths.memory,
        troubles=config.paths.troubles,
    )

def _refuse_during_a_meeting(config: Config, anyway: bool) -> None:
    """Refuses to process while a meeting is recording."""
    if anyway:
        return
    from greffier.domain.models import Phase
    from greffier.wiring import recording

    try:
        state = recording(config).read()
    except (OSError, ValueError):
        return
    if state.phase not in (Phase.RECORDING, Phase.PAUSE):
        return
    typer.secho(
        f"Une réunion est en cours ({state.identifier}) : traiter maintenant "
        "arrêterait son affichage en direct.",
        fg=typer.colors.YELLOW,
    )
    typer.echo("Termine-la d'abord, ou relance avec « --quand-meme » : le "
               "traitement n'arrêtera plus la capture, mais il lui prendra du "
               "processeur.")
    raise typer.Exit(1)

@application.command("traiter")
def process(
    audio: Path = typer.Argument(..., exists=True, readable=True, help="Enregistrement à traiter"),
    without_sending: bool = typer.Option(
        False, "--sans-envoi", help="Ne pas envoyer, même si un destinataire est configuré"
    ),
    without_minutes: bool = typer.Option(
        False, "--sans-compte-rendu", help="S'arrêter après les voix"
    ),
    events: list[str] = typer.Option(
        None, "--evenement", hidden=True,
        help="Constat de la veille sur le matériel, répétable",
    ),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
    anyway: bool = typer.Option(
        False, "--quand-meme",
        help="Traiter même si une réunion est en cours d'enregistrement",
    ),
) -> None:
    """Transcrit un enregistrement, identifie qui parle, rédige le compte rendu."""
    from greffier.adapters.audio_ffmpeg import why_unreadable

    config = Config.load(config_file)
    _refuse_during_a_meeting(config, anyway)
    # Before the models, which take twenty seconds to open: a damaged file
    # returned an exception from the audio library, after the wait.
    prevented = why_unreadable(audio)
    if prevented:
        typer.secho(f"✗ {prevented}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    chain = wire_up(config)
    chain.log = recording(config).pour(audio.stem)
    if without_minutes:
        chain.writer = None

    publisher = chain.log

    def progress(phase: str, message: str = "") -> None:
        typer.secho(f"  {phase:<14} {message}", fg=typer.colors.BLUE)
        if publisher is not None:
            with contextlib.suppress(OSError, ValueError):
                publisher.publish(phase, message)

    chain.log = type("Journal", (), {"publish": staticmethod(progress)})()

    try:
        started_at, ended_at = _hours_of(config, audio)
        outcome = chain.run_chain(
            audio,
            send=not without_sending and bool(config.minutes.recipient),
            hardware_events=events,
            started_at=started_at,
            ended_at=ended_at,
        )
    except ChainStopped as stop:
        typer.secho(f"✗ {stop.because}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from stop

    for warning in outcome.warnings:
        typer.secho(f"⚠ {warning}", fg=typer.colors.YELLOW)

    significant = outcome.significant_voices()
    for voice, duration in outcome.speaking_time().items():
        already_shown = voice in outcome.names or voice in outcome.propositions
        if already_shown and voice not in significant:
            significant[voice] = duration
    fragments = len(outcome.speaking_time()) - len(significant)
    resume = f"\n{outcome.words} mots · {len(significant)} voix"
    if fragments:
        resume += f" ({fragments} fragments trop courts, ignorés)"
    typer.echo(resume)

    total = sum(significant.values()) or 1
    for voice, duration in significant.items():
        part = f"{duration / 60:4.1f} min ({duration / total * 100:4.1f} %)"
        if voice in outcome.names:
            typer.secho(f"  {part}  {outcome.names[voice]}", fg=typer.colors.GREEN)
        elif voice in outcome.propositions:
            typer.secho(f"  {part}  ≈ {outcome.propositions[voice]} (à confirmer)",
                        fg=typer.colors.YELLOW)
        else:
            typer.echo(f"  {part}  Personne {voice}")

    if outcome.transcript_written:
        typer.echo(f"\nTranscription : {outcome.transcript_written}")
    if outcome.master_file:
        typer.echo(f"Fichier maître: {outcome.master_file}")
    missing_names = outcome.propositions or any(
        v not in outcome.names for v in significant
    )
    if missing_names and not _ask_for_names(config, audio.stem):
        typer.echo(f"\nPour nommer les voix : greffier voix {audio.stem}")

    _report_minutes(outcome, config)


def _report_minutes(outcome: Outcome, config: Config) -> None:
    if outcome.minutes_written:
        typer.echo(f"Compte rendu  : {outcome.minutes_written}")
    elif outcome.master_file and config.minutes.engine == "aucun":
        typer.echo("Relevé local  : greffier releve")
    if outcome.sent:
        typer.secho("Envoyé par mail.", fg=typer.colors.GREEN)

def _ask_for_names(config: Config, identifier: str) -> bool:
    """Asks for the missing names, right away."""
    if not sys.stdin.isatty():
        return False
    try:
        detail = store(config).read(identifier)
    except (OSError, ValueError, KeyError):
        return False
    left_over = [v for v in voices_to_name(detail) if not v.name]
    if not left_over:
        return False

    typer.echo()
    how_many = "une voix" if len(left_over) == 1 else f"{len(left_over)} voix"
    typer.secho(f"{how_many} sans nom. Les nommer maintenant les fait entrer en "
                "banque, et elles seront reconnues seules ensuite.",
                fg=typer.colors.YELLOW)
    if not typer.confirm("Les nommer ?", default=True):
        return False

    the_store = naming(config)
    named_ones = 0
    for candidate in left_over:
        part = f"{candidate.duration / 60:.1f} min ({candidate.part * 100:.0f} %)"
        typer.echo()
        typer.secho(f"  voix {candidate.voice}, {part}", bold=True)
        if candidate.proposition:
            typer.secho(f"  entendu dans la réunion : {candidate.proposition}",
                        fg=typer.colors.CYAN)
        if candidate.excerpt:
            typer.echo(f"  extrait : {candidate.excerpt.start:.0f}s → "
                       f"{candidate.excerpt.end:.0f}s")
            if typer.confirm("  écouter ?", default=False):
                _listen(config, identifier, candidate)
        propose = candidate.proposition or ""
        name = typer.prompt("  nom (Entrée pour passer)", default=propose,
                           show_default=bool(propose)).strip()
        if not name:
            continue
        try:
            the_store.name_voice(identifier, candidate.voice, name)
        except (RuntimeError, ValueError, OSError) as trouble:
            typer.secho(f"  ✗ {trouble}", fg=typer.colors.RED, err=True)
            continue
        typer.secho(f"  ✓ {name}, empreinte en banque", fg=typer.colors.GREEN)
        named_ones += 1

    if named_ones:
        typer.echo()
        typer.secho(f"{named_ones} voix en banque.", fg=typer.colors.GREEN)
        _regenerate(config, identifier)
    return True

def _listen(config: Config, identifier: str, candidate: VoiceToName) -> None:
    """Plays a voice's excerpt, when the system knows how."""
    player = shutil.which("afplay") or shutil.which("aplay") or shutil.which("ffplay")
    if not player:
        typer.echo("  (aucun lecteur audio disponible)")
        return
    if candidate.excerpt is None:
        typer.echo("  (aucun extrait exploitable pour cette voix)")
        return
    try:
        detail = store(config).read(identifier)
        output = config.paths.data / "extraits" / f"{identifier}-{candidate.voice}.wav"
        excerpt = extract_audio(detail.audio, candidate.excerpt, output)
    except (RuntimeError, OSError, ValueError) as trouble:
        typer.secho(f"  ✗ extrait indisponible : {trouble}", fg=typer.colors.RED, err=True)
        return
    arguments = [player, str(excerpt)]
    if player.endswith("ffplay"):
        arguments = [player, "-nodisp", "-autoexit", "-loglevel", "error", str(excerpt)]
    subprocess.run(arguments, check=False)

def _regenerate(config: Config, identifier: str) -> bool:
    """Replays the writing when minutes already existed for this meeting."""
    path = config.paths.minutes_folder / f"{identifier}.md"
    if not path.exists():
        return False
    engine = writer(config)
    if engine is None:
        return False
    meeting = store(config).read(identifier)
    path.write_text(
        regenerate_minutes(meeting, engine, config.conversation.disclosure),
        encoding="utf-8",
    )
    typer.secho(f"Compte rendu régénéré : {path}", fg=typer.colors.GREEN)
    return True

@application.command("api")
def api(
    host: str = typer.Option(None, "--hote", help="Adresse d'écoute"),
    port: int = typer.Option(None, "--port", help="Port d'écoute"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Ouvre la porte HTTP : un site pilote l'outil, l'outil reste sur ce poste."""
    config = Config.load(config_file)
    if host:
        config.api.host = host
    if port:
        config.api.port = port
    try:
        from greffier.interface.api import ensure_a_token, serve
    except ImportError as lack:
        typer.secho(
            "La porte HTTP demande un paquet de plus : "
            "« uv pip install -e '.[api]' ».", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from lack

    token = ensure_a_token(config)
    opened = config.api.host not in ("127.0.0.1", "localhost", "::1")
    typer.secho(f"Greffier écoute sur http://{config.api.host}:{config.api.port}",
                fg=typer.colors.GREEN)
    typer.echo(f"  jeton : {token}")
    typer.echo("  en-tête : Authorization: Bearer <jeton>")
    if opened:
        typer.secho(
            "  ⚠ cette adresse dépasse la machine : les comptes rendus et les "
            "transcriptions sortent d'ici.", fg=typer.colors.YELLOW)
    serve(config)


@application.command("verifier")
def check(
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Dit ce qui est prêt et ce qui manque, sans rien traiter."""
    config = Config.load(config_file)
    typer.echo(f"configuration : {config_file or config_folder() / 'config.toml'}")
    typer.echo(f"modèles       : {config.paths.models}")
    typer.echo(f"transcription : {config.transcription.engine} ({config.transcription.language})")
    typer.echo(f"compte rendu  : {config.minutes.engine} {config.minutes.model}")
    try:
        wire_up(config)
    except (FileNotFoundError, RuntimeError, ImportError) as lack:
        typer.secho(f"✗ {lack}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from lack
    typer.secho("✓ chaîne assemblée, tout est en place", fg=typer.colors.GREEN)

if __name__ == "__main__":
    application()

@application.command("configurer")
def configure(
    file: Path = typer.Option(None, "--fichier", help="Où écrire la configuration"),
) -> None:
    """Assistant de première configuration : questionne, installe, vérifie.

    À lancer au premier usage, et à relancer quand quelque chose change, de
    machine, de casque, d'adresse mail.
    """
    from greffier.adapters import assistant_terminal as assistant
    from greffier.adapters import system_diagnostic as diagnostic

    def choose(question: str, options: list[tuple[str, str]], defect: int) -> str:
        typer.echo(f"\n{question} :")
        for number, (_, label_text) in enumerate(options, 1):
            mark = "→" if number - 1 == defect else " "
            typer.echo(f"  {mark} {number}. {label_text}")
        while True:
            entry = typer.prompt("Numéro", default=str(defect + 1))
            if entry.isdigit() and 1 <= int(entry) <= len(options):
                return options[int(entry) - 1][0]
            typer.secho("Choisissez un numéro de la liste.", fg=typer.colors.YELLOW)

    dialogue = assistant.Dialogue(
        ask=lambda question, defect: typer.prompt(question, default=defect),
        confirm=lambda question, defect: typer.confirm(question, default=defect),
        show=typer.echo,
        choose=choose,
    )

    typer.secho("Configuration de Greffier\n", fg=typer.colors.BRIGHT_WHITE, bold=True)
    state = diagnostic.examine()
    answers = assistant.run_chain(dialogue, state)
    target = assistant.write(answers, file)

    typer.secho(f"\n✓ Configuration écrite : {target}", fg=typer.colors.GREEN)
    if answers.installations:
        typer.echo(f"  installés : {', '.join(answers.installations)}")
    if answers.to_do:
        typer.secho("\nIl te reste à :", fg=typer.colors.YELLOW)
        for action in answers.to_do:
            typer.echo(f"  • {action}")
    typer.echo("\n« greffier diagnostic » pour vérifier, « greffier enregistrer » pour commencer.")

@application.command(name="diagnostic")
def diagnostic_(
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Constate ce qui est en place et ce qui manque, sans rien modifier."""
    from greffier.adapters import system_diagnostic as checker

    try:
        config = Config.load(config_file)
    except ValueError as unreadable:
        # The command that says what is missing must not end in a traceback.
        typer.secho(f"  ✗ {'Configuration':<38} {unreadable}", fg=typer.colors.RED)
        raise typer.Exit(1) from unreadable
    state = checker.examine(config.paths.data, loopback=config.audio.loopback)
    recorder = state.recorder
    typer.echo(
        f"{recorder.system} {recorder.architecture} · {recorder.memory_gb:.0f} Go · "
        f"calcul {recorder.speedup}\n"
    )
    for the_reading in state.readings:
        if the_reading.present:
            typer.secho(f"  ✓ {the_reading.name:<38} {the_reading.detail}", fg=typer.colors.GREEN)
        else:
            colour = typer.colors.RED if the_reading.is_blocking else typer.colors.YELLOW
            typer.secho(f"  ✗ {the_reading.name:<38} {the_reading.detail}", fg=colour)
            if the_reading.remedy:
                typer.echo(f"      → {the_reading.remedy}")
    if not state.ready:
        typer.secho("\nIl manque l'essentiel. « greffier configurer » t'accompagne.",
                    fg=typer.colors.RED)
        raise typer.Exit(1)
    typer.secho("\nTout est en place.", fg=typer.colors.GREEN)

@application.command("peripheriques")
def devices(
    list_: bool = typer.Option(False, "--lister", help="Montrer les périphériques disponibles"),
    mic: str = typer.Option(None, "--micro", help="Micro à intégrer au périphérique agrégé"),
    headset: str = typer.Option(None, "--casque", help="Sortie à dupliquer vers BlackHole"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Crée les deux périphériques audio macOS nécessaires à l'enregistrement.

    Un périphérique agrégé référence un **matériel précis** : casque débranché =
    micro absent de l'agrégé = enregistrement muet. Relance cette commande quand
    le matériel change.

    Inutile sur Linux et Windows, qui exposent déjà de quoi réenregistrer leur
    propre sortie.
    """
    if platform.system() != "Darwin":
        typer.echo("Inutile ici : le système expose déjà un moniteur de sortie.")
        return
    source = Path(__file__).resolve().parent.parent.parent / "macos/creer-peripheriques.swift"
    if not source.exists():
        typer.secho(f"✗ {source} introuvable", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    arguments = ["swift", str(source)]
    if list_:
        arguments.append("--list")
    # The microphone of the settings when the command names none: without
    # it the script fell back on hard-coded hardware, that of the machine it
    # was written on, and the command failed for everybody else.
    mic = mic or Config.load(config_file).audio.mic
    if mic:
        arguments += ["--mic", mic]
    if headset:
        arguments += ["--casque", headset]
    if not list_ and not mic:
        typer.secho(
            "✗ aucun micro : nomme-le avec « --micro », ou renseigne-le dans "
            "les réglages. « greffier peripheriques --lister » les montre.",
            fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    raise typer.Exit(subprocess.run(arguments, check=False).returncode)

@application.command("enregistrer")
def record(
    name: str = typer.Argument("reunion", help="Sujet de la réunion"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Démarre l'enregistrement. « greffier arreter » quand la réunion est finie.

    Le périphérique de capture est reconstruit autour du micro réellement
    branché : un casque habituel absent ne doit pas faire perdre la réunion.
    Une veille est ensuite lancée pour suivre le matériel pendant la séance.
    """
    config = Config.load(config_file)
    _say_what_room_is_left(config)
    previous = _prepare_capture(config)
    try:
        state = recording(config).start_recording(name, previous_output=previous)
    except (OSError, RuntimeError) as trouble:
        typer.secho(f"✗ {trouble}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble
    typer.secho(f"● Enregistrement de « {state.name} »", fg=typer.colors.RED)
    typer.echo(f"  {state.audio}")
    if _launch_watch(config, config_file):
        typer.echo("  Le matériel est surveillé : branchez ou débranchez votre casque\n"
                   "  sans crainte.")
    if _launch_live(config, config_file):
        typer.echo("  Ce qui se dit s'affiche dans la fenêtre, et s'y corrige.")
    typer.echo("  « greffier arreter » pour arrêter et traiter.")

def _room_left(config: Config) -> int | None:
    """Bytes still free where the recordings are written."""
    target = config.paths.recordings
    while not target.exists() and target.parent != target:
        target = target.parent
    try:
        return shutil.disk_usage(target).free
    except OSError:
        return None


def _say_what_room_is_left(config: Config) -> None:
    """Says, before starting, how much meeting the disk can still hold.

    A recording is the one piece nothing rebuilds, and a disk filling up during
    a meeting ends with a clock going up on screen and nothing being written.
    """
    from greffier.domain import space

    free_space = _room_left(config)
    if free_space is None:
        return
    stereo = platform.system() == "Darwin" or (
        platform.system() == "Windows" and config.audio.loopback
    )
    rest = space.Room(free_space, channels=2 if stereo else 1)
    said = space.said_in_french(rest)
    if not said:
        return
    colour = (typer.colors.RED if rest.verdict is space.Verdict.TOO_LITTLE
               else typer.colors.YELLOW)
    typer.secho(f"⚠ {said}", fg=colour)


def _devices_swift() -> Path | None:
    source = Path(__file__).resolve().parent.parent.parent / "macos/creer-peripheriques.swift"
    return source if source.exists() else None

def _swift(*arguments: str) -> subprocess.CompletedProcess[str]:
    """Calls the repository's CoreAudio utility."""
    source = _devices_swift()
    if source is None:
        return subprocess.CompletedProcess([], 1, "", "utilitaire absent")
    return subprocess.run(
        ["swift", str(source), *arguments], capture_output=True, text=True, check=False
    )

_GAIN_MINIMAL = 0.85

def _prepare_capture(config: Config) -> str:
    """Puts the machine in the best state it can, asking nothing."""
    if platform.system() != "Darwin" or _devices_swift() is None:
        return ""

    hardware = list_(config).read()
    if not hardware.devices:
        return ""

    mic = _mic_by_listening(config, hardware)
    if mic and mic != config.audio.mic:
        if _swift("--mic", mic, "--casque", _listening_output(hardware)).returncode == 0:
            typer.secho(f"  micro : {mic}", fg=typer.colors.CYAN)
        else:
            typer.secho(f"⚠ « {mic} » n'a pas pu être installé comme micro.",
                        fg=typer.colors.YELLOW)

    if mic:
        _raise_the_gain(mic)

    previous = _swift("--get-output").stdout.strip()
    if previous and previous != config.audio.output:
        if _swift("--set-output", config.audio.output).returncode == 0:
            typer.secho(f"  sortie : {config.audio.output} "
                        f"(au lieu de {previous})", fg=typer.colors.CYAN)
        else:
            typer.secho(
                f"⚠ La sortie système est restée sur « {previous} ». Le son des "
                "autres participants risque de ne pas être enregistré.",
                fg=typer.colors.YELLOW,
            )
            return ""
    return previous

def _listening_output(hardware: object) -> str:
    """Where the person hears the meeting, to duplicate into the loopback."""
    sorties = [p for p in getattr(hardware, "peripheriques", ()) if p.sorties > 0]
    useful_ones = [
        p.name for p in sorties
        if "blackhole" not in p.name.lower() and not p.uid.startswith("com.reunions.")
    ]
    if not useful_ones:
        return "BlackHole 2ch"
    external = [name for name in useful_ones if "macbook" not in name.lower()]
    return str((external or useful_ones)[0])

def _mic_by_listening(config: Config, hardware: object) -> str:
    """Listens to the available mics and keeps the one that captures best."""
    from greffier.domain.devices import (
        candidates_to_listen_to,
        choose_by_listening,
        headsets_among,
    )
    from greffier.wiring import _audio_recorder

    candidates_ = candidates_to_listen_to(hardware, config.audio.mic)  # type: ignore[arg-type]
    if not candidates_:
        return ""
    audio_recorder = _audio_recorder(config)
    trials = {name: audio_recorder.try_it(name) for name in candidates_}
    choice = choose_by_listening(
        trials, headsets_among(hardware)  # type: ignore[arg-type]
    )
    if choice is None:
        return ""
    if choice.all_silent:
        typer.secho(
            f"⚠ Aucun micro ne capte : le meilleur, « {choice.name} », rend "
            f"{choice.level_db:.0f} dB. Vérifiez le bouton de sourdine de votre "
            "casque, puis l'autorisation micro dans Réglages Système.",
            fg=typer.colors.YELLOW,
        )
    if choice.preferred_headset:
        plus_fort = [name for name, db in choice.set_aside if db > choice.level_db]
        if plus_fort:
            typer.secho(
                f"  « {choice.name} » retenu bien que « {plus_fort[0]} » capte plus "
                f"fort : un micro de casque est à trois centimètres de la bouche.\n"
                "  Pense à le porter avant de démarrer.",
                fg=typer.colors.BLUE,
            )
    for name, level in choice.set_aside:
        if level < choice.level_db - 10:
            typer.secho(f"  « {name} » écarté : {level:.0f} dB contre "
                        f"{choice.level_db:.0f} dB", fg=typer.colors.YELLOW)
    return choice.name

def _raise_the_gain(mic: str) -> None:
    """Raises the mic gain when it is too low to transcribe."""
    reading = _swift("--get-gain", mic)
    if reading.returncode != 0:
        return
    try:
        gain = float(reading.stdout.strip())
    except ValueError:
        return
    if gain >= _GAIN_MINIMAL:
        return
    if _swift("--set-gain", mic, "0.95").returncode == 0:
        typer.secho(f"  gain du micro relevé : {gain:.2f} → 0.95", fg=typer.colors.CYAN)
    else:
        typer.secho(
            f"⚠ Le gain de « {mic} » est à {gain:.2f} et n'a pas pu être relevé. "
            "Ta voix risque d'être trop faible pour être transcrite.",
            fg=typer.colors.YELLOW,
        )

def _restore_the_output(previous: str) -> None:
    """Puts back the system output from before the meeting."""
    if not previous or platform.system() != "Darwin":
        return
    _swift("--set-output", previous)

def _launch_watch(config: Config, config_file: Path | None) -> bool:
    """Starts the hardware watch, detached."""
    from greffier.adapters.companions import start_the_watch

    return start_the_watch(config.paths.data, config_file)

def _launch_live(config: Config, config_file: Path | None) -> bool:
    """Starts live transcription, detached."""
    from greffier.adapters.companions import start_the_live_thread

    return start_the_live_thread(config.paths.data, config.live.active, config_file)


@application.command("arreter")
def stop_recording(
    without_processing: bool = typer.Option(False, "--sans-traiter",
                                      help="Arrêter sans lancer la transcription"),
    without_sending: bool = typer.Option(
        False, "--sans-envoi", help="Ne pas envoyer, même si un destinataire est configuré"
    ),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Arrête l'enregistrement, puis enchaîne transcription et compte rendu."""
    config = Config.load(config_file)
    try:
        state = recording(config).stop_recording()
    except RuntimeError as trouble:
        typer.secho(f"✗ {trouble}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble
    audio = state.audio
    if audio is None:  # pragma: no cover - « arreter » already raises in that case
        raise typer.Exit(1)
    _restore_the_output(state.previous_output)
    typer.secho(f"■ Enregistrement arrêté : {audio.name}", fg=typer.colors.GREEN)
    if without_processing:
        typer.echo(f"  « greffier traiter {audio} » pour le traiter plus tard.")
        return
    if state.events:
        for event in state.events:
            typer.secho(f"  matériel : {event}", fg=typer.colors.YELLOW)
    process(
        audio=audio, without_sending=without_sending, without_minutes=False,
        config_file=config_file, events=state.events,
    )

@application.command("rejouer")
def replay(
    audio: Path = typer.Argument(..., exists=True, readable=True, help="Enregistrement à rejouer"),
    without_processing: bool = typer.Option(
        False, "--sans-traiter", help="Rejouer seulement, sans transcription finale"
    ),
    without_sending: bool = typer.Option(
        False, "--sans-envoi", help="Ne pas envoyer, même si un destinataire est configuré"
    ),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Rejoue un enregistrement comme si le micro le captait, puis le traite.

    Tout se passe comme pendant une vraie réunion : le fichier est lu à sa
    vitesse, le direct affiche ce qui se dit, l'assistante entend son nom et
    répond, et la transcription finale suit. C'est ce qui permet de vérifier
    l'outil sans tenir de réunion. « greffier arreter » l'interrompt.
    """
    config = Config.load(config_file)
    config.audio.input = str(audio.resolve())
    try:
        state = recording(config).start_recording(f"{audio.stem}-rejeu")
    except (RuntimeError, FileNotFoundError) as trouble:
        typer.secho(f"✗ {trouble}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble
    typer.secho(f"▶ Rejeu de « {audio.name} »", fg=typer.colors.RED)
    typer.echo(f"  {state.audio}")
    if _launch_live(config, config_file):
        typer.echo("  Ce qui se dit s'affiche dans la fenêtre, comme en réunion.")
    _wait_for_the_end_of(state.pid, config)
    stop_recording(
        without_processing=without_processing, without_sending=without_sending,
        config_file=config_file,
    )


def _wait_for_the_end_of(pid: int | None, config: Config) -> None:
    """Returns when the replay has read its file, or when somebody stopped it.

    The encoder is a child of this process: it is reaped here the moment it
    exits, so that the state never shows a recording cut short.
    """
    import os
    import time

    from greffier.application.record import _alive
    from greffier.domain.models import Phase

    while pid is not None and _alive(pid):
        try:
            done, _ = os.waitpid(pid, os.WNOHANG)
        except ChildProcessError:
            done = pid if not _alive(pid) else 0
        if done:
            return
        if recording(config).read().phase is not Phase.RECORDING:
            return
        time.sleep(0.5)


@application.command("annuler")
def cancel(
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Interrompt le traitement en cours. L'audio est conservé."""
    try:
        recording(Config.load(config_file)).abandon()
    except RuntimeError as trouble:
        typer.secho(f"✗ {trouble}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble
    typer.secho("■ Traitement interrompu, l'audio est conservé.", fg=typer.colors.YELLOW)

@application.command("assister")
def assist(
    keyword: str = typer.Option("greffier", "--mot-cle", help="Mot d'activation"),
    without_transcription: bool = typer.Option(
        False, "--sans-transcription", help="Ne surveiller que le presse-papier"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Veille pendant la réunion : affiche ce qui se dit, et propose des actions.

    Deux choses en une boucle, parce qu'elles partagent la même transcription et
    que la refaire deux fois doublerait le calcul pris à la réunion :

    - **le fil de ce qui se dit**, avec qui parle, publié dans un journal que la
      fenêtre lit au fil de l'eau et où elle dépose ses corrections. C'est là
      qu'un locuteur mal attribué se corrige **pendant** la réunion, au lieu de
      se découvrir dans le compte rendu ;
    - **les propositions** : les liens collés dans le presse-papier, exact, et
      les décisions entendues, faillibles. Rien n'est exécuté, c'est toi qui
      déclenches.
    """
    import tempfile

    from greffier.adapters.live_levels import written_duration
    from greffier.application.follow import position
    from greffier.application.watch import Watcher
    from greffier.domain.instructions import WatchRules
    from greffier.wiring import _audio_recorder

    config = Config.load(config_file)
    recorder = recording(config)
    state = recorder.read()
    if state.phase.value not in {"enregistrement", "pause"}:
        typer.secho("Aucun enregistrement en cours. « greffier enregistrer » d'abord.",
                    fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    log = config.paths.propositions / f"{state.identifier}.jsonl"
    transcriber = None if without_transcription else light_transcriber(config)

    from greffier.adapters import questions_file
    from greffier.domain.questions import Questioner

    the_context = context(config)
    the_questions_file = questions_file.questions_file(
        config.paths.questions, state.identifier
    )
    questioner = Questioner(
        known=tuple(t.spelling for t in the_context.terms)
        + tuple(i.name for i in the_context.attendees_),
        asked=questions_file.keys_already_placed(the_questions_file),
    )

    def interrogate(text: str) -> None:
        for question in questioner.examine(text):
            questions_file.publish(the_questions_file, question)
    the_follower = follower(config, state.identifier) if config.live.active else None
    reprise = _resume_the_thread(config, state.identifier, the_follower)
    her = assistant_of(config, state.identifier)
    if her is not None and the_follower is not None:
        her.name_voice = _namer(the_follower, config, state.identifier)
        her.context = _live_material(config, state.identifier, the_follower)
    if her is not None:
        her.clock = lambda: recorder.read().seconds
    brain = her.brain if her is not None else None
    if brain is not None and hasattr(brain, "warm_up"):
        # Now, not at the first question: the first answer of a cold process
        # was measured at five seconds, the next ones at two.
        brain.warm_up()
    _warm_up_aside(her.voice if her is not None else None, transcriber)
    watcher = Watcher(
        watch_rules=WatchRules(keyword=keyword),
        log=log,
        transcriber=transcriber,
        locate=lambda: position(recorder.read().chunks, written_duration),
        follower=the_follower,
        preparer=_audio_recorder(config),
        language=config.transcription.language,
        prompt_seed=the_context.prompt_seed(),
        reread_the_seed=lambda: context(config).prompt_seed(),
        interrogate=interrogate,
        processed=reprise,
        assistant_of=her,
        initiative=config.assistant.initiative,
        reread_participation=_reread_the_buttons,
        give_voice_back=lambda: assistant_voice(Config()),
        speaking=somebody_speaking,
        slice_period=config.live.period,
    )
    if the_follower is not None:
        the_follower.announce(
            "Transcription en direct active." if transcriber is not None
            else "Aucun modèle de transcription : le fil restera vide.",
            active=transcriber is not None,
        )
    typer.secho(f"Veille sur « {state.name} ». Ctrl+C pour arrêter.", fg=typer.colors.BLUE)
    typer.echo(f"  mot d'activation : « {keyword} »")
    if her is not None:
        comment = "à voix haute" if her.voice is not None else "par écrit"
        typer.echo(f"  assistant        : « {her.name} », {comment}")
    typer.echo(f"  propositions     : {log}")
    if the_follower is not None:
        typer.echo(f"  fil du direct    : {the_follower.log}")
    typer.echo("")

    def still_running() -> bool:
        return recorder.read().phase.value in {"enregistrement", "pause"}

    with tempfile.TemporaryDirectory() as job:
        try:
            watcher.loop(still_running=still_running, since=lambda: recorder.read().seconds,
                             job=Path(job))
        except KeyboardInterrupt:
            typer.echo("")
        finally:
            if brain is not None and hasattr(brain, "close"):
                brain.close()
    total = len(watcher.watch_rules.propositions)
    turns = len(the_follower.thread.turns) if the_follower else 0
    typer.secho(
        f"✓ {turns} phrase(s) affichée(s), {total} proposition(s) relevée(s).",
        fg=typer.colors.GREEN,
    )

@application.command("propositions")
def propositions(
    meeting: str = typer.Argument(None, help="Réunion (défaut : la dernière)"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Ce que la veille a relevé pendant une réunion."""
    import json as _json

    config = Config.load(config_file)
    identifier = _targeted_meeting(config, meeting)
    if identifier not in store(config).list_():
        typer.secho(f"✗ Réunion « {identifier} » inconnue. "
                    "« greffier reunions » les liste.",
                    fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    log = config.paths.propositions / f"{identifier}.jsonl"
    if not log.exists():
        typer.echo("Aucune proposition pour cette réunion.")
        return
    colours = {"lien": typer.colors.CYAN, "instruction": typer.colors.MAGENTA,
                "decision": typer.colors.YELLOW}
    for line in log.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        item = _json.loads(line)
        at_instant = int(item["instant"])
        typer.secho(
            f"  {at_instant // 60:02d}:{at_instant % 60:02d}  "
            f"{item['genre']:<12} {item['texte'][:88]}",
            fg=colours.get(item["genre"]),
        )

@application.command("statut")
def status(
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Où en est la chaîne : ce que lit aussi l'icône de la barre."""
    state = recording(Config.load(config_file)).read()
    if state.phase.value == "repos":
        typer.echo("Rien en cours. « greffier enregistrer <nom> » pour démarrer.")
        return
    duration = f", {state.seconds // 60:.0f} min" if state.phase.value == "enregistrement" else ""
    typer.echo(f"{state.phase.value}{duration}")
    if state.name:
        typer.echo(f"  réunion : {state.name}")
    if state.message:
        typer.echo(f"  {state.message}")

@application.command("reunions")
def meetings(
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Liste les réunions déjà traitées, les plus récentes d'abord."""
    config = Config.load(config_file)
    the_store = store(config)
    identifiers = the_store.list_()
    if not identifiers:
        typer.echo("Aucune réunion traitée. « greffier traiter <audio> » pour commencer.")
        return
    for identifier in identifiers:
        meeting = the_store.read(identifier)
        named_ones = sum(1 for v in meeting.speaking_time() if v in meeting.names)
        total = len(voices_to_name(meeting))
        coverage = f"{meeting.coverage * 100:.0f} %"
        label = f"{identifier} : {meeting.subject}" if meeting.subject else identifier
        typer.echo(
            f"{label:<44} {meeting.duration / 60:5.1f} min  "
            f"{named_ones}/{total} voix nommées  couverture {coverage}"
        )

@application.command("releve")
def local_recap(
    meeting: str = typer.Argument(None, help="Réunion transcrite (défaut : la dernière)"),
    to: Path = typer.Option(None, "--vers", help="Fichier Markdown (défaut : la sortie standard)"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Relève les formulations et les questions entendues, sans rédacteur ni connexion."""
    from greffier.adapters.recap_files import save_recap
    from greffier.domain.local_recap import render_recap
    from greffier.domain.profiles import pour

    config = Config.load(config_file)
    identifier = _targeted_meeting(config, meeting)
    try:
        kept_one = store(config).read(identifier)
        if not kept_one.utterances:
            raise ValueError("Cette réunion n'a pas encore été transcrite.")
        note = render_recap(kept_one, pour(config.transcription.language))
        if to is not None:
            save_recap(to, note, config.paths.data)
    except (OSError, ValueError) as trouble:
        typer.secho(f"✗ {trouble}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble

    if to is None:
        typer.echo(note, nl=False)
    else:
        typer.secho(f"✓ Relevé local enregistré : {to}", fg=typer.colors.GREEN)

@application.command("rechercher")
def search_meetings(
    query: str = typer.Argument(..., help="Mots à retrouver dans un titre ou un passage"),
    limit: int = typer.Option(50, "--limite", min=1, help="Nombre maximal de résultats"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Recherche dans les titres et transcriptions des réunions, sur cet appareil."""
    from greffier.application.search import find, terms
    from greffier.interface.readable import clock, meeting_title

    words = terms(query)
    if not words:
        raise typer.BadParameter("Saisissez au moins un mot à rechercher.", param_hint="MOTS")
    config = Config.load(config_file)
    try:
        result = find(store(config), words,
                      lambda meeting: meeting_title(meeting, config.paths.minutes_folder),
                      limit=limit)
    except OSError as trouble:
        typer.echo(f"Recherche impossible : {trouble}", err=True)
        raise typer.Exit(1) from trouble

    for match in result.matches:
        label = match.identifier
        if match.title != label:
            label += f" — {match.title}"
        if match.start is None:
            typer.echo(f"{label} [titre]")
        else:
            speaker = f" · {match.speaker}" if match.speaker else ""
            typer.echo(f"{label} [{clock(match.start)}{speaker}]\n  {match.text}")
    if not result.matches:
        typer.echo("Aucun résultat.")
    if result.truncated:
        typer.echo(f"Les {limit} premiers résultats sont affichés.", err=True)
    if result.unreadable:
        typer.echo(f"Réunions illisibles ignorées : {result.unreadable}.", err=True)

@application.command("voix")
def voice(
    meeting: str = typer.Argument(None, help="Réunion à annoter (défaut : la dernière)"),
    listen: str = typer.Option(None, "--ecouter", help="Extraire un extrait de cette voix"),
    name_voice: str = typer.Option(None, "--nommer", help="Voix à nommer"),
    name: str = typer.Option(None, "--nom", help="Nom à lui donner"),
    accept: bool = typer.Option(False, "--accepter-propositions",
                                  help="Valider d'un coup les noms devinés"),
    split_voice: str = typer.Option(
        None, "--separer",
        help="Défaire la dernière réunion de voix qui a produit cette voix",
    ),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Montre les voix d'une réunion, et permet de les nommer.

    Personne n'est prié de se présenter pendant la réunion : on écoute dix
    secondes après coup, une seule fois par personne. Ensuite l'empreinte est en
    banque et la reconnaissance se fait seule.
    """
    config = Config.load(config_file)
    the_store = store(config)
    identifier = _targeted_meeting(config, meeting)

    if accept or split_voice or (name_voice and name):
        try:
            gesture = naming(config)
        except FileNotFoundError as missing:
            # A traceback, before: the voiceprint model is opened before the
            # gesture is looked at, and a machine without it got the stack.
            typer.secho(f"✗ {missing} : « greffier verifier » dit quoi installer.",
                        fg=typer.colors.RED, err=True)
            raise typer.Exit(1) from missing

    if accept:
        accepted = gesture.accept_proposals(identifier)
        for voice_id, accepted_name in accepted.items():
            typer.secho(f"✓ voix {voice_id} = {accepted_name}", fg=typer.colors.GREEN)
        if not accepted:
            typer.echo("Aucune proposition à valider.")
        else:
            _regenerate(config, identifier)
        return

    if split_voice:
        try:
            detail = gesture.split(identifier, split_voice)
        except KeyError as the_trouble:
            typer.secho(str(the_trouble), fg=typer.colors.RED, err=True)
            raise typer.Exit(1) from the_trouble
        typer.secho(f"✓ la voix {split_voice} est séparée", fg=typer.colors.GREEN)
        typer.echo("Les deux voix sont de nouveau distinctes dans la réunion.")
        typer.echo("« greffier voix » les liste, « --nommer » en nomme une.")
        _regenerate(config, identifier)
        return

    if name_voice and name:
        gesture.name_voice(identifier, name_voice, name)
        typer.secho(f"✓ voix {name_voice} = {name}, empreinte en banque",
                    fg=typer.colors.GREEN)
        typer.echo("Cette personne sera reconnue aux prochaines réunions.")
        _regenerate(config, identifier)
        return
    if name_voice or name:
        typer.secho("--nommer et --nom vont ensemble.", fg=typer.colors.RED, err=True)
        raise typer.Exit(2)

    detail = the_store.read(identifier)
    if listen:
        candidates = [v for v in voices_to_name(detail) if v.voice == listen]
        if not candidates or candidates[0].excerpt is None:
            typer.secho(f"Aucun extrait pour la voix « {listen} ».",
                        fg=typer.colors.RED, err=True)
            raise typer.Exit(1)
        output = config.paths.data / "extraits" / f"{identifier}-{listen}.wav"
        extract_audio(detail.audio, candidates[0].excerpt, output)
        typer.echo(f"Extrait : {output}")
        return

    typer.echo(f"{identifier} : {detail.duration / 60:.1f} min\n")
    for candidate in voices_to_name(detail):
        state = (
            typer.style(candidate.name, fg=typer.colors.GREEN) if candidate.name
            else typer.style(f"≈ {candidate.proposition} (à confirmer)", fg=typer.colors.YELLOW)
            if candidate.proposition
            else typer.style("à nommer", fg=typer.colors.BRIGHT_BLACK)
        )
        typer.echo(
            f"  voix {candidate.voice:<4} {candidate.duration / 60:5.1f} min "
            f"({candidate.part * 100:4.1f} %)  {state}"
        )
    typer.echo(
        "\n  écouter : greffier voix "
        f"{identifier} --ecouter <voix>\n"
        f"  nommer  : greffier voix {identifier} --nommer <voix> --nom Josiane"
    )
    if detail.propositions:
        typer.echo(f"  valider : greffier voix {identifier} --accepter-propositions")

@application.command("connus")
def known(
    forget: str = typer.Option(None, "--oublier", help="Effacer une personne de la banque"),
    rename: str = typer.Option(None, "--renommer", help="Personne à renommer"),
    as_: str = typer.Option(None, "--en", help="Nouveau nom"),
    clean: str = typer.Option(
        None, "--nettoyer",
        help="Retirer les empreintes de cette personne qui sont d'une autre",
    ),
    forget_meeting: str = typer.Option(
        None, "--oublier-reunion",
        help="Retirer de toute la banque ce qu'une réunion y a versé",
    ),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Les voix déjà connues, et de quoi les corriger.

    Une empreinte vocale nominative est une donnée biométrique : il doit être
    aussi simple de l'effacer que de l'ajouter.
    """
    config = Config.load(config_file)
    bank = FileVoiceBank(config.paths.voice_bank)

    if forget:
        if bank.forget(forget):
            typer.secho(f"✓ {forget} effacé de la banque de voix", fg=typer.colors.GREEN)
        else:
            typer.secho(f"« {forget} » n'est pas dans la banque.",
                        fg=typer.colors.RED, err=True)
            raise typer.Exit(1)
        return

    if rename and as_:
        bank.rename(rename, as_)
        typer.secho(f"✓ {rename} → {as_}", fg=typer.colors.GREEN)
        return

    if clean:
        _clean_an_entry(bank, clean)
        return

    if forget_meeting:
        retires = bank.forget_a_meeting(forget_meeting)
        if not retires:
            typer.echo(
                f"Aucune empreinte ne vient de « {forget_meeting} ». Les "
                "empreintes déposées avant que cette trace n'existe ne portent "
                "pas leur origine : « greffier connus » dit lesquelles sont "
                "suspectes."
            )
            return
        for name, how_many in sorted(retires.items()):
            typer.secho(f"✓ {how_many} empreinte(s) retirée(s) de {name}",
                        fg=typer.colors.GREEN)
        _say_the_bank_health(bank.people())
        return

    people = bank.people()
    if not people:
        typer.echo("Banque de voix vide. « greffier voix » pour nommer une première voix.")
        return
    for person in people:
        view = person.seen_at.strftime("%Y-%m-%d") if person.seen_at else "-"
        typer.echo(
            f"  {person.name:<20} {len(person.voiceprints)} empreinte(s)  "
            f"vue le {view}"
        )

    _say_the_bank_health(people)

def _clean_an_entry(bank: FileVoiceBank, name: str) -> None:
    """Removes from a person the voiceprints that belong to someone else."""
    from greffier.domain.voiceprints import intruding_voiceprints

    people = bank.people()
    this_one = next((p for p in people if p.name.casefold() == name.casefold()), None)
    if this_one is None:
        typer.secho(f"« {name} » n'est pas dans la banque.", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    suspects = intruding_voiceprints(this_one, people)
    if not suspects:
        typer.echo(f"Rien à retirer : les empreintes de {this_one.name} se ressemblent "
                   "entre elles plus qu'à quiconque.")
        return
    for intruder in suspects:
        typer.echo(
            f"  empreinte {intruder.rank} ({intruder.duration:.0f} s) : "
            f"ressemble à {intruder.who} ({intruder.elsewhere:.2f}) plus qu'à "
            f"{this_one.name} ({intruder.at_home:.2f})"
        )
    if not typer.confirm(
        f"Retirer ces {len(suspects)} empreinte(s) de {this_one.name} ?", default=False
    ):
        typer.echo("Rien n'a été touché.")
        return
    how_many = bank.remove_voiceprints(this_one.name, [i.rank for i in suspects])
    typer.secho(f"✓ {how_many} empreinte(s) retirée(s) de {this_one.name}",
                fg=typer.colors.GREEN)
    _say_the_bank_health(bank.people())

def _say_the_bank_health(people: list) -> None:  # type: ignore[type-arg]
    """Says which entries resemble each other too much, and what it costs."""
    import itertools

    from greffier.domain.voiceprints import (
        CONFLICT_THRESHOLD,
        RECOGNITION_THRESHOLD,
        aggregate,
        similarity,
    )

    aggregates = {
        person.name: (
            aggregate(person.voiceprints) if len(person.voiceprints) > 1
            else person.voiceprints[0]
        )
        for person in people if person.voiceprints
    }
    conflicts: list[tuple[float, str, str]] = []
    near_ones: list[tuple[float, str, str]] = []
    for one, other in itertools.combinations(sorted(aggregates), 2):
        value = similarity(aggregates[one], aggregates[other])
        if value >= CONFLICT_THRESHOLD:
            conflicts.append((value, one, other))
        elif value >= RECOGNITION_THRESHOLD:
            near_ones.append((value, one, other))

    if conflicts:
        typer.secho(
            f"\n⚠ {len(conflicts)} paire(s) trop ressemblante(s) : ces personnes "
            "ne sont plus reconnues du tout.",
            fg=typer.colors.RED,
        )
        for value, one, other in sorted(conflicts, reverse=True):
            typer.secho(f"    {value:.3f}  {one} / {other}", fg=typer.colors.RED)
        typer.echo(
            "  Une des deux entrées porte probablement la voix de l'autre. "
            "Réécoute\n  un extrait de chacune, puis « greffier connus "
            "--oublier <nom> » et renomme\n  la voix à la prochaine réunion."
        )
    _say_the_intruders(people)
    if near_ones:
        typer.secho(
            f"\n· {len(near_ones)} paire(s) proche(s), au-dessus du seuil de "
            f"reconnaissance ({RECOGNITION_THRESHOLD:.2f}) :",
            fg=typer.colors.YELLOW,
        )
        for value, one, other in sorted(near_ones, reverse=True):
            typer.echo(f"    {value:.3f}  {one} / {other}")
        typer.echo(
            "  C'est l'écart avec le second qui les sépare. Une entrée d'une "
            "seule\n  empreinte est fragile : renommer la même personne sur une "
            "autre réunion\n  ajoute une empreinte et écarte les voix les unes "
            "des autres."
        )
    thin = [p.name for p in people if len(p.voiceprints) < 2]
    if thin:
        typer.echo(
            f"\n  {len(thin)} entrée(s) d'une seule empreinte : "
            f"{', '.join(thin)}"
        )

def _say_the_intruders(people: list) -> None:  # type: ignore[type-arg]
    """Names the offending voiceprints, one by one."""
    from greffier.domain.voiceprints import intruding_voiceprints

    found = [
        (person.name, intruder)
        for person in people
        for intruder in intruding_voiceprints(person, people)
    ]
    if not found:
        return
    typer.secho(
        f"\n  {len(found)} empreinte(s) désignent quelqu'un d'autre que "
        "la personne sous laquelle elles sont rangées :",
        fg=typer.colors.YELLOW,
    )
    for name, intruder in sorted(found, key=lambda x: -x[1].gap):
        typer.echo(
            f"    {name} n° {intruder.rank} ({intruder.duration:.0f} s) : "
            f"{intruder.who} {intruder.elsewhere:.2f} contre {name} "
            f"{intruder.at_home:.2f}"
        )
    names = sorted({name for name, _ in found})
    typer.echo(
        f"  « greffier connus --nettoyer {names[0]} » les retire sans effacer "
        "le reste."
    )

@application.command("montage")
def assembly(
    meeting: str = typer.Argument(None, help="Réunion (défaut : la dernière)"),
    minutes: float = typer.Option(5.0, "--minutes", help="Durée visée du montage"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Recolle les passages marquants, les vraies voix, rien de synthétisé.

    Le temps est réparti entre les intervenants proportionnellement à leur temps
    de parole : un montage qui ne ferait entendre que la personne la plus
    bavarde ne restituerait pas la réunion.
    """
    from greffier.application.render import assemble, notable_passages

    config = Config.load(config_file)
    the_store = store(config)
    identifier = _targeted_meeting(config, meeting)
    detail = the_store.read(identifier)
    passages = notable_passages(detail, target_length=minutes * 60)
    if not passages:
        typer.secho("Pas assez de parole pour un montage.", fg=typer.colors.YELLOW)
        raise typer.Exit(1)
    output = config.paths.data / "montages" / f"{identifier}.m4a"
    assemble(detail.audio, passages, output)
    total = sum(p.duration for p in passages)
    typer.secho(f"✓ {len(passages)} passages, {total / 60:.1f} min : {output}",
                fg=typer.colors.GREEN)

@application.command(name="contexte")
def context_(
    open_it: bool = typer.Option(False, "--ouvrir", help="Ouvrir le fichier pour l'éditer"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Montre ce que Greffier sait de votre milieu, et d'où il le sait.

    Un sigle absent d'ici sera transcrit par le mot le plus proche que le modèle
    connaît : « déploiement » devient « exploitement ». Cette commande sert à
    vérifier ce qui est effectivement transmis, et ce que l'amorce a dû écarter.
    """
    from greffier.adapters import context_file

    config = Config.load(config_file)
    file = config.paths.context
    if context_file.lay_the_template(file):
        typer.secho(f"Fichier de contexte créé : {file}", fg=typer.colors.GREEN)

    the_context = context(config)
    typer.echo(f"\n{len(the_context.terms)} terme(s), "
               f"{len(the_context.attendees_)} personne(s)")
    typer.echo(f"  fichier      {file}")
    typer.echo(f"  vocabulaire  config.toml, {len(config.transcription.vocabulary)} mot(s)")
    typer.echo(f"  banque       {config.paths.voice_bank}")

    typer.secho("\nTermes", fg=typer.colors.BRIGHT_WHITE, bold=True)
    for term in the_context.terms:
        typer.echo(f"  {term.gloss}")
    typer.secho("\nPersonnes", fg=typer.colors.BRIGHT_WHITE, bold=True)
    for person in the_context.attendees_:
        typer.echo(f"  {person.gloss}")

    prompt_seed = the_context.prompt_seed()
    typer.secho(f"\nAmorce de transcription ({len(prompt_seed)} caractères)",
                fg=typer.colors.BRIGHT_WHITE, bold=True)
    typer.echo(f"  {prompt_seed or '(aucune)'}")
    set_aside = the_context.set_aside()
    if set_aside:
        typer.secho(
            f"\n⚠ {len(set_aside)} terme(s) écarté(s), l'amorce est pleine : "
            + ", ".join(set_aside[:8]) + ("…" if len(set_aside) > 8 else ""),
            fg=typer.colors.YELLOW,
        )
        typer.echo("  Retire les moins utiles : ce qui dépasse ne sert à personne.")

    if open_it:
        opener = {"darwin": "open", "win32": "start"}.get(sys.platform, "xdg-open")
        subprocess.run([opener, str(file)], check=False)

@application.command("renommer")
def rename(
    subject: str = typer.Argument(..., help="Le sujet de la réunion, en clair"),
    meeting: str = typer.Argument(None, help="Réunion (défaut : la dernière)"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Donne un sujet à une réunion, celui qui s'affichera dans la liste.

    Un libellé, pas un renommage de fichiers : l'identifiant porte la date, qui
    ordonne les réunions, date le compte rendu et sert de clé à l'audio comme à
    la transcription. Le remplacer par « point du lundi » perdrait tout cela.
    """
    config = Config.load(config_file)
    identifier = _targeted_meeting(config, meeting)
    the_store = store(config)
    try:
        kept_one = the_store.read(identifier)
    except (OSError, ValueError) as trouble:
        typer.secho(f"✗ {trouble}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble
    kept_one.subject = subject.strip()
    the_store.record(kept_one)
    typer.secho(f"✓ {identifier} → « {kept_one.caption} »", fg=typer.colors.GREEN)

@application.command("carte")
def board(
    subject: str = typer.Argument(None, help="Sujet à cartographier (défaut : ceux détectés)"),
    meeting: str = typer.Argument(None, help="Réunion (défaut : la dernière)"),
    publish: bool = typer.Option(False, "--publier", help="Écrire sur Miro"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Construit la carte d'un sujet depuis une réunion. Constate d'abord.

    Sans « --publier », rien ne sort du poste : la commande dit ce qu'elle
    ajouterait. Une carte se partage largement, la voir avant coûte peu.
    """
    from greffier.adapters import subjects_file
    from greffier.application.map_subjects import UnreadableOutput, extract
    from greffier.application.render import render_transcript
    from greffier.domain.board import Board, join

    config = Config.load(config_file)
    identifier = _targeted_meeting(config, meeting)
    subjects_file.lay_the_template(config.paths.subjects)
    the_registry = subjects_file.read(config.paths.subjects)

    try:
        kept_one = store(config).read(identifier)
    except (OSError, ValueError) as trouble:
        typer.secho(f"✗ {trouble}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble
    material = render_transcript(kept_one)

    vises = [subject] if subject else the_registry.subjects_of(material)
    if not vises:
        typer.echo("Aucun sujet suivi n'est assez présent dans cette réunion.")
        typer.echo(f"Les sujets se déclarent dans {config.paths.subjects}.")
        raise typer.Exit(1)

    engine = mapper(config)
    if engine is None:
        typer.secho("Aucun rédacteur configuré.", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    for name in vises:
        typer.secho(f"\n{name}", fg=typer.colors.BRIGHT_WHITE, bold=True)
        already = _board_labels(the_registry, name) if publish else ()
        of_others = _contributions_of_others(the_registry, name) if publish else ()
        if of_others:
            typer.secho(
                f"  {len(of_others)} point(s) ajouté(s) à la main sur la carte :",
                fg=typer.colors.BLUE,
            )
            for label_text in of_others[:5]:
                typer.echo(f"    · {label_text}")
        try:
            contributions = extract(engine, name, material, already=already)
        except UnreadableOutput as trouble:
            typer.secho(f"  ✗ extraction illisible : {trouble}", fg=typer.colors.RED)
            continue
        if not contributions:
            typer.echo("  rien à ajouter")
            continue
        the_board = Board(name)
        summary = join(the_board, contributions, meeting=identifier)
        for contribution in contributions:
            mark = "✓" if str(contribution.state) == "acté" else "·"
            under = f"  ← {contribution.under}" if contribution.under else ""
            typer.echo(f"  {mark} [{contribution.kind}] {contribution.text}{under}")
        if not publish:
            typer.echo(f"  ({len(summary.added)} point(s), « --publier » pour l'écrire)")
            continue
        _publish_the_board(config, the_registry, name, the_board, identifier)

def _board_labels(the_registry: object, name: str) -> tuple[str, ...]:
    """The labels already on this subject's board, if it has one."""
    from greffier.adapters import board_miro

    known_one = the_registry.by_name(name)  # type: ignore[attr-defined]
    if known_one is None or not known_one.board:
        return ()
    try:
        return tuple(board_miro.labels_present(known_one.board))
    except board_miro.MiroRefused:
        return ()

def _action_texts(board: object) -> list[str]:
    """The labels of the points the group settled."""
    from greffier.domain.board import Kind, Node, Standing

    found: list[str] = []

    def walk(node: Node) -> None:
        if node.state is Standing.AGREED and node.kind is not Kind.SUBJECT:
            found.append(node.text)
        for child in node.children:
            walk(child)

    root = getattr(board, "racine", None)
    if root is not None:
        walk(root)
    return found

def _contributions_of_others(the_registry: object, name: str) -> tuple[str, ...]:
    """What humans wrote on the board, and the tool did not."""
    from greffier.adapters import board_miro

    known_one = the_registry.by_name(name)  # type: ignore[attr-defined]
    if known_one is None or not known_one.board:
        return ()
    try:
        return tuple(board_miro.contributions_of_others(known_one.board))
    except board_miro.MiroRefused:
        return ()

def _publish_the_board(
    config: Config, the_registry: object, name: str, the_board: object, identifier: str
) -> None:
    """Writes the board to Miro, creating it on first use."""
    from greffier.adapters import board_miro, subjects_file

    known_one = the_registry.by_name(name)  # type: ignore[attr-defined]
    board_id = known_one.board if known_one and known_one.board else ""
    try:
        if not board_id:
            board_id, address = board_miro.create_the_board(name)
            subjects_file.note_the_board(config.paths.subjects, name, board_id)
            typer.secho(f"  tableau créé : {address or board_id}", fg=typer.colors.GREEN)
        written = board_miro.publish(the_board, board_id, meeting=identifier)  # type: ignore[arg-type]
    except board_miro.MiroRefused as trouble:
        typer.secho(f"  ✗ {trouble}", fg=typer.colors.RED, err=True)
        return
    typer.secho(
        f"  ✓ {len(written.poses)} posé(s), {len(written.already)} déjà présent(s), "
        f"{written.liens} lien(s)",
        fg=typer.colors.GREEN,
    )
    settled = _action_texts(the_board)
    if settled:
        marks = board_miro.mark_actions(board_id, settled)
        if marks:
            typer.secho(f"  ✓ {len(marks)} point(s) marqué(s) « acté »",
                        fg=typer.colors.GREEN)
    if written.links_missed:
        typer.secho(
            f"  ⚠ {written.links_missed} lien(s) n'ont pas pu être tracés",
            fg=typer.colors.YELLOW,
        )

@application.command(name="sources")
def sources_(
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Les sources extérieures inscrites, et si leur jeton répond.

    Ce qui n'est pas inscrit est inatteignable : l'outil ne découvre aucun
    projet de lui-même, et c'est ce qui borne le risque à ce qui a été listé.
    """
    from greffier.adapters import sources_file

    config = Config.load(config_file)
    if sources_file.lay_the_template(config.paths.sources):
        typer.secho(f"Fichier créé : {config.paths.sources}", fg=typer.colors.GREEN)

    the_registry = sources_file.read(config.paths.sources)
    if not the_registry.sources:
        typer.echo("\nAucune source inscrite. Le fichier dit comment faire :")
        typer.echo(f"  {config.paths.sources}")
        raise typer.Exit(1)

    typer.echo("")
    for source in the_registry.sources:
        token = sources_file.token_for(source)
        mark = "✓" if token else "✗"
        colour = typer.colors.GREEN if token else typer.colors.YELLOW
        typer.secho(f"  {mark} {source.say()}", fg=colour)
        if not token:
            typer.echo(f"      jeton introuvable en « {source.token} »")
            continue
        try:
            _try_the_source(source, token)
        except RuntimeError as trouble:
            typer.secho(f"      ✗ {trouble}", fg=typer.colors.RED)

    ecrivables = [s.name for s in the_registry.sources if s.can_write]
    if ecrivables:
        typer.secho(
            f"\n⚠ {len(ecrivables)} source(s) en écriture : {', '.join(ecrivables)}.\n"
            "  Chaque écriture demande confirmation, mais le jeton est atteignable.",
            fg=typer.colors.YELLOW,
        )
    typer.echo(f"\n  registre  {config.paths.sources}")

def _try_the_source(source: Source, token: str) -> None:
    """One read call, to say whether access really works."""
    from greffier.domain.sources import Kind

    if source.kind is Kind.GITLAB:
        from greffier.adapters.gitlab_api import tickets

        found = tickets(source, token)
        typer.echo(f"      {len(found)} ticket(s) ouvert(s) lisible(s)")
        return
    from greffier.adapters.jira_api import requests

    readable = requests(source, token)
    typer.echo(f"      {len(readable)} demande(s) lisible(s)")

@application.command(name="niveau")
def level_(
    seconds: float = typer.Option(4.0, "--secondes", help="Durée d'écoute"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Écoute, et dit si le niveau suffit à transcrire. **Parle pendant l'écoute.**

    Le contrôle existant mesure le silence, ce qui repère un micro coupé mais ne
    dit rien de la parole. Or c'est la parole qui décide : à -43 dB, mesuré, le
    modèle n'écrit pas moins bien, il invente.
    """
    from greffier.domain.level import Verdict, judge, say
    from greffier.wiring import _audio_recorder

    config = Config.load(config_file)
    player = list_(config)
    hardware = player.read()
    mic = config.audio.mic or _mic_by_listening(config, hardware)
    if not mic:
        typer.secho("Aucun micro utilisable.", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    typer.secho(f"\nParlez maintenant, {seconds:.0f} secondes, micro « {mic} »",
                fg=typer.colors.BRIGHT_WHITE, bold=True)
    db = _audio_recorder(config).try_it(mic, seconds)
    verdict = judge(db)
    colour = {
        Verdict.GOOD: typer.colors.GREEN,
        Verdict.WEAK: typer.colors.YELLOW,
        Verdict.INSUFFICIENT: typer.colors.RED,
        Verdict.SILENT: typer.colors.RED,
    }[verdict]
    typer.secho(f"\n{say(db)}", fg=colour)
    if verdict in (Verdict.INSUFFICIENT, Verdict.SILENT):
        raise typer.Exit(1)

@application.command("deposer")
def publish(
    files: list[Path] = typer.Argument(..., help="Fichiers à déposer"),
    do_it: bool = typer.Option(
        False, "--faire", help="Exécuter, au lieu de seulement proposer"
    ),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Classe des fichiers déposés : réunions, vidéos, contexte.

    Sans « --faire », rien n'est touché : la commande dit ce qu'elle ferait de
    chaque fichier et pourquoi. Une vidéo de deux heures mal classée coûte une
    transcription pour rien, et un document classé en réunion produit un compte
    rendu d'un texte que personne n'a prononcé.
    """
    from greffier.application import publish as job
    from greffier.domain.store import Destination, offer, summarise

    config = Config.load(config_file)
    tools = job.tools_present()
    propositions = []
    for file in files:
        if not file.exists():
            typer.secho(f"  ✗ introuvable : {file}", fg=typer.colors.RED)
            continue
        size = file.stat().st_size if file.is_file() else None
        propositions.append(offer(file, size, tools))

    if not propositions:
        raise typer.Exit(1)

    typer.echo("")
    for proposition in propositions:
        colour = (
            typer.colors.GREEN if proposition.feasible
            else (typer.colors.YELLOW if proposition.blocked_by else typer.colors.BRIGHT_BLACK)
        )
        typer.secho(
            f"  {proposition.destination!s:9} {proposition.file.name}",
            fg=colour,
        )
        typer.echo(f"            {proposition.because}")
        if proposition.blocked_by:
            typer.secho(f"            ⚠ {proposition.blocked_by}", fg=typer.colors.YELLOW)
    typer.echo(f"\n  {summarise(propositions)}")

    if not do_it:
        typer.echo("\n« greffier deposer --faire » pour le faire.")
        return

    document_writer = mapper(config)
    if any(p.destination is Destination.CONTEXT and p.feasible for p in propositions):
        from greffier.adapters.writer_claude import ClaudeWriter
        from greffier.application.publish import DOCUMENT_GUIDANCE

        if isinstance(document_writer, ClaudeWriter):
            document_writer.own_guidance = DOCUMENT_GUIDANCE

    typer.echo("")
    to_process: list[Path] = []
    for proposition in propositions:
        done = job.run_chain(
            proposition, config.paths.recordings, document_writer
        )
        if done.trouble:
            typer.secho(f"  ✗ {proposition.file.name} : {done.trouble}",
                        fg=typer.colors.RED)
            continue
        if done.product is not None:
            typer.secho(f"  ✓ {done.product.name}", fg=typer.colors.GREEN)
            to_process.append(done.product)
        for spelling, meaning, kind in done.learned:
            typer.echo(f"    · {kind:8} {spelling}"
                       + (f", {meaning}" if meaning else ""))
        if done.learned:
            typer.secho(
                f"  {len(done.learned)} entrée(s) proposée(s) depuis "
                f"{proposition.file.name}", fg=typer.colors.GREEN,
            )
            _offer_to_the_context(config, done.learned)

    if to_process:
        typer.echo("\nÀ transcrire :")
        for path in to_process:
            typer.echo(f"  greffier traiter {path}")

def _offer_to_the_context(
    config: Config, learned: tuple[tuple[str, str, str], ...]
) -> None:
    """Asks before writing into the context, as everywhere else."""
    from greffier.adapters import context_file

    if not typer.confirm("\n  Ajouter ces entrées au contexte ?", default=True):
        typer.echo("  Rien n'a été ajouté.")
        return
    poses = 0
    for spelling, meaning, kind in learned:
        addition = (
            context_file.add_a_person
            if kind == "personne" else context_file.add_a_term
        )
        if addition(config.paths.context, spelling, meaning):
            poses += 1
    typer.secho(f"  ✓ {poses} ajoutée(s), {len(learned) - poses} déjà connue(s)",
                fg=typer.colors.GREEN)

@application.command("recuperer")
def recover(
    meeting: str = typer.Argument(None, help="Réunion (défaut : celle du dernier fil)"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Reconstruit une réunion depuis le fil du direct, faute de traitement.

    À employer quand une réunion n'apparaît nulle part alors qu'elle a bien eu
    lieu : le fil du direct existe, mais rien ne l'a jamais converti en réunion.
    Le résultat est moins bon qu'un traitement, modèle rapide, voix non
    recollées, et c'est la différence entre approximatif et perdu.
    """
    from greffier.application.follow import read_from
    from greffier.application.recover import from_the_thread

    config = Config.load(config_file)
    folder = config.paths.live
    if meeting:
        log = folder / f"{meeting}.jsonl"
        identifier = meeting
    else:
        threads = sorted(folder.glob("*.jsonl"), key=lambda c: c.stat().st_mtime)
        if not threads:
            typer.secho(f"Aucun fil de direct dans {folder}.",
                        fg=typer.colors.RED, err=True)
            raise typer.Exit(1)
        log = threads[-1]
        identifier = log.stem
    if not log.exists():
        typer.secho(f"Aucun fil pour « {identifier} ».", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    the_store = store(config)
    if identifier in the_store.list_():
        typer.secho(
            f"« {identifier} » est déjà une réunion : « greffier rediger » "
            "reprend son compte rendu.",
            fg=typer.colors.YELLOW,
        )
        raise typer.Exit(1)

    lines, _ = read_from(log, 0)
    audio = config.paths.recordings / f"{identifier}.wav"
    rebuilt = from_the_thread(
        identifier, lines, audio if audio.exists() else None
    )
    if not rebuilt.utterances:
        typer.secho("Le fil ne contient aucune parole transcrite.",
                    fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    path = the_store.record(rebuilt)
    words = sum(len(r.text.split()) for r in rebuilt.utterances)
    typer.secho(f"✓ {identifier} reconstruite : {words} mots, "
                f"{len(rebuilt.turns)} tours", fg=typer.colors.GREEN)
    typer.echo(f"  fichier  {path}")
    if rebuilt.names:
        typer.echo(f"  voix nommées  {', '.join(sorted(rebuilt.names.values()))}")
    typer.secho(f"\n⚠ {rebuilt.warnings[0]}", fg=typer.colors.YELLOW)
    if audio.exists():
        typer.echo(f"\nL'enregistrement existe : « greffier traiter {audio} » "
                   "donnera un bien meilleur résultat.")
    else:
        typer.echo("\n« greffier rediger » écrit le compte rendu.")

@application.command("sauvegarder")
def back_up(
    restore_from: str = typer.Option(
        None, "--restaurer", help="Nom de l'archive à remettre en place"
    ),
    overwrite: bool = typer.Option(
        False, "--ecraser", help="Restaurer par-dessus ce qui existe déjà"
    ),
    list_only: bool = typer.Option(
        False, "--lister", help="Montrer les sauvegardes présentes"
    ),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Copie les données, sans l'audio. Restaure aussi.

    3 Mo contre 1,1 Go d'enregistrements : c'est ce qui rend une sauvegarde
    possible. Une réunion transcrite reste utilisable sans son audio ; l'inverse
    n'est pas vrai, un enregistrement dont on a perdu la transcription et le
    compte rendu est un fichier que personne ne réécoutera.
    """
    from greffier.application import back_up as job
    from greffier.locations import config_folder

    config = Config.load(config_file)
    destination = (
        Path(config.backup.folder).expanduser()
        if config.backup.folder else config.paths.backups
    )

    if list_only:
        found = job.list_(destination)
        if not found:
            typer.echo(f"Aucune sauvegarde dans {destination}.")
            raise typer.Exit(1)
        typer.echo(f"\n{len(found)} sauvegarde(s) dans {destination} :\n")
        for name, bytes_read, when in found:
            typer.echo(f"  {when:%Y-%m-%d %H:%M}  {bytes_read / 1024**2:6.1f} Mo  {name}")
        return

    if restore_from:
        archive = destination / restore_from
        if not archive.exists() and not restore_from.endswith(".tar.gz"):
            archive = destination / f"{restore_from}.tar.gz"
        try:
            handed = job.restore(archive, config.paths.data, overwrite)
        except OSError as trouble:
            typer.secho(f"✗ {trouble}", fg=typer.colors.RED, err=True)
            raise typer.Exit(1) from trouble
        typer.secho(f"✓ restauré : {', '.join(handed)}", fg=typer.colors.GREEN)
        return

    try:
        done_one = job.do_it(
            config.paths.data, config_folder(), destination,
            kept=config.backup.kept,
        )
    except OSError as trouble:
        typer.secho(f"✗ sauvegarde impossible : {trouble}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble

    typer.secho(
        f"✓ {done_one.archive.name}, {done_one.files} fichier(s), "
        f"{done_one.bytes_read / 1024**2:.1f} Mo",
        fg=typer.colors.GREEN,
    )
    typer.echo(f"  contenu  {', '.join(done_one.dossiers)}")
    typer.echo(f"  écrit    {done_one.archive.parent}")
    if done_one.erased:
        typer.echo(f"  rotation {len(done_one.erased)} ancienne(s) effacée(s)")
    if done_one.on_the_same_disk:
        typer.secho(
            "\n⚠ Cette copie est sur le même disque que les données : elle protège\n"
            "  d'un effacement, pas d'une panne de disque. Règle "
            "« sauvegarde.dossier »\n  vers un disque externe ou un espace "
            "synchronisé.",
            fg=typer.colors.YELLOW,
        )

@application.command("ranger")
def tidy(
    for_real: bool = typer.Option(
        False, "--faire", help="Appliquer, au lieu de seulement dire ce qui se passerait"
    ),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Applique la règle de rétention aux enregistrements. Constate d'abord.

    Sans « --faire », rien n'est modifié : la commande dit ce qu'elle
    emporterait. Effacer un enregistrement ne se rattrape pas, et le voir avant
    coûte trois secondes.
    """
    from datetime import UTC, datetime

    from greffier.application import tidy as tidying
    from greffier.application.render import archive as compress
    from greffier.domain.retention import Rule

    config = Config.load(config_file)
    the_store = store(config)
    try:
        rule = Rule(
            compress_after=config.retention.compresser_apres_jours,
            erase_after=config.retention.effacer_apres_jours,
        )
    except ValueError as trouble:
        typer.secho(f"✗ règle de rétention invalide : {trouble}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble

    now = datetime.now(UTC)
    meetings: list[tuple[str, float, bool]] = []
    for identifier in the_store.list_():
        try:
            detail = the_store.read(identifier)
        except (OSError, ValueError):
            continue
        reference = detail.started_at or detail.processed_at
        days = (now - reference).total_seconds() / 86400
        meetings.append((identifier, days, bool(detail.utterances)))

    done_ones = tidying.tidy(
        _locations(config), rule, meetings, compress, for_real=for_real
    )
    if not done_ones:
        typer.echo("Rien à ranger : tout est déjà dans l'état voulu.")
        return

    for done in done_ones:
        if done.trouble:
            typer.secho(f"  ⚠ {done.identifier} : {done.trouble}", fg=typer.colors.YELLOW)
            continue
        typer.echo(f"  {done.the_gesture:<12} {done.identifier}  "
                   f"{tidying.readable(done.gained)}")
    total = tidying.readable(sum(f.gained for f in done_ones))
    if for_real:
        typer.secho(f"✓ {total} libérés", fg=typer.colors.GREEN)
    else:
        typer.echo(f"\n{total} seraient libérés. « greffier ranger --faire » pour le faire.")

@application.command("oublier")
def forget(
    meeting: str = typer.Argument(None, help="Réunion (défaut : la dernière)"),
    yes: bool = typer.Option(False, "--oui", help="Effacer sans confirmation"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Efface une réunion et tout ce qui va avec, après confirmation.

    L'audio est le seul morceau qu'on ne puisse pas refaire : la transcription
    et le compte rendu se reconstituent depuis lui, l'inverse est faux. La liste
    de ce qui part s'affiche donc avant, avec son poids.
    """
    from greffier.application import tidy

    config = Config.load(config_file)
    identifier = _targeted_meeting(config, meeting)
    where_ = _locations(config)
    from greffier.wiring import meeting_copies

    derived = meeting_copies(config)
    try:
        plan = tidy.plan_erasure(where_, identifier, derived)
    except (OSError, ValueError) as trouble:
        typer.secho(str(trouble), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble
    if plan.empty:
        typer.secho(f"Rien à effacer pour {identifier}.", fg=typer.colors.YELLOW)
        raise typer.Exit(1)

    typer.echo(f"\nÀ effacer pour « {identifier} » :\n{plan.description()}\n")

    if not yes and not typer.confirm("Effacer définitivement ?", default=False):
        typer.echo("Rien n'a été effacé.")
        raise typer.Exit(1)

    erased = tidy.forget(where_, identifier, derived)
    if erased.failures:
        for issue in erased.failures:
            typer.secho(issue, fg=typer.colors.YELLOW, err=True)
        typer.secho(f"Suppression incomplète. {erased.description()}", fg=typer.colors.YELLOW)
        raise typer.Exit(1)
    typer.secho(erased.description(), fg=typer.colors.GREEN)

@application.command("exporter")
def export(
    meeting: str = typer.Argument(None, help="Réunion (défaut : la dernière)"),
    shape: str = typer.Option(
        "srt", "--format", help="srt, vtt, csv ou html",
    ),
    to: Path = typer.Option(
        None, "--vers", help="Fichier à écrire (défaut : à côté des transcriptions)"
    ),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Exporte la transcription ou un dossier de réunion.

    « srt » pour un lecteur vidéo ou un banc
    de montage, « vtt » pour un navigateur, « csv » pour un tableur, une ligne
    par tour de parole avec ses temps, de quoi compter qui a parlé combien.
    « html » réunit le compte rendu enregistré et la transcription horodatée
    dans un document lisible et imprimable hors ligne.

    Les sous-titres sont découpés comme des sous-titres : deux lignes de
    quarante-deux caractères au plus, la durée du tour partagée entre les blocs.
    """
    from greffier.adapters import meeting_report
    from greffier.domain import export as formats

    config = Config.load(config_file)
    identifier = _targeted_meeting(config, meeting)
    available = (*formats.FORMATS, meeting_report.FORMAT)
    if shape not in available:
        typer.secho(f"✗ format inconnu : {shape} "
                    f"(connus : {', '.join(available)})",
                    fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    try:
        kept_one = store(config).read(identifier)
    except (OSError, ValueError) as trouble:
        typer.secho(f"✗ {trouble}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble

    target = to or config.paths.transcripts / f"{identifier}.{shape}"
    try:
        if shape == meeting_report.FORMAT:
            meeting_report.write_report(target, kept_one, config.paths.minutes_folder)
        else:
            text = formats.rendered(shape, kept_one.utterances, kept_one.names)
            target.parent.mkdir(parents=True, exist_ok=True)
            # A byte order mark lets French spreadsheet software detect UTF-8.
            target.write_text(text, encoding="utf-8-sig" if shape == "csv" else "utf-8")
    except (OSError, UnicodeError) as trouble:
        typer.secho(f"✗ Export impossible : {trouble}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble
    typer.secho(
        f"✓ {target} ({len(kept_one.utterances)} tour(s) de parole)",
        fg=typer.colors.GREEN,
    )


@application.command("oublier-une-personne")
def forget_a_person(
    name: str = typer.Argument(..., help="La personne à effacer partout"),
    for_real: bool = typer.Option(
        False, "--faire", help="Effacer (sans quoi la commande ne fait que dire où)"
    ),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Efface quelqu'un de tout ce que l'outil a gardé de lui.

    « greffier connus --oublier » ne vide que la banque de voix. Le prénom, lui,
    reste dans les réunions, les comptes rendus, les transcriptions, les fils du
    direct, les questions, les conversations, la mémoire, l'index et les réunions
    préparées : neuf endroits sur dix restaient écrits.

    La réunion, elle, n'est pas effacée : ce qui s'est décidé autour de la table
    appartient à tous ceux qui y étaient. Le tour de parole reste, la phrase
    reste, et le nom devient « Indéterminé », ce que la fenêtre affiche déjà
    pour une voix que personne n'a nommée.

    Sans « --faire », la commande dit seulement où le nom se trouve : un prénom
    est un mot courant, et le même mot désignant quelqu'un d'autre part avec.
    """
    from greffier.adapters import graph_sqlite
    from greffier.application import erase_person

    config = Config.load(config_file)
    where_ = _everywhere(config)
    bank = FileVoiceBank(config.paths.voice_bank)
    person = bank.find(name)
    voiceprints = len(person.voiceprints) if person else 0

    traces = erase_person.inventory(where_, name, voiceprints=voiceprints)
    if not traces:
        typer.secho(f"« {name} » n'est écrit nulle part.", fg=typer.colors.YELLOW)
        raise typer.Exit(1)

    typer.echo(f"\n« {name} » est écrit ici :")
    for trace in traces:
        where_exactly = trace.path.name if trace.path.parent.name else trace.path
        mark = " (donnée biométrique)" if trace.biometric else ""
        typer.echo(f"  {trace.occurrences:>4}  {trace.what}{mark}"
                   f"  {where_exactly}")
    total = sum(trace.occurrences for trace in traces)
    typer.echo(f"  {'─' * 4}\n  {total:>4}  au total, dans "
               f"{len(traces)} endroit(s)\n")

    if not for_real:
        typer.echo("Rien n'a été effacé. « --faire » pour le faire.")
        return

    done = erase_person.erase(
        where_, name,
        forget_the_voiceprints=_forget_the_voiceprints(bank),
        forget_in_the_index=lambda who: graph_sqlite.forget_person(
            config.paths.graph, who
        ) if config.paths.graph.exists() else 0,
    )
    typer.secho(
        f"✓ {done.occurrences} occurrence(s) effacée(s) dans {done.files} fichier(s)",
        fg=typer.colors.GREEN,
    )
    if done.voiceprints:
        typer.secho(f"✓ {done.voiceprints} empreinte(s) vocale(s) effacée(s)",
                    fg=typer.colors.GREEN)
    if done.index_entries:
        typer.secho(f"✓ {done.index_entries} entrée(s) retirée(s) de l'index",
                    fg=typer.colors.GREEN)
    rest = erase_person.inventory(where_, name)
    for trace in rest:
        typer.secho(f"⚠ {trace.path} nomme encore « {name} »",
                    fg=typer.colors.YELLOW)


def _forget_the_voiceprints(bank: FileVoiceBank) -> Callable[[str], int]:
    """Erases somebody from the bank, and says how many prints went with them."""
    def forget(name: str) -> int:
        person = bank.find(name)
        how_many = len(person.voiceprints) if person else 0
        return how_many if bank.forget(name) else 0
    return forget


@application.command("revoir")
def review(
    meeting: str = typer.Argument(None, help="Réunion (défaut : la dernière)"),
    write_too: bool = typer.Option(
        True, "--rediger/--sans-rediger",
        help="Réécrire le compte rendu avec les voix revues",
    ),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Rejoue le recollage des voix sur une réunion déjà traitée.

    Le recollage décide combien de personnes le compte rendu annonce, et ses
    seuils bougent quand on les mesure. En profiter demandait jusqu'ici de tout
    retranscrire : une heure quarante d'audio pour un calcul qui en prend trois
    minutes, et un compte rendu refait alors que la transcription était bonne.

    Rien n'est réécouté ni retranscrit. Les noms déjà posés suivent les voix
    qu'ils désignaient, et la banque est réinterrogée sur les voix recollées,
    c'est là qu'elle a le plus de matière pour reconnaître.
    """
    from greffier.adapters.voiceprints_titanet import TitaNetExtractor
    from greffier.application.render import review_voices

    config = Config.load(config_file)
    identifier = _targeted_meeting(config, meeting)
    le_depot = store(config)
    try:
        kept_one = le_depot.read(identifier)
    except (OSError, ValueError) as trouble:
        typer.secho(f"✗ {trouble}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble
    if not kept_one.audio.exists():
        typer.secho(f"✗ l'enregistrement {kept_one.audio} n'est plus là : le "
                    "recollage a besoin du son.", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    typer.secho(f"  empreintes     {identifier}…", fg=typer.colors.BLUE)
    extractor = TitaNetExtractor(
        config.paths.models / "diarisation/nemo_en_titanet_large.onnx")
    earlier, later = review_voices(
        kept_one, extractor, FileVoiceBank(config.paths.voice_bank))
    le_depot.record(kept_one)
    carrying = len(kept_one.attendees())
    typer.secho(f"✓ {earlier} voix ramenées à {later}, dont {carrying} au-dessus "
                "de dix secondes", fg=typer.colors.GREEN)
    if kept_one.names:
        typer.echo("  " + ", ".join(f"{v} → {n}" for v, n in sorted(kept_one.names.items())))

    if not write_too:
        return
    engine = writer(config)
    if engine is None:
        typer.echo("  Aucun rédacteur : le compte rendu n'est pas réécrit.")
        return
    typer.secho(f"  rédaction      {identifier}…", fg=typer.colors.BLUE)
    text = regenerate_minutes(kept_one, engine, config.conversation.disclosure)
    path = config.paths.minutes_folder / f"{identifier}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    typer.secho(f"✓ {path}", fg=typer.colors.GREEN)

@application.command("rediger")
def write_up(
    meeting: str = typer.Argument(None, help="Réunion (défaut : la dernière)"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Rédige le compte rendu d'une réunion déjà transcrite.

    La reprise quand le rédacteur a échoué, expiration, quota, réseau coupé.
    Rien n'est réécouté ni retranscrit : le fichier maître porte déjà le texte
    et les voix, seule la rédaction est rejouée. « _regenerer » ne pouvait pas
    servir ici, elle exige un compte rendu déjà écrit ; l'échec est justement
    le cas où il n'y en a pas.
    """
    config = Config.load(config_file)
    identifier = _targeted_meeting(config, meeting)
    engine = writer(config)
    if engine is None:
        typer.secho(
            "Aucun rédacteur configuré. « greffier releve » utilise la transcription en local.",
            fg=typer.colors.RED, err=True,
        )
        raise typer.Exit(1)
    try:
        kept_one = store(config).read(identifier)
    except (OSError, ValueError) as trouble:
        typer.secho(f"✗ {trouble}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble

    typer.secho(f"  rédaction      {identifier}…", fg=typer.colors.BLUE)
    try:
        text = regenerate_minutes(
            kept_one, engine, config.conversation.disclosure
        )
    except (RuntimeError, subprocess.SubprocessError) as trouble:
        typer.secho(f"✗ {trouble}", fg=typer.colors.RED, err=True)
        typer.echo(
            "La transcription reste gardée : relance « greffier rediger » "
            "quand la cause est levée."
        )
        raise typer.Exit(1) from trouble

    path = config.paths.minutes_folder / f"{identifier}.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    typer.secho(f"✓ {path}", fg=typer.colors.GREEN)
    typer.echo("« greffier envoyer » pour l'expédier.")

@application.command(name="lire")
def read_minutes(
    meeting: str = typer.Argument(None, help="Réunion (défaut : la dernière)"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Enregistre le compte rendu lu à voix haute, pour l'écouter en voiture."""
    from greffier.application.render import speak_aloud

    config = Config.load(config_file)
    identifier = _targeted_meeting(config, meeting)
    source = config.paths.minutes_folder / f"{identifier}.md"
    if not source.exists():
        typer.secho(f"Aucun compte rendu pour {identifier}.", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    output = config.paths.data / "lectures" / f"{identifier}.m4a"
    try:
        product = speak_aloud(source.read_text(encoding="utf-8"), output)
    except (RuntimeError, subprocess.CalledProcessError) as trouble:
        typer.secho(f"✗ {trouble}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from trouble
    typer.secho(f"✓ {product}", fg=typer.colors.GREEN)

@application.command("tickets")
def tickets(
    meeting: str = typer.Argument(None, help="Réunion (défaut : la dernière)"),
    create_on: str = typer.Option(
        None, "--creer", metavar="SOURCE",
        help="Créer les tickets sur cette source inscrite en écriture, un oui par ticket",
    ),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Propose les tickets à créer à partir du compte rendu.

    Proposés, **pas créés** : un ticket ouvert à tort dans un outil partagé coûte
    plus cher à retirer qu'à ne pas créer. La relecture est le garde-fou. Avec
    « --creer », chaque ticket est montré puis créé sur la source nommée, un
    oui à la fois, et rien ne part sans lui.
    """
    from greffier.application.tickets import offer

    config = Config.load(config_file)
    identifier = _targeted_meeting(config, meeting)
    source = config.paths.minutes_folder / f"{identifier}.md"
    if not source.exists():
        typer.secho(f"Aucun compte rendu pour {identifier}.", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    engine = writer(config)
    if engine is None:
        typer.secho("Aucun rédacteur configuré. « greffier configurer ».",
                    fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    proposition = offer(source.read_text(encoding="utf-8"), engine)
    output = config.paths.data / "tickets" / f"{identifier}.md"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(proposition.as_markdown(identifier), encoding="utf-8")

    for ticket in proposition.tickets:
        details = " · ".join(x for x in (ticket.assignee, ticket.due_date) if x)
        typer.secho(f"  • {ticket.title}", fg=typer.colors.GREEN)
        if details:
            typer.echo(f"    {details}")
    if not proposition.tickets:
        typer.echo("Aucune action décidée dans ce compte rendu.")
    typer.echo(f"\n{output}")
    if create_on and proposition.tickets:
        _create_the_tickets(config, create_on, proposition.tickets, identifier)

def _create_the_tickets(config: Config, name: str, offered: list[Any], identifier: str) -> None:
    """Creates the offered tickets on a registered source, one yes at a time.

    The adapters existed and nothing called them: the tickets were offered in
    a file and the project manager typed them again by hand. Only a source
    registered in writing, only with its token, and never without a yes for
    each one: a ticket opened by mistake in a shared tool costs more to remove
    than it would have cost to type.
    """
    from greffier.adapters import sources_file
    from greffier.domain.sources import Kind

    registry = sources_file.read(config.paths.sources)
    source = registry.by_name(name)
    if source is None:
        typer.secho(f"✗ aucune source inscrite sous « {name} » : « greffier sources ».",
                    fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    if not source.can_write:
        typer.secho(f"✗ « {source.name} » est inscrite en lecture seule : mettre "
                    "« droit = \"écriture\" » dans le fichier des sources pour y créer.",
                    fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    token = sources_file.token_for(source)
    if not token:
        typer.secho(f"✗ aucun jeton pour « {source.name} » : Réglages ▸ Sources "
                    "d'entreprise, ou « greffier sources ».", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    typer.echo(f"\nCréation sur {source.say()}")
    created = 0
    for ticket in offered:
        description = ticket.description or ""
        if ticket.excerpt:
            description += f"\n\nExtrait du compte rendu de {identifier} : « {ticket.excerpt} »"
        typer.echo(f"\n  {ticket.title}")
        if description.strip():
            typer.echo("  " + description.strip().replace("\n", "\n  "))
        if not typer.confirm("  Créer ce ticket ?", default=False):
            typer.echo("  Non créé.")
            continue
        try:
            if source.kind is Kind.GITLAB:
                from greffier.adapters.gitlab_api import create_a_ticket

                made = create_a_ticket(source, token, ticket.title, description.strip())
                address = made.address
            else:
                from greffier.adapters.jira_api import create_a_request

                asked = create_a_request(source, token, ticket.title, description.strip())
                address = asked.address
        except RuntimeError as refused:
            typer.secho(f"  ✗ {refused}", fg=typer.colors.RED, err=True)
            continue
        created += 1
        typer.secho(f"  ✓ créé : {address}", fg=typer.colors.GREEN)
    typer.echo(f"\n{created} ticket(s) créé(s), {len(offered) - created} laissé(s).")

@application.command("archiver")
def archive(
    everything: bool = typer.Option(False, "--tout", help="Tous les enregistrements traités"),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Compresse les enregistrements déjà transcrits.

    Un WAV de réunion pèse 115 Mo par heure ; en Opus, une dizaine. La
    transcription étant faite, l'audio ne sert plus qu'à réécouter un passage.
    """
    from greffier.application.render import archive as compress

    config = Config.load(config_file)
    the_store = store(config)
    identifiers = the_store.list_() if everything else the_store.list_()[:1]
    gained = 0
    for identifier in identifiers:
        detail = the_store.read(identifier)
        if not detail.audio.exists() or detail.audio.suffix == ".opus":
            continue
        earlier = detail.audio.stat().st_size
        product = compress(detail.audio)
        gained += earlier - product.stat().st_size
        typer.echo(f"  {identifier} → {product.name}")
    if gained:
        typer.secho(f"✓ {gained / 1024**2:.0f} Mo libérés", fg=typer.colors.GREEN)
    else:
        typer.echo("Rien à compresser.")

@application.command("envoyer")
def send(
    meeting: str = typer.Argument(None, help="Réunion (défaut : la dernière)"),
    recipient: str = typer.Option(None, "--a", help="À qui envoyer ce compte rendu"),
    without_asking: bool = typer.Option(False, "--oui", help="Envoyer sans confirmation"),
    with_transcript: bool = typer.Option(
        False, "--avec-transcription", help="Joindre la transcription intégrale"
    ),
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Envoie par courriel un compte rendu déjà rédigé, après relecture.

    Rien ne part avant que tu aies vu à qui, avec quel objet et quelles pièces.
    Un compte rendu de réunion cite des personnes et des décisions : l'expédier
    au mauvais destinataire ne se rattrape pas, et un envoi silencieux au fil du
    traitement ne laisse aucune occasion de relire.
    """
    from greffier.wiring import _sender

    config = Config.load(config_file)
    identifier = _targeted_meeting(config, meeting)
    source = config.paths.minutes_folder / f"{identifier}.md"
    if not source.exists():
        typer.secho(f"Aucun compte rendu pour {identifier}.", fg=typer.colors.RED, err=True)
        typer.echo("« greffier traiter » d'abord, ou « greffier reunions » pour la liste.")
        raise typer.Exit(1)

    minutes = source.read_text(encoding="utf-8")
    target = recipient or config.minutes.recipient
    if not target:
        target = typer.prompt("À qui envoyer ce compte rendu ?").strip()
    if "@" not in target:
        typer.secho(f"« {target} » n'est pas une adresse.", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    sender = _sender(config, require_recipient=False)
    if sender is None:
        typer.secho("Aucun moyen d'envoi. « greffier configurer ».",
                    fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    subject_line = title(minutes, f"Compte rendu de réunion : {identifier}")
    transcription = config.paths.transcripts / f"{identifier}.txt"
    pieces = [transcription] if with_transcript and transcription.exists() else []

    typer.echo()
    typer.secho("  À        ", nl=False, bold=True)
    typer.secho(target, fg=typer.colors.CYAN)
    typer.secho("  Objet    ", nl=False, bold=True)
    typer.echo(subject_line)
    typer.secho("  Par      ", nl=False, bold=True)
    typer.echo(type(sender).__name__.replace("Expediteur", ""))
    typer.secho("  Pièces   ", nl=False, bold=True)
    typer.echo(", ".join(p.name for p in pieces) or "aucune (le message porte le compte rendu)")
    typer.secho("  Format   ", nl=False, bold=True)
    typer.echo("HTML mis en forme, Markdown en repli")

    sections = [x.strip().lstrip("#").strip() for x in minutes.splitlines()
                if x.strip().startswith("## ")]
    if sections:
        typer.secho("  Sections ", nl=False, bold=True)
        typer.echo(" · ".join(sections))
    typer.echo()

    if not without_asking and not typer.confirm("Envoyer ?", default=False):
        typer.echo("Rien n'a été envoyé.")
        raise typer.Exit(0)

    try:
        sender.send(target, subject_line, minutes, pieces)
    except Exception as failure:
        typer.secho(f"✗ Envoi impossible : {failure}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from failure
    typer.secho(f"✓ Envoyé à {target}", fg=typer.colors.GREEN)

@application.command("veiller", hidden=True)
def watch(
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Surveille le matériel audio pendant l'enregistrement, et s'adapte.

    Lancée seule par « greffier enregistrer », détachée : rien d'autre de
    Greffier ne tourne pendant une réunion, donc personne ne verrait un casque
    apparaître. Elle meurt avec l'enregistrement.

    Utile à la main pour observer ce qu'elle décide, d'où la commande.
    """
    from greffier.application.watch_hardware import HardwareWatch
    from greffier.domain.devices import WatchRules, advised_mic

    config = Config.load(config_file)
    if platform.system() != "Darwin":
        typer.echo("Rien à surveiller ici : aucun périphérique agrégé à reconstruire.")
        return

    player = list_(config)
    recorder = recording(config)
    source = Path(__file__).resolve().parent.parent.parent / "macos/creer-peripheriques.swift"

    def rebuild(mic: str) -> bool:
        if not mic or not source.exists():
            return False
        done = subprocess.run(
            ["swift", str(source), "--mic", mic, "--casque", mic],
            capture_output=True, text=True, check=False,
        )
        return done.returncode == 0

    def notify_user(message: str) -> None:
        SystemNotifier().notify("Greffier", message)

    depart = player.read()
    wanted_one = config.audio.mic or advised_mic(depart, config.audio.mic or "")
    def captured_size() -> int | None:
        """The bytes written in the current chunk, to tell whether it advances."""
        try:
            current_state = recorder.read()
        except (OSError, ValueError):
            return None
        chunks = current_state.chunks or ([current_state.audio] if current_state.audio else [])
        if not chunks:
            return None
        try:
            return chunks[-1].stat().st_size
        except OSError:
            return None

    def captured_level() -> float | None:
        """The mic level on what was just written."""
        from greffier.adapters.live_levels import read_level

        try:
            current_state = recorder.read()
        except (OSError, ValueError):
            return None
        chunks = current_state.chunks or (
            [current_state.audio] if current_state.audio else []
        )
        if not chunks:
            return None
        reading_ = read_level(chunks[-1])
        return None if reading_ is None else reading_.mic_db

    def room_left() -> int | None:
        """Bytes still free where the recording is being written."""
        import shutil

        target = config.paths.recordings
        while not target.exists() and target.parent != target:
            target = target.parent
        try:
            return shutil.disk_usage(target).free
        except OSError:
            return None

    night_light = HardwareWatch(
        recorder=recorder,
        list_=player,
        watch_rules=WatchRules(wanted_mic=wanted_one, aggregated=config.audio.input),
        rebuild=rebuild,
        notify_user=notify_user,
        captured_size=captured_size,
        captured_level=captured_level,
        room_left=room_left,
    )
    turns = night_light.loop()
    typer.echo(f"Veille terminée après {turns} tours.")

@application.command("fenetre")
def window(
    config_file: Path = typer.Option(None, "--config", help="Fichier de configuration"),
) -> None:
    """Ouvre la fenêtre de Greffier : enregistrer, nommer les voix, envoyer.

    C'est l'interface complète, et la même sur les trois systèmes. Elle remplace
    l'icône de barre de menus, qui ne montrait qu'une partie de l'état et
    demandait un comportement différent par système.
    """
    from greffier.interface.startup import available

    openable, message = available()
    if not openable:
        typer.secho(f"✗ {message}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1)

    from greffier.interface.window import open_it

    open_it(Config.load(config_file))
