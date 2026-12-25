"""Small, DPI-aware flat controls for the native desktop workspace."""

from base64 import b64encode
import ctypes
from math import hypot
import struct
import sys
import tkinter as tk
import zlib


def set_visible(widget, show: bool) -> bool:
    """Toggle grid visibility only when state actually changes to avoid layout/repaint storms."""
    shown = bool(widget.winfo_manager())
    if show and not shown:
        widget.grid()
        return True
    if not show and shown:
        widget.grid_remove()
        return True
    return False


def set_widget_state(widget, state: str) -> None:
    """Update a Tk/ttk widget state only when it differs."""
    if str(widget.cget("state")) != state:
        widget.configure(state=state)


def refresh_surface(widget) -> None:
    """Force a clean child repaint on Windows where Tk Canvas/place can leave stale GDI regions."""
    if sys.platform != "win32":
        return
    try:
        if not widget.winfo_exists() or not widget.winfo_ismapped():
            return
        hwnd = widget.winfo_id()
        if hwnd:
            # RDW_INVALIDATE (0x0001) | RDW_ERASE (0x0004) | RDW_ALLCHILDREN (0x0080)
            ctypes.windll.user32.RedrawWindow(hwnd, None, None, 0x0085)
    except (AttributeError, OSError, tk.TclError, ValueError):
        pass


def rgb(color):
    return bytes.fromhex(color.removeprefix("#"))

def png_image(root, width, height, scanlines):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b""))
    return tk.PhotoImage(master=root, data=b64encode(data), format="png")


def rounded_surface(root, radius: int, fill: str, outline: str, stroke: int) -> tk.PhotoImage:
    """Draw a scalable button surface with a transparent, antialiased edge."""
    def distance(position):
        return max(radius - position - 0.5, position + 0.5 - radius - 3, 0)

    size = radius * 2 + 3
    inside, edge = rgb(fill), rgb(outline)
    scanlines = bytearray()
    for y in range(size):
        scanlines.append(0)
        for x in range(size):
            gap = radius - (distance(x) ** 2 + distance(y) ** 2) ** 0.5
            opacity = round(255 * max(0, min(1, gap + 0.5)))
            scanlines.extend(edge if gap < stroke else inside)
            scanlines.append(opacity)
    return png_image(root, size, size, scanlines)


_GLYPHS = {
    "vault": (((3, 7), (3, 18), (21, 18), (21, 8), (12, 8), (10, 6), (3, 6), (3, 7)),),
    "notes": (((5, 3), (15, 3), (19, 7), (19, 21), (5, 21), (5, 3)),
              ((14, 3), (14, 8), (19, 8)), ((8, 12), (15, 12)), ((8, 16), (14, 16))),
    "link": (((10, 13), (5, 18), (3, 18), (2, 15), (7, 10), (9, 10)),
             ((14, 11), (19, 6), (21, 6), (22, 9), (17, 14), (15, 14)), ((8, 16), (16, 8))),
    "chevron": (((7, 10), (12, 15), (17, 10)),),
    "expand": (((4, 9), (4, 4), (9, 4)), ((15, 4), (20, 4), (20, 9)),
               ((20, 15), (20, 20), (15, 20)), ((9, 20), (4, 20), (4, 15))),
}


def glyph(root, name, size, color):
    """Rasterize a small shared set of control symbols at the current DPI."""
    paths = _GLYPHS[name]
    segments = [(sx, sy, dx - sx, dy - sy) for path in paths for (sx, sy), (dx, dy) in zip(path, path[1:])]
    zoom = size / 24
    color = rgb(color)
    scanlines = bytearray()
    for y in range(size):
        scanlines.append(0)
        for x in range(size):
            px, py = (x + .5) / zoom, (y + .5) / zoom
            distance = 24
            for sx, sy, dx, dy in segments:
                portion = max(0, min(1, ((px - sx) * dx + (py - sy) * dy) / (dx * dx + dy * dy)))
                distance = min(distance, hypot(px - sx - portion * dx, py - sy - portion * dy))
            scanlines.extend(color)
            scanlines.append(round(255 * max(0, min(1, (.9 - distance) * zoom + .5))))
    return png_image(root, size, size, scanlines)


def round_panel(frame, radius, outer):
    """Soften the visible exterior while leaving the interior native and focusable."""
    fill = frame.cget("background")
    image = rounded_surface(frame, radius, fill, fill, 0)
    side = image.width() - radius
    for ax, ay, anchor in ((0, 0, "nw"), (1, 0, "ne"), (0, 1, "sw"), (1, 1, "se")):
        corner = tk.PhotoImage(master=frame, width=radius, height=radius)
        x, y = ax * side, ay * side
        frame.tk.call(corner, "copy", image, "-from", x, y, x + radius, y + radius)
        mask = tk.Label(frame, image=corner, borderwidth=0, background=outer, padx=0, pady=0)
        mask.image = corner
        mask.place(relx=ax, rely=ay, anchor=anchor, bordermode="ignore")


def combobox_style(style, root, name, radius, font, padding, palette):
    outer, fill, ink, focus, disabled = palette
    images = [rounded_surface(root, radius, color, border, stroke) for color, border, stroke in
              ((fill, fill, 0), (fill, focus, 2), (disabled, disabled, 0))]
    arrow = glyph(root, "chevron", radius * 2, ink)
    field, chevron = f"{name}.field", f"{name}.downarrow"
    style.element_create(field, "image", images[0], ("disabled", images[2]), ("focus", images[1]),
                         border=radius, padding=0, sticky="nsew")
    arrow_pad = max(4, padding[0] // 2)
    style.element_create(chevron, "image", arrow, padding=(arrow_pad, padding[1], arrow_pad, padding[1]))
    style.layout(f"{name}.TCombobox", [(field, {"sticky": "nsew", "children": [
        (chevron, {"side": "right", "sticky": ""}),
        ("Combobox.padding", {"expand": True, "sticky": "nsew", "children": [
            ("Combobox.textarea", {"sticky": "nsew"})]})]})])
    style.configure(f"{name}.TCombobox", font=font, padding=padding, foreground=ink,
                    background=outer, fieldbackground=fill, insertcolor=ink)
    style.map(f"{name}.TCombobox", selectbackground=[("readonly", fill)], selectforeground=[("readonly", ink)])
    return [*images, arrow]


def button_style(style, root, name, radius, padding, face, foreground, surfaces, text_states=()):
    """Use one image element behind a normal focusable ttk button label."""
    pictures = [rounded_surface(root, radius, fill, outline, stroke) for _, fill, outline, stroke in surfaces]
    variants = [(state, picture) for (state, *_), picture in zip(surfaces[1:], pictures[1:])]
    element = f"{name}.surface"
    style.element_create(element, "image", pictures[0], *variants, border=radius, padding=0, sticky="nsew")
    name += ".TButton"
    style.layout(name, [(element, {"sticky": "nsew", "children": [
        ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})]})])
    style.configure(name, font=face, padding=padding, width=0, foreground=foreground, background=surfaces[0][1])
    style.map(name, foreground=list(text_states))
    return pictures
