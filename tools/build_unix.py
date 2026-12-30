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
import stat
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import time
from urllib.request import urlopen
from zipfile import ZipFile

from .release_manifest import ROOT, export, project_data
from .verify_update import verify_portable


def copy_runtime(source: Path, target: Path, *, linux: bool) -> None:
    ignore = shutil.ignore_patterns("__pycache__", "site-packages", "*.pyc", "*.pyo", "test", "pip")

    def exclude(directory, names):
        skipped = ignore(directory, names)
        # Linux terminfo aliases such as 2621A and 2621a collide in older
        # updaters. Use the system terminal database and keep path checks strict.
        if linux and Path(directory) == source / "share":
            skipped.add("terminfo")
        return skipped

    shutil.copytree(source, target, symlinks=True, ignore=exclude)


def digest(path: Path) -> str:
    fingerprint = sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            fingerprint.update(block)
    return fingerprint.hexdigest()


def _linux_tk(runtime: Path, stage: Path) -> None:
    """Build Xft into the staged Tk only. Keep the interpreter and its matching Tcl intact."""
    library = runtime / "lib/libtcl9tk9.0.so"
    if not library.is_file() or b"libXft.so" in library.read_bytes():
        return  # Other runtimes still have to pass the relocated font tests.
    patch = subprocess.check_output([str(runtime / "bin/python3"), "-IB", "-c",
                                     "import tkinter; print(tkinter.Tcl().eval('info patchlevel'))"],
                                    text=True).strip()
    if patch != "9.0.4":
        raise ValueError(f"Review the pinned Tk sources for Tcl {patch} before packaging.")

    # The managed X11 build uses bitmap fonts, even when libXft is installed.
    # Build just the Tcl stub archive and the matching shared Tk library.
    sources = {
        "tcl": "fa2eb37e131e52bc8421d069f6ba755c81955b6bb8c42a2576369f0100c75c10",
        "tk": "ab9bd89fcff2e1248b7a9c097035f817fa0725285028c95686fdb92db65bc148",
    }
    with TemporaryDirectory(prefix="cm1b-tk-") as scratch:
        work = Path(scratch)
        for name, expected in sources.items():
            archive = stage / f"{name}.tar.gz"
            url = f"https://codeload.github.com/tcltk/{name}/tar.gz/refs/tags/core-9-0-4"
            with urlopen(url, timeout=60) as response, archive.open("xb") as output:
                shutil.copyfileobj(response, output)
            if digest(archive) != expected:
                raise ValueError(f"Unexpected {name} source digest.")
            src = work / name
            src.mkdir()
            subprocess.run(["tar", "-xzf", str(archive), "--strip-components=1", "--no-same-owner"],
                           cwd=src, check=True)
            flags = ["./configure", "--disable-zipfs", "--disable-rpath"]
            if name == "tk":
                flags.extend(("--enable-xft", f"--with-tcl={work}/tcl/unix"))
            subprocess.run(flags, cwd=src / "unix", check=True)
            target = "libtclstub.a" if name == "tcl" else library.name
            subprocess.run(["make", "-s", "-j2", target], cwd=src / "unix", check=True)
        shutil.copy2(work / "tk/unix" / library.name, library)


def _sign_macos_bundle(bundle: Path) -> None:
    """Strip extended attributes, ad-hoc sign nested Mach-O binaries inside-out, and strictly verify."""
    codesign = shutil.which("codesign")
    if not codesign:
        raise ValueError("codesign is required to build and seal CM1B.app on macOS.")
    if shutil.which("xattr"):
        subprocess.run(["xattr", "-cr", str(bundle)], check=True)
    # Sign nested Mach-O binaries (.so, .dylib, bundled Python executables) inside-out first.
    macho_magics = (b"\xcf\xfa\xed\xfe", b"\xce\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xfe\xed\xfa\xce",
                    b"\xca\xfe\xba\xbe", b"\xbe\xba\xfe\xca")
    nested: list[Path] = []
    for path in sorted(bundle.rglob("*"), key=lambda p: len(p.parts), reverse=True):
        if path.is_symlink() or not path.is_file():
            continue
        if path == bundle / "Contents/MacOS/CM1B":
            continue
        try:
            with path.open("rb") as fh:
                head = fh.read(4)
        except OSError:
            continue
        if head in macho_magics:
            nested.append(path)
    for binary in nested:
        mode = binary.stat().st_mode
        if not (mode & stat.S_IWUSR):
            binary.chmod(mode | stat.S_IWUSR)
        subprocess.run([codesign, "--force", "-s", "-", str(binary)], check=True)
    subprocess.run([codesign, "--force", "-s", "-", str(bundle / "Contents/MacOS/CM1B")], check=True)
    subprocess.run([codesign, "--force", "-s", "-", str(bundle)], check=True)
    subprocess.run([codesign, "--verify", "--deep", "--strict", str(bundle)], check=True)


