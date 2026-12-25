"""Build a relocatable Linux or macOS desktop package from the locked source."""
from __future__ import annotations

import argparse
from base64 import b64decode
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import plistlib
import shutil
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory

from .release_manifest import ROOT, export, project_data


def digest(path: Path) -> str:
    fingerprint = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            fingerprint.update(block)
    return fingerprint.hexdigest()


def build(output: Path, python_home: Path, uv: str) -> None:
    mac = sys.platform == "darwin"
    machine = platform.machine().lower()
    arch = {"x86_64": "x64", "arm64": "arm64", "aarch64": "arm64"}.get(machine)
    if arch is None or (not mac and not sys.platform.startswith("linux")):
        raise ValueError("Build the desktop package on a supported Linux or macOS host.")
    _, version = project_data(ROOT)
    system = "macOS" if mac else "Linux"
    stem = f"CM1B-{version}-{system}-{arch}"
    asset = output / f"CM1B-{system}-{arch}{'.zip' if mac else '.tar.gz'}"
    if asset.exists():
        raise ValueError("Choose an output directory without a prior desktop bundle.")
    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="cm1b-desktop-build-", dir=output) as scratch:
        stage = Path(scratch)
        bundle = stage / ("CM1B.app" if mac else stem)
        resources = bundle / "Contents/Resources" if mac else bundle
        resources.mkdir(parents=True)
        app = resources / "app"
        export(ROOT, app)
        runtime = resources / "runtime"
        shutil.copytree(python_home, runtime, symlinks=True, ignore=shutil.ignore_patterns(
            "__pycache__", "site-packages", "*.pyc", "*.pyo", "test", "pip"))
        python = runtime / "bin/python3"
        if not python.is_file():
            raise ValueError("Use an Astral-managed CPython runtime with Tk.")
        for link in runtime.rglob("*"):
            if link.is_symlink() and not link.resolve(strict=True).is_relative_to(runtime):
                raise ValueError("The bundled Python has an external link.")
        env = {**os.environ, "UV_NO_CACHE": "1", "TMPDIR": str(stage)}
        requirements = stage / "requirements.txt"
        subprocess.run([uv, "--no-config", "export", "--locked", "--no-dev", "--no-emit-project", "--extra", "drive",
                        "--format", "requirements-txt", "--output-file", str(requirements)], cwd=ROOT,
                       env=env, stdout=subprocess.DEVNULL, check=True)
        packages = Path(subprocess.check_output([str(python), "-IB", "-c",
                         "import sysconfig; print(sysconfig.get_path('purelib'))"], text=True).strip()).resolve()
        if not packages.is_relative_to(runtime):
            raise ValueError("Python dependencies would be installed outside the bundle.")
        cmd = [uv, "--no-config", "pip", "sync", "--require-hashes", "--strict", "--python", str(python),
               "--target", str(packages), str(requirements)]
        if mac and arch == "x64":
            # Intel macOS may need the locked cryptography source distribution.
            # Link OpenSSL statically so the shipped runtime does not need Homebrew.
            env["OPENSSL_STATIC"] = "1"
        else:
            cmd.extend(("--only-binary", ":all:"))
        subprocess.run(cmd, cwd=stage, env=env, check=True)
        launcher = bundle / ("Contents/MacOS/CM1B" if mac else "CM1B")
        launcher.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", "-O2", str(ROOT / "tools/unix_launcher.c"),
                        "-o", str(launcher)], check=True)
        icon = b64decode((ROOT / "cm1b_install/desktop/assets/cm1b-app-icon.png.b64").read_bytes())
        if mac:
            # The app icon uses a verified square 512-pixel PNG from the package.
            icon_png = stage / "icon.png"
            icon_png.write_bytes(icon)
            scaled = stage / "icon512.png"
            subprocess.run(["sips", "-z", "512", "512", str(icon_png), "--out", str(scaled)],
                           stdout=subprocess.DEVNULL, check=True)
            import struct
            data = scaled.read_bytes()
            (resources / "CM1B.icns").write_bytes(struct.pack(">4sI4sI", b"icns", len(data) + 16,
                                                            b"ic09", len(data) + 8) + data)
            (bundle / "Contents/Info.plist").write_bytes(plistlib.dumps({
                "CFBundleIdentifier": "com.cm1b.desktop", "CFBundleExecutable": "CM1B",
                "CFBundleName": "CM1B", "CFBundleDisplayName": "CM1B",
                "CFBundlePackageType": "APPL", "CFBundleIconFile": "CM1B.icns",
                "CFBundleShortVersionString": version, "CFBundleVersion": version,
                "NSHumanReadableCopyright": "Copyright (c) canyrtcn",
                "NSHighResolutionCapable": True,
            }))
        else:
            (bundle / "CM1B.png").write_bytes(icon)
            install_sh = bundle / "install-desktop.sh"
            install_sh.write_text(
                "#!/usr/bin/env sh\nset -eu\n"
                'DIR="$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)"\n'
                'APPS="${XDG_DATA_HOME:-$HOME/.local/share}/applications"\n'
                'mkdir -p "$APPS"\n'
                'cat > "$APPS/cm1b.desktop" <<EOF\n'
                "[Desktop Entry]\nType=Application\nName=CM1B\n"
                "Comment=Cross Memory One Brain — Local Obsidian second brain for AI agents\n"
                'Exec="$DIR/CM1B"\nIcon=$DIR/CM1B.png\nTerminal=false\n'
                "Categories=Utility;Office;\nStartupWMClass=CM1B\nX-Vendor=canyrtcn\nEOF\n"
                'echo "Installed launcher to $APPS/cm1b.desktop"\n',
                encoding="utf-8",
            )
            install_sh.chmod(0o755)
            uninstall_sh = bundle / "uninstall-desktop.sh"
            uninstall_sh.write_text(
                "#!/usr/bin/env sh\nset -eu\n"
                'rm -f "${XDG_DATA_HOME:-$HOME/.local/share}/applications/cm1b.desktop"\n'
                'echo "Removed CM1B desktop launcher."\n',
                encoding="utf-8",
            )
            uninstall_sh.chmod(0o755)
        shutil.copyfile(app / "docs/launchers.md", resources / "START-HERE.md")
        subprocess.run([str(launcher), "--sandbox-smoke"], cwd=stage, env=env, timeout=45, check=True)
        archive = stage / asset.name
        if mac:
            subprocess.run(["ditto", "-c", "-k", "--keepParent", str(bundle), str(archive)], check=True)
        else:
            with tarfile.open(archive, "w:gz", compresslevel=5) as zipped:
                zipped.add(bundle, arcname=bundle.name)
        # Smoke test the extracted bytes, including executable modes.
        extracted = stage / "relocated package"
        extracted.mkdir()
        if mac:
            subprocess.run(["ditto", "-x", "-k", str(archive), str(extracted)], check=True)
        else:
            subprocess.run(["tar", "-xzf", str(archive), "-C", str(extracted)], check=True)
        subprocess.run([str(extracted / bundle.name / launcher.relative_to(bundle)), "--sandbox-smoke"],
                       cwd=extracted, env=env, timeout=45, check=True)
        archive.replace(asset)
    result = {"version": version, "platform": system, "architecture": arch, "asset": asset.name,
              "bytes": asset.stat().st_size, "sha256": digest(asset)}
    asset.with_name(asset.name + ".sha256").write_text(f"{result['sha256']}  {asset.name}\n", encoding="ascii")
    print(json.dumps(result))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python-home", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    uv = shutil.which("uv")
    output = args.output.resolve()
    if uv is None or output.is_relative_to(ROOT):
        parser.error("Use uv and an output directory outside the checkout.")
    build(output, args.python_home.resolve(strict=True), uv)


if __name__ == "__main__":
    main()
