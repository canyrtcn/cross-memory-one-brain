"""Archive model preferences for the selected vault."""
from dataclasses import replace
import tkinter as tk
from tkinter import ttk

from payload.scripts.osb_platform import hermes_home
from ..maintenance_model import ArchiveModel, model_settings, save_model_settings
from ..setup_cli import REASONING_EFFORTS
from .window import MUTED


class MaintenanceModelPanel:
    def __init__(self, frame, app):
        self.app = app
        self.vault = None
        self.active = None
        self.reload = False
        self.examples = {}
        self.status = tk.StringVar()
        self.model = tk.StringVar()
        self.provider = tk.StringVar()
        self.effort = tk.StringVar()
        px = app.px
        frame.columnconfigure(0, weight=3)
        frame.columnconfigure(1, weight=2)
        frame.columnconfigure(2, weight=1)
        app.label(frame, "Maintenance model", size=19, display=True).grid(row=0, column=0, columnspan=2, sticky="w")
        self.refresh_button = app.caption(ttk.Button(frame, command=self.refresh, style="Quiet.TButton"), "Refresh")
        self.refresh_button.grid(row=0, column=2, sticky="e")
        intro = app.label(frame, "Choose the model used to extract and save durable information during scheduled archive maintenance.",
                          size=10, color=MUTED)
        intro.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(px(5), px(5)))
        intro.bind("<Configure>", lambda event: app.wrap(intro, event.width))
        status = app.label(frame, variable=self.status, size=10, bold=True)
        status.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(0, px(8)))
        status.bind("<Configure>", lambda event: app.wrap(status, event.width))
        self.fields = []
        for column, label, var in ((0, "Model ID", self.model), (1, "Provider", self.provider), (2, "Reasoning effort", self.effort)):
            app.label(frame, label, size=9, bold=True).grid(row=3, column=column, sticky="w", padx=(0, px(5)))
            picker = ttk.Combobox(frame, textvariable=var, width=1, style="Vault.TCombobox")
            picker.grid(row=4, column=column, sticky="ew", padx=(0, px(5)), pady=(px(3), px(5)))
            self.fields.append(picker)
        self.fields[0].bind("<<ComboboxSelected>>", self.model_changed)
        self.fields[0].bind("<FocusOut>", self.model_changed)
        self.save_button = app.caption(ttk.Button(frame, command=self.save, style="Update.TButton"), "Save maintenance model")
        self.save_button.grid(row=5, column=0, columnspan=3, sticky="w", pady=(px(3), 0))
        self.render()

    def profile(self):
        # Reuse the profile located by Integrations, including custom homes.
        for client, _ in self.app.rows.values():
            if client.kind == "hermes":
                return client.config.parent
        return hermes_home()

    def sync(self, vault):
        if vault != self.vault:
            self.vault, self.active = vault, None
            self.model.set("")
            self.provider.set("")
            self.effort.set("")
            self.reload = vault is not None
        if self.reload and not self.app.busy:
            self.reload = False
            self.read()
        self.render()

    def refresh(self):
        self.reload = self.vault is not None
        self.sync(self.vault)

    def read(self):
        vault, profile = self.vault, self.profile()

        def work():
            if self.app.desktop.sandbox is not None:
                return self.examples.get(vault, ArchiveModel("example", "", "", "high"))
            return model_settings(vault, profile)

        def show(result):
            if vault == self.vault:
                self.set_active(result)

        self.app.run(work, show, "Reading the archive model…", "Could not read the archive model settings.")

    def set_active(self, active):
        self.active = active
        self.model.set(active.model)
        self.provider.set(active.provider)
        self.effort.set(active.effort)
        self.render()

    def model_changed(self, _event=None):
        if self.active and self.active.backend == "guarded":
            self.effort.set("xhigh" if self.model.get().endswith("-xhigh") else "high")

    def render(self):
        backend = self.active.backend if self.active else ""
        t = self.app.t
        if backend in ("hermes", "guarded", "example"):
            status = t("Current model · {model}", model=self.active.model or t("Hermes default"))
            if backend == "guarded":
                status += " · " + t("Antigravity archive")
            elif backend == "example":
                status += " · " + t("Sandbox preview")
            else:
                status += " · " + t("Blank fields inherit Hermes settings.")
        elif backend == "unsupported":
            status = t("This guarded archive needs a compatible model settings provider.")
        elif backend == "none":
            status = t("No scheduled conversation archive is configured for this vault.")
        elif self.vault is None:
            status = t("Choose a vault to see its maintenance model.")
        else:
            status = t("Reading the archive model…" if self.app.busy else "Refresh to read the archive model settings.")
        self.status.set(status)
        editable = backend in ("hermes", "guarded", "example") and not self.app.busy
        self.refresh_button.configure(state="normal" if self.vault and not self.app.busy else "disabled")
        self.save_button.configure(state="normal" if editable else "disabled")
        self.fields[0].configure(state="normal" if editable else "disabled", values=self.active.options if self.active else ())
        self.fields[1].configure(state="normal" if editable and backend != "guarded" else "disabled")
        self.fields[2].configure(state="readonly" if editable and backend != "guarded" else "disabled",
                                 values=("", *REASONING_EFFORTS))

    def save(self):
        if self.app.busy or self.active is None or self.vault != self.app.vault:
            return
        prior, vault, profile = self.active, self.vault, self.profile()
        model, provider, effort = (var.get().strip() for var in (self.model, self.provider, self.effort))
        if prior.backend == "guarded":
            self.model_changed()
            effort = self.effort.get()
        if not model and prior.backend == "guarded":
            return self.app.notice_text("Choose an Antigravity High or XHigh model for this archive.", error=True)

        def work():
            if prior.backend == "example":
                value = replace(prior, model=model, provider=provider, effort=effort)
                self.examples[vault] = value
                return value
            return save_model_settings(vault, profile, prior, model, provider, effort)

        def show(result):
            if self.vault == vault:
                self.set_active(result)
                self.app.notice_text("Maintenance model saved. The next archive run uses this setting.")

        self.app.run(work, show, "Saving the archive model…", "Could not save the archive model settings.")
