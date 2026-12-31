# Desktop downloads

Download the package for your computer from the [CM1B release page](https://github.com/canyrtcn/cross-memory-one-brain/releases). Verify its SHA-256 against the release's `SHA256SUMS.txt` before extracting it. Keep the extracted application in a stable location because connected clients can refer to its runtime by path.

| System | Asset | Open |
| --- | --- | --- |
| Windows x64 | `CM1B-Windows-x64.zip` | Extract the folder and open `CM1B.exe`. |
| macOS Apple Silicon | `CM1B-macOS-arm64.zip` | Extract and open `CM1B.app` in Finder. |
| macOS Intel | `CM1B-macOS-x64.zip` | Extract and open `CM1B.app` in Finder. |
| Linux x64 | `CM1B-Linux-x64.tar.gz` | Use glibc 2.35 or newer and X11 or XWayland. Extract the folder and launch `CM1B` in a graphical session. |

These packages open the same Integrations, Pending Notes, Settings, and Updates screens. They include Python, Tk, and the locked dependencies. Linux needs a graphical session with X11 or XWayland. The packages use the normal OS trust checks for unsigned applications. See the [Windows package guide](windows-exe.md) and [Apple's Gatekeeper guidance](https://support.apple.com/guide/mac-help/open-a-mac-app-from-an-unidentified-developer-mh40616/mac).

The source ZIP is available for other architectures and custom installations. Use [the platform guide](platform-support.md) to install a Tk-enabled Python and uv. The in-app updater can prepare the verified source package on Linux and macOS. Download the standalone bundles above for a portable copy with its own runtime.

On Linux, the desktop package includes Tk with Xft support for the bundled fonts. For a source checkout on Ubuntu, install `python3-tk` and run `uv run --locked --python /usr/bin/python3 python -B -m cm1b_install.desktop` with Python 3.10 or later. If letters disappear or every label looks like fixed-width text, check that the selected Python uses Xft-enabled Tk.

## Sign-in and system tray

Open **Settings → Application → Startup and tray**. On first launch, CM1B opens its window and sets up tray startup at sign-in, close to tray and connection notifications. You can turn each off here. Existing saved choices are preserved. Start at sign-in uses the Windows user Run key, a macOS LaunchAgent, or a Linux XDG autostart entry. Start in the tray applies only at sign-in. Launching CM1B manually brings its existing window forward. Open a moved installation once to refresh the managed startup path.

**Close to tray** hides the window when a working icon is available. Use **Quit CM1B** to exit. If an update still opens the old window, finish your work, quit CM1B from the tray and launch the new version. Connected apps can stay open. If the icon host fails the window reappears. Features depend on the desktop environment. X11 without a menu backend supports restoring by clicking the icon. With no supported tray, open the app normally. Disable close to tray and close the window to exit on a desktop without tray menus.

In **Settings → Notifications**, choose connection reminders, pending notes and maintenance completion separately. Use **Send test notification** to check delivery. Turning off the main switch preserves the individual choices. The app reports counts or completion while running and keeps note text and paths private. System settings, focus modes and desktop support determine whether a banner or icon appears. Scheduled backups and maintenance remain independent of the desktop. The tray helper uses [pystray](https://pystray.readthedocs.io/en/latest/usage.html) and Pillow. It receives menu events, language and counts and has no connection to the vault or model.

[Connection buttons and Hermes restart approvals](upgrading.md#connection-steps)

## Tepsi ve bildirimler

1. İlk açılışta CM1B penceresi görünür. Yeni kurulumlarda oturum açıldığında tepside başlatma ve pencereyi kapatınca tepsiye küçültme açıktır. **Ayarlar → Uygulama → Başlangıç ve sistem tepsisi** altında değiştirebilirsiniz. Mevcut tercihler korunur.
2. Tepsi simgesi çalışıyorsa pencereyi kapatınca bağlantı denetimleri sürer. **Tamamen çık** ile denetimler ve bildirimler sonraki açılışa kadar durur. Güncellemeden sonra hâlâ eski pencere açılıyorsa işiniz bitince tepsiden **Tamamen çık** seçeneğini kullanıp yeni CM1B sürümünü açın. Bağlı uygulamalar açık kalabilir. Zamanlanmış işler devam eder.
3. **Ayarlar → Bildirimler** bölümünde masaüstü bildirimleri ve bağlantı uyarıları varsayılan olarak açıktır. Bekleyen notlar ve bakım bildirimlerini ayrı ayrı seçin. **Deneme bildirimi gönder** ile kontrol edin. İşletim sisteminin bildirim izinleri ve odak modu görünürlüğü etkileyebilir.

[Bağlantı düğmeleri ve Hermes onayları](upgrading.md#masaüstü-bağlantıları)
