# Greffier

Records a meeting, works out who is speaking, and writes the minutes.
Transcription and voice recognition run **locally**, on macOS, Linux and
Windows, on the graphics card where there is one, on the processor otherwise.
Transcription stays local by default. Choose a provider to enable generated
minutes. Ollama runs locally, while Claude Code sends the transcript to Anthropic.

> A *greffier* is a court clerk: he attends the session, notes who said what,
> and produces the record.

**Greffier speaks French.** The window, the command names and the minutes are
in French, and the name attribution recognises French turns of phrase: `moi
c'est Sandy`, `merci Jacques`, `Jacques, tu peux…`. The transcription language
is a setting and whisper handles a hundred of them, but nothing will pick names
out of an English meeting.

![Greffier's chain: record, transcribe, separate the voices, name them, write, send](assets/chain.svg)

<div align="center">

[![CI](https://github.com/tanguychenier/greffier/actions/workflows/ci.yml/badge.svg)](https://github.com/tanguychenier/greffier/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/tanguychenier/greffier?label=release)](https://github.com/tanguychenier/greffier/releases/latest)
[![Python](https://img.shields.io/badge/python-3.13%2B-blue)](pyproject.toml)
[![Licence](https://img.shields.io/badge/licence-PolyForm%20Noncommercial-lightgrey)](LICENCE)
[![Local first](https://img.shields.io/badge/transcription-locale-green)](#does-it-actually-work)

**[What it does](#what-it-does)** · **[Installation](#installation)** ·
**[Proofs](#does-it-actually-work)** · **[Use](#use)** ·
**[Architecture](#architecture)** · **[HTTP door](#driving-it-from-a-site)** ·
**[Licence](#licence)**

</div>

---

## Table of contents

| | |
|---|---|
| **[What it does](#what-it-does)** | recording, transcription, voices, names, minutes, mail |
| **[Installation](#installation)** | one command; [per system](#what-it-does-and-what-differs-per-system), [models](#the-models), [who writes](#writing-the-minutes), [settings](#configuration), [macOS permissions](#macos-permissions), [taking part](#taking-part) |
| **[Does it actually work?](#does-it-actually-work)** | what is measured, on what, and what is not proven |
| **[Use](#use)** | the commands, and [the window](#the-window) |
| **[Architecture](#architecture)** | the layers, and what enforces them |
| **[Distributing](#distributing)** · **[Development](#development)** | artefacts, guard hooks, [contributing](CONTRIBUTING.md) |
| **[State](#state)** | what is done, what is open |
| **[Driving it from a site](#driving-it-from-a-site)** | the HTTP door, and what it will not serve |
| **[Licence](#licence)** · **[Frame](#frame)** | noncommercial; recording people is not neutral |

---

## What it does

```
meeting audio → transcription → who speaks → names → minutes → mail
```

- **Recording** on two separate channels (your microphone on the left, everyone
  else on the right): in a video call, telling your voice from the others' is a
  hardware certainty, not a deduction.
- **Transcription** by the `large-v3` model: whisper.cpp with Metal
  acceleration on macOS, faster-whisper elsewhere, on the NVIDIA card if it is
  there, on the processor otherwise.
- **Voice identification** by voice print, locally:
  **pyannote-segmentation-3.0** cuts the audio into speaking turns and
  **NeMo TitaNet** turns each excerpt into a 192-dimension vector, both through
  sherpa-onnx. Over-segmenting and stitching back is reversible; under-segmenting
  is not, so the split is deliberately fine and the domain repairs afterwards.
- **Name attribution**: participants name each other during the meeting, and
  the tool collects those clues and cross-checks them. Nobody has to introduce
  themselves. What stays uncertain is proposed, never asserted.
- **Live transcription, correctable**: what is being said appears in the window
  during the meeting, with who is speaking. Clicking a name corrects it, and
  that correction covers every passage of that voice, goes into the voice bank,
  and carries into the final minutes. Until then, a wrong attribution was only
  caught by re-reading the minutes, an hour too late.
- **Voice bank**: once a voice carries a name, the person is recognised at
  later meetings.
- **Minutes** with timestamps, speaking time and decisions.
- **It takes part, if you want it to.** Called by its first name it answers out
  loud, on the meeting's own content, in about four seconds. Left alone it asks
  who a voice belongs to when it cannot place one, and names that voice when
  somebody answers: the answer becomes a name in the minutes rather than small
  talk. It raises a decision left without an owner, or a question the room walked
  past. The rest of the time it says nothing, which is the whole difficulty: four
  refusals hold it back, and being called by name is the only thing that escapes
  them. The voice is **Kokoro or a VITS model**, whichever is installed, run
  locally through the same sherpa-onnx as the voice prints: no new dependency,
  no network call, 48× real time.

## Installation

One command, on all three systems:

```sh
git clone https://github.com/tanguychenier/greffier.git
cd greffier
python3 tools/install.py          # Windows: python tools\install.py
```

The installer **finds what is missing and installs it**, rather than printing a
list of commands to copy out. It asks before each installation, it is **safe to
re-run**, and it picks up models already on the machine instead of downloading
them again.

On macOS it also builds **`/Applications/Greffier.app`**, a self-contained
application: interpreter, libraries and code are copied inside, and nothing
points back at the clone or at a hidden folder in the account. It is signed
with a **stable** identity: an Apple certificate already in the keychain if
there is one, otherwise a local certificate created once and for all, macOS
then asking for the login password a single time, so that granted permissions
survive reinstallation. A code change only shows up there by re-running the
installer; the command line in the clone follows the code.

On Linux it links the command into `~/.local/bin`, which the shell already has
in its PATH, and writes a menu entry: `greffier` answers in any terminal, and
the window is found by typing its name. On Windows the command stays in the
environment, whose folder the installer prints.

At the end of an interactive installation you can start the **configuration
assistant**, which saves the writer in the same settings as the window and
writes a `.env` for the other options:

- what the machine can do (memory, compute, microphone, system sound capture)
  and **which model it can run without suffering**;
- who writes the minutes, if anyone. If you choose Claude Code, Greffier checks
  that it is installed and signed in;
- where the minutes arrive: by mail (Outlook already authenticated, otherwise
  SMTP, with the password kept out of the file) or simply in a folder;
- the vocabulary of your meetings, which also serves as a list of words never
  to mistake for first names.

```sh
greffier configurer      # re-runnable when the machine or the address changes
greffier diagnostic      # report without changing anything
```

```
python3 tools/install.py --verifier   # report without installing anything
python3 tools/install.py --oui        # without asking
```

It uses nothing but the Python standard library: it has to run *before*
anything is installed, so it cannot depend on anything. Python 3.9 is enough to
start it.

### What it does, and what differs per system

| | macOS | Linux | Windows |
|---|---|---|---|
| Transcription | whisper.cpp, Metal-accelerated | faster-whisper | faster-whisper |
| Voice prints | sherpa-onnx | sherpa-onnx | sherpa-onnx |
| Capturing everyone else's sound | BlackHole (driver to install) | PipeWire/PulseAudio monitor, **nothing to install** | A named DirectShow loopback input, if available |
| Writing the minutes | Ollama (local) or a command-line assistant | same | same |
| Sending the minutes | Outlook already authenticated, otherwise SMTP | SMTP | SMTP |
| Interface | **the same window** (Tkinter) | same, but without font antialiasing | same |

On Linux the installer now looks for an interpreter whose Tk was built with
Xft, and builds the environment on that one. The Tk carried by the interpreter
`uv` installs is not: `tk::pkgconfig get fontsystem` answers `x11` and offers 48
bitmap families, against `xft` and 266 for a distribution's own: the difference
between text that is legible and text that is crisp. Ubuntu 24.04 does not ship
Python 3.13; `apt install python3.13-tk` from the deadsnakes PPA does, and the
installer says so when it finds nothing better.

The core (transcription, voice identification, name attribution, minutes)
runs identically everywhere. What differs is **system sound capture** and **the
interface**, precisely the two places the architecture isolates behind ports.

On macOS two audio devices have to be created once: `Reunion Entree`
(aggregate: microphone + BlackHole) and `Reunion Sortie` (multi-output:
headphones + BlackHole). Linux exposes playback through its sound server.

On Windows, Greffier opens a microphone for meetings and dictation through
FFmpeg DirectShow. The ZIP includes `LISEZ-MOI.txt` with instructions for
installing `ffmpeg` and `ffprobe`, which the app checks on startup. To record
the other participants as well, enable a playback
loopback input for the output you actually use. This can be **Stereo Mix** if the
audio driver offers it, or the recording endpoint of a virtual audio cable.
Choose the microphone under **Réglages → Appareil** and the loopback under
**Son du PC**. For command-line use, list available inputs and copy their exact
names into `config.toml`:

```powershell
ffmpeg -hide_banner -list_devices true -f dshow -i dummy
```

```toml
[audio]
entree = "Microphone (USB)"
boucle = "Stereo Mix (Realtek(R) Audio)"
```

In that setup Greffier keeps the microphone in the left channel and the
computer sound in the right channel. Leave `boucle` unset for a microphone-only
meeting. With only one DirectShow input, `entree` can stay unset. If there are
several inputs, specify the microphone. Play audio on your meeting output and
make a short trial recording before relying on a named loopback input.

> A macOS aggregate device references **specific hardware**. Headphones
> unplugged means the microphone is missing from the aggregate, which means a
> silent recording. It has to be rebuilt when the hardware changes.

### The models

Downloaded once, no network call afterwards.

| Model | Role | Size | When |
|---|---|---|---|
| `ggml-large-v3-turbo` | transcription | 1.5 GB | macOS only |
| `ggml-small` | live transcription | 0.5 GB | macOS, optional |
| `ggml-silero-v5.1.2` | speech detection | 0.9 MB | macOS only |
| `faster-whisper large-v3` | transcription | 1.5 GB | Linux and Windows |
| `nemo_en_titanet_large` | voice prints | 98 MB | everywhere |
| `pyannote-segmentation-3.0` | splitting into speaking turns | 6 MB | everywhere |
| `vits-piper-fr_FR-upmc-medium` | the assistant's voice | 80 MB | optional |

The voice deserves a word, because it is the part people hear. It runs through
the **sherpa-onnx** already loaded for the voice prints, so it costs no new
dependency and makes no network call. Both families are supported and the
installed one is detected: **Kokoro** where its `voices.bin` is present, a
**VITS** model otherwise. The one shipped is a French VITS at 48× real time.
Left out, the system synthesiser takes over: it works the moment the tool is
installed, and it sounds like a machine, which is why the neural one exists.

On Linux and Windows, an NVIDIA card is not enough on its own: CTranslate2 and
onnxruntime want cuBLAS, cuDNN and four more libraries that no system ships with
the driver. The installer offers the `cuda` extra where it can serve, and
replaces sherpa-onnx with the build that addresses the card. Both are worth
taking. Measured on a 40.7-second meeting, same models, same speaking turns
returned:

| | Processor | Card |
|---|---|---|
| Splitting into speaking turns | 30-39 s | **6-9 s** |
| Voice prints | 4.7-6.2 s | **0.9-1.5 s** |
| The assistant saying a five-second remark | 2.43 s | **0.28 s** |
| Whole processing | 59-63 s | **32-34 s** |

macOS has no NVIDIA card to find (Apple stopped carrying them with Mojave) and
nothing is looked for there: whisper.cpp runs on Metal instead. The numbers, the
two things that turned out **not** to help, and the trap of running two ONNX
Runtimes in one process are in [`docs/graphics-card.md`](docs/graphics-card.md).

The `[materiel]` section of the settings has the last word:

```toml
[materiel]
peripherique = "auto"   # auto | cuda | cpu
```

### Writing the minutes

Recording, transcription and voice recognition run locally. A new installation,
including `tools/install.py --oui`, starts with no writer selected. For a local
recap of a transcribed meeting, choose **Réunions → Relevé local** or run
`greffier releve`.

To enable generated minutes, choose a writer in **Réglages** or run
`greffier configurer`:

- **Ollama** writes the minutes on your computer. An installed model is required.
- **Claude Code** sends the transcript to Anthropic for writing. A Claude Code
  session on the same computer does not activate this setting. Greffier uses
  `opus` unless you choose another model in **Réglages** or set
  `GREFFIER_MINUTES__MODEL`.

You can choose a writer for a single command:

```sh
GREFFIER_MINUTES__ENGINE=ollama greffier traiter reunion.wav
```

Existing configurations with a writer set keep that choice. Without a writer
setting, Greffier transcribes locally and leaves generated minutes disabled.
If an earlier version of `greffier configurer` set the writer in `.env`, rerun
it to move that choice to the shared settings. Explicit environment and `.env`
overrides still take priority. The window shows the writer that remains active.

#### Reviewing a transcript without a model

For a meeting that is already transcribed, **Réunions → Relevé local** saves
a Markdown review of timestamped excerpts. It picks out speech with French
wording that may signal a decision or follow-up, and lists questions marked
in the transcript. Each excerpt carries its recorded speaker label and should
be checked before anyone acts on it. The review runs offline and leaves the
saved minutes intact.

```sh
greffier releve                         # print the review for the latest meeting
greffier releve --vers reunion-releve.md  # save a separate file for sharing
```

### Configuration

Through environment variables, a `.env` file, or a `config.toml`. In that order
of precedence: it must be possible to force a setting for the length of one
command without editing a file.

```sh
cp .env.exemple .env        # at the root, or in the configuration folder
```

| System | Configuration and data |
|---|---|
| macOS | `~/Library/Application Support/Greffier`, the native location, not a hidden folder: the machine's guards challenged every access to `~/.config` and `~/.local`, to the point of refusing a write in the middle of a meeting |
| Linux | `~/.config/greffier` and `~/.local/share/greffier` |
| Windows | `%APPDATA%\greffier` and `%LOCALAPPDATA%\greffier` |

`XDG_CONFIG_HOME` and `XDG_DATA_HOME`, when set, win everywhere. A machine
installed before that change is moved by the installer, losing nothing.

In **Réunions → Supprimer**, Greffier shows the local files, memory entry and
index entry it will remove before asking you to confirm. The equivalent command
is `greffier oublier`. Keep track of backups and files exported elsewhere
separately. The shared voice bank has its own deletion controls.

The common settings live **in the window**, Settings tab: microphone, writer's
account, transcription model and language, writer and its model, recipient, live
transcription, light or dark appearance. **No button to confirm**: every change
applies and is written to `config.toml` at once, the previous version staying in
`config.toml.precedent`. The theme repaints the window on the spot, without a
restart.

One block says what writes: installed version, address and organisation of the
connected account, plan. Three actions beside it: sign in, which opens a
terminal where signing in actually happens; update; refresh. Without a session
everything works except the minutes, and the failure would only surface after
the transcription. Domain vocabulary and the words that are never first names
stay in the file: they are lists, and a form would truncate them.

| Variable | Role |
|---|---|
| `GREFFIER_MINUTES__ENGINE` | `aucun` (default), `ollama` or `claude` |
| `GREFFIER_MINUTES__MODEL` | the writer's model, the second of the range by default |
| `GREFFIER_MINUTES__RECIPIENT` | who to send the minutes to |
| `GREFFIER_TRANSCRIPTION__LANGUAGE` | two-letter code; **left empty, the model works it out itself** |
| `GREFFIER_TRANSCRIPTION__VOCABULARY` | proper nouns from the context, the setting that most improves the transcription of rare terms |
| `GREFFIER_SPEAKERS__NOT_FIRST_NAMES` | words never to mistake for first names |
| `GREFFIER_SPEAKERS__PEOPLE` | how many people are in the room, when you know; without it the clustering over-splits |
| `GREFFIER_LIVE__ACTIVE` | `false` turns off live transcription, and its compute cost |
| `GREFFIER_LIVE__PERIOD` | seconds between two transcribed slices (10 by default) |
| `GREFFIER_APPEARANCE__THEME` | `systeme`, `clair` or `sombre` |
| `GREFFIER_EMAIL__CERTIFICATE` | a PEM file holding the authority that signed the mail server's certificate, for an in-house server the system does not know; empty, the system's trust store decides. The certificate is always checked: a server that cannot prove who it is never receives the password |

The double underscore separates the section from the field. None of this lives
in the repository: mail address, domain vocabulary and project names belong to
each person.

### macOS permissions

Asked **once**, on first use, as for any application. The package signature
being stable, neither an update nor a reinstallation asks again.

- **Microphone**: without it, the recording is silent.
- **Automation ▸ Microsoft Outlook**: only for sending mail. The system dialog
  does not always appear, the processing running detached:
  `System Settings ▸ Privacy & Security ▸ Automation`.

### Taking part

Off by default: a voice coming out of the speakers in the middle of a meeting is
something you ask for, not something you are given. The button is in the **En
direct** tab, and it can be pressed as often as you like: the process listening
to the meeting rereads the setting every slice, so it takes effect within
seconds without restarting anything.

```toml
[assistant]
actif = true          # the button writes this
nom = "Lucie"         # the first name it answers to
voix = "kokoro"       # kokoro (le modèle installé) | systeme | aucun
locuteur = 0          # quand le modèle porte plusieurs voix
repos = 180.0         # seconds between two unprompted remarks
creux_minimal = 2.0   # silence required before speaking at all
modele = "sonnet"     # what answers out loud; the minutes keep their own
```

What it answers with is not what writes the minutes. Spoken, an answer has
to come quickly; written, it has to be right. With Claude Code the process is
started once for the meeting and kept warm, and fed one question after
another: measured on a real transcript, the first answer of a cold process
came in 5 s, the next ones in 2 s, and sonnet was the fastest of the three
models at it (haiku, through this wire, was the slowest). See
`docs/corpus.md` for the figures.

Give it a first name rather than leaving "Greffier": a transcription model
renders a first name reliably, whereas "greffier" sits two edits away from
several common French words, and "le greffe du tribunal" is enough to wake it.

The voice is run by the sherpa-onnx already loaded for segmentation, so there is
no new dependency and nothing leaves the machine. The model is a French VITS,
picked **by ear** against three others, and it wins on the numbers too: 48x real
time, four seconds of speech computed in eight hundredths, 80 MB. The installer
fetches it. Without it the assistant falls back on the system voice, which every
machine ships and which everyone can hear is a machine.

**What it answers from.** What was said, first. Then the documents handed
over for the meeting (the **Conversation** tab, "Fournir un document"), and
the company's sources registered in `sources.toml` next to the configuration
file: the open tickets of a GitLab project, the open requests of a Jira
project, read only, and only what is registered. It names what it uses: "d'après
le document budget", "d'après GitLab". A source whose token is not there is
not read: it says it has no access and asks for the token, which goes in
**Réglages ▸ Sources d'entreprise**, pasted once, kept in a file of yours
alone (`jetons.toml`, mode 600) and never in the registry. With the web
search on (`conversation.recherche_web`), a fact outside the meeting is looked
up and its source named aloud. Each of the four is played end to end against
the real model in `tests/integration/test_context_scenarios.py`.

**Connected accounts.** The **Comptes** tab lists the services she may use,
Trello, GitLab, Jira and Microsoft 365 (Outlook, the calendar, the tasks),
and Google's calendar once an application is declared for it. Connecting is
one gesture per service, a key pasted where the tab says to get it, or a
code typed on Microsoft's page, nothing installed by hand. Under each
account, boxes to tick, one per power, reading and writing apart, and a
tick is a consent written at once. Behind the tab there is no algorithm
per service; she reaches the account through its tool server and may run
only the tools of the ticked powers, the model's command line being told
exactly those. Nothing she can reach deletes, archives or sends, the person
does that herself; drafts, yes, and she says so. Everything she did with
an account is written down and shown in the tab, « Lucie a lu ton agenda »,
one line per gesture, and she says it aloud too. The secrets stay in
`jetons.toml`, the person's own; the tool servers run on the machine, on
Node.js for Trello, GitLab and Microsoft and on `uvx` for Jira, and start
only for the accounts with a consent.

![The Comptes tab, Trello and GitLab cards with their powers to tick](assets/accounts.png)

## Does it actually work?

These are not claims: every line below has been run.

**Clean-room installation, macOS**: fresh clone, no model present, resumption
disabled. The 1.5 GB were really downloaded (no symbolic link in the model
folder), the tests passed, voice print model loaded.

**Installation on Linux, bare image**, reproducible by you:

```sh
docker build -f tools/install-proof-linux.Dockerfile -t greffier-preuve .
```

From a `python:3.13-slim` with nothing but git, the installer puts ffmpeg in
place through apt, falls back to faster-whisper for want of whisper.cpp,
downloads the models and the assistant's voice, falls back to `venv + pip` for
want of `uv`, prepares the transcription model, writes the configuration, then
1351 tests pass and a 192-dimension voice print is really extracted under Linux.

That fallback was dead until 2026-09-10: the installer announced it, skipped
creating the environment, and called an interpreter that did not exist. Which is
what "nothing works on Linux" looks like from the outside.

**Then on a real Linux desktop**, which the container could not show: the
installer goes all the way through, the window opens, and the chain runs on real
recordings. Four defects came out of it, all fixed, and they are written up in
[`docs/what-is-left.md`](docs/what-is-left.md).

**The live thread, replayed in real time**: a synthetic three-channel video
call is rewritten by ffmpeg at the speed of sound, which reproduces capture
exactly, indeterminate-size header included. The real command runs on it.
Result: the person at the microphone shown as "Toi" by the channel, the three
remote turns grouped into a single voice, a correction entered during the
meeting propagated to the following sentences **and paid into the voice bank**,
from which the final minutes pick it up.

Measured cost of a ten-second slice, end to end, on an Apple Silicon Mac:
**1.50 s**: splitting 0.04, channel levelling 0.53, transcription 0.89, voice
print 0.04. With the *large* model, for want of the small one: the ten-second
period holds with six times the margin needed.

**Real chain, end to end**: an integration test **synthesises a fake
two-voice meeting** (a real meeting contains working exchanges and identifiable
voices, so it cannot serve as a test fixture), runs it through whisper and
diarisation, and checks that both first names (spoken as self-introduction, as
address and as thanks) are found:

```sh
pytest -m integration
```

It is what found a defect invisible to the unit tests: whisper starts its first
line at `00:00,00` while the segmentation only detects speech at `00:00,30`, so
a self-introduction fell between two speaking turns and designated nobody.

The fixture is spoken by whichever synthesiser the machine carries: `say` on
macOS, and elsewhere **the assistant's own voice**, the French VITS the
installer already lays down: no new dependency, no network call. The proof
therefore runs where the tool runs, rather than only on the machine it was
written on. The round table is the exception: three people need three timbres,
and the French network carries two, so that one still asks for `say`.

**On real voices**: two public French interviews and a real four-person
meeting, since synthetic voices never talk over each other and never move away
from the microphone. Both interviews come out with the right two voices. On
[ES2002a of the AMI corpus](https://groups.inf.ed.ac.uk/ami/AMICorpusMirror/):
four people, one mixed channel, four headset tracks as an unarguable reference,
and four people come out as six. The transcription holds; the clustering
over-splits. Numbers in [`docs/what-is-left.md`](docs/what-is-left.md).

**Quality gate**: `ruff`, `mypy` and the tests, all three blocking, replayed by
`.github/workflows/ci.yml` on every push and every pull request. The full Linux
installation proof downloads the models, so it stays on manual dispatch.

## Use

```sh
greffier enregistrer "point recette"   # starts
greffier statut                        # where we are
greffier arreter                       # stops, transcribes, identifies, writes

greffier reunions                      # what has already been processed
greffier rechercher "budget révisé"     # find the meeting, speaker and timestamp
greffier voix                          # the voices of the last meeting
greffier voix --ecouter 3              # pull ten seconds out of it
greffier voix --nommer 3 --nom Josiane # name it: recognised from then on
greffier connus                        # the voices already in the bank
greffier oublier-une-personne "Élodie" # says where that name is written
greffier oublier-une-personne "Élodie" --faire   # and takes it out, everywhere

greffier assister                      # shows what is said, collects proposals
greffier propositions                  # links, instructions and decisions collected

greffier rejouer reunion.wav           # plays a recording as the microphone would:
                                       # live thread, assistant, minutes, no meeting needed

greffier exporter --format srt         # subtitles for a player or an editing suite
greffier exporter --format csv         # one line per turn, for a spreadsheet
greffier exporter --format html        # printable meeting report for a browser

greffier montage                       # the notable passages, real voices
greffier lire                          # the minutes read aloud
greffier tickets                       # the decided actions, ready to open
greffier tickets --creer recherche     # ... and opened on that source, one yes each
greffier archiver                      # compresses processed recordings
```

The HTML meeting report includes the saved minutes, when available, and the
timestamped transcript with speaker labels. It opens offline in a browser and
can be printed to PDF. Choose **Réunions → Exporter… → Rapport de réunion HTML**
in the window, or use `greffier exporter --format html --vers reunion.html`.
The report contains text, including speaker names when assigned. Recordings
and voiceprints stay separate.

### The window

![The views of the window: Meetings, Live, Voices, Conversation, Accounts, Settings](assets/views.svg)

```sh
greffier fenetre        # or double-click Greffier in the Launchpad
```

Everything can be done there without a terminal, and **the same on all three
systems**: Tkinter comes with Python, there is nothing to install.

![Greffier's window: a breathing recording dot and two live level meters](assets/demo.gif)

- **A guided tour, the first time.** The window opens with one element lit
  at a time and a bubble saying what it is for, nine stops from the start
  button to the settings, with Suivant, Précédent, Quitter and Escape at
  every one. It comes once; Réglages ▸ Prise en main starts it again.

  ![The tour on the Meetings tab, the Traiter button lit and its bubble below](assets/tour.png)
- **Start, pause, finish.** The pause earns its keep: an interruption must not
  force the session closed, or the processing starts and a second meeting has to
  be held, with two sets of minutes at the end.
- **Réunions ▸ Rechercher** finds words in saved meeting titles and transcripts
  on this computer. All words must occur in the same title or passage. Search
  ignores accents and case and shows who spoke and when for each passage.
- **`Toi` / `Les autres` level meters**, to check that the microphone is picking
  up *before* the meeting rather than an hour too late, and who is speaking
  right now. Provenance is enough to say: the microphone on one side, the system
  loopback on the other.
- **`Comptes` tab**: the accounts she may use, what she is allowed to do
  with each, and what she did with them.
- **`En direct` tab**: what is being said, as it comes, with who is speaking.
  The tab opens by itself when the meeting starts.
  - `Toi` comes from the **channel**: the microphone designates the person
    recording, without consulting any model, and without ever being wrong.
  - A name followed by a **`?`** comes from the voice print: it is a proposal,
    not an assertion.
  - Each slice of ten seconds is cut at the changes of speaker before a print
    is taken, so two people in the same ten seconds are two lines. A sentence
    astride two speakers, or a scrap too short to resemble anybody, is shown
    with `Les autres` rather than under a name that might be wrong.
  - **Clicking the name corrects it.** By default the correction covers the
    whole voice: when the tool gets the person wrong, it gets them wrong for
    every passage; "only this sentence" is there for overlaps. The correction
    shows at once, applies to the following sentences, goes into the voice bank,
    and that is how the final minutes find the person on their own.
- **The machine sets itself up**: microphone actually plugged in, system output
  switched to the capture loopback, gain raised if it is too low. Those three
  settings had to be done by hand during a real meeting, and their absence cost
  the voice of the person recording.
- **Naming voices**, by listening to ten seconds. A named voice goes into the
  bank and recognises itself afterwards.
- **Asking a question** about a set of minutes, and sending it by mail.

There is **no subject to type in**: the minutes give the meeting its title,
written after listening to it. Asking beforehand would assume you know what a
meeting is going to be about.

## Architecture

![What runs where: two channels, whisper, pyannote and TitaNet, the voice bank,
the assistant answering when called, and the only step that may leave the
machine](assets/how-it-works.svg)

Hexagonal: the domain at the centre, the techniques around it.

```
src/greffier/
├── domain/        business core, no dependency: models, name attribution rules,
│                  voice print matching, language profiles, what a machine can
│                  run. Testable without audio, without a disk, without a card.
├── ports/         interfaces the domain expects (Protocol)
├── application/   use cases: orchestration of the ports
├── adapters/      ffmpeg, whisper.cpp, sherpa-onnx, AI writer, Outlook,
│                  CoreAudio, configuration, system diagnosis, terminal wizard
├── interface/     the window (Tkinter): palette, drawn shapes, screens
├── cli.py         command-line interface (Typer), a primary adapter
├── wiring.py      the composition root: the only module that knows both the
│                  concrete adapters and the use cases, so it sits outside the
│                  layers rather than in one of them
└── locations.py   where files live per system. An adapter by nature, kept here
                   because its path is a published contract: tools/install.py
                   loads it literally, before anything else exists
macos/             audio device creation (Swift) and the .app bundle
tools/            the installer and the proof harnesses
skills/            what a coding assistant needs to repair an installation
```

The domain knows nothing of whisper, ffmpeg or Outlook. That is what makes it
possible to test the name attribution rules on hand-written sentences, in a few
milliseconds, without a 1.6 GB model.

None of that is held by good intentions. `tests/architecture/test_layers.py`
reads the imports with `ast` (late imports written inside functions included,
which is how they came back) and fails on a domain that touches the world, on
a use case that reaches for an adapter, and on any new module settling at the
package root. Six had settled there before it existed, and the tree above
described one of them.

## Distributing

```sh
uv build --wheel
pipx install dist/greffier-*.whl
```

The wheel is built under `dist/`. The installer and the first-launch guide
download the models separately.

The [release page](https://github.com/tanguychenier/greffier/releases/latest)
lists the downloads and their sizes. Choose `Greffier-macos-intel.zip` for an
Intel Mac or `Greffier-macos.zip` for Apple Silicon. On Windows, extract
`Greffier-windows.zip` and open `Greffier.exe`. On x86-64 Linux, use the AppImage
after marking it executable, or run the installer from `Greffier-linux.tar.gz`.
The release builds and checks are defined in
[`.github/workflows/release.yml`](.github/workflows/release.yml).

## Development

The installer already does everything needed to run the tool. To work on it,
the environment comes from the lockfile, and the checks run through it:

```sh
uv sync --group dev --extra api      # .venv from uv.lock: the package, the HTTP door, the tools
uv run pytest                        # likewise uv run ruff check src tests tools, uv run mypy
```

To recalibrate the voice recognition thresholds on a recording of your own:

```sh
uv run tools/calibrate_thresholds.py <recording.wav>
uv run tools/check_joins.py <recording.wav>
```

The method and the thresholds in force are in
[`docs/calibration.md`](docs/calibration.md).

To check that the assistant hears her name in your voice, no meeting
needed, ten questions into the microphone:

```sh
uv run tools/measure_the_name.py --record 10
```

It says what the live model heard on each take, with the seed the watch
gives it and without, and how many times out of ten she was called.

Install the git hooks once and for all:

```sh
./tools/hooks/install.sh
```

A commit that does not pass `ruff`, `mypy` and the tests is then **refused**.
The conventions expected of a patch (atomic commits, the Angular convention,
the layer rules, what the four kinds of test are for) are in
[`CONTRIBUTING.md`](CONTRIBUTING.md).
Running the checks "on the side" is not enough: three quality remarks made it
into commits before that guard existed. `--no-verify` remains possible,
knowingly.

## State

The port from the original scripts is complete. The pipeline has been tried
on real meetings, public recordings and a synthetic reference meeting. Release
checks run the packaged application and process that reference on macOS, Linux
and Windows. Consult [runtime verification](docs/runtime-verification.md) for
what these checks cover and what still requires a hardware trial. The dated
notes in [`docs/what-is-left.md`](docs/what-is-left.md) record earlier findings.

## Driving it from a site

```sh
uv pip install -e '.[api]'
greffier api            # 127.0.0.1:8765, and prints the token
```

A primary adapter like the window: it holds no rule of its own, hands what
arrives to the same chain, and returns what comes back.

| | |
|---|---|
| `GET /sante` | open, says the door answers and nothing else |
| `GET /reunions` | the meetings: title, day, length, people, words |
| `GET /reunions/{id}` | one of them |
| `GET /reunions/{id}/compte-rendu` | the minutes, as markdown |
| `GET /reunions/{id}/transcription` | the transcript, attributed and timestamped |
| `GET /memoire` | what earlier meetings left: decisions, open points |
| `POST /reunions` | hands over a recording, **202** and an identifier |
| `GET /travaux/{id}` | the phases of that processing, the ones the window paints |

An hour of transcription is not a request: handing over a recording answers at
once with an identifier, and the phases are read back. The chains run **one at
a time**: the models and the graphics memory they take do not fit twice, so a
second recording waits in the phase `attente` until the first is done. The last
200 finished jobs stay readable on `/travaux/{id}`; a queued or running one is
never forgotten.

A recording is copied to disk in chunks, never held in memory, and refused with
**413** past `taille_max_mo` in the `[api]` section: 4096 MiB by default, where
two hours of 48 kHz stereo 16-bit WAV weigh about 1.4 GB. A refused upload
leaves nothing behind. The limit bounds what reaches the recordings folder, not
what the server receives: a request whose `Content-Length` declares more than
the limit is refused before a byte of its body is read, but one that declares
no length is received in full, into a temporary file of the framework's, before
the count refuses it.

The file's name becomes the identifier, and a file name in three folders, so it
is checked before anything is written: a letter or digit first, then letters,
digits, `.`, `-` and `_`, 121 characters at most, with one of nine extensions:
`.wav`, `.flac`, `.mp3`, `.ogg` and `.opus`, which the chain opens as they are,
and `.m4a`, `.mp4`, `.mkv` and `.webm`, containers the worker first converts to
a `.wav` beside the deposit, in the phase `conversion`, as the window does for a
dropped video (the voice separation reads the recording through libsndfile,
which does not open them). Anything else is **422**, and so is an identifier of
another shape in a path. That shape is the door's: a meeting the window made from a
dropped file keeps the file's own stem as its identifier, so one named with a
space or an accent is listed by `GET /reunions` but refused on `/reunions/{id}`;
the window's own recordings are always of the right shape. A name already
taken, in any format, is **409** rather than an overwrite: the minutes and the
transcript are keyed by that name, and the name is taken from the first byte of
its upload, so two deposits of one name at once end **202** and **409**, never
one on top of the other.

Every route but `/sante` wants `Authorization: Bearer <token>`, the
documentation included: `/openapi.json`, `/docs` and `/redoc` answer **401**
without it, since the schema is a map of the door and the first thing anyone
probing the port would want. A client carrying the token reads them; a browser
alone does not. The token is written into `config.toml` the first time the door
is opened, so a site is configured once; **an empty setting does not mean an
open door**, it means no answer at all.

**What it does not serve, deliberately: the voice bank.** Voice prints are
biometric data within the meaning of Article 9, and a door that serves them
turns a tool where nothing leaves the machine into one where everything can.
Minutes, transcripts and what earlier meetings left are what a site needs; the
voices stay here. Nor does any route send anything anywhere: a door that could
mail the minutes is a door that spams.

It binds the loopback unless told otherwise, and says so plainly when told
otherwise.

## Licence

**PolyForm Noncommercial 1.0.0** ([text](LICENCE)). The tool is written for
universities, research laboratories, public institutions and anyone using it for
their own account, and the licence names them explicitly: charitable organisations,
educational institutions, public research organisations, public safety and
health organisations, environmental protection organisations and government
institutions, *regardless of the source of their funding*.

Commercial use is the one thing it does not cover, and that needs a separate
agreement. Say so and we will talk.

A word on the term: a licence that restricts the field of use is **not** "open
source" in the sense the OSI gives the phrase: the source is open, read it,
fork it, send patches, but a company may not build a business on it without
asking. Versions published up to and including `v0.3.11` went out under the MIT
licence, and stay under it for whoever obtained them.

## Frame

Named voice prints are biometric data within the meaning of Article 9 of the
GDPR. They do not leave the machine, but participants must be told that the
meeting is being recorded and the voices recognised.
