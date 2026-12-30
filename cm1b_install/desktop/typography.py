"""Keep desktop typefaces private to CM1B and size them on the same grid as its controls."""
from __future__ import annotations

import ctypes
from functools import cache
import os
from pathlib import Path
import sys
from tkinter import TkVersion, font

FONTS = Path(__file__).resolve().with_name("assets") / "fonts"
FACES = ("CM1BSans-Regular.ttf", "CM1BSans-Bold.ttf", "CM1BSerif-Regular.ttf", "CM1BMono-Regular.ttf")


def _register_macos(path: Path) -> None:
    foundation = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")
    core_text = ctypes.CDLL("/System/Library/Frameworks/CoreText.framework/CoreText")
    url_for_file = foundation.CFURLCreateFromFileSystemRepresentation
    url_for_file.argtypes = ctypes.c_void_p, ctypes.c_char_p, ctypes.c_long, ctypes.c_bool
    url_for_file.restype = ctypes.c_void_p
    release = foundation.CFRelease
    release.argtypes = (ctypes.c_void_p,)
    release.restype = None
    register = core_text.CTFontManagerRegisterFontsForURL
    register.argtypes = ctypes.c_void_p, ctypes.c_uint32, ctypes.c_void_p
    register.restype = ctypes.c_bool
    data = os.fsencode(path)
    url = url_for_file(None, data, len(data), False)
    if url:
        try:
            register(url, 1, None)  # kCTFontManagerScopeProcess
        finally:
            release(url)


@cache
def register_fonts() -> None:
    """Register the four packaged files once per process. Never install system fonts."""
    for filename in FACES:
        path = FONTS / filename
        try:
            if not path.is_file():
                continue
            if sys.platform == "win32":
                register = ctypes.windll.gdi32.AddFontResourceExW
                register.argtypes = ctypes.c_wchar_p, ctypes.c_uint, ctypes.c_void_p
                register(str(path), 0x10, None)  # FR_PRIVATE
            elif sys.platform == "darwin":
                _register_macos(path)
            elif sys.platform.startswith("linux"):
                register = ctypes.CDLL("libfontconfig.so.1").FcConfigAppFontAddFile
                register.argtypes = ctypes.c_void_p, ctypes.c_char_p
                register(None, os.fsencode(path))  # Current process's Fontconfig configuration.
        except (AttributeError, OSError):
            # A minimal Tk build may have no Fontconfig. Check Tk's actual families below.
            continue


def layout_scale(system: str, scaling: float) -> float:
    # Aqua already reports logical points, including on Retina displays.
    # X11 commonly reports 100 DPI for a standard 96 DPI desktop.
    if system == "aqua" or system == "x11" and scaling * 72 <= 102:
        return 1.0
    return round(scaling * 72) / 96


class Typography:
    def __init__(self, root):
        register_fonts()
        system = root.tk.call("tk", "windowingsystem")
        self.scale = layout_scale(system, float(root.tk.call("tk", "scaling")))
        self.aqua = system == "aqua"
        available = {name.casefold(): name for name in font.families(root)}

        def choose(*options, fallback):
            return next((available[name.casefold()] for name in options if name.casefold() in available), fallback)

        default = font.nametofont("TkDefaultFont", root=root).actual("family")
        fixed = font.nametofont("TkFixedFont", root=root).actual("family")
        self.family = choose("CM1B Sans", "Segoe UI Variable Text", "Segoe UI", "Helvetica Neue", "Noto Sans",
                             "Liberation Sans", fallback=default)
        self.display_family = choose("CM1B Serif", "Georgia", "Noto Serif", "DejaVu Serif", fallback=self.family)
        self.mono_family = choose("CM1B Mono", "Courier New", "Liberation Mono", fallback=fixed)
        for name, family, size, weight in (
            ("TkDefaultFont", self.family, 10, "normal"),
            ("TkTextFont", self.family, 10, "normal"),
            ("TkHeadingFont", self.family, 10, "bold"),
            ("TkMenuFont", self.family, 10, "normal"),
            ("TkFixedFont", self.mono_family, 10, "normal"),
        ):
            font.nametofont(name, root=root).configure(family=family, size=self.size(size), weight=weight)
        # ttk's entry-derived widgets use a widget option in preference to the style font.
        root.option_add("*TEntry.font", self.face(10))
        root.option_add("*TCombobox.font", self.face(10))

    def size(self, points: int) -> int:
        # Tk 9 on Aqua already converts a positive point size to Cocoa units
        # (tkMacOSXFont.c divides by 0.75). Converting here too enlarges it twice.
        if self.aqua and TkVersion >= 9:
            return points
        # Tk 8.6 on Aqua takes logical units. Win32 and X11 take negative pixels.
        pixels = max(1, int(points * 96 / 72 * self.scale + 0.5))
        return pixels if self.aqua else -pixels

    def face(self, points: int, *, bold=False, display=False):
        family = self.display_family if display else self.family
        return family, self.size(points), "bold" if bold else "normal"
