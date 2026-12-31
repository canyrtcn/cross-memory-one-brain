"""Local, vault-scoped draft and approval storage shared by the scheduler and the app."""
from __future__ import annotations

from contextlib import contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from hashlib import sha256
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import subprocess
import sys
import tempfile
import time

if __package__:
    from .osb_platform import cm1b_state_root as state_root, file_lock
else:
    from osb_platform import cm1b_state_root as state_root, file_lock


class ReviewError(RuntimeError):
    """An error whose text is safe to show without exposing a draft or its source."""


HEX = re.compile(r"[a-f0-9]{64}")
LEGACY_ID = re.compile(r"[a-f0-9]{24}")
SENSITIVE = re.compile(
    r"[\w.+-]+@[\w.-]+\.[a-z]{2,}|-----BEGIN [A-Z ]*PRIVATE KEY-----|"
    r"(?i:(?:api[ _-]?key|client[ _-]?secret|password|access[ _-]?token)\s*[:=]\s*\S+|"
    r"\b(?:sk-(?:proj-)?[a-z0-9_-]{16,}|gh[pousr]_[a-z0-9]{16,}|ghs_[a-z0-9]{16,}|"
    r"AIza[a-z0-9_-]{24,})\b|(?:[A-Z]:[/\\]|/(?:users|home)/)\S+)"
)
MAX_STATE = 32 * 1024 * 1024
GUARDED_STATES = {"pending", "approved", "saved"}
STATES = GUARDED_STATES | {"rejected"}


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


def encode(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def digest(value) -> str:
    return sha256(encode(value)).hexdigest()


def filesafe(path: Path) -> Path:
    """Reject redirected state paths, including Windows junctions."""
    path = path.absolute()
    if path.resolve() != path:
        raise ReviewError("The review state path is redirected.")
    for parent in (path, *path.parents):
        try:
            info = parent.lstat()
        except FileNotFoundError:
            continue
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
            raise ReviewError("The review state path is redirected.")
    return path


def windows_powershell() -> Path | None:
    root = os.environ.get("SystemRoot")
    return Path(root) / "System32/WindowsPowerShell/v1.0/powershell.exe" if root else None


@lru_cache(maxsize=64)
def restrict_windows_directory(path: Path) -> None:
    # The bundled Windows runtime already includes pywin32. Apply the same
    # protected DACL in-process, including on the first instance-lock directory.
    try:
        import ntsecuritycon
        import win32api
        import win32security as security
    except ImportError:
        pass  # Standalone source installs can still use the PowerShell path.
    else:
        try:
            token = security.OpenProcessToken(win32api.GetCurrentProcess(), ntsecuritycon.TOKEN_QUERY)
            try:
                user = security.GetTokenInformation(token, security.TokenUser)[0]
            finally:
                token.Close()
            system = security.ConvertStringSidToSid("S-1-5-18")
            acl = security.ACL()
            inherit = security.OBJECT_INHERIT_ACE | security.CONTAINER_INHERIT_ACE
            for sid in ([user] if user == system else [user, system]):
                acl.AddAccessAllowedAceEx(security.ACL_REVISION, inherit, ntsecuritycon.FILE_ALL_ACCESS, sid)
            security.SetNamedSecurityInfo(
                str(path), security.SE_FILE_OBJECT,
                security.DACL_SECURITY_INFORMATION | security.PROTECTED_DACL_SECURITY_INFORMATION,
                None, None, acl, None)
            return
        except win32api.error as error:
            raise ReviewError("The review directory permissions could not be verified.") from error
    shell = windows_powershell()
    if shell is None:
        raise ReviewError("The review directory permissions could not be verified.")
    script = r"""
$ErrorActionPreference = 'Stop'
$path = $env:CM1B_REVIEW_STATE_DIRECTORY
$acl = [System.Security.AccessControl.DirectorySecurity]::new()
$acl.SetAccessRuleProtection($true, $false)
$account = [System.Security.Principal.WindowsIdentity]::GetCurrent().User
$system = [System.Security.Principal.SecurityIdentifier]::new('S-1-5-18')
foreach ($sid in ($account, $system)) {
    $rule = [System.Security.AccessControl.FileSystemAccessRule]::new(
        $sid, 'FullControl', 'ContainerInherit,ObjectInherit', 'None', 'Allow')
    $acl.AddAccessRule($rule)
}
[System.IO.Directory]::SetAccessControl($path, $acl)
"""
    try:
        subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
                       env={**os.environ, "CM1B_REVIEW_STATE_DIRECTORY": str(path)},
                       stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       check=True, timeout=12, creationflags=subprocess.CREATE_NO_WINDOW)
    except (OSError, subprocess.SubprocessError) as error:
        raise ReviewError("The review directory permissions could not be verified.") from error


