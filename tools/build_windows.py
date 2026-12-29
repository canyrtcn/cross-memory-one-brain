"""Build the Windows x64 folder and ZIP from an explicit release manifest."""
from __future__ import annotations

import argparse
from base64 import b64decode
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from .release_manifest import ROOT, export, project_data
from .verify_update import verify_portable


def copy_runtime(source: Path, target: Path) -> None:
    if not all((source / name).is_dir() for name in ("DLLs", "Lib", "tcl")):
        raise ValueError("Use a standalone x64 CPython installation with Tk support.")
    target.mkdir()
    for name in ("DLLs", "Lib", "tcl"):
        ignored = ["__pycache__", "*.pdb", "*.pyc", "*.pyo"]
        if name == "Lib":
            ignored += ["site-packages", "test"]
        shutil.copytree(source / name, target / name, ignore=shutil.ignore_patterns(*ignored))
    for name in ("python.exe", "pythonw.exe", "LICENSE.txt"):
        shutil.copyfile(source / name, target / name)
    for path in source.glob("*.dll"):
        shutil.copyfile(path, target / path.name)


def cache_desktop_imports(python: Path, app: Path) -> None:
    """Precompile only the startup runtime modules, with portable source names.

    The release's app/ must stay byte-for-byte identical to the source export.
    The updater fingerprints runtime/ including these checked-hash caches.
    """
    subprocess.run([str(python), "-IB", "-Xutf8", "-c", """
import sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from cm1b_install.desktop import (app, background, gardener_panel, history_panel,
                                  review_panel, settings_panel, updates_panel)
import py_compile
lib = Path(sys.prefix).resolve() / 'Lib'
for module in tuple(sys.modules.values()):
    name = getattr(module, '__file__', None)
    if name and name.endswith('.py'):
        path = Path(name).resolve()
        if path.is_relative_to(lib):
            py_compile.compile(str(path), dfile=path.relative_to(lib.parent).as_posix(),
                               doraise=True, invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH)
""", str(app)], cwd=app, check=True)


