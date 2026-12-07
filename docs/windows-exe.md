# Windows x64 desktop package

Download `CM1B-Windows-x64.zip` and extract the entire folder. Open `CM1B.exe`. The package includes a CPython runtime, Tk and the locked CM1B dependencies. It needs no administrator rights or separate Python or uv installation to open. Keep the extracted folder in a stable location. Connected clients and scheduled backups use absolute paths to its runtime and scripts.

Open **Integrations**, choose a vault, select a client and review its settings path before connecting it. For an example with disposable settings and vaults, run `CM1B.exe --sandbox` from the extracted folder.

This executable is unsigned. SmartScreen may show an unrecognized-app warning and managed Windows devices may block it. Check the ZIP SHA-256 against the checksum published with the download. Keep your Windows security settings enabled. See [Microsoft’s SmartScreen guidance](https://learn.microsoft.com/windows/apps/package-and-deploy/smartscreen-reputation).

The `app/licenses` folder includes the notices for bundled native libraries. The `runtime` folder contains the Python license and the notices from the installed wheels. Keep both `app` and `runtime` with the executable.

For builds from source, run `uv run --locked python -B -m tools.build_windows --python-home "PYTHON_HOME" --output "OUTPUT_DIR"` on Windows. Use a standalone x64 CPython directory with Tk and the .NET Framework x64 C# compiler. The build verifies pinned dependency hashes and reads the version from the release manifest.
