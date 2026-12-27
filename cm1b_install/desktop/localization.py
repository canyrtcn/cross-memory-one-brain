"""Desktop translations and local workspace preferences."""
from __future__ import annotations

import json
from pathlib import Path

from payload.scripts.review_queue import ReviewError, private_directory, read_private, replace_private


LANGUAGES = {"en": "English", "tr": "Türkçe"}

TURKISH = {
    "Manage the app, maintenance, backups, and local search.": "Uygulamayı, bakımı, yedekleri ve yerel aramayı yönetin.",
    "Maintenance model": "Bakım modeli",
    "Refresh model list": "Model listesini yenile",
    "Provider default": "Sağlayıcının varsayılanı",
    "The selected provider receives the approved archive context during scheduled maintenance.":
        "Planlı bakımda doğrulanmış arşiv bağlamı seçilen sağlayıcıya gönderilir.",
    "API base URL": "API adresi",
    "API key environment variable": "API anahtarının ortam değişkeni",
    "Enter the API base URL, then refresh the model list.": "API adresini girip model listesini yenileyin.",
    "Refreshing available models…": "Model listesi güncelleniyor…",
    "Could not refresh the model list.": "Model listesi güncellenemedi.",
    "{count} models available": "{count} model bulundu",
    "No models listed. Check the selected provider.": "Model bulunamadı. Sağlayıcının ayarlarını kontrol edin.",
    "Change maintenance provider": "Bakım sağlayıcısını değiştir",
    "Allow scheduled archive maintenance to send its checked context to {provider}?":
        "Planlı bakım, doğrulanan arşiv bağlamını {provider} sağlayıcısına gönderebilir mi?",
    "OpenAI-compatible API": "OpenAI uyumlu API",
    "Set the API key environment variable for this provider and refresh.":
        "Bu sağlayıcı için API anahtarının ortam değişkenini ayarlayın ve listeyi yenileyin.",
    "This model or reasoning effort is unavailable. Refresh the model list.":
        "Bu model veya akıl yürütme düzeyi kullanılamıyor. Model listesini yenileyin.",
    "Choose the model used to extract and save durable information during scheduled archive maintenance.": "Planlı bakımda kalıcı bilgileri çıkarıp kaydetmek için kullanılacak modeli seçin.",
    "Current model · {model}": "Etkin model · {model}",
    "Model ID": "Model adı",
    "Provider": "Sağlayıcı",
    "Reasoning effort": "Akıl yürütme düzeyi",
    "Antigravity archive": "Antigravity arşiv bakımı",
    "Hermes default": "Hermes varsayılanı",
    "Not configured": "Ayarlanmadı",
    "Maintenance report profile (all profiles are scanned)": "Bakım rapor profili (tüm profiller taranır)",
    "Default profile": "Varsayılan profil",
    "Blank fields inherit Hermes settings.": "Boş alanlarda Hermes ayarları kullanılır.",
    "Save maintenance model": "Bakım modelini kaydet",
    "Choose a vault to see its maintenance model.": "Bakım modelini görmek için bir kasa seçin.",
    "No scheduled conversation archive is configured for this vault.": "Bu kasa için planlı sohbet bakımı kurulmamış.",
    "This guarded archive needs a compatible model settings provider.": "Bu arşivde model seçimi için uyumlu bakım bileşeni gerekiyor.",
    "Reading the archive model…": "Bakım modeli okunuyor…",
    "Refresh to read the archive model settings.": "Bakım modelini okumak için yenileyin.",
    "Could not read the archive model settings.": "Bakım modeli okunamadı.",
    "Saving the archive model…": "Bakım modeli kaydediliyor…",
    "Could not save the archive model settings.": "Bakım modeli kaydedilemedi.",
    "Maintenance model saved. The next archive run uses this setting.": "Bakım modeli kaydedildi. Bir sonraki bakım bu ayarı kullanacak.",
    "Choose an Antigravity High or XHigh model for this archive.": "Bu bakım için Antigravity High veya XHigh modeli seçin.",
    "This model is not available in Antigravity. Choose another model.": "Bu model Antigravity'de bulunamadı. Başka bir model seçin.",
    "The archive settings changed. Refresh before saving.": "Bakım ayarları değişti. Kaydetmeden önce yenileyin.",
    "Find note": "Not bul",
    "Find an existing note": "Mevcut bir not bul",
    "Search by note name or folder": "Not adı veya klasör ile ara",
    "Search by name or folder, or select Find note.": "Not adı veya klasör yazın ya da Not bul düğmesine basın.",
    "Select note": "Notu seç",
    "{shown} of {total} matching notes": "Eşleşen {total} notun {shown} tanesi",
    "Complete note after saving": "Kaydedildikten sonra notun tamamı",
    "Append the highlighted text at the end. Existing paragraphs are kept, and the updated date is refreshed.": "Vurgulu metin notun sonuna eklenecek. Mevcut paragraflar korunacak ve güncelleme tarihi yenilenecek.",
    "Create a new note at this location.": "Bu konumda yeni not oluşturulacak.",
    "Show result": "Sonucu göster",
    "The note format needs attention before it can be saved.": "Notun kaydedilebilmesi için biçimini kontrol edin.",
    "Chat capture": "Sohbet kaydı",
    "Profile default": "Profil ayarı",
    "Automatic": "Otomatik",
    "Decisions and projects only": "Sadece karar ve proje",
    "Manual": "Manuel",
    "Last vault capture": "Kasanın son kayıt denemesi",
    "Live capture": "Sohbet kaydı",
    "Updated": "Güncellendi",
    "Already recorded": "Zaten kayıtlı",
    "Review needed": "İnceleme gerekli",
    "Skipped": "Atlandı",
    "Similar note": "Benzer not",
    "Check the previous value": "Önceki değeri kontrol et",
    "Review queue unavailable": "İnceleme kuyruğuna ulaşılamadı",
    "Outside selected mode": "Seçili kapsamın dışında",
    "Unconfirmed fact": "Bilgi kesinleşmedi",
    "Check the text": "Metni kontrol et",
    "Read the previous note first": "Önce eski notu oku",
    "Check the note": "Notu kontrol et",
    "No recent capture for this vault.": "Bu kasada henüz kayıt denemesi yok.",
    "Manage the app, vault backups, and local search.": "Uygulamayı, kasa yedeklerini ve yerel aramayı yönetin.",
    "Search": "Arama",
    "Additional local embedding model": "Ek yerel arama modeli",
    "Additional embedding model": "Ek arama (embedding) modeli",
    "Choose a local server (Ollama, LM Studio) or an API provider (Google AI Studio, OpenAI, OpenRouter, Voyage, Cohere, Mistral). Enabling it powers hybrid semantic search for this vault.":
        "Yerel bir sunucu (Ollama, LM Studio) veya API sağlayıcısı (Google AI Studio, OpenAI, OpenRouter, Voyage, Cohere, Mistral) seçin. Etkinleştirme bu kasa için hibrit anlamsal aramayı açar.",
    "Endpoint URL": "Uç nokta (Endpoint) adresi",
    "API key (stored privately)": "API anahtarı (gizli saklanır)",
    "or environment variable": "veya ortam değişkeni",
    "List models": "Modelleri listele",
    "Listing embedding models…": "Embedding modelleri listeleniyor…",
    "Could not list embedding models.": "Embedding modelleri listelenemedi.",
    "No embedding models returned by this provider.": "Bu sağlayıcıdan embedding modeli dönmedi.",
    "{count} embedding models found.": "{count} embedding modeli bulundu.",
    "Active: {provider} · {model} · {count} notes indexed": "Etkin: {provider} · {model} · {count} not indekslendi",
    "API key saved": "API anahtarı kayıtlı",
    "Reading the embedding settings…": "Embedding ayarları okunuyor…",
    "Could not read the embedding settings.": "Embedding ayarları okunamadı.",
    "Building the embedding index…": "Embedding indeksi oluşturuluyor…",
    "The embedding model is enabled.": "Embedding modeli etkinleştirildi.",
    "Could not enable the embedding model.": "Embedding modeli etkinleştirilemedi.",
    "Could not turn off the embedding model.": "Embedding modeli kapatılamadı.",
    "Ollama (Local)": "Ollama (Yerel)",
    "Local OpenAI-compatible": "Yerel OpenAI uyumlu",
    "Google AI Studio (Gemini)": "Google AI Studio (Gemini)",
    "Custom OpenAI-compatible API": "Özel OpenAI uyumlu API",
    "Use a model from Ollama or a compatible local server. Enabling it indexes eligible notes for this vault.": "Ollama veya uyumlu bir yerel sunucudaki modeli kullanın. Etkinleştirme seçili kasanın uygun notlarını indeksler.",
    "Local endpoint": "Yerel adres",
    "Model name": "Model adı",
    "Input format": "Girdi biçimi",
    "Test model": "Modeli test et",
    "Build index and enable": "İndeksle ve etkinleştir",
    "Turn off model": "Modeli kapat",
    "Cancel indexing": "İndekslemeyi iptal et",
    "Reading the local embedding settings…": "Yerel model ayarları okunuyor…",
    "Could not read the local embedding settings.": "Yerel model ayarları okunamadı.",
    "Select a vault to set up a model.": "Model eklemek için bir kasa seçin.",
    "Active model: {model} · {count} notes indexed": "Etkin model {model} · {count} not indekslendi",
    "Additional model is off.": "Ek model kapalı.",
    "Check the local address and model name, then start the model server.": "Yerel adresi ve model adını kontrol edip model sunucusunu başlatın.",
    "Model ready · {count} dimensions": "Model hazır · {count} boyut",
    "Testing with example text…": "Örnek metinle test ediliyor…",
    "Model test failed.": "Model testi başarısız.",
    "Indexing cancelled.": "İndeksleme iptal edildi.",
    "The local embedding model is enabled.": "Yerel arama modeli etkin.",
    "Building the local embedding index…": "Yerel arama indeksi hazırlanıyor…",
    "Could not enable the local model.": "Yerel model etkinleştirilemedi.",
    "Turning off the model…": "Model kapatılıyor…",
    "Could not turn off the local model.": "Yerel model kapatılamadı.",
    "Cancelling indexing…": "İndeksleme iptal ediliyor…",
    "Settings": "Ayarlar",
    "Application": "Uygulama",
    "System": "Sistem",
    "Language": "Dil",
    "Choose the language used in CM1B.": "CM1B arayüz dilini seçin.",
    "Manage the app and daily backups.": "Uygulama dilini ve günlük kasa yedeklemesini yönetin.",
    "Could not save the language preference.": "Dil tercihi kaydedilemedi.",
    "Saving your language preference…": "Dil tercihi kaydediliyor…",
    "Display language changed.": "Arayüz dili değiştirildi.",
    "Pending Notes": "Bekleyen Notlar",
    "Maintenance History": "Bakım Geçmişi",
    "Review every scheduled and manual archive run, backup result, changed note, and error.":
        "Planlı ve manuel tüm arşiv bakımlarını, yedek sonuçlarını, değişen notları ve hataları inceleyin.",
    "Run maintenance now": "Şimdi bakım çalıştır",
    "Filter": "Filtre",
    "All runs": "Tüm koşular",
    "Archive maintenance": "Arşiv bakımları",
    "Local backups": "Yerel yedekler",
    "Google Drive backups": "Google Drive yedekleri",
    "Archive": "Arşiv",
    "Local ZIP": "Yerel ZIP",
    "Drive": "Drive",
    "Archive Maintenance": "Arşiv Bakımı",
    "Local Vault Backup": "Yerel Kasa Yedeği",
    "Google Drive Backup": "Google Drive Yedeği",
    "No matching runs.": "Eşleşen bakım kaydı yok.",
    "Time & Type": "Tarih ve Tür",
    "Trigger": "Tetikleyici",
    "Status": "Durum",
    "Outcome": "Sonuç",
    "Scheduled": "Planlı",
    "Warnings": "Uyarılar",
    "Verified": "Doğrulandı",
    "Held": "Durduruldu",
    "Dry run": "Önizleme",
    "{count} runs": "{count} kayıt",
    "Reading maintenance history…": "Bakım geçmişi okunuyor…",
    "Could not read maintenance history.": "Bakım geçmişi okunamadı.",
    "Choose a vault to view its maintenance history.": "Bakım geçmişini görmek için yukarıdan bir kasa seçin.",
    "No maintenance runs recorded for this vault yet.": "Bu kasa için henüz kayıtlı bakım koşusu yok.",
    "Run archive maintenance now?": "Arşiv bakımı şimdi çalıştırılsın mı?",
    "CM1B will scan unprocessed conversations from your selected sources and update {vault}.":
        "CM1B seçili kaynaklardaki işlenmemiş sohbetleri tarayıp {vault} kasasını güncelleyecek.",
    "Running archive maintenance…": "Arşiv bakımı çalıştırılıyor…",
    "Manual archive maintenance failed.": "Manuel arşiv bakımı başarısız oldu.",
    "Manual archive maintenance completed.": "Manuel arşiv bakımı tamamlandı.",
    "Manual archive maintenance completed with warnings.": "Manuel arşiv bakımı uyarılarla tamamlandı.",
    "Manual archive maintenance finished.": "Manuel arşiv bakımı tamamlandı.",
    "Configure a maintenance model in Settings first.": "Önce Ayarlar bölümünden bir bakım modeli seçin.",
    "Windows x64 installer": "Windows x64 kurulum paketi",
    "{package} · {size:.1f} MiB. Run the verified installer to upgrade CM1B in place and keep your shortcuts.":
        "{package} · {size:.1f} MiB. Mevcut kurulumu ve kısayolları koruyarak yerinde yükseltmek için doğrulanmış kurulum dosyasını çalıştırın.",
    "Download and verify the CM1B {version} installer?\n\n"
    "The installer upgrades this installation in place while keeping your Obsidian vaults, settings, and shortcuts intact.":
        "CM1B {version} kurulum dosyası indirilip doğrulansın mı?\n\n"
        "Kurulum sihirbazı mevcut kurulumu yerinde yükseltir; Obsidian kasalarınız, ayarlarınız ve kısayollarınız korunur.",
    "The downloaded installer is not a valid Windows executable.": "İndirilen kurulum dosyası geçerli bir Windows çalıştırılabilir dosyası değil.",
    "The prepared installer is missing. Check the release again.": "Hazırlanan kurulum dosyası eksik. Sürümü yeniden denetleyin.",
    "Integrations": "Bağlantılar",
    "Updates": "Güncellemeler",
    "Check now": "Şimdi denetle",
    "Installed version {version}": "Kurulu sürüm {version}",
    "Stable releases": "Kararlı sürümler",
    "CM1B {version} is available": "CM1B {version} sürümü hazır",
    "Download update": "Güncellemeyi indir",
    "Open updated app": "Güncel uygulamayı aç",
    "Release notes": "Sürüm notları",
    "Automatically check for updates": "Güncellemeleri otomatik denetle",
    "Update checks are paused in the sandbox.": "Deneme modunda güncelleme denetimi kapalıdır.",
    "Source package": "Kaynak paketi",
    "{package} · {size:.1f} MiB. Open the new app and update your connections from Integrations.":
        "{package} · {size:.1f} MiB. Yeni uygulamayı açıp Bağlantılar sekmesinden bağlantılarınızı güncelleyin.",
    "The release page is available. A verified package for this computer is pending.":
        "Sürüm sayfası açık. Bu bilgisayar için doğrulanmış paket bekleniyor.",
    "You have the latest stable release.": "En güncel kararlı sürümü kullanıyorsunuz.",
    "Check for the latest stable release.": "En son kararlı sürümü denetleyin.",
    "Last checked {stamp}": "Son denetim: {stamp}",
    "Checking GitHub for updates…": "GitHub üzerinde güncellemeler denetleniyor…",
    "Could not check for updates. Select Check now to retry.":
        "Güncellemeler denetlenemedi. Tekrar denemek için Şimdi denetle'ye basın.",
    "Could not save the update preference. Try again.": "Güncelleme tercihi kaydedilemedi. Tekrar deneyin.",
    "Could not open the release page in your browser.": "Sürüm sayfası tarayıcıda açılamadı.",
    "Prepare CM1B update": "CM1B güncellemesini hazırla",
    "Download and verify CM1B {version}?\n\n"
    "The new version opens from a separate folder. Your current app remains available for rollback. "
    "Update each connection from Integrations in the new app.":
        "CM1B {version} indirilip doğrulansın mı?\n\n"
        "Yeni sürüm ayrı bir klasörde açılır. Mevcut uygulamanız geri dönüş için korunur. "
        "Yeni uygulamada Bağlantılar sekmesinden bağlantılarınızı güncelleyin.",
    "The new app was launched. Review your connections from Integrations.":
        "Yeni uygulama açıldı. Bağlantılar sekmesinden bağlantılarınızı kontrol edin.",
    "The package is ready. Open the updated app to review your connections.":
        "Paket hazır. Bağlantılarınızı kontrol etmek için güncel uygulamayı açın.",
    "Opening the verified update…": "Doğrulanmış güncelleme açılıyor…",
    "Downloading and verifying the update…": "Güncelleme indiriliyor ve doğrulanıyor…",
    "The update could not complete.": "Güncelleme tamamlanamadı.",
    "Sandbox preview": "Deneme modu",
    "View": "Görünüm",
    "Full Screen": "Tam ekran",
    "Exit Full Screen": "Tam ekrandan çık",
    "Full screen": "Tam ekran",
    "Exit full screen": "Tam ekrandan çık",
    "Vault": "Kasa",
    "Choose folder…": "Klasör seç…",
    "Daily backup…": "Yedekleme…",
    "Applications": "Uygulamalar",
    "{count} detected": "{count} bulundu",
    "Refresh apps": "Uygulamaları yenile",
    "Choose your vault above, then select an app to connect or manage.": "Yukarıdan kasanızı seçin. Ardından bağlamak veya yönetmek istediğiniz uygulamayı seçin.",
    "Settings file": "Ayar dosyası",
    "All projects": "Tüm projeler",
    "Desktop app": "Masaüstü uygulaması",
    "User settings": "Kullanıcı ayarları",
    "Local profile": "Yerel profil",
    "Global settings": "Genel ayarlar",
    "Legacy IDE settings": "Eski IDE ayarları",
    "Disable": "Devre dışı bırak",
    "Select a vault…": "Kasa seçin…",
    "No vault selected": "Kasa seçilmedi",
    "Choose a folder to set the target vault.": "Hedef kasayı seçmek için klasör seçin.",
    "Connections": "Bağlantılar",
    "Scanning for apps…": "Uygulamalar aranıyor…",
    "Refresh apps to check for supported apps.": "Desteklenen uygulamaları görmek için listeyi yenileyin.",
    "Connected": "Bağlı",
    "Disabled": "Devre dışı",
    "Needs repair": "Onarım gerekli",
    "Ready to install": "Bağlanabilir",
    "Setup needed": "Kurulum gerekli",
    "App not detected": "Uygulama yok",
    "Check settings": "Ayar hatası",
    "Connected vault": "Bağlı kasa",
    "Saved vault": "Kayıtlı kasa",
    "Configured vault": "Ayarlanmış kasa",
    "Choose vault…": "Kasa seç…",
    "Install connection": "Kasaya bağla",
    "Update connection": "Bağlantıyı güncelle",
    "Repair connection": "Bağlantıyı onar",
    "Connect to target": "Seçili kasaya bağla",
    "Switch vault": "Kasayı değiştir",
    "Enable": "Etkinleştir",
    "Review the settings file, then refresh apps.": "Ayar dosyasını kontrol edip uygulama listesini yenileyin.",
    "Initialize your Hermes profile first.": "Önce Hermes profilinizi oluşturun.",
    "Refresh apps after setup.": "Kurulumdan sonra uygulama listesini yenileyin.",
    "Install this app on this computer, then refresh apps.": "Bu uygulamayı bilgisayarınıza kurup listeyi yenileyin.",
    "This Hermes profile is paired with another vault for backups. Choose its vault or a separate profile.":
        "Bu Hermes profili başka bir kasayı yedekliyor. O kasayı veya farklı bir profili seçin.",
    "Choose a target vault to install this connection.": "Bağlantıyı kurmak için önce hedef kasayı seçin.",
    "Set up this app to use {vault}.": "Bu uygulamayı {vault} kasasına bağlayın.",
    "This Hermes connection uses a guarded archive. Complete its verified upgrade first.":
        "Bu Hermes bağlantısı korumalı arşiv kullanıyor. Önce arşivin doğrulanmış yükseltmesini tamamlayın.",
    "Use this CM1B package with the existing vault. Close the client before continuing.":
        "Mevcut kasanızı bu CM1B paketiyle kullanın. Devam etmeden önce istemciyi kapatın.",
    "Choose an existing vault folder to repair this connection.":
        "Bağlantıyı onarmak için mevcut bir kasa klasörü seçin.",
    "Rebuild this connection using the target vault.": "Hedef kasayı kullanarak bağlantıyı onarın.",
    "Rebuild this connection using its configured vault.": "Kayıtlı kasayı kullanarak bağlantıyı onarın.",
    "Enable this connection with {vault}.": "Bağlantıyı {vault} kasasıyla etkinleştirin.",
    "Switch this app to {vault}.": "Bu uygulamayı {vault} kasasına geçirin.",
    "The saved vault folder is unavailable. Choose a target vault to reconnect.":
        "Kayıtlı kasa klasörü erişilemiyor. Yeniden bağlamak için bir hedef kasa seçin.",
    "Enable this connection to use its saved vault again.": "Kayıtlı kasayı yeniden kullanmak için bağlantıyı etkinleştirin.",
    "To switch vaults, choose a different target vault above.": "Kasayı değiştirmek için yukarıdan başka bir kasa seçin.",
    "Select a draft to see its content and suggested destination.":
        "İçeriği ve önerilen hedefi görmek için bir taslak seçin.",
    "Refresh": "Yenile",
    "Back up drafts": "Taslakları yedekle",
    "Drafts": "Taslaklar",
    "Pending": "Bekliyor",
    "Approved": "Onaylandı",
    "Saved": "Kaydedildi",
    "Unverified": "Kontrol ediliyor",
    "Guarded archive": "Hermes arşivi",
    "Create note": "Yeni not",
    "Allow this agent to save confirmed takeaways during chats? "
    "Choose No for ordinary MCP tools only. Cancel leaves settings unchanged.":
        "Bu ajan sohbet sırasında doğrulanmış bilgileri kaydedebilsin mi? "
        "Yalnızca normal MCP araçları için Hayır'ı seç. İptal edersen ayarlar değişmez.",
    "Desktop profile": "Masaüstü profili",
    "Finding notes in this vault…": "Kasadaki notlar aranıyor…",
    "No eligible notes found. Enter a path or choose Create note.":
        "Uygun not bulunamadı. Bir yol gir veya Yeni not'u seç.",
    "Choose a note from the list, then select Review changes.":
        "Listeden bir not seç, ardından Değişikliği göster'e bas.",
    "Edit the proposed path if needed, then select Review changes.":
        "İstersen dosya adını değiştir. Ardından Değişikliği göster'e bas.",
    "Choose a destination and review the change to enable approval.":
        "Onaylamak için hedefi seç ve değişikliği incele.",
    "Checking the destination and approval. This can take a few minutes.":
        "Hedef ve onay yetkisi kontrol ediliyor. Birkaç dakika sürebilir.",
    "Append to note": "Mevcut nota ekle",
    "Review changes": "Değişikliği göster",
    "Approve": "Onayla",
    "Choose a draft": "Taslak seç",
    "Saved to {path}": "Kaydedildi · {path}",
    "Proposed note text": "Kaydedilecek metin",
    "Text to save": "Kaydedilecek metin",
    "Text to append": "Eklenecek metin",
    "New note": "Yeni notun konumu",
    "Append to existing note": "Metnin ekleneceği not",
    "End of current note": "Mevcut notun sonu",
    "Current note": "Mevcut not",
    "Full current note": "Mevcut notun tamamı",
    "Show changes": "Değişikliği göster",
    "Empty note": "Not boş",
    "Checking for changes…": "Değişiklikler kontrol ediliyor…",
    "Checking the draft before showing the change…": "Değişiklik hazırlanıyor. Bu sırada diğer taslaklara bakabilirsin.",
    "Checking the note and its destination…": "Not ve kayıt yeri kontrol ediliyor…",
    "Checking for drafts…": "Taslaklar kontrol ediliyor…",
    "Last maintenance held archive records for verification · Content {content} · Source {source}":
        "Son bakımda doğrulama nedeniyle bekletilen arşiv kayıtları · İçerik {content} · Kaynak {source}",
    "Draft status unavailable.": "Taslaklar şu an doğrulanamadı.",
    "No drafts awaiting review in this vault.": "Bu kasada onay bekleyen taslak yok.",
    "{pending} to review   ·   {approved} approved   ·   {saved} saved":
        "{pending} bekliyor   ·   {approved} onaylandı   ·   {saved} kaydedildi",
    "Create a new note at the path below. You can edit the name.":
        "Aşağıdaki konumda yeni bir not açılır. Adını değiştirebilirsin.",
    "Add this text to the selected note. You can choose another note.":
        "Metin seçili nota eklenir. İstersen başka bir not seç.",
    "Approve to save this change at the next maintenance.": "Onaylarsan bir sonraki bakımda kasaya yazılır.",
    "The archive is open for review. Verify its setup to enable approvals.":
        "Taslağı inceleyebilirsin. Kayıt onayını açmak için arşiv bağlantısını doğrula.",
    "Approve the change, then select Save.": "Değişikliği onayla, ardından Kaydet'e bas.",
    "Recording your approval…": "Onayın kaydediliyor…",
    "Draft content": "Taslak içeriği",
    "Draft excerpt": "Taslak özeti",
    "Draft unavailable": "Taslak açılamadı",
    "Opening the draft": "Taslak açılıyor",
    "The draft will appear here after its source is checked.": "Kaynak doğrulanınca taslak burada görünecek.",
    "The guarded archive refused review. Verify the Hermes profile and its approved setup, then refresh.":
        "Korumalı arşiv incelemeyi durdurdu. Hermes profilini ve onaylı kurulumu doğrulayıp listeyi yenileyin.",
    "The archive setup changed after verification. Verify its integration before retrying.":
        "Arşiv ayarları doğrulamadan sonra değişti. Tekrar denemeden önce Hermes bağlantısını doğrulayın.",
    "The draft could not be opened. Refresh to try again.":
        "Taslak açılamadı. Tekrar denemek için listeyi yenileyin.",
    "Destination": "Hedef",
    "Saved destination": "Kaydedilen hedef",
    "Approved destination": "Onaylanan hedef",
    "Your selection · review the change before approving": "Seçiminiz · onaylamadan önce değişikliği inceleyin",
    "Suggested · append to the note identified by the source":
        "Öneri · kaynakta belirlenen mevcut nota ekle",
    "Suggested · create a note at the archive’s proposed destination":
        "Öneri · arşivin önerdiği konumda yeni not oluştur",
    "Suggested · create an inbox note because this draft has no assigned destination":
        "Eşleşen not yok. Yeni notu aşağıdaki konuma kaydedebilirsin.",
    "Choose the destination · there is no single verified match":
        "Tek bir güvenli eşleşme bulunamadı. Yeni not açabilir veya mevcut bir not seçebilirsin.",
    "Destination · shown after verification": "Hedef · doğrulama sonrası gösterilir",
    "Check for a new release or open the release notes.": "Yeni sürümü denetleyin veya sürüm notlarını açın.",
    "Choose a target vault to install or switch a connection.": "Bağlantı kurmak veya değiştirmek için hedef kasayı seçin.",
    "Choose an Obsidian vault folder": "Obsidian kasa klasörünü seçin",
    "Scanning for apps and Obsidian vaults…": "Uygulamalar ve Obsidian kasaları aranıyor…",
    "Could not refresh apps.": "Uygulama listesi yenilenemedi.",
    "Target vault set to {vault}.": "Hedef kasa {vault} olarak seçildi.",
    "Checking the selected vault…": "Seçili kasa kontrol ediliyor…",
    "Could not choose that vault.": "Bu kasa seçilemedi.",
    "Could not open GitHub in your browser.": "GitHub tarayıcıda açılamadı.",
    "Wait for the current action to finish.": "Mevcut işlemin bitmesini bekleyin.",
    "Changing the {client} connection…": "{client} bağlantısı düzenleniyor…",
    "Could not update the {client} connection.": "{client} bağlantısı güncellenemedi.",
    "{client} · {state}. Reopen the app or reload its MCP servers.":
        "{client} · {state}. Uygulamayı yeniden açın veya MCP sunucularını yeniden yükleyin.",
    "Daily vault backup": "Günlük kasa yedeği",
    "CM1B saves and verifies a ZIP of this vault daily. Your notes stay in place.":
        "CM1B her gün bu kasanın ZIP kopyasını oluşturur ve doğrular. Notlarınız kasada kalır.",
    "The schedule uses local time and can run with CM1B closed.":
        "Cihazın yerel saati kullanılır. CM1B kapalıyken de çalışabilir.",
    "Backup vault": "Yedeklenecek kasa",
    "Backup location": "Yedek klasörü",
    "Open folder": "Klasörü aç",
    "Copy folder path": "Yolu kopyala",
    "Backup path copied.": "Yedek klasörü yolu kopyalandı.",
    "Could not copy the backup path.": "Yedek klasörü yolu kopyalanamadı.",
    "This folder is created on the first backup.": "Klasör ilk yedek alındığında oluşur.",
    "Choose a vault above to see where the ZIP files will go.": "ZIP dosyalarının konumunu görmek için yukarıdan bir kasa seçin.",
    "Schedule": "Zamanlama",
    "Daily at {time}": "Her gün {time}",
    "Off": "Kapalı",
    "Paused by the system": "Sistem tarafından duraklatıldı",
    "Schedule needs repair": "Zamanlama onarım gerektiriyor",
    "Save the time to register the job again.": "Görevi yeniden kaydetmek için saati kaydedin.",
    "Select a vault above to set its backup time.": "Yedek saatini ayarlamak için yukarıdan bir kasa seçin.",
    "Time (HH:MM)": "Yerel saat (SS:DD)",
    "Schedule daily backup": "Günlük yedeklemeyi planla",
    "Save backup time": "Yedek saatini kaydet",
    "Turn off schedule": "Zamanlamayı kapat",
    "Turn off daily backups?": "Günlük yedekleme kapatılsın mı?",
    "Daily backups for {vault} will stop. Existing ZIP files will stay in the backup folder.":
        "{vault} kasasının günlük yedeklemesi durur. Mevcut ZIP dosyaları yedek klasöründe kalır.",
    "Use a time such as 22:30.": "Saati 22:30 gibi girin.",
    "Last backup": "Son yedek",
    "No backup run recorded yet.": "Henüz kayıtlı bir yedekleme yok.",
    "Verified ZIP saved": "Doğrulanmış ZIP kaydedildi",
    "Backup could not be verified. Existing verified backups were kept.":
        "Yedek doğrulanamadı. Mevcut doğrulanmış yedekler korundu.",
    "Backup failed. Check the vault and backup folder, then check again.":
        "Yedekleme başarısız. Kasa ve yedek klasörünü kontrol edip tekrar deneyin.",
    "The last backup result cannot be read.": "Son yedekleme sonucu okunamadı.",
    "Draft backup needs attention.": "Taslak yedeklemesi kontrol gerektiriyor.",
    "Reading backup settings…": "Yedekleme ayarları okunuyor…",
    "Could not read the backup settings.": "Yedekleme ayarları okunamadı.",
    "Saving the backup schedule…": "Yedekleme zamanlaması kaydediliyor…",
    "Could not change the backup schedule.": "Yedekleme zamanlaması değiştirilemedi.",
    "Backup schedule set for {time}.": "Günlük yedekleme saati {time} olarak ayarlandı.",
    "Schedule off. Existing backups are kept.": "Zamanlama kapatıldı. Mevcut yedekler korundu.",
    "Could not open the backup folder.": "Yedek klasörü açılamadı.",
    "The backup folder is unavailable.": "Yedek klasörüne erişilemiyor.",
    "Schedule unavailable": "Zamanlamaya erişilemiyor",
    "Check Task Scheduler and refresh the backup status.": "Görev Zamanlayıcı’yı kontrol edip yedekleme durumunu yenileyin.",
    "Sign in to the macOS desktop and refresh the backup status.":
        "macOS masaüstü oturumunuzu açıp yedekleme durumunu yenileyin.",
    "Start a systemd user session and refresh the backup status.":
        "systemd kullanıcı oturumunu başlatıp yedekleme durumunu yenileyin.",
    "Refresh backup status": "Yedekleme durumunu yenile",
    "Sandbox changes stay in this preview.": "Deneme değişiklikleri bu önizlemede kalır.",
    "Local vault backup": "Yerel kasa yedeği",
    "CM1B saves and verifies a ZIP of this vault on your schedule. Your notes stay in place.":
        "CM1B seçtiğiniz sıklıkta bu kasanın ZIP kopyasını oluşturur ve doğrular. Notlarınız kasada kalır.",
    "The schedule uses local time and runs independently from archive maintenance.":
        "Yerel saat kullanılır ve sohbet arşivi bakımından bağımsız çalışır.",
    "Frequency": "Sıklık",
    "Daily": "Günlük",
    "Twice daily": "Günde 2 kez",
    "Weekly": "Haftalık",
    "Monthly": "Aylık",
    "Weekday": "Gün",
    "Day": "Ayın günü",
    "Mon": "Pzt",
    "Tue": "Sal",
    "Wed": "Çar",
    "Thu": "Per",
    "Fri": "Cum",
    "Sat": "Cmt",
    "Sun": "Paz",
    "Twice daily at {time} & {second}": "Günde 2 kez · {time} ve {second}",
    "Weekly ({weekday}) at {time}": "Haftalık ({weekday}) · {time}",
    "Monthly (day {day}) at {time}": "Aylık ({day}. gün) · {time}",
    "Schedule backup": "Yedeklemeyi planla",
    "Conversation source": "Sohbet kaynağı",
    "All detected clients": "Algılanan tüm istemciler",
    "Conversations included in maintenance": "Bakıma dahil edilecek sohbetler",
    "Select detected": "Bulunanları seç",
    "Choose which AI apps CM1B reads during scheduled maintenance. All profiles are scanned automatically for Hermes and OpenClaw.":
        "Planlı bakımda CM1B'nin hangi yapay zeka uygulamalarının sohbetlerini okuyacağını seçin. Hermes ve OpenClaw için tüm profiller otomatik taranır.",
    "Hermes report profile (all profiles are scanned)": "Hermes rapor profili (tüm profiller taranır)",
    "{name} ({count} profiles)": "{name} ({count} profil)",
    "{name} (1 profile)": "{name} (1 profil)",
    "{name} (detected)": "{name} (bulundu)",
    "{name} (not found)": "{name} (bulunamadı)",
    "Select at least one conversation source to include in maintenance.":
        "Bakıma dahil edilecek en az bir sohbet kaynağı seçin.",
    "No detected conversation sources found on this computer.":
        "Bu bilgisayarda algılanan sohbet kaynağı bulunamadı.",
    "Selected {count} detected conversation sources.":
        "Algılanan {count} sohbet kaynağı seçildi.",
    "Archive maintenance schedule": "Sohbet arşivi bakım zamanlaması",
    "Last archive run": "Son bakım koşusu",
    "Choose a vault to schedule archive maintenance.": "Bakım zamanlamak için yukarıdan bir kasa seçin.",
    "Reading archive schedule…": "Bakım zamanlaması okunuyor…",
    "Saving the archive schedule…": "Bakım zamanlaması kaydediliyor…",
    "Could not read the archive schedule.": "Bakım zamanlaması okunamadı.",
    "Could not change the archive schedule.": "Bakım zamanlaması değiştirilemedi.",
    "Schedule archive maintenance": "Bakımı planla",
    "Save archive schedule": "Bakım zamanlamasını kaydet",
    "Archive maintenance schedule saved.": "Bakım zamanlaması kaydedildi.",
    "Archive maintenance schedule turned off.": "Bakım zamanlaması kapatıldı.",
    "Turn off archive maintenance schedule?": "Bakım zamanlaması kapatılsın mı?",
    "Scheduled conversation archive maintenance for {vault} will stop.":
        "{vault} kasasının planlı sohbet arşivi bakımı durur.",
    "Archive schedule unavailable.": "Bakım zamanlamasına erişilemiyor.",
    "No archive run recorded yet.": "Henüz kayıtlı bakım koşusu yok.",
    "Last archive result unavailable.": "Son bakım sonucu okunamadı.",
    "Completed": "Tamamlandı",
    "Completed with warnings": "Uyarılarla tamamlandı",
    "Failed": "Başarısız",
    "Skipped (no model configured)": "Atlandı (model ayarlanmadı)",
    "Google Drive backup": "Google Drive yedeği",
    "Refresh Drive status": "Drive durumunu yenile",
    "Upload verified vault ZIP snapshots to your own private Google Drive folder on a separate schedule.":
        "Doğrulanmış kasa ZIP yedeklerini kendi özel Google Drive klasörünüze ayrı bir zamanlamayla yükleyin.",
    "Upload verified vault ZIP snapshots to your own private Google Drive folder on a separate schedule. "
    "Paste a folder URL or ID and choose your authorized OAuth token JSON.":
        "Doğrulanmış kasa ZIP yedeklerini kendi özel Google Drive klasörünüze ayrı bir zamanlamayla yükleyin. "
        "Klasör URL'sini veya kimliğini yapıştırıp yetkili OAuth token JSON dosyanızı seçin.",
    "View report": "Raporu aç",
    "No maintenance report saved yet.": "Henüz kayıtlı bir bakım raporu yok.",
    "Could not open the maintenance report.": "Bakım raporu açılamadı.",
    "Skipped (no conversations found)": "Atlandı (sohbet bulunamadı)",
    "{count} scanned": "{count} tarandı",
    "{count} new": "{count} yeni",
    "{count} updated": "{count} güncellendi",
    "{count} pending": "{count} onayda",
    "Enter a valid Google Drive folder ID or Drive folder URL.":
        "Geçerli bir Google Drive klasör kimliği veya Drive klasör URL'si girin.",
    "Drive schedule": "Drive zamanlaması",
    "Last Drive backup": "Son Drive yedeği",
    "Drive folder ID": "Drive klasör kimliği",
    "Keep copies": "Saklanacak kopya",
    "OAuth token JSON file": "OAuth token JSON dosyası",
    "Browse…": "Gözat…",
    "Choose Google Drive OAuth token JSON": "Google Drive OAuth token JSON dosyasını seçin",
    "Schedule Drive backup": "Drive yedeğini planla",
    "Save Drive schedule": "Drive zamanlamasını kaydet",
    "Back up to Drive now": "Şimdi Drive'a yedekle",
    "Select a vault above to configure Google Drive backups.":
        "Google Drive yedeğini ayarlamak için yukarıdan bir kasa seçin.",
    "Reading Drive backup settings…": "Drive yedek ayarları okunuyor…",
    "Could not read Google Drive backup settings.": "Google Drive yedek ayarları okunamadı.",
    "Saving Google Drive schedule…": "Drive zamanlaması kaydediliyor…",
    "Updating Google Drive schedule…": "Drive zamanlaması güncelleniyor…",
    "Could not save Google Drive backup schedule.": "Drive yedek zamanlaması kaydedilemedi.",
    "Could not update Google Drive backup schedule.": "Drive yedek zamanlaması güncellenemedi.",
    "Google Drive backup schedule saved.": "Google Drive yedek zamanlaması kaydedildi.",
    "Google Drive backup schedule turned off.": "Google Drive yedek zamanlaması kapatıldı.",
    "Turn off Google Drive backups?": "Google Drive yedeklemesi kapatılsın mı?",
    "Scheduled Google Drive uploads for {vault} will stop. Existing files on Drive stay intact.":
        "{vault} için planlı Google Drive yüklemeleri durur. Drive'daki mevcut dosyalar korunur.",
    "Enter the Drive folder ID and OAuth token JSON file first.":
        "Önce Drive klasör kimliğini ve OAuth token JSON dosyasını girin.",
    "Uploading verified backup to Google Drive…": "Doğrulanmış yedek Google Drive'a yükleniyor…",
    "Could not run Google Drive backup.": "Google Drive yedeği çalıştırılamadı.",
    "Google Drive backup completed.": "Google Drive yedeği tamamlandı.",
    "Google Drive backup failed.": "Google Drive yedeği başarısız oldu.",
    "Drive backup status unavailable.": "Drive yedek durumuna erişilemiyor.",
    "No Drive backup recorded yet.": "Henüz Drive yedeği alınmadı.",
    "Last Drive backup result unavailable.": "Son Drive yedeği okunamadı.",
    "Verified upload saved": "Doğrulanmış yedek yüklendi",
    "Sandbox preview completed": "Deneme önizlemesi tamamlandı",
    "Drive upload failed": "Drive yüklemesi başarısız",
    "Keep copies must be a number between 1 and 100.": "Saklanacak kopya sayısı 1 ile 100 arasında olmalıdır.",
    "Lookback window": "Bakım penceresi",
    "{days} days": "{days} gün",
    "All history": "Tüm geçmiş",
    "Choose a lookback window between 1 and 3650 days, or 0 for all history.":
        "Bakım penceresi 1 ile 3650 gün arasında olmalı veya tüm geçmiş için 0 girilmelidir.",
    "Wiki Gardener": "Wiki Bahçıvanı",
    "Scan vault": "Kasayı tara",
    "Undo last batch": "Son toplu işlemi geri al",
    "Dismiss": "Reddet",
    "Apply selected": "Seçiliyi uygula",
    "Apply all pending": "Bekleyenlerin tümünü uygula",
    "{pending} pending link proposals · {batches} undoable batches":
        "{pending} bekleyen bağlantı önerisi · {batches} geri alınabilir toplu işlem",
    "No pending Wiki Gardener proposals. Select Scan vault to inspect disconnected notes.":
        "Bekleyen Wiki Bahçıvanı önerisi yok. Kopuk notları incelemek için Kasayı tara'yı seçin.",
    "Scanning vault with Wiki Gardener…": "Kasa Wiki Bahçıvanı ile taranıyor…",
    "Could not scan vault with Wiki Gardener.": "Kasa Wiki Bahçıvanı ile taranamadı.",
    "Wiki Gardener found {count} verified proposals.": "Wiki Bahçıvanı {count} doğrulanmış öneri buldu.",
    "Proposal dismissed permanently for this note version.": "Öneri bu not sürümü için kalıcı olarak reddedildi.",
    "Applying Wiki Gardener change…": "Wiki Bahçıvanı değişikliği uygulanıyor…",
    "Could not apply Wiki Gardener change.": "Wiki Bahçıvanı değişikliği uygulanamadı.",
    "Applying Wiki Gardener plan…": "Wiki Bahçıvanı planı uygulanıyor…",
    "Could not apply Wiki Gardener plan.": "Wiki Bahçıvanı planı uygulanamadı.",
    "Some notes changed since scanning. Scan vault again before applying.":
        "Bazı notlar taramadan sonra değişti. Uygulamadan önce kasayı yeniden tarayın.",
    "Applied {count} Wiki Gardener changes.": "{count} Wiki Bahçıvanı değişikliği uygulandı.",
    "Undoing Wiki Gardener batch…": "Wiki Bahçıvanı toplu işlemi geri alınıyor…",
    "Could not undo Wiki Gardener batch.": "Wiki Bahçıvanı toplu işlemi geri alınamadı.",
    "Undid {count} Wiki Gardener changes.": "{count} Wiki Bahçıvanı değişikliği geri alındı.",
    "Project workspace bindings": "Proje klasörü eşleştirmeleri",
    "Refresh bindings": "Eşleştirmeleri yenile",
    "Map local code directories (and their Git worktrees) to canonical vault project notes. "
    "Bindings stay private in CM1B state — no files are written into your repositories or Markdown notes.":
        "Yerel kod klasörlerini (ve Git worktree'lerini) kasadaki ana proje notlarına bağlayın. "
        "Eşleştirmeler CM1B yerel durumunda gizli kalır — repolarınıza veya Markdown notlarınıza dosya yazılmaz.",
    "Workspace folder": "Çalışma klasörü",
    "Vault project note": "Kasa proje notu",
    "Bind folder": "Klasörü bağla",
    "Remove binding": "Bağlantıyı kaldır",
    "Refresh project map": "Proje haritasını yenile",
    "Choose workspace folder": "Çalışma klasörü seç",
    "Choose both a workspace folder and a vault project note.":
        "Hem çalışma klasörü hem de kasa proje notu seçin.",
    "Reading project bindings…": "Proje eşleştirmeleri okunuyor…",
    "Could not read project bindings.": "Proje eşleştirmeleri okunamadı.",
    "Saving project binding…": "Proje eşleştirmesi kaydediliyor…",
    "Could not save project binding.": "Proje eşleştirmesi kaydedilemedi.",
    "Project workspace binding saved.": "Proje klasörü eşleştirmesi kaydedildi.",
    "Removing project binding…": "Proje eşleştirmesi kaldırılıyor…",
    "Could not remove project binding.": "Proje eşleştirmesi kaldırılamadı.",
    "Project binding removed.": "Proje eşleştirmesi kaldırıldı.",
    "Select a project binding or project note first.": "Önce bir proje eşleştirmesi veya proje notu seçin.",
    "Refreshing managed project map…": "Yönetilen proje haritası yenileniyor…",
    "Could not refresh managed project map.": "Proje haritası yenilenemedi.",
    "Project map refreshed ({count} linked notes).": "Proje haritası yenilendi ({count} bağlı not).",
    "Select a vault above to bind project folders.": "Proje klasörü bağlamak için yukarıdan bir kasa seçin.",
    "{count} bound workspace folders": "{count} bağlı çalışma klasörü",
    "Resume recovery": "Kurtarmaya devam et",
    "Inspect conflict": "Çakışmayı incele",
    "recovery pending": "kurtarma bekliyor",
    "Recovered {count} Wiki Gardener steps.": "{count} Wiki Gardener adımı kurtarıldı.",
    "Resuming Wiki Gardener recovery…": "Wiki Gardener kurtarması sürdürülüyor…",
    "Could not complete Wiki Gardener recovery.": "Wiki Gardener kurtarması tamamlanamadı.",
}


