# Upgrading and rolling back

## Upgrade the package

These steps cover the command-line installer. For the app, see [Connection steps](#connection-steps) or [Masaüstü bağlantıları](#masaüstü-bağlantıları).

1. Back up the vault and Hermes profile. Close client sessions and the profile's gateway. Check the incoming source manifest.
2. Keep the previous package separately. Place the new package in a stable location and run `uv sync --locked` from its root. The current release manifest is `distribution/manifest.json`. Packages built before the layout change have `manifest.json` at the root. If the project moved, use `setup.py --print-mcp-config` to get updated paths for non-Hermes clients.
3. Preview and apply with the same vault and profile. Include the original installation flags, such as `--with-cron`, `--skip-soul`, or `--hermes-direct-tools`, on both invocations.

~~~text
uv run --no-sync python -B setup.py --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --upgrade
uv run --no-sync python -B setup.py --vault "VAULT_PATH" --hermes-home "PROFILE_PATH" --upgrade --apply
~~~

The installer backs up and refreshes its managed files and SOUL block. It can update the Python command for an MCP entry that points to the same installed server and vault. Other YAML settings and MCP environment variables are retained. The `--force` alias still works. Review the timestamped `.bak` copies when you have customized an installed file.

Update and restart every CM1B writer and backup runner for a shared vault before using it across different profiles. Older runners only participate through their original profile lock. Undo records stay in the profile that created them.

Compatible cron jobs retain their names, IDs, schedules, delivery settings and enabled states. Older maintenance prompts can still point to a previous Python environment. Keep that environment available or update the job with the new launcher before moving it. Preview reports unrecognized or conflicting cron jobs for review.

## Update with the desktop app

1. Open **Updates** and choose **Check now**. Enable **Automatically check for updates** to check GitHub for a stable release at startup and up to once a day while the app is open. The check sends a request to the public release API. Downloads and launches each require a click.
2. Choose **Download update** to check the downloaded bytes against the SHA-256 published by GitHub and prepare the release in its own local folder. CM1B selects a matching package for Windows x64, Linux x64 or macOS (Apple Silicon and Intel). If no compatible desktop package is available, it looks for the source ZIP. Only the source route requires uv and a Tk-enabled Python. For Intel Mac source builds, check the [prerequisites](platform-support.md#intel-macos-source-installation). Choose **Open updated app** when preparation succeeds. Keep the previous release for rollback.
3. Windows Setup installs each new build in its own folder and points Start menu shortcuts to it. You can keep Codex, Hermes and other clients open. When convenient, quit the previous CM1B desktop app and open the new one from Start. On a first upgrade from a legacy installation, a pinned shortcut to a busy executable can still open the old version. For a portable ZIP, extract the new package to a separate folder. Keep old folders until every connected client and scheduled job has switched.
4. Open the new CM1B. Follow [Connection steps](#connection-steps) or [Masaüstü bağlantıları](#masaüstü-bağlantıları).

### Connection steps

Choices appear in the main window. Check the app and vault before you save. **Esc** dismisses the current step. If you already saved a Hermes connection, dismissing the restart prompt keeps that change.

1. In **Integrations**, choose the vault and click **Connect**. **Connect only** lets the agent save notes on request. **Connect with auto-save** also lets it save confirmed details from chats. Change this later in **Chat capture**. **Go back** leaves settings unchanged.
2. Choose **Update** for one existing connection. Check the saved vault and select **Update connection**. The vault stays the same even if you selected another at the top. For Hermes, see [Hermes restart](#hermes-restart).
3. **Update all** appears for at least two eligible connections. Review the list, then choose **Update all** to continue or **Go back** to leave them unchanged. The batch skips new connections, disabled entries, name changes and protected profiles. It never restarts apps or gateways.
4. **Settings current** means the next connection will use this package. If the app is closed, open it as usual. An existing session can keep using its original server. To switch sooner, reload that session’s MCP tools if supported.

### Automatic connection updates

- **Starting a new version** — If the previous CM1B still owns the desktop profile, finish your work in that window and choose **Quit CM1B**. The new window continues automatically. Clients stay open. The saved settings apply on the next connection. An earlier MCP session can keep running alongside a newer one. CM1B checks its process and start time before showing a version reminder. A session started without a tracking ID becomes visible only after reconnecting with the refreshed settings.
- **Updates → Keep existing MCP connections up to date** defaults to on. This is separate from downloading CM1B releases. At launch and on **Refresh apps**, CM1B checks recognized, enabled connections for Codex, Claude Desktop, Claude Code, Hermes, Antigravity, OpenCode, DeepSeek Harness and OpenClaw.
- **App closed** — CM1B verifies the package, tests the server in a temporary vault, backs up settings and checks the saved change. Failed checks trigger a rollback. Custom or protected settings may need individual review. Automatic updates never enable chat capture or a disabled connection.
- **App or gateway open** — CM1B leaves it running and retries when it closes. You can also choose **Update** now for future connections. Keep the old package until active sessions and scheduled jobs have switched.
- **Command-line jobs** can run separately from a closed desktop window. If only recognized single-run jobs are present (for example, `codex exec`), CM1B can update the launch paths for future connections. It leaves running jobs alone. Name changes and managed runtime replacements still wait.
- **Codex** — Two packages can have the same version number. If the card shows **Old package** under **In use**, the current session still uses the earlier installation. **Save for later** updates the connection and keeps Codex open. When ready, save your work and choose **Integrations → Codex → Restart Codex… → Restart now**. Only explicit confirmation lets CM1B ask Desktop to close and reopen. Automatic and bulk updates never restart it.
- **Codex CLI** — **Refresh CLI now** asks a supported local app server to reload MCP without closing the terminal. **Restart and refresh** also restarts Desktop. CM1B never replays a command. If no refresh is available, finish the job and start a new session. Check the version on the card after reconnecting.
- **CM1B in the tray** — Checks continue without a time limit. **Quit CM1B** stops checks and desktop alerts until next launch. Scheduled jobs run independently.
- **Reminder** — After an upgrade, open the new CM1B. If an enabled connection still needs attention, check **Integrations** and choose **Review** when shown. On new installations, **Settings → Notifications → Desktop notifications** and **Notify me when connections need attention** default to on. Alerts omit paths and note text. [Tray and notification settings](launchers.md#sign-in-and-system-tray)

### Hermes restart

The gateway keeps Hermes profiles connected in the background. Reopening the Hermes window alone does not switch a running gateway.

1. Choose **Hermes → Update**. **Update only** saves the connection for the next start. **Update and restart** saves it and requests a restart if idle. **Go back** changes nothing.
2. If several profiles share the service, CM1B shows the number affected before restarting. **Keep running** skips the restart and keeps your saved connection. Choose **Restart shared service** only if everyone is ready. CM1B rechecks the service, profiles and active work.
3. If any profile is busy, the gateway stays open and work continues. When all tasks finish, choose **Integrations → Hermes → Restart service…** and confirm again. A stopped gateway uses the new settings at its next start. Check Hermes before retrying a pending or unverified restart.

### Masaüstü bağlantıları

Seçenekler ana pencerede açılır. Kaydetmeden önce uygulamayı ve kasayı kontrol edin. **Esc** ile yalnızca o adımdan vazgeçersiniz. Hermes bağlantısını kaydettiyseniz yeniden başlatma adımından çıkmak kaydı geri almaz.

1. **Bağlantılar** ekranında kasayı seçip **Bağlan** düğmesine basın. **Sadece bağlan** ile ajan siz istediğinizde not kaydeder. **Bağlan ve otomatik kaydı aç** ile sohbette doğruladığınız bilgileri de kaydedebilir. Bu seçimi **Sohbet kaydı** menüsünden değiştirebilirsiniz. **Vazgeç** ayarları korur.
2. Tek uygulama için **Güncelle** düğmesine basın. Kayıtlı kasayı kontrol edip **Bağlantıyı güncelle** seçeneğini kullanın. Üstte seçili kasa farklı olsa bile uygulamanın kayıtlı kasası korunur. [Hermes onayları](#hermes-onayları)
3. En az iki uygun bağlantı varsa **Tümünü güncelle** uygulamaları listeler. Devam etmek için **Tümünü güncelle**, değişiklik yapmadan dönmek için **Vazgeç** seçeneğini kullanın. Yeni bağlantılar, devre dışı kayıtlar, ad değişiklikleri ve korumalı profiller kapsam dışıdır. Uygulamalar açık kalır.
4. **Kayıt güncel** sonraki bağlantının bu paketi kullanacağı anlamına gelir. Uygulama kapalıysa normal şekilde açmanız yeterli. Açık bir oturum önceki sunucuyu kullanmaya devam edebilir. Hemen geçmek isterseniz ve uygulama destekliyorsa o oturumun MCP araçlarını yenileyin.

#### Otomatik güncelleme ve bildirimler

- **Yeni sürümü açarken** önceki CM1B tepside açıksa o penceredeki işinizi tamamlayıp **Tamamen çık** seçeneğini kullanın. Yeni pencere kendiliğinden devam eder. İstemcileriniz açık kalır. Kayıtlı ayarlar bir sonraki bağlantıda geçerli olur. Yeni bir bağlantı açıldığında eski oturum hâlâ çalışıyorsa sürüm uyarısı görünmeye devam edebilir. Takip kimliği olmadan başlamış bir oturum ancak güncel ayarlarla tekrar bağlandığında tanınır.
- **Güncellemeler → Mevcut MCP bağlantılarını otomatik güncelle** varsayılan olarak açıktır. Yeni CM1B sürümünü indirmek ayrı bir işlemdir. CM1B açılışta ve **Uygulamaları yenile** seçildiğinde tanıdığı etkin bağlantıları kontrol eder.
- **Uygulama kapalıysa** CM1B paketi doğrular, sunucuyu geçici bir kasada sınar, ayarları yedekler ve güncellemeyi kontrol eder. Doğrulama başarısız olursa değişikliği geri alır. Özel ayarlar inceleme gerektirebilir. Otomatik güncelleme sohbet kaydını veya devre dışı bağlantıları açmaz.
- **Uygulama veya Hermes hizmeti açıksa** CM1B çalışmanızı kesmez. Kapandığında tekrar dener. Sonraki bağlantıyı şimdiden ayarlamak için **Güncelle** düğmesini kullanabilirsiniz. Oturumlar ve zamanlanmış işler yeni sürüme geçene kadar eski paketi saklayın.
- **Komut satırı işleri** masaüstü uygulaması kapalıyken de çalışabilir. Yalnızca `codex exec` gibi tanınan tek seferlik işler varsa CM1B sonraki bağlantılar için yolları güncelleyebilir. Çalışan işler kesilmez. Ad değişiklikleri ve kullanılan dosyaların yenilenmesi bekler.
- **Codex** — İki paketin sürüm numarası aynı olabilir. Kartta **Eski paket** yazıyorsa açık oturum hâlâ önceki kurulumu kullanıyor. **Kaydet ve ertele** bağlantıyı günceller ve Codex’i açık bırakır. Hazır olduğunuzda çalışmanızı kaydedip **Bağlantılar → Codex → Codex’i yeniden başlat… → Şimdi yeniden başlat** yolunu izleyin. CM1B yalnızca onayınızla masaüstünü kapatıp açar. Otomatik ve toplu güncellemeler Codex’i yeniden başlatmaz.
- **Codex CLI** — **CLI bağlantısını yenile** desteklenen oturumlarda terminali kapatmadan MCP ayarlarını yeniden yükler. **Yeniden başlat ve yenile** ayrıca masaüstünü kapatıp açar. Komutlar tekrar çalıştırılmaz. Yenileme seçeneği yoksa işiniz bitince yeni bir oturum açın. Bağlandıktan sonra karttaki sürümü kontrol edin.
- **CM1B tepsideyse** denetimler süre sınırı olmadan sürer. **Tamamen çık** denetimleri ve masaüstü bildirimlerini sonraki açılışa kadar durdurur. Zamanlanmış işler bağımsız çalışır.
- **Güncellemeden sonra** yeni CM1B sürümünü açın. Hâlâ işlem gereken bir bağlantı varsa hatırlatma alabilirsiniz. **Bağlantılar** ekranında görünüyorsa **İncele** düğmesine basın. Yeni kurulumlarda **Ayarlar → Bildirimler → Masaüstü bildirimleri** ve **İnceleme gereken bağlantıları bildir** açıktır. Bildirimlerde not metni veya dosya yolu yer almaz. [Tepsi ve bildirim ayarları](launchers.md#tepsi-ve-bildirimler)

#### Hermes onayları

Ağ geçidi, Hermes profillerini arka planda bağlı tutar. Yalnızca Hermes penceresini kapatıp açmak çalışan ağ geçidini yenilemez.

1. **Hermes → Güncelle** ekranında **Yalnızca kaydet** ile geçişi erteleyin. **Güncelle ve yeniden başlat** bağlantıyı kaydeder ve ağ geçidi boşta ise yeniden başlatır. **Vazgeç** hiçbir şeyi değiştirmez.
2. Ortak ağ geçidini kullanan profil sayısını kontrol edin. **Tüm profiller için yeniden başlat** seçilirse bu profillerin bağlantısı kısa süre kesilir. **Şimdilik açık bırak** ile bağlantılar açık kalır ve kaydettiğiniz ayar korunur.
3. Bir profilde bile iş sürüyorsa ağ geçidi açık kalır ve iş devam eder. Tüm işler bitince **Bağlantılar → Hermes → Ağ geçidini yeniden başlat…** yoluyla tekrar onay verin. Kapalı ağ geçidi sonraki açılışta yeni ayarı kullanır. Sonuç beklemedeyse veya doğrulanamadıysa tekrar denemeden önce Hermes’i kontrol edin.

### Connection checks and exceptions

**Codex server name.** An existing `cm1b` key can appear as **Cm1b** in Codex. With automatic updates on, CM1B backs up and migrates standard Codex registrations after Codex exits. Tool restrictions, custom options or references to the old name in global instructions require [manual review](live-capture.md). Check project rules and external scripts separately. Disabled connections stay disabled.

Detection uses local process names and launcher arguments. Custom wrappers can hide the client. Close such clients before upgrading. You can turn the option off at any time to stop future checks. The connection updater never terminates a client.

**Does the connection follow my update?** A new Hermes connection made in Integrations runs the server directly from the package. If the executable and server paths stay the same, the next MCP process loads the updated files. To switch a running gateway, follow the [restart steps](#hermes-restart). If you installed to a different folder, review the saved paths before removing the previous version.

**Managed Hermes files.** A managed profile has its own server files. An explicit connection update points future launches at the verified desktop package and leaves those files intact. Keep that package installed. If the connection still points to the managed copy, automatic updates can refresh recognized files after the host and gateway close. Private jobs, schedules, instructions and credentials stay in place. Gateway restarts require a compatible local Hermes control channel and a supported launcher (standard Windows installation, systemd or launchd). Guarded archives require their verified upgrade.

**Check version** means a tracked server from another release is still running. The connection report shows the most recent tool discovery, which may belong to a different session. Use **Refresh apps** to check again.

Use **Daily backup…** to confirm the existing time in the updated app if you use its built-in backup schedule. This registers the new launcher at the same time. Use the command-line upgrade steps when you need to review Hermes cron or direct-tool settings. Keep the previous package and the timestamped backups until your clients and backup schedule work with the new version.

### Opening a portable update from 1.32.0

Finish your work in the old window and quit CM1B. If closing the window hides it, use **Quit CM1B** from the tray. The new window waits for the old app to release your profile. Cancelling that wait leaves the old app running.

In **Updates**, choose **Review connections** if it appears. Review the saved vault and choose **Update** in **Integrations**. Reload the client’s tools when ready. Disabled connections stay disabled. Keep the old directory until your shortcuts, clients and scheduled jobs all use the new path. Reopen the previous app and use the same connection steps to roll back.

## Legacy archives and state

- New local backups use `Backups/auto/vault-<id>/`. Set `OBSIDIAN_BACKUP_DIR` to choose a different backup parent. Moving a vault to another location or operating system can change its identity and start a new archive series.
- On Linux and macOS, the first backup after upgrading restricts the current vault-specific directory to its owner. Review filesystem permissions on older copies stored outside that directory.
- Old shared local archives stay where they were created. When a legacy ZIP manifest includes the original vault path, use `vault_backup.py --vault "OLD_VAULT_PATH" --verify --zip "OLD_ARCHIVE_PATH"`. For archives whose original vault cannot be confirmed, inspect their sources separately and rehearse restoration into a temporary vault.
- Drive retention applies to uploads associated with the current vault identity. Keep older unscoped uploads as manual archives.
- If a Drive backup exits with code `3`, use the file ID in the error to check the unverified upload in Drive. This code means permanent deletion could not be confirmed.
- Maintenance watermarks, queue and operation journal keep their existing profile paths. The installed backup script includes them only for its configured vault. For a standalone backup, you can explicitly supply `OBSIDIAN_SESSION_STATE` for that vault.

## Recover an interrupted note undo

CM1B saves the affected files' starting contents before applying an undo. It retries file I/O while holding the vault write lock. If the undo fails, CM1B restores those starting contents and reports the failure.

If the response reports `reconcile_required`, resolve the filesystem problem and apply the same undo operation again. CM1B settles its saved recovery record before applying a new undo. Previewing the operation leaves the recovery record and vault files in place. Keep the existing undo history until the recovery completes.

## Roll back

In the desktop integration manager, use **Disable** to pause a connection. To return a connected app to its previous vault, select that folder as the target and use **Switch vault**. To restore client settings directly, compare the timestamped `.bak` copies beside the client config. Reopen the client to load the restored settings.

If verification fails during installation, the installer attempts to revert changes from that run and reports conflicts. To roll back a completed upgrade, use the previous source package and its locked environment. Compare the timestamped profile backups and restore the installer-managed files and relevant configuration fields. If the upgrade added a cron job, check its ID in Hermes before removing it. Rehearse archive restoration in a temporary vault before using the archive on the original vault.

To undo direct tool loading, compare the `config.yaml` backup from that run and restore the previous `tools.tool_search.keep` entries. For `--hermes-direct-tools=all`, restore the previous Tool Search mode. Start a fresh Hermes session to pick up the restored settings.
