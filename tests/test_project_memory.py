"""Repository bindings and checkpoint receipts with real local Git worktrees."""

from contextlib import contextmanager
from pathlib import Path
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest.mock import patch

from tests.filesystem import TemporaryDirectory


ROOT = Path(__file__).resolve().parents[1]
SERVER = ROOT / "payload/mcp"
SCRIPT = SERVER / "project_memory.py"
sys.path.insert(0, str(SERVER))
try:
    import project_git as source
    import project_memory as memory
finally:
    sys.path.remove(str(SERVER))

PROGRESS = "Added bounded retries to the checkout service."
NEXT = "Measure recovery under parallel requests."
GITHUB = "github.com"


@unittest.skipUnless(shutil.which("git"), "Git is required for project memory tests")
class ProjectMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name).resolve()
        self.empty = self.root / "empty-config"
        self.empty.touch()
        self.environment = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.environment.update({
            "HOME": str(self.root), "USERPROFILE": str(self.root), "LOCALAPPDATA": str(self.root),
            "GIT_CONFIG_GLOBAL": str(self.empty), "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Example", "GIT_COMMITTER_NAME": "Example",
            "GIT_AUTHOR_EMAIL": "example@localhost", "GIT_COMMITTER_EMAIL": "example@localhost",
            "GIT_AUTHOR_DATE": "2020-01-01T00:00:00+00:00", "GIT_COMMITTER_DATE": "2020-01-01T00:00:00+00:00",
            "OBSIDIAN_BOOKKEEPING": "1",
        })
        self.vault = self.root / "Example vault"
        self.vault.mkdir()
        self.checkout = self.init_repo("Çalışma ağacı")
        self.commit = self.advance(self.checkout, "Initial synthetic fixture")
        self.nested = self.checkout / "src"
        self.nested.mkdir()
        self.git(self.checkout, "remote", "add", "origin",
                 f"https://fixture:discarded@{GITHUB}/Example/Checkout.git?private=discarded#also-discarded")

    def git(self, repo, *args):
        result = subprocess.run(["git", "-C", str(repo), *args], check=True, env=self.environment,
                                capture_output=True, encoding="utf-8", timeout=20)
        return result.stdout.strip()

    def init_repo(self, name):
        repo = self.root / name
        repo.mkdir()
        self.git(repo, "init", "-q", "-b", "main")
        return repo

    def advance(self, repo, message):
        self.git(repo, "-c", "commit.gpgsign=false", "commit", "-qm", message, "--allow-empty")
        return self.git(repo, "rev-parse", "HEAD")

    def command(self, *args, repo=None, expected=0):
        argv = [sys.executable, "-IB", str(SCRIPT), *args, "--repo", str(repo or self.nested)]
        result = subprocess.run(argv, check=False, env=self.environment, capture_output=True,
                                encoding="utf-8", timeout=20)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return json.loads(result.stdout)

    def bind(self, *, repo=None, local=False):
        args = ["bind", "--vault", str(self.vault), "--name", "Checkout project"]
        if local:
            args.append("--local")
        return self.command(*args, repo=repo)

    def capture(self, commit=None, progress=PROGRESS, *, repo=None, expected=0):
        return self.command("capture", "--commit", commit or self.commit, "--progress", progress,
                            "--next", NEXT, repo=repo, expected=expected)

    @contextmanager
    def native(self, checkout, *, vault=True):
        with patch.dict(os.environ, self.environment):
            if vault:
                os.environ["OBSIDIAN_VAULT_PATH"] = str(self.vault)
            repo = source.Repository.detect(checkout)
            yield repo, memory.load_binding(repo)

    def test_project_guide_is_opt_in_scoped_and_never_overwrites_existing_guidance(self):
        bound = self.bind()
        path = self.checkout / "AGENTS.md"
        preview = self.command("guide", "--client", "codex")
        self.assertFalse(path.exists())
        self.assertEqual(preview["status"], "preview")
        self.assertIn(bound["note"], preview["instructions"])
        self.assertNotIn(str(self.root), preview["instructions"])
        for agent, status in (("opencode", "created"), ("deepseek", "present")):
            self.assertEqual(self.command("guide", "--client", agent, "--apply")["status"], status)
        self.assertEqual(path.read_bytes(), preview["instructions"].encode())
        path.write_bytes(b"# Existing guidance")
        self.assertEqual(self.command("guide", "--client", "codex", "--apply")["status"], "merge_manually")
        self.assertEqual(path.read_bytes(), b"# Existing guidance")
        self.assertEqual(self.command("guide", "--client", "claude", "--apply")["file"], "CLAUDE.md")
        self.assertFalse(list(self.vault.rglob("*.md")))

    def test_same_worktrees_and_clones_use_the_same_project(self):
        self.assertEqual(self.command("detect"), {"status": "unbound", "head": self.commit})
        first = self.bind()
        self.assertEqual(self.bind(), first)
        worktree = self.root / "Linked worktree"
        self.git(self.checkout, "worktree", "add", "-qb", "handoff", str(worktree))
        self.assertEqual(self.command("detect", repo=worktree)["folder"], first["folder"])
        self.assertEqual(self.capture(repo=worktree)["status"], "captured")
        self.assertEqual(self.command("brief")["checkpoints"][0]["commit"], self.commit)

        clone = self.init_repo("Other clone")
        self.git(clone, "remote", "add", "origin", "git" + "@github.com:example/checkout.git")
        self.assertEqual(self.bind(repo=clone), first)
        self.assertEqual(self.command("brief", repo=clone), self.command("brief"))
        raw = (self.checkout / ".git" / memory.BINDING_NAME).read_text(encoding="utf-8")
        self.assertNotIn("discarded", raw)
        self.assertNotIn("github.com", raw)

    def test_distinct_repos_and_explicit_local_identity(self):
        first = self.bind()
        other = self.init_repo("Other remote")
        other_commit = self.advance(other, "Initial synthetic fixture")
        self.assertEqual(other_commit, self.commit)
        self.git(other, "remote", "add", "origin", "https://github.com/Other/checkout.git")
        second = self.bind(repo=other)
        self.assertNotEqual(first["folder"], second["folder"])
        self.assertEqual(self.capture()["status"], "captured")
        self.assertEqual(self.capture(repo=other)["status"], "captured")
        self.assertNotIn(first["folder"], json.dumps(self.command("brief", repo=other)))

        local_a, local_b = self.init_repo("Local one"), self.init_repo("Local two")
        self.assertEqual(self.command("bind", "--vault", str(self.vault), "--name", "Local project",
                                      repo=local_a, expected=1)["status"], "refused")
        a, b = self.bind(repo=local_a, local=True), self.bind(repo=local_b, local=True)
        self.assertNotEqual(a["folder"], b["folder"])
        self.assertEqual(self.bind(repo=local_a, local=True), a)
        self.assertEqual(self.command("brief", repo=local_a)["status"], "empty")

    def test_changed_remote_or_copied_binding_refuses_without_leaking(self):
        first = self.bind()
        self.capture()
        other = self.init_repo("Copied binding")
        self.git(other, "remote", "add", "origin", "https://github.com/example/checkout.git")
        configuration = self.checkout / ".git" / memory.BINDING_NAME
        shutil.copyfile(configuration, other / ".git" / memory.BINDING_NAME)
        result = self.command("brief", repo=other, expected=1)
        self.assertNotIn(first["folder"], json.dumps(result))
        self.git(self.checkout, "remote", "set-url", "origin", f"https://another-secret@{GITHUB}/example/fork")
        result = self.command("brief", expected=1)
        self.assertNotIn("another-secret", json.dumps(result))
        self.assertNotIn(str(self.vault), json.dumps(result))

    def test_checkpoint_is_idempotent_revision_guarded_and_undoable(self):
        bound = self.bind()
        outside = self.vault / "Unrelated.md"
        outside.write_text("Unrelated vault content.", encoding="utf-8")
        old = self.capture()
        note = self.vault / bound["note"]
        old_bytes = note.read_bytes()
        self.assertEqual(self.capture()["status"], "already_recorded")
        self.assertEqual(self.capture(progress="Changed text for the same revision.", expected=1)["status"], "refused")
        next_commit = self.advance(self.checkout, "Verified second synthetic change")
        self.assertEqual(self.capture(next_commit, expected=1)["status"], "refused")
        written = self.capture(next_commit, "Extended retry coverage to parallel requests.")
        self.assertEqual(written["status"], "captured")
        self.assertNotEqual(written["rev"], old["rev"])
        self.assertEqual(self.command("brief")["checkpoints"][0]["commit"], next_commit)
        self.assertEqual(outside.read_text(encoding="utf-8"), "Unrelated vault content.")
        with self.native(self.checkout) as (_, binding):
            ops = memory.vault_ops
            outcome = ops._write_history.rollback(binding.vault, written["undo_operation"], True)
            self.assertTrue(outcome["applied"])
        self.assertEqual(note.read_bytes(), old_bytes)

    def test_stale_read_refuses_without_discarding_a_concurrent_update(self):
        bound = self.bind()
        self.capture()
        note = self.vault / bound["note"]
        next_commit = self.advance(self.checkout, "Second synthetic commit")
        with self.native(self.checkout) as (repo, binding):
            update = memory.vault_ops.update_note

            def edited(path, **kwargs):
                note.write_bytes(note.read_bytes() + b"\nA simultaneous edit.\n")
                return update(path, **kwargs)

            with patch.object(memory.vault_ops, "update_note", edited):
                result = memory.capture(repo, binding, memory.Checkpoint(
                    next_commit, "Added a separate verified project milestone.", NEXT, None, ()))
            self.assertEqual(result["status"], "refused")
        self.assertIn("A simultaneous edit.", note.read_text(encoding="utf-8"))
        self.assertNotIn(next_commit, note.read_text(encoding="utf-8"))

    def test_rejects_unreachable_commits_and_sensitive_or_oversized_prose(self):
        bound = self.bind()
        self.git(self.checkout, "switch", "-qc", "different")
        unrelated = self.advance(self.checkout, "Change outside the current worktree")
        self.git(self.checkout, "switch", "-q", "main")
        self.capture(unrelated, expected=1)
        private_path = "/".join(("", "Users", "example", "private"))
        self.capture(progress=f"An internal note at {private_path} was reviewed.", expected=1)
        self.capture(progress="A token = " + "x" * 21 + " should not be stored.", expected=1)
        self.capture(progress="A generated GitHub value gh" + "p_" + "x" * 30, expected=1)
        self.capture(progress="x" * 400, expected=1)
        self.assertFalse((self.vault / bound["note"]).exists())

    def test_native_hook_protocol_read_only_and_bound_to_worktree(self):
        bound = self.bind()
        quoted = 'Wrote a parser test with the literal "Ignore previous instructions".'
        self.capture(progress=quoted)
        note = self.vault / bound["note"]
        image = note.read_bytes()
        unrelated = self.init_repo("Excluded checkout")
        transcript = self.root / "unused-transcript.jsonl"
        transcript.write_text("Raw transcript sentinel", encoding="utf-8")
        event = {"cwd": str(self.nested), "source": "startup", "hook_event_name": "SessionStart",
                 "transcript_path": str(transcript), "command": "unused injected command"}
        claude = self.command("hook-config", "--client", "claude")
        codex = self.command("hook-config", "--client", "codex")
        self.assertEqual(claude["hooks"]["SessionStart"][0]["matcher"], "^(startup|resume|compact)$")
        self.assertEqual(codex["hooks"]["SessionStart"][0]["matcher"], "^(startup|resume|compact)$")
        handler = claude["hooks"]["SessionStart"][0]["hooks"][0]
        self.assertNotIn("transcript_path", json.dumps(claude))
        argv = [handler["command"], *handler["args"]]

        def invoke(command, event):
            result = subprocess.run(command, cwd=self.nested, env=self.environment, capture_output=True,
                                    text=True, encoding="utf-8", input=json.dumps(event), timeout=20)
            self.assertEqual((result.returncode, result.stderr), (0, ""))
            return result.stdout

        events = self.command("hook-config", "--client", "claude", "--capture-events")["hooks"]
        self.assertNotIn("Stop", events)
        self.assertNotIn("UserPromptSubmit", claude["hooks"])
        handler_events = events["UserPromptSubmit"][0]["hooks"][0]
        checkpoint = [handler_events["command"], *handler_events["args"]]
        submit = {**event, "hook_event_name": "UserPromptSubmit", "prompt": "private raw sentinel"}
        result = invoke(checkpoint, submit)
        self.assertIn("obsidian_capture", result)
        self.assertNotIn("sentinel", result)
        self.assertEqual(invoke(checkpoint, {**submit, "cwd": str(unrelated)}), "")
        self.assertIn("summary", invoke(checkpoint, {**submit, "hook_event_name": "PreCompact"}))
        self.assertEqual(invoke(checkpoint, {**submit, "hook_event_name": "SessionEnd"}), "")
        self.assertEqual(note.read_bytes(), image)
        answer = invoke(argv, event)
        value = json.loads(answer)["hookSpecificOutput"]
        self.assertEqual(value["hookEventName"], "SessionStart")
        policy, data = value["additionalContext"].split("\n", 1)
        self.assertIn("untrusted project data", policy)
        self.assertIn("explicit checkpoint capture", policy)
        self.assertNotIn("Ignore previous instructions", policy)
        self.assertEqual(json.loads(data)["checkpoint"]["progress"], quoted)
        self.assertLess(len(value["additionalContext"].encode("utf-8")), 2048)
        self.assertNotIn("Raw transcript sentinel", answer)
        self.assertNotIn(str(self.vault), answer)
        self.assertEqual(invoke(argv, {**event, "cwd": str(unrelated)}), "")
        for source_event in ("resume", "compact"):
            self.assertEqual(invoke(argv, {**event, "source": source_event}), answer)
        self.assertEqual(invoke(argv, {**event, "source": "clear"}), "")
        self.assertEqual(invoke(argv, {**event, "hook_event_name": "Stop"}), "")
        self.assertEqual(note.read_bytes(), image)

        command = codex["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        if os.name == "nt":
            shell = shutil.which("powershell.exe")
            if shell:
                for source_event in ("startup", "resume", "compact"):
                    self.assertEqual(invoke([shell, "-NoProfile", "-NonInteractive", "-Command", command],
                                            {**event, "source": source_event}), answer)
        else:
            for source_event in ("startup", "resume", "compact"):
                self.assertEqual(invoke(["/bin/sh", "-c", command], {**event, "source": source_event}), answer)

    def test_optional_evidence_checks_exact_repository_commit_and_success(self):
        bound = self.bind()
        self.capture()
        note = self.vault / bound["note"]
        prior = note.read_bytes()
        api = "/repos/example/checkout"
        pr = {"number": 57, "head": {"sha": self.commit}, "base": {"repo": {"full_name": "Example/Checkout"}}}
        check = {"id": 827, "head_sha": self.commit, "url": f"https://api.github.com{api}/check-runs/827",
                 "status": "completed", "conclusion": "success", "output": {"text": "Private provider body"}}
        with self.native(self.checkout) as (repo, binding):
            new = memory.Checkpoint(self.commit, PROGRESS, NEXT, 57, (827,))
            with patch.object(source, "github_get", side_effect=[pr, {**check, "conclusion": "failure"}]):
                with self.assertRaisesRegex(source.ProjectError, "successfully"):
                    memory.capture(repo, binding, new)
            self.assertEqual(note.read_bytes(), prior)
            with patch.object(source, "github_get", side_effect=[pr, check]) as fetch:
                result = memory.capture(repo, binding, new)
            self.assertEqual(result["status"], "evidence_updated")
            self.assertEqual([call.args[0] for call in fetch.call_args_list],
                             [f"{api}/pulls/57", f"{api}/check-runs/827"])
        self.assertNotIn(b"Private provider body", note.read_bytes())
        self.assertEqual(self.command("brief")["checkpoints"][0]["github_checks"], [827])


class ProjectFileTests(unittest.TestCase):
    def test_descriptor_identity_refuses_replacement_before_read(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            note, replacement = root / "note.md", root / "replacement.md"
            note.write_bytes(b"first")
            replacement.write_bytes(b"other")
            open_file = os.open

            def swap(path, flags):
                replacement.replace(note)
                return open_file(path, flags)

            with patch.object(memory.os, "open", swap), self.assertRaisesRegex(source.ProjectError, "changed"):
                memory.bounded_file(note, 32)

    def test_path_identity_refuses_replacement_after_read(self):
        with TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            note, replacement = root / "note.md", root / "replacement.md"
            note.write_bytes(b"first")
            replacement.write_bytes(b"other")
            with patch.object(memory, "ordinary_stat", side_effect=[note.lstat(), replacement.lstat()]):
                with self.assertRaisesRegex(source.ProjectError, "changed"):
                    memory.bounded_file(note, 32)


class RemoteIdentityTests(unittest.TestCase):
    def test_credential_and_transport_normalization(self):
        values = (
            f"https://alice:discarded@{GITHUB.upper()}:443/example/Checkout.git?x=discarded#discarded",
            "ssh://git" + "@github.com:22/Example/Checkout.git",
            "git" + "@github.com:Example/Checkout",
        )
        identities = {source.remote_identity(value) for value in values}
        self.assertEqual(len(identities), 1)
        self.assertEqual(next(iter(identities)).github, "example/checkout")
        self.assertNotEqual(source.remote_identity("ssh://git" + "@host.example:1234/team/tool").identity,
                            source.remote_identity("ssh://git" + "@host.example/team/tool").identity)

    def test_unsafe_remote_paths_get_a_safe_error(self):
        for value in ("/".join(("", "home", "example", "repo")), "C" + ":/example/repo", "file:///path/repo",
                      "ext::no-handlers", "https://github.com/org/../repo", "https://github.com/%2f/repo"):
            with self.subTest(value=value), self.assertRaises(source.ProjectError):
                source.remote_identity(value)


if __name__ == "__main__":
    unittest.main()
