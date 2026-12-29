"""Download stable CM1B releases and prepare a separate, verified installation."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
import ntpath
from pathlib import Path, PureWindowsPath
import platform
import re
import shutil
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
from time import monotonic, time
import unicodedata
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener
from uuid import uuid4
from zipfile import BadZipFile, ZipFile

from payload.scripts.osb_platform import file_lock
from payload.scripts.review_queue import ReviewError, filesafe, private_directory, read_private, replace_private
from tools.release_manifest import ROOT, check_manifest, metadata_paths, project_data

REPO = "canyrtcn/cross-memory-one-brain"
RELEASES = f"https://github.com/{REPO}/releases"
API = f"https://api.github.com/repos/{REPO}/releases/latest"
SOURCE = "CM1B-Source.zip"
WINDOWS = "CM1B-Windows-x64.zip"
WINDOWS_SETUP = "CM1B-Setup-x64.exe"
LINUX = "CM1B-Linux-x64.tar.gz"
MACOS_ARM64 = "CM1B-macOS-arm64.zip"
MACOS_X64 = "CM1B-macOS-x64.zip"
PORTABLE_ASSETS = (WINDOWS, LINUX, MACOS_ARM64, MACOS_X64)
ALL_ASSETS = (WINDOWS_SETUP, *PORTABLE_ASSETS, SOURCE)
ASSET_HOSTS = {"release-assets.githubusercontent.com", "objects.githubusercontent.com"}
ONE_DAY = 24 * 60 * 60
MAX_METADATA = 1024 * 1024
MAX_DOWNLOAD = 256 * 1024 * 1024
MAX_UNPACKED = 768 * 1024 * 1024
MAX_MEMBERS = 16_000
VERSION = re.compile(r"(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})\.(0|[1-9][0-9]{0,5})")
HASH = re.compile(r"[0-9a-f]{64}")
BAD_NAME = re.compile(r'[\\:*?"<>|\x00-\x1f]')


def reserved_name(name: str) -> bool:
    if hasattr(ntpath, "isreserved"):
        return ntpath.isreserved(name)
    return PureWindowsPath(name).is_reserved()


class UpdateError(RuntimeError):
    """A short message suitable for the Updates screen."""


def version_key(version: str) -> tuple[int, ...]:
    match = VERSION.fullmatch(version)
    if match is None:
        raise ValueError("Expected a stable release version.")
    return tuple(map(int, match.groups()))


@dataclass(frozen=True)
class Asset:
    name: str
    size: int
    digest: str

    def url(self, version: str) -> str:
        return f"{RELEASES}/download/v{version}/{self.name}"


@dataclass(frozen=True)
class Release:
    version: str
    asset: Asset | None

    @property
    def notes(self) -> str:
        return f"{RELEASES}/tag/v{self.version}"


@dataclass(frozen=True)
class Prepared:
    release: Release
    folder: Path
    launch: Path
    command: tuple[str, ...]
    launch_hash: str
    source_hash: str
    runtime_hash: str


def is_windows_setup_install(running: Path) -> bool:
    """Detect whether CM1B is running from an Inno Setup installation folder."""
    # A versioned installation has one uninstaller above versions/<build>/.
    package = running.parent
    if (package.parent.name == "versions" and (package / "CM1B.exe").is_file()
            and (package.parent.parent / "unins000.exe").is_file()):
        return True
    for base in running.parents[:3]:
        if (base / "CM1B.exe").is_file() and (base / "unins000.exe").is_file():
            return True
    return False


def install_kind(running: Path, platform_name: str = sys.platform) -> str:
    """Identify how CM1B was installed (inno, deb, translocated, mounted_dmg, or portable)."""
    if platform_name == sys.platform:
        try:
            running = running.resolve()
        except OSError:
            pass
    if platform_name == "win32" and is_windows_setup_install(running):
        return "inno"
    if platform_name == "darwin":
        if "AppTranslocation" in running.parts:
            return "translocated"
        if running.as_posix().startswith("/Volumes/"):
            # On live macOS, distinguish read-only DMG mounts from writable external SSDs.
            if sys.platform != "darwin" or not os.access(running.parent, os.W_OK):
                return "mounted_dmg"
    allowed = {"linux": {"deb"}}.get(platform_name, set())
    for base in running.parents[:4]:
        marker = base / "install_kind.json"
        if marker.is_file():
            try:
                data = json.loads(marker.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                break
            kind = str(data.get("kind") or "").strip().lower() if isinstance(data, dict) else ""
            if kind in allowed:
                return kind
            break
    return "portable"


def select_release(
    data: dict,
    current: str,
    platform_name: str,
    machine: str,
    *,
    windows_setup: bool = False,
) -> Release | None:
    tag = data.get("tag_name")
    if data.get("draft") is not False or data.get("prerelease") is not False or not isinstance(tag, str):
        return None
    if not tag.startswith("v") or VERSION.fullmatch(tag[1:]) is None:
        return None
    version = tag[1:]
    if version_key(version) <= version_key(current):
        return None
    arch = machine.lower()
    if platform_name == "win32" and arch in ("amd64", "x86_64"):
        names = (WINDOWS_SETUP, WINDOWS, SOURCE) if windows_setup else (WINDOWS, SOURCE)
    elif platform_name.startswith("linux") and arch in ("amd64", "x86_64"):
        names = (LINUX, SOURCE)
    elif platform_name == "darwin" and arch in ("arm64", "aarch64"):
        names = (MACOS_ARM64, SOURCE)
    elif platform_name == "darwin" and arch in ("x86_64", "amd64"):
        names = (MACOS_X64, SOURCE)
    else:
        names = (SOURCE,)
    assets = data.get("assets")
    for name in names:
        rows = [row for row in assets if isinstance(row, dict) and row.get("name") == name] if isinstance(assets, list) else []
        if len(rows) != 1:
            continue
        row, = rows
        size, fingerprint = row.get("size"), row.get("digest")
        if (row.get("state") == "uploaded" and row.get("browser_download_url") == f"{RELEASES}/download/{tag}/{name}"
                and type(size) is int and 0 < size <= MAX_DOWNLOAD and isinstance(fingerprint, str)
                and fingerprint.startswith("sha256:") and HASH.fullmatch(fingerprint[7:])):
            return Release(version, Asset(name, size, fingerprint[7:]))
    return Release(version, None)


def https_host(url: str) -> str:
    try:
        value = urlsplit(url)
        if value.scheme == "https" and value.port in (None, 443) and not value.username and not value.password:
            return value.hostname or ""
    except ValueError:
        pass
    return ""


class AssetRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if https_host(newurl) not in ASSET_HOSTS:
            raise UpdateError("The release download redirected outside GitHub.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def latest() -> dict:
    with build_opener(AssetRedirect()).open(Request(API, headers={
        "Accept": "application/vnd.github+json", "User-Agent": "CM1B desktop updates",
    }), timeout=8) as response:
        if response.geturl() != API:
            raise UpdateError("GitHub returned an unexpected release URL.")
        raw = bytearray()
        started = monotonic()
        while block := response.read1(65536):
            raw.extend(block)
            if len(raw) > MAX_METADATA or monotonic() - started > 15:
                raise UpdateError("GitHub's release response exceeded its time or size limit.")
    data = json.loads(raw)
    if (not isinstance(data, dict) or not isinstance(data.get("tag_name"), str)
            or not isinstance(data.get("assets"), list) or type(data.get("draft")) is not bool
            or type(data.get("prerelease")) is not bool):
        raise UpdateError("GitHub returned invalid release information.")
    return data


def download(release: Release, path: Path) -> None:
    asset = release.asset
    url = asset.url(release.version)
    started, size, fingerprint = monotonic(), 0, sha256()
    with build_opener(AssetRedirect()).open(Request(url, headers={
        "Accept": "application/octet-stream", "User-Agent": "CM1B desktop updates",
    }), timeout=12) as response, path.open("xb") as target:
        if response.geturl() != url and https_host(response.geturl()) not in ASSET_HOSTS:
            raise UpdateError("The release download redirected outside GitHub.")
        while True:
            if monotonic() - started > 180:
                raise UpdateError("The release download timed out. Try again.")
            block = response.read1(1024 * 1024)
            if not block:
                break
            size += len(block)
            if size > asset.size:
                raise UpdateError("The release download exceeded its published size.")
            fingerprint.update(block)
            target.write(block)
    if size != asset.size or fingerprint.hexdigest() != asset.digest:
        raise UpdateError("The release download failed SHA-256 verification.")


def zip_parts(name: str) -> tuple[str, ...]:
    parts = tuple(name.removesuffix("/").split("/"))
    if (len(parts) > 35 or len(name) > 235 or any(
            not part or part in (".", "..") or part.endswith((".", " ")) or len(part) > 145
            or BAD_NAME.search(part) or reserved_name(part) for part in parts)):
        raise UpdateError("The release archive contains an unsafe path.")
    return parts


def _unpack_tar(archive: Path, target: Path, prefix: str) -> None:
    nodes, members, symlinks, total = {}, [], [], 0
    try:
        bundle = tarfile.open(archive, "r:gz")
    except (tarfile.TarError, OSError):
        raise UpdateError("The release archive could not be opened.") from None
    with bundle:
        entries = bundle.getmembers()
        if not entries or len(entries) > MAX_MEMBERS:
            raise UpdateError("The release archive has an unexpected file count.")
        for info in entries:
            raw_name = info.name.lstrip("./") if info.name.startswith("./") else info.name
            if not raw_name or raw_name.startswith("/"):
                raise UpdateError("The release archive contains an unsafe path.")
            parts = zip_parts(raw_name)
            directory = info.isdir()
            if parts[0] != prefix or (len(parts) == 1 and not directory):
                raise UpdateError("The release archive contains an unexpected file or link.")
            if not (info.isdir() or info.isfile() or info.issym()):
                raise UpdateError("The release archive contains an unexpected file or link.")
            for depth in range(1, len(parts) + 1):
                path = parts[:depth]
                key = tuple(unicodedata.normalize("NFC", part).casefold() for part in path)
                is_dir = depth < len(parts) or directory
                previous = nodes.setdefault(key, (path, is_dir))
                if previous != (path, is_dir):
                    raise UpdateError("The release archive contains conflicting file names.")
            if directory:
                continue
            if info.issym():
                link_target = info.linkname
                if not link_target or link_target.startswith("/") or BAD_NAME.search(link_target):
                    raise UpdateError("The release archive contains an unsafe link.")
                symlinks.append((parts[1:], link_target))
                continue
            total += info.size
            members.append((parts[1:], info))
        if len({parts for parts, _ in members}) != len(members):
            raise UpdateError("The release archive contains duplicate files.")
        if total > MAX_UNPACKED or total + 16 * 1024 * 1024 > shutil.disk_usage(target.parent).free:
            raise UpdateError("There is insufficient space to unpack the release safely.")
        target.mkdir()
        resolved_target = target.resolve()
        for parts, info in members:
            path = target.joinpath(*parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            extracted = bundle.extractfile(info)
            if extracted is None:
                raise UpdateError("The release archive contains an unreadable file.")
            with extracted, path.open("xb") as stream:
                shutil.copyfileobj(extracted, stream, length=1024 * 1024)
            if os.name == "posix" and (info.mode & 0o111):
                path.chmod(0o755)
        for parts, link_target in symlinks:
            path = target.joinpath(*parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            resolved_dest = (path.parent / link_target).resolve()
            if not resolved_dest.is_relative_to(resolved_target):
                raise UpdateError("The release archive contains an unsafe link.")
            os.symlink(link_target, path)


def unpack(archive: Path, target: Path, release: Release) -> None:
    asset_name = release.asset.name
    if asset_name == LINUX:
        _unpack_tar(archive, target, f"CM1B-{release.version}-Linux-x64")
        return
    if asset_name == WINDOWS:
        prefix = f"CM1B-{release.version}-Windows-x64"
    elif asset_name in (MACOS_ARM64, MACOS_X64):
        prefix = "CM1B.app"
    else:
        prefix = f"CM1B-{release.version}-Source"
    allow_internal_symlinks = asset_name in (MACOS_ARM64, MACOS_X64)
    nodes, members, symlinks, total = {}, [], [], 0
    with ZipFile(archive) as bundle:
        entries = bundle.infolist()
        if not entries or len(entries) > MAX_MEMBERS:
            raise UpdateError("The release archive has an unexpected file count.")
        for info in entries:
            parts = zip_parts(info.orig_filename)
            directory = info.is_dir()
            file_type = stat.S_IFMT(info.external_attr >> 16)
            is_symlink = file_type == stat.S_IFLNK
            if (info.orig_filename != info.filename or parts[0] != prefix or
                    (len(parts) == 1 and not directory) or info.flag_bits & 1 or info.external_attr & 0x400):
                raise UpdateError("The release archive contains an unexpected file or link.")
            if is_symlink:
                if not allow_internal_symlinks:
                    raise UpdateError("The release archive contains an unexpected file or link.")
            elif file_type not in (0, stat.S_IFDIR if directory else stat.S_IFREG):
                raise UpdateError("The release archive contains an unexpected file or link.")
            for depth in range(1, len(parts) + 1):
                path = parts[:depth]
                key = tuple(unicodedata.normalize("NFC", part).casefold() for part in path)
                is_dir = depth < len(parts) or directory
                previous = nodes.setdefault(key, (path, is_dir))
                if previous != (path, is_dir):
                    raise UpdateError("The release archive contains conflicting file names.")
            if directory:
                continue
            if is_symlink:
                link_target = bundle.read(info).decode("utf-8", errors="strict")
                if not link_target or link_target.startswith("/") or BAD_NAME.search(link_target):
                    raise UpdateError("The release archive contains an unsafe link.")
                symlinks.append((parts[1:], link_target))
                continue
            total += info.file_size
            members.append((parts[1:], info))
        if len({parts for parts, _ in members}) != len(members):
            raise UpdateError("The release archive contains duplicate files.")
        if total > MAX_UNPACKED or total + 16 * 1024 * 1024 > shutil.disk_usage(target.parent).free:
            raise UpdateError("There is insufficient space to unpack the release safely.")
        target.mkdir()
        resolved_target = target.resolve()
        for parts, info in members:
            path = target.joinpath(*parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            with bundle.open(info) as content, path.open("xb") as stream:
                shutil.copyfileobj(content, stream, length=1024 * 1024)
            if os.name == "posix" and ((info.external_attr >> 16) & 0o111):
                path.chmod(0o755)
        for parts, link_target in symlinks:
            path = target.joinpath(*parts)
            path.parent.mkdir(parents=True, exist_ok=True)
            resolved_dest = (path.parent / link_target).resolve()
            if not resolved_dest.is_relative_to(resolved_target):
                raise UpdateError("The release archive contains an unsafe link.")
            os.symlink(link_target, path)


def file_hash(path: Path) -> str:
    fingerprint = sha256()
    with filesafe(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            fingerprint.update(block)
    return fingerprint.hexdigest()


def source_root(folder: Path, release: Release) -> Path:
    if release.asset.name in (MACOS_ARM64, MACOS_X64):
        return folder / "Contents/Resources/app"
    if release.asset.name in (WINDOWS, LINUX):
        return folder / "app"
    return folder


def verify_tree(folder: Path, release: Release) -> str:
    app = filesafe(source_root(folder, release))
    manifest = check_manifest(app)
    if manifest["name"] != "cross-memory-one-brain" or manifest["version"] != release.version:
        raise UpdateError("The downloaded package does not match the release version.")
    _, manifest_path = metadata_paths(app)
    paths = {path.relative_to(app).as_posix() for path in app.rglob("*") if path.is_file()
             and (release.asset.name in PORTABLE_ASSETS or not path.is_relative_to(app / ".venv"))}
    if paths != {*manifest["files"], manifest_path}:
        raise UpdateError("The release contains files outside its source manifest.")
    return file_hash(app / manifest_path)


def runtime_environment(folder: Path) -> dict[str, str]:
    env = {key: value for key, value in os.environ.items()
           if not key.upper().startswith(("UV_", "PYTHON")) and key.upper() not in {"VIRTUAL_ENV", "CONDA_PREFIX"}}
    env.update(UV_NO_CACHE="1", UV_PYTHON_DOWNLOADS="never", UV_PROJECT_ENVIRONMENT=str(folder / ".venv"),
               PYTHONDONTWRITEBYTECODE="1")
    return env


def launched_by_updater(state: Path, env: dict[str, str], source: Path = ROOT) -> bool:
    """Recognize even 1.32.0's side-by-side launch, without changing normal double clicks."""
    project = env.get("UV_PROJECT_ENVIRONMENT")
    if not project:
        return False
    folder = Path(project).parent
    return (Path(project).name == ".venv" and folder.parent == state / "updates/releases"
            and source in (folder, folder / "app", folder / "Contents/Resources/app"))


