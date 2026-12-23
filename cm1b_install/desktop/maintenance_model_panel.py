"""Archive model preferences for the selected vault."""
from dataclasses import replace
import tkinter as tk
from tkinter import messagebox, ttk

from payload.scripts.osb_platform import hermes_home
from ..maintenance_model import ArchiveModel, model_settings, native_inference_catalog, save_model_settings
from ..maintenance_providers import (AGY_VARIANT, API_PROVIDERS, EFFORTS, GO_BASE, PROVIDERS,
                                     ModelOption, model_catalog)
from .window import MUTED


class MaintenanceModelPanel:
    def __init__(self, frame, app, wrap_label):
        self.app = app
        self.vault = self.active = None
        self.reload = self.catalog_pending = False
        self.examples = {}
        self.models: tuple[ModelOption, ...] = ()
        self.labels: dict[str, str] = {}
        self.native_providers: tuple[str, ...] = ()
        self.status = tk.StringVar()
        self.model = tk.StringVar()
        self.provider = tk.StringVar()
        self.effort = tk.StringVar()
        self.base_url = tk.StringVar()
        self.key_env = tk.StringVar()
        self.hermes_profile = tk.StringVar()
        px = app.px
        for column, weight in enumerate((2, 4, 1)):
            frame.columnconfigure(column, weight=weight)
        app.label(frame, "Maintenance model", size=19, display=True).grid(row=0, column=0, columnspan=2, sticky="w")
        self.refresh_button = app.caption(ttk.Button(frame, command=self.refresh, style="Quiet.TButton"),
                                          "Refresh model list")
        self.refresh_button.grid(row=0, column=2, sticky="e")
        intro = app.label(frame, "The selected provider receives the approved archive context during scheduled maintenance.",
                          size=10, color=MUTED)
        intro.grid(row=1, column=0, columnspan=3, sticky="ew", pady=(px(5), px(5)))
        wrap_label(intro)
        status = app.label(frame, variable=self.status, size=10, bold=True)
        status.grid(row=2, column=0, columnspan=3, sticky="ew", pady=(0, px(8)))
        wrap_label(status)
        choices = []
        for column, label, var in ((0, "Provider", self.provider), (1, "Model ID", self.model),
                                   (2, "Reasoning effort", self.effort)):
            app.label(frame, label, size=9, bold=True).grid(row=3, column=column, sticky="w", padx=(0, px(5)))
            picker = ttk.Combobox(frame, textvariable=var, width=1, style="Vault.TCombobox")
            picker.grid(row=4, column=column, sticky="ew", padx=(0, px(5)), pady=(px(3), px(5)))
            choices.append(picker)
        self.provider_picker, self.model_picker, self.effort_picker = choices
        self.provider_picker.bind("<<ComboboxSelected>>", self.provider_changed)
        self.provider_picker.bind("<Return>", self.provider_changed)
        self.model_picker.bind("<<ComboboxSelected>>", lambda _: self.set_efforts())
        self.model_picker.bind("<FocusOut>", lambda _: self.set_efforts())
        self.effort_picker.bind("<<ComboboxSelected>>", self.effort_changed)

        api = self.api_fields = ttk.Frame(frame)
        api.columnconfigure(0, weight=3)
        api.columnconfigure(1, weight=2)
        self.api_url_label = app.label(api, "API base URL", size=9, bold=True)
        self.api_url_label.grid(row=0, column=0, sticky="w")
        self.api_url = ttk.Entry(api, textvariable=self.base_url, style="Backup.TEntry")
        self.api_url.grid(row=1, column=0, sticky="ew", padx=(0, px(6)), pady=(px(3), 0))
        app.label(api, "API key environment variable", size=9, bold=True).grid(row=0, column=1, sticky="w")
        self.api_key = ttk.Entry(api, textvariable=self.key_env, style="Backup.TEntry")
        self.api_key.grid(row=1, column=1, sticky="ew", pady=(px(3), 0))
        api.grid(row=5, column=0, columnspan=3, sticky="ew", pady=(px(4), px(7)))
        prof = self.profile_fields = ttk.Frame(frame)
        prof.columnconfigure(0, weight=1)
        app.label(prof, "Hermes profile", size=9, bold=True).grid(row=0, column=0, sticky="w")
        self.hermes_profile_picker = ttk.Combobox(prof, textvariable=self.hermes_profile, width=1, style="Vault.TCombobox")
        self.hermes_profile_picker.grid(row=1, column=0, sticky="ew", pady=(px(3), 0))
        prof.grid(row=6, column=0, columnspan=3, sticky="ew", pady=(0, px(7)))
        self.fields = [*choices, self.api_url, self.api_key, self.hermes_profile_picker]
        self.save_button = app.caption(ttk.Button(frame, command=self.save, style="Update.TButton"),
                                       "Save maintenance model")
        self.save_button.grid(row=7, column=0, columnspan=3, sticky="w", pady=(px(3), 0))
        self.render()

    def profile(self):
        for client, _ in self.app.rows.values():
            if client.kind == "hermes":
                return client.config.parent
        return hermes_home()

    def _is_multi_provider(self, active=None) -> bool:
        target = self.active if active is None else active
        return bool(target and target.backend in ("guarded", "cm1b"))

    def provider_key(self):
        displayed = self.provider.get().strip()
        if self._is_multi_provider():
            return next((key for key, label in PROVIDERS.items() if self.app.t(label) == displayed), displayed)
        return displayed

    def model_id(self):
        text = self.model.get().strip()
        return self.labels.get(text, text)

    def selected_effort(self):
        value = self.effort.get().strip()
        return "" if value == self.app.t("Provider default") else value

    def selected_hermes_profile(self):
        value = self.hermes_profile.get().strip()
        if not value or value == self.app.t("Default profile"):
            return "default"
        if value == self.app.t("All Hermes profiles"):
            return "all"
        return value

    def _hermes_profile_label(self, key: str) -> str:
        if key == "default":
            return self.app.t("Default profile")
        if key == "all":
            return self.app.t("All Hermes profiles")
        return key

    def api_values(self):
        provider = self.provider_key()
        return (self.base_url.get().strip() if provider == "chat-api" else "",
                self.key_env.get().strip() if provider in ("go-api", "chat-api") else "")

    def sync(self, vault):
        if vault != self.vault:
            self.vault, self.active = vault, None
            self.models = ()
            self.labels = {}
            self.model_picker.configure(values=())
            self.native_providers = ()
            for var in (self.model, self.provider, self.effort, self.base_url, self.key_env, self.hermes_profile):
                var.set("")
            self.reload = vault is not None
            self.catalog_pending = False
        if not self.app.busy:
            if self.reload:
                self.reload = False
                self.read()
            elif self.catalog_pending:
                self.catalog_pending = False
                self.load_catalog()
        self.render()

    def refresh(self):
        if self.active is None or self.active.backend in ("none", "unsupported"):
            self.reload = self.vault is not None
        else:
            if self._is_multi_provider():
                self.refresh_providers()
            self.catalog_pending = True
        self.sync(self.vault)

    def refresh_providers(self):
        from ..maintenance_providers import discovered_providers

        if self.active.backend == "cm1b" or "chat-api" in self.active.providers:
            providers = (*self.active.providers, *discovered_providers())
            self.active = replace(self.active, providers=tuple(dict.fromkeys(providers)))

    def read(self):
        vault, profile = self.vault, self.profile()

        def work():
            if self.app.desktop.sandbox is not None:
                return self.examples.get(vault, ArchiveModel("example", "", "", "high"))
            return model_settings(vault, profile)

        def show(result):
            if vault == self.vault:
                self.set_active(result)
                if result.backend in ("hermes", "guarded", "cm1b"):
                    self.catalog_pending = result.provider not in ("chat-api", "go-api", "ollama")

        self.app.run(work, show, "Reading the archive model…", "Could not read the archive model settings.")

    def set_active(self, active):
        self.active = active
        self.model.set(active.model)
        self.provider.set(self.app.t(PROVIDERS.get(active.provider, active.provider)))
        self.effort.set(active.effort)
        self.base_url.set(active.base_url or (GO_BASE if active.provider == "go-api" else ""))
        self.key_env.set(active.key_env)
        self.hermes_profile.set(self._hermes_profile_label(active.hermes_profile or "default"))
        self.render()

    def provider_changed(self, _event=None):
        if self.app.busy or self.active is None:
            return
        provider = self.provider_key()
        self.labels, self.models = {}, ()
        self.model_picker.configure(values=())
        self.model.set("")
        self.effort.set("")
        if provider == self.active.provider:
            self.model.set(self.active.model)
            self.effort.set(self.active.effort)
        self.base_url.set(GO_BASE if provider == "go-api" else self.active.base_url if provider == "chat-api" else "")
        self.key_env.set(self.active.key_env if provider == self.active.provider else "")
        self.set_efforts()
        self.catalog_pending = provider != "chat-api" or bool(self.base_url.get())
        self.sync(self.vault)

    def load_catalog(self):
        if self.active is None or self.active.backend not in ("guarded", "cm1b", "hermes"):
            return
        provider, vault = self.provider_key(), self.vault
        backend, profile = self.active.backend, self.profile()
        base_url, key_env = self.api_values()
        if provider == "chat-api" and not base_url:
            self.app.notice_text("Enter the API base URL, then refresh the model list.")
            return

        def work():
            if backend == "hermes":
                return native_inference_catalog(profile, provider)
            return (), model_catalog(provider, base_url=base_url, key_env=key_env)

        def show(result):
            if vault != self.vault or provider != self.provider_key() or self.api_values() != (base_url, key_env):
                return
            current = self.model_id()
            self.native_providers, self.models = result
            self.labels = {f"{option.name} · {option.id}" if option.name != option.id else option.id: option.id
                           for option in self.models}
            self.model_picker.configure(values=tuple(self.labels))
            if current:
                self.pick_model(current)
            elif self.models and backend != "hermes":
                self.pick_model(self.models[0].id)
            self.set_efforts()
            self.app.notice_text(self.app.t("{count} models available", count=len(self.models))
                                 if self.models else "No models listed. Check the selected provider.")

        self.app.run(work, show, "Refreshing available models…", "Could not refresh the model list.")

    def pick_model(self, ident):
        self.model.set(next((label for label, value in self.labels.items() if value == ident), ident))

    def set_efforts(self):
        if not self.active:
            return
        provider, ident = self.provider_key(), self.model_id()
        option = next((option for option in self.models if option.id == ident), None)
        levels = option.efforts if option else EFFORTS
        if provider == "agy":
            match = AGY_VARIANT.fullmatch(ident)
            if match:
                known = {item.id for item in self.models} | set(self.active.options) | {ident}
                levels = tuple(e for e in ("low", "medium", "high", "xhigh") if f"{match[1]}-{e}" in known)
                self.effort.set(match[2])
        if provider == "ollama" and not option:
            levels = ("",)
        default = self.app.t("Provider default")
        self.effort_picker.configure(values=tuple(level or default for level in levels))
        effort = self.selected_effort()
        self.effort.set((effort if effort in levels else levels[0]) or default)

    def effort_changed(self, _event=None):
        if self.provider_key() == "agy":
            match = AGY_VARIANT.fullmatch(self.model_id())
            if match:
                self.pick_model(f"{match[1]}-{self.effort.get()}")

    def render(self):
        backend = self.active.backend if self.active else ""
        provider = self.provider_key()
        t = self.app.t
        if backend in ("hermes", "guarded", "cm1b", "example"):
            status = t("Current model · {model}", model=self.active.model or (
                t("Not configured") if backend == "cm1b" else t("Hermes default")))
            if backend in ("guarded", "cm1b"):
                status += " · " + t(PROVIDERS.get(self.active.provider, self.active.provider))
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
        editable = backend in ("hermes", "guarded", "cm1b", "example") and not self.app.busy
        self.refresh_button.configure(state="normal" if self.vault and not self.app.busy else "disabled")
        self.save_button.configure(state="normal" if editable else "disabled")
        choices = (tuple(t(PROVIDERS[key]) for key in self.active.providers) if backend in ("guarded", "cm1b") else
                   tuple(dict.fromkeys(("", *self.native_providers, self.active.provider))) if editable else ())
        self.provider_picker.configure(state=("readonly" if backend in ("guarded", "cm1b") else "normal") if editable else "disabled",
                                       values=choices)
        self.model_picker.configure(state="normal" if editable else "disabled")
        self.effort_picker.configure(state="readonly" if editable else "disabled")
        if backend in ("guarded", "cm1b") and provider in ("go-api", "chat-api"):
            self.api_fields.grid()
        else:
            self.api_fields.grid_remove()
        if backend == "cm1b":
            prof_choices = tuple(self._hermes_profile_label(p) for p in self.active.hermes_profiles)
            self.hermes_profile_picker.configure(state="readonly" if editable else "disabled", values=prof_choices)
            self.profile_fields.grid()
        else:
            self.profile_fields.grid_remove()
        self.api_url.configure(state="normal" if editable and provider == "chat-api" else "readonly")
        self.api_key.configure(state="normal" if editable else "disabled")
        if editable and not self.effort_picker.cget("values"):
            self.set_efforts()

    def save(self):
        if self.app.busy or self.active is None or self.vault != self.app.vault:
            return
        prior, vault, profile = self.active, self.vault, self.profile()
        model, provider, effort = self.model_id(), self.provider_key(), self.selected_effort()
        base_url, key_env = self.api_values()
        hermes_profile = self.selected_hermes_profile()
        if prior.backend in ("guarded", "cm1b") and (provider != prior.provider or base_url != prior.base_url):
            if not messagebox.askyesno(self.app.t("Change maintenance provider"), self.app.t(
                    "Allow scheduled archive maintenance to send its checked context to {provider}?",
                    provider=base_url or PROVIDERS.get(provider, provider)), parent=self.app.root):
                return

        def work():
            if prior.backend == "example":
                value = replace(prior, model=model, provider=provider, effort=effort)
                self.examples[vault] = value
                return value
            if prior.backend == "cm1b":
                return save_model_settings(vault, profile, prior, model, provider, effort,
                                           base_url=base_url, key_env=key_env, hermes_profile=hermes_profile)
            return save_model_settings(vault, profile, prior, model, provider, effort,
                                       base_url=base_url, key_env=key_env)

        def show(result):
            if self.vault == vault:
                self.set_active(result)
                self.app.notice_text("Maintenance model saved. The next archive run uses this setting.")

        self.app.run(work, show, "Saving the archive model…", "Could not save the archive model settings.")
