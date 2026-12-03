"""Asking GitHub whether a version later than the installed one exists."""

from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as package_version
from pathlib import Path, PurePosixPath, PureWindowsPath
from typing import Any

from greffier.domain.version import is_newer

REPOSITORY = "tanguychenier/greffier"

TIMEOUT = 5.0

DOWNLOAD_DELAY = 600.0

APPIMAGE_ASSET = "Greffier-x86_64.AppImage"

ARTEFACTS = {
    "Darwin": "Greffier-macos.zip",
    "Windows": "Greffier-windows.zip",
    "Linux": "Greffier-linux.tar.gz",
}

# Where one system ships one build per processor. The macOS bundle carries its
# interpreter and wheels as compiled: the Apple Silicon one, installed on an
# Intel Mac, answers « bad CPU type in executable » and never starts again.
# Apple Silicon keeps the plain name, which the bundles already installed ask for.
ARTEFACTS_BY_PROCESSOR = {
    ("Darwin", "x86_64"): "Greffier-macos-intel.zip",
}

@dataclass(frozen=True, slots=True)
class Verdict:
    """What the check learned. With `trouble` filled in, nothing is certain."""

    installed: str
    available: str = ""
    address: str = ""
    trouble: str = ""
    artefact: str = ""
    artefact_name: str = ""
    artefact_sha256: str = ""

    @property
    def downloadable(self) -> bool:
        """True when there is a binary to install for this machine."""
        return bool(self.available and self.artefact)

    @property
    def up_to_date(self) -> bool:
        return not self.trouble and not self.available

    @property
    def update(self) -> bool:
        return bool(self.available)

    def say(self) -> str:
        """One sentence for the screen, in French, without jargon."""
        if self.trouble:
            return f"Vérification impossible : {self.trouble}"
        if self.available:
            return f"Version {self.available} disponible (vous avez {self.installed})."
        return f"À jour : version {self.installed}."

def installed_version() -> str:
    """The version of the bundle in place, or an empty string."""
    try:
        installed = package_version("greffier")
    except PackageNotFoundError:
        installed = ""
    from_the_sources = _project_version()
    return from_the_sources or installed

def _project_version() -> str:
    """The version written in pyproject.toml, when it can be reached."""
    project = Path(__file__).resolve().parents[3] / "pyproject.toml"
    if not project.exists():
        return ""
    try:
        import tomllib

        with project.open("rb") as stream:
            return str(tomllib.load(stream).get("project", {}).get("version", ""))
    except (OSError, ValueError):
        return ""

def build_repository() -> Path | None:
    """The repository this bundle was built from, if it is still there."""
    grave = os.environ.get("GREFFIER_DEPOT_SOURCE", "").strip()
    if not grave:
        return None
    path = Path(grave)
    return path if (path / "macos" / "construire.sh").exists() else None

def installable() -> tuple[bool, str]:
    """Can it install from here? If not, why."""
    store = build_repository()
    if store is None:
        return (False, "le dépôt d'origine est introuvable")
    if shutil.which("git") is None:
        return (False, "git est introuvable")
    state = subprocess.run(
        ["git", "-C", str(store), "status", "--porcelain"],
        capture_output=True, text=True, check=False,
    )
    if state.returncode != 0:
        return (False, "ce dossier n'est pas un dépôt git")
    if state.stdout.strip():
        return (False, "le dépôt porte des modifications non validées")
    return (True, str(store))

_RELAY = """#!/bin/bash
set -u
exec >>"$3" 2>&1
echo "=== mise à jour lancée le $(date '+%Y-%m-%d %H:%M:%S') ==="
for _ in $(seq 1 60); do
  kill -0 "$2" 2>/dev/null || break
  sleep 0.5
done
if kill -0 "$2" 2>/dev/null; then
  echo "✗ l'application n'a pas quitté : rien n'a été touché"
  exit 1
fi
cd "$1" || exit 1
git pull --ff-only || { echo "✗ git pull a échoué : le paquet est intact"; exit 1; }
bash macos/construire.sh || { echo "✗ la reconstruction a échoué"; exit 1; }
echo "✓ mis à jour, relancement"
open -a "$4"
"""

