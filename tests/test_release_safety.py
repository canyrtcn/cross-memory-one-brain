"""Release regressions with synthetic vaults, profiles and Drive responses."""
from contextlib import redirect_stderr, redirect_stdout
import errno
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import struct
import subprocess
import sys
import time
import unittest
from unittest.mock import Mock, patch
import zipfile
import zlib

import yaml

import setup
from payload.scripts import vault_backup as backup
from payload.scripts import vault_drive_backup as drive
from tests.filesystem import TemporaryDirectory
from tools.privacy_check import PNG_SIGNATURE, REVIEWED_FONTS, RULES, scan
from tools.release_manifest import check_manifest, expected_manifest, export


class ReleaseMetadataLayout(unittest.TestCase):
    def test_privacy_scan_distinguishes_local_config_from_network_hostname(self):
        machine_name = re.compile(RULES["machine_name"])
        self.assertIsNone(machine_name.search("settings.local.json"))
        hostname = ".".join(("fixture-host", "internal"))
        self.assertIsNotNone(machine_name.search(f"SSH host {hostname}."))

    def test_only_the_reviewed_desktop_fonts_can_ship(self):
        self.assertTrue(REVIEWED_FONTS)
        self.assertEqual(set(REVIEWED_FONTS), {
            name for name in check_manifest(setup.PKG)["files"] if name.endswith(".ttf")
        })
        for name in REVIEWED_FONTS:
            data = (setup.PKG / name).read_bytes()
            self._check_binary_exports((
                (name, data, {}),
                (name, data + b"extra", {"unreviewed_font": 1}),
                ("other.ttf", data, {"unreviewed_font": 1}),
            ))

    def test_only_the_reviewed_desktop_gif_can_ship(self):
        path = "docs/assets/desktop/from-draft-to-note.gif"
        original = (setup.PKG / path).read_bytes()
        self._check_binary_exports((
            (path, original, {}),
            (path, original + b"extra", {"unreviewed_gif": 1}),
            (path, original[:-1] + b"\x21\xfe\x03abc\x00\x3b", {"unreviewed_gif": 1}),
            ("other.gif", original, {"unreviewed_gif": 1}),
        ))

    def _check_binary_exports(self, cases):
        for name, data, expected in cases:
            with self.subTest(name=name, size=len(data)), TemporaryDirectory(prefix="cm1b-media-") as tmp:
                root = Path(tmp).resolve()
                (root / "distribution").mkdir()
                for file in ("pyproject.toml", "uv.lock"):
                    shutil.copyfile(setup.PKG / file, root / file)
                (root / name).parent.mkdir(parents=True, exist_ok=True)
                (root / name).write_bytes(data)
                names = sorted(["distribution/release-files.txt", name, "pyproject.toml", "uv.lock"])
                (root / "distribution/release-files.txt").write_text("\n".join(names) + "\n", encoding="utf-8")
                manifest = json.dumps(expected_manifest(root))
                (root / "distribution/manifest.json").write_text(manifest, encoding="utf-8")
                self.assertEqual(scan(root, {})["forbidden"], expected)

    def test_release_png_requires_clean_image_chunks_without_metadata(self):
        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

        header = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 6, 0, 0, 0))
        compressed = zlib.compress(b"\0\xff\xff\xff\xff")
        pixels = chunk(b"IDAT", compressed)
        end = chunk(b"IEND", b"")
        clean = PNG_SIGNATURE + header + pixels + end
        indexed = chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 3, 0, 0, 0))
        palette = chunk(b"PLTE", b"\xff\xff\xff")
        indexed_pixels = chunk(b"IDAT", zlib.compress(b"\0\0"))
        with TemporaryDirectory(prefix="cm1b-release-png-") as temp:
            root = Path(temp).resolve()
            (root / "distribution").mkdir()
            for name in ("pyproject.toml", "uv.lock"):
                shutil.copyfile(setup.PKG / name, root / name)
            files = "distribution/release-files.txt\nimage.png\npyproject.toml\nuv.lock\n"
            (root / "distribution/release-files.txt").write_text(files, encoding="utf-8")
            for label, raw in (
                ("clean", clean),
                ("clean indexed", PNG_SIGNATURE + indexed + palette + indexed_pixels + end),
                ("text metadata", PNG_SIGNATURE + header + chunk(b"tEXt", b"Comment\0fixture") + pixels + end),
                ("EXIF metadata", PNG_SIGNATURE + header + chunk(b"eXIf", b"fixture") + pixels + end),
                ("trailing payload", clean + b"fixture"),
                ("bad image stream", PNG_SIGNATURE + header + chunk(b"IDAT", b"fixture") + end),
                ("extra bytes in stream", PNG_SIGNATURE + header + chunk(b"IDAT", compressed + b"fixture") + end),
                ("wrong decoded size", PNG_SIGNATURE + header + chunk(b"IDAT", zlib.compress(b"\0")) + end),
                ("duplicate palette", PNG_SIGNATURE + indexed + palette + palette + indexed_pixels + end),
                ("corrupt chunk", clean[:-1] + bytes([clean[-1] ^ 1])),
                ("renamed binary", b"\x00\x94fixture"),
            ):
                with self.subTest(png=label):
                    (root / "image.png").write_bytes(raw)
                    manifest = json.dumps(expected_manifest(root))
                    (root / "distribution/manifest.json").write_text(manifest, encoding="utf-8")
                    result = scan(root, {})
                    self.assertEqual(result["forbidden"], {} if label.startswith("clean") else {"png_metadata_or_invalid": 1})
                    self.assertEqual(result["missing"], 0)

    def test_verifies_and_exports_legacy_and_current_packages(self):
        with TemporaryDirectory(prefix="cm1b-release-layout-") as temp:
            workspace = Path(temp).resolve()
            for label, metadata_dir in (("legacy", Path(".")), ("current", Path("distribution"))):
                with self.subTest(layout=label):
                    package = workspace / label
                    (package / metadata_dir).mkdir(parents=True)
                    for name in ("pyproject.toml", "uv.lock"):
                        shutil.copyfile(setup.PKG / name, package / name)
                    file_list = metadata_dir / "release-files.txt"
                    names = sorted((file_list.as_posix(), "pyproject.toml", "uv.lock"))
                    (package / file_list).write_text("\n".join(names) + "\n", encoding="utf-8")
                    manifest = expected_manifest(package)
                    manifest_name = metadata_dir / "manifest.json"
                    (package / manifest_name).write_text(json.dumps(manifest), encoding="utf-8")
                    if label == "current":
                        (package / "manifest.json").write_text("old root manifest", encoding="utf-8")
                        (package / "release-files.txt").write_text("old root file list", encoding="utf-8")

                    self.assertEqual(check_manifest(package), manifest)
                    output = workspace / f"{label}-export"
                    export(package, output)
                    self.assertEqual(check_manifest(output), manifest)
                    actual = {path.relative_to(output).as_posix() for path in output.rglob("*") if path.is_file()}
                    self.assertEqual(actual, {*names, manifest_name.as_posix()})


