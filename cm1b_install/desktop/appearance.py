"""Small, DPI-aware flat controls for the native desktop workspace."""

from base64 import b64encode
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
    """Flush pending Tk geometry and paint events cleanly across Windows, macOS, and Linux."""
    try:
        if widget.winfo_exists() and widget.winfo_ismapped():
            widget.update_idletasks()
    except tk.TclError:
        pass


def center_window(root):
    """Center the decorated Windows frame within the pointer monitor's work area."""
    import ctypes
    from ctypes import wintypes as wt

    class MonitorInfo(ctypes.Structure):
        _fields_ = [("size", wt.DWORD), ("bounds", wt.RECT), ("work", wt.RECT), ("flags", wt.DWORD)]

    user = ctypes.windll.user32
    user.GetAncestor.argtypes = (wt.HWND, wt.UINT)
    user.GetAncestor.restype = wt.HWND
    user.MonitorFromPoint.argtypes = (wt.POINT, wt.DWORD)
    user.MonitorFromPoint.restype = wt.HANDLE
    outer = user.GetAncestor(root.winfo_id(), 2)
    cursor, frame, info = wt.POINT(), wt.RECT(), MonitorInfo()
    info.size = ctypes.sizeof(info)
    if not outer or not user.GetCursorPos(ctypes.byref(cursor)):
        return
    monitor = user.MonitorFromPoint(cursor, 2)
    if not (monitor and user.GetMonitorInfoW(wt.HANDLE(monitor), ctypes.byref(info))
            and user.GetWindowRect(wt.HWND(outer), ctypes.byref(frame))):
        return
    area = info.work
    x = area.left + max(0, (area.right - area.left - (frame.right - frame.left)) // 2)
    y = area.top + max(0, (area.bottom - area.top - (frame.bottom - frame.top)) // 2)
    user.SetWindowPos(wt.HWND(outer), None, x, y, 0, 0, 0x0015)  # NOSIZE | NOZORDER | NOACTIVATE


def composite_surface(widget, *, opacity=255):
    """Let Windows move or reveal a native widget tree as one surface."""
    if sys.platform != "win32":
        return False
    import ctypes
    from ctypes import wintypes

    user = ctypes.windll.user32
    get_style = user.GetWindowLongW
    get_style.argtypes = (wintypes.HWND, ctypes.c_int)
    set_style = user.SetWindowLongW
    set_style.argtypes = (wintypes.HWND, ctypes.c_int, wintypes.LONG)
    set_alpha = user.SetLayeredWindowAttributes
    set_alpha.argtypes = (wintypes.HWND, wintypes.DWORD, wintypes.BYTE, wintypes.DWORD)
    hwnd = widget.winfo_id()
    ex_style, layered, alpha = -20, 0x80000, 2
    style = get_style(hwnd, ex_style)
    if not style & layered:
        set_style(hwnd, ex_style, style | layered)
    if set_alpha(hwnd, 0, opacity, alpha):
        return True
    # Fall back to normal input and painting if layering is unavailable.
    set_style(hwnd, ex_style, style & ~layered)
    return False


def repaint(widget, *, invalidate=True):
    """Repaint invalidated child windows after Tk has finished mapping or moving them."""
    if sys.platform != "win32" or not widget.winfo_ismapped():
        return
    import ctypes
    from ctypes import wintypes
    redraw = ctypes.windll.user32.RedrawWindow
    redraw.argtypes = (wintypes.HWND, ctypes.c_void_p, wintypes.HRGN, wintypes.UINT)
    # INVALIDATE | NOERASE | ALLCHILDREN | UPDATENOW. Do not erase the
    # background separately while child controls still contain the old page.
    flags = 0x0080 | 0x0100
    if invalidate:
        flags |= 0x0001 | 0x0020
    redraw(widget.winfo_id(), None, None, flags)


def rgb(color):
    return bytes.fromhex(color.removeprefix("#"))

def png_image(root, width, height, scanlines, *, alpha: bool = True):
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))

    color_type = 6 if alpha else 2
    data = (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, color_type, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(scanlines)) + chunk(b"IEND", b""))
    return tk.PhotoImage(master=root, data=b64encode(data), format="png")


