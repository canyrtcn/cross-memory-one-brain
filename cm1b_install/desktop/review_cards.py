"""Place-scrolled draft and destination lists for Pending Notes."""
from __future__ import annotations

from bisect import bisect_right
from pathlib import PurePosixPath
import tkinter as tk
from tkinter import font, ttk

from .window import (ASH, BRIGHT, CARD, CLAY, CLAY_DEEP, COPPER, DARK_LINE, DARK_WELL,
                     GRAPHITE, INK, MUTED, RULE, SELECTED)


BADGES = {
    "Pending": ("#8C3B22", "#FBECE6"),
    "Approved": ("#8F560F", "#FDF1DC"),
    "Saved": ("#226843", "#E6F4EC"),
    "Rejected": ("#526073", "#E6EBF0"),
    "Unverified": ("#665F59", "#EBE7E3"),
}


def draft_status(row):
    return row.status.title() if row.verified or row.status == "saved" else "Unverified"


def wrapped_title(text, face, width, lines=3):
    """Fit whole words where possible, including paths with no spaces."""
    result = []
    while len(result) < lines and face.measure(text) > width:
        last = len(result) == lines - 1
        suffix = "…" if last else ""
        lo, hi = 1, len(text)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if face.measure(text[:mid] + suffix) <= width:
                lo = mid
            else:
                hi = mid - 1
        if last:
            return "\n".join([*result, text[:lo].rstrip() + suffix])
        split = text.rfind(" ", 1, lo + 1)
        cut = split if split > 0 else lo
        result.append(text[:cut])
        text = text[cut:].lstrip()
    return "\n".join([*result, text])


