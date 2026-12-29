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

## Sign-in and system tray

Open **Settings → Application → Startup and tray**. The preferences are local to the user and off by default. Start at sign-in uses the Windows user Run key, a macOS LaunchAgent, or a Linux XDG autostart entry. Start in the tray applies only at sign-in. Launching CM1B manually brings its existing window forward. Open a moved installation once to refresh the managed startup path.

**Close to tray** hides the window when a working icon is available. Use **Quit CM1B** to exit. If the icon host fails the window reappears. Features depend on the desktop environment. X11 without a menu backend supports restoring by clicking the icon. With no supported tray, open the app normally. Disable close to tray and close the window to exit on a desktop without tray menus.

In **Settings → Notifications**, enable **Desktop notifications** and choose pending notes, maintenance completion, or both. Use **Send test notification** to check delivery. Turning off the main switch preserves the two choices. The app reports counts or completion while running and keeps note text and paths private. System settings, focus modes and desktop support determine whether a banner or icon appears. Scheduled backups and maintenance remain independent of the desktop. The tray helper uses [pystray](https://pystray.readthedocs.io/en/latest/usage.html) and Pillow. It receives menu events, language and counts and has no connection to the vault or model.
