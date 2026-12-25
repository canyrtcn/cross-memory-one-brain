"""Set up a local model for supplemental vault search."""
from __future__ import annotations

import http.client
from pathlib import Path
from threading import Event
import tkinter as tk
from tkinter import ttk

from payload.scripts.review_queue import ReviewError
from tools.build_supplemental_index import FORMATS, active_model, configure_model, disable_model, probe_model

from .appearance import set_visible, set_widget_state
from .window import INK, MUTED


class EmbeddingPanel:
    def __init__(self, frame, app, wrap_label):
        self.app = app
        self.vault: Path | None = None
        self.active: dict | None = None
        self.reload = False
        self.stop: Event | None = None
        self.endpoint = tk.StringVar(value="http://127.0.0.1:11434")
        self.model = tk.StringVar(value="embeddinggemma")
        self.format = tk.StringVar(value="embeddinggemma")
        self.status = tk.StringVar()
        px = app.px
        frame.columnconfigure(1, weight=1)
        app.label(frame, "Additional local embedding model", size=19, display=True).grid(
            row=0, column=0, columnspan=2, sticky="w")
        hint = app.label(frame,
                         "Use a model from Ollama or a compatible local server. Enabling it indexes eligible notes for this vault.",
                         size=10, color=MUTED)
        hint.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(px(5), px(8)))
        wrap_label(hint)
        self.fields = []
        for row, label, variable in ((2, "Local endpoint", self.endpoint), (3, "Model name", self.model),
                                     (4, "Input format", self.format)):
            app.label(frame, label, size=10, bold=True).grid(row=row, column=0, sticky="w", padx=(0, px(10)))
            if variable is self.format:
                control = ttk.Combobox(frame, textvariable=variable, values=FORMATS, state="readonly",
                                       style="Card.TCombobox")
            else:
                control = ttk.Entry(frame, textvariable=variable, style="Backup.TEntry")
            control.grid(row=row, column=1, sticky="ew", pady=px(3))
            self.fields.append(control)
        status = app.label(frame, variable=self.status, size=10, color=INK)
        status.grid(row=5, column=0, columnspan=2, sticky="ew", pady=(px(5), 0))
        wrap_label(status)
        for column, (caption, action, style) in enumerate((
            ("Test model", self.test, "CardQuiet.TButton"),
            ("Build index and enable", self.enable, "Update.TButton"),
            ("Turn off model", self.disable, "CardQuiet.TButton"),
            ("Cancel indexing", self.cancel, "CardQuiet.TButton"),
        )):
            button = app.caption(ttk.Button(frame, command=action, style=style), caption)
            setattr(self, ("test_button", "enable_button", "off_button", "stop_button")[column], button)
            button.grid(row=6 + column // 2, column=column % 2, sticky="w", padx=(0, px(6)), pady=(px(5), 0))
        self.stop_button.grid_remove()

    def reset_for_vault(self, vault):
        self.vault, self.active = vault, None
        self.endpoint.set("http://127.0.0.1:11434")
        self.model.set("embeddinggemma")
        self.format.set("embeddinggemma")
        self.reload = False

    def apply_snapshot(self, vault, value):
        if vault != self.vault:
            return
        self.active = value
        if value:
            self.endpoint.set(value["endpoint"])
            self.model.set(value["model"])
            self.format.set(value["format"])
        self.render()

    def sync(self, vault):
        if self.vault != vault:
            self.reset_for_vault(vault)
            self.reload = vault is not None
        if self.reload and not self.app.busy:
            self.reload = False
            state = self.app.desktop.state_dir

            def read():
                try:
                    return active_model(vault, state)
                except (OSError, ReviewError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
                    return None

            def ready(value):
                self.apply_snapshot(vault, value)

            self.app.run(read, ready, "Reading the local embedding settings…",
                         "Could not read the local embedding settings.")
        self.render()

    def render(self):
        app = self.app
        stop = self.stop
        enabled = self.vault is not None and not app.busy
        for field in self.fields:
            target = ("readonly" if isinstance(field, ttk.Combobox) else "normal") if enabled else "disabled"
            set_widget_state(field, target)
        for button in (self.test_button, self.enable_button):
            set_widget_state(button, "normal" if enabled else "disabled")
        set_widget_state(self.off_button, "normal" if enabled and self.active else "disabled")
        set_visible(self.stop_button, stop is not None)
        if stop is not None:
            set_widget_state(self.stop_button, "disabled" if stop.is_set() else "normal")
        if self.vault is None:
            self.status.set(app.t("Select a vault to set up a model."))
        elif self.active:
            self.status.set(app.t("Active model: {model} · {count} notes indexed",
                                  model=self.active["model"], count=self.active["indexed"]))
        else:
            self.status.set(app.t("Additional model is off."))

    def settings(self):
        return self.endpoint.get().strip(), self.model.get().strip(), self.format.get()

    def test(self):
        endpoint, model, style = self.settings()

        def check():
            try:
                return probe_model(endpoint, model, style)
            except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException) as error:
                raise ValueError("Check the local address and model name, then start the model server.") from error

        self.app.run(check, lambda size: self.app.notice_text(self.app.t("Model ready · {count} dimensions", count=size)),
                     "Testing with example text…", "Model test failed.")

    def enable(self):
        vault, state = self.vault, self.app.desktop.state_dir
        if vault is None or self.app.busy:
            return
        endpoint, model, style = self.settings()
        cancelled = self.stop = Event()

        def build():
            try:
                return configure_model(vault, state, endpoint, model, style, cancelled=cancelled.is_set)
            finally:
                self.stop = None

        def finish(result):
            if result is None:
                self.app.notice_text("Indexing cancelled.")
                return
            self.active = {"model": model, "endpoint": endpoint, "format": style, "indexed": result["indexed"]}
            self.app.notice_text("The local embedding model is enabled.")

        self.app.run(build, finish, "Building the local embedding index…", "Could not enable the local model.")

    def disable(self):
        vault, state = self.vault, self.app.desktop.state_dir
        if vault is None:
            return

        def ready(_):
            self.active = None
            self.app.notice_text("Additional model is off.")

        self.app.run(lambda: disable_model(vault, state), ready, "Turning off the model…",
                     "Could not turn off the local model.")

    def cancel(self):
        stop = self.stop
        if stop is None:
            return False
        stop.set()
        self.app.notice_text("Cancelling indexing…")
        self.render()
        return True