def _build_macos_dmg(bundle: Path, start_here: Path, output: Path, version: str, arch: str,
                     stage: Path, env: dict[str, str]) -> dict:
    """Create, verify, and smoke-test a drag-to-Applications macOS .dmg installer."""
    dmg = output / f"CM1B-macOS-{arch}.dmg"
    dmg_stage = stage / "dmg-root"
    dmg_stage.mkdir()
    shutil.copytree(bundle, dmg_stage / "CM1B.app", symlinks=True)
    os.symlink("/Applications", dmg_stage / "Applications")
    shutil.copyfile(start_here, dmg_stage / "START-HERE.md")
    staged_dmg = stage / dmg.name
    # Retry transient 'Resource busy' failures that occur on macOS CI runners.
    for attempt in range(3):
        try:
            subprocess.run(
                ["hdiutil", "create", "-volname", f"CM1B {version}", "-srcfolder", str(dmg_stage),
                 "-ov", "-format", "UDZO", str(staged_dmg)],
                check=True,
            )
            break
        except subprocess.CalledProcessError:
            if attempt == 2:
                raise
            time.sleep(3 * (attempt + 1))
    subprocess.run(["hdiutil", "verify", str(staged_dmg)], check=True)
    attach_plist = subprocess.check_output(
        ["hdiutil", "attach", "-nobrowse", "-readonly", "-plist", str(staged_dmg)]
    )
    xml_at = attach_plist.find(b"<?xml")
    if xml_at != -1:
        attach_plist = attach_plist[xml_at:]
    attached = plistlib.loads(attach_plist)
    mount_point = next(
        (Path(ent["mount-point"]) for ent in attached.get("system-entities", []) if ent.get("mount-point")),
        None,
    )
    if mount_point is None:
        raise ValueError("Could not locate mounted DMG volume for verification.")
    try:
        mounted_app = mount_point / "CM1B.app"
        subprocess.run(["codesign", "--verify", "--deep", "--strict", str(mounted_app)], check=True)
        subprocess.run([str(mounted_app / "Contents/MacOS/CM1B"), "--sandbox-smoke"],
                       cwd=stage, env=env, timeout=45, check=True)
    finally:
        subprocess.run(["hdiutil", "detach", str(mount_point), "-force"], check=False)
    shutil.move(str(staged_dmg), str(dmg))
    dmg_hash = digest(dmg)
    dmg.with_name(dmg.name + ".sha256").write_text(f"{dmg_hash}  {dmg.name}\n", encoding="ascii")
    return {"installer": dmg.name, "installer_bytes": dmg.stat().st_size, "installer_sha256": dmg_hash}


def _normalize_deb_permissions(root: Path) -> None:
    """Enforce deterministic 0755/0644 permissions independent of host umask."""
    root.chmod(0o755)
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            continue
        if path.is_dir():
            path.chmod(0o755)
            continue
        if not path.is_file():
            continue
        mode = path.stat().st_mode
        is_exec = bool(mode & stat.S_IXUSR)
        if not is_exec:
            try:
                with path.open("rb") as fh:
                    is_exec = fh.read(4) == b"\x7fELF"
            except OSError:
                is_exec = False
        path.chmod(0o755 if is_exec else 0o644)


