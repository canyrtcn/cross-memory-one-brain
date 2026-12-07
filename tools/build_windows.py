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
        'using System.Reflection;\n[assembly: AssemblyTitle("Cross Memory One Brain")]\n'
        '[assembly: AssemblyProduct("CM1B")]\n'
        f'[assembly: AssemblyVersion("{version}.0")]\n'
        f'[assembly: AssemblyFileVersion("{version}.0")]\n'
        f'[assembly: AssemblyInformationalVersion("{version}")]\n', encoding="utf-8",
    )
    subprocess.run([str(compiler), "/nologo", "/target:winexe", "/platform:x64", "/optimize+",
                    f"/win32icon:{icon}", f"/out:{target}", "/r:System.Windows.Forms.dll",
                    str(ROOT / "tools/windows_launcher.cs"), str(metadata)], check=True)


def build(output: Path, python_home: Path, uv: str) -> None:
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
        package.rename(folder)
        staged_archive.rename(archive)
        checksum.write_text(f"{zip_hash.hexdigest()}  {archive.name}\n", encoding="ascii")
    print(json.dumps({"version": version, "folder": folder.name, "asset": archive.name,
                      "zip_bytes": archive.stat().st_size, "sha256": zip_hash.hexdigest()}))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python-home", required=True, type=Path, help="Root of standalone Windows x64 CPython with Tk")
    parser.add_argument("--output", required=True, type=Path, help="Destination outside the source checkout")
    args = parser.parse_args()
    uv = shutil.which("uv")
    if sys.platform != "win32" or not uv:
        parser.error("Build on Windows with uv available.")
    output = args.output.resolve()
    if output.is_relative_to(ROOT):
        parser.error("Place generated bundles outside the source checkout.")
    try:
        build(output, args.python_home.resolve(strict=True), uv)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.exit(1, f"Windows bundle: {error}\n")


if __name__ == "__main__":
    main()
