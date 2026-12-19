# Desktop downloads

Download the package for your computer from the [CM1B release page](https://github.com/canyrtcn/cross-memory-one-brain/releases). Verify its SHA-256 against the release's `SHA256SUMS.txt` before extracting it. Keep the extracted application in a stable location because connected clients can refer to its runtime by path.

| System | Asset | Open |
| --- | --- | --- |
| Windows x64 | `CM1B-Windows-x64.zip` | Extract the folder and open `CM1B.exe`. |
| macOS Apple Silicon | `CM1B-macOS-arm64.zip` | Extract and open `CM1B.app` in Finder. |
| macOS Intel | `CM1B-macOS-x64.zip` | Extract and open `CM1B.app` in Finder. |
| Linux x64 | `CM1B-Linux-x64.tar.gz` | Extract the folder and launch its executable `CM1B` in a graphical session. |

These packages open the same Integrations, Pending Notes, Settings, and Updates screens. They include Python, Tk, and the locked dependencies. Linux needs a graphical session with X11 or XWayland. The packages use the normal OS trust checks for unsigned applications. See the [Windows package guide](windows-exe.md) and [Apple's Gatekeeper guidance](https://support.apple.com/guide/mac-help/open-a-mac-app-from-an-unidentified-developer-mh40616/mac).

The source ZIP is available for other architectures and custom installations. Use [the platform guide](platform-support.md) to install a Tk-enabled Python and uv. The in-app updater can prepare the verified source package on Linux and macOS. Download the standalone bundles above for a portable copy with its own runtime.
