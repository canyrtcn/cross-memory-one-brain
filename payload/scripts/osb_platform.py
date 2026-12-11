"""Platform-specific paths, executable discovery, and advisory locks."""
import atexit
from contextlib import contextmanager
import errno
from functools import lru_cache
import hashlib
import os
from pathlib import Path
import shutil
import stat
import sys
from threading import Lock
import time


_WINDOWS_NAMESPACE_LOCK = Lock()
_WINDOWS_NAMESPACE = None


def cm1b_state_root() -> Path:
    home = Path.home()
    if sys.platform == "win32":
        return Path(os.environ.get("LOCALAPPDATA") or home / "AppData/Local") / "CM1B"
    if sys.platform == "darwin":
        return home / "Library/Application Support/CM1B"
    override = Path(os.environ.get("XDG_STATE_HOME", ""))
    return (override if override.is_absolute() else home / ".local/state") / "CM1B"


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
    """Return the legacy profile lock path, also used to locate existing undo history."""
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


def _wait_for_lock(acquire, deadline, description):
    busy = {errno.EACCES, errno.EAGAIN, errno.EDEADLK, errno.EWOULDBLOCK}
    while True:
        try:
            acquire()
            return
        except OSError as error:
            if error.errno not in busy:
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"Timed out acquiring {description}") from error
            time.sleep(min(0.05, remaining))


@contextmanager
def file_lock(path: Path, *, timeout: float = 20.0):
    """Hold the file open until the OS releases its lock on close."""
    path.parent.mkdir(parents=True, exist_ok=True)
    deadline = time.monotonic() + timeout
    with path.open("a+b") as stream:
        _wait_for_lock(lambda: _try_lock(stream), deadline, f"file lock: {path}")
        yield


def remove_empty_directory(directory: Path, *, deadline: float) -> None:
    """Allow a Windows directory removal to wait for delete-pending entries."""
    while True:
        try:
            directory.rmdir()
            return
        except OSError as error:
            remaining = deadline - time.monotonic()
            if getattr(error, "winerror", None) != 145 or remaining <= 0:
                raise
            time.sleep(min(0.01, remaining))


@lru_cache(maxsize=1)
def _windows_api():
    from ctypes import Structure, WinDLL, c_ubyte, c_ulonglong, wintypes

    class FileIdInfo(Structure):
        _fields_ = [("volume", c_ulonglong), ("serial", c_ubyte * 16)]

    api = WinDLL("kernel32", use_last_error=True)
    api.CreateFileW.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                               wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    api.CreateFileW.restype = wintypes.HANDLE
    api.GetFileInformationByHandleEx.argtypes = (wintypes.HANDLE, wintypes.INT, wintypes.LPVOID, wintypes.DWORD)
    api.GetFileInformationByHandleEx.restype = wintypes.BOOL
    api.CreateMutexExW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD)
    api.CreateMutexExW.restype = wintypes.HANDLE
    api.WaitForSingleObject.argtypes = (wintypes.HANDLE, wintypes.DWORD)
    api.WaitForSingleObject.restype = wintypes.DWORD
    for function in (api.ReleaseMutex, api.CloseHandle):
        function.argtypes = (wintypes.HANDLE,)
        function.restype = wintypes.BOOL
    return api, FileIdInfo


