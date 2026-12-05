"""The CM1B desktop workspace and its connection controls."""
from __future__ import annotations

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
import tkinter as tk
from tkinter import filedialog, font, simpledialog, ttk
from typing import Callable
import webbrowser

from ..maintenance import manage as manage_daily_backup
from .clients import Client, Desktop, find_clients
from .connections import Status, change_integration, client_status, validate_vault

# The paper and clay of the README system map, and the obsidian and copper of its hero.
PAPER = "#F5F1E9"
CARD = "#FFFDF8"
INK = "#1C1D21"
MUTED = "#625D58"
RULE = "#D9D0C3"
OUTLINE = "#867A6E"
CLAY = "#9B5032"
CLAY_DEEP = "#824128"
SELECTED = "#ECE1D7"  # Paper tinted with clay.
OBSIDIAN = "#151619"
ASH = "#B6B0A6"
COPPER = "#D99771"
ASSETS = Path(__file__).resolve().with_name("assets")
APP_ICON = ASSETS / "cm1b-app-icon.png.b64"
GITHUB_ICON = ASSETS / "github-mark.png.b64"
GITHUB_ICON_SIZES = (16, 20, 24, 28, 32, 40, 48)
GITHUB_PROFILE = "https://github.com/canyrtcn"
PROVIDER_ICONS = ("claude-code", "claude-desktop", "codex", "hermes", "antigravity")
PROVIDER_ICON_SIZES = (16, 24, 30, 36, 42, 48, 60, 72)


@dataclass(frozen=True)
class Action:
    label: str
    operation: str
    vault: Path | None = None


def next_step(client: Client, status: Status, target: Path | None, vaults: list[Path]) -> tuple[str, Action | None]:
    choose = Action("Choose vault…", "choose")
    state = status.state
    if state == "Check settings":
        return f"{status.detail} Review the settings file, then refresh apps.", None
    if state == "Setup needed":
        return f"{status.detail} Refresh apps after setup.", None
    if not client.installed:
        return "Install this app on this computer, then refresh apps.", None
    if target is not None and status.backup_vault is not None and target != status.backup_vault:
        return "This Hermes profile is paired with another vault for backups. Choose its vault or a separate profile.", None
    if state == "Ready to install":
        if target is None:
            return "Choose a target vault to install this connection.", choose
        return f"Set up this app to use {target.name or target}.", Action("Install connection", "install", target)

    saved = status.vault if status.vault in vaults else None
    if status.upgrade_available and saved is not None and target in (None, saved):
        return ("Use this CM1B package with the existing vault. Close the client before continuing.",
                Action("Update connection", "upgrade", saved))
    if state == "Needs repair":
        if target is None and saved is None:
            return "Choose an existing vault folder to repair this connection.", choose
        where = "the target vault" if target else "its configured vault"
        return f"Rebuild this connection using {where}.", Action("Repair connection", "connect", target or saved)
    if target is not None and target != status.vault:
        if state == "Disabled":
            return f"Enable this connection with {target.name or target}.", Action("Connect to target", "connect", target)
        return f"Switch this app to {target.name or target}.", Action("Switch vault", "connect", target)
    if state == "Disabled":
        if saved is None:
            return "The saved vault folder is unavailable. Choose a target vault to reconnect.", choose
        return "Enable this connection to use its saved vault again.", Action("Enable", "enable", saved)
    return "To switch vaults, choose a different target vault above.", None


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
    return entries, vaults, target


