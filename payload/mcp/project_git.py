"""Read repository identity and checkpoint evidence without running project code."""

from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
import http.client
import json
import os
import re
import shutil
import stat
import subprocess
from urllib.parse import urlsplit


OBJECT_ID = re.compile(r"[0-9a-f]{40}(?:[0-9a-f]{24})?")
REMOTE_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
HOST = re.compile(r"[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?")
REPO_PART = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,99}")
SCP_URL = re.compile(r"(?:[^@/:]+@)?(?P<host>[A-Za-z0-9.-]+):(?P<path>[^\\]+)")


class ProjectError(ValueError):
    """An actionable error that contains no user-supplied paths or Git output."""


@dataclass(frozen=True)
class Remote:
    identity: str
    github: str | None


def remote_identity(value: str) -> Remote:
    """Discard userinfo, query and fragment before using a remote as an identity."""
    try:
        if "://" in value:
            url = urlsplit(value)
            defaults = {"https": 443, "http": 80, "ssh": 22, "git": 9418}
            if url.scheme not in defaults or url.hostname is None:
                raise ValueError
            host, path = url.hostname, url.path
            port = url.port
            if port == defaults[url.scheme]:
                port = None
        else:
            scp = SCP_URL.fullmatch(value)
            if scp is None or re.match(r"^[a-zA-Z]:", value):
                raise ValueError
            host, path, port = scp["host"], scp["path"], None
            path = path.split("?", 1)[0].split("#", 1)[0]
        host = host.rstrip(".").lower()
        path = path.removeprefix("/").removesuffix("/").removesuffix(".git")
        parts = path.split("/")
        if (not HOST.fullmatch(host) or len(parts) < 2 or len(parts) > 12
                or not all(REPO_PART.fullmatch(part) for part in parts)):
            raise ValueError
        github = path.lower() if host == "github.com" and port is None and len(parts) == 2 else None
        authority = f"{host}:{port}" if port is not None else host
        identity = sha256(f"cm1b-remote-v1\n{authority}/{github or path}".encode("ascii")).hexdigest()
        return Remote(identity, github)
    except ValueError:
        raise ProjectError("The selected Git remote is unsupported. Choose a network repository URL or bind with --local.") from None