def private_directory(path: Path) -> Path:
    path = filesafe(path)
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if os.name == "posix":
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(fd)
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
                raise ReviewError("The review directory needs owner-only permissions.")
            if sys.platform == "darwin":
                result = subprocess.run(["/bin/chmod", "-h", "-N", str(path)], capture_output=True, timeout=3)
                if result.returncode:
                    raise ReviewError("The review directory permissions could not be verified.")
        finally:
            os.close(fd)
    elif os.name == "nt":
        restrict_windows_directory(path)
    return path


def discovery_alive(data):
    """Match both PID and process creation time. A historical receipt is not a live session."""
    pid = data.get("server_pid")
    if type(pid) is not int or not 0 < pid < 2**32:
        return False
    try:
        import psutil
    except ImportError:
        return False
    try:
        proc = psutil.Process(pid)
        return (proc.create_time() == data.get("server_start") and proc.is_running()
                and proc.status() not in (psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD))
    except (psutil.Error, OSError, RuntimeError, ValueError, OverflowError):
        return False


def record_discovery(path: Path, receipt: dict):
    """Keep the latest discovery backward compatible, plus bounded still-live peers."""
    private_directory(path.parent)
    with file_lock(filesafe(path.with_suffix(".lock")), timeout=0.25):
        try:
            last = json.loads(read_private(path) or b"{}")
        except (ValueError, RecursionError):
            last = {}
        peers = []
        if isinstance(last, dict):
            earlier = last.get("peers")
            for row in [last, *(earlier[:31] if isinstance(earlier, list) else [])]:
                if (isinstance(row, dict) and row.get("server_pid") != receipt.get("server_pid")
                        and isinstance(row.get("version"), str)
                        and re.fullmatch(r"[0-9]{1,6}\.[0-9]{1,6}\.[0-9]{1,6}", row["version"])
                        and discovery_alive(row)):
                    peers.append({k: row[k] for k in ("server_pid", "server_start", "version")})
        replace_private(path, encode({**receipt, **({"peers": peers} if peers else {})}))


def read_private(path: Path) -> bytes | None:
    try:
        with filesafe(path).open("rb") as stream:
            data = stream.read(MAX_STATE + 1)
    except FileNotFoundError:
        return None
    if len(data) > MAX_STATE:
        raise ReviewError("The review data exceeds the local size limit.")
    return data


