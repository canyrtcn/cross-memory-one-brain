"""Platform-specific paths, executable discovery, and advisory locks."""
from contextlib import contextmanager
import errno
import hashlib
import os
from pathlib import Path
import shutil
import time


def hermes_home() -> Path:
    override = os.environ.get("HERMES_HOME")
    if override:
        return Path(override).expanduser()
    if os.name == "nt":
        return Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local") / "hermes"
    return Path.home() / ".hermes"


def hermes_cli(home: Path, explicit: Path | None) -> list[str]:
    if explicit is not None:
        command = shutil.which(str(explicit.expanduser().absolute()))
        return [command] if command else []
    name = "hermes.exe" if os.name == "nt" else "hermes"
    entries = (*os.get_exec_path(), str(home / "bin"), str(home / ".hermes" / "bin"))
    return list(dict.fromkeys(command for entry in entries
                              if (command := shutil.which(name, path=entry))))


def vault_lock_path(vault: Path) -> Path:
    """Keep a stable lock key for existing vault writers and their undo history."""
    root = Path(os.environ.get("LOCALAPPDATA") or Path.home()) if os.name == "nt" else Path.home()
    key = hashlib.sha1(str(vault.resolve()).lower().encode("utf-8")).hexdigest()[:16]
    return root / "hermes" / "cache" / "locks" / f"vault_ops_{key}.lock"


def _try_lock(stream) -> None:
    if os.name == "nt":
        import msvcrt

        stream.seek(0)
        msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)


@contextmanager
def file_lock(path: Path, *, timeout: float = 20.0):
    """Hold the file open until the OS releases its lock on close."""
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    busy = {errno.EACCES, errno.EAGAIN, errno.EDEADLK, errno.EWOULDBLOCK}
    with path.open("a+b") as stream:
        while True:
            try:
                _try_lock(stream)
                break
            except OSError as error:
                if error.errno not in busy:
                    raise
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise TimeoutError(f"Timed out acquiring file lock: {path}") from error
                time.sleep(min(0.05, remaining))
        yield