class CardList(tk.Frame):
    """Clip a moving frame and only mount cards near the visible range.

    Neither large vaults nor long queues need a native window for every row.
    Keeping the placed frame short also avoids the Win32 child height limit.
    """

    def __init__(self, parent, app, *, select=None, choose=None):
        self.dark = choose is not None
        self.base = GRAPHITE if self.dark else CARD
        super().__init__(parent, background=self.base, takefocus=True)
        self.app, self.on_select, self.choose = app, select, choose
        self.inner = tk.Frame(self, background=self.base)
        self.inner.place(x=0, y=0, relwidth=1)
        self.scroll = ttk.Scrollbar(parent, command=self.yview, orient="vertical",
                                    style=("Ink" if self.dark else "Apps") + ".Vertical.TScrollbar")
        self.title_font = font.Font(root=self, family=app.family, size=app.font_size(10), weight="bold")
        self.small = font.Font(root=self, family=app.family, size=app.font_size(8), weight="bold")
        self.keys = ()
        self.selected = self.hovered = None
        self.cards = {}
        self.offsets = [0]
        self.titles = {}
        self.offset = self.width = 0
        self.target = self.timer = None
        self.wheel = 0.0
        self.aqua = self.tk.call("tk", "windowingsystem") == "aqua"
        self.bind("<Configure>", self._resize)
        self.bind("<Destroy>", self._stop)
        self.bind("<Control-Tab>", app.switch_view)
        self.bind("<Control-Shift-Tab>", app.switch_view)
        self.bind("<Up>", lambda _: self.step(-1))
        self.bind("<Down>", lambda _: self.step(1))
        self.bind("<Home>", lambda _: self.step(-self.size()))
        self.bind("<End>", lambda _: self.step(self.size()))
        if choose:
            self.bind("<Return>", choose)
        self._bind_pointer(self)
        self.empty = tk.Frame(self, background=self.base)
        self.empty_title = tk.Label(self.empty, bg=self.base, fg=BRIGHT if self.dark else INK,
                                    font=app.face(11, bold=True))
        self.empty_title.pack()
        self.empty_text = tk.Label(self.empty, bg=self.base, fg=ASH if self.dark else MUTED,
                                   font=app.path_font, justify="center")
        self.empty_text.pack()

    def size(self):
        return len(self.keys)

    def get_children(self):
        return self.keys

    def selection(self):
        return (self.selected,) if self.selected else ()

    def set_items(self, items, selected=None, suggestions=()):
        self.items = items
        self.keys = tuple(items)
        self.suggestions = set(suggestions)
        self.selected = selected if selected in items else next(iter(items), None)
        if self.keys:
            self.empty.place_forget()
        else:
            self.empty_title.configure(text=self.app.t("No matching notes" if self.dark else "All clear"))
            self.empty_text.configure(text="" if self.dark else self.app.t("No drafts awaiting review in this vault."))
            self.empty.place(relx=.5, rely=.5, anchor="center", relwidth=.95)
        self._measure()
        self._move(0 if self.dark else self.offset)
        if self.selected and (self.dark or selected is None):
            self.see(self.selected)

    def _measure(self):
        px = self.app.px
        self.width = self.winfo_width()
        self.hovered = None
        for card in self.cards.values():
            card.destroy()
        self.cards.clear()
        self.titles.clear()
        # Include both label baselines and the separator at the current Tk DPI.
        line = self.title_font.metrics("linespace")
        detail = self.app.path_font.metrics("linespace")
        if self.dark:
            height = line + detail + px(23) + 1
            self.offsets = range(0, (self.size() + 1) * height, height)
            return
        self.offsets = [0]
        width = max(px(110), self.width - px(28))
        for key, row in self.items.items():
            title = wrapped_title(row.title, self.title_font, width)
            self.titles[key] = title
            height = self.small.metrics("linespace") + line * (1 + title.count("\n")) + px(26)
            if row.last_decision:
                height += self.small.metrics("linespace") + px(9)
            if row.verified and (row.path or row.excerpt or row.body):
                height += detail + px(3)
            self.offsets.append(self.offsets[-1] + height + 1)

    def _resize(self, event):
        self.empty_text.configure(wraplength=max(1, event.width - self.app.px(20)))
        if event.width != self.width and self.keys:
            self._measure()
        self._move(self.offset)

    def bbox(self, key, column=None):
        index = self.keys.index(key)
        top, bottom = self.offsets[index:index+2]
        return 0, top - self.offset, self.winfo_width(), bottom - top

    def identify_row(self, y):
        index = bisect_right(self.offsets, self.offset + y) - 1
        return self.keys[index] if 0 <= index < self.size() else None

    def see(self, key):
        _, top, _, height = self.bbox(key)
        visible = self.winfo_height()
        if top < 0 or height >= visible:
            self._move(self.offset + top)
        elif top + height > visible:
            self._move(self.offset + top + height - visible)

    def selection_set(self, key):
        if key not in self.keys:
            return
        old, self.selected = self.selected, key
        self.see(key)
        self._paint(old)
        self._paint(key)
        if old != key and self.on_select:
            self.on_select()

    def step(self, delta):
        if self.keys:
            index = self.keys.index(self.selected) + delta
            self.selection_set(self.keys[max(0, min(index, self.size() - 1))])
        return "break"

    def _move(self, y):
        self.target = None
        total, height = self.offsets[-1], self.winfo_height()
        self.offset = max(0, min(y, total - height))
        first = max(0, bisect_right(self.offsets, self.offset) - 2)
        last = min(self.size(), bisect_right(self.offsets, self.offset + height) + 1)
        for key in self.cards.keys() - set(self.keys[first:last]):
            self.cards.pop(key).destroy()
            if self.hovered == key:
                self.hovered = None
        start = self.offsets[first]
        for i in range(first, last):
            key = self.keys[i]
            if key not in self.cards:
                self.cards[key] = self._card(key)
                self._paint(key)
            top, bottom = self.offsets[i:i+2]
            self.cards[key].place(y=top - start, relwidth=1, height=bottom - top)
        self.inner.place_configure(y=start - self.offset, height=max(1, self.offsets[last] - start))
        self.app.show_scrollbar(self.scroll, str(self.offset / max(1, total)),
                                str(min(1, (self.offset + height) / max(1, total))))

    def _stop(self, _event):
        if self.timer is not None:
            self.after_cancel(self.timer)
            self.timer = None

    def _flush(self):
        self.timer = None
        if self.target is not None:
            self._move(self.target)
            self.timer = self.after(16, self._flush)

    def yview(self, action, count, unit=None):
        base = self.offset if self.target is None else self.target
        step = max(1, self.winfo_height() - self.app.px(30)) if unit == "pages" else self.app.px(22)
        self.target = round(float(count) * self.offsets[-1]) if action == "moveto" else base + int(count) * step
        if self.timer is None:
            self._flush()
        return "break"

    def _wheel(self, event):
        self.wheel -= event.delta / (1 if self.aqua else 40)
        steps = int(self.wheel)
        self.wheel -= steps
        if steps:
            self.yview("scroll", steps)
        return "break"

    def _click(self, event, *, activate=False):
        key = self.identify_row(event.y_root - self.winfo_rooty())
        if key:
            self.focus_set()
            self.selection_set(key)
            if activate:
                self.choose()
        return "break"

    def _bind_pointer(self, widget):
        widget.bind("<MouseWheel>", self._wheel)
        widget.bind("<Button-4>", lambda _: self.yview("scroll", -3))
        widget.bind("<Button-5>", lambda _: self.yview("scroll", 3))
        widget.bind("<Button-1>", self._click)
        if self.choose:
            widget.bind("<Double-Button-1>", lambda event: self._click(event, activate=True))
        for child in widget.winfo_children():
            self._bind_pointer(child)

    def _hover(self, key):
        previous, self.hovered = self.hovered, key
        self._paint(previous)
        self._paint(key)

    def _paint(self, key):
        card = self.cards.get(key)
        if card is None:
            return
        bg = accent = self.base
        if key == self.selected:
            bg, accent = ("#3C302E", COPPER) if self.dark else (SELECTED, CLAY)
        elif key == self.hovered:
            bg, accent = (DARK_WELL, ASH) if self.dark else ("#F6EDE2", "#D7B49B")
        card.accent.configure(bg=accent)
        for widget in (card, card.title, card.subtitle, card.origin):
            widget.configure(bg=bg)

    def _card(self, key):
        px, t = self.app.px, self.app.t
        card = tk.Frame(self.inner, cursor="hand2")
        card.columnconfigure(1, weight=1)
        card.accent = tk.Frame(card, width=px(3))
        card.accent.grid(row=0, column=0, rowspan=4, sticky="ns")
        card.pill = tk.Label(card, font=self.small, padx=px(7), pady=px(1), bd=0)
        card.origin = tk.Label(card, font=self.app.face(8), fg=MUTED, padx=0, pady=0, bd=0)
        card.title = tk.Label(card, font=self.title_font, anchor="w", justify="left", bd=0, padx=0, pady=0)
        card.subtitle = tk.Label(card, font=self.app.path_font, anchor="w", bd=0, padx=0, pady=0)
        pad = px(11)
        width = max(1, self.width - px(28))
        if self.dark:
            if key in self.suggestions:
                card.pill.configure(text=t("Suggested"), fg=COPPER, bg="#49352E")
                card.pill.grid(row=0, column=2, padx=(0, pad), pady=(px(9), 0))
                width -= card.pill.winfo_reqwidth() + pad
            name = wrapped_title(PurePosixPath(key).stem, self.title_font, width, lines=1)
            card.title.configure(text=name, fg=BRIGHT)
            card.title.grid(row=0, column=1, sticky="ew", padx=pad, pady=(px(9), 0))
            detail = key
        else:
            row = self.items[key]
            status = draft_status(row)
            fg, bg = BADGES[status]
            card.pill.configure(text=t(status), fg=fg, bg=bg)
            card.pill.grid(row=0, column=1, sticky="w", padx=pad, pady=(px(9), 0))
            card.origin.configure(text=t(row.origin))
            card.origin.grid(row=0, column=2, sticky="e", padx=(0, pad), pady=(px(9), 0))
            card.title.configure(text=self.titles[key], fg=INK)
            card.title.grid(row=1, column=1, columnspan=2, sticky="ew", padx=pad, pady=(px(5), 0))
            if row.last_decision:
                from ..ai_review import LABELS
                tr = self.app.language == "tr"
                caption = ("Son AI önerisi" if tr else "Last AI suggestion")
                if row.last_reason == "sensitive" and row.last_decision == "keep":
                    caption = "Gizlilik kontrolü" if tr else "Privacy check"
                meaning = LABELS.get(row.last_decision, LABELS["verify"])[tr]
                pill = tk.Label(card, text=caption + " · " + meaning, font=self.small, fg=CLAY_DEEP,
                                bg="#F8EADC", padx=px(7), pady=px(1), bd=0)
                pill.grid(row=3, column=1, columnspan=2, padx=pad, pady=(px(4), 0), sticky="w")
            detail = (row.path or row.excerpt or row.body[:180]) if row.verified else ""
        if detail:
            text = self.app.fit_path(" ".join(detail.split()), max(1, self.width - px(28)))
            card.subtitle.configure(text=text, fg=ASH if self.dark else MUTED)
            card.subtitle.grid(row=2, column=1, columnspan=2, sticky="ew", padx=pad, pady=(px(3), 0))
        tk.Frame(card, height=1, bg=DARK_LINE if self.dark else RULE).place(rely=1, relwidth=1, anchor="sw")
        card.rowconfigure(4, weight=1)
        card.bind("<Enter>", lambda _: self._hover(key))
        card.bind("<Leave>", lambda _: self._hover(None))
        self._bind_pointer(card)
        if not self.dark and self.items[key].last_decision:
            pill.bind("<Button-1>", lambda _: self.app.review.open_latest(key))
        return card