def replace_private(path: Path, data: bytes) -> None:
    if len(data) > MAX_STATE:
        raise ReviewError("The review data exceeds the local size limit.")
    path = filesafe(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, temp = tempfile.mkstemp(prefix=".review-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        for attempt in range(5):
            try:
                os.replace(temp, path)
                break
            except PermissionError as error:
                if os.name != "nt" or getattr(error, "winerror", None) not in (5, 32, 33) or attempt == 4:
                    raise
                time.sleep(0.04 * (attempt + 1))
        if os.name != "nt":
            directory = os.open(path.parent, os.O_RDONLY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    finally:
        Path(temp).unlink(missing_ok=True)


def clean_content(title: str, body: str) -> tuple[str, str]:
    if not isinstance(title, str) or not isinstance(body, str):
        raise ReviewError("A draft requires a title and Markdown body.")
    title, body = title.strip(), body.replace("\r\n", "\n").strip()
    if (not 1 <= len(title) <= 150 or not 1 <= len(body) <= 32_000
            or "\n" in title or "\r" in title or body.startswith("---")
            or any(ord(char) < 32 and char not in "\n\t" for char in title + body)
            or re.search(r"(?im)^\s*(?:##[ \t]+|>[ \t]*\[![\w-]+\][-+]?[ \t]+)for future (?:agent|AI|Claude|Codex)[ \t]*$", body)
            or "<!-- cm1b-review:" in body or SENSITIVE.search(title + "\n" + body)):
        raise ReviewError("This draft cannot enter the review queue. Remove sensitive or unsupported content.")
    return title, body


def target_path(value: str) -> str:
    path = PurePosixPath(value)
    if (path.is_absolute() or path.as_posix() != value or len(value) > 220
            or path.suffix.lower() != ".md" or any(part.startswith(".") for part in path.parts)
            or any(re.search(r'[<>:"\\|?*\x00-\x1f]|[. ]$', part) for part in path.parts)
            or any(re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])", part.split(".")[0])
                   for part in path.parts)):
        raise ReviewError("Enter a vault-relative Markdown path, such as Inbox/Project.md.")
    return value


def notify_desktop(count: int) -> bool:
    """Use the OS notification interface with only a count, never draft text."""
    if type(count) is not int or count < 1:
        return False
    message = f"{count} draft{'s' if count != 1 else ''} awaiting review. Open CM1B Pending Notes."
    if sys.platform == "darwin":
        argv = ["/usr/bin/osascript", "-e", f'display notification "{message}" with title "CM1B"']
    elif sys.platform == "win32":
        command = ("Add-Type -AssemblyName System.Windows.Forms; Add-Type -AssemblyName System.Drawing; "
                   "$n = New-Object System.Windows.Forms.NotifyIcon; "
                   "$n.Icon = [System.Drawing.SystemIcons]::Information; $n.Visible = $true; "
                   f"$n.ShowBalloonTip(5000, 'CM1B', '{message}', 'Info'); "
                   "Start-Sleep -Seconds 6; $n.Dispose()")
        shell = windows_powershell()
        if shell is None:
            return False
        argv = [str(shell), "-NoProfile", "-NonInteractive", "-Command", command]
    else:
        argv = ["notify-send", "--app-name=CM1B", "CM1B", message]
    try:
        result = subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=10, check=False,
                                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        return result.returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


class Queue:
    def __init__(self, vault: Path, root: Path | None = None):
        self.vault = vault.expanduser().resolve(strict=True)
        if not self.vault.is_dir():
            raise ReviewError("Choose an available vault.")
        self.key = sha256(os.fsencode(os.path.normcase(str(self.vault)))).hexdigest()
        self.root = filesafe((root or state_root()) / "review" / self.key)
        if self.root.is_relative_to(self.vault):
            raise ReviewError("Review state must be kept outside the vault.")
        self.path = self.root / "queue.json"
        self.backup_path = self.root / "review-backup.json"
        self.lock = self.root / "queue.lock"

    def empty(self) -> dict:
        return {"version": 1, "vault": self.key, "drafts": {}, "guarded": {}, "notified": []}

    def validate(self, data) -> dict:
        if (not isinstance(data, dict) or type(data.get("version")) is not int
                or data["version"] != 1 or data.get("vault") != self.key
                or not isinstance(data.get("drafts"), dict) or not isinstance(data.get("guarded"), dict)
                or not isinstance(data.get("notified"), list)
                or not all(isinstance(key, str) and HEX.fullmatch(key) for key in data["notified"])):
            raise ReviewError("The saved review data does not belong to this vault or is damaged.")
        for key, item in data["drafts"].items():
            if (not HEX.fullmatch(key) or not isinstance(item, dict) or item.get("status") not in STATES
                    or (item["status"] == "rejected" and "approval" in item)
                    or key != digest([item.get("title"), item.get("body"), item.get("source")])):
                raise ReviewError("A saved draft failed its integrity check.")
            source = item.get("source")
            if isinstance(source, dict) and source.get("kind") == "live":
                targets = source.get("targets")
                if (not isinstance(targets, list) or not 1 <= len(targets) <= 5
                        or any(not isinstance(path, str) or target_path(path) != path for path in targets)):
                    raise ReviewError("The live draft destinations could not be verified.")
        for key, item in data["guarded"].items():
            if not LEGACY_ID.fullmatch(key) or not isinstance(item, dict) or item.get("status") not in GUARDED_STATES:
                raise ReviewError("A guarded review record failed its integrity check.")
        return data

    def read(self) -> dict:
        if os.name == "posix" and self.path.is_file():
            info = filesafe(self.path).stat()
            if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) & 0o077:
                raise ReviewError("The review queue needs owner-only permissions.")
        raw = read_private(self.path)
        try:
            return self.validate(json.loads(raw)) if raw is not None else self.empty()
        except (UnicodeError, ValueError, RecursionError) as error:
            raise ReviewError("The saved review data is damaged.") from error

    @contextmanager
    def edit(self):
        private_directory(self.root)
        with file_lock(filesafe(self.lock)):
            data = self.read()
            before = encode(data)
            yield data
            after = encode(self.validate(data))
            if before != after:
                replace_private(self.path, after)

    def add(self, title: str, body: str, source: dict) -> str:
        key, _ = self.add_with_status(title, body, source)
        return key

    def add_with_status(self, title: str, body: str, source: dict, *, reason: str = "") -> tuple[str, str]:
        """Return the actual decision for a retry under the same queue lock."""
        title, body = clean_content(title, body)
        key = digest([title, body, source])
        with self.edit() as data:
            # Retries of the same capture must never reopen a rejected draft.
            if key in data["drafts"]:
                return key, data["drafts"][key]["status"]
            existing = next((old for old, item in data["drafts"].items()
                             if source.get("kind") == "hermes" and
                             all(item["source"].get(field) == source.get(field)
                                 for field in ("kind", "profile", "operation"))), None)
            if existing:
                raise ReviewError("This source interval already has a draft. Review it before replacing it.")
            data["drafts"][key] = {"title": title, "body": body, "source": source, "status": "pending",
                                   "created_at": timestamp()}
            if reason:
                data["drafts"][key]["review_reason"] = reason
        return key, "pending"

    def record_capture(self, outcome: str, reason: str = "") -> None:
        """Local diagnostics, independent of approvals. Never keep a message or target here."""
        private_directory(self.root)
        record = {"at": timestamp(), "outcome": outcome, "reason": reason}
        replace_private(self.root / "capture-status.json", encode(record))

    def last_capture(self) -> dict:
        try:
            raw = read_private(self.root / "capture-status.json")
            value = json.loads(raw) if raw else None
            if isinstance(value, dict) and all(isinstance(value.get(k), str) for k in ("outcome", "at", "reason")):
                return value
        except (OSError, ValueError, RecursionError, ReviewError):
            pass
        return {}

    def snapshot(self) -> dict:
        private_directory(self.root)
        with file_lock(filesafe(self.lock)):
            retained = read_private(self.path) is None and read_private(self.backup_path) is not None
            data = self.checked_backup() if retained else self.read()
            proof = digest(data)
            if not retained:
                replace_private(self.backup_path, encode({"sha256": proof, "review": data}))
                self.checked_backup()
            return {"drafts": len(data["drafts"]), "guarded": len(data["guarded"]), "sha256": proof,
                    "retained": retained}

    def checked_backup(self) -> dict:
        try:
            raw = read_private(self.backup_path)
            archive = json.loads(raw) if raw else {}
            data = archive["review"]
            if archive["sha256"] != digest(data):
                raise ValueError
            return self.validate(data)
        except (UnicodeError, ValueError, KeyError, TypeError, RecursionError) as error:
            raise ReviewError("No verified review backup is available.") from error

    def restore(self) -> int:
        private_directory(self.root)
        with file_lock(filesafe(self.lock)):
            if read_private(self.path) is not None:
                raise ReviewError("The current review queue already exists. Keep it before restoring a backup.")
            data = self.checked_backup()
            # Saved receipts and rejections survive restore. Only approvals expire.
            for item in data["drafts"].values():
                if item["status"] == "approved":
                    item["status"] = "pending"
                    item.pop("approval", None)
            data["guarded"] = {key: item for key, item in data["guarded"].items()
                               if item["status"] == "saved"}
            replace_private(self.path, encode(data))
            return len(data["drafts"])

    def notification(self, ids: list[str], sender=notify_desktop) -> tuple[int, bool]:
        keys = {digest(key) for key in ids}
        if not keys:
            return 0, False
        private_directory(self.root)
        # Serialize delivery attempts separately from the draft writer. A crash
        # after a successful OS send leaves its reservation to prevent a repeat.
        with file_lock(filesafe(self.root / "notification.lock"), timeout=15):
            with self.edit() as data:
                previous = set(data["notified"])
                fresh = keys - previous
                if not fresh:
                    return 0, False
                data["notified"] = sorted(previous.union(fresh))
            try:
                sent = bool(sender(len(keys)))
            except (OSError, RuntimeError):
                sent = False
            if not sent:
                with self.edit() as data:
                    data["notified"] = sorted(set(data["notified"]) - fresh)
            return len(keys), sent