def _deb_version(version: str) -> str:
    clean = version.strip()
    if clean.startswith(("v", "V")):
        raise ValueError(f"Debian package version must not have a leading 'v': {version}")
    return clean.replace("rc", "~rc").replace("alpha", "~alpha").replace("beta", "~beta")


def _build_linux_deb(bundle: Path, output: Path, version: str, arch: str, stage: Path) -> dict:
    """Build a zero-dependency Debian/Ubuntu .deb package installing into /opt/cm1b."""
    dpkg_deb = shutil.which("dpkg-deb")
    if not dpkg_deb:
        raise ValueError("dpkg-deb is required to build the Linux .deb installer.")
    deb_arch = {"x64": "amd64", "arm64": "arm64"}.get(arch)
    if deb_arch is None:
        raise ValueError(f"Unsupported architecture for .deb package: {arch}")
    deb = output / f"CM1B-Linux-{arch}.deb"
    deb_root = stage / "deb-root"
    opt_dir = deb_root / "opt/cm1b"
    shutil.copytree(bundle, opt_dir, symlinks=True)
    # Portable desktop helper scripts conflict with dpkg management; omit them from /opt/cm1b.
    for helper in ("install-desktop.sh", "uninstall-desktop.sh"):
        (opt_dir / helper).unlink(missing_ok=True)
    (opt_dir / "install_kind.json").write_text('{"kind": "deb"}\n', encoding="utf-8")
    bin_dir = deb_root / "usr/bin"
    bin_dir.mkdir(parents=True)
    os.symlink("/opt/cm1b/CM1B", bin_dir / "cm1b")
    apps_dir = deb_root / "usr/share/applications"
    apps_dir.mkdir(parents=True)
    desktop_file = apps_dir / "cm1b.desktop"
    desktop_file.write_text(
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=CM1B\n"
        "Comment=Cross Memory One Brain — Local Obsidian second brain for AI agents\n"
        "Exec=/opt/cm1b/CM1B\n"
        "Icon=cm1b\n"
        "Terminal=false\n"
        "Categories=Utility;Office;\n"
        "StartupWMClass=CM1B\n"
        "X-Vendor=canyrtcn\n",
        encoding="utf-8",
    )
    icon_dir = deb_root / "usr/share/icons/hicolor/512x512/apps"
    icon_dir.mkdir(parents=True)
    shutil.copyfile(opt_dir / "CM1B.png", icon_dir / "cm1b.png")
    if shutil.which("desktop-file-validate"):
        subprocess.run(["desktop-file-validate", str(desktop_file)], check=True)
    installed_kb = max(1, sum(p.stat().st_size for p in deb_root.rglob("*") if p.is_file() and not p.is_symlink()) // 1024)
    debian_dir = deb_root / "DEBIAN"
    debian_dir.mkdir(mode=0o755)
    maintainer = "canyrtcn <canyrtcn" + "\x40users.noreply.github.com>"
    (debian_dir / "control").write_text(
        f"Package: cm1b\n"
        f"Version: {_deb_version(version)}\n"
        f"Section: utils\n"
        f"Priority: optional\n"
        f"Architecture: {deb_arch}\n"
        f"Maintainer: {maintainer}\n"
        f"Homepage: https://github.com/canyrtcn/cross-memory-one-brain\n"
        f"Depends: libc6 (>= 2.17), libx11-6, libxft2, libxext6, libfontconfig1\n"
        f"Installed-Size: {installed_kb}\n"
        f"Description: Cross Memory One Brain (CM1B)\n"
        f" Local-first Obsidian second brain and MCP server for AI agents.\n"
        f" Installs into /opt/cm1b without touching user vaults or local state.\n",
        encoding="utf-8",
    )
    _normalize_deb_permissions(deb_root)
    staged_deb = stage / deb.name
    subprocess.run([dpkg_deb, "-Zxz", "--root-owner-group", "--build", str(deb_root), str(staged_deb)], check=True)
    subprocess.run([dpkg_deb, "--info", str(staged_deb)], stdout=subprocess.DEVNULL, check=True)
    shutil.move(str(staged_deb), str(deb))
    deb_hash = digest(deb)
    deb.with_name(deb.name + ".sha256").write_text(f"{deb_hash}  {deb.name}\n", encoding="ascii")
    return {"installer": deb.name, "installer_bytes": deb.stat().st_size, "installer_sha256": deb_hash}


def build(output: Path, python_home: Path, uv: str, *, with_installer: bool = False) -> None:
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
        copy_runtime(python_home, runtime, linux=not mac)
        python = runtime / "bin/python3"
        if not python.is_file():
            raise ValueError("Use an Astral-managed CPython runtime with Tk.")
        for link in runtime.rglob("*"):
            if link.is_symlink() and not link.resolve(strict=True).is_relative_to(runtime):
                raise ValueError("The bundled Python has an external link.")
        if not mac:
            _linux_tk(runtime, stage)
        env = {**os.environ, "UV_NO_CACHE": "1", "TMPDIR": str(stage), "PYTHONDONTWRITEBYTECODE": "1"}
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
        if not mac:
            # Identical wheel files can share an inode. The updater rejects tar hard links.
            cmd.extend(("--link-mode", "copy"))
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
        # Smoke-test before signing so nothing can alter bundle bytes after sealing.
        subprocess.run([str(launcher), "--sandbox-smoke"], cwd=stage, env=env, timeout=45, check=True)
        for pycache in bundle.rglob("__pycache__"):
            shutil.rmtree(pycache, ignore_errors=True)
        if mac:
            _sign_macos_bundle(bundle)
        archive = stage / asset.name
        if mac:
            subprocess.run(
                ["ditto", "-c", "-k", "--norsrc", "--noextattr", "--keepParent", str(bundle), str(archive)],
                check=True,
            )
            with ZipFile(archive) as zf:
                bad_members = [n for n in zf.namelist() if not n.startswith(f"{bundle.name}/") and n != bundle.name]
                if bad_members:
                    raise ValueError(f"macOS ZIP contains unexpected metadata entries: {bad_members[:3]}")
        else:
            with tarfile.open(archive, "w:gz", compresslevel=5) as zipped:
                zipped.add(bundle, arcname=bundle.name)
        # Smoke test the extracted bytes, including executable modes and macOS code seal.
        extracted = stage / "relocated package"
        extracted.mkdir()
        verify_portable(archive, extracted / bundle.name, version)
        if mac:
            subprocess.run(["codesign", "--verify", "--deep", "--strict", str(extracted / bundle.name)], check=True)
        subprocess.run([str(extracted / bundle.name / launcher.relative_to(bundle)), "--sandbox-smoke"],
                       cwd=extracted, env=env, timeout=45, check=True)
        if not mac:
            relocated = extracted / bundle.name
            subprocess.run([str(relocated / "runtime/bin/python3"), "-B", "-m", "unittest",
                            "tests.test_desktop_typography"], cwd=relocated / "app", env=env,
                           timeout=45, check=True)
        installer_info: dict = {}
        if with_installer:
            if mac:
                installer_info = _build_macos_dmg(extracted / bundle.name, resources / "START-HERE.md",
                                                  output, version, arch, stage, env)
            else:
                installer_info = _build_linux_deb(bundle, output, version, arch, stage)
        shutil.move(str(archive), str(asset))
    result = {"version": version, "platform": system, "architecture": arch, "asset": asset.name,
              "bytes": asset.stat().st_size, "sha256": digest(asset), **installer_info}
    asset.with_name(asset.name + ".sha256").write_text(f"{result['sha256']}  {asset.name}\n", encoding="ascii")
    print(json.dumps(result))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python-home", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--installer", action="store_true", help="Also build native OS installer (.dmg on macOS, .deb on Linux)")
    args = parser.parse_args()
    uv = shutil.which("uv")
    output = args.output.resolve()
    if uv is None or output.is_relative_to(ROOT):
        parser.error("Use uv and an output directory outside the checkout.")
    build(output, args.python_home.resolve(strict=True), uv, with_installer=args.installer)


if __name__ == "__main__":
    main()
