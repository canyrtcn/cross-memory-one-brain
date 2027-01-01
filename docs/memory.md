# Memory

Choose a vault and open **Memory** in the sidebar.

## Projects

- Choose a project and open a note to read it alongside the list. Use **Next page** for long notes. An explicit parent link groups subprojects. Similar names alone do not merge them. A separately bound project stays selectable.
- **Review** checks the whole vault, including non-project notes. Compare the highlighted line with the dated update or open the related source. A higher version in a related note does not establish what you installed.
- To preview a supported correction, scan with **Wiki Gardener** and inspect the change before applying that suggestion alone. [How checks work](maintenance.md#checking-current-values)
- Browsing does not write notes, change folder bindings or send a project summary to an assistant. Existing MCP requests and explicit session settings continue to work independently.
- **Project link to review** shows unassigned decisions and project facts with a single matching link and a distinctive project name at the start. Scan with **Wiki Gardener**, check the source and target, then apply the selected link only if the note belongs there. This keeps the original file and makes the capture eligible for recent project context. It does not make the note an approved rule. A short response may show only the newest records.

## Find a note

Enter keywords such as “backup time” and press Enter. Up to 15 local results show matching text when available. Select a result to read it. A title or related match may have no exact sentence. If semantic search is configured, its separate button sends the question to the displayed provider. Keyword search stays on the device.

## Activity

Choose one connected app or Hermes profile and select **Enable history**. Activity starts with new calls. The open list refreshes automatically. Click a row for details. **Turn off and clear** asks for confirmation, then removes only that connection’s history.

- History is off by default. The last 30 calls recorded for a managed connection stay in CM1B’s local state outside the vault. Each entry contains time, CM1B version, action, outcome and, when available, a search result count or the length of the project context. It contains no prompts, file paths or note text. Capture requests classified as private are omitted. Other tools do not know whether a host chat is private. Leave history off if activity metadata is sensitive.
- **No project assigned** means the request reached CM1B. Check project bindings in **Settings**. A draft awaiting review has not changed the note. A tool returning a result does not establish that the assistant used it.
- The list covers CM1B tool calls from this version with a matching connection ID. Older processes, clients registered by hand, calls rejected before dispatch and the desktop connection test may leave no entry. Refresh the connection settings and reload the tools when convenient. History is best effort. A locked log cannot prevent a write.

## Shortcuts

Choose an action in **Shortcuts** and use **Copy request** with any connected assistant that can access CM1B recipes. Only the request goes to the clipboard. For native shortcuts, select a supported app, open **Set up shortcuts**, review the location and confirm. Start a new session. Return to the same screen to remove the six shortcuts. Edited or conflicting files stop the operation.

| Task | Shortcut | What to expect |
| --- | --- | --- |
| Find a decision | `cm1b-recall` | Answer with sources |
| Continue | `cm1b-resume` | Last decision and next step |
| Correct | `cm1b-correct` | Preview one change and ask before writing |
| Challenge | `cm1b-challenge` | Evidence for and against a proposal |
| Combine | `cm1b-synthesize` | Cited summary without merging files |
| Review | `cm1b-review` | Outdated decisions and missing evidence |

Use `$cm1b-resume` in [Codex](https://learn.chatgpt.com/docs/build-skills) or `/cm1b-resume` in [Claude Code](https://code.claude.com/docs/en/skills), [Hermes](https://hermesagent.com/docs/user-guide/features/skills) or [OpenCode](https://opencode.ai/docs/commands/). Availability depends on the client and profile. These are assistant instructions. Check the proposed edit before approving any write.

From a source installation, use the project Python in the repository root. Replace `codex` with `claude-code`, `hermes` or `opencode` as needed. The CLI targets the detected client and default profile. Use the desktop picker for a named profile. Installation and removal only preview the location until you add `--apply`.

```sh
python -B -m cm1b_install.shortcuts list
python -B -m cm1b_install.shortcuts show cm1b-resume
python -B -m cm1b_install.shortcuts install --client codex
python -B -m cm1b_install.shortcuts install --client codex --apply
python -B -m cm1b_install.shortcuts remove --client codex
```

## For assistants

Use `obsidian_project_context` as before. Follow the returned paths to the original notes when details matter. Check status and dates before treating a historical value as current. A missing project binding does not mean that a search failed.

Use `obsidian_list_skills` and `obsidian_get_skill` to read a recipe. The six shortcuts above are available alongside `cm1b-handoff`, `cm1b-review-plan`, `cm1b-summary`, `obsidian-find` and `obsidian-save`. For MCP requests, a custom recipe of the same name takes precedence. Reading a recipe grants no permissions and runs no commands.

<a id="turkce"></a>

## Türkçe

Kasayı seçip **Hafıza**’yı açın.

- **Projeler** bölümünde ana notu, kararları ve bağlı projeleri okuyun. Uzun notlarda **Sonraki sayfa** ile ilerleyin. Başlık benzerliği notları birleştirmez. Ayrı bir klasöre bağlanan proje seçilebilir kalır.
- **İncele** seçeneği tüm kasayı kapsar. Vurgulanan satırı tarihli güncellemeyle karşılaştırın veya ilişkili notu açın. Bir notta geçen yüksek sürüm numarası o sürümün kurulu olduğunu kanıtlamaz.
- **Wiki Bahçıvanı**’nda kasayı tarayın. Desteklenen bir düzeltme varsa önizlemeyi kontrol edip yalnızca o değişikliği uygulayın. Geçmiş kayıtlar korunur.
- **Not bul** alanına örneğin “yedekleme saati” yazıp Enter’a basın. İlk 15 sonucu ve varsa eşleşen satırları görürsünüz. Başlık veya ilişki üzerinden bulunan bir notta tam eşleşme olmayabilir. Kelime araması yereldir. Yapılandırdıysanız **Anlama göre ara** sorunuzu belirtilen sağlayıcıya gönderir.
- Notları görüntülemek bağlantıları değiştirmez, kasaya yazmaz ve asistana otomatik özet göndermez. Mevcut MCP istekleri ve önceden ayarlanmış oturum seçenekleri bağımsız çalışır.
- **Son işlemler** başlangıçta kapalıdır. Uygulama veya profil seçip **Geçmişi aç**’a basın. Yeni CM1B çağrıları geldikçe liste yenilenir. Son 30 işlemin zamanı, sürümü, türü, sonucu ve varsa sonuç sayısı veya yanıt uzunluğu cihazda kalır. Soru, not metni veya dosya yolu kaydedilmez. Eski bağlantılar görünmeyebilir. Bir yanıt dönmesi asistanın onu kullandığını kanıtlamaz. **Kapat ve temizle** yalnızca seçili bağlantının geçmişini siler.
- **Kısayollar** ile karar bulun, kaldığınız yerden devam edin, düzeltme hazırlayın, öneri değerlendirin, notları özetleyin veya projeyi inceleyin. **İsteği kopyala** ile talebi asistana yapıştırabilirsiniz. İsterseniz uygulamayı seçip **Kısayol ayarları** üzerinden altı kısayolu kurun veya kaldırın. Yeni oturumda Codex’te `$cm1b-resume`, Claude Code, Hermes ve OpenCode’da `/cm1b-resume` yazın. [Terminal örneklerinde](#shortcuts) kurma ve kaldırma komutları `--apply` eklenene kadar yalnızca önizleme gösterir.