def rounded_surface(root, radius: int, fill: str, outline: str, stroke: int, outer: str | None = None) -> tk.PhotoImage:
    """Draw a scalable button surface; pre-blend against outer for opaque RGB blitting when known."""
    def distance(position):
        return max(radius - position - 0.5, position + 0.5 - radius - 3, 0)

    size = radius * 2 + 3
    inside, edge = rgb(fill), rgb(outline)
    backdrop = rgb(outer) if outer is not None else None
    scanlines = bytearray()
    for y in range(size):
        scanlines.append(0)
        for x in range(size):
            gap = radius - (distance(x) ** 2 + distance(y) ** 2) ** 0.5
            alpha_f = max(0.0, min(1.0, gap + 0.5))
            fg = edge if gap < stroke else inside
            if backdrop is not None:
                inv = 1.0 - alpha_f
                scanlines.extend((
                    round(fg[0] * alpha_f + backdrop[0] * inv),
                    round(fg[1] * alpha_f + backdrop[1] * inv),
                    round(fg[2] * alpha_f + backdrop[2] * inv),
                ))
            else:
                scanlines.extend(fg)
                scanlines.append(round(255 * alpha_f))
    return png_image(root, size, size, scanlines, alpha=backdrop is None)


_GLYPHS = {
    "history": (((3, 5), (3, 10), (8, 10)),
                ((3, 10), (5, 6), (8, 4), (12, 3), (16, 4), (19, 6.5), (21, 10), (21, 14),
                 (19, 17.5), (16, 20), (12, 21), (8, 20), (5, 17.5), (3.5, 15)),
                ((12, 7), (12, 12), (15.5, 14.5))),
    "memory": (((2, 7), (12, 2), (22, 7), (12, 12), (2, 7)),
               ((2, 12), (12, 17), (22, 12)), ((2, 17), (12, 22), (22, 17))),
    "vault": (((3, 7), (3, 18), (21, 18), (21, 8), (12, 8), (10, 6), (3, 6), (3, 7)),),
    "notes": (((5, 3), (15, 3), (19, 7), (19, 21), (5, 21), (5, 3)),
              ((14, 3), (14, 8), (19, 8)), ((8, 12), (15, 12)), ((8, 16), (14, 16))),
    "garden": (((12, 20), (12, 9)),
               ((12, 13), (7, 13), (5, 9), (8, 7), (12, 10)),
               ((12, 11), (17, 11), (19, 7), (16, 5), (12, 8)),
               ((8, 20), (16, 20))),
    "link": (((10, 13), (5, 18), (3, 18), (2, 15), (7, 10), (9, 10)),
             ((14, 11), (19, 6), (21, 6), (22, 9), (17, 14), (15, 14)), ((8, 16), (16, 8))),
    "chevron": (((7, 10), (12, 15), (17, 10)),),
    "expand": (((4, 9), (4, 4), (9, 4)), ((15, 4), (20, 4), (20, 9)),
               ((20, 15), (20, 20), (15, 20)), ((9, 20), (4, 20), (4, 15))),
}