def translate(language: str, message: str, **values) -> str:
    text = TURKISH.get(message, message) if language == "tr" else message
    return text.format(**values) if values else text


def read_language(state: Path) -> str:
    try:
        data = json.loads(read_private(state / "desktop/preferences.json") or b"{}")
        code = data.get("language")
        if isinstance(code, str) and code in LANGUAGES:
            return code
    except (OSError, ValueError, AttributeError, RecursionError, ReviewError):
        pass
    return "en"


def save_language(state: Path, language: str) -> None:
    if language not in LANGUAGES:
        raise ValueError("Unknown desktop language")
    root = private_directory(state / "desktop")
    replace_private(root / "preferences.json", (json.dumps({"language": language}) + "\n").encode("utf-8"))


STARTUP_VIEWS = frozenset({"integrations", "pending-notes", "history", "updates", "settings"})


def read_startup_view(state: Path) -> str:
    try:
        data = read_private(state / "desktop/last-view.json")
        view = json.loads(data or b"null")
        if isinstance(view, str) and view in STARTUP_VIEWS:
            return view
    except (OSError, ValueError, RecursionError, ReviewError):
        pass
    return "integrations"


def save_startup_view(state: Path, view: str) -> None:
    if view not in STARTUP_VIEWS:
        raise ValueError("Unknown desktop view")
    root = private_directory(state / "desktop")
    replace_private(root / "last-view.json", (json.dumps(view) + "\n").encode("utf-8"))