def compile_launcher(target: Path, staging: Path, version: str, python: Path) -> None:
    compiler = Path(os.environ["SystemRoot"]) / "Microsoft.NET/Framework64/v4.0.30319/csc.exe"
    if not compiler.is_file():
        raise ValueError("The .NET Framework x64 C# compiler is required to build CM1B.exe.")
    png = b64decode((ROOT / "cm1b_install/desktop/assets/cm1b-app-icon.png.b64").read_bytes())
    width, height = struct.unpack_from(">II", png, 16)
    if max(width, height) > 256:
        scaled = staging / "icon.png"
        scaled.write_bytes(png)
        subprocess.run([str(python), "-IB", "-c",
                        "import sys, tkinter as tk; root = tk.Tk(); root.withdraw(); "
                        "image = tk.PhotoImage(file=sys.argv[1]); "
                        "image.subsample(int(sys.argv[2])).write(sys.argv[1], format='png'); root.destroy()",
                        str(scaled), str((max(width, height) + 255) // 256)], check=True)
        png = scaled.read_bytes()
        width, height = struct.unpack_from(">II", png, 16)
    icon = staging / "cm1b.ico"
    icon.write_bytes(struct.pack("<HHHBBBBHHII", 0, 1, 1, width % 256, height % 256, 0, 0,
                                 1, 32, len(png), 22) + png)
    metadata = staging / "Version.cs"
    metadata.write_text(
        'using System.Reflection;\n[assembly: AssemblyTitle("CM1B")]\n'
        '[assembly: AssemblyDescription("Cross Memory One Brain — Local Obsidian second brain for AI agents")]\n'
        '[assembly: AssemblyCompany("canyrtcn")]\n'
        '[assembly: AssemblyProduct("CM1B")]\n'
        '[assembly: AssemblyCopyright("Copyright (c) canyrtcn")]\n'
        f'[assembly: AssemblyVersion("{version}.0")]\n'
        f'[assembly: AssemblyFileVersion("{version}.0")]\n'
        f'[assembly: AssemblyInformationalVersion("{version}")]\n', encoding="utf-8",
    )
    # Layered child windows require a compatibility-aware host on Windows.
    manifest = staging / "launcher.manifest"
    manifest.write_text("""<?xml version="1.0" encoding="UTF-8" standalone="yes"?>
<assembly xmlns="urn:schemas-microsoft-com:asm.v1" manifestVersion="1.0">
  <trustInfo xmlns="urn:schemas-microsoft-com:asm.v3">
    <security><requestedPrivileges>
      <requestedExecutionLevel level="asInvoker" uiAccess="false"/>
    </requestedPrivileges></security>
  </trustInfo>
  <compatibility xmlns="urn:schemas-microsoft-com:compatibility.v1">
    <application>
      <supportedOS Id="{4a2f28e3-53b9-4441-ba9c-d69d4a4a6e38}"/>
      <supportedOS Id="{1f676c76-80e1-4239-95bb-83d0f6d0da78}"/>
      <supportedOS Id="{8e0f7a12-bfb3-4fe8-b9a5-48fd50a15a9a}"/>
    </application>
  </compatibility>
</assembly>
""", encoding="utf-8")
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                    f"/win32manifest:{manifest}",
                    f"/win32icon:{icon}", f"/out:{target}", "/r:System.Windows.Forms.dll",
                    str(ROOT / "tools/windows_launcher.cs"), str(metadata)], check=True)


def build_installer(folder: Path, output: Path, version: str) -> dict | None:
    """Build CM1B-Setup-x64.exe via Inno Setup 6 (ISCC.exe) if installed."""
    candidates = [
        shutil.which("ISCC") or "",
        shutil.which("iscc") or "",
        str(Path(os.environ.get("ProgramFiles(x86)", "")) / "Inno Setup 6/ISCC.exe") if os.environ.get("ProgramFiles(x86)") else "",
        str(Path(os.environ.get("ProgramFiles", "")) / "Inno Setup 6/ISCC.exe") if os.environ.get("ProgramFiles") else "",
    ]
    iscc = next((Path(p) for p in candidates if p and Path(p).is_file()), None)
    if iscc is None:
        raise ValueError("Inno Setup 6 (ISCC.exe) is required for --installer.")
    iss = ROOT / "tools/windows_installer.iss"
    build_id = sha256((folder / "CM1B.exe").read_bytes()).hexdigest()[:16]
    subprocess.run(
        [str(iscc), "/Q", f"/DMyAppVersion={version}", f"/DMyBuildId={build_id}", f"/DMySourceDir={folder}",
         f"/DMyOutputDir={output}", str(iss)],
        check=True,
    )
    setup_exe = output / "CM1B-Setup-x64.exe"
    if not setup_exe.is_file():
        raise ValueError("Inno Setup did not produce CM1B-Setup-x64.exe.")
    h = sha256()
    with setup_exe.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    setup_hash = h.hexdigest()
    setup_exe.with_suffix(".exe.sha256").write_text(f"{setup_hash}  {setup_exe.name}\n", encoding="ascii")
    return {"installer": setup_exe.name, "installer_bytes": setup_exe.stat().st_size, "installer_sha256": setup_hash}


def build(output: Path, python_home: Path, uv: str, *, with_installer: bool = False) -> None:
    _, version = project_data(ROOT)
    name = f"CM1B-{version}-Windows-x64"
    folder, archive = output / name, output / "CM1B-Windows-x64.zip"
    checksum = archive.with_suffix(".zip.sha256")
    if any(path.exists() for path in (folder, archive, checksum)):
        raise ValueError("Choose an output directory without a prior Windows bundle.")

    output.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="cm1b-windows-", dir=output.parent) as scratch:
        staging = Path(scratch)
        package = staging / name
        package.mkdir()
        app = package / "app"
        export(ROOT, app)
        runtime = package / "runtime"
        copy_runtime(python_home, runtime)
        python = runtime / "python.exe"
        env = dict(os.environ, TMP=str(staging), TEMP=str(staging), TMPDIR=str(staging), UV_NO_CACHE="1")
        requirements = staging / "requirements.txt"
        subprocess.run([uv, "--no-config", "export", "--locked", "--no-dev", "--no-emit-project", "--extra", "drive",
                        "--format", "requirements-txt", "--output-file", str(requirements)], cwd=ROOT,
                       env=env, stdout=subprocess.DEVNULL, check=True)
        site_packages = runtime / "Lib/site-packages"
        subprocess.run([uv, "--no-config", "pip", "sync", "--require-hashes", "--only-binary", ":all:",
                        "--strict", "--python", str(python), "--target", str(site_packages),
                        str(requirements)], cwd=staging, env=env, check=True)
        # uv's generated wheel entry points embed the build-time Python path.
        # The package launches Python modules and scripts directly.
        scripts = site_packages / "bin"
        if scripts.is_dir():
            if scripts.resolve().parent != site_packages.resolve():
                raise ValueError("Wheel scripts must stay inside the package staging directory.")
            for launcher in scripts.iterdir():
                if not launcher.is_file():
                    raise ValueError("Unexpected directory in the wheel entry points.")
                launcher.unlink()
            scripts.rmdir()
        subprocess.run([str(python), "-IB", "-c",
                        "import struct, tkinter, mcp, ruamel.yaml, tomlkit, googleapiclient; "
                        "assert struct.calcsize('P') == 8; tkinter.Tcl()"], cwd=staging, env=env, check=True)
        shutil.copyfile(ROOT / "docs/windows-exe.md", package / "START-HERE.md")
        cache_desktop_imports(python, app)
        compile_launcher(package / "CM1B.exe", staging, version, python)

        staged_archive = staging / archive.name
        with ZipFile(staged_archive, "w", compression=ZIP_DEFLATED, compresslevel=6) as zipped:
            for path in sorted(package.rglob("*")):
                if path.is_file():
                    zipped.write(path, path.relative_to(staging).as_posix())
        with ZipFile(staged_archive) as zipped:
            if damaged := zipped.testzip():
                raise ValueError(f"The ZIP failed verification for {damaged}.")
        with staged_archive.open("rb") as stream:
            zip_hash = sha256()
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                zip_hash.update(block)
        verify_portable(staged_archive, staging / "updated", version)
        package.rename(folder)
        staged_archive.rename(archive)
        checksum.write_text(f"{zip_hash.hexdigest()}  {archive.name}\n", encoding="ascii")
    summary = {"version": version, "folder": folder.name, "asset": archive.name,
               "zip_bytes": archive.stat().st_size, "sha256": zip_hash.hexdigest()}
    if with_installer:
        summary.update(build_installer(folder, output, version) or {})
    print(json.dumps(summary))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python-home", required=True, type=Path, help="Root of standalone Windows x64 CPython with Tk")
    parser.add_argument("--output", required=True, type=Path, help="Destination outside the source checkout")
    parser.add_argument("--installer", action="store_true", help="Also build CM1B-Setup-x64.exe via Inno Setup 6")
    args = parser.parse_args()
    uv = shutil.which("uv")
    if sys.platform != "win32" or not uv:
        parser.error("Build on Windows with uv available.")
    output = args.output.resolve()
    if output.is_relative_to(ROOT):
        parser.error("Place generated bundles outside the source checkout.")
    try:
        build(output, args.python_home.resolve(strict=True), uv, with_installer=args.installer)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Windows bundle: {error}\n")


if __name__ == "__main__":
    main()