@dataclass(frozen=True)
class Repository:
    root: Path
    common: Path
    executable: str

    @classmethod
    def detect(cls, cwd: Path, *, executable: Path | None = None):
        # Search an explicitly trusted executable PATH. In particular, do not
        # pick up a git.exe next to the hook's current working directory.
        if executable is None:
            directories = [item for item in os.get_exec_path() if Path(item).is_absolute()]
            name = "git.exe" if os.name == "nt" else "git"
            if os.name == "nt":
                exe = None
                for folder in directories:
                    candidate = Path(folder) / name
                    try:
                        if candidate.is_file():
                            exe = str(candidate)
                            break
                    except OSError:
                        continue
            else:
                exe = shutil.which(name, path=os.pathsep.join(directories)) if directories else None
            executable = Path(exe) if exe else None
        if executable is None or not executable.is_absolute() or not cwd.is_dir():
            raise ProjectError("Choose an existing Git working directory with Git installed.")
        executable = executable.resolve(strict=True)
        cwd = cwd.resolve(strict=True)
        marker = next((parent for parent in (cwd, *cwd.parents) if (parent / ".git").exists()), None)
        if executable.is_relative_to(cwd) or (marker is not None and executable.is_relative_to(marker)):
            raise ProjectError("Choose a Git executable installed outside the project.")
        probe = cls(cwd, cwd, str(executable))
        result = probe.git("rev-parse", "--path-format=absolute", "--is-inside-work-tree",
                           "--show-toplevel", "--git-common-dir")
        if result.returncode or not result.stdout:
            raise ProjectError("Choose a Git working tree.")
        found = result.stdout.splitlines()
        if len(found) != 3 or found[0] != "true":
            raise ProjectError("Choose a Git working tree.")
        root, common = (Path(item).resolve(strict=True) for item in found[1:])
        if not cwd.is_relative_to(root) or executable.is_relative_to(root) or not common.is_dir():
            raise ProjectError("The Git worktree or executable could not be safely identified.")
        return cls(root, common, str(executable))

    def git(self, *args):
        usual = {"PATH", "SYSTEMROOT", "WINDIR", "COMSPEC", "PATHEXT", "TMP", "TEMP", "TMPDIR",
                 "HOME", "USERPROFILE", "HOMEDRIVE", "HOMEPATH"}
        env = {key: val for key, val in os.environ.items() if key.upper() in usual}
        env.update(GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull, GIT_TERMINAL_PROMPT="0",
                   GIT_NO_REPLACE_OBJECTS="1", GIT_NO_LAZY_FETCH="1", GIT_ALLOW_PROTOCOL="",
                   GIT_OPTIONAL_LOCKS="0", LC_ALL="C")
        try:
            return subprocess.run([self.executable, "-C", str(self.root), *args], env=env,
                                  stdin=subprocess.DEVNULL, capture_output=True, encoding="utf-8",
                                  errors="strict", timeout=5,
                                  creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        except (OSError, UnicodeError, subprocess.TimeoutExpired):
            raise ProjectError("Git could not verify the project checkout.") from None

    def remote(self, name: str) -> Remote:
        if not REMOTE_NAME.fullmatch(name):
            raise ProjectError("Choose a valid literal Git remote name.")
        result = self.git("config", "--local", "--no-includes", "--null", "--get-all", f"remote.{name}.url")
        urls = result.stdout.split("\0")
        if result.returncode or len(urls) != 2 or not urls[0] or len(urls[0]) > 4096:
            raise ProjectError("The selected Git remote must have one URL. Choose --remote or explicitly bind with --local.")
        return remote_identity(urls[0])

    def head(self) -> str | None:
        result = self.git("rev-parse", "--verify", "HEAD^{commit}")
        value = result.stdout.strip()
        return value if result.returncode == 0 and OBJECT_ID.fullmatch(value) else None

    def require_commit(self, commit: str) -> None:
        if not OBJECT_ID.fullmatch(commit):
            raise ProjectError("Provide a full lowercase Git commit ID.")
        actual = self.git("rev-parse", "--verify", f"{commit}^{{commit}}")
        if (actual.returncode or actual.stdout.strip() != commit
                or self.git("merge-base", "--is-ancestor", commit, "HEAD").returncode):
            raise ProjectError("The commit must exist locally and be reachable from the checkout's HEAD.")

    def common_key(self) -> str:
        return sha256(os.fsencode(os.path.normcase(str(self.common)))).hexdigest()


def ordinary_stat(path: Path):
    """Accept an ordinary filesystem entry, never a symbolic link or junction."""
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
        raise ProjectError("A project binding or note path is redirected.")
    return info


def github_get(path: str) -> dict:
    # A single HTTPS origin, no redirects, authentication, or shell helpers.
    try:
        with_connection = http.client.HTTPSConnection("api.github.com", timeout=5)
        try:
            with_connection.request("GET", path, headers={"Accept": "application/vnd.github+json",
                                   "User-Agent": "CM1B project memory", "X-GitHub-Api-Version": "2022-11-28"})
            response = with_connection.getresponse()
            raw = response.read(1024 * 1024 + 1) if response.status == 200 else b""
        finally:
            with_connection.close()
        data = json.loads(raw) if 0 < len(raw) <= 1024 * 1024 else None
        if isinstance(data, dict):
            return data
    except (OSError, http.client.HTTPException, ValueError):
        pass
    raise ProjectError("GitHub evidence could not be verified through the public API.")


def verify_github(remote: Remote | None, commit: str, pr: int | None, checks: tuple[int, ...]) -> None:
    if pr is None and not checks:
        return
    if remote is None or remote.github is None:
        raise ProjectError("GitHub evidence requires a binding to a public github.com repository.")
    api = f"/repos/{remote.github}"
    if pr is not None:
        data = github_get(f"{api}/pulls/{pr}")
        base = data.get("base")
        head = data.get("head")
        repo = base.get("repo") if isinstance(base, dict) else None
        name = repo.get("full_name") if isinstance(repo, dict) else None
        matches = isinstance(head, dict) and head.get("sha") == commit
        merged = data.get("merged") is True and data.get("merge_commit_sha") == commit
        if (type(data.get("number")) is not int or data["number"] != pr
                or not isinstance(name, str) or name.casefold() != remote.github
                or not (matches or merged)):
            raise ProjectError("The pull request does not attest the selected project and commit.")
    for check in checks:
        data = github_get(f"{api}/check-runs/{check}")
        url = data.get("url")
        if (type(data.get("id")) is not int or data["id"] != check or data.get("head_sha") != commit
                or not isinstance(url, str) or url.casefold() != f"https://api.github.com{api}/check-runs/{check}"
                or data.get("status") != "completed" or data.get("conclusion") != "success"):
            raise ProjectError("The GitHub check did not complete successfully for the selected commit.")
