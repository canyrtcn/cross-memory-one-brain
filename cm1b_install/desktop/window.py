"""The CM1B desktop workspace and its connection controls."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, font, messagebox, ttk
import webbrowser

from payload.scripts.review_queue import Queue, ReviewError

from .appearance import button_style, combobox_style, composite_surface, glyph, repaint, round_panel, set_visible, set_widget_state
from .clients import Client, Desktop, find_clients
from .connections import Status, change_integration, client_status, validate_vault
from .localization import read_language, read_startup_view, save_language, save_startup_view, translate
from . import codex_restart, runtime_status
from .typography import Typography

# The paper and clay of the README system map, and the obsidian and copper of its hero.
PAPER = "#F8F4ED"
CARD = "#FFFCF7"
INK = "#242125"
MUTED = "#6D615C"
RULE = "#E5DDD2"
OUTLINE = "#94857A"
CLAY = "#9B5032"
CLAY_DEEP = "#824128"
SELECTED = "#EFE0D3"
RAIL = "#EEE7DF"
OBSIDIAN = "#252328"
GRAPHITE = "#201E23"
DARK_WELL = "#302D33"
DARK_LINE = "#4B464B"
ASH = "#C7B9B1"
COPPER = "#E3A784"
BRIGHT = "#FCF1E8"
ASSETS = Path(__file__).resolve().with_name("assets")
APP_ICON = ASSETS / "cm1b-app-icon.png.b64"
GITHUB_ICON = ASSETS / "github-mark.png.b64"
GITHUB_ICON_SIZES = (16, 20, 24, 28, 32, 40, 48)
GITHUB_PROFILE = "https://github.com/canyrtcn"
PROVIDER_ICONS = ("claude-code", "claude-desktop", "codex", "hermes", "antigravity", "opencode", "deepseek", "openclaw")
PROVIDER_ICON_SIZES = (16, 24, 30, 36, 42, 48, 60, 72)


def brand_window(root, size):
    logo = tk.PhotoImage(master=root, data=APP_ICON.read_text(encoding="ascii"), format="png")
    root.iconphoto(False, *(logo.subsample(factor) for factor in (8, 16, 32, 64)))
    return logo.subsample(max(1, round(logo.width() / size)))


@dataclass(frozen=True)
class Action:
    label: str
    operation: str
    vault: Path | None = None


def next_step(client: Client, status: Status, target: Path | None, vaults: list[Path], *, language="en") -> tuple[str, Action | None]:
    def t(message, **values):
        return translate(language, message, **values)

    choose = Action("Choose vault…", "choose")
    state = status.state
    if state == "Check settings":
        return f"{t(status.detail)} {t('Review the settings file, then refresh apps.')}".strip(), None
    if state == "Setup needed":
        return f"{t(status.detail)} {t('Refresh apps after setup.')}".strip(), None
    if not client.installed:
        return t("Install this app on this computer, then refresh apps."), None
    if target is not None and status.backup_vault is not None and target != status.backup_vault:
        return t("This Hermes profile is paired with another vault for backups. Choose its vault or a separate profile."), None
    if state == "Ready to install":
        if target is None:
            return t("Choose a target vault to install this connection."), choose
        return t("Set up this app to use {vault}.", vault=target.name or target), Action("Install connection", "install", target)

    saved = status.vault if status.vault in vaults else None
    if status.profile_issues and saved is not None and target in (None, saved):
        return t("Check the settings of these Hermes profiles before switching: {names}",
                 names=", ".join(status.profile_issues[:4])), None
    if (status.upgrade_available or status.profile_updates) and saved is not None and target in (None, saved):
        if status.guarded_upgrade:
            return t("This Hermes connection uses a guarded archive. Complete its verified upgrade first."), None
        guide = ("Update the connection now. Hermes can restart its background service with your permission when idle."
                 if client.kind == "hermes" else
                 "Update the settings for the next connection. Current sessions keep running.")
        return t(guide), Action("Update connection", "upgrade", saved)
    if state == "Needs repair":
        if target is None and saved is None:
            return t("Choose an existing vault folder to repair this connection."), choose
        guide = t("Rebuild this connection using the target vault." if target else
                  "Rebuild this connection using its configured vault.")
        return guide, Action("Repair connection", "connect", target or saved)
    if target is not None and target != status.vault:
        if state == "Disabled":
            return t("Enable this connection with {vault}.", vault=target.name or target), Action("Connect to target", "connect", target)
        return t("Switch this app to {vault}.", vault=target.name or target), Action("Switch vault", "connect", target)
    if state == "Disabled":
        if saved is None:
            return t("The saved vault folder is unavailable. Choose a target vault to reconnect."), choose
        return t("Enable this connection to use its saved vault again."), Action("Enable", "enable", saved)
    if status.name_update and saved is not None:
        return (t("The saved name is cm1b. Renaming it to CM1B keeps your vault and permissions."),
                Action("Use CM1B in Codex", "codex_name", saved))
    if status.needs_switch:
        active = status.other_version
        if client.kind == "codex":
            return t("An MCP session uses CM1B {version}. It may be a command-line job. "
                     "The next connection uses the saved settings.", version=active), None
        guide = t("One session uses CM1B {version}. You can keep working. New connections use the saved settings.",
                  version=active)
        return guide, Action("Restart service…", "restart_gateway", saved) if client.kind == "hermes" else None
    return t("Test the local server, then confirm its tools in your client."), None


def vault_order(vault: Path) -> tuple[str, str]:
    return vault.name.casefold(), str(vault).casefold()


def scan(desktop: Desktop, previous: Path | None) -> tuple[list[tuple[Client, Status]], list[Path], Path | None]:
    entries = [(client, client_status(desktop, client)) for client in find_clients(desktop)]
    candidates = set(desktop.vaults())
    candidates.update(status.vault for _, status in entries if status.vault is not None)
    if previous is not None:
        candidates.add(previous)
    available = {}
    for path in candidates:
        try:
            available[path] = validate_vault(desktop, path)
        except (OSError, ValueError, RuntimeError):
            continue
    vaults = sorted(set(available.values()), key=vault_order)
    active = {available[status.vault] for _, status in entries
              if status.state == "Connected" and status.vault in available}
    suggested = vaults if len(vaults) == 1 else active
    target = available.get(previous)
    if target is None and len(suggested) == 1:
        target = next(iter(suggested))
    return runtime_status.observe(desktop, entries), vaults, target


class NavigationButton(ttk.Button):
    """Translate captions supplied by workspace pages, including status counts."""

    def __init__(self, app, title, **options):
        self.app, self.caption = app, title
        self.full_image = options.get("image", "")
        super().__init__(app.rail, text=app.t(title), style="Navigation.TButton", **options)

    def configure(self, cnf=None, **kw):
        if "text" in kw:
            self.caption = kw["text"]
            kw["text"] = self.localized_caption()
        return super().configure(cnf, **kw)

    def localized_caption(self):
        title, suffix = self.caption.split(" (", 1) if " (" in self.caption else (self.caption, "")
        if self.app.compact:
            short = {"Pending Notes": ("Drafts", "Notlar"), "Wiki Gardener": ("Wiki", "Wiki"),
                     "Maintenance History": ("History", "Geçmiş"), "Integrations": ("Connect", "Bağlantı"),
                     "Updates": ("Updates", "Sürüm"), "Settings": ("Settings", "Ayarlar")}
            if title in short:
                return short[title][self.app.language == "tr"] + (f" ({suffix}" if suffix else "")
        return self.app.t(title) + (f" ({suffix}" if suffix else "")

    def relabel(self):
        super().configure(text=self.localized_caption())


class VersionPair(tk.Frame):
    """Show the running process separately from the endpoint for the next launch."""
    def __init__(self, parent, app):
        px = app.px
        super().__init__(parent, bg=DARK_WELL, padx=px(13), pady=px(8))
        self.columnconfigure((0, 2), weight=1, uniform="version")
        self.fields = []
        for col in (0, 2):
            caption = app.label(self, size=9, color=ASH, background=DARK_WELL)
            value = app.label(self, size=12, bold=True, color=BRIGHT, background=DARK_WELL)
            caption.grid(row=0, column=col, sticky="ew")
            value.grid(row=1, column=col, sticky="ew")
            self.fields.append((caption, value))
        tk.Frame(self, bg=DARK_LINE, width=1).grid(column=1, row=0, rowspan=2, sticky="ns", padx=px(12))

    def show(self, pair):
        for (caption, value), (key, text, color) in zip(self.fields, pair):
            caption.configure(text=key)
            value.configure(text=text, fg=color)


class InlinePrompt(tk.Frame):
    """In-page choices. No nested event loop or system dialog."""

    def __init__(self, app, title, description, actions, *, client=None, vault=None,
                 names=(), dismiss="Go back", on_cancel=None, gardener=False, versions=None):
        super().__init__(app.gardener if gardener else app.integrations, background=PAPER)
        self.app = app
        self.on_cancel = on_cancel
        self.buttons = {}
        px = app.px
        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)
        card = tk.Frame(self, background=OBSIDIAN, padx=px(24), pady=px(20))
        card.grid(row=0, column=0)
        round_panel(card, px(17), PAPER)
        card.columnconfigure(0, weight=1)
        context = tk.Frame(card, background=OBSIDIAN)
        context.grid(row=0, column=0, sticky="ew")
        if client:
            icon = app.images.get((client.kind, False))
            if icon:
                tk.Label(context, image=icon, background=OBSIDIAN, borderwidth=0).pack(
                    side="left", padx=(0, px(8)))
        scope = app.label(context, size=10, bold=True, background=OBSIDIAN, color=COPPER)
        name = client.name if client else app.t("Wiki Gardener" if gardener else "Integrations")
        if client and sum(c.name == client.name for c, _ in app.rows.values()) > 1:
            name += "  ·  " + app.t(client.scope)
        scope.configure(text=name)
        scope.pack(side="left")

        def line(row, text, *, heading=False):
            label = app.label(card, size=19 if heading else 11, display=heading,
                              background=OBSIDIAN, color=BRIGHT, bold=False)
            label.configure(text=text, wraplength=px(520))
            label.grid(row=row, column=0, sticky="ew", pady=(px(10), 0))
            return label

        self.heading = line(1, title, heading=True)
        if versions:
            self.versions = VersionPair(card, app)
            self.versions.grid(row=2, column=0, sticky="ew", pady=(px(13), px(2)))
            self.versions.show(versions)
        self.description = line(3, description)
        if vault:
            target = tk.Frame(card, background=OBSIDIAN)
            target.grid(row=4, column=0, sticky="ew", pady=(px(12), 0))
            target.columnconfigure(1, weight=1)
            caption = app.label(target, size=9, bold=True, color=BRIGHT, background=OBSIDIAN)
            caption.configure(text=app.t("Vault"))
            caption.grid(row=0, column=0, padx=(0, px(8)))
            self.path, field = app.path_field(target, dark=True, fixed=str(vault))
            field.grid(row=0, column=1, sticky="ew")
        if names:
            self.names = line(4, "  ·  ".join(names))
            self.names.configure(foreground=COPPER, font=app.face(10, bold=True))

        tk.Frame(card, background=DARK_LINE, height=1).grid(
            row=5, column=0, sticky="ew", pady=(px(18), px(14)))
        bar = tk.Frame(card, background=OBSIDIAN)
        bar.grid(row=6, column=0, sticky="ew")
        bar.columnconfigure(1, weight=1)
        cancel = ttk.Button(bar, text=app.t(dismiss), style="Reader.TButton",
                            command=app.dismiss_connection)
        cancel.grid(row=0, column=0, sticky="w", padx=(0, px(12)))
        self.buttons[dismiss] = cancel
        for index, (key, command) in enumerate(actions):
            button = ttk.Button(bar, text=app.t(key), style="Reader.TButton" if index else "Primary.TButton",
                                command=lambda fn=command: self.accept(fn))
            button.grid(row=0, column=3-index, sticky="e", padx=(px(8), 0))
            self.buttons[key] = button

        def resize(event):
            # Account for platform fonts and narrower workspaces at high DPI.
            width = min(px(520), max(px(260), event.width - px(56)))
            for label in (self.heading, self.description, getattr(self, "names", None)):
                if label is not None:
                    app.wrap(label, width)
            card.columnconfigure(0, minsize=width)
            stacked = sum(b.winfo_reqwidth() for b in self.buttons.values()) + px(30) > width
            if versions:
                card.configure(pady=px(10 if event.height < px(396) else 20))
            if len(actions) == 2 or gardener or versions:
                cancel.grid_configure(row=1 if stacked else 0, columnspan=4 if stacked else 1,
                                      pady=(px(6) if stacked else 0, 0))

        self.bind("<Configure>", resize)
        if gardener:
            self.place(x=0, y=0, relwidth=1, relheight=1)
        else:
            self.grid(row=0, column=0, sticky="nsew")
        cancel.focus_set()

    def accept(self, command):
        if self.app.connection_prompt is self and not self.app.busy:
            self.app.dismiss_connection(accepted=True)
            command()


class IntegrationWindow:
    def __init__(self, root: tk.Tk, desktop: Desktop):
        self.root, self.desktop = root, desktop
        self.language = read_language(desktop.state_dir)
        self.startup_view = read_startup_view(desktop.state_dir)
        self._captions = {}
        self.aqua_menu = None
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.busy = False
        self.close_after_index = False
        self.connection_prompt = None
        self.vault: Path | None = None
        self.vaults: list[Path] = []
        self.rows: dict[str, tuple[Client, Status]] = {}
        self.route_labels = {}
        from .updates import ROOT, project_data
        self.package_version = project_data(ROOT)[1]
        typography = Typography(root)
        self.family, self.display_family = typography.family, typography.display_family
        self.face, self.font_size, self.scale = typography.face, typography.size, typography.scale
        self.path_font = font.Font(root=root, family=self.family, size=self.font_size(9))
        self.list_font = font.Font(root=root, family=self.family, size=self.font_size(10))
        self.window_title()
        width = min(self.px(1180), round(root.winfo_screenwidth() * 0.94))
        height = min(self.px(768), round(root.winfo_screenheight() * 0.90))
        self.initial_size = width, height
        # Center only the initial window. Restores retain the user's position.
        left = (root.winfo_screenwidth() - width) // 2
        top = (root.winfo_screenheight() - height) // 2
        root.geometry(f"{width}x{height}+{max(0, left)}+{max(0, top)}")
        self._center_on_map = root.tk.call("tk", "windowingsystem") == "win32"
        root.minsize(min(width, self.px(690)), min(height, self.px(600)))
        root.configure(background=PAPER)
        from .background import Background
        self.background = Background(self)
        root.protocol("WM_DELETE_WINDOW", self.background.hide_or_close)
        self.styles()
        self.logo = brand_window(root, self.px(41))
        self.images = self.make_images()
        self._gateway_refresh = None
        self._codex_refresh = None
        self._paint_job = None
        self._reveal_job = None
        self._reveal_guard = None
        self._shown_page = self._swap_job = None
        self._swapping = False
        self.build()
        if root.tk.call("tk", "windowingsystem") == "win32":
            # DWM may expose unpainted native children before Tk drains Expose.
            # Hide only while mapped surfaces are being prepared, never on resize.
            if not root.winfo_ismapped():
                self._conceal()
            root.bind("<Unmap>", self._conceal, add="+")
            root.bind("<Map>", self._restored, add="+")
        self.window_menu()
        self.refresh()
        self.review_timer = root.after(750, self.poll_reviews)
        root.bind("<Destroy>", self.window_destroyed, add="+")

    def window_menu(self) -> None:
        self.root.bind("<F11>", self.toggle_fullscreen)
        if self.root.tk.call("tk", "windowingsystem") == "aqua":
            window = tk.Menu(self.root)
            view = tk.Menu(window, tearoff=False)
            view.add_command(label=self.t("Full Screen"), command=self.toggle_fullscreen, accelerator="Ctrl+Cmd+F")
            view.add_command(label=self.t("Exit Full Screen"), command=self.exit_fullscreen, accelerator="Esc")
            window.add_cascade(label=self.t("View"), menu=view)
            self.aqua_menu = window, view
            self.root.configure(menu=window)
            self.root.bind("<Control-Command-f>", self.toggle_fullscreen)
        self.root.bind("<Escape>", self.exit_fullscreen)
        self.root.bind("<Control-Tab>", self.switch_view)
        self.root.bind("<Control-Shift-Tab>", self.switch_view)

    def switch_view(self, _event=None) -> str:
        destination = self.integrations if self.active_view is self.review else self.review
        self.open_view(destination)
        self.navigation[destination].focus_set()
        return "break"

    def toggle_fullscreen(self, _event=None) -> str:
        fullscreen = not self.root.attributes("-fullscreen")
        self.root.attributes("-fullscreen", fullscreen)
        self.fullscreen_button.configure(text=self.t("Exit full screen" if fullscreen else "Full screen"))
        return "break"

    def exit_fullscreen(self, _event=None) -> str | None:
        if self.connection_prompt is not None:
            self.dismiss_connection()
            return "break"
        if self.root.attributes("-fullscreen"):
            return self.toggle_fullscreen()
        return None

    def poll_reviews(self) -> None:
        self.review.refresh(background=True)
        self.review_timer = self.root.after(20000, self.poll_reviews)

    def _cancel_reveal(self):
        for job in (self._paint_job, self._reveal_job, self._reveal_guard):
            if job is not None:
                self.root.after_cancel(job)
        self._paint_job = self._reveal_job = self._reveal_guard = None

    def _conceal(self, event=None):
        if event is not None and event.widget is not self.root:
            return
        self._cancel_reveal()
        self.root.attributes("-alpha", 0)

    def _restored(self, event):
        if event.widget is not self.root or self._paint_job is not None:
            return
        self._cancel_reveal()
        if self._center_on_map:
            self._center_on_map = False
            from .appearance import center_window
            center_window(self.root)
        # Fail open if continuous input prevents the idle queue from draining.
        self._reveal_guard = self.root.after(2500, self._reveal)
        self._paint_job = self.root.after_idle(self._paint_frame)

    def _paint_frame(self, final=False):
        self._paint_job = None
        self.root.update_idletasks()
        if not self.root.winfo_exists() or not self.root.winfo_ismapped():
            return
        repaint(self.root, invalidate=False)
        # Give native paint events and Tk's deferred drawing an event turn each.
        self._reveal_job = self.root.after(0, self._after_frame, final)

    def _after_frame(self, final):
        self._reveal_job = None
        if final:
            self._paint_job = self.root.after_idle(self._reveal)
        else:
            self._paint_job = self.root.after_idle(self._paint_frame, True)

    def _reveal(self):
        self._cancel_reveal()
        if self.root.winfo_ismapped():
            self.root.attributes("-alpha", 1)

    def window_destroyed(self, event) -> None:
        if event.widget is self.root:
            self._cancel_reveal()
            if self._gateway_refresh is not None:
                self.root.after_cancel(self._gateway_refresh)
            if self._codex_refresh is not None:
                self.root.after_cancel(self._codex_refresh)
            if self._swap_job is not None:
                self.root.after_cancel(self._swap_job)
            self.background.stop()
            self.root.after_cancel(self.review_timer)
            self.review.close()
            self.gardener.close()
            self.history.close()
            self.updates.close()
            self.settings.close()

    def px(self, pixels: int) -> int:
        return round(pixels * self.scale)

    def t(self, message: str, **values) -> str:
        return translate(self.language, message, **values)

    def window_title(self) -> None:
        title = f"CM1B {self.package_version} — Cross Memory One Brain"
        if self.desktop.sandbox is not None:
            title += " · " + self.t("Sandbox preview")
        self.root.title(title)

    def caption(self, widget, text):
        self._captions[widget] = text
        widget.configure(text=self.t(text))
        return widget

    def change_language(self, language: str) -> None:
        if language == self.language:
            return

        def changed(_):
            self.language = language
            if self.background.process:
                self.background.disconnect()
                self.background.connect()
            self.window_title()
            for widget, text in self._captions.items():
                widget.configure(text=self.t(text))
            for button in self.navigation.values():
                button.relabel()
            self.review.relabel()
            self.gardener.relabel()
            self.history.relabel()
            self.updates.relabel()
            if self.aqua_menu is not None:
                menu, view = self.aqua_menu
                menu.entryconfigure(menu.index("end"), label=self.t("View"))
                view.entryconfigure(0, label=self.t("Full Screen"))
                view.entryconfigure(1, label=self.t("Exit Full Screen"))
            full = self.root.attributes("-fullscreen")
            self.fullscreen_button.configure(text=self.t("Exit full screen" if full else "Full screen"))
            for item, (_, status) in self.rows.items():
                self.apps.set(item, "status", self.status_text(status))
            self.app_count.set(self.t("{count} detected", count=sum(client.installed for client, _ in self.rows.values())))
            self.notice_text("Display language changed.")

        self.run(lambda: save_language(self.desktop.state_dir, language), changed,
                 "Saving your language preference…", "Could not save the language preference.")

    def label(self, parent, text="", *, variable=None, size=10, bold=False, display=False, color=INK, background=CARD):
        label = tk.Label(parent, textvariable=variable, anchor="w", justify="left",
                         font=self.face(size, bold=bold, display=display),
                         foreground=color, background=background, padx=0, pady=0)
        return self.caption(label, text) if text and variable is None else label

    def styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=self.face(10), foreground=INK, background=CARD,
                        selectbackground=CLAY, selectforeground=BRIGHT)
        style.map(".", selectbackground=[("!focus", CLAY)], selectforeground=[("!focus", BRIGHT)])
        self.root.option_add("*Text.selectBackground", CLAY)
        self.root.option_add("*Text.selectForeground", BRIGHT)
        self.root.option_add("*Text.inactiveSelectBackground", CLAY_DEEP)
        self.root.option_add("*Listbox.selectBackground", CLAY)
        self.root.option_add("*Listbox.selectForeground", CARD)
        self.root.option_add("*Listbox.selectBorderWidth", 0)
        style.configure("TFrame", background=CARD)
        for seq in ("<MouseWheel>", "<Button-4>", "<Button-5>"):
            try:
                self.root.unbind_class("TCombobox", seq)
            except tk.TclError:
                pass
        for name, ground, fill in (("Updates.TCheckbutton", PAPER, CARD), ("Card.TCheckbutton", CARD, PAPER)):
            style.configure(name, background=ground, foreground=INK, font=self.face(10),
                            indicatorsize=self.px(13), indicatormargin=(1, 1, self.px(4), 1),
                            indicatorforeground=BRIGHT, upperbordercolor=OUTLINE, lowerbordercolor=OUTLINE)
            style.map(name, background=[("disabled", ground), ("!disabled", ground)],
                      foreground=[("disabled", MUTED), ("!disabled", INK)],
                      indicatorbackground=[("disabled", "selected", MUTED), ("disabled", RULE),
                                           ("pressed", CLAY_DEEP), ("selected", CLAY), ("!selected", fill)])
        style.configure("Backup.TEntry", padding=self.px(6), fieldbackground=PAPER, foreground=INK, insertcolor=INK,
                        bordercolor=RULE, lightcolor=RULE, darkcolor=RULE)
        style.map("Backup.TEntry", bordercolor=[("focus", CLAY)], lightcolor=[("focus", CLAY)],
                  darkcolor=[("focus", CLAY)])
        small = (self.px(9), self.px(5))
        route_padding = (self.px(4), self.px(5))
        regular = (self.px(13), self.px(8))
        disabled = ("disabled", DARK_WELL, DARK_WELL, 0)
        quiet_surfaces = ((None, RAIL, RAIL, 0), ("disabled", PAPER, RULE, 1),
                          ("focus", CARD, CLAY, 2), ("pressed", SELECTED, CLAY, 1),
                          ("active", SELECTED, SELECTED, 0))
        primary_surfaces = ((None, COPPER, COPPER, 0), disabled,
                            ("focus", COPPER, BRIGHT, 2), ("active", "#F2BA97", "#F2BA97", 0))
        paper_primary_surfaces = ((None, COPPER, COPPER, 0), ("disabled", RULE, RULE, 0),
                                  ("focus", COPPER, CLAY, 2), ("active", "#F2BA97", "#F2BA97", 0))
        self.style_images = []
        for name, size, padding, color, surfaces, changes, outer in (
            ("Quiet", 10, regular, INK, quiet_surfaces, (("disabled", MUTED),), PAPER),
            ("CardQuiet", 10, regular, INK, quiet_surfaces, (("disabled", MUTED),), CARD),
            ("Primary", 10, (self.px(16), self.px(9)), GRAPHITE, primary_surfaces, (("disabled", ASH),), OBSIDIAN),
            ("PaperPrimary", 10, (self.px(16), self.px(8)), GRAPHITE, paper_primary_surfaces, (("disabled", MUTED),), PAPER),
            ("Route", 9, route_padding, GRAPHITE, paper_primary_surfaces, (("disabled", MUTED),), PAPER),
            ("RouteSelected", 9, route_padding, GRAPHITE, paper_primary_surfaces, (("disabled", MUTED),), SELECTED),
            ("Update", 10, (self.px(16), self.px(9)), GRAPHITE, primary_surfaces, (("disabled", ASH),), CARD),
            ("Reader", 10, regular, BRIGHT, ((None, DARK_WELL, DARK_WELL, 0), disabled,
                                           ("focus", DARK_WELL, COPPER, 2), ("active", DARK_LINE, DARK_LINE, 0)),
             (("disabled", "#9E9291"),), OBSIDIAN),
            ("Profile", 9, small, MUTED, ((None, PAPER, PAPER, 0), ("focus", CARD, CLAY, 2),
                                          ("active", SELECTED, SELECTED, 0)), (("active", INK),), PAPER),
            ("Navigation", 10, regular, MUTED, ((None, RAIL, RAIL, 0),
                                                ("focus selected", CARD, CLAY, 2),
                                                ("focus", PAPER, CLAY, 2),
                                                ("selected", CARD, CARD, 0),
                                                ("active", PAPER, PAPER, 0)), (("selected", INK),), RAIL),
        ):
            self.style_images.extend(button_style(style, self.root, name, max(4, self.px(10)), padding,
                                                   self.face(size, bold=True), color, surfaces, changes, outer=outer))
        for name, ground in (("Primary", OBSIDIAN), ("PaperPrimary", PAPER), ("Update", CARD), ("Reader", OBSIDIAN),
                             ("Quiet", PAPER), ("CardQuiet", CARD), ("Navigation", RAIL), ("Profile", PAPER),
                             ("Route", PAPER), ("RouteSelected", SELECTED)):
            style.map(f"{name}.TButton", background=[("disabled", ground), ("!disabled", ground)])
        style.configure("Navigation.TButton", anchor="w")
        for name, palette in (("Vault", (PAPER, CARD, INK, CLAY, RAIL)),
                              ("Card", (CARD, CARD, INK, CLAY, RAIL)),
                              ("Reader", (OBSIDIAN, DARK_WELL, BRIGHT, COPPER, DARK_WELL))):
            self.style_images.extend(combobox_style(style, self.root, name, max(4, self.px(9)),
                                                     self.face(10), (self.px(9), self.px(6)), palette))
        style.configure("ComboboxPopdownFrame", bordercolor=OUTLINE)
        self.root.option_add("*TCombobox*Listbox.font", self.face(10))
        self.root.option_add("*TCombobox*Listbox.background", CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", INK)
        for name, height in (("Apps.Treeview", 56), ("Review.Treeview", 51), ("Memory.Treeview", 38)):
            style.layout(name, [("Treeview.treearea", {"sticky": "nswe"})])
            style.configure(name, font=self.face(10), rowheight=self.px(height), background=PAPER,
                            fieldbackground=PAPER, foreground=INK, borderwidth=0, relief="flat")
            style.map(name, background=[("selected", SELECTED)], foreground=[("selected", CLAY_DEEP)])
            style.layout(f"{name}.Item", [("Treeitem.padding", {"sticky": "nswe", "children": [
                ("Treeitem.image", {"side": "left", "sticky": ""}), ("Treeitem.text", {"sticky": "w"})]})])
        style.layout("Apps.Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("Vertical.Scrollbar.thumb", {"sticky": "nswe"})]})])
        style.configure("Apps.Vertical.TScrollbar", background=OUTLINE, troughcolor=PAPER,
                        arrowsize=self.px(8), borderwidth=0, lightcolor=OUTLINE, darkcolor=OUTLINE)
        style.map("Apps.Vertical.TScrollbar", background=[("pressed", CLAY_DEEP), ("active", MUTED)])
        style.layout("Ink.Vertical.TScrollbar", style.layout("Apps.Vertical.TScrollbar"))
        style.configure("Ink.Vertical.TScrollbar", background=ASH, troughcolor=OBSIDIAN,
                        arrowsize=self.px(5), borderwidth=0, lightcolor=ASH, darkcolor=ASH)
        style.configure("Work.Horizontal.TProgressbar", background=CLAY, troughcolor=SELECTED,
                        bordercolor=SELECTED, lightcolor=CLAY, darkcolor=CLAY, thickness=self.px(4))

    def make_images(self) -> dict[tuple[str, bool], tk.PhotoImage]:
        images = {(name, False): glyph(self.root, name, self.px(size), CLAY if name != "expand" else INK,
                                       background=PAPER if name == "vault" else None)
                  for name, size in (("vault", 21), ("notes", 18), ("garden", 18), ("link", 18),
                                     ("memory", 18), ("history", 18), ("expand", 15))}
        note = images["notes", False]
        note_row = tk.PhotoImage(master=self.root, width=self.px(36), height=note.height())
        self.root.tk.call(note_row, "copy", note, "-to", self.px(8), 0)
        images["draft", False] = note_row

        # Each asset contains antialiased sizes from left to right for Tk's DPI scales.
        size = min(PROVIDER_ICON_SIZES, key=lambda value: abs(value - self.px(24)))
        offset = sum(value for value in PROVIDER_ICON_SIZES if value < size)
        left, top = self.px(10), self.px(9)
        for name in PROVIDER_ICONS:
            path = ASSETS / "providers" / f"{name}.png.b64"
            try:
                logo = tk.PhotoImage(master=self.root, data=path.read_text(encoding="ascii"), format="png")
            except (OSError, UnicodeError, tk.TclError):
                logo = None
            icon = tk.PhotoImage(master=self.root, width=self.px(48), height=size + top * 2)
            if logo is not None:
                self.root.tk.call(icon, "copy", logo, "-from", offset, 0, offset + size, size,
                                  "-to", left, top, "-compositingrule", "overlay")
            images[name, False] = icon
        return images

    def build(self) -> None:
        pad = self.px(28)
        from .gardener_panel import GardenerPanel
        from .history_panel import HistoryPanel
        from .review_panel import ReviewPanel
        from .settings_panel import SettingsPanel
        from .updates_panel import UpdatesPanel

        self.compact: bool | None = None
        self.short_window: bool | None = None
        self.page_titles = []
        self.active_view: tk.Frame | None = None
        self.rail = tk.Frame(self.root, background=RAIL, padx=self.px(16), pady=self.px(13))
        self.main = main = tk.Frame(self.root, background=PAPER, padx=pad, pady=self.px(16))
        main.columnconfigure(0, weight=1)
        main.rowconfigure(1, weight=1)
        self.build_vault(main)

        self.views = views = tk.Frame(main, background=PAPER)
        views.grid(row=1, column=0, sticky="nsew")
        views.columnconfigure(0, weight=1)
        views.rowconfigure(0, weight=1)
        self.integrations = tk.Frame(views, background=PAPER)
        self.integrations.columnconfigure(0, weight=1)
        self.integrations.rowconfigure(0, weight=1)
        self.connection_content = integrations = tk.Frame(self.integrations, background=PAPER)
        integrations.grid(row=0, column=0, sticky="nsew")
        integrations.columnconfigure(0, weight=1)
        integrations.rowconfigure(1, weight=1)

        self.integrations_heading = heading = self.page_heading(integrations, "Integrations")
        self.memory_panel = None
        self.memory = tk.Frame(views, background=PAPER)
        self.memory.columnconfigure(0, weight=1)
        self.memory.rowconfigure(0, weight=1)
        self.memory_hint = self.caption(self.label(self.memory, background=PAPER, color=MUTED),
                                        "Choose a vault above to see its projects.")
        self.memory_hint.grid(row=0, column=0)
        self.memory_project = None
        self.refresh_button = self.caption(ttk.Button(heading, command=self.refresh, style="Quiet.TButton"), "Refresh apps")
        self.review_connections = ttk.Button(heading, command=lambda: self.updates.review_paths(),
                                             style="PaperPrimary.TButton")
        self.review_connections.grid(row=0, column=1, sticky="e", padx=(0, self.px(8)))
        self.review_connections.grid_remove()
        self.update_all = self.caption(ttk.Button(heading, command=self.update_all_connections,
                                                  style="PaperPrimary.TButton"), "Update all")
        self.update_all.grid(row=0, column=2, sticky="e", padx=(0, self.px(8)))
        self.update_all.grid_remove()
        self.refresh_button.grid(row=0, column=4, sticky="e")
        guide = self.label(heading, "Choose your vault above, then select an app to connect or manage.",
                           size=11, color=MUTED, background=PAPER)
        guide.grid(row=1, column=0, columnspan=5, sticky="ew", pady=(self.px(5), 0))
        guide.bind("<Configure>", lambda event: self.wrap(guide, event.width))

        workspace = tk.Frame(integrations, background=PAPER)
        workspace.grid(row=1, column=0, sticky="nsew")
        # Hold both edges in place as profile paths, hints and actions change.
        workspace.columnconfigure(0, weight=43, uniform="client", minsize=self.px(248))
        workspace.columnconfigure(1, weight=57, uniform="client", minsize=self.px(312))
        workspace.rowconfigure(0, weight=1)
        workspace.grid_propagate(False)
        self.build_apps(workspace)
        self.build_inspector(workspace)

        self.review = ReviewPanel(views, self)
        self.gardener = GardenerPanel(views, self)
        self.history = HistoryPanel(views, self)
        self.updates = UpdatesPanel(views, self)
        self.settings = SettingsPanel(views, self)
        self.build_navigation()
        # The viewport holds the shell geometry while the selected page is mapped.
        gate = self.root.register(self.page_takefocus)
        for page in self.navigation:
            controls = list(page.winfo_children())
            while controls:
                control = controls.pop()
                controls.extend(control.winfo_children())
                original = str(control.cget("takefocus"))
                if original != "0":
                    control.configure(takefocus=(gate, str(page), original))
        self.root.bind("<Configure>", self.resize_workspace, add="+")
        self.resize_workspace()

        footer = tk.Frame(main, background=PAPER, pady=self.px(5))
        footer.grid(row=2, column=0, sticky="ew", pady=(self.px(7), 0))
        footer.columnconfigure(0, weight=1)
        self.feedback = tk.StringVar()
        self.notice = self.label(footer, variable=self.feedback, color=MUTED, size=9, background=PAPER)
        self.notice.grid(row=0, column=0, sticky="ew")
        self.progress = ttk.Progressbar(footer, style="Work.Horizontal.TProgressbar", mode="indeterminate",
                                        length=self.px(72))
        self.progress.grid(row=0, column=1, sticky="e", padx=(self.px(12), 0))
        self.progress.grid_remove()
        self.notice.bind("<Configure>", lambda event: self.wrap(self.notice, event.width))

        marks = tk.PhotoImage(master=self.root, data=GITHUB_ICON.read_text(encoding="ascii"), format="png")
        size = min(GITHUB_ICON_SIZES, key=lambda value: abs(value - self.px(16)))
        offset = sum(value for value in GITHUB_ICON_SIZES if value < size)
        self.github_icon = tk.PhotoImage(master=self.root, width=size, height=size)
        self.root.tk.call(self.github_icon, "copy", marks, "-from", offset, 0, offset + size, size)
        self.github_button = ttk.Button(footer, text="GitHub", image=self.github_icon,
                                        compound="left", cursor="hand2", style="Profile.TButton",
                                        command=self.open_github_profile)
        self.github_button.grid(row=0, column=2, sticky="e", padx=(self.px(12), 0))
        self.open_view(self.pages[self.startup_view])

    def page_heading(self, parent, title: str) -> tk.Frame:
        heading = tk.Frame(parent, background=PAPER)
        heading.grid(row=0, column=0, sticky="ew", pady=(self.px(5), self.px(17)))
        heading.columnconfigure(0, weight=1)
        display = self.label(heading, title, size=30, display=True, background=PAPER)
        display.grid(row=0, column=0, sticky="w")
        self.page_titles.append(display)
        return heading

    def build_navigation(self) -> None:
        self.brand = tk.Frame(self.rail, background=RAIL)
        tk.Label(self.brand, image=self.logo, background=RAIL, borderwidth=0).grid(row=0, column=0, rowspan=2)
        self.label(self.brand, "CM1B", size=14, bold=True, color=INK, background=RAIL).grid(
            row=0, column=1, sticky="sw", padx=(self.px(10), 0))
        self.brand_subtitle = self.label(self.brand, "Cross Memory\nOne Brain", size=8, color=MUTED, background=RAIL)
        self.brand_subtitle.configure(justify="left")
        self.brand_subtitle.grid(row=1, column=1, sticky="nw", padx=(self.px(10), 0))
        self.pages = {"integrations": self.integrations, "pending-notes": self.review,
                      "gardener": self.gardener, "memory": self.memory, "history": self.history,
                      "updates": self.updates, "settings": self.settings}
        self.navigation = {}
        for page, title, icon in ((self.review, "Pending Notes", "notes"),
                                  (self.gardener, "Wiki Gardener", "garden"),
                                  (self.integrations, "Integrations", "link"),
                                  (self.memory, "Memory", "memory"),
                                  (self.history, "Maintenance History", "history"),
                                  (self.updates, "Updates", None), (self.settings, "Settings", None)):
            options = {"image": self.images[icon, False], "compound": "left"} if icon else {}
            self.navigation[page] = NavigationButton(self, title, command=lambda page=page: self.open_view(page), **options)

    def resize_workspace(self, event=None) -> None:
        if event is not None and event.widget is not self.root:
            return
        width, height = (event.width, event.height) if event is not None else self.initial_size
        compact = width < self.px(980)
        short = height < self.px(618)
        if compact == self.compact and short == self.short_window:
            return
        if short != self.short_window:
            self.short_window = short
            self.rail.configure(pady=self.px(7 if short else 12))
            self.vault_bar.configure(pady=self.px(5 if short else 8))
            self.views.grid_configure(pady=(self.px(9 if short else 12), 0))
            for heading in (self.integrations_heading, self.review.heading, self.gardener.heading,
                            self.history.heading, self.updates.heading, self.settings.heading):
                if heading is self.review.heading and self.review.ai:
                    continue
                heading.grid_configure(pady=(self.px(3 if short else 5), self.px(11 if short else 17)))
        self.main.configure(pady=self.px(9 if short else 12 if compact else 16))
        if compact == self.compact:
            return
        self.compact = compact
        for title in self.page_titles:
            title.configure(font=self.face(25 if compact else 30, display=True))
        self.root.columnconfigure(0, weight=int(compact), minsize=0 if compact else self.px(205))
        self.root.columnconfigure(1, weight=int(not compact))
        self.root.rowconfigure(0, weight=int(not compact))
        self.root.rowconfigure(1, weight=int(compact))
        self.rail.configure(width=self.px(205))
        self.rail.grid_propagate(compact)
        self.rail.grid(row=0, column=0, sticky="nsew")
        self.main.grid(row=int(compact), column=int(not compact), sticky="nsew")
        self.main.configure(padx=self.px(18 if compact else 28))
        self.rail.columnconfigure(0, weight=int(not compact))
        self.rail.columnconfigure(len(self.navigation) + 1, weight=int(compact))
        self.brand.grid(row=0, column=0, sticky="w", padx=self.px(3),
                        pady=(0, 0 if compact else self.px(25)))
        if compact:
            self.brand_subtitle.grid_remove()
            self.brand.grid_remove()
        else:
            self.brand_subtitle.grid()
        for index, button in enumerate(self.navigation.values(), start=1):
            button.configure(image="" if compact else button.full_image)
            button.relabel()
            button.grid(row=0 if compact else index, column=index if compact else 0, sticky="ew",
                        padx=(self.px(3) if compact else 0, 0), pady=(0, 0 if compact else self.px(5)))

    def page_takefocus(self, page: str, original: str, widget: str) -> str:
        if str(self.active_view) != page or self.connection_prompt is not None:
            return "0"
        if original in ("", "0", "1"):
            return original
        return str(self.root.tk.call(*self.root.tk.splitlist(original), widget))

    def open_memory(self):
        if self.active_view is not self.memory or self.memory_panel or self.busy or not self.vault:
            return
        from .memory_panel import MemoryPanel
        self.memory_hint.grid_remove()
        self.memory_panel = MemoryPanel(self)
        self.memory_panel.grid(row=0, column=0, sticky="nsew")
        self.memory_panel.select_tab(0)

    def close_memory(self):
        if self.memory_panel:
            self.memory_panel.destroy()
            self.memory_panel = None
            self.memory_hint.grid()

    def open_view(self, selected: tk.Frame) -> None:
        self.dismiss_connection()
        previous = self.active_view
        if previous is selected:
            return
        focus = self.root.focus_get() if previous is not None else None
        self.active_view = selected
        if self._swap_job is not None:
            self.root.after_cancel(self._swap_job)
            self._swap_job = None
        if previous is not None and previous is not self._shown_page:
            previous.place_forget()
        # Keep the last complete frame underneath until Tk has laid out and
        # painted the incoming controls. Block clicks on unseen controls.
        stage = (self._shown_page is not None and self._shown_page is not selected
                 and self.views.winfo_viewable() and composite_surface(selected, opacity=1))
        if stage or self._swapping:
            self._set_swapping(stage)
        if not stage:
            if self._shown_page is not None and self._shown_page is not selected:
                self._shown_page.place_forget()
            self._shown_page = selected
            composite_surface(selected)
        selected.place(x=0, y=0, relwidth=1, relheight=1)
        selected.lift()
        if previous is self.memory and not stage:
            self.close_memory()
        if previous is self.review:
            self.review.cancel_read()
        if focus is not None and (focus is previous or str(focus).startswith(str(previous) + ".")):
            self.navigation[selected].focus_set()
        for view, button in self.navigation.items():
            button.state(["selected" if view is selected else "!selected"])
        if not self.busy:
            self.notice_text({
                self.review: "Select a draft to see its content and suggested destination.",
                self.gardener: "Wiki Gardener reviews existing notes. You choose which changes to apply.",
                self.updates: "Check for a new release or open the release notes.",
            }.get(selected, ""))
        if selected is self.review:
            self.review.refresh_controls()
            # The hidden view may have cached the same vault before a new draft
            # arrived. Refresh the list on entry; the archive signature still
            # allows reuse of the last successful provider check.
            self.review.refresh(force=self.review.vault != self.vault)
        elif selected is self.memory:
            self.open_memory()
        elif selected is self.gardener:
            self.gardener.set_vault(self.vault)
            self.gardener.sync(force=True)
        elif selected is self.history:
            self.history.sync(force=True)
        elif selected is self.settings:
            self.settings.sync()
        if stage:
            self._swap_job = self.root.after_idle(self._layout_ready)

    def _set_swapping(self, swapping):
        # Disable just the Windows page host. The sidebar remains usable, so
        # another choice can cancel the incoming page before it is revealed.
        from ctypes import windll, wintypes
        windll.user32.EnableWindow(wintypes.HWND(self.views.winfo_id()), not swapping)
        self._swapping = swapping

    def _layout_ready(self, final=False):
        # Windows queues Expose events after native painting. A second pass
        # handles wrapping and any resizes triggered by the first Tk draw.
        self._swap_job = None
        incoming = self.active_view
        incoming.update_idletasks()
        if self.active_view is not incoming or not incoming.winfo_exists():
            return
        repaint(incoming, invalidate=False)
        self._swap_job = self.root.after(0, self._paint_ready, final)

    def _paint_ready(self, final):
        if final:
            self._swap_job = self.root.after_idle(self._show_page)
        else:
            self._swap_job = self.root.after_idle(self._layout_ready, True)

    def _show_page(self):
        self._swap_job = None
        composite_surface(self.active_view)
        self._shown_page.place_forget()
        self._shown_page = self.active_view
        if self.active_view is not self.memory:
            self.close_memory()
        self._set_swapping(False)

    def show_pending_count(self, count: int) -> None:
        self.navigation[self.review].configure(text=f"Pending Notes ({count})" if count else "Pending Notes")

    def show_gardener_count(self, count: int) -> None:
        self.navigation[self.gardener].configure(text=f"Wiki Gardener ({count})" if count else "Wiki Gardener")

    def build_vault(self, main: tk.Frame) -> None:
        self.vault_bar = panel = tk.Frame(main, background=PAPER, pady=self.px(8))
        panel.grid(row=0, column=0, sticky="ew")
        panel.columnconfigure(2, weight=1)
        tk.Label(panel, image=self.images["vault", False], borderwidth=0, background=PAPER).grid(
            row=0, column=0, sticky="w", padx=(0, self.px(7)))
        self.label(panel, "Vault", size=10, bold=True, background=PAPER).grid(
            row=0, column=1, sticky="w", padx=(0, self.px(12)))

        self.vault_picker = ttk.Combobox(panel, state="readonly", width=1, style="Vault.TCombobox",
                                         font=self.face(10))
        self.vault_picker.grid(row=0, column=2, sticky="ew")
        self.vault_picker.bind("<<ComboboxSelected>>", self.select_vault)
        self.browse_button = self.caption(ttk.Button(panel, command=self.browse, style="Quiet.TButton"), "Choose folder…")
        self.browse_button.grid(row=0, column=3, padx=(self.px(8), 0), sticky="e")
        self.backup_button = self.caption(ttk.Button(panel, command=self.daily_backup, style="Quiet.TButton"), "Daily backup…")
        self.backup_button.grid(row=0, column=4, padx=(self.px(8), 0), sticky="e")
        self.fullscreen_button = ttk.Button(panel, text=self.t("Full screen"), command=self.toggle_fullscreen,
                                           style="Quiet.TButton", image=self.images["expand", False], compound="left")
        self.fullscreen_button.grid(row=0, column=5, padx=(self.px(8), 0), sticky="e")
        self.vault_path, path_field = self.path_field(panel)
        path_field.grid(row=1, column=2, columnspan=4, sticky="ew", pady=(self.px(1), 0))

    def build_apps(self, workspace: tk.Frame) -> None:
        panel = tk.Frame(workspace, background=PAPER)
        panel.grid(row=0, column=0, sticky="nsew", padx=(0, self.px(23)))
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        header = tk.Frame(panel, background=PAPER, padx=self.px(8), pady=self.px(10))
        header.grid(row=0, column=0, sticky="ew")
        self.label(header, "Applications", size=12, bold=True, background=PAPER).pack(side="left")
        self.app_count = tk.StringVar()
        self.label(header, variable=self.app_count, size=9, color=MUTED, background=PAPER).pack(side="right")

        list_panel = tk.Frame(panel, background=PAPER)
        list_panel.grid(row=1, column=0, sticky="nsew")
        list_panel.columnconfigure(0, weight=1)
        list_panel.columnconfigure(1, minsize=self.px(9))
        list_panel.rowconfigure(0, weight=1)
        self.apps = ttk.Treeview(list_panel, columns=("status",), show="tree",
                                 selectmode="browse", height=4, style="Apps.Treeview")
        self.apps.grid(row=0, column=0, sticky="nsew")
        # Reserve space for both languages, including a wider platform font.
        face = font.Font(root=self.root, family=self.family, size=self.font_size(9), weight="bold")
        longest = max(face.measure(translate(language, label)) for language in ("en", "tr")
                      for label in ("Connect", "Update", "Repair", "Restart…"))
        self.route_width = max(self.px(112), longest + self.px(34))
        self.apps.column("#0", anchor="w", width=self.px(210), minwidth=self.px(90), stretch=False)
        self.apps.column("status", anchor="center", stretch=False, width=self.route_width, minwidth=self.route_width)
        self.apps.bind("<<TreeviewSelect>>", self.select_connection)
        self.apps.bind("<Button-1>", self.keep_columns, add="+")
        scroll = ttk.Scrollbar(list_panel, orient="vertical", command=self.apps.yview,
                               style="Apps.Vertical.TScrollbar")
        scroll.grid(row=0, column=1, sticky="ns")
        self.route_buttons = {}

        def position(start, end):
            self.show_scrollbar(scroll, start, end)
            self.position_routes()

        self.apps.configure(yscrollcommand=position)
        self.apps.bind("<Configure>", self.size_routes, add="+")
        self.apps.bind("<Map>", self.position_routes, add="+")

    def route_action(self, item):
        client, status = self.rows[item]
        if not client.installed or status.guarded_upgrade or status.state == "Disabled":
            return None
        # Never repoint a saved connection to the currently selected vault.
        target = status.vault if status.vault else self.vault
        if not target or target not in self.vaults:
            return None
        _, action = next_step(client, status, target, self.vaults)
        return action if action and action.operation in ("install", "upgrade", "codex_name", "connect", "restart_gateway") else None

    def size_routes(self, event):
        self.apps.column("#0", width=max(self.px(90), event.width - self.route_width))
        self.fit_app_names(event.width)
        self.position_routes()

    def fit_app_names(self, width):
        available = width - self.route_width - self.px(52)
        if available > 0:
            for item, name in self.route_labels.items():
                caption = self.fit_caption(name, available)
                if self.apps.item(item, "text") != caption:
                    self.apps.item(item, text=caption)

    def select_connection(self, _event=None):
        self.position_routes()
        self.render_inspector()

    def position_routes(self, _event=None):
        selected = self.apps.selection()
        inset = self.px(10)
        for item, button in self.route_buttons.items():
            box = self.apps.bbox(item, "status")
            if not box or box[1] + box[3] > self.apps.winfo_height():
                button.place_forget()
                continue
            _, y, width, height = box
            # Tk reports the old column origin during a resize. The final
            # column is fixed-width and always flush with the right edge.
            x = self.apps.winfo_width() - width
            style = "RouteSelected.TButton" if item in selected else "Route.TButton"
            if str(button.cget("style")) != style:
                button.configure(style=style)
            button.place(x=x, y=y + height // 2, width=width - inset * 2, anchor="w")

    def render_routes(self):
        for item, button in list(self.route_buttons.items()):
            if item not in self.rows or not self.route_action(item):
                button.destroy()
                del self.route_buttons[item]
        for item, (_, status) in self.rows.items():
            action = self.route_action(item)
            # Never paint a status underneath an inset button.
            value = "" if action else self.status_text(status)
            if value == self.t("Configured"):
                value = self.t("Settings current")
            if self.apps.set(item, "status") != value:
                self.apps.set(item, "status", value)
            if not action:
                continue
            if item not in self.route_buttons:
                button = ttk.Button(self.apps, style="Route.TButton", command=lambda i=item: self.use_route(i))
                button.bind("<MouseWheel>", lambda e: self.apps.event_generate("<MouseWheel>", delta=e.delta))
                if self.root.tk.call("tk", "windowingsystem") == "x11":
                    for key in ("<Button-4>", "<Button-5>"):
                        button.bind(key, lambda _, event=key: self.apps.event_generate(event))
                self.route_buttons[item] = button
            label = {"install": "Connect", "connect": "Repair", "restart_gateway": "Restart…"}.get(action.operation, "Update")
            self.route_buttons[item].configure(text=self.t(label), state="disabled" if self.busy else "normal")
        self.position_routes()

    def ask_connection(self, title, description, actions, *, gardener=False, **options):
        page = self.gardener if gardener else self.integrations
        if self.busy or self.connection_prompt is not None or self.active_view is not page:
            return
        self.notice_text("")
        self.connection_prompt = InlinePrompt(self, self.t(title), self.t(description), actions,
                                              gardener=gardener, **options)
        if not gardener:
            self.connection_content.grid_remove()

    def dismiss_connection(self, *, accepted=False):
        prompt = self.connection_prompt
        if prompt is None:
            return
        self.connection_prompt = None
        prompt.destroy()
        if prompt.master is self.gardener:
            self.gardener.scan_btn.focus_set()
        else:
            self.connection_content.grid()
            self.apps.focus_set()
        if not accepted and prompt.on_cancel:
            prompt.on_cancel()

    def batch_connections(self):
        # Never install, enable, migrate a name, change vaults or restart from a batch.
        batch = []
        for item, (client, status) in self.rows.items():
            if (not status.upgrade_available or status.name_update or status.profile_issues or status.profile_updates
                    or status.state not in ("Connected", "Needs repair")):
                continue
            action = self.route_action(item)
            if action and action.operation == "upgrade":
                batch.append((client, status))
        return batch

    def update_all_connections(self):
        if self.busy:
            return
        batch = self.batch_connections()
        if not batch:
            return
        counts = Counter(client.name for client, _ in batch)
        self.ask_connection(
            "Update these connections?",
            "Each app keeps its current vault. New connections use the updated settings. Nothing restarts.",
            [("Update all", lambda: self.run_batch(batch))],
            names=[client.name if counts[client.name] == 1 else f"{client.name} ({self.t(client.scope)})"
                   for client, _ in batch])

    def run_batch(self, batch):
        from .auto_connections import refresh_batch

        def done(result):
            updated, skipped, rows = result
            self.set_rows(rows)
            self.updates.schedule_connections()
            if skipped:
                self.notice_text(self.t("Updated {count}. Review individually: {names}",
                                        count=len(updated), names=", ".join(skipped)), error=True)
            else:
                self.notice_text(self.t("Updated {count} connections.",
                                        count=len(updated)))

        entries = list(self.rows.values())
        def work():
            updated, skipped, rows = refresh_batch(self.desktop, entries, batch)
            return updated, skipped, runtime_status.observe(self.desktop, rows)

        self.run(work, done, "Checking MCP connections…",
                 "Automatic connection update stopped. Review connections.")

    def use_route(self, item):
        if self.busy or item not in self.rows:
            return
        action = self.route_action(item)
        if action is None:
            return
        self.apps.selection_set(item)
        self.apps.focus(item)
        self.render_inspector()
        if action.operation == "restart_gateway":
            self.restart_hermes()
        elif action.operation == "codex_name":
            self.change_access("codex_name")
        else:
            self.apply(item, action)

    def build_inspector(self, workspace: tk.Frame) -> None:
        pad = self.px(23)
        panel = tk.Frame(workspace, background=OBSIDIAN, padx=pad, pady=self.px(18))
        panel.grid(row=0, column=1, sticky="nsew")
        panel.grid_propagate(False)
        round_panel(panel, self.px(17), PAPER)
        panel.bind("<Configure>", self._fit_inspector)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(5, weight=1)
        self.app_name = tk.StringVar()
        self.app_state = tk.StringVar()
        self.app_scope = tk.StringVar()
        self.label(panel, variable=self.app_name, size=23, display=True, color=BRIGHT, background=OBSIDIAN).grid(
            row=0, column=0, sticky="ew")
        self._inspector_state = state = tk.Frame(panel, background=OBSIDIAN)
        state.grid(row=1, column=0, sticky="ew", pady=(self.px(7), 0))
        self.state_label = self.label(state, variable=self.app_state, size=9, bold=True, color=COPPER,
                                      background=OBSIDIAN)
        self.state_label.pack(side="left", padx=(0, self.px(9)))
        self.label(state, variable=self.app_scope, size=9, color=ASH, background=OBSIDIAN).pack(side="right")

        self._inspector_hint = guide = tk.Frame(panel, background=OBSIDIAN)
        guide.grid(row=2, column=0, sticky="ew", pady=(self.px(15), self.px(14)))
        guide.columnconfigure(0, weight=1)
        self.hint = tk.StringVar()
        self.version_pair = VersionPair(guide, self)
        hint_label = self.label(guide, variable=self.hint, size=11, background=OBSIDIAN, color=BRIGHT)
        hint_label.grid(row=1, column=0, sticky="ew")
        guide.bind("<Configure>", lambda event: self.wrap(hint_label, event.width))

        self.linked_vault_label = tk.StringVar()
        self.linked_vault_group = tk.Frame(panel, background=OBSIDIAN)
        self.linked_vault_group.grid(row=3, column=0, sticky="ew", pady=(0, self.px(6)))
        self.label(self.linked_vault_group, variable=self.linked_vault_label, size=9, bold=True,
                   color=BRIGHT, background=OBSIDIAN).pack(fill="x")
        self.linked_vault_path, linked_path = self.path_field(self.linked_vault_group, dark=True)
        linked_path.pack(fill="x")
        self.config = tk.Frame(panel, background=OBSIDIAN)
        self.config.grid(row=4, column=0, sticky="ew")
        self.config.columnconfigure(1, weight=1)
        self.label(self.config, "Settings file", size=9, bold=True, color=BRIGHT,
                   background=OBSIDIAN).grid(row=0, column=0, sticky="w", padx=(0, self.px(8)))
        self.config_path, self._config_entry = self.path_field(self.config, dark=True)
        self._config_entry.grid(row=1, column=0, columnspan=2, sticky="ew")

        self.actions = tk.Frame(panel, background=OBSIDIAN)
        self.actions.grid(row=6, column=0, sticky="ew", pady=(self.px(8), 0))
        self._action_rule = tk.Frame(self.actions, height=1, background=DARK_LINE)
        self._action_rule.grid(row=0, column=0, columnspan=3, sticky="ew", pady=(0, self.px(12)))
        self.actions.columnconfigure(1, weight=1)
        self.primary = ttk.Button(self.actions, style="Primary.TButton")
        self.primary.grid(row=1, column=0, sticky="w", padx=(0, self.px(8)))
        self.disable = self.caption(ttk.Button(self.actions, style="Reader.TButton"), "Disable")
        self.disable.grid(row=1, column=1, sticky="w")
        self.check_button = self.caption(ttk.Button(self.actions, style="Primary.TButton",
                                                   command=self.test_connection), "Test connection")
        self.check_button.grid(row=1, column=0, sticky="w", padx=(0, self.px(8)))
        self.session_button = ttk.Button(self.actions, style="Reader.TButton")
        self.session_button.grid(row=1, column=2, sticky="e")
        self.session_button.grid_remove()
        self.actions.bind("<Configure>", lambda event: self._fit_session_action(event.width))
        self.capture_button = ttk.Combobox(self.actions, width=1, state="readonly", style="Vault.TCombobox",
                                           exportselection=False, height=10)
        self.capture_button.bind("<<ComboboxSelected>>", self.capture_selected)
        self.capture_menu = tk.Menu(self.capture_button, tearoff=False)
        self.capture_modes = (("Automatic", "1", True), ("Decisions and projects only", "economical", "economical"),
                              ("Review first", "review", "review"), ("Manual", "0", False))
        for label, _, value in self.capture_modes:
            self.capture_menu.add_command(label=self.t(label), command=lambda mode=value: self.choose_capture(mode))
        self.capture_menu.add_separator()
        self.capture_menu.add_command(label=self.t("Last vault capture"), command=self.choose_capture)
        self.capture_menu.add_separator()
        self.capture_menu.add_command(label=self.t("Test connection"), command=self.test_connection)
        self.capture_menu.add_command(label=self.t("Read-only"), command=self.toggle_access)
        self.capture_menu.add_command(label=self.t("Refresh connection settings"),
                                      command=lambda: self.change_access("refresh_profile"))
        self.has_codex_name_action = False
        self.has_gateway_action = False
        self.capture_button.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(self.px(5), 0))
        # Reserve both rows even when the client has no capture options yet.
        self.actions.rowconfigure(2, minsize=self.capture_button.winfo_reqheight() + self.px(5))
        panel.rowconfigure(3, minsize=linked_path.winfo_reqheight() + self.px(25))

    def _fit_session_action(self, width):
        # Preserve the capture selector even at the minimum window height.
        visible = bool(self.session_button.winfo_manager())
        compact = (visible or getattr(self, "_primary_gateway", False)) and width < self.px(464)
        self.primary.configure(padding=(self.px(8 if compact else 16), self.px(9)))
        self.check_button.configure(text=self.t("Test" if compact else "Test connection"),
                                    padding=(self.px(8 if compact else 16), self.px(9)))
        self.disable.configure(padding=(self.px(8 if compact else 13), self.px(8)))
        if visible:
            if self._session_gateway:
                text = "Restart…" if compact else "Restart service…"
            elif self._codex_action:
                if self._codex_action == "reload":
                    text = "Refresh…" if compact else "Refresh CLI connection…"
                else:
                    text = "Restart…" if compact else "Restart Codex…"
            elif self._session_pending:
                text = "Switch…" if compact else "Switch versions…"
            else:
                text = "Refresh…" if compact else "Refresh settings…"
            self.session_button.configure(text=self.t(text), padding=(self.px(8 if compact else 13), self.px(8)))

    def _fit_inspector(self, event):
        # Keep the action buttons and mode selector inside short windows.
        small = event.height < self.px(385)
        if small == getattr(self, "_short_inspector", None):
            return
        self._short_inspector = small
        # Native control heights vary, especially on Aqua. Reclaim a whole row
        # for the actions while keeping the settings path selectable.
        self._config_entry.grid_configure(row=0 if small else 1, column=1 if small else 0,
                                          columnspan=1 if small else 2)
        self._action_rule.grid_configure(pady=(0, self.px(5 if small else 12)))
        event.widget.configure(pady=self.px(8 if small else 18))
        self._inspector_hint.grid_configure(pady=self.px(5) if small else (self.px(15), self.px(14)))
        self._inspector_state.grid_configure(pady=(self.px(2 if small else 7), 0))
        if self.actions.winfo_manager():
            self.actions.grid_configure(pady=(self.px(2 if small else 8), 0))
        self.render_inspector()

    def capture_selected(self, _event=None):
        index = self.capture_button.current()
        self.capture_button.set(self.capture_label)
        self.capture_button.selection_clear()
        if not self.busy and 0 <= index < len(self.capture_choices):
            self.capture_menu.invoke(self.capture_choices[index])

    def path_field(self, parent, *, dark=False, fixed=None) -> tuple[tk.StringVar, tk.Entry]:
        value = tk.StringVar(value=fixed)
        displayed = tk.StringVar()
        ground, tone, focus = (OBSIDIAN, ASH, COPPER) if dark else (PAPER, MUTED, CLAY)
        entry = tk.Entry(parent, textvariable=displayed, width=1, state="readonly", borderwidth=0,
                         relief="flat", background=ground, readonlybackground=ground, foreground=tone,
                         selectbackground=CLAY, selectforeground=BRIGHT, font=self.path_font,
                         highlightthickness=1, highlightbackground=ground, highlightcolor=focus)
        entry.bind("<Control-a>", self.select_path)
        entry.bind("<Command-a>", self.select_path)

        def show_path(*_):
            text = value.get()
            if entry.focus_get() is not entry:
                text = self.fit_path(text, entry.winfo_width() - self.px(4))
            if displayed.get() != text:
                displayed.set(text)
                entry.selection_clear()
                entry.xview_moveto(0)

        if fixed is None:
            value.trace_add("write", show_path)
        entry.bind("<Configure>", show_path)
        entry.bind("<FocusIn>", show_path)
        entry.bind("<FocusOut>", show_path)
        return value, entry

    def fit_caption(self, value: str, width: int) -> str:
        if self.list_font.measure(value) <= width:
            return value
        left, right = 0, len(value)
        while left < right:
            pivot = (left + right + 1) // 2
            if self.list_font.measure(value[:pivot] + "…") <= width:
                left = pivot
            else:
                right = pivot - 1
        return value[:left].rstrip() + "…"

    def fit_path(self, path: str, width: int) -> str:
        measure = self.path_font.measure
        if measure(path) <= width:
            return path
        # Keep the drive and file or vault name visible. Measure the actual font at this DPI.
        low, high = 0, len(path) - 1
        prefix = suffix = ""
        while low <= high:
            keep = (low + high) // 2
            head = (keep + 1) // 2
            left, right = path[:head], path[len(path) - keep + head:]
            if measure(f"{left}…{right}") <= width:
                prefix, suffix = left, right
                low = keep + 1
            else:
                high = keep - 1
        if high < 0:
            return ""
        separator = "\\" if "\\" in path else "/"
        folders, before, _ = prefix.rpartition(separator)
        _, after, name = suffix.partition(separator)
        if before and after:
            return f"{folders}{before}…{after}{name}"
        return f"{prefix}…{suffix}"

    @staticmethod
    def select_path(event) -> str:
        event.widget.selection_range(0, "end")
        return "break"

    @staticmethod
    def wrap(label: tk.Label, width: int) -> None:
        width = max(1, width)
        if label.winfo_pixels(label.cget("wraplength")) != width:
            label.configure(wraplength=width)

    def keep_columns(self, event) -> str | None:
        if self.apps.identify_region(event.x, event.y) in ("heading", "separator"):
            return "break"
        return None

    @staticmethod
    def show_scrollbar(scrollbar: ttk.Scrollbar, start: str, end: str) -> None:
        scrollbar.set(start, end)
        required = float(start) > 0 or float(end) < 1
        if required != bool(scrollbar.winfo_manager()):
            if required:
                scrollbar.grid()
            else:
                scrollbar.grid_remove()

    def selected(self) -> tuple[str, Client, Status] | None:
        selection = self.apps.selection()
        if selection:
            item = selection[0]
            client, status = self.rows[item]
            return item, client, status
        return None

    def set_rows(self, entries: list[tuple[Client, Status]]) -> None:
        self.dismiss_connection()
        selected = self.selected()
        self.apps.delete(*self.apps.get_children())
        self.rows.clear()
        self.route_labels.clear()
        previous = first_installed = None
        name_counts = Counter(client.name for client, _ in entries)
        for index, (client, status) in enumerate(entries):
            item = str(index)
            self.rows[item] = client, status
            name = client.name if name_counts[client.name] == 1 else f"{client.name} · {client.scope.removesuffix(' settings')}"
            self.route_labels[item] = name
            self.apps.insert("", "end", item, text=name, image=self.images.get((client.kind, False), self.images["link", False]),
                             values=(self.status_text(status),))
            if client.installed and first_installed is None:
                first_installed = item
            if selected and client.config == selected[1].config and client.kind == selected[1].kind:
                previous = item
        self.fit_app_names(self.apps.winfo_width())
        active = previous or first_installed or next(iter(self.rows), None)
        if active is not None:
            self.apps.selection_set(active)
            self.apps.focus(active)
            self.apps.see(active)
        count = sum(client.installed for client, _ in entries)
        self.app_count.set(self.t("{count} detected", count=count))

    def render_controls(self) -> None:
        state = "disabled" if self.busy else "normal"
        self.refresh_button.configure(state=state)
        self.browse_button.configure(state=state)
        captions = [str(vault) if sum(item.name == vault.name for item in self.vaults) > 1
                    else vault.name or str(vault) for vault in self.vaults]
        self.vault_picker.configure(state="readonly" if captions and not self.busy else "disabled",
                                    values=captions)
        if self.vault is None:
            self.vault_picker.set(self.t("Select a vault…" if captions else "No vault selected"))
            self.vault_path.set(self.t("Choose a folder to set the target vault."))
        else:
            self.vault_picker.current(self.vaults.index(self.vault))
            self.vault_path.set(str(self.vault))
        self.render_routes()
        self.render_inspector()
        # The outgoing review is still displayed behind the staged page.
        # Changing its buttons during the swap would flash the busy state.
        if not (self._swapping and self._shown_page is self.review):
            self.review.refresh_controls()
        self.gardener.render_controls()
        self.history.render_controls()
        self.updates.controls()
        self.show_connection_updates()
        self.settings.sync()

    def show_connection_updates(self):
        pending = len(self.updates.pending_paths())
        label = f"Integrations ({pending})" if pending else "Integrations"
        button = self.navigation[self.integrations]
        if button.caption != label:
            button.configure(text=label)
        if pending:
            self.review_connections.configure(text=self.t("Review ({count})", count=pending),
                                              state="disabled" if self.busy else "normal")
        batch = len(self.batch_connections())
        self.update_all.configure(state="disabled" if self.busy else "normal")
        set_visible(self.update_all, batch > 1)
        set_visible(self.review_connections, bool(pending) and (batch <= 1 or pending > batch))

    def version_fields(self, client, status):
        active = status.other_version or status.active_version
        if not active:
            active = next((version for _, version in status.sessions), "")
        if not active:
            return None
        labels = status.labels_for(active)
        label = self.t("In use")
        if client.kind == "codex":
            if {"Desktop", "CLI"} <= labels:
                label = self.t("In use · Desktop and CLI")
            elif "Desktop" in labels:
                label = self.t("In use · Desktop")
            elif "CLI" in labels:
                label = self.t("In use · CLI")
        elif client.kind == "hermes" and labels:
            count = len(labels)
            label = self.t("In use · {count} profiles", count=count) if count > 1 else self.t("In use · 1 profile")
        target = "New version" if status.upgrade_available or status.profile_updates or status.profile_issues else "Saved version"
        if status.previous_package and active == self.package_version:
            return ((label, self.t("{version} · Old package", version=active), COPPER),
                    (self.t(target), self.t("{version} · New package", version=active), BRIGHT))
        return ((label, active, COPPER if status.needs_switch else BRIGHT),
                (self.t(target), self.package_version, BRIGHT))

    def render_inspector(self) -> None:
        self._show_versions = False
        self.version_pair.grid_remove()
        selected = self.selected()
        if selected is None:
            for widget in (self.primary, self.check_button, self.disable, self.session_button, self.capture_button, self.actions,
                           self.config, self.linked_vault_group):
                set_visible(widget, False)
            self.app_name.set(self.t("Connections"))
            self.app_state.set("")
            self.app_scope.set("")
            self.hint.set(self.t("Scanning for apps…" if self.busy else "Refresh apps to check for supported apps."))
            return

        item, client, status = selected
        self.app_name.set(client.name)
        self.app_state.set(self.status_text(status))
        self.app_scope.set(self.t(client.scope))
        connected = status.state == "Connected"
        changes = status.upgrade_available or status.profile_updates or status.profile_issues
        self.state_label.configure(foreground=BRIGHT if connected and not (status.name_update or status.needs_switch or changes) else COPPER)
        guide, action = next_step(client, status, self.vault, self.vaults, language=self.language)
        if (action and action.operation == "upgrade" and status.state != "Disabled"
                and self.updates.follow.get() and not status.name_update
                and self.updates.result and client.name in self.updates.result.waiting):
            guide = self.t("CM1B will retry automatically. You can update now without interrupting work.")
        current_route = (connected and client.installed and not action and not changes
                         and not status.name_update and status.vault in self.vaults
                         and self.vault in (None, status.vault))
        versions = self.version_fields(client, status)
        compact_versions = getattr(self, "_short_inspector", False)
        if connected and versions and (current_route or (action and action.operation in ("upgrade", "restart_gateway"))):
            self._show_versions = True
            self.version_pair.show(versions)
            if not compact_versions:
                self.version_pair.grid(row=0, column=0, sticky="ew", pady=(0, self.px(10)))
        if status.profile_updates and action and action.operation == "upgrade":
            guide = self.t("Update the saved profiles together. Then restart the Hermes gateway once.")
        elif current_route and not status.needs_switch:
            if compact_versions and not (status.active_version or status.sessions):
                guide = self.t("New connections use CM1B {version}.", version=self.package_version)
                if client.kind == "hermes":
                    guide += "\n" + self.t("Restart a running gateway when idle.")
            elif status.active_version:
                guide = self.t("An active connection was verified on CM1B {version}.", version=status.active_version)
            elif status.sessions:
                guide = self.t("An active connection was verified on CM1B {version}.", version=self.package_version)
            elif client.kind == "hermes":
                guide = self.t("New connections use CM1B {version}. To switch a running Hermes service, "
                               "restart it when idle.", version=self.package_version)
            else:
                guide = self.t("New connections use CM1B {version}. If the app is closed, no action is needed.",
                               version=self.package_version)
        if status.needs_switch and not changes and (current_route or (action and action.operation == "restart_gateway")):
            guide = self.switch_hint(client, status)
        if self._show_versions and compact_versions and status.needs_switch:
            if client.kind == "hermes":
                guide = self.t("Update profiles, then restart the gateway." if changes
                               else "Restart the Hermes gateway to finish.")
            elif self.codex_action(client, status) == "reload":
                guide = self.t("Refresh the CLI connection here.")
            elif self.codex_action(client, status) == "both":
                guide = self.t("Switch Desktop and the CLI together.")
            elif self.command_line(client, status):
                guide = self.t("Start a new session after your job finishes.")
            else:
                guide = self.t("Restart the app when ready.")
            if status.previous_package and status.other_version == self.package_version:
                labels = self.t("{version} · Old package in use", version=self.package_version)
            else:
                labels = self.t("In use {live}  ·  New {target}" if changes else "In use {live}  ·  Saved {target}",
                                live=versions[0][1], target=self.package_version)
            guide = f"{labels}\n{guide}"
        self.hint.set(guide)
        show_linked = status.vault is not None
        if show_linked:
            labels = {"Connected": "Configured vault", "Disabled": "Saved vault", "Needs repair": "Configured vault"}
            self.linked_vault_label.set(f"{self.t(labels.get(status.state, 'Vault'))}  ·  {status.vault.name or status.vault}")
            self.linked_vault_path.set(str(status.vault))
        set_visible(self.linked_vault_group, show_linked)
        self.config_path.set(str(client.config))
        set_visible(self.config, True)
        state = "disabled" if self.busy else "normal"
        show_primary = action is not None
        self._primary_gateway = show_primary and action.operation == "restart_gateway"
        if show_primary:
            if action.operation == "choose":
                command = self.choose_vault
            elif action.operation == "restart_gateway":
                command = self.restart_hermes
            elif action.operation == "codex_name":
                command = lambda: self.change_access("codex_name")
            else:
                command = lambda: self.apply(item, action)
            self.primary.configure(text=self.t(action.label), state=state, command=command)
        set_visible(self.primary, show_primary)
        show_test = connected and not show_primary
        set_visible(self.check_button, show_test)
        self.check_button.configure(state=state)
        if current_route:
            self._session_gateway = client.kind == "hermes"
            self._session_pending = status.needs_switch
            self._codex_action = self.codex_action(client, status)
            command = self.restart_hermes if self._session_gateway else (
                self.switch_connection if status.needs_switch else lambda: self.change_access("refresh_profile"))
            self.session_button.configure(state=state, command=command)
        set_visible(self.session_button, current_route)
        self._fit_session_action(self.actions.winfo_width())
        show_capture = connected and status.vault is not None
        if show_capture:
            mode = next((name for name, code, _ in self.capture_modes if status.capture == code), "Profile default")
            self.capture_label = self.t("Chat capture") + " · " + self.t("Read-only" if status.read_only else mode)
            self.capture_button.set(self.capture_label)
            for i, (label, _, _) in enumerate(self.capture_modes):
                self.capture_menu.entryconfigure(i, label=self.t(label),
                                                 state="disabled" if status.read_only else "normal")
            self.capture_menu.entryconfigure(len(self.capture_modes) + 1, label=self.t("Last vault capture"))
            check_index = len(self.capture_modes) + 3
            self.capture_menu.entryconfigure(check_index, label=self.t("Test connection"),
                                             state="disabled" if status.upgrade_available else "normal")
            self.capture_menu.entryconfigure(check_index + 1,
                                             label=self.t("Read and write" if status.read_only else "Read-only"))
            self.capture_menu.entryconfigure(check_index + 2, label=self.t("Refresh connection settings"),
                                             state="disabled" if status.upgrade_available else "normal")
            rename = status.name_update and not status.upgrade_available
            gateway = (client.kind == "hermes" and not status.upgrade_available
                       and not status.profile_updates and not status.profile_issues)
            if self.has_gateway_action and not gateway:
                self.capture_menu.delete(check_index + 3)
            if rename and not self.has_codex_name_action:
                self.capture_menu.add_command(command=lambda: self.change_access("codex_name"))
            if rename:
                self.capture_menu.entryconfigure(check_index + 3, label=self.t("Use CM1B in Codex"))
            elif self.has_codex_name_action:
                self.capture_menu.delete(check_index + 3)
            if gateway and not self.has_gateway_action:
                self.capture_menu.add_command(command=self.restart_hermes)
            if gateway:
                self.capture_menu.entryconfigure(check_index + 3, label=self.t("Restart Hermes gateway…"))
            self.has_gateway_action = gateway
            self.has_codex_name_action = rename
            # Use the same themed dropdown as other pages. Keep the existing
            # command state and disabled checks in a single dispatcher.
            self.capture_choices = [i for i in range(check_index + 3 + int(rename or gateway))
                                    if self.capture_menu.type(i) == "command"
                                    and self.capture_menu.entrycget(i, "state") != "disabled"]
            labels = [self.capture_menu.entrycget(i, "label") for i in self.capture_choices]
            self.capture_button.configure(values=labels, state="disabled" if state == "disabled" else "readonly")
        set_visible(self.capture_button, show_capture)
        show_disable = status.state in ("Connected", "Needs repair")
        if show_disable:
            self.disable.configure(state=state, command=lambda: self.apply(item, Action("Disable", "disable")))
            target_col = 1 if show_primary or show_test else 0
            if not self.disable.winfo_manager() or int(self.disable.grid_info().get("column", -1)) != target_col:
                self.disable.grid(column=target_col)
        else:
            set_visible(self.disable, False)
        set_visible(self.actions, show_primary or show_capture or show_disable)

    def status_text(self, status):
        if status.profile_issues:
            return self.t("Check settings")
        if (status.upgrade_available or status.profile_updates) and status.state != "Disabled":
            return self.t("Update needed")
        if status.name_update:
            return self.t("Update name")
        if status.needs_switch:
            return self.t("Switch pending")
        return self.t("Configured" if status.state == "Connected" else status.state)

    def test_connection(self):
        selected = self.selected()
        if not selected or self.busy:
            return
        _, client, status = selected
        if status.state != "Connected" or status.vault is None:
            return
        def probe():
            from .diagnostics import diagnose
            return diagnose(self.desktop, client, status.vault, self.language)
        self.run(probe,
                 lambda report: messagebox.showinfo(self.t("Connection report"), report, parent=self.root),
                 self.t("Checking MCP tools…"), self.t("Connection check failed."))

    def toggle_access(self):
        selected = self.selected()
        if selected:
            self.change_access("read_write" if selected[2].read_only else "read_only")

    def change_access(self, operation):
        selected = self.selected()
        if not selected or self.busy:
            return
        item, client, status = selected
        prompt = {
            "codex_name": "Rename the server to CM1B? Update any external rules that refer to cm1b.",
            "refresh_profile": "Refresh CM1B instructions and connection tracking for future sessions? "
                               "This keeps your permissions and capture settings. No app will restart.",
            "read_write": "Allow manual writes? Chat capture will stay off.",
            "read_only": "Limit this connection to read-only tools and turn off chat capture?",
        }[operation]
        label = {"codex_name": "Rename to CM1B", "refresh_profile": "Refresh settings",
                 "read_write": "Allow writing", "read_only": "Use read-only mode"}[operation]
        self.ask_connection(label, prompt, [(label, lambda: self.apply(item, Action("", operation, status.vault)))],
                            client=client, vault=status.vault)

    def notice_text(self, message: str, *, error=False) -> None:
        self.feedback.set(self.t(message))
        self.notice.configure(foreground=INK if error else CLAY if self.busy else MUTED)

    def open_github_profile(self) -> None:
        try:
            if webbrowser.open_new_tab(GITHUB_PROFILE):
                return
        except (OSError, webbrowser.Error):
            pass
        self.notice_text("Could not open GitHub in your browser.", error=True)

    def run(self, work, complete, progress: str, failure: str, *, on_progress=None) -> None:
        if self.busy:
            return
        self.dismiss_connection()
        self.busy = True
        if progress:
            self.notice_text(progress)
        self.progress.grid()
        self.progress.start(25)
        self.render_controls()
        future = self.worker.submit(work)

        def finish() -> None:
            if not future.done():
                if on_progress:
                    on_progress()
                self.root.after(60, finish)
                return
            self.busy = False
            self.progress.stop()
            self.progress.grid_remove()
            try:
                complete(future.result())
            except Exception as error:
                self.notice_text(f"{self.t(failure)} {self.t(str(error))}", error=True)
            if self.close_after_index:
                self.close()
                return
            self.render_controls()
            self.open_memory()
            if self.active_view is self.review and not self.review.polling:
                self.review.read_archive()

        self.root.after(60, finish)

    def daily_backup(self) -> None:
        self.open_view(self.settings)
        self.root.after_idle(self.settings.show_backup)

    def refresh(self) -> None:
        if self.connection_prompt is not None:
            return
        self.close_memory()
        previous = self.vault

        def show(snapshot) -> None:
            entries, self.vaults, self.vault = snapshot
            if self.vault != previous:
                self.memory_project = None
            self.set_rows(entries)
            self.updates.schedule_connections()
            self.notice_text("Choose a target vault to install or switch a connection." if self.vault is None else "")
            self.gardener.set_vault(self.vault)
            if self.active_view is self.review:
                self.review.refresh()
            elif self.active_view is self.history:
                self.history.sync(force=True)
            if self.vault is not None and self.desktop.sandbox is None and self.active_view is not self.settings:
                self.root.after(250, self.settings.prewarm)

        self.run(lambda: scan(self.desktop, previous), show, "Scanning for apps and Obsidian vaults…",
                 "Could not refresh apps.")

    def select_vault(self, _event) -> None:
        index = self.vault_picker.current()
        if not self.busy and 0 <= index < len(self.vaults):
            try:
                target = validate_vault(self.desktop, self.vaults[index])
            except (OSError, RuntimeError, ValueError):
                self.notice_text("The vault folder is unavailable. Refresh apps or choose another folder.", error=True)
            else:
                self.set_vault(target)
            self.render_controls()

    def choose_vault(self) -> None:
        if self.vaults:
            self.vault_picker.focus_set()
            self.vault_picker.event_generate("<Down>")
        else:
            self.browse()

    def set_vault(self, vault: Path) -> None:
        self.close_memory()
        self.dismiss_connection()
        self.vault = vault
        self.memory_project = None
        self.open_memory()
        self.gardener.set_vault(vault)
        if self.active_view is self.review:
            self.review.refresh(force=True)
        elif self.active_view is self.history:
            self.history.sync(force=True)
        self.vaults = sorted({*self.vaults, vault}, key=vault_order)
        self.notice_text(self.t("Target vault set to {vault}.", vault=vault.name or vault))

    def browse(self) -> None:
        if self.busy:
            return
        directory = filedialog.askdirectory(parent=self.root, title=self.t("Choose an Obsidian vault folder"),
                                            mustexist=True, initialdir=self.vault or self.desktop.sandbox
                                            or self.desktop.home)
        if directory:
            self.run(lambda: validate_vault(self.desktop, Path(directory)), self.set_vault,
                     "Checking the selected vault…", "Could not choose that vault.")

    def choose_capture(self, mode=None) -> None:
        selected = self.selected()
        if self.busy or not selected:
            return
        item, _, status = selected
        if status.state != "Connected" or status.vault is None:
            return
        if mode is None:
            self.show_capture(status.vault)
        else:
            self.apply(item, Action("Chat capture", "capture", status.vault), capture_mode=mode)

    def show_capture(self, vault: Path) -> None:
        def show(info):
            labels = {"saved": "Saved", "updated": "Updated", "already_recorded": "Already recorded",
                      "needs_review": "Review needed", "skipped": "Skipped"}
            reasons = {"similar_note": "Similar note", "check_correction": "Check the previous value",
                       "review_mode": "Review first", "unresolved_project": "Check the project link",
                       "project_conflict": "A different project owns this note",
                       "previously_rejected": "Previously rejected in this vault",
                       "stale_correction": "Check the previous value",
                       "review_unavailable": "Review queue unavailable", "economical_mode": "Outside selected mode",
                       "confirmed_fact_required": "Unconfirmed fact", "one_short_sentence_required": "Check the text",
                       "read_previous_capture": "Read the previous note first", "verify_write": "Check the note"}
            if info.get("outcome") not in labels:
                self.notice_text(self.t("No recent capture for this vault."))
                return
            reason = self.t(reasons[info["reason"]]) if info["reason"] in reasons else ""
            self.notice_text(" · ".join(filter(None, (self.t("Last vault capture"), self.t(labels[info["outcome"]]),
                                                       reason, info["at"][:16].replace("T", " ") + " UTC"))))

        self.run(lambda: Queue(vault).last_capture(), show, self.t("Last vault capture"),
                 self.t("Review queue unavailable"))

    def switch_hint(self, client, status):
        version = status.other_version
        if status.previous_package and version == self.package_version:
            if client.kind == "hermes":
                return self.t("The gateway still uses the old package. Restart it when ready.")
            if self.codex_action(client, status) == "both":
                return self.t("Codex Desktop and the CLI still use old connections. You can switch both here.")
            if self.codex_action(client, status) == "reload":
                return self.t("Refresh the CLI connection here.")
            if self.command_line(client, status):
                return self.t("Start a new session after your job finishes.")
            if client.kind == "codex" and "Desktop" in status.previous_package:
                return self.t("Codex Desktop is using the old package. You can restart it now or later.")
            return self.t("The saved connection is ready. Reload the tools or restart the app when ready.")
        if client.kind == "hermes":
            return self.t("CM1B {version} is still running. Restart the gateway to finish the switch.",
                          version=version)
        if self.codex_action(client, status) == "both":
            return self.t("Codex Desktop and the CLI still use old connections. You can switch both here.")
        if self.codex_action(client, status) == "reload":
            return self.t("The CLI still uses {version}. Refresh the connection without closing the terminal.", version=version)
        if client.kind == "codex" and "Desktop" in status.labels_for(version):
            if ("CLI", self.package_version) in status.sessions and "CLI" not in status.previous_package:
                return self.t("The CLI already uses {target}. Restart Codex Desktop to switch from {version}.",
                              target=self.package_version, version=version)
            return self.t("Codex Desktop still uses {version}. Restart it when you finish your work.", version=version)
        if self.command_line(client, status):
            return self.t("A command-line session uses {version}. Finish that job and start a new session.", version=version)
        return self.t("A session still uses {version}. Reload its tools or restart the app when ready.", version=version)

    @staticmethod
    def command_line(client, status):
        return client.kind in ("claude-code", "deepseek") or (
            client.kind == "codex" and status.labels_for(status.other_version) == {"CLI"})

    def codex_action(self, client, status):
        if client.kind != "codex":
            return ""
        kinds = {host.kind for host in codex_restart.targets(status, self.package_version)}
        return "both" if len(kinds) == 2 else "restart" if "Desktop" in kinds else "reload" if kinds else ""

    def codex_choice(self, action):
        if action == "reload":
            return ("Refresh the CLI connection?",
                    "Refreshing reloads MCP settings without closing the terminal or repeating commands.",
                    "Refresh CLI now")
        if action == "both":
            return ("Switch both Codex connections?",
                    "Restart and refresh reloads the CLI connection and reopens Codex Desktop. "
                    "Save your work first. Desktop tasks may be interrupted.",
                    "Restart and refresh")
        return ("Restart Codex Desktop?",
                "Restart now closes and reopens Codex Desktop. Save your work first. "
                "Desktop tasks may be interrupted.",
                "Restart now")

    def switch_connection(self):
        selected = self.selected()
        if not selected or self.busy:
            return
        item, client, status = selected
        action = self.codex_action(client, status)
        if action:
            title, text, label = self.codex_choice(action)
            approved = codex_restart.targets(status, self.package_version)

            def confirm():
                self.switch_codex(item, client, status, approved)

            self.ask_connection(title, text, [(label, confirm)], client=client,
                                versions=self.version_fields(client, status), dismiss="Later")
            return
        if self.command_line(client, status):
            text = "Finish the current job. Start a new session, then check the version here."
        else:
            text = ("Save your work and quit {client} completely. Open it again, then check the version here. "
                    "CM1B will stay open.")
        self.ask_connection("Switch to the new version", self.t(text, client=client.name),
                            [("Check version now", self.refresh)], client=client,
                            versions=self.version_fields(client, status), dismiss="Later")

    def switch_codex(self, item, client, status, approved):
        if self.busy or self.rows.get(item) != (client, status) or not approved:
            return
        if self._codex_refresh is not None:
            self.root.after_cancel(self._codex_refresh)
            self._codex_refresh = None

        def work():
            return codex_restart.switch(self.desktop, client, status, approved, consent=True)

        def done(outcome):
            messages = {
                "changed": "The active session changed. Refresh apps and try again.",
                "declined": "Codex stayed open. CM1B did not force it to quit.",
                "opening": "Codex is reopening. Checking the new connection…",
                "queued": "Codex accepted the CLI refresh. Checking the new connection…",
                "both": "CLI refresh requested. Codex Desktop is reopening…",
                "partial": "The CLI refresh was requested. Check Codex Desktop before retrying.",
            }
            pending = outcome in ("opening", "queued", "both", "partial")
            self.notice_text(messages.get(outcome, "Could not verify the switch. Check Codex before retrying."),
                             error=not pending or outcome == "partial")
            if pending:
                self._codex_refresh = self.root.after(10000, verify)

        def verify():
            self._codex_refresh = None
            if (self.busy or self.connection_prompt or self.active_view is not self.integrations
                    or not self.selected() or self.selected()[1] != client):
                return
            # A background rescan may have reordered integrations during startup.
            selected_id = self.selected()[0]

            def read():
                current = client_status(self.desktop, client)
                return runtime_status.observe(self.desktop, [(client, current)])[0][1]

            def checked(current):
                if selected_id not in self.rows or self.rows[selected_id][0] != client:
                    return
                self.rows[selected_id] = client, current
                verified = (current.state == "Connected" and current.vault == status.vault
                            and not current.upgrade_available and not current.name_update and not current.needs_switch
                            and all((host.kind, self.package_version) in current.sessions for host in approved))
                self.notice_text(self.t("Codex is using CM1B {version}.", version=self.package_version) if verified
                                 else "Not verified yet. Refresh apps after Codex connects.")

            self.run(read, checked, "", "Could not verify the switch. Check Codex before retrying.")

        self.run(work, done, "Switching Codex connections…", "Could not verify the switch. Check Codex before retrying.")

    def gateway_result(self, result, *, saved=False, client=None, status=None):
        from .gateway_restart import SharedGateway, restart_gateway
        if isinstance(result, SharedGateway):
            def leave_running():
                self.notice_text("Connection saved. Gateway left running." if saved else "Gateway left running.")

            if self.active_view is not self.integrations or self.connection_prompt is not None:
                leave_running()
                return

            def restart_shared():
                if not self.gateway_ready(client, status):
                    return "unsupported"
                return restart_gateway(client.config.parent, consent=True, shared_scope=result.scope)

            def confirm_shared():
                self.run(restart_shared, lambda outcome: self.gateway_result(outcome, saved=saved),
                         "Checking the Hermes gateway…", "Could not verify the restart.")

            text = self.t("Restarting the gateway briefly disconnects all {count} profiles. "
                          "If a task is running, the gateway stays open and the task continues. "
                          "When all tasks finish, try again under Integrations → Hermes.", count=result.count)
            if saved:
                text = self.t("Connection saved.") + " " + text
            self.ask_connection(self.t("{count} profiles share this service", count=result.count), text,
                                [("Restart shared service", confirm_shared)], client=client,
                                dismiss="Keep running", on_cancel=leave_running)
            return
        messages = {
            "restarted": "Hermes gateway restarted and verified.",
            "pending": "Restart requested. The new gateway is not yet verified.",
            "busy": "The gateway stayed open. When all tasks finish, choose Restart service again.",
            "stopped": "The gateway is stopped. The next launch will use the saved settings.",
            "unsupported": "Cannot safely restart this gateway. Leave it running until you can restart it.",
            "failed": "Could not verify the restart. Check Hermes before retrying.",
        }
        text = self.t(messages.get(result, messages["failed"]))
        if saved:
            text = self.t("Connection saved.") + " " + text
        self.notice_text(text, error=result in ("failed", "unsupported"))
        if result == "restarted":
            if self._gateway_refresh is not None:
                self.root.after_cancel(self._gateway_refresh)
            self._gateway_refresh = self.root.after(800, self.refresh)

    def gateway_ready(self, client, status):
        if self.desktop.sandbox or not client or not status:
            return False
        actual = runtime_status.profiles(self.desktop, client, client_status(self.desktop, client))
        return (actual == status and actual.state == "Connected" and not actual.upgrade_available
                and not actual.profile_updates and not actual.profile_issues)

    def restart_hermes(self):
        selected = self.selected()
        if not selected or self.busy:
            return
        _, client, status = selected
        if (client.kind != "hermes" or status.state != "Connected" or status.upgrade_available
                or status.profile_updates or status.profile_issues):
            return

        def restart():
            from .gateway_restart import restart_gateway
            if not self.gateway_ready(client, status):
                return "unsupported"
            return restart_gateway(client.config.parent, consent=True)

        def confirm_restart():
            self.run(restart, lambda outcome: self.gateway_result(outcome, client=client, status=status),
                     "Checking the Hermes gateway…", "Could not verify the restart.")

        self.ask_connection("Restart the Hermes gateway?",
                            "Restart the gateway to finish switching. Reopening the Hermes window alone won’t do it. "
                            "If other profiles share this gateway, we’ll ask first.",
                            [("Restart service", confirm_restart)], client=client, dismiss="Keep running",
                            versions=self.version_fields(client, status))

    def apply(self, item: str, action: Action, *, capture_mode=None) -> None:
        if self.busy:
            return
        client, previous = self.rows[item]

        def save(*, capture=capture_mode, restart=False, approved=()):
            if not self.busy and self.rows.get(item) == (client, previous):
                self.save_connection(item, action, client, previous, capture, restart, approved=approved)

        if action.operation in ("install", "connect"):
            self.ask_connection(
                "How should this app save notes?",
                "By default, the agent saves notes when you ask. With auto-save it can also save confirmed "
                "details from chats. You can change this later in Chat capture.",
                [("Connect only", lambda: save(capture=False)), ("Connect with auto-save", lambda: save(capture=True))],
                client=client, vault=action.vault)
        elif action.operation == "upgrade" and previous.state != "Disabled":
            versions = self.version_fields(client, previous)
            if client.kind == "hermes":
                if previous.profile_issues:
                    self.notice_text("Review Hermes profiles again before updating.", error=True)
                    return
                text = self.t("Updating saves the settings. To finish the switch, restart the gateway, "
                              "not just the Hermes window. You can also do this later here.")
                if previous.profile_updates:
                    names = [cl.scope for cl, _ in previous.profile_updates]
                    if previous.upgrade_available:
                        names.insert(0, self.t("Main profile"))
                    summary = ", ".join(names[:4])
                    if len(names) > 4:
                        summary += f" (+{len(names)-4})"
                    text = self.t("Profiles to update: {names}.", names=summary) + " " + text
                self.ask_connection(
                    "When should the gateway restart?", text,
                    [("Update and restart", lambda: save(restart=True)), ("Update only", save)],
                    client=client, vault=previous.vault, versions=versions)
            else:
                text = self.t("Update the settings for the next connection. Current sessions keep running.")
                choices = [("Update connection", save)]
                title = "Update this connection?"
                codex = self.codex_action(client, previous)
                if codex:
                    approved = codex_restart.targets(previous, self.package_version)
                    title, body, label = self.codex_choice(codex)
                    text = self.t("Save for later keeps Codex running.") + " " + self.t(body)
                    choices = [("Save for later", save), (label, lambda: save(approved=approved))]
                elif previous.needs_switch:
                    if self.command_line(client, previous):
                        text = self.t("The new setting takes effect in a new session. Your current job will keep running.")
                    else:
                        text = self.t("Your new settings take effect when you restart {client}. "
                                      "You can keep working until then. CM1B won’t close the app.", client=client.name)
                if client.kind == "codex" and previous.server_name == "cm1b":
                    text += " " + self.t("This also renames cm1b to CM1B. Update any external rules that use the old name.")
                self.ask_connection(title, text, choices, client=client, vault=previous.vault, versions=versions)
        else:
            save()

    def save_connection(self, item, action, client, previous, capture_mode, restart, *, approved=()):
        refresh = action.operation in ("upgrade", "codex_name") and previous.state != "Disabled"

        def show(status: Status) -> None:
            self.rows[item] = client, status
            self.updates.schedule_connections()
            self.apps.set(item, "status", self.status_text(status))
            stays_disabled = action.operation == "upgrade" and previous.state == "Disabled"
            expected = "Disabled" if action.operation == "disable" or stays_disabled else "Connected"
            if status.state != expected:
                raise RuntimeError(status.detail or f"{client.name} reports {status.state}. Refresh apps to review.")
            if status.profile_updates or status.profile_issues:
                self.notice_text("Review Hermes profiles again before updating.", error=True)
            elif client.kind == "hermes" and refresh and not restart:
                self.notice_text("Settings saved. Restart the gateway here when you’re ready.")
            elif client.kind == "codex" and refresh and not approved and status.needs_switch:
                self.notice_text("Connection saved. Codex stayed open. You can switch later from this card.")
            elif action.operation == "refresh_profile":
                self.notice_text("Settings checked. Running sessions were left unchanged.")
            elif refresh:
                self.notice_text(self.t("{client} · Connection updated.", client=client.name))
            else:
                self.notice_text(f"{client.name} · {self.status_text(status)}")

        options = {}
        if action.operation in ("install", "connect", "capture"):
            options["live_capture"] = capture_mode

        def work():
            from . import auto_connections
            if refresh and previous.profile_updates:
                try:
                    status = runtime_status.refresh_profiles(self.desktop, client, previous)
                except (ValueError, OSError, RuntimeError, ReviewError):
                    # Successful profiles keep their verified routes. Display any remaining
                    # work and require another user action before attempting a restart.
                    status = runtime_status.observe(self.desktop, [(client, client_status(self.desktop, client))])[0][1]
                    return status, "review"
            elif refresh:
                status = auto_connections.refresh_one(self.desktop, client, previous)
            else:
                if action.operation == "upgrade" and client.kind == "hermes":
                    # Even a disabled managed profile can still have an old process.
                    _, route = auto_connections._current(client)
                    if not route or route.enabled:
                        raise ValueError("Profile changed")
                    try:
                        auto_connections._quiet(client, route)
                    except auto_connections.Busy as exc:
                        raise ValueError("Wait for Hermes to exit before updating a disabled profile.") from exc
                status = change_integration(self.desktop, client, action.operation, action.vault, **options)
            status = runtime_status.observe(self.desktop, [(client, status)])[0][1]
            if (not restart or status.state != "Connected" or status.upgrade_available
                    or status.profile_updates or status.profile_issues):
                return status, None
            from .gateway_restart import restart_gateway
            return status, ("unsupported" if self.desktop.sandbox else restart_gateway(client.config.parent, consent=True))

        def done(result):
            status, gateway = result
            show(status)
            if gateway == "review":
                self.notice_text("Profile update incomplete. The gateway was left running. Review the profiles.", error=True)
            elif gateway:
                self.gateway_result(gateway, saved=True, client=client, status=status)
            elif approved and client.kind == "codex" and status.needs_switch:
                self.switch_codex(item, client, status, approved)

        self.run(work, done,
                 self.t("Changing the {client} connection…", client=client.name),
                 self.t("Could not update the {client} connection.", client=client.name))

    def close(self) -> None:
        if self.busy:
            self.close_after_index = self.settings.embedding.cancel()
            if not self.close_after_index:
                self.notice_text("Wait for the current action to finish.")
            return
        current = next(name for name, page in self.pages.items() if page is self.active_view)
        if current != self.startup_view:
            try:
                save_startup_view(self.desktop.state_dir, current)
            except (OSError, ReviewError):
                pass
        self.worker.shutdown(wait=False, cancel_futures=True)
        self.settings.close()
        self.root.destroy()
