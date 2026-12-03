"""Knowing whether a later version exists, without ever bringing the window down."""

import hashlib
import json
import os
import stat
import subprocess
import sys
import urllib.error
from io import BytesIO
from typing import ClassVar

import pytest

from greffier.adapters import updates


@pytest.fixture
def installed_0_2_0(monkeypatch):
    monkeypatch.setattr(updates, "installed_version", lambda: "0.2.0")


def answer(monkeypatch, content: dict) -> None:
    class Response(BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(
        updates.urllib.request, "urlopen",
        lambda *_a, **_k: Response(json.dumps(content).encode("utf-8")),
    )


def answer_bytes(monkeypatch, bytes_read: bytes) -> None:
    """A binary answer with its length: the length is what makes the progress."""
    class Response(BytesIO):
        headers: ClassVar[dict[str, str]] = {"Content-Length": str(len(bytes_read))}

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    monkeypatch.setattr(
        updates.urllib.request, "urlopen", lambda *_a, **_k: Response(bytes_read)
    )


def fail_to_answer(monkeypatch, trouble: Exception) -> None:
    def fall(*_args, **_options):
        raise trouble

    monkeypatch.setattr(updates.urllib.request, "urlopen", fall)


class TestWhenThereIsSomethingBetter:
    @pytest.mark.usefixtures("installed_0_2_0")
    def test_a_later_version_is_offered(self, monkeypatch):
        answer(monkeypatch, {"tag_name": "v0.3.0", "html_url": "https://exemple/0.3.0"})
        verdict = updates.check()
        assert verdict.update
        assert verdict.available == "0.3.0"
        assert verdict.address == "https://exemple/0.3.0"

    @pytest.mark.usefixtures("installed_0_2_0")
    def test_the_sentence_says_both_versions(self, monkeypatch):
        answer(monkeypatch, {"tag_name": "v0.3.0"})
        said = updates.check().say()
        assert "0.3.0" in said and "0.2.0" in said


class TestWhenThereIsNothingBetter:
    @pytest.mark.usefixtures("installed_0_2_0")
    def test_the_same_version_offers_nothing(self, monkeypatch):
        answer(monkeypatch, {"tag_name": "v0.2.0"})
        assert updates.check().up_to_date

    @pytest.mark.usefixtures("installed_0_2_0")
    def test_an_earlier_version_offers_nothing(self, monkeypatch):
        """A release older than the installed one must trigger nothing."""
        answer(monkeypatch, {"tag_name": "v0.1.0"})
        assert updates.check().up_to_date


class TestWhenNothingAnswers:
    """A check that brought the window down would be a very poor trade."""

    @pytest.mark.usefixtures("installed_0_2_0")
    def test_with_no_network_the_trouble_is_reported(self, monkeypatch):
        fail_to_answer(monkeypatch, urllib.error.URLError("injoignable"))
        verdict = updates.check()
        assert "réseau" in verdict.trouble
        assert not verdict.update

    @pytest.mark.usefixtures("installed_0_2_0")
    def test_no_published_version_is_not_a_failure(self, monkeypatch):
        fail_to_answer(monkeypatch, urllib.error.HTTPError("u", 404, "absent", {}, None))  # type: ignore[arg-type]
        assert "aucune version publiée" in updates.check().trouble

    @pytest.mark.usefixtures("installed_0_2_0")
    def test_an_unreadable_answer_raises_nothing(self, monkeypatch):
        monkeypatch.setattr(updates.urllib.request, "urlopen",
                            lambda *_a, **_k: (_ for _ in ()).throw(ValueError("cassé")))
        assert updates.check().trouble

    @pytest.mark.usefixtures("installed_0_2_0")
    def test_a_release_with_no_tag_is_refused(self, monkeypatch):
        answer(monkeypatch, {"html_url": "https://exemple"})
        assert "étiquette" in updates.check().trouble

    def test_with_no_installed_version_nothing_is_concluded(self, monkeypatch):
        monkeypatch.setattr(updates, "installed_version", lambda: "")
        assert updates.check().trouble


class TestInstallingFromTheSources:
    """An update must never carry away the work of whoever is developing."""

    def a_git_repository(self, tmp_path, clean: bool = True):
        store = tmp_path / "greffier"
        (store / "macos").mkdir(parents=True)
        (store / "macos" / "construire.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        self._git(store, "init", "-q")
        self._git(store, "add", "-A")
        self._git(store, "commit", "-qm", "socle")
        if not clean:
            (store / "macos" / "construire.sh").write_text("modifié\n", encoding="utf-8")
        return store

    @staticmethod
    def _git(store, *arguments: str) -> str:
        """git on the test's repository, and on it alone.

        Under `git rebase --exec` the inherited environment carries GIT_DIR and
        GIT_WORK_TREE, which git obeys over -C: the fixture then committed into
        the repository running the test (seen: a stray commit, a moved HEAD).
        Nothing GIT_* gets through. The identity is given here; HOME is the
        test's folder and GIT_CONFIG_NOSYSTEM is set, so that neither the
        global config (a signing key, a hook) nor the system one
        (core.hooksPath, init.defaultBranch in /etc/gitconfig) has a say.
        """
        environment = {
            "PATH": os.environ.get("PATH", ""),
            "HOME": str(store.parent),
            "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "n", "GIT_AUTHOR_EMAIL": "e@x",
            "GIT_COMMITTER_NAME": "n", "GIT_COMMITTER_EMAIL": "e@x",
        }
        # On Windows, git does not start without SYSTEMROOT in its environment.
        if "SYSTEMROOT" in os.environ:
            environment["SYSTEMROOT"] = os.environ["SYSTEMROOT"]
        done = subprocess.run(
            ["git", "-C", str(store), *arguments],
            check=True, env=environment, capture_output=True, text=True,
        )
        return done.stdout

    def test_the_fixture_ignores_the_git_variables_of_its_caller(self, monkeypatch, tmp_path):
        """A bogus GIT_DIR around the fixture: the repository is still built in
        its own folder, with its one commit, and nothing lands where GIT_DIR says."""
        elsewhere = tmp_path / "nowhere"
        monkeypatch.setenv("GIT_DIR", str(elsewhere / ".git"))
        monkeypatch.setenv("GIT_WORK_TREE", str(elsewhere))
        store = self.a_git_repository(tmp_path)
        assert (store / ".git").is_dir()
        assert self._git(store, "log", "--format=%s").split() == ["socle"]
        assert not elsewhere.exists()

    def test_with_no_repository_recorded_installing_is_refused(self, monkeypatch):
        monkeypatch.delenv("GREFFIER_DEPOT_SOURCE", raising=False)
        possible, because = updates.installable()
        assert possible is False
        assert "introuvable" in because

    def test_a_folder_that_is_not_a_repository_is_refused(self, monkeypatch, tmp_path):
        (tmp_path / "macos").mkdir()
        (tmp_path / "macos" / "construire.sh").write_text("#!/bin/bash\n", encoding="utf-8")
        monkeypatch.setenv("GREFFIER_DEPOT_SOURCE", str(tmp_path))
        possible, because = updates.installable()
        assert possible is False
        assert "git" in because

    def test_a_clean_repository_is_accepted(self, monkeypatch, tmp_path):
        store = self.a_git_repository(tmp_path)
        monkeypatch.setenv("GREFFIER_DEPOT_SOURCE", str(store))
        possible, where_in = updates.installable()
        assert possible is True
        assert where_in == str(store)

    def test_a_modified_repository_is_refused(self, monkeypatch, tmp_path):
        """« git pull » on a dirty tree half fails: better refuse beforehand."""
        store = self.a_git_repository(tmp_path, clean=False)
        monkeypatch.setenv("GREFFIER_DEPOT_SOURCE", str(store))
        possible, because = updates.installable()
        assert possible is False
        assert "non validées" in because


class TestTheRelayScript:
    """The relay waits for the process to die before touching the bundle."""

    def test_it_waits_for_the_process_to_end(self):
        assert 'kill -0 "$2"' in updates._RELAY

    def test_it_refuses_to_act_while_the_application_still_runs(self):
        assert "n'a pas quitté" in updates._RELAY

    def test_it_never_merges(self):
        """A diverged repository must not be patched up by an update."""
        assert "git pull --ff-only" in updates._RELAY

    def test_a_pull_that_fails_leaves_the_bundle_untouched(self):
        assert "le paquet est intact" in updates._RELAY

    def test_it_starts_the_application_again(self):
        assert "open -a" in updates._RELAY


class TestABundleNewerThanTheProcess:
    """A rebuilt bundle does not replace the application already running.

    Measured cost: two hours spent looking for three buttons in a window opened
    the day before, when they had been in the bundle since the morning. The window
    can now say so, and `construire.sh` can relaunch.
    """

    def test_outside_a_bundle_the_question_does_not_arise(self):
        """From the command line, the code follows the repository."""
        from greffier.adapters.updates import bundle_is_newer

        assert not bundle_is_newer("/usr/bin/python3")

    def test_a_bundle_laid_down_after_startup_is_flagged(self, tmp_path):
        from greffier.adapters import updates

        wrong = tmp_path / "Greffier.app" / "Contents" / "MacOS"
        wrong.mkdir(parents=True)
        executable = wrong / "Greffier"
        executable.write_text("")
        # The module was loaded before this file existed: it is exactly
        # the situation of a package rebuilt under a running application.
        assert updates.bundle_is_newer(str(executable))

    def test_an_older_bundle_says_nothing(self, tmp_path):
        import os
        import time

        from greffier.adapters import updates

        wrong = tmp_path / "Greffier.app" / "Contents" / "MacOS"
        wrong.mkdir(parents=True)
        executable = wrong / "Greffier"
        executable.write_text("")
        former = time.time() - 3600
        os.utime(executable, (former, former))
        assert not updates.bundle_is_newer(str(executable))

    def test_a_vanished_executable_does_not_raise(self, tmp_path):
        from greffier.adapters.updates import bundle_is_newer

        absent = tmp_path / "Greffier.app" / "Contents" / "MacOS" / "Greffier"
        assert not bundle_is_newer(str(absent))


class TestTheArtefactForThisSystem:
    """The button has to take the archive of **this** system, and no other.

    All three are attached to the same published version. Installing a Windows
    archive on a Mac would produce nothing that launches.
    """

    PUBLICATION: ClassVar[dict[str, object]] = {
        "tag_name": "v0.3.0",
        "html_url": "https://exemple/0.3.0",
        "assets": [
            {"name": "Greffier-macos.zip",
             "browser_download_url": "https://exemple/Greffier-macos.zip"},
            {"name": "Greffier-macos-intel.zip",
             "browser_download_url": "https://exemple/Greffier-macos-intel.zip"},
            {"name": "Greffier-windows.zip",
             "browser_download_url": "https://exemple/Greffier-windows.zip"},
            {"name": "Greffier-linux.tar.gz",
             "browser_download_url": "https://exemple/Greffier-linux.tar.gz"},
            {"name": updates.APPIMAGE_ASSET,
             "browser_download_url": f"https://exemple/{updates.APPIMAGE_ASSET}"},
        ],
    }

    @pytest.mark.parametrize(("system", "processor", "expected"), [
        ("Darwin", "arm64", "Greffier-macos.zip"),
        ("Darwin", "x86_64", "Greffier-macos-intel.zip"),
        ("Windows", "AMD64", "Greffier-windows.zip"),
        ("Linux", "x86_64", "Greffier-linux.tar.gz"),
    ])
    @pytest.mark.usefixtures("installed_0_2_0")
    def test_every_system_takes_its_own(
        self, monkeypatch, system, processor, expected
    ):
        monkeypatch.setattr(updates.platform, "system", lambda: system)
        monkeypatch.setattr(updates.platform, "machine", lambda: processor)
        monkeypatch.delenv("APPIMAGE", raising=False)
        answer(monkeypatch, self.PUBLICATION)
        verdict = updates.check()
        assert verdict.artefact_name == expected
        assert verdict.artefact.endswith(expected)
        assert verdict.downloadable

    @pytest.mark.parametrize(("processor", "expected"), [
        ("x86_64", updates.APPIMAGE_ASSET),
        ("aarch64", "Greffier-linux.tar.gz"),
    ])
    @pytest.mark.usefixtures("installed_0_2_0")
    def test_running_appimage_selects_its_build(self, monkeypatch, tmp_path, processor, expected):
        monkeypatch.setattr(updates.platform, "system", lambda: "Linux")
        monkeypatch.setattr(updates.platform, "machine", lambda: processor)
        monkeypatch.setenv("APPIMAGE", str(tmp_path / "running.AppImage"))
        answer(monkeypatch, self.PUBLICATION)
        assert updates.check().artefact_name == expected

    @pytest.mark.usefixtures("installed_0_2_0")
    def test_an_intel_mac_never_takes_the_apple_silicon_bundle(
        self, monkeypatch
    ):
        """Up to 0.3.32 only the arm64 bundle was published: an Intel Mac that
        installed it would be left with an application that no longer starts."""
        monkeypatch.setattr(updates.platform, "system", lambda: "Darwin")
        monkeypatch.setattr(updates.platform, "machine", lambda: "x86_64")
        apple_silicon_only = {
            **self.PUBLICATION,
            "assets": [{"name": "Greffier-macos.zip",
                        "browser_download_url": "https://exemple/Greffier-macos.zip"}],
        }
        answer(monkeypatch, apple_silicon_only)
        verdict = updates.check()
        assert not verdict.downloadable
        assert verdict.update, "la version reste annoncée, seule l'archive manque"

    @pytest.mark.usefixtures("installed_0_2_0")
    def test_an_unknown_system_offers_nothing(
        self, monkeypatch
    ):
        monkeypatch.setattr(updates.platform, "system", lambda: "Haiku")
        answer(monkeypatch, self.PUBLICATION)
        verdict = updates.check()
        assert not verdict.downloadable
        assert (verdict.artefact_name, verdict.artefact) == ("", "")
        assert verdict.update, "la version reste annoncée, seule l'archive manque"

    @pytest.mark.usefixtures("installed_0_2_0")
    def test_an_archive_with_no_address_is_not_downloadable(self, monkeypatch):
        """Read as the text « None », a missing address passed for a download."""
        monkeypatch.setattr(updates.platform, "system", lambda: "Darwin")
        monkeypatch.setattr(updates.platform, "machine", lambda: "arm64")
        answer(monkeypatch, {"tag_name": "v0.3.0", "assets": [{"name": "Greffier-macos.zip"}]})
        verdict = updates.check()
        assert verdict.artefact == ""
        assert not verdict.downloadable

    @pytest.mark.usefixtures("installed_0_2_0")
    def test_a_malformed_entry_does_not_hide_the_archives_after_it(self, monkeypatch):
        monkeypatch.setattr(updates.platform, "system", lambda: "Linux")
        monkeypatch.setattr(updates.platform, "machine", lambda: "x86_64")
        monkeypatch.delenv("APPIMAGE", raising=False)
        assets = ["Greffier-linux.tar.gz", *self.PUBLICATION["assets"]]  # type: ignore[misc]
        answer(monkeypatch, {**self.PUBLICATION, "assets": assets})
        assert updates.check().artefact_name == "Greffier-linux.tar.gz"

    @pytest.mark.usefixtures("installed_0_2_0")
    def test_a_release_with_no_archive_says_so(
        self, monkeypatch
    ):
        """Happens when the build failed for one system: it has to be said."""
        monkeypatch.setattr(updates.platform, "system", lambda: "Darwin")
        answer(monkeypatch, {"tag_name": "v0.3.0", "assets": []})
        verdict = updates.check()
        assert verdict.update and not verdict.downloadable
        assert verdict.artefact_name == ""

    def test_an_up_to_date_version_downloads_nothing(self, monkeypatch):
        monkeypatch.setattr(updates, "installed_version", lambda: "0.3.0")
        monkeypatch.setattr(updates.platform, "system", lambda: "Darwin")
        answer(monkeypatch, self.PUBLICATION)
        assert not updates.check().downloadable


class TestDownloadingAndUnpacking:
    def test_the_archive_is_written_and_the_progress_told(self, monkeypatch, tmp_path):
        bytes_read = b"x" * 300000
        answer_bytes(monkeypatch, bytes_read)
        seen: list[tuple[int, int]] = []
        received, where_in = updates.download(
            "https://exemple/a.zip", tmp_path / "a.zip",
            progress=lambda r, t: seen.append((r, t)),
        )
        assert received, where_in
        assert (tmp_path / "a.zip").read_bytes() == bytes_read
        assert seen and seen[-1][0] == len(bytes_read)

    def test_an_empty_archive_is_refused(self, monkeypatch, tmp_path):
        """Better to refuse than to replace the application with nothing."""
        answer_bytes(monkeypatch, b"")
        received, trouble = updates.download(
            "https://exemple/a.zip", tmp_path / "a.zip"
        )
        assert not received and "vide" in trouble

    def test_with_no_network_nothing_is_written(self, monkeypatch, tmp_path):
        fail_to_answer(monkeypatch, urllib.error.URLError("coupé"))
        received, trouble = updates.download(
            "https://exemple/a.zip", tmp_path / "a.zip"
        )
        assert not received and trouble == "pas de réseau"

    def test_an_address_that_is_not_https_is_refused_before_any_call(
            self, monkeypatch, tmp_path):
        """The address comes out of the release's JSON: tampered into a file://
        or an http:// one, it must not make urlopen read what it names."""
        fail_to_answer(monkeypatch, AssertionError("aucun appel ne devait partir"))
        received, trouble = updates.download("file:///etc/passwd", tmp_path / "a.zip")
        assert not received and "https" in trouble
        assert not (tmp_path / "a.zip").exists()

    def test_a_zip_opens(self, tmp_path):
        import zipfile

        archive = tmp_path / "Greffier-macos.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("Greffier.app/Contents/Info.plist", "<plist/>")
        opened, where_in = updates.unpack(archive, tmp_path / "dedans")
        assert opened, where_in
        assert (tmp_path / "dedans" / "Greffier.app" / "Contents").is_dir()

    @pytest.mark.skipif(sys.platform != "darwin", reason="native macOS ZIP metadata")
    def test_a_macos_archive_keeps_its_executable_and_links(self, tmp_path):
        bundle = tmp_path / "Greffier.app"
        original = bundle / "Contents" / "MacOS" / "Greffier"
        original.parent.mkdir(parents=True)
        original.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        original.chmod(0o755)
        original.with_name("greffier-cli").symlink_to(original.name)
        archive = tmp_path / "Greffier-macos-intel.zip"
        subprocess.run(["/usr/bin/ditto", "-c", "-k", "--sequesterRsrc", "--keepParent",
                        bundle, archive], check=True, timeout=30)

        destination = tmp_path / "extrait"
        opened, reason = updates.unpack(archive, destination, native_bundle=True)

        assert opened, reason
        extracted = destination / original.relative_to(tmp_path)
        assert os.access(extracted, os.X_OK)
        assert extracted.with_name("greffier-cli").is_symlink()

    def test_a_tar_gz_opens(self, tmp_path):
        import tarfile

        source = tmp_path / "greffier"
        source.mkdir()
        (source / "LISEZMOI.md").write_text("bonjour", encoding="utf-8")
        archive = tmp_path / "Greffier-linux.tar.gz"
        with tarfile.open(archive, "w:gz") as a:
            a.add(source, arcname="greffier")
        opened, where_in = updates.unpack(archive, tmp_path / "dedans")
        assert opened, where_in
        assert (tmp_path / "dedans" / "greffier" / "LISEZMOI.md").exists()

    def test_an_unknown_format_is_refused(self, tmp_path):
        archive = tmp_path / "Greffier.rar"
        archive.write_bytes(b"nope")
        opened, trouble = updates.unpack(archive, tmp_path / "dedans")
        assert not opened and "format inconnu" in trouble


class TestAZipThatWritesOutsideItsFolder:
    """The release is downloaded without a checksum or a signature.

    A tampered archive could carry a member named "../../Library/LaunchAgents/x.plist"
    and have the updater write it for whoever forged it. The tar branch already
    refuses such members through `filter="data"`; the zip branch now does the same,
    and extracts nothing until every member has passed.
    """

    def a_zip_with(self, tmp_path, *names: str):
        import zipfile

        archive = tmp_path / "Greffier-macos.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("Greffier.app/Contents/Info.plist", "<plist/>")
            for name in names:
                # zipfile stores a name as given and sanitises on extraction only,
                # silently: a forged archive is as easy to write as an honest one.
                z.writestr(name, "piégé")
        return archive

    def test_a_member_climbing_out_is_refused_and_named(self, tmp_path):
        archive = self.a_zip_with(tmp_path, "../evil.txt")
        opened, trouble = updates.unpack(archive, tmp_path / "dedans")
        assert not opened
        assert "hors du dossier" in trouble and "../evil.txt" in trouble

    def test_nothing_is_written_when_one_member_is_refused(self, tmp_path):
        """Neither the trapped member nor the honest ones beside it."""
        archive = self.a_zip_with(tmp_path, "../evil.txt")
        updates.unpack(archive, tmp_path / "dedans")
        assert not (tmp_path / "evil.txt").exists()
        assert not (tmp_path / "dedans" / "evil.txt").exists()
        assert not (tmp_path / "dedans" / "Greffier.app").exists()

    @pytest.mark.parametrize("name", [
        "/etc/evil.txt",
        "C:\\evil.txt",
        "C:evil.txt",
        "\\\\serveur\\partage\\evil.txt",
        "Greffier.app\\..\\..\\evil.txt",
        "Greffier.app/../../evil.txt",
    ])
    def test_an_absolute_lettered_or_climbing_name_is_refused(self, tmp_path, name):
        archive = self.a_zip_with(tmp_path, name)
        opened, trouble = updates.unpack(archive, tmp_path / "dedans")
        assert not opened and name in trouble

    def test_a_member_leading_through_a_link_is_refused(self, tmp_path):
        """The name looks honest; it is the folder that leads outside."""
        elsewhere = tmp_path / "ailleurs"
        elsewhere.mkdir()
        folder = tmp_path / "dedans"
        folder.mkdir()
        (folder / "lien").symlink_to(elsewhere)
        archive = self.a_zip_with(tmp_path, "lien/evil.txt")
        opened, trouble = updates.unpack(archive, folder)
        assert not opened and "lien/evil.txt" in trouble
        assert not (elsewhere / "evil.txt").exists()

    def test_an_honest_bundle_with_folders_and_dot_files_opens(self, tmp_path):
        """The shape of a real release: folder entries, nested files, dot-files."""
        import zipfile

        archive = tmp_path / "Greffier-macos.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.writestr("Greffier.app/", "")
            z.writestr("Greffier.app/Contents/MacOS/Greffier", "binaire")
            z.writestr("Greffier.app/Contents/Resources/.DS_Store", "")
            z.writestr("./Greffier.app/Contents/Info.plist", "<plist/>")
        opened, where_in = updates.unpack(archive, tmp_path / "dedans")
        assert opened, where_in
        assert (tmp_path / "dedans" / "Greffier.app" / "Contents" / "MacOS" / "Greffier").exists()
        assert (tmp_path / "dedans" / "Greffier.app" / "Contents" / "Info.plist").exists()


class TestAnUpdateLosesNothing:
    """The only question whoever presses that button has.

    The meetings, the minutes, the voice bank, the conversations and the settings
    live in the data folder, outside the application. The relay touches **only**
    the bundle, and this test holds it to that: an update that lost a meeting of
    ninety-two minutes would be worse than no update at all.
    """

    def test_the_relay_never_names_the_data_folder(self):
        relay = updates._BINARY_RELAY
        for forbidden_one in ("Application Support", "banque-de-voix", "reunions",
                         "conversations", "comptes-rendus", "config.toml",
                         "enregistrements"):
            assert forbidden_one not in relay, forbidden_one

    def test_the_relay_keeps_the_old_bundle_before_replacing_it(self):
        """And puts it back when the new one does not start: seen today, an
        update left the machine with no application at all."""
        relay = updates._BINARY_RELAY
        assert ".precedent" in relay
        assert relay.count('mv "$DE_COTE" "$APP"') >= 2, "restauré dans les deux échecs"

    def test_the_relay_waits_for_the_application_to_close(self):
        relay = updates._BINARY_RELAY
        assert 'kill -0 "$PID"' in relay
        assert "n'a pas quitte" in relay or "n'a pas quitté" in relay

    def test_nothing_is_installed_when_there_is_nothing_to_take(self):
        verdict = updates.Verdict(installed="0.2.0", available="0.3.0")
        pose, trouble = updates.install_from_release(verdict)
        assert not pose and "aucun binaire" in trouble

    def test_release_asset_without_a_digest_is_not_downloaded(self, monkeypatch):
        fail_to_answer(monkeypatch, AssertionError("missing digest must prevent a download"))
        verdict = updates.Verdict(installed="0.2.0", available="0.3.0",
                                  artefact="https://exemple/Greffier-windows.zip",
                                  artefact_name="Greffier-windows.zip")
        started, reason = updates.install_from_release(verdict)
        assert not started and "SHA-256" in reason

    @pytest.mark.parametrize("corrupted", [False, True])
    @pytest.mark.usefixtures("installed_0_2_0")
    def test_release_download_checks_the_advertised_digest(self, monkeypatch, tmp_path, corrupted):
        import zipfile

        bundle = BytesIO()
        with zipfile.ZipFile(bundle, "w") as archive:
            archive.writestr("Greffier/LISEZ-MOI.txt", "version publiée")
        payload = bundle.getvalue()
        sha256 = hashlib.sha256(payload).hexdigest()
        asset = "Greffier-windows.zip"
        monkeypatch.setattr(updates.platform, "system", lambda: "Windows")
        answer(monkeypatch, {"tag_name": "v0.3.0", "assets": [{
            "name": asset, "browser_download_url": f"https://exemple/{asset}",
            "digest": f"sha256:{sha256}",
        }]})
        verdict = updates.check()
        assert verdict.artefact_sha256 == sha256
        answer_bytes(monkeypatch, payload + b"inattendu" if corrupted else payload)
        workshop = tmp_path / "atelier"
        workshop.mkdir()
        monkeypatch.setattr(updates.tempfile, "mkdtemp", lambda **_options: workshop)

        ready, where_or_why = updates.install_from_release(verdict)

        if corrupted:
            assert not ready and "SHA-256" in where_or_why
            assert not workshop.exists()
        else:
            assert ready
            extracted = workshop / "contenu" / "Greffier" / "LISEZ-MOI.txt"
            assert extracted.read_text(encoding="utf-8") == "version publiée"
            assert not (workshop / asset).exists()

    @pytest.mark.parametrize("corrupted", [False, True])
    def test_appimage_is_verified_and_returned_as_an_executable_file(
        self, monkeypatch, tmp_path, corrupted,
    ):
        active = tmp_path / "installed.AppImage"
        active.write_bytes(b"version en cours")
        monkeypatch.setenv("APPIMAGE", str(active))
        monkeypatch.setattr(updates.platform, "system", lambda: "Linux")
        payload = b"nouvelle version"
        asset = updates.APPIMAGE_ASSET
        verdict = updates.Verdict(
            installed="0.3.0", available="0.4.0", artefact=f"https://exemple/{asset}",
            artefact_name=asset, artefact_sha256=hashlib.sha256(payload).hexdigest(),
        )
        answer_bytes(monkeypatch, payload + b"alteration" if corrupted else payload)
        workshop = tmp_path / "atelier"
        workshop.mkdir()
        monkeypatch.setattr(updates.tempfile, "mkdtemp", lambda **_options: workshop)

        ready, where_or_why = updates.install_from_release(verdict)

        assert active.read_bytes() == b"version en cours"
        if corrupted:
            assert not ready and "SHA-256" in where_or_why
            assert not workshop.exists()
        else:
            staged = workshop / asset
            assert ready and where_or_why == str(staged)
            assert staged.read_bytes() == payload
            if os.name == "posix":
                assert staged.stat().st_mode & stat.S_IXUSR
            assert not (workshop / "contenu").exists()


class TestTheBundleOfThisProcess:
    def test_the_bundle_follows_from_the_path(self, tmp_path):
        executable = tmp_path / "Greffier.app" / "Contents" / "MacOS" / "Greffier"
        executable.parent.mkdir(parents=True)
        executable.write_text("", encoding="utf-8")
        found = updates.bundle_of_this_process(str(executable))
        assert found is not None and found.name == "Greffier.app"

    def test_outside_a_bundle_there_is_nothing_to_replace(self):
        assert updates.bundle_of_this_process("/usr/local/bin/greffier") is None