def glyph(root, name, size, color, *, background: str | None = None):
    """Rasterize a small shared set of control symbols at the current DPI."""
    paths = _GLYPHS[name]
    segments = [(sx, sy, dx - sx, dy - sy) for path in paths for (sx, sy), (dx, dy) in zip(path, path[1:])]
    zoom = size / 24
    fg = rgb(color)
    backdrop = rgb(background) if background is not None else None
    scanlines = bytearray()
    for y in range(size):
        scanlines.append(0)
        for x in range(size):
            px, py = (x + .5) / zoom, (y + .5) / zoom
            distance = 24
            for sx, sy, dx, dy in segments:
                portion = max(0, min(1, ((px - sx) * dx + (py - sy) * dy) / (dx * dx + dy * dy)))
                distance = min(distance, hypot(px - sx - portion * dx, py - sy - portion * dy))
            alpha_f = max(0.0, min(1.0, (.9 - distance) * zoom + .5))
            if backdrop is not None:
                inv = 1.0 - alpha_f
                scanlines.extend((
                    round(fg[0] * alpha_f + backdrop[0] * inv),
                    round(fg[1] * alpha_f + backdrop[1] * inv),
                    round(fg[2] * alpha_f + backdrop[2] * inv),
                ))
            else:
                scanlines.extend(fg)
                scanlines.append(round(255 * alpha_f))
    return png_image(root, size, size, scanlines, alpha=backdrop is None)


def round_panel(frame, radius, outer):
    """Soften the visible exterior while leaving the interior native and focusable."""
    fill = frame.cget("background")
    image = rounded_surface(frame, radius, fill, fill, 0, outer=outer)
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
    images = [rounded_surface(root, radius, color, border, stroke, outer=outer) for color, border, stroke in
              ((fill, fill, 0), (fill, focus, 2), (disabled, disabled, 0))]
    arrow = glyph(root, "chevron", radius * 2, ink)
    arrow_disabled = glyph(root, "chevron", radius * 2, "#999999")
    field, chevron = f"{name}.field", f"{name}.downarrow"
    style.element_create(field, "image", images[0], ("disabled", images[2]), ("focus", images[1]),
                         border=radius, padding=(0, 0, max(4, radius // 2), 0), sticky="nsew")
    arrow_pad = max(4, padding[0] // 2)
    style.element_create(chevron, "image", arrow, ("disabled", arrow_disabled),
                         padding=(arrow_pad, padding[1], arrow_pad, padding[1]))
    style.layout(f"{name}.TCombobox", [(field, {"sticky": "nsew", "children": [
        (chevron, {"side": "right", "sticky": ""}),
        ("Combobox.padding", {"expand": True, "sticky": "nsew", "children": [
            ("Combobox.textarea", {"sticky": "nsew"})]})]})])
    style.configure(f"{name}.TCombobox", font=font, padding=padding, foreground=ink,
                    background=outer, fieldbackground=fill, insertcolor=ink)
    # Override clam's built-in {readonly focus -> white} and {!focus -> white} text maps.
    style.map(
        f"{name}.TCombobox",
        foreground=[("disabled", "#999999"), ("readonly", "focus", ink), ("readonly", ink), ("focus", ink)],
        fieldbackground=[("disabled", disabled), ("readonly", "focus", fill), ("readonly", fill), ("focus", fill)],
        selectbackground=[("readonly", "focus", fill), ("readonly", fill), ("!focus", fill)],
        selectforeground=[("readonly", "focus", ink), ("readonly", ink), ("!focus", ink)],
    )
    return [*images, arrow, arrow_disabled]


def button_style(style, root, name, radius, padding, face, foreground, surfaces, text_states=(), *, outer: str | None = None):
    """Use one opaque image element behind a normal focusable ttk button label."""
    pictures = [rounded_surface(root, radius, fill, outline, stroke, outer=outer) for _, fill, outline, stroke in surfaces]
    variants = [(state, picture) for (state, *_), picture in zip(surfaces[1:], pictures[1:])]
    element = f"{name}.surface"
    style.element_create(element, "image", pictures[0], *variants, border=radius, padding=0, sticky="nsew")
    name += ".TButton"
    style.layout(name, [(element, {"sticky": "nsew", "children": [
        ("Button.padding", {"sticky": "nsew", "children": [("Button.label", {"sticky": "nsew"})]})]})])
    style.configure(name, font=face, padding=padding, width=0, foreground=foreground, background=outer or surfaces[0][1])
    style.map(name, foreground=list(text_states))
    return pictures