def use_windows_header(root: tk.Tk, header: tk.Frame, controls: tk.Frame,
                       maximize: ttk.Button) -> Callable[[int], None] | None:
    """Put the Tk header in the caption area and retain the native window frame."""
    import ctypes as ct
    from ctypes import wintypes as win

    class HighContrast(ct.Structure):
        _fields_ = [("size", win.UINT), ("flags", win.DWORD), ("scheme", win.LPWSTR)]

    class MouseTracking(ct.Structure):
        _fields_ = [("size", win.DWORD), ("flags", win.DWORD), ("window", win.HWND), ("hover_time", win.DWORD)]

    def api(library, name, result, *parameters):
        function = getattr(library, name)
        function.restype, function.argtypes = result, parameters
        return function

    user, common = ct.windll.user32, ct.windll.comctl32
    system_parameters = api(user, "SystemParametersInfoW", win.BOOL, win.UINT, win.UINT, ct.c_void_p, win.UINT)
    contrast = HighContrast(size=ct.sizeof(HighContrast))
    # SPI_GETHIGHCONTRAST and HCF_HIGHCONTRASTON.
    if not system_parameters(0x0042, contrast.size, ct.byref(contrast), 0) or contrast.flags & 1:
        return None

    subclass = ct.WINFUNCTYPE(ct.c_ssize_t, win.HWND, win.UINT, win.WPARAM, win.LPARAM, ct.c_size_t, ct.c_size_t)
    install = api(common, "SetWindowSubclass", win.BOOL, win.HWND, subclass, ct.c_size_t, ct.c_size_t)
    remove = api(common, "RemoveWindowSubclass", win.BOOL, win.HWND, subclass, ct.c_size_t)
    forward = api(common, "DefSubclassProc", ct.c_ssize_t, win.HWND, win.UINT, win.WPARAM, win.LPARAM)
    get_rect = api(user, "GetWindowRect", win.BOOL, win.HWND, ct.POINTER(win.RECT))
    is_zoomed = api(user, "IsZoomed", win.BOOL, win.HWND)
    post = api(user, "PostMessageW", win.BOOL, win.HWND, win.UINT, win.WPARAM, win.LPARAM)
    track_mouse = api(user, "TrackMouseEvent", win.BOOL, ct.POINTER(MouseTracking))
    capture_mouse = api(user, "SetCapture", win.HWND, win.HWND)
    release_mouse = api(user, "ReleaseCapture", win.BOOL)
    to_screen = api(user, "ClientToScreen", win.BOOL, win.HWND, ct.POINTER(win.POINT))
    set_position = api(user, "SetWindowPos", win.BOOL, win.HWND, win.HWND, ct.c_int, ct.c_int, ct.c_int,
                       ct.c_int, win.UINT)

    root.update_idletasks()  # Tk creates the outer HWND during idle processing.
    window = int(root.frame(), 0)
    header_window, controls_window, maximize_window = header.winfo_id(), controls.winfo_id(), maximize.winfo_id()
    resize_hits = range(10, 18)
    caption_hit, client_hit, maximize_hit = 2, 1, 9  # HTCAPTION, HTCLIENT, HTMAXBUTTON.
    hovered = pressed = False

    def contains(hwnd, x, y):
        rect = win.RECT()
        return get_rect(hwnd, ct.byref(rect)) and rect.left <= x < rect.right and rect.top <= y < rect.bottom

    def header_hit(x, y):
        if not contains(header_window, x, y):
            return None
        if not is_zoomed(window):
            outer, header_rect = win.RECT(), win.RECT()
            if get_rect(window, ct.byref(outer)) and get_rect(header_window, ct.byref(header_rect)):
                inset = header_rect.left - outer.left
                if y - outer.top < inset:
                    if x - outer.left < inset * 2:
                        return 13  # HTTOPLEFT
                    if outer.right - x <= inset * 2:
                        return 14  # HTTOPRIGHT
                    return 12  # HTTOP
        if contains(maximize_window, x, y):
            return maximize_hit  # Windows 11 uses this target for Snap Layouts.
        if contains(controls_window, x, y):
            return client_hit  # Minimize and close are regular Tk buttons.
        return caption_hit  # Drag, double-click and system menu use the native caption.

    def set_maximize_hover(active):
        nonlocal hovered
        if hovered != active:
            hovered = active
            if maximize.winfo_exists():
                maximize.state(("active" if active else "!active",))
            if active:
                # TME_NONCLIENT | TME_LEAVE.
                tracker = MouseTracking(size=ct.sizeof(MouseTracking), flags=0x0012, window=window)
                track_mouse(ct.byref(tracker))

    def header_windows(widget):
        yield widget.winfo_id()
        for child in widget.winfo_children():
            yield from header_windows(child)

    def point(lparam):
        return win.POINT(ct.c_short(lparam & 0xFFFF).value, ct.c_short(lparam >> 16).value)

    def system_command(command: int) -> None:
        post(window, 0x0112, command, 0)  # WM_SYSCOMMAND

    @subclass
    def window_proc(hwnd, message, wparam, lparam, identifier, _data):
        nonlocal pressed
        if message == 0x0083 and hwnd == window:  # WM_NCCALCSIZE
            rect = win.RECT.from_address(lparam)  # The first RECT for either value of wParam.
            left, top = rect.left, rect.top
            forward(hwnd, message, wparam, lparam)
            # The app paints to the top edge. Maximized windows extend the
            # resize borders outside the work area, so keep that inset there.
            rect.top = top + (rect.left - left if is_zoomed(hwnd) else 0)
            return 0
        if message == 0x0084:  # WM_NCHITTEST
            location = point(lparam)
            custom_hit = header_hit(location.x, location.y)
            if hwnd == window:
                native_hit = forward(hwnd, message, wparam, lparam)
                if native_hit in resize_hits or custom_hit is None:
                    return native_hit
                return custom_hit
            # Tk's header widgets are child HWNDs. Let non-client events reach the wrapper.
            if custom_hit not in (None, client_hit):
                return -1  # HTTRANSPARENT
        if hwnd == window:
            if message == 0x00A0:  # WM_NCMOUSEMOVE
                set_maximize_hover(wparam == maximize_hit)
            elif message == 0x02A2:  # WM_NCMOUSELEAVE
                set_maximize_hover(False)
            elif message in (0x00A1, 0x00A3) and wparam == maximize_hit:  # WM_NCLBUTTONDOWN / DBLCLK
                # Snap uses the non-client hit target. The app handles its own button press.
                capture_mouse(hwnd)
                pressed = True
                maximize.state(("pressed",))
                return 0
            elif pressed and message == 0x0202:  # WM_LBUTTONUP while captured.
                pressed = False
                maximize.state(("!pressed",))
                release_mouse()
                location = point(lparam)
                if to_screen(hwnd, ct.byref(location)) and contains(maximize_window, location.x, location.y):
                    system_command(0xF120 if is_zoomed(hwnd) else 0xF030)  # SC_RESTORE / SC_MAXIMIZE
                return 0
            elif pressed and message == 0x0215:  # WM_CAPTURECHANGED
                pressed = False
                if maximize.winfo_exists():
                    maximize.state(("!pressed",))
        if message == 0x0082:  # WM_NCDESTROY
            remove(hwnd, window_proc, identifier)
        return forward(hwnd, message, wparam, lparam)

    installed = []
    for hwnd in (window, root.winfo_id(), *header_windows(header)):
        if not install(hwnd, window_proc, 0, 0):
            break
        installed.append(hwnd)
    else:
        # SWP_FRAMECHANGED without moving, resizing, reordering or activating the window.
        if set_position(window, None, 0, 0, 0, 0, 0x0037):
            root._windows_header_proc = window_proc  # Keep the native callbacks alive.
            return system_command
    for hwnd in reversed(installed):
        remove(hwnd, window_proc, 0)
    return None