def run_setup(command: list[str], folder: Path, env: dict[str, str], message: str, *, timeout: int = 180) -> None:
    try:
        subprocess.run(command, cwd=folder, env=env, check=True, stdin=subprocess.DEVNULL,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=timeout,
                       creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
    except (OSError, subprocess.SubprocessError):
        raise UpdateError(message) from None


def launch_paths(folder: Path, release: Release, platform_name: str) -> tuple[Path, Path]:
    if release.asset.name == WINDOWS:
        return folder / "runtime/python.exe", folder / "CM1B.exe"
    if release.asset.name == LINUX:
        return folder / "runtime/bin/python3", folder / "CM1B"
    if release.asset.name in (MACOS_ARM64, MACOS_X64):
        return folder / "Contents/Resources/runtime/bin/python3", folder / "Contents/MacOS/CM1B"
    virtual = folder / ".venv"
    python = virtual / ("Scripts/python.exe" if platform_name == "win32" else "bin/python")
    return python, python


def prepare_runtime(folder: Path, release: Release, platform_name: str, machine: str) -> None:
    env = runtime_environment(folder)
    python, launch = launch_paths(folder, release, platform_name)
    if release.asset.name == SOURCE:
        uv = shutil.which("uv")
        if not uv:
            raise UpdateError("Install uv to prepare release updates for this platform.")
        arguments = [uv, "--no-config", "sync", "--locked", "--no-dev", "--extra", "drive",
                     "--python", str(Path(sys._base_executable).resolve(strict=True))]
        intel_mac = platform_name == "darwin" and machine.lower() in ("x86_64", "amd64")
        if intel_mac:
            arguments += ["--no-binary-package", "cryptography"]
            if not env.get("OPENSSL_DIR"):
                brew = shutil.which("brew")
                if brew is not None:
                    result = subprocess.run([brew, "--prefix", "openssl@3"], cwd=folder, text=True,
                                            capture_output=True, timeout=8, check=False)
                    if result.returncode == 0 and (Path(result.stdout.strip()) / "include/openssl/ssl.h").is_file():
                        env["OPENSSL_DIR"] = result.stdout.strip()
            if not env.get("OPENSSL_DIR"):
                raise UpdateError("Install the Intel macOS build prerequisites in the platform guide.")
        run_setup(arguments, folder, env, "The locked Python environment could not be prepared. Check the platform guide.",
                  timeout=900 if intel_mac else 300)
    if not python.is_file() or not launch.is_file():
        raise UpdateError("The release runtime is incomplete.")
    run_setup([str(python), "-EsB", "-c", "import tkinter, mcp, ruamel.yaml, tomlkit; "
               "root = tkinter.Tk(); root.withdraw(); root.destroy()"],
              source_root(folder, release), env, "The prepared release could not start its Python runtime.", timeout=30)


def runtime_hash(folder: Path, release: Release, platform_name: str) -> str:
    if release.asset.name == SOURCE:
        python, _ = launch_paths(folder, release, platform_name)
        virtual = filesafe(folder / ".venv")
        file_hash(virtual / "pyvenv.cfg")
        base_python = Path(sys._base_executable).resolve(strict=True)
        fingerprint = sha256()
        for path in sorted(virtual.rglob("*")):
            info = path.lstat()
            relative = path.relative_to(virtual).as_posix()
            if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
                destination = path.resolve(strict=True)
                if destination.is_relative_to(virtual):
                    stamp = ["internal-link", destination.relative_to(virtual).as_posix()]
                elif path.parent == python.parent and destination == base_python:
                    stamp = ["python-link", file_hash(base_python)]
                else:
                    raise UpdateError("The prepared Python environment has an unexpected link.")
            elif stat.S_ISREG(info.st_mode):
                stamp = ["file", file_hash(path)]
            elif stat.S_ISDIR(info.st_mode):
                continue
            else:
                raise UpdateError("The prepared Python environment has an unexpected entry.")
            fingerprint.update((json.dumps([relative, *stamp]) + "\n").encode())
        return fingerprint.hexdigest()
    runtime = filesafe(
        folder / "Contents/Resources/runtime"
        if release.asset.name in (MACOS_ARM64, MACOS_X64)
        else folder / "runtime"
    )
    fingerprint = sha256()
    for path in sorted(runtime.rglob("*")):
        info = path.lstat()
        rel = path.relative_to(runtime).as_posix()
        if stat.S_ISLNK(info.st_mode):
            dest = path.resolve(strict=True)
            if not dest.is_relative_to(runtime):
                raise UpdateError("The prepared Python environment has an unexpected link.")
            fingerprint.update(f"link {dest.relative_to(runtime).as_posix()} {rel}\n".encode())
        elif stat.S_ISREG(info.st_mode):
            fingerprint.update(f"{file_hash(path)} {rel}\n".encode())
    return fingerprint.hexdigest()


class Updater:
    def __init__(self, state: Path, platform_name: str, *, machine: str | None = None, running: Path = ROOT):
        self.state = state / "updates"
        self.running = running
        self.current = project_data(running)[1]
        self.platform = platform_name
        self.machine = machine or platform.machine()
        self.install_kind = install_kind(running, platform_name)
        self.windows_setup = self.install_kind == "inno"

    def settings(self) -> dict:
        try:
            data = json.loads(read_private(self.state / "settings.json") or b"{}")
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError, ReviewError):
            return {}

    def automatic(self) -> bool:
        return self.settings().get("automatic") is True

    def configure(self, automatic: bool) -> None:
        root = private_directory(self.state)
        with file_lock(filesafe(root / "check.lock"), timeout=2):
            self.save_settings({**self.settings(), "automatic": automatic})

    def save_settings(self, data: dict) -> None:
        replace_private(self.state / "settings.json", (json.dumps(data) + "\n").encode())

    def check(self, *, manual=False) -> tuple[Release | None, int]:
        if not manual and not self.state.exists():
            return None, 0
        root = private_directory(self.state)
        with file_lock(filesafe(root / "check.lock"), timeout=2):
            settings = self.settings()
            cached = settings.get("release")
            checked_at = settings.get("checked_at")
            last_attempt = settings.get("attempted_at")
            since = checked_at if type(checked_at) is int else 0
            attempt = last_attempt if type(last_attempt) is int else 0
            now = int(time())
            if not manual and (settings.get("automatic") is not True or 0 <= now - attempt < ONE_DAY):
                return (self.release(cached) if isinstance(cached, dict) else None), since
            try:
                data = latest()
            except (OSError, ValueError, UpdateError, RecursionError):
                self.save_settings({**settings, "attempted_at": now})
                raise UpdateError("Could not reach GitHub to check for updates. Try again later.") from None
            # Store only public release fields used by the platform selector.
            fields = ("name", "browser_download_url", "size", "state", "digest")
            entries = data.get("assets")
            data = {"tag_name": data.get("tag_name"), "draft": data.get("draft"), "prerelease": data.get("prerelease"),
                    "assets": [{field: item.get(field) for field in fields} for item in entries
                               if isinstance(item, dict) and item.get("name") in ALL_ASSETS]
                    if isinstance(entries, list) else []}
            self.save_settings({**settings, "checked_at": now, "attempted_at": now, "release": data})
            return self.release(data), now

    def release(self, data: dict) -> Release | None:
        return select_release(data, self.current, self.platform, self.machine, windows_setup=self.windows_setup)

    def prepare(self, offered: Release) -> Prepared:
        try:
            return self._prepare(offered)
        except UpdateError:
            raise
        except (OSError, ValueError, LookupError, TypeError, subprocess.SubprocessError, BadZipFile, ReviewError):
            raise UpdateError("The update could not be prepared. Open the release notes or try again.") from None

    def _prepare(self, offered: Release) -> Prepared:
        if self.install_kind == "translocated":
            raise UpdateError("Move CM1B.app into /Applications before preparing an update.")
        if self.install_kind == "mounted_dmg":
            raise UpdateError("Drag CM1B.app from the mounted disk image into /Applications before updating.")
        if self.install_kind == "deb":
            deb_arch = "arm64" if self.machine.lower() in ("arm64", "aarch64") else "x64"
            raise UpdateError(
                f"CM1B is installed via .deb package. Download CM1B-Linux-{deb_arch}.deb from Releases "
                f"and run: sudo apt install ./CM1B-Linux-{deb_arch}.deb"
            )
        if offered.asset is None or self.release(latest()) != offered:
            raise UpdateError("The release changed. Check for updates again.")
        root = private_directory(self.state / "releases")
        prefix = f"v{offered.version}-{offered.asset.digest[:12]}"
        record_path = filesafe(root / f"{prefix}.json")
        with file_lock(filesafe(root / "prepare.lock"), timeout=2):
            try:
                record = json.loads(read_private(record_path) or b"null")
            except (ValueError, ReviewError):
                record = None
            if isinstance(record, dict) and record.get("asset_sha256") == offered.asset.digest:
                name = record.get("folder")
                if isinstance(name, str) and re.fullmatch(re.escape(prefix) + r"-[0-9a-f]{8}", name):
                    try:
                        existing = self.prepared(offered, filesafe(root / name), record.get("source_hash", ""))
                        if (existing.launch_hash == record.get("launch_hash")
                                and existing.runtime_hash == record.get("runtime_hash")):
                            return existing
                    except (OSError, ValueError, LookupError, ReviewError, UpdateError):
                        pass
            if offered.asset.size + 16 * 1024 * 1024 > shutil.disk_usage(root).free:
                raise UpdateError("There is insufficient space to download the release.")
            folder = filesafe(root / f"{prefix}-{uuid4().hex[:8]}")
            installed = False
            try:
                with TemporaryDirectory(prefix=".cm1b-", dir=root) as work:
                    slot = Path(work)
                    if offered.asset.name == WINDOWS_SETUP:
                        installer = slot / WINDOWS_SETUP
                        download(offered, installer)
                        with installer.open("rb") as stream:
                            if stream.read(2) != b"MZ":
                                raise UpdateError("The downloaded installer is not a valid Windows executable.")
                        package = slot / "package"
                        package.mkdir()
                        installer.rename(package / WINDOWS_SETUP)
                        source_hash = offered.asset.digest
                        package.rename(folder)
                        installed = True
                    else:
                        archive_name = "update.tar.gz" if offered.asset.name == LINUX else "update.zip"
                        download(offered, slot / archive_name)
                        unpack(slot / archive_name, slot / "package", offered)
                        source_hash = verify_tree(slot / "package", offered)
                        (slot / "package").rename(folder)
                        installed = True
                if offered.asset.name != WINDOWS_SETUP:
                    prepare_runtime(folder, offered, self.platform, self.machine)
                prepared = self.prepared(offered, folder, source_hash)
                record = {"folder": folder.name, "asset_sha256": offered.asset.digest, "source_hash": source_hash,
                          "launch_hash": prepared.launch_hash, "runtime_hash": prepared.runtime_hash}
                replace_private(record_path, (json.dumps(record) + "\n").encode())
                return prepared
            except BaseException:
                if installed:
                    shutil.rmtree(filesafe(folder))
                raise

    def prepared(self, release: Release, folder: Path, source_hash: str) -> Prepared:
        if release.asset.name == WINDOWS_SETUP:
            installer = filesafe(folder / WINDOWS_SETUP)
            if not installer.is_file():
                raise UpdateError("The prepared installer is missing. Check the release again.")
            digest = file_hash(installer.resolve(strict=True))
            if digest != release.asset.digest or digest != source_hash:
                raise UpdateError("The prepared update changed. Check the release again.")
            return Prepared(release, folder, installer, (str(installer),), digest, source_hash, "")
        if verify_tree(folder, release) != source_hash:
            raise UpdateError("The prepared update changed. Check the release again.")
        python, launch = launch_paths(folder, release, self.platform)
        cmd = (str(launch),) if release.asset.name in PORTABLE_ASSETS else (
            str(python), "-EsB", "-m", "cm1b_install.desktop")
        return Prepared(release, folder, launch, cmd, file_hash(launch.resolve(strict=True)), source_hash,
                        runtime_hash(folder, release, self.platform))

    def open(self, prepared: Prepared) -> None:
        try:
            if self.release(latest()) != prepared.release:
                raise UpdateError("The release changed. Check for updates again.")
            if (filesafe(prepared.folder).parent != filesafe(self.state / "releases")
                    or self.prepared(prepared.release, prepared.folder, prepared.source_hash) != prepared):
                raise UpdateError("The prepared update changed. Check the release again.")
            is_win_setup = prepared.release.asset.name == WINDOWS_SETUP
            cwd = prepared.folder if is_win_setup else source_root(prepared.folder, prepared.release)
            launch_env = None if is_win_setup else runtime_environment(prepared.folder)
            subprocess.Popen(prepared.command, cwd=cwd, env=launch_env, stdin=subprocess.DEVNULL)
        except (OSError, ValueError, LookupError, ReviewError):
            raise UpdateError("The prepared update could not open.") from None