@contextmanager
def _windows_lock_security(api):
    from ctypes import Structure, WinDLL, WinError, byref, c_void_p, create_string_buffer, get_last_error, sizeof, wintypes

    class SecurityAttributes(Structure):
        _fields_ = [("length", wintypes.DWORD), ("descriptor", wintypes.LPVOID), ("inherit", wintypes.BOOL)]

    advapi = WinDLL("advapi32", use_last_error=True)
    advapi.GetTokenInformation.argtypes = (wintypes.HANDLE, wintypes.INT, wintypes.LPVOID, wintypes.DWORD,
                                          wintypes.LPDWORD)
    advapi.GetTokenInformation.restype = wintypes.BOOL
    advapi.ConvertSidToStringSidW.argtypes = (wintypes.LPVOID, wintypes.LPVOID)
    advapi.ConvertSidToStringSidW.restype = wintypes.BOOL
    make_descriptor = advapi.ConvertStringSecurityDescriptorToSecurityDescriptorW
    make_descriptor.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.LPVOID, wintypes.LPDWORD)
    make_descriptor.restype = wintypes.BOOL
    api.LocalFree.argtypes = (wintypes.HLOCAL,)
    api.LocalFree.restype = wintypes.HLOCAL

    # The Win32 process-token pseudo handle does not depend on the environment or elevation.
    token = wintypes.HANDLE(-4)
    size = wintypes.DWORD()
    advapi.GetTokenInformation(token, 1, None, 0, byref(size))  # TokenUser
    if not size.value:
        raise WinError(get_last_error())
    info = create_string_buffer(size.value)
    if not advapi.GetTokenInformation(token, 1, info, size, byref(size)):
        raise WinError(get_last_error())
    sid = c_void_p.from_buffer(info)
    account = wintypes.LPWSTR()
    if not advapi.ConvertSidToStringSidW(sid, byref(account)):
        raise WinError(get_last_error())
    try:
        name = "CM1B-vault-" + hashlib.sha256(account.value.encode("ascii")).hexdigest()[:24]
        # The account owns both ends of the lock, regardless of which UAC token creates it.
        sddl = f"D:P(A;;GA;;;{account.value})S:(ML;;NW;;;ME)"
        descriptor = c_void_p()
        if not make_descriptor(sddl, 1, byref(descriptor), None):
            raise WinError(get_last_error())
    finally:
        api.LocalFree(account)
    attributes = SecurityAttributes(sizeof(SecurityAttributes), descriptor, False)
    try:
        yield name, sid, attributes
    except BaseException:
        api.LocalFree(descriptor)
        raise
    else:
        # Reuse the security descriptor for subsequent mutexes in this process.
        atexit.register(api.LocalFree, descriptor)


def _windows_open_lock_namespace(api, name, sid, attributes, deadline):
    from ctypes import WinDLL, WinError, byref, c_ubyte, c_void_p, get_last_error, wintypes

    api.CreateBoundaryDescriptorW.argtypes = (wintypes.LPCWSTR, wintypes.ULONG)
    api.CreateBoundaryDescriptorW.restype = wintypes.HANDLE
    for function in (api.AddSIDToBoundaryDescriptor, api.AddIntegrityLabelToBoundaryDescriptor):
        function.argtypes = (wintypes.LPHANDLE, wintypes.LPVOID)
        function.restype = wintypes.BOOL
    api.DeleteBoundaryDescriptor.argtypes = (wintypes.HANDLE,)
    api.DeleteBoundaryDescriptor.restype = None
    api.CreatePrivateNamespaceW.argtypes = (wintypes.LPVOID, wintypes.LPVOID, wintypes.LPCWSTR)
    api.CreatePrivateNamespaceW.restype = wintypes.HANDLE
    api.OpenPrivateNamespaceW.argtypes = (wintypes.LPVOID, wintypes.LPCWSTR)
    api.OpenPrivateNamespaceW.restype = wintypes.HANDLE
    api.ClosePrivateNamespace.argtypes = (wintypes.HANDLE, wintypes.ULONG)
    api.ClosePrivateNamespace.restype = c_ubyte

    boundary = wintypes.HANDLE(api.CreateBoundaryDescriptorW(name, 0))
    if not boundary:
        raise WinError(get_last_error())
    try:
        if not api.AddSIDToBoundaryDescriptor(byref(boundary), sid):
            raise WinError(get_last_error())
        convert_sid = WinDLL("advapi32", use_last_error=True).ConvertStringSidToSidW
        convert_sid.argtypes = (wintypes.LPCWSTR, wintypes.LPVOID)
        convert_sid.restype = wintypes.BOOL
        medium = c_void_p()
        if not convert_sid("S-1-16-8192", byref(medium)):
            raise WinError(get_last_error())
        try:
            # Both standard and elevated tokens share a namespace that low-integrity callers cannot create.
            if not api.AddIntegrityLabelToBoundaryDescriptor(byref(boundary), medium):
                raise WinError(get_last_error())
        finally:
            api.LocalFree(medium)
        while True:
            handle = api.CreatePrivateNamespaceW(byref(attributes), boundary, name)
            if not handle and get_last_error() == 183:  # ERROR_ALREADY_EXISTS
                handle = api.OpenPrivateNamespaceW(boundary, name)
            if handle:
                atexit.register(api.ClosePrivateNamespace, handle, 0)
                return
            error = get_last_error()
            if error == 52:  # ERROR_DUP_NAME: another import already bound this alias in the process.
                return
            if error not in (2, 3):  # Another process closed the namespace before open.
                raise WinError(error)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError("Timed out opening the vault lock namespace")
            time.sleep(min(0.01, remaining))
    finally:
        api.DeleteBoundaryDescriptor(boundary)


