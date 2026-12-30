"""Verify release selection, integrity, and side-by-side updates in disposable installs."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path, PureWindowsPath
import stat
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from urllib.request import Request
from zipfile import ZipFile, ZipInfo

from cm1b_install.desktop import updates
from tests.filesystem import TemporaryDirectory
from tools.release_manifest import expected_manifest, source_zip


VERSION = "9.10.0"


def release_info(name: str = updates.SOURCE, data=b"fixture", version=VERSION):
    asset = updates.Asset(name, len(data), sha256(data).hexdigest())
    return {"tag_name": f"v{version}", "draft": False, "prerelease": False, "assets": [{
        "name": name, "state": "uploaded", "size": asset.size, "digest": f"sha256:{asset.digest}",
        "browser_download_url": asset.url(version),
    }]}


def source(root: Path, version: str) -> None:
    distribution = root / "distribution"
    distribution.mkdir(parents=True)
    (root / "pyproject.toml").write_text(f'[project]\nname = "cross-memory-one-brain"\nversion = "{version}"\n',
                                         encoding="utf-8")
    (root / "uv.lock").write_text(f'[[package]]\nname = "cross-memory-one-brain"\nversion = "{version}"\n'
                                  'source = { virtual = "." }\n', encoding="utf-8")
    (distribution / "release-files.txt").write_text("distribution/release-files.txt\npyproject.toml\nuv.lock\n",
                                                   encoding="utf-8")
    (distribution / "manifest.json").write_text(json.dumps(expected_manifest(root)), encoding="utf-8")


class ReleaseUpdates(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.running = self.root / "old"
        source(self.running, "1.8.0")

    def test_linux_tk_keeps_xft_and_rejects_unverified_build_inputs(self):
        from tools.build_unix import _linux_tk
        library = self.root / "runtime/lib/libtcl9tk9.0.so"
        library.parent.mkdir(parents=True)
        library.write_bytes(b"libXft.so.2")
        with patch("tools.build_unix.urlopen") as download, patch("tools.build_unix.subprocess.run") as run:
            _linux_tk(self.root / "runtime", self.root)
            download.assert_not_called()
            library.write_bytes(b"original")
            with patch("tools.build_unix.subprocess.check_output", return_value="9.1.0"):
                with self.assertRaisesRegex(ValueError, "pinned Tk"):
                    _linux_tk(self.root / "runtime", self.root)
            download.assert_not_called()
            download.return_value = BytesIO(b"invalid archive")
            with patch("tools.build_unix.subprocess.check_output", return_value="9.0.4"):
                with self.assertRaisesRegex(ValueError, "source digest"):
                    _linux_tk(self.root / "runtime", self.root)
            run.assert_not_called()
        self.assertEqual(library.read_bytes(), b"original")

    def test_linux_build_filters_only_bundled_terminal_aliases(self):
        from tools.build_unix import copy_runtime
        import tarfile
        base = self.root / "python"
        for path in ("share/terminfo/2/2621a", "share/other", "lib/terminfo/data"):
            (base / path).parent.mkdir(parents=True, exist_ok=True)
            (base / path).touch()
        clean = self.root / "runtime"
        copy_runtime(base, clean, linux=True)
        self.assertFalse((clean / "share/terminfo").exists())
        self.assertTrue((clean / "lib/terminfo/data").is_file())
        self.assertTrue((clean / "share/other").is_file())
        # Build the collision in tar even on a case-insensitive host.
        prefix = f"CM1B-{VERSION}-Linux-x64/runtime/share/terminfo/2/"
        archive = self.root / updates.LINUX
        with tarfile.open(archive, "w:gz") as bundle:
            for name in ("2621A", "2621a"):
                bundle.addfile(tarfile.TarInfo(prefix + name))
        release = updates.Release(VERSION, updates.Asset(updates.LINUX, archive.stat().st_size, "0"*64))
        with self.assertRaisesRegex(updates.UpdateError, "conflicting"):
            updates.unpack(archive, self.root / "unpacked", release)

    def test_handoff_matches_legacy_updater_only_in_the_same_profile(self):
        folder = self.root / "updates/releases/v1.32.1-test"
        env = updates.runtime_environment(folder)
        for source in (folder, folder / "app", folder / "Contents/Resources/app"):
            self.assertTrue(updates.launched_by_updater(self.root, env, source))
            self.assertFalse(updates.launched_by_updater(self.root, {}, source))
            self.assertFalse(updates.launched_by_updater(self.root / "another", env, source))
        self.assertFalse(updates.launched_by_updater(self.root, env, self.running))

    def test_selects_stable_verified_assets_by_platform(self):
        contents = release_info()
        contents["assets"] += release_info(updates.WINDOWS)["assets"]
        for platform_name, machine, filename in (
                ("win32", "AMD64", updates.WINDOWS), ("win32", "ARM64", updates.SOURCE),
                ("linux", "x86_64", updates.SOURCE), ("darwin", "arm64", updates.SOURCE),
                ("darwin", "x86_64", updates.SOURCE)):
            with self.subTest(platform=platform_name, machine=machine):
                result = updates.select_release(contents, "9.9.0", platform_name, machine)
                self.assertEqual(result.asset.name, filename)
        for current in ("1.7.0", "1.8.0"):
            offered = updates.select_release(release_info(version="1.20.0"), current, "linux", "x86_64")
            self.assertEqual(offered.version, "1.20.0")
        self.assertIsNone(updates.select_release(release_info(version="1.20.0"), "1.20.0", "linux", "x86_64"))
        for changed in ({"tag_name": "v9.10.0-rc1"}, {"tag_name": "v9.09.0"},
                        {"prerelease": True}, {"draft": True}, {"tag_name": "v9.9.0"}):
            self.assertIsNone(updates.select_release({**contents, **changed}, "9.9.0", "linux", "x64"))
        for changed in ({"digest": None}, {"size": 0}, {"size": updates.MAX_DOWNLOAD + 1},
                        {"browser_download_url": "https://github.com/unrelated/repo/assets/package.zip"}):
            invalid = {**contents, "assets": [{**contents["assets"][0], **changed}]}
            self.assertIsNone(updates.select_release(invalid, "9.9.0", "linux", "x64").asset)

    def test_automatic_check_is_opt_in_and_rate_limit_survives_restart(self):
        updater = updates.Updater(self.root / "state", "linux", running=self.running)
        with patch.object(updates, "latest", return_value=release_info()) as fetch:
            self.assertEqual(updater.check(), (None, 0))
            fetch.assert_not_called()
            updater.configure(True)
            offered, checked = updater.check()
            self.assertEqual(offered.version, VERSION)
            again = updates.Updater(self.root / "state", "linux", running=self.running)
            self.assertEqual(again.check(), (offered, checked))
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(again.check(manual=True)[0], offered)
            self.assertEqual(fetch.call_count, 2)
            again.configure(False)
            again.check()
            self.assertEqual(fetch.call_count, 2)

    def test_unreachable_github_does_not_report_a_successful_check(self):
        updater = updates.Updater(self.root / "state", "linux", running=self.running)
        updater.configure(True)
        with patch.object(updates, "latest", side_effect=OSError("private detail")) as fetch:
            with self.assertRaisesRegex(updates.UpdateError, "Could not reach GitHub"):
                updater.check()
            self.assertEqual(updater.check(), (None, 0))
            fetch.assert_called_once()

    def test_source_setup_requires_the_locked_runtime_on_macos_and_linux(self):
        release = updates.select_release(release_info(), "1.8.0", "linux", "x86_64")
        target = self.root / "prepared-source"
        python = target / ".venv/bin/python"
        python.parent.mkdir(parents=True)
        python.touch()
        base = self.root / "base-python"
        base.touch()
        openssl = self.root / "openssl"
        (openssl / "include/openssl").mkdir(parents=True)
        (openssl / "include/openssl/ssl.h").touch()
        for system, machine in (("linux", "x86_64"), ("darwin", "arm64"), ("darwin", "x86_64")):
            with self.subTest(system=system, machine=machine), patch.object(updates.shutil, "which", side_effect=str), \
                    patch.object(updates, "runtime_environment", return_value={}), \
                    patch.object(updates.sys, "_base_executable", str(base)), \
                    patch.object(updates.subprocess, "run", return_value=SimpleNamespace(returncode=0, stdout=str(openssl))), \
                    patch.object(updates, "run_setup") as run:
                updates.prepare_runtime(target, release, system, machine)
                sync, tk = [call.args for call in run.call_args_list]
                command, folder, env, _ = sync
                self.assertEqual(folder, target)
                self.assertEqual(command[:4], ["uv", "--no-config", "sync", "--locked"])
                self.assertIn(str(base.resolve()), command)
                intel = system == "darwin" and machine == "x86_64"
                self.assertEqual("--no-binary-package" in command, intel)
                self.assertEqual(env.get("OPENSSL_DIR"), str(openssl) if intel else None)
                self.assertEqual(tk[0][0], str(python))
                self.assertIn("tkinter.Tk()", tk[0][-1])

    def test_redirects_and_download_hash(self):
        release = updates.select_release(release_info(), "1.8.0", "linux", "x86_64")
        asset_url = release.asset.url(VERSION)
        redirect = updates.AssetRedirect()
        success = "https://release-assets.githubusercontent.com/fixture"
        self.assertEqual(redirect.redirect_request(Request(asset_url), None, 302, "", {}, success).full_url, success)
        cdn = "release-assets.githubusercontent.com"
        for url in ("https://malicious.invalid/pkg", "http://release-assets.githubusercontent.com/pkg",
                    "https://release-assets.githubusercontent.com.malicious.invalid/pkg",
                    f"https://reader@{cdn}/pkg"):
            with self.subTest(url=url), self.assertRaisesRegex(updates.UpdateError, "outside GitHub"):
                redirect.redirect_request(Request(asset_url), None, 302, "", {}, url)

        class Response(BytesIO):
            def geturl(self):
                return success

        with patch.object(updates, "build_opener") as opener:
            opener.return_value.open.return_value = Response(b"fixture")
            updates.download(release, self.root / "good.zip")
            opener.return_value.open.return_value = Response(b"spoofed")
            with self.assertRaisesRegex(updates.UpdateError, "SHA-256"):
                updates.download(release, self.root / "bad.zip")
            opener.return_value.open.return_value = Response(b"fixture-footer")
            with self.assertRaisesRegex(updates.UpdateError, "published size"):
                updates.download(release, self.root / "oversized.zip")

    def test_rejects_unsafe_conflicting_and_linked_zip_entries(self):
        release = updates.select_release(release_info(), "1.8.0", "linux", "x86_64")
        prefix = f"CM1B-{VERSION}-Source"
        linked = ZipInfo(f"{prefix}/link")
        linked.create_system = 3
        linked.external_attr = (stat.S_IFLNK | 0o777) << 16
        cases = (
            (f"{prefix}/../outside",),
            (f"{prefix}/{PureWindowsPath('C:', '/', 'windows').as_posix()}",),
            (f"{prefix}/\\\\host\\share",),
            (f"{prefix}/aux.txt",),
            (f"{prefix}/notes.",),
            (f"{prefix}/a/x", f"{prefix}/A/y"),
            (f"{prefix}/file", f"{prefix}/file/nested"),
            (linked,),
        )
        for number, contents in enumerate(cases):
            with self.subTest(number=number):
                archive = self.root / f"unsafe-{number}.zip"
                with ZipFile(archive, "w") as file:
                    for name in contents:
                        file.writestr(name, b"x")
                output = self.root / f"unpack-{number}"
                with self.assertRaises(updates.UpdateError):
                    updates.unpack(archive, output, release)
                self.assertFalse(output.exists())
        archive = self.root / "over-limit.zip"
        with ZipFile(archive, "w") as file:
            file.writestr(f"{prefix}/oversized", b"x" * 32)
        with patch.object(updates, "MAX_UNPACKED", 16), self.assertRaises(updates.UpdateError):
            updates.unpack(archive, self.root / "too-big", release)

    def test_prepared_source_is_reusable_and_tampering_or_failed_setup_never_changes_old_install(self):
        uploader = self.root / "published"
        source(uploader, VERSION)
        archive = self.root / updates.SOURCE
        source_zip(uploader, archive)
        contents = archive.read_bytes()
        info = release_info(data=contents)
        updater = updates.Updater(self.root / "state", "linux", running=self.running)
        offered = updater.release(info)
        before = (self.running / "pyproject.toml").read_bytes()

        def make_env(folder, release, platform_name, _machine):
            python, _ = updates.launch_paths(folder, release, platform_name)
            python.parent.mkdir(parents=True)
            python.write_bytes(b"fixture executable")
            (folder / ".venv/pyvenv.cfg").write_bytes(b"fixture config")
            dependency = folder / ".venv/lib/python3.10/site-packages/fixture.py"
            dependency.parent.mkdir(parents=True)
            dependency.write_bytes(b"fixture dependency")

        with patch.object(updates, "latest", return_value=info), patch.object(updates, "download") as download, \
                patch.object(updates, "prepare_runtime") as bootstrap:
            download.side_effect = lambda _release, path: path.write_bytes(contents)
            bootstrap.side_effect = updates.UpdateError("Synthetic failed setup.")
            with self.assertRaisesRegex(updates.UpdateError, "Synthetic failed setup"):
                updater.prepare(offered)
            releases = updater.state / "releases"
            self.assertEqual(list(releases.glob("v*")), [])
            self.assertEqual((self.running / "pyproject.toml").read_bytes(), before)

            bootstrap.side_effect = make_env
            ready = updater.prepare(offered)
            self.assertEqual(updater.prepare(offered), ready)
            self.assertEqual(download.call_count, 2)
            self.assertFalse(list(releases.glob(".cm1b-*")))
            self.assertEqual(updates.verify_tree(ready.folder, offered), ready.source_hash)
            with patch.object(updates.subprocess, "Popen") as launch:
                updater.open(ready)
                launch.assert_called_once()
                launch.reset_mock()
                dependency = ready.folder / ".venv/lib/python3.10/site-packages/fixture.py"
                dependency.write_bytes(b"changed")
                with self.assertRaises(updates.UpdateError):
                    updater.open(ready)
                launch.assert_not_called()
                dependency.write_bytes(b"fixture dependency")
                for unexpected in (dependency.parent / "__pycache__/fixture.pyc",
                                   ready.folder / ".venv/lib/sitecustomize.py"):
                    unexpected.parent.mkdir(exist_ok=True)
                    unexpected.write_bytes(b"modified runtime fixture")
                    with self.assertRaises(updates.UpdateError):
                        updater.open(ready)
                    launch.assert_not_called()
                    unexpected.unlink()
                updater.open(ready)
                launch.assert_called_once()
                launch.reset_mock()
                (ready.folder / "pyproject.toml").write_bytes(b"tampered")
                with self.assertRaises(updates.UpdateError):
                    updater.open(ready)
                launch.assert_not_called()
            retry = updater.prepare(offered)
            self.assertNotEqual(ready.folder, retry.folder)
            self.assertEqual((self.running / "pyproject.toml").read_bytes(), before)

    def test_selects_and_safely_unpacks_linux_tar_and_macos_app_bundles(self):
        import tarfile

        # When standalone Linux & macOS bundles exist in a release, prefer them over Source.zip.
        full = release_info(updates.SOURCE)
        for asset_name in (updates.WINDOWS, updates.LINUX, updates.MACOS_ARM64, updates.MACOS_X64):
            full["assets"] += release_info(asset_name)["assets"]
        for plat, arch, expected in (
            ("win32", "AMD64", updates.WINDOWS),
            ("linux", "x86_64", updates.LINUX),
            ("darwin", "arm64", updates.MACOS_ARM64),
            ("darwin", "x86_64", updates.MACOS_X64),
        ):
            with self.subTest(plat=plat, arch=arch):
                rel = updates.select_release(full, "1.8.0", plat, arch)
                self.assertEqual(rel.asset.name, expected)

        # Build a valid Linux .tar.gz bundle and unpack + verify its manifest tree.
        src_dir = self.root / "linux-src"
        source(src_dir, VERSION)
        tar_path = self.root / updates.LINUX
        prefix = f"CM1B-{VERSION}-Linux-x64"
        with tarfile.open(tar_path, "w:gz") as tf:
            for item in sorted(src_dir.rglob("*")):
                if item.is_file():
                    tf.add(item, arcname=f"{prefix}/app/{item.relative_to(src_dir).as_posix()}")
            launcher_info = tarfile.TarInfo(f"{prefix}/CM1B")
            launcher_bytes = b"#!/bin/sh\n"
            launcher_info.size = len(launcher_bytes)
            launcher_info.mode = 0o755
            tf.addfile(launcher_info, BytesIO(launcher_bytes))
        linux_rel = updates.select_release(release_info(updates.LINUX, tar_path.read_bytes()), "1.8.0", "linux", "x86_64")
        unpacked = self.root / "linux-unpacked"
        updates.unpack(tar_path, unpacked, linux_rel)
        self.assertTrue((unpacked / "CM1B").is_file())
        self.assertTrue(updates.verify_tree(unpacked, linux_rel))

        # Reject path traversal inside a malicious Linux .tar.gz.
        evil_tar = self.root / "evil.tar.gz"
        with tarfile.open(evil_tar, "w:gz") as tf:
            bad = tarfile.TarInfo(f"{prefix}/../escape.txt")
            bad.size = 1
            tf.addfile(bad, BytesIO(b"x"))
        with self.assertRaises(updates.UpdateError):
            updates.unpack(evil_tar, self.root / "evil-out", linux_rel)

        # Build a valid macOS CM1B.app .zip bundle and unpack + verify its manifest tree.
        mac_zip = self.root / updates.MACOS_ARM64
        with ZipFile(mac_zip, "w") as zf:
            for item in sorted(src_dir.rglob("*")):
                if item.is_file():
                    zf.writestr(f"CM1B.app/Contents/Resources/app/{item.relative_to(src_dir).as_posix()}", item.read_bytes())
            zf.writestr("CM1B.app/Contents/MacOS/CM1B", b"mac-launcher")
        mac_rel = updates.select_release(release_info(updates.MACOS_ARM64, mac_zip.read_bytes()), "1.8.0", "darwin", "arm64")
        mac_out = self.root / "mac-unpacked"
        updates.unpack(mac_zip, mac_out, mac_rel)
        self.assertTrue((mac_out / "Contents/MacOS/CM1B").is_file())
        self.assertTrue(updates.verify_tree(mac_out, mac_rel))

    def test_windows_versioned_build_still_recognizes_setup_without_a_root_launcher(self):
        root = self.root / "CM1B"
        folder = root / "versions" / "1.32.2-0123456789abcdef"
        (folder / "app").mkdir(parents=True)
        (folder / "CM1B.exe").touch()
        self.assertFalse(updates.is_windows_setup_install(folder / "app"))
        (root / "unins000.exe").touch()
        self.assertTrue(updates.is_windows_setup_install(folder / "app"))
        self.assertEqual(updates.install_kind(folder / "app", "win32"), "inno")

    def test_windows_setup_install_prefers_verified_installer_and_blocks_tampering(self):
        # Portable install (no unins000.exe) picks portable ZIP even if Setup EXE exists.
        portable_root = self.root / "portable"
        portable_app = portable_root / "app"
        source(portable_app, "1.8.0")
        (portable_root / "CM1B.exe").write_bytes(b"MZportable")
        self.assertFalse(updates.is_windows_setup_install(portable_app))

        # Setup install (has CM1B.exe + unins000.exe) prefers CM1B-Setup-x64.exe when published.
        setup_root = self.root / "setup_install"
        setup_app = setup_root / "app"
        source(setup_app, "1.8.0")
        (setup_root / "CM1B.exe").write_bytes(b"MZsetup")
        (setup_root / "unins000.exe").write_bytes(b"MZunins")
        self.assertTrue(updates.is_windows_setup_install(setup_app))

        setup_bytes = b"MZfake-inno-setup-payload-123456"
        full = release_info(updates.WINDOWS, b"zip-placeholder")
        full["assets"] += release_info(updates.WINDOWS_SETUP, setup_bytes)["assets"]

        portable_upd = updates.Updater(self.root / "st-port", "win32", machine="AMD64", running=portable_app)
        self.assertEqual(portable_upd.release(full).asset.name, updates.WINDOWS)

        setup_upd = updates.Updater(self.root / "st-setup", "win32", machine="AMD64", running=setup_app)
        offered = setup_upd.release(full)
        self.assertEqual(offered.asset.name, updates.WINDOWS_SETUP)

        # Fallback cleanly to portable ZIP when release doesn't publish Setup EXE.
        zip_only = release_info(updates.WINDOWS, b"zip-only")
        self.assertEqual(setup_upd.release(zip_only).asset.name, updates.WINDOWS)

        with patch.object(updates, "latest", return_value=full), patch.object(updates, "download") as dl:
            dl.side_effect = lambda _rel, path: path.write_bytes(setup_bytes)
            ready = setup_upd.prepare(offered)
            self.assertEqual(ready.launch.name, updates.WINDOWS_SETUP)
            with patch.object(updates.subprocess, "Popen") as popen:
                setup_upd.open(ready)
                popen.assert_called_once()
                # Tampering blocks launch!
                ready.launch.write_bytes(b"MZtampered")
                with self.assertRaises(updates.UpdateError):
                    setup_upd.open(ready)