class VaultScope(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="release-backups-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.a, self.b = self.root / "vault-a", self.root / "vault-b"
        for folder, note in ((self.a, "Large note " * 50), (self.b, "Small note")):
            folder.mkdir()
            (folder / "note.md").write_text(note, encoding="utf-8")
        env = patch.dict(os.environ, {"LOCALAPPDATA": str(self.root / "local"),
                                      "HOME": str(self.root), "USERPROFILE": str(self.root),
                                      "OBSIDIAN_SESSION_STATE": "", "OBSIDIAN_BACKUP_DIR": ""})
        env.start()
        self.addCleanup(env.stop)
        output = redirect_stdout(io.StringIO())
        output.__enter__()
        self.addCleanup(output.__exit__, None, None, None)

    def test_siblings_isolate_comparison_verification_and_rotation(self):
        for custom in ("", str(self.root / "shared-custom-base")):
            with self.subTest(backup_base=bool(custom)), patch.dict(os.environ, {"OBSIDIAN_BACKUP_DIR": custom}):
                backup.configure(self.a)
                a_destination = backup.DEST
                archive_a, exit_a = backup.backup()
                self.assertEqual(exit_a, 0)
                backup.configure(self.b)
                self.assertNotEqual(backup.DEST, a_destination)
                self.assertEqual(backup.DEST.parent, a_destination.parent)
                self.assertFalse(backup.verify())
                archive_b, exit_b = backup.backup()
                self.assertEqual(exit_b, 0)
                self.assertTrue(backup.verify())
                self.assertFalse(backup.verify(archive_a))
                foreign = backup.DEST / "vault-foreign.zip"
                shutil.copyfile(archive_a, foreign)
                prev_b = backup._last_good()
                self.assertEqual(archive_b, prev_b)
                self.assertEqual(backup.backup()[1], 0)
                self.assertTrue(foreign.is_file())
                self.assertTrue(archive_a.is_file())
                with zipfile.ZipFile(backup._last_good()) as archive:
                    manifest = json.loads(archive.read(backup.MANIFEST_NAME))
                    self.assertEqual(manifest["vault_id"], backup.vault_id(self.b))
                    self.assertNotIn("vault", manifest)

    def test_legacy_explicit_verify_requires_matching_vault(self):
        archive = self.root / "vault-legacy.zip"
        value = b"legacy note"
        with zipfile.ZipFile(archive, "w") as compressed:
            compressed.writestr("note.md", value)
            compressed.writestr("manifest.json", json.dumps({
                "vault": str(self.a), "files": {"note.md": hashlib.sha256(value).hexdigest()},
            }))
        backup.configure(self.a)
        self.assertTrue(backup.verify(archive, allow_legacy=True))
        self.assertFalse(backup.verify(archive))
        backup.configure(self.b)
        self.assertFalse(backup.verify(archive, allow_legacy=True))

    def test_backup_excludes_git_worktree_metadata_and_obsidian_cache(self):
        (self.a / ".git").write_text("gitdir: linked-worktree-metadata\n", encoding="utf-8")
        cache = self.a / ".obsidian" / "cache"
        cache.mkdir(parents=True)
        (cache / "temporary.json").write_text("{}", encoding="utf-8")
        backup.configure(self.a)
        path, result = backup.backup()
        self.assertEqual(result, 0)
        with zipfile.ZipFile(path) as archive:
            self.assertEqual(set(archive.namelist()), {"note.md", backup.MANIFEST_NAME})

    def test_standalone_backup_does_not_import_unrelated_profile_state(self):
        profile = self.root / "unrelated-home"
        (profile / "cache").mkdir(parents=True)
        (profile / "cache/obsidian_processed_sessions.json").write_text("{}", encoding="utf-8")
        with patch.dict(os.environ, {"HERMES_HOME": str(profile)}):
            backup.configure(self.a)
            path, result = backup.backup()
        self.assertEqual(result, 0)
        with zipfile.ZipFile(path) as archive:
            self.assertFalse(any(name.startswith("_system/") for name in archive.namelist()))

    @unittest.skipUnless(os.name == "posix", "POSIX access modes")
    def test_backup_is_private_before_writing_and_after_rename(self):
        backup.configure(self.a)
        backup.DEST.mkdir(parents=True, mode=0o755)
        backup.DEST.chmod(0o755)
        write_archive = backup._write_archive

        def check_permissions(archive, *args, **kwargs):
            self.assertEqual(stat.S_IMODE(backup.DEST.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.fstat(archive.fp.fileno()).st_mode), 0o600)
            return write_archive(archive, *args, **kwargs)

        umask = os.umask(0)
        try:
            with patch.object(backup, "_write_archive", side_effect=check_permissions):
                complete, code = backup.backup()
                self.assertEqual(code, 0)
                (self.a / "note.md").write_text("shorter", encoding="utf-8")
                suspect, code = backup.backup()
                self.assertEqual(code, 3)
                with patch.object(backup, "verify", side_effect=OSError("fixture verification failure")):
                    with self.assertRaisesRegex(OSError, "fixture verification failure"):
                        backup.backup(force=True)
        finally:
            os.umask(umask)
        self.assertEqual(stat.S_IMODE(complete.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(suspect.stat().st_mode), 0o600)
        self.assertFalse(list(backup.DEST.glob("*.building")))

    @unittest.skipUnless(sys.platform == "darwin", "macOS extended ACLs")
    def test_backup_removes_destination_acl(self):
        backup.configure(self.a)
        backup.DEST.mkdir(parents=True, mode=0o700)
        subprocess.run(["/bin/chmod", "+a", "everyone allow list,search,file_inherit,directory_inherit",
                        str(backup.DEST)], check=True, capture_output=True)
        self.assertEqual(backup.backup()[1], 0)
        listing = subprocess.check_output(["/bin/ls", "-led", str(backup.DEST)])
        self.assertNotIn(b"everyone allow", listing)

    def test_drive_rotation_checks_membership_across_pages(self):
        svc = Mock()
        api = svc.files.return_value
        marker = drive.BACKUP_MARKER
        identity = backup.vault_id(self.a)
        api.list.return_value.execute.side_effect = [
            {"nextPageToken": "second", "files": [
                {"id": "new", "appProperties": {marker: identity}},
                {"id": "legacy", "appProperties": {marker: "true"}},
            ]},
            {"files": [
                {"id": "other", "appProperties": {marker: backup.vault_id(self.b)}},
                {"id": "old", "appProperties": {marker: identity}},
            ]},
        ]
        self.assertEqual(drive.rotate(svc, "example-folder", identity, 1), 1)
        self.assertEqual(api.list.call_args.kwargs["pageToken"], "second")
        self.assertIn(identity, api.list.call_args.kwargs["q"])
        api.update.assert_called_once_with(fileId="old", body={"trashed": True})


class DriveVerification(unittest.TestCase):
    owner_only = {"permissions": [{"type": "user", "role": "owner"}]}
    shared = {"permissions": [{"type": "anyone", "role": "reader"}]}

    def setUp(self):
        tmp = TemporaryDirectory(prefix="release-drive-")
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        self.vault = root / "vault"
        self.vault.mkdir()
        (self.vault / "note.md").write_text("Synthetic note", encoding="utf-8")
        env = patch.dict(os.environ, {"LOCALAPPDATA": str(root / "local"), "HOME": str(root),
                                      "USERPROFILE": str(root), "OBSIDIAN_SESSION_STATE": "",
                                      "OBSIDIAN_BACKUP_DIR": ""})
        env.start()
        self.addCleanup(env.stop)
        backup.configure(self.vault)
        with redirect_stdout(io.StringIO()):
            path, code = backup.backup()
        self.assertEqual(code, 0)
        self.path = path

        self.svc = Mock()
        self.files = self.svc.files.return_value
        self.files.create.return_value.execute.return_value = {
            "id": "new-file", "ownedByMe": True, "capabilities": {"canDelete": True},
        }
        self.files.list.return_value.execute.return_value = {"files": []}
        self.folder = {"id": "folder", "mimeType": drive.FOLDER_MIME, "ownedByMe": True, "trashed": False}
        self.metadata = {"id": "new-file", "size": str(path.stat().st_size), "md5Checksum": drive.md5(path),
                         "trashed": False, "parents": ["folder"], "ownedByMe": True}
        self.permissions = self.svc.permissions.return_value.list.return_value.execute
        self.permissions.return_value = self.owner_only
        self.output = io.StringIO()
        self.rotate = Mock(return_value=0)

    def run_drive(self):
        self.files.get.return_value.execute.side_effect = [self.folder, self.metadata]
        argv = ["vault_drive_backup.py", "--vault", str(self.vault),
                "--folder-id", "folder", "--token-file", "fixture-token.json"]
        with patch("sys.argv", argv), patch.object(drive, "drive", return_value=self.svc), \
                patch.object(drive, "rotate", self.rotate), redirect_stdout(io.StringIO()), redirect_stderr(self.output):
            return drive.main()

    def test_upload_is_marked_for_retention_after_verification(self):
        order = Mock()
        order.attach_mock(self.permissions, "permissions")
        order.attach_mock(self.files.update, "update")
        order.attach_mock(self.rotate, "rotate")
        self.assertEqual(self.run_drive(), 0)
        self.assertNotIn("media_body", self.files.create.call_args.kwargs)
        self.assertEqual(self.files.create.call_args.kwargs["body"]["name"], self.path.name + ".pending")
        self.assertEqual([call[0] for call in order.mock_calls],
                         ["permissions", "permissions", "update", "update().execute",
                          "permissions", "update", "update().execute", "rotate"])
        self.assertIn("media_body", self.files.update.call_args_list[0].kwargs)
        self.assertEqual(self.files.update.call_args.kwargs["body"],
                         {"name": self.path.name, "appProperties": {drive.BACKUP_MARKER: backup.vault_id(self.vault)}})
        self.files.delete.assert_not_called()

    def test_shared_folder_prevents_creation(self):
        self.permissions.return_value = self.shared
        self.assertEqual(self.run_drive(), 2)
        self.files.create.assert_not_called()
        self.files.update.assert_not_called()
        self.files.delete.assert_not_called()
        self.rotate.assert_not_called()

    def test_preupload_permission_failure_prevents_sending_bytes(self):
        self.permissions.side_effect = [self.owner_only, self.shared]
        self.assertEqual(self.run_drive(), 2)
        self.files.update.assert_not_called()
        self.files.delete.assert_called_once_with(fileId="new-file")
        self.rotate.assert_not_called()

    def test_shared_permission_on_later_page_permanently_deletes_new_upload(self):
        self.permissions.side_effect = [self.owner_only, self.owner_only,
                                        {**self.owner_only, "nextPageToken": "second"}, self.shared]
        self.assertEqual(self.run_drive(), 2)
        self.files.update.assert_called_once()
        self.files.delete.assert_called_once_with(fileId="new-file")
        self.files.delete.return_value.execute.assert_called_once_with(num_retries=3)
        self.assertIn("was permanently deleted", self.output.getvalue())
        self.rotate.assert_not_called()

    def test_metadata_mismatch_permanently_deletes_new_upload(self):
        self.metadata["md5Checksum"] = "different"
        self.assertEqual(self.run_drive(), 2)
        self.files.delete.assert_called_once_with(fileId="new-file")
        self.rotate.assert_not_called()

    def test_interrupted_media_response_permanently_deletes_new_upload(self):
        self.files.update.return_value.execute.side_effect = TimeoutError("fixture interrupted response")
        self.assertEqual(self.run_drive(), 2)
        self.files.delete.assert_called_once_with(fileId="new-file")
        self.rotate.assert_not_called()

    def test_unconfirmed_cleanup_reports_archive_id_without_rotating(self):
        self.permissions.side_effect = [self.owner_only, self.owner_only, OSError("fixture permission failure")]
        self.files.delete.return_value.execute.side_effect = OSError("fixture cleanup failure")
        self.assertEqual(self.run_drive(), 3)
        self.files.delete.return_value.execute.assert_called_once_with(num_retries=3)
        self.assertIn("CRITICAL: Could not confirm permanent deletion of Drive file new-file", self.output.getvalue())
        self.rotate.assert_not_called()

    def test_reused_archive_with_unverified_access_is_preserved_without_rotation(self):
        self.files.list.return_value.execute.return_value = {"files": [{"id": "existing-file"}]}
        self.metadata["id"] = "existing-file"
        self.permissions.side_effect = [self.owner_only, self.shared]
        self.assertEqual(self.run_drive(), 2)
        self.assertIn("Existing Drive file existing-file", self.output.getvalue())
        self.files.create.assert_not_called()
        self.files.update.assert_not_called()
        self.files.delete.assert_not_called()
        self.rotate.assert_not_called()


class HermesTransaction(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory(prefix="release-hermes-")
        self.addCleanup(self.clean_workspace, tmp)
        self.root = Path(tmp.name).resolve()
        self.home = self.root / "profile"
        self.home.mkdir()
        self.vault = self.root / "vault"
        self.config = self.home / "config.yaml"
        self.config.write_bytes(b"model: example\r\nmcp_servers: {} # preserve this comment\r\n")
        self.soul = self.home / "SOUL.md"
        self.soul.write_bytes(b"Own persona\r\n")
        self.log = io.StringIO()
        self.cli_output = io.StringIO()
        runtime = patch.object(setup, "mcp_runtime", return_value=(True, "test runtime"))
        runtime.start()
        self.addCleanup(runtime.stop)

    @staticmethod
    def clean_workspace(tmp):
        for attempt in range(5):
            try:
                tmp.cleanup()
                return
            except OSError as exc:
                # Windows can briefly report a non-empty directory after a file is removed.
                if getattr(exc, "winerror", None) != 145 or attempt == 4:
                    raise
                time.sleep(0.05)

    def run_setup(self, *args):
        cmd = ["setup.py", "--vault", str(self.vault), "--hermes-home", str(self.home), *args]
        with patch("sys.argv", cmd), redirect_stderr(self.log), redirect_stdout(self.cli_output):
            return setup.main()

    def tree(self):
        return {p.relative_to(self.root): p.read_bytes() if p.is_file() else None
                for p in self.root.rglob("*")}

    def test_cron_cli_missing_refuses_before_first_write(self):
        before = self.tree()
        with patch.object(setup, "hermes_cli", return_value=[]):
            self.assertEqual(self.run_setup("--with-cron"), 1)
            self.assertEqual(self.run_setup("--with-cron", "--apply"), 1)
        self.assertIn("CLI not found", self.log.getvalue())
        self.assertEqual(before, self.tree())

    def test_malformed_soul_refuses_before_first_write(self):
        self.soul.write_text(setup.MARK_BEGIN, encoding="utf-8")
        before = self.tree()
        self.assertEqual(self.run_setup("--apply"), 1)
        self.assertEqual(before, self.tree())

    def test_second_cron_can_write_then_fail_and_both_jobs_are_rolled_back(self):
        store = self.home / "cron/jobs.json"
        store.parent.mkdir()
        unrelated = {"id": "outside", "name": "A user's cron", "enabled": False}
        store.write_text(json.dumps({"jobs": [unrelated]}), encoding="utf-8")
        stale_file = setup.payload_mapping(self.home)[0][1]
        stale_file.parent.mkdir(parents=True)
        stale_file.write_bytes(b"# older package\n")
        before = self.tree()

        def fake_cli(args, home=None):
            if "--help" in args:
                return subprocess.CompletedProcess(args, 0, "--name --catch-up --deliver --script --no-agent", "")
            self.assertEqual(home, self.home)
            jobs = json.loads(store.read_bytes())["jobs"]
            if args[2] == "create":
                name = args[args.index("--name") + 1]
                jobs.append({"id": str(len(jobs)), "name": name, "enabled": True,
                             "schedule": {"kind": "cron", "expr": args[3]}})
                result = int("--no-agent" in args)
            else:
                self.assertEqual(args[2], "remove")
                jobs = [job for job in jobs if job["id"] != args[3]]
                result = 0
            store.write_text(json.dumps({"jobs": jobs}), encoding="utf-8")
            return subprocess.CompletedProcess(args, result, "", "")

        with patch.object(setup, "hermes_cli", return_value=["fixture-hermes"]), \
                patch.object(setup, "command_output", side_effect=fake_cli):
            self.assertEqual(self.run_setup("--apply", "--with-cron", "--upgrade"), 1)
        self.assertEqual(before, self.tree())
        self.assertIn("were rolled back", self.log.getvalue())

    def test_failed_post_install_verification_restores_existing_files(self):
        before = self.tree()
        with patch.object(setup, "command_output", return_value=subprocess.CompletedProcess([], 1, "", "")):
            for flags in ((), ("--hermes-direct-tools", "--skip-soul")):
                with self.subTest(flags=flags):
                    self.assertEqual(self.run_setup("--apply", *flags), 1)
                    self.assertEqual(before, self.tree())
        self.assertIn("verification failed", self.log.getvalue())

    def test_failed_install_waits_for_pending_directory_removal(self):
        before = self.tree()
        target = self.home / "scripts"
        rmdir = Path.rmdir
        attempts = 0

        def delayed_rmdir(directory):
            nonlocal attempts
            if directory == target:
                attempts += 1
                if attempts == 1:
                    error = OSError(errno.ENOTEMPTY, "Directory is waiting for deletion", str(directory))
                    error.winerror = 145
                    raise error
            return rmdir(directory)

        failure = subprocess.CompletedProcess([], 1, "", "Simulated verification failure")
        with patch.object(setup, "command_output", return_value=failure), \
                patch.object(Path, "rmdir", new=delayed_rmdir):
            self.assertEqual(self.run_setup("--apply", "--skip-soul"), 1)
        self.assertEqual(attempts, 2)
        self.assertEqual(before, self.tree())
        self.assertIn("Installation changes were rolled back.", self.log.getvalue())

    def test_profile_wide_direct_loading_accepts_a_legacy_boolean(self):
        original = "tools: {tool_search: true, connectors: {enabled: false}} # own comment\n"
        updated = setup.config_with_direct_tools(original, "all")
        expected = yaml.safe_load(original)
        expected["tools"]["tool_search"] = {"enabled": "off"}
        self.assertEqual(yaml.safe_load(updated), expected)
        self.assertIn("# own comment\n", updated)
        self.assertEqual(setup.config_with_direct_tools(updated, "all"), updated)

    def test_failed_quick_start_preserves_existing_notes_and_rolls_back_new_directories(self):
        inbox = self.vault / "Inbox"
        inbox.mkdir(parents=True)
        (inbox / "existing.md").write_bytes(b"An existing note.\n")
        before = self.tree()
        cmd = ["setup.py", "--vault", str(self.vault), "--quick-start", "--apply"]
        failure = subprocess.CompletedProcess([], 1, "Verification: 0 passed, 1 failed", "")
        with patch("sys.argv", cmd), patch.object(setup, "command_output", return_value=failure) as verify, \
                redirect_stdout(self.cli_output), redirect_stderr(self.log):
            self.assertEqual(setup.main(), 1)
        verify.assert_called_once_with([
            sys.executable, "-B", str(setup.PKG / "verify.py"), "--vault", str(self.vault), "--vault-only",
        ])
        self.assertEqual(before, self.tree())
        self.assertIn("were rolled back", self.log.getvalue())
        self.assertNotIn("Installation verified", self.cli_output.getvalue())
        self.assertNotIn("MCP client settings", self.cli_output.getvalue())

    def test_failed_quick_start_reports_directories_used_during_install(self):
        note = self.vault / "Inbox" / "new-note.md"
        content = b"A note from another process.\n"

        def failed_verification(command):
            note.write_bytes(content)
            return subprocess.CompletedProcess(command, 1, "", "Simulated verification failure")

        cmd = ["setup.py", "--vault", str(self.vault), "--quick-start", "--apply"]
        with patch("sys.argv", cmd), patch.object(setup, "command_output", side_effect=failed_verification), \
                redirect_stdout(self.cli_output), redirect_stderr(self.log):
            self.assertEqual(setup.main(), 1)
        self.assertEqual(note.read_bytes(), content)
        self.assertEqual(list(self.vault.iterdir()), [note.parent])
        self.assertIn("Review these items to finish rollback", self.log.getvalue())
        self.assertIn(str(note.parent), self.log.getvalue())
        self.assertNotIn("MCP client settings", self.cli_output.getvalue())

    def test_preview_is_read_only(self):
        before = self.tree()
        self.assertEqual(self.run_setup(), 0)
        self.assertEqual(before, self.tree())

    def test_upgrade_rebinds_only_managed_config_command(self):
        server = setup.payload_mapping(self.home)[0][1]
        command = str(self.root / "old-python")
        original = yaml.safe_dump({"model": {"provider": "example"}, "mcp_servers": {
            "unrelated": {"command": "different-tool"},
            "obsidian": {"command": command, "args": ["-B", str(server)],
                         "env": {"OBSIDIAN_VAULT_PATH": str(self.vault), "EXAMPLE_SETTING": "value"}, "timeout": 180},
        }}, sort_keys=False).replace("command: " + command, "command: " + command + " # own comment")
        replacement = str(self.root / "new-python")
        result = setup.config_with_server(original, self.vault, replacement, server, upgrade=True)
        expected = yaml.safe_load(original)
        expected["mcp_servers"]["obsidian"]["command"] = replacement
        self.assertEqual(yaml.safe_load(result), expected)
        self.assertIn("# own comment", result)

    def test_profile_install_adopts_the_desktop_server_for_the_same_vault(self):
        source, installed = setup.payload_mapping(self.home)[0]
        entry = {"command": sys.executable, "args": ["-B", str(source), "--vault", str(self.vault)],
                 "timeout": 180, "env": {"EXAMPLE_SETTING": "keep"}}
        original = "# Keep this profile comment\n" + yaml.safe_dump({"mcp_servers": {"obsidian": entry}})
        result = setup.config_with_server(original, self.vault, sys.executable, installed)
        expected = yaml.safe_load(original)
        expected["mcp_servers"]["obsidian"]["args"][1] = str(installed)
        self.assertEqual(yaml.safe_load(result), expected)
        self.assertTrue(result.startswith("# Keep this profile comment\n"))
        self.assertEqual(setup.config_with_server(result, self.vault, sys.executable, installed), result)
        entry["env"]["OBSIDIAN_VAULT_PATH"] = str(self.root / "another vault")
        conflicting = yaml.safe_dump({"mcp_servers": {"obsidian": entry}})
        with self.assertRaisesRegex(ValueError, "vault settings"):
            setup.config_with_server(conflicting, self.vault, sys.executable, installed)

    def test_profile_install_adds_the_server_to_existing_flow_mappings(self):
        installed = setup.payload_mapping(self.home)[0][1]
        for original in ("{}\n", "{example: true,}\n", "{mcp_servers: null}\n",
                         "mcp_servers: {other: {enabled: false}} # keep this comment\n"):
            with self.subTest(original=original):
                expected = yaml.safe_load(original)
                servers = expected.get("mcp_servers") or {}
                result = setup.config_with_server(original, self.vault, sys.executable, installed)
                servers["obsidian"] = {"command": sys.executable, "args": [str(installed)],
                                       "env": {"OBSIDIAN_VAULT_PATH": str(self.vault)}, "timeout": 120}
                self.assertEqual(yaml.safe_load(result), {**expected, "mcp_servers": servers})
                self.assertEqual("# keep this comment" in original, "# keep this comment" in result)