class IntegrationWindow:
    def __init__(self, root: tk.Tk, desktop: Desktop):
        self.root, self.desktop = root, desktop
        self.worker = ThreadPoolExecutor(max_workers=1)
        self.busy = False
        self.vault: Path | None = None
        self.vaults: list[Path] = []
        self.rows: dict[str, tuple[Client, Status]] = {}
        self.family = next((name for name in ("Helvetica Neue", "Arial") if name in font.families(root)),
                           "TkDefaultFont")
        self.path_font = font.Font(root=root, family=self.family, size=9)
        # Keep the row and icon proportions when Tk is running on a high-DPI display.
        self.scale = float(root.tk.call("tk", "scaling")) * 0.75
        root.title("CM1B – App integrations")
        root.geometry(f"{self.px(1112)}x{self.px(672)}")
        root.minsize(self.px(738), self.px(630))
        root.configure(background=PAPER)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.styles()
        # Tk reads the original brand PNG from base64, keeping the release asset text-based.
        logo = tk.PhotoImage(master=root, data=APP_ICON.read_text(encoding="ascii"), format="png")
        self.logo = logo.subsample(max(1, round(logo.width() / self.px(40))))
        root.iconphoto(False, logo.subsample(8), logo.subsample(16), logo.subsample(32), logo.subsample(64))
        self.images = self.make_images()
        self.build()
        self.refresh()

    def px(self, pixels: int) -> int:
        return round(pixels * self.scale)

    def label(self, parent, text="", *, variable=None, size=10, bold=False, color=INK, background=CARD):
        return tk.Label(parent, text=text, textvariable=variable, anchor="w", justify="left",
                        font=(self.family, size, "bold" if bold else "normal"),
                        foreground=color, background=background, padx=0, pady=0)

    def styles(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure("TButton", font=(self.family, 10, "bold"), padding=(self.px(12), self.px(8)),
                        foreground=INK, background=CARD, bordercolor=OUTLINE, lightcolor=OUTLINE,
                        darkcolor=OUTLINE, focuscolor=CLAY, relief="solid", borderwidth=1)
        style.map("TButton", background=[("disabled", PAPER), ("pressed", SELECTED), ("active", PAPER)],
                  foreground=[("disabled", MUTED)],
                  bordercolor=[("disabled", RULE), ("focus", CLAY), ("active", CLAY)],
                  lightcolor=[("pressed", CLAY)], darkcolor=[("pressed", CLAY)])
        style.configure("Primary.TButton", background=CLAY, foreground=CARD, bordercolor=CLAY,
                        lightcolor=CLAY, darkcolor=CLAY, focuscolor=CARD)
        style.map("Primary.TButton", background=[("disabled", PAPER), ("pressed", CLAY_DEEP), ("active", CLAY_DEEP)],
                  foreground=[("disabled", MUTED)], bordercolor=[("disabled", RULE), ("focus", INK)])
        style.configure("Profile.TButton", font=(self.family, 9), padding=(self.px(6), self.px(3)),
                        foreground=MUTED, background=CARD, bordercolor=CARD, lightcolor=CARD, darkcolor=CARD)
        style.map("Profile.TButton", foreground=[("active", INK)])
        style.configure("Vault.TCombobox", padding=(self.px(10), self.px(7)), bordercolor=OUTLINE,
                        lightcolor=CARD, darkcolor=CARD, background=CARD, fieldbackground=CARD, arrowcolor=CLAY)
        style.map("Vault.TCombobox", fieldbackground=[("disabled", PAPER), ("readonly", CARD)],
                  foreground=[("disabled", MUTED), ("readonly", INK)], arrowcolor=[("disabled", MUTED)],
                  background=[("disabled", PAPER), ("pressed", SELECTED), ("active", PAPER)],
                  bordercolor=[("disabled", RULE), ("focus", CLAY)], selectbackground=[("readonly", CARD)],
                  selectforeground=[("readonly", INK)])
        style.configure("ComboboxPopdownFrame", bordercolor=OUTLINE)
        self.root.option_add("*TCombobox*Listbox.font", (self.family, 10))
        self.root.option_add("*TCombobox*Listbox.background", CARD)
        self.root.option_add("*TCombobox*Listbox.foreground", INK)
        self.root.option_add("*TCombobox*Listbox.selectBackground", CLAY)
        self.root.option_add("*TCombobox*Listbox.selectForeground", CARD)
        style.configure("Path.TEntry", font=self.path_font, padding=(self.px(8), self.px(3)), foreground=MUTED,
                        borderwidth=1,
                        fieldbackground=PAPER, bordercolor=RULE, lightcolor=RULE, darkcolor=RULE,
                        insertcolor=INK)
        style.map("Path.TEntry", fieldbackground=[("readonly", PAPER)], bordercolor=[("focus", CLAY)],
                  lightcolor=[("focus", CLAY)], darkcolor=[("focus", CLAY)],
                  selectbackground=[("focus", CLAY)], selectforeground=[("focus", CARD)])
        style.configure("Apps.Treeview", font=(self.family, 10), rowheight=self.px(59),
                        background=CARD, fieldbackground=CARD, foreground=INK,
                        borderwidth=0, relief="flat", bordercolor=CARD, lightcolor=CARD, darkcolor=CARD)
        style.map("Apps.Treeview", background=[("selected", SELECTED)],
                  foreground=[("selected", CLAY_DEEP)], focuscolor=[("focus", CLAY)])
        style.configure("Apps.Treeview.Heading", font=(self.family, 9, "bold"),
                        padding=(self.px(12), self.px(8)), foreground=MUTED, background=PAPER,
                        relief="flat", borderwidth=0, lightcolor=PAPER, darkcolor=PAPER, bordercolor=PAPER)
        style.map("Apps.Treeview.Heading", background=[("active", PAPER), ("pressed", PAPER)])
        style.layout("Apps.Treeview.Item", [("Treeitem.padding", {"sticky": "nswe", "children": [
            ("Treeitem.image", {"side": "left", "sticky": ""}), ("Treeitem.text", {"sticky": "w"})]})])
        style.layout("Apps.Vertical.TScrollbar", [("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("Vertical.Scrollbar.thumb", {"sticky": "nswe"})]})])
        style.configure("Apps.Vertical.TScrollbar", background=OUTLINE, troughcolor=PAPER,
                        arrowsize=self.px(8), borderwidth=0, lightcolor=OUTLINE, darkcolor=OUTLINE)
        style.map("Apps.Vertical.TScrollbar", background=[("pressed", CLAY_DEEP), ("active", MUTED)])
        style.configure("Work.Horizontal.TProgressbar", background=CLAY, troughcolor=SELECTED,
                        bordercolor=SELECTED, lightcolor=CLAY, darkcolor=CLAY, thickness=self.px(4))

    def make_images(self) -> dict[tuple[str, bool], tk.PhotoImage]:
        tile_size = self.px(32)
        vault = tk.PhotoImage(master=self.root, width=tile_size, height=tile_size)
        vault.put(SELECTED, to=(0, 0, tile_size, tile_size))
        for box in ((7, 9, 15, 11), (7, 11, 25, 13), (7, 13, 9, 23), (23, 13, 25, 23), (7, 23, 25, 25)):
            vault.put(CLAY, to=tuple(self.px(value) for value in box))
        images = {("vault", False): vault}

        # Each asset contains antialiased sizes from left to right for Tk's DPI scales.
        size = min(PROVIDER_ICON_SIZES, key=lambda value: abs(value - self.px(24)))
        offset = sum(value for value in PROVIDER_ICON_SIZES if value < size)
        left, top = self.px(12), self.px(13)
        inset = (tile_size - size) // 2
        for name in PROVIDER_ICONS:
            path = ASSETS / "providers" / f"{name}.png.b64"
            try:
                logo = tk.PhotoImage(master=self.root, data=path.read_text(encoding="ascii"), format="png")
            except (OSError, UnicodeError, tk.TclError):
                logo = None
            for selected in (False, True):
                icon = tk.PhotoImage(master=self.root, width=self.px(56), height=self.px(59))
                if selected:
                    icon.put(CLAY, to=(0, 0, self.px(3), icon.height()))
                if logo is not None:
                    icon.put(CARD if selected else SELECTED, to=(left, top, left + tile_size, top + tile_size))
                    self.root.tk.call(icon, "copy", logo, "-from", offset, 0, offset + size, size,
                                      "-to", left + inset, top + inset, "-compositingrule", "overlay")
                images[name, selected] = icon
        return images

    def build(self) -> None:
        pad = self.px(28)
        self.root.columnconfigure(0, weight=1)
        self.root.rowconfigure(2, weight=1)
        self.build_brand_header(pad)

        main = tk.Frame(self.root, background=PAPER, padx=pad, pady=self.px(21))
        main.grid(row=2, column=0, sticky="nsew")
        main.columnconfigure(0, weight=1)
        main.rowconfigure(2, weight=1)

        heading = tk.Frame(main, background=PAPER)
        heading.grid(row=0, column=0, sticky="ew", pady=(0, self.px(17)))
        heading.columnconfigure(0, weight=1)
        self.label(heading, "App integrations", size=27, bold=True, background=PAPER).grid(
            row=0, column=0, sticky="w")
        self.refresh_button = ttk.Button(heading, text="Refresh apps", command=self.refresh)
        self.refresh_button.grid(row=0, column=1, rowspan=2, sticky="e")
        self.label(heading, "Connect your apps to an Obsidian vault.", color=MUTED, background=PAPER).grid(
            row=1, column=0, sticky="w", pady=(self.px(3), 0))
        self.build_vault(main)

        workspace = tk.Frame(main, background=RULE, highlightbackground=RULE, highlightthickness=1)
        workspace.grid(row=2, column=0, sticky="nsew", pady=(self.px(17), 0))
        workspace.columnconfigure(0, weight=3, minsize=self.px(350))
        workspace.columnconfigure(1, weight=2, minsize=self.px(298))
        workspace.rowconfigure(0, weight=1)
        workspace.grid_propagate(False)
        self.build_apps(workspace)
        self.build_inspector(workspace)

        footer = tk.Frame(self.root, background=CARD, padx=pad, pady=self.px(9))
        tk.Frame(self.root, background=RULE, height=1).grid(row=3, column=0, sticky="ew")
        footer.grid(row=4, column=0, sticky="ew")
        footer.columnconfigure(0, weight=1)
        self.feedback = tk.StringVar()
        self.notice = self.label(footer, variable=self.feedback, color=MUTED, size=9)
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
        self.github_button = ttk.Button(footer, text="GitHub · @canyrtcn", image=self.github_icon,
                                        compound="left", cursor="hand2", style="Profile.TButton",
                                        command=self.open_github_profile)
        self.github_button.grid(row=0, column=2, sticky="e", padx=(self.px(12), 0))

    def build_brand_header(self, pad: int) -> None:
        top = tk.Frame(self.root, background=OBSIDIAN)
        top.grid(row=0, column=0, sticky="ew")
        top.columnconfigure(1, weight=1)
        brand = tk.Frame(top, background=OBSIDIAN)
        brand.grid(row=0, column=0, padx=(pad, 0), pady=self.px(8))
        tk.Label(brand, image=self.logo, background=OBSIDIAN, borderwidth=0).pack(side="left")
        self.label(brand, "CM1B", size=13, bold=True, color=PAPER, background=OBSIDIAN).pack(
            side="left", padx=(self.px(10), self.px(14)))
        self.label(brand, "Cross Memory One Brain", size=9, color=ASH, background=OBSIDIAN).pack(side="left")
        if self.desktop.sandbox is not None:
            self.label(top, "Sandbox preview", size=9, color=COPPER, bold=True, background=OBSIDIAN).grid(
                row=0, column=1, padx=pad, sticky="e")
        tk.Frame(self.root, background=RULE, height=1).grid(row=1, column=0, sticky="ew")
        if self.root.tk.call("tk", "windowingsystem") == "win32":
            self.build_window_controls(top, pad)

    def build_window_controls(self, header: tk.Frame, pad: int) -> None:
        root = self.root
        style = ttk.Style(root)
        for name, hover, pressed in (("Window.TButton", "#2D2D31", "#3C3B3F"),
                                     ("Close.Window.TButton", CLAY_DEEP, CLAY)):
            style.configure(name, background=OBSIDIAN, bordercolor=OBSIDIAN, lightcolor=OBSIDIAN,
                            darkcolor=OBSIDIAN, borderwidth=1, padding=(self.px(13), self.px(9)), focuscolor=COPPER)
            style.map(name, background=[("pressed", pressed), ("active", hover)],
                      bordercolor=[("focus", COPPER)], lightcolor=[], darkcolor=[])

        # Use pixel-aligned versions of the standard window symbols at Tk's scale.
        square = ((1, 1, 11, 2), (1, 10, 11, 11), (1, 2, 2, 10), (10, 2, 11, 10))
        restore = ((4, 0, 12, 1), (4, 1, 5, 3), (11, 1, 12, 8), (9, 7, 11, 8),
                   (0, 3, 9, 4), (0, 11, 9, 12), (0, 4, 1, 11), (8, 4, 9, 11))
        cross = tuple((x, y, x + 1, y + 1) for x in range(1, 11) for y in (x, 11 - x))
        symbols = {"Minimize": ((1, 6, 11, 7),), "Maximize": square, "Restore": restore, "Close": cross}
        self.window_icons = {}
        for name, boxes in symbols.items():
            icon = tk.PhotoImage(master=root, width=self.px(12), height=self.px(12))
            for box in boxes:
                icon.put(PAPER, to=tuple(self.px(value) for value in box))
            self.window_icons[name] = icon

        controls = tk.Frame(header, background=OBSIDIAN)
        controls.grid(row=0, column=2, padx=(0, pad), sticky="e")

        buttons = {}
        for name in ("Minimize", "Maximize", "Close"):
            button = ttk.Button(controls, text=name, image=self.window_icons[name],
                                style="Close.Window.TButton" if name == "Close" else "Window.TButton")
            button.pack(side="left")
            buttons[name] = button
        maximize = buttons["Maximize"]
        system_command = use_windows_header(root, header, controls, maximize)
        if system_command is None:
            controls.destroy()
            return
        buttons["Minimize"].configure(command=lambda: system_command(0xF020))  # SC_MINIMIZE
        maximize.configure(command=lambda: system_command(0xF120 if root.state() == "zoomed" else 0xF030))
        buttons["Close"].configure(command=self.close)

        def update_maximize(event) -> None:
            if event.widget is root:
                name = "Restore" if root.state() == "zoomed" else "Maximize"
                maximize.configure(text=name, image=self.window_icons[name])

        root.bind("<Configure>", update_maximize, add="+")
        title = "CM1B – Cross Memory One Brain"
        if self.desktop.sandbox is not None:
            title += " · Sandbox preview"
        root.title(title)
        # The custom header is inside the client area, so include its height in the minimum.
        root.minsize(self.px(738), self.px(656))
        root.geometry(f"{self.px(1112)}x{self.px(722)}")

    def build_vault(self, main: tk.Frame) -> None:
        panel = tk.Frame(main, background=CARD, highlightbackground=RULE, highlightthickness=1,
                         padx=self.px(16), pady=self.px(13))
        panel.grid(row=1, column=0, sticky="ew")
        panel.columnconfigure(2, weight=1)
        tk.Label(panel, image=self.images["vault", False], borderwidth=0, background=CARD).grid(
            row=0, column=0, sticky="w", padx=(0, self.px(11)))
        context = tk.Frame(panel, background=CARD)
        context.grid(row=0, column=1, rowspan=2, sticky="nw", padx=(0, self.px(24)))
        self.label(context, "Target vault", size=12, bold=True).pack(anchor="w")
        self.label(context, "Obsidian folder", size=9, color=MUTED).pack(anchor="w", pady=(self.px(3), 0))

        self.vault_picker = ttk.Combobox(panel, state="readonly", width=1, style="Vault.TCombobox",
                                         font=(self.family, 10))
        self.vault_picker.grid(row=0, column=2, sticky="ew")
        self.vault_picker.bind("<<ComboboxSelected>>", self.select_vault)
        self.browse_button = ttk.Button(panel, text="Choose folder…", command=self.browse)
        self.browse_button.grid(row=0, column=3, padx=(self.px(8), 0), sticky="e")
        self.backup_button = ttk.Button(panel, text="Daily backup…", command=self.daily_backup)
        self.backup_button.grid(row=0, column=4, padx=(self.px(8), 0), sticky="e")
        self.vault_path, path_field = self.path_field(panel)
        path_field.grid(row=1, column=2, columnspan=3, sticky="ew", pady=(self.px(3), 0))

    def build_apps(self, workspace: tk.Frame) -> None:
        panel = tk.Frame(workspace, background=CARD)
        panel.grid(row=0, column=0, sticky="nsew", padx=(0, 1))
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)
        header = tk.Frame(panel, background=CARD, padx=self.px(16), pady=self.px(13))
        header.grid(row=0, column=0, sticky="ew")
        self.label(header, "Apps on this computer", size=13, bold=True).pack(side="left")
        self.app_count = tk.StringVar()
        self.label(header, variable=self.app_count, size=9, color=MUTED).pack(side="right")

        list_panel = tk.Frame(panel, background=CARD, padx=self.px(10))
        list_panel.grid(row=1, column=0, sticky="nsew")
        list_panel.columnconfigure(0, weight=1)
        list_panel.rowconfigure(0, weight=1)
        self.apps = ttk.Treeview(list_panel, columns=("status",), show="tree headings",
                                 selectmode="browse", height=4, style="Apps.Treeview")
        self.apps.grid(row=0, column=0, sticky="nsew")
        for name, caption, width, minimum in (("#0", "App", 270, 192), ("status", "Connection", 175, 120)):
            self.apps.heading(name, text=caption, anchor="w")
            self.apps.column(name, anchor="w", width=self.px(width), minwidth=self.px(minimum))
        self.apps.bind("<<TreeviewSelect>>", lambda _: self.render_inspector())
        self.apps.bind("<Button-1>", self.keep_columns, add="+")
        self.scroll = ttk.Scrollbar(list_panel, orient="vertical", command=self.apps.yview,
                                    style="Apps.Vertical.TScrollbar")
        self.scroll.grid(row=0, column=1, sticky="ns")
        self.apps.configure(yscrollcommand=self.scroll_apps)

    def build_inspector(self, workspace: tk.Frame) -> None:
        pad = self.px(18)
        panel = tk.Frame(workspace, background=CARD, padx=pad, pady=self.px(14))
        panel.grid(row=0, column=1, sticky="nsew")
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(5, weight=1)
        self.app_name = tk.StringVar()
        self.app_state = tk.StringVar()
        self.app_scope = tk.StringVar()
        self.label(panel, variable=self.app_name, size=17, bold=True).grid(row=0, column=0, sticky="ew")
        state = tk.Frame(panel, background=CARD)
        state.grid(row=1, column=0, sticky="ew", pady=(self.px(5), 0))
        self.state_label = self.label(state, variable=self.app_state, size=9, bold=True, color=MUTED,
                                      background=PAPER)
        self.state_label.configure(padx=self.px(7), pady=self.px(3))
        self.state_label.pack(side="left", padx=(0, self.px(9)))
        self.label(state, variable=self.app_scope, size=9, color=MUTED).pack(side="left")

        guide = tk.Frame(panel, background=PAPER)
        guide.grid(row=2, column=0, sticky="ew", pady=(self.px(11), self.px(8)))
        guide.columnconfigure(1, weight=1)
        tk.Frame(guide, width=self.px(3), background=CLAY).grid(row=0, column=0, sticky="ns")
        self.hint = tk.StringVar()
        hint_label = self.label(guide, variable=self.hint, background=PAPER, color=INK)
        hint_label.grid(row=0, column=1, sticky="ew", padx=self.px(10), pady=self.px(8))
        guide.bind("<Configure>", lambda event: self.wrap(hint_label, event.width - self.px(23)))

        self.linked_vault_label = tk.StringVar()
        self.linked_vault_group = tk.Frame(panel, background=CARD)
        self.linked_vault_group.grid(row=3, column=0, sticky="ew", pady=(0, self.px(6)))
        self.label(self.linked_vault_group, variable=self.linked_vault_label, size=9, bold=True).pack(fill="x")
        self.linked_vault_path, linked_path = self.path_field(self.linked_vault_group)
        linked_path.pack(fill="x")
        self.config = tk.Frame(panel, background=CARD)
        self.config.grid(row=4, column=0, sticky="ew")
        self.label(self.config, "Settings file", size=9, bold=True).pack(fill="x")
        self.config_path, config_path = self.path_field(self.config)
        config_path.pack(fill="x")

        self.actions = tk.Frame(panel, background=CARD)
        self.actions.grid(row=6, column=0, sticky="ew", pady=(self.px(8), 0))
        tk.Frame(self.actions, height=1, background=RULE).grid(
            row=0, column=0, columnspan=2, sticky="ew", pady=(0, self.px(8)))
        self.actions.columnconfigure(1, weight=1)
        self.primary = ttk.Button(self.actions, style="Primary.TButton")
        self.primary.grid(row=1, column=0, sticky="w", padx=(0, self.px(8)))
        self.disable = ttk.Button(self.actions, text="Disable")
        self.disable.grid(row=1, column=1, sticky="w")

    def path_field(self, parent) -> tuple[tk.StringVar, ttk.Entry]:
        value = tk.StringVar()
        displayed = tk.StringVar()
        entry = ttk.Entry(parent, textvariable=displayed, width=1, state="readonly", style="Path.TEntry",
                          font=self.path_font)
        entry.bind("<Control-a>", self.select_path)
        entry.bind("<Command-a>", self.select_path)

        def show_path(*_):
            text = value.get()
            if entry.focus_get() is not entry:
                text = self.fit_path(text, entry.winfo_width() - 2 * (self.px(8) + 2))
            if displayed.get() != text:
                displayed.set(text)
                entry.selection_clear()
                entry.xview_moveto(0)

        value.trace_add("write", show_path)
        entry.bind("<Configure>", show_path)
        entry.bind("<FocusIn>", show_path)
        entry.bind("<FocusOut>", show_path)
        return value, entry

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

    def scroll_apps(self, start: str, end: str) -> None:
        self.scroll.set(start, end)
        if float(start) == 0 and float(end) == 1:
            self.scroll.grid_remove()
        else:
            self.scroll.grid()

    def selected(self) -> tuple[str, Client, Status] | None:
        selection = self.apps.selection()
        if selection:
            item = selection[0]
            client, status = self.rows[item]
            return item, client, status
        return None

    def set_rows(self, entries: list[tuple[Client, Status]]) -> None:
        selected = self.selected()
        self.apps.delete(*self.apps.get_children())
        self.rows.clear()
        previous = first_installed = None
        name_counts = Counter(client.name for client, _ in entries)
        for index, (client, status) in enumerate(entries):
            item = str(index)
            self.rows[item] = client, status
            name = client.name if name_counts[client.name] == 1 else f"{client.name} · {client.scope.removesuffix(' settings')}"
            self.apps.insert("", "end", item, text=name, image=self.images[client.kind, False],
                             values=(status.state,))
            if client.installed and first_installed is None:
                first_installed = item
            if selected and client.config == selected[1].config and client.kind == selected[1].kind:
                previous = item
        active = previous or first_installed or next(iter(self.rows), None)
        if active is not None:
            self.apps.selection_set(active)
            self.apps.focus(active)
            self.apps.see(active)
        count = sum(client.installed for client, _ in entries)
        self.app_count.set(f"{count} detected")

    def render_controls(self) -> None:
        state = "disabled" if self.busy else "normal"
        self.refresh_button.configure(state=state)
        self.browse_button.configure(state=state)
        self.backup_button.configure(state=state if self.vault is not None and self.desktop.sandbox is None else "disabled")
        captions = [str(vault) if sum(item.name == vault.name for item in self.vaults) > 1
                    else vault.name or str(vault) for vault in self.vaults]
        self.vault_picker.configure(state="readonly" if captions and not self.busy else "disabled",
                                    values=captions)
        if self.vault is None:
            self.vault_picker.set("Select a vault…" if captions else "No vault selected")
            self.vault_path.set("Choose a folder to set the target vault.")
        else:
            self.vault_picker.current(self.vaults.index(self.vault))
            self.vault_path.set(str(self.vault))
        self.render_inspector()

    def render_inspector(self) -> None:
        self.primary.grid_remove()
        self.disable.grid_remove()
        self.actions.grid_remove()
        self.config.grid_remove()
        self.linked_vault_group.grid_remove()
        selected = self.selected()
        if selected is None:
            self.app_name.set("Connections")
            self.app_state.set("")
            self.app_scope.set("")
            self.hint.set("Scanning for apps…" if self.busy else "Refresh apps to check for supported apps.")
            return

        item, client, status = selected
        for row, (app, _) in self.rows.items():
            self.apps.item(row, image=self.images[app.kind, row == item])
        self.app_name.set(client.name)
        self.app_state.set(status.state)
        self.app_scope.set(client.scope)
        connected = status.state == "Connected"
        self.state_label.configure(foreground=CLAY_DEEP if connected else MUTED,
                                   background=SELECTED if connected else PAPER)
        guide, action = next_step(client, status, self.vault, self.vaults)
        self.hint.set(guide)
        if status.vault is not None:
            labels = {"Connected": "Connected vault", "Disabled": "Saved vault", "Needs repair": "Configured vault"}
            self.linked_vault_label.set(f"{labels.get(status.state, 'Vault')}  ·  {status.vault.name or status.vault}")
            self.linked_vault_path.set(str(status.vault))
            self.linked_vault_group.grid()
        self.config_path.set(str(client.config))
        self.config.grid()
        state = "disabled" if self.busy else "normal"
        if action is not None:
            command = self.choose_vault if action.operation == "choose" else lambda: self.apply(item, action)
            self.primary.configure(text=action.label, state=state, command=command)
            self.primary.grid()
            self.actions.grid()
        if status.state in ("Connected", "Needs repair"):
            self.disable.configure(state=state, command=lambda: self.apply(item, Action("Disable", "disable")))
            self.disable.grid(column=0 if action is None else 1)
            self.actions.grid()

    def notice_text(self, message: str, *, error=False) -> None:
        self.feedback.set(message)
        self.notice.configure(foreground=INK if error else CLAY if self.busy else MUTED)

    def open_github_profile(self) -> None:
        try:
            if webbrowser.open_new_tab(GITHUB_PROFILE):
                return
        except (OSError, webbrowser.Error):
            pass
        self.notice_text(f"Could not open a browser. Visit {GITHUB_PROFILE}.", error=True)

    def run(self, work, complete, progress: str, failure: str) -> None:
        if self.busy:
            return
        self.busy = True
        self.notice_text(progress)
        self.progress.grid()
        self.progress.start(25)
        self.render_controls()
        future = self.worker.submit(work)

        def finish() -> None:
            if not future.done():
                self.root.after(60, finish)
                return
            self.busy = False
            self.progress.stop()
            self.progress.grid_remove()
            try:
                complete(future.result())
            except Exception as error:
                self.notice_text(f"{failure} {error}", error=True)
            self.render_controls()

        self.root.after(60, finish)

    def daily_backup(self) -> None:
        vault = self.vault
        if vault is None or self.desktop.sandbox is not None:
            return

        def show(result) -> None:
            selected = result["time"]
            last = (result["last_result"] or {}).get("status", "no recorded run")
            active = f"Daily at {selected}" if result["registered"] and selected else "Off"
            requested = simpledialog.askstring(
                "Daily local backup", f"{vault.name} · {active}\nLast result: {last}\n\n"
                "Enter a local time (HH:MM) or off to remove the schedule.",
                initialvalue=selected or "", parent=self.root,
            )
            if requested is None:
                return
            time = requested.strip()
            remove = time.lower() == "off"

            def saved(status) -> None:
                message = "Daily backup schedule removed." if remove else f"Daily local backup scheduled at {status['time']}."
                self.notice_text(message)

            self.run(lambda: manage_daily_backup(vault, "remove" if remove else "set", None if remove else time),
                     saved, "Updating the backup schedule…", "Could not update the backup schedule.")

        self.run(lambda: manage_daily_backup(vault, "status"), show,
                 "Reading the backup schedule…", "Could not read the backup schedule.")

    def refresh(self) -> None:
        previous = self.vault

        def show(snapshot) -> None:
            entries, self.vaults, self.vault = snapshot
            self.set_rows(entries)
            self.notice_text("Reopen an app to load connection changes." if self.vault is not None
                             else "Choose a target vault to install or switch a connection.")

        self.run(lambda: scan(self.desktop, previous), show, "Scanning for apps and Obsidian vaults…",
                 "Could not refresh apps.")

    def select_vault(self, _event) -> None:
        index = self.vault_picker.current()
        if not self.busy and index >= 0:
            self.set_vault(self.vaults[index])
            self.render_controls()

    def choose_vault(self) -> None:
        if self.vaults:
            self.vault_picker.focus_set()
            self.vault_picker.event_generate("<Down>")
        else:
            self.browse()

    def set_vault(self, vault: Path) -> None:
        self.vault = vault
        self.vaults = sorted({*self.vaults, vault}, key=vault_order)
        self.notice_text(f"Target vault set to {vault.name or vault}.")

    def browse(self) -> None:
        if self.busy:
            return
        directory = filedialog.askdirectory(parent=self.root, title="Choose an Obsidian vault folder",
                                            mustexist=True, initialdir=self.vault or self.desktop.sandbox
                                            or self.desktop.home)
        if directory:
            self.run(lambda: validate_vault(self.desktop, Path(directory)), self.set_vault,
                     "Checking the selected vault…", "Could not choose that vault.")

    def apply(self, item: str, action: Action) -> None:
        client, previous = self.rows[item]

        def show(status: Status) -> None:
            self.rows[item] = client, status
            self.apps.set(item, "status", status.state)
            stays_disabled = action.operation == "upgrade" and previous.state == "Disabled"
            expected = "Disabled" if action.operation == "disable" or stays_disabled else "Connected"
            if status.state != expected:
                raise RuntimeError(status.detail or f"{client.name} reports {status.state}. Refresh apps to review.")
            self.notice_text(f"{client.name} · {status.state}. Reopen the app or reload its MCP servers.")

        progress = {"install": "Installing", "connect": "Connecting", "enable": "Enabling", "disable": "Disabling",
                    "upgrade": "Updating"}
        self.run(lambda: change_integration(self.desktop, client, action.operation, action.vault), show,
                 f"{progress[action.operation]} the {client.name} connection…",
                 f"Could not update the {client.name} connection.")

    def close(self) -> None:
        if self.busy:
            self.notice_text("Wait for the current action to finish.")
            return
        self.worker.shutdown(wait=False)
        self.root.destroy()