def install(app: str = "Greffier") -> tuple[bool, str]:
    """Starts the update relay, then hands back so we can close.

    Updates nothing by itself: it prepares, and the caller has to quit right after.
    The relay waits for this process to end before touching the bundle.
    """
    possible, because = installable()
    if not possible:
        return (False, because)

    log = Path.home() / "Library" / "Logs" / "Greffier-maj.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    script = Path(tempfile.gettempdir()) / "greffier-mise-a-jour.sh"
    script.write_text(_RELAY, encoding="utf-8")
    script.chmod(0o755)
    try:
        subprocess.Popen(
            ["/bin/bash", str(script), because, str(os.getpid()), str(log), app],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except OSError as trouble:
        return (False, str(trouble))
    return (True, str(log))

def bundle_of_this_process(argv0: str = "") -> Path | None:
    """The .app bundle this process runs from, if there is one."""
    executable = Path(argv0 or sys.executable).resolve()
    for parent in executable.parents:
        if parent.suffix == ".app":
            return parent
    return None

def download(
    url: str, target: Path, timeout: float = DOWNLOAD_DELAY,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[bool, str]:
    """Writes the artifact to disk. Never raises.

    In chunks, reporting progress: this is a hundred and fifty megabytes, and a
    window that froze silently for two minutes passed for broken.
    """
    # The address comes out of the release's JSON: https or nothing, so that
    # a tampered answer cannot make urlopen read a local file.
    if not url.startswith("https://"):
        return (False, f"adresse refusée, https attendu : {url}")
    the_request = urllib.request.Request(  # noqa: S310  # https checked above
        url, headers={"User-Agent": "Greffier"})
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with urllib.request.urlopen(the_request, timeout=timeout) as response:  # noqa: S310
            total = int(response.headers.get("Content-Length") or 0)
            received = 0
            with target.open("wb") as output:
                while chunk := response.read(262144):
                    output.write(chunk)
                    received += len(chunk)
                    if progress is not None:
                        progress(received, total)
    except (urllib.error.URLError, TimeoutError):
        return (False, "pas de réseau")
    except (OSError, ValueError) as trouble:
        return (False, str(trouble))
    if target.stat().st_size == 0:
        return (False, "archive vide")
    return (True, str(target))

def unpack(archive: Path, folder: Path, *, native_bundle: bool = False) -> tuple[bool, str]:
    """Opens the archive into a folder. Returns the path of what it holds."""
    import tarfile
    import zipfile

    try:
        folder.mkdir(parents=True, exist_ok=True)
        if archive.name.endswith(".zip"):
            with zipfile.ZipFile(archive) as z:
                escaping = next((m for m in z.namelist() if _escapes(folder, m)), "")
                if escaping:
                    return (False, f"l'archive écrit hors du dossier : {escaping}")
                if not native_bundle:
                    z.extractall(folder)  # noqa: S202  # every name was checked by _escapes
            if native_bundle:
                # The verified release archive was created by ditto. The
                # generic ZIP extractor drops executable bits and symlinks.
                subprocess.run(["/usr/bin/ditto", "-x", "-k", str(archive), str(folder)],
                               capture_output=True, check=True, timeout=DOWNLOAD_DELAY)
        elif archive.name.endswith((".tar.gz", ".tgz")):
            with tarfile.open(archive) as a:
                a.extractall(folder, filter="data")
        else:
            return (False, f"format inconnu : {archive.name}")
    except (OSError, ValueError, subprocess.SubprocessError, zipfile.BadZipFile,
            tarfile.TarError) as trouble:
        return (False, str(trouble))
    return (True, str(folder))

def _escapes(folder: Path, member: str) -> bool:
    """Would this zip member land outside the folder once extracted?

    `ZipFile.extractall` does strip a leading slash and the ".." components,
    but silently, and it knows nothing of a symbolic
    link already sitting in the folder. The name is read in both spellings because
    a zip written on Windows may carry a drive letter or backslashes that a POSIX
    path would take for one plain file name.
    """
    for shape in (PurePosixPath(member), PureWindowsPath(member)):
        if shape.drive or shape.root or ".." in shape.parts:
            return True
    return not (folder / member).resolve().is_relative_to(folder.resolve())

_BINARY_RELAY = """#!/bin/bash
set -u
exec >>"$3" 2>&1
echo "=== mise a jour binaire lancee le $(date '+%Y-%m-%d %H:%M:%S') ==="
NEUF="$1"; PID="$2"; APP="$4"
ATELIER="$5"
trap 'rm -rf "$ATELIER"' EXIT
for _ in $(seq 1 120); do
  kill -0 "$PID" 2>/dev/null || break
  sleep 0.5
done
if kill -0 "$PID" 2>/dev/null; then
  echo "x l'application n'a pas quitte : rien n'a ete touche"
  exit 1
fi
[ -d "$NEUF" ] || { echo "x le paquet telecharge est introuvable"; exit 1; }
DE_COTE="$APP.precedent"
rm -rf "$DE_COTE"
if ! mv "$APP" "$DE_COTE"; then
  echo "x impossible de mettre l'ancienne version de cote"
  exit 1
fi
if ! mv "$NEUF" "$APP"; then
  echo "x remplacement impossible, ancienne version remise"
  mv "$DE_COTE" "$APP" 2>/dev/null || true
  exit 1
fi
LSREG="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
[ -x "$LSREG" ] && "$LSREG" -f "$APP" 2>/dev/null
open -a "$APP" || true
for _ in $(seq 1 24); do
  pgrep -f "$APP/Contents/MacOS/" >/dev/null 2>&1 && break
  sleep 0.5
done
if pgrep -f "$APP/Contents/MacOS/" >/dev/null 2>&1; then
  echo "v mis a jour et relance"
  rm -rf "$DE_COTE"
else
  echo "x la nouvelle version ne demarre pas, ancienne version remise"
  rm -rf "$APP"
  mv "$DE_COTE" "$APP" 2>/dev/null || true
  open -a "$APP" || true
  exit 1
fi
"""

def install_from_release(
    verdict: Verdict, argv0: str = "",
    progress: Callable[[int, int], None] | None = None,
) -> tuple[bool, str]:
    """Downloads this system's artifact and puts it in place.

    This is the path for whoever does not have the repository: the vast majority.
    Nothing is compiled, nothing is cloned.
    """
    if not verdict.downloadable:
        return (False, "aucun binaire publié pour ce système")
    if not verdict.artefact_sha256:
        return (False, "l'empreinte SHA-256 de l'archive est introuvable")
    try:
        atelier = Path(tempfile.mkdtemp(prefix="greffier-maj."))
    except OSError as trouble:
        return (False, str(trouble))
    ready = False
    try:
        archive = atelier / verdict.artefact_name
        received, where_ = download(verdict.artefact, archive, progress=progress)
        if not received:
            return (False, where_)
        with archive.open("rb") as source:
            digest = hashlib.file_digest(source, "sha256").hexdigest()
        if digest != verdict.artefact_sha256:
            return (False, "l'empreinte SHA-256 ne correspond pas à l'archive publiée")
        system = platform.system()
        if system == "Linux" and verdict.artefact_name == APPIMAGE_ASSET:
            archive.chmod(stat.S_IMODE(archive.stat().st_mode) | stat.S_IXUSR)
            ready = True
            return (True, str(archive))
        on_mac = system == "Darwin"
        destination = atelier / "contenu"
        opened, unpack_error = unpack(archive, destination, native_bundle=on_mac)
        if not opened:
            return (False, unpack_error)
        archive.unlink()
        result = _start_bundle_update(atelier, argv0) if on_mac else (True, str(destination))
        ready = result[0]
        return result
    except OSError as trouble:
        return (False, str(trouble))
    finally:
        if not ready:
            shutil.rmtree(atelier, ignore_errors=True)


def _start_bundle_update(atelier: Path, argv0: str) -> tuple[bool, str]:
    package = atelier / "contenu" / "Greffier.app"
    executable = package / "Contents" / "MacOS" / "Greffier"
    if not executable.is_file() or not os.access(executable, os.X_OK):
        return (False, "l'archive ne contient pas d'application Greffier exécutable")
    try:
        subprocess.run(["/usr/bin/codesign", "--verify", "--deep", "--strict", str(package)],
                       capture_output=True, check=True, timeout=60)
    except subprocess.SubprocessError:
        return (False, "la signature du paquet macOS est invalide")
    app = bundle_of_this_process(argv0)
    if app is None:
        return (False, "cette version ne tourne pas depuis un paquet")

    log = Path.home() / "Library" / "Logs" / "Greffier-maj.log"
    log.parent.mkdir(parents=True, exist_ok=True)
    script = atelier / "mise-a-jour.sh"
    script.write_text(_BINARY_RELAY, encoding="utf-8")
    script.chmod(0o755)
    try:
        subprocess.Popen(
            ["/bin/bash", str(script), str(package), str(os.getpid()),
             str(log), str(app), str(atelier)],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except OSError as trouble:
        return (False, str(trouble))
    return (True, str(log))

def bundle_is_newer(argv0: str = "") -> bool:
    """Is the bundle on disk newer than the running process?"""

    executable = Path(argv0 or sys.executable)
    if "/Contents/MacOS/" not in str(executable):
        return False
    try:
        pose = executable.stat().st_mtime
        return pose > _LOADED_ON
    except OSError:
        return False

_LOADED_ON = time.time()

def check(store: str = REPOSITORY, timeout: float = TIMEOUT) -> Verdict:
    """Asks about the latest published release. Never raises."""
    installed = installed_version()
    if not installed:
        return Verdict(installed="", trouble="version installée inconnue")

    address = f"https://api.github.com/repos/{store}/releases/latest"
    the_request = urllib.request.Request(
        address,
        headers={"Accept": "application/vnd.github+json", "User-Agent": "Greffier"},
    )
    try:
        with urllib.request.urlopen(the_request, timeout=timeout) as response:  # noqa: S310  # literal https
            content = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as trouble:
        trouble.close()
        if trouble.code == 404:
            return Verdict(installed=installed, trouble="aucune version publiée")
        return Verdict(installed=installed, trouble=f"réponse {trouble.code} de GitHub")
    except (urllib.error.URLError, TimeoutError):
        return Verdict(installed=installed, trouble="pas de réseau")
    except (ValueError, OSError) as trouble:
        return Verdict(installed=installed, trouble=str(trouble))

    if not isinstance(content, dict):
        return Verdict(installed=installed, trouble="réponse inattendue")
    label = str(content.get("tag_name", "")).strip()
    if not label:
        return Verdict(installed=installed, trouble="version publiée sans étiquette")
    if not is_newer(label, installed):
        return Verdict(installed=installed)
    name, url, sha256 = _artifact_for_this_system(content)
    return Verdict(
        installed=installed,
        available=label.lstrip("v"),
        address=str(content.get("html_url", "")),
        artefact=url,
        artefact_name=name,
        artefact_sha256=sha256,
    )

def _artifact_for_this_system(publication: dict[str, Any]) -> tuple[str, str, str]:
    """The name, address and SHA-256 of the artifact for this system.

    A release carries several distributions, which are not interchangeable.
    """
    expected = _artifact_name_for_this_machine()
    if not expected:
        return ("", "", "")
    for piece in publication.get("assets") or []:
        if not isinstance(piece, dict):
            continue
        if str(piece.get("name", "")) == expected:
            url = piece.get("browser_download_url")
            digest = re.fullmatch(r"sha256:([a-f0-9]{64})", str(piece.get("digest", "")), re.I)
            return (expected, url if isinstance(url, str) else "",
                    digest[1].lower() if digest else "")
    return ("", "", "")

def _artifact_name_for_this_machine() -> str:
    system = platform.system()
    processor = platform.machine()
    if system == "Linux" and processor == "x86_64" and os.environ.get("APPIMAGE"):
        return APPIMAGE_ASSET
    return ARTEFACTS_BY_PROCESSOR.get((system, processor), ARTEFACTS.get(system, ""))