def _windows_lock_namespace(api, deadline):
    global _WINDOWS_NAMESPACE
    with _WINDOWS_NAMESPACE_LOCK:
        if _WINDOWS_NAMESPACE is None:
            with _windows_lock_security(api) as (name, sid, attributes):
                _windows_open_lock_namespace(api, name, sid, attributes, deadline)
                _WINDOWS_NAMESPACE = name, attributes
        return _WINDOWS_NAMESPACE


def _windows_vault_identity(api, file_id, vault):
    from ctypes import WinError, byref, c_void_p, get_last_error, sizeof

    # Open the directory for metadata, sharing reads, writes and renames.
    handle = api.CreateFileW(str(vault), 0, 7, None, 3, 0x02000000, None)
    if handle == c_void_p(-1).value:
        raise WinError(get_last_error())
    try:
        # Keep one identity format across supported Python versions.
        if api.GetFileInformationByHandleEx(handle, 18, byref(file_id), sizeof(file_id)):
            serial = bytes(file_id.serial)
            if any(serial):
                return f"{file_id.volume:x}:{serial.hex()}"
        else:
            error = get_last_error()
            if error not in (1, 50, 87, 120):  # The filesystem does not provide FileIdInfo.
                raise WinError(error)
        return os.path.normcase(str(vault))
    finally:
        api.CloseHandle(handle)


@contextmanager
def _windows_vault_mutex(vault, deadline):
    from ctypes import WinError, byref, get_last_error
    from math import ceil

    api, file_id = _windows_api()
    identity = _windows_vault_identity(api, file_id(), vault)
    key = hashlib.sha256(identity.encode("utf-8")).hexdigest()
    name, attributes = _windows_lock_namespace(api, deadline)
    # SYNCHRONIZE | MUTEX_MODIFY_STATE. The namespace is private to the account SID.
    handle = api.CreateMutexExW(byref(attributes), f"{name}\\{key}", 0, 0x00100001)
    if not handle:
        raise WinError(get_last_error())
    try:
        milliseconds = min(0xfffffffe, max(0, ceil((deadline - time.monotonic()) * 1000)))
        result = api.WaitForSingleObject(handle, milliseconds)
        if result == 0x102:  # WAIT_TIMEOUT
            raise TimeoutError("Timed out acquiring the vault lock")
        if result not in (0, 0x80):  # WAIT_OBJECT_0, WAIT_ABANDONED
            raise WinError(get_last_error())
        try:
            yield lambda: identity == _windows_vault_identity(api, file_id(), vault)
        finally:
            if not api.ReleaseMutex(handle):
                raise WinError(get_last_error())
    finally:
        api.CloseHandle(handle)


@contextmanager
def _unix_vault_lock(vault, deadline):
    import fcntl

    fd = os.open(vault, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        _wait_for_lock(lambda: fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB), deadline, "the vault lock")
        yield lambda: os.path.samestat(os.fstat(fd), vault.stat(follow_symlinks=False))
    finally:
        os.close(fd)


@contextmanager
def vault_write_lock(vault: Path, *, timeout: float = 20.0):
    """Serialize local writers and snapshots independently of their profile roots."""
    deadline = time.monotonic() + timeout
    vault = vault.resolve(strict=True)
    if not stat.S_ISDIR(vault.stat().st_mode):
        raise NotADirectoryError(str(vault))
    shared = (_windows_vault_mutex(vault, deadline) if os.name == "nt"
              else _unix_vault_lock(vault, deadline))
    # An older writer can still participate if it uses this profile's legacy lock.
    with shared as vault_matches, file_lock(
        vault_lock_path(vault), timeout=max(0.0, deadline - time.monotonic())
    ):
        if not vault_matches():
            raise OSError(errno.ESTALE, "Vault directory changed while acquiring its lock", str(vault))
        yield
