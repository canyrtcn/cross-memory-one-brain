"""Set up a local or API embedding model for supplemental vault search."""
from __future__ import annotations

import http.client
from pathlib import Path
from threading import Event
import tkinter as tk
from tkinter import ttk

from payload.mcp import embedding_client as ec
from payload.scripts.review_queue import ReviewError
from tools.build_supplemental_index import (
    FORMATS,
    PROVIDER_ORDER,
    PROVIDERS,
    active_model,
    configure_model,
    disable_model,
    list_available_models,
    probe_model,
)

from .appearance import set_visible, set_widget_state
from .window import CARD, INK, MUTED


class EmbeddingPanel:
    def __init__(self, frame, app, wrap_label):
        self.app = app
        self.vault: Path | None = None
        self.active: dict | None = None
        self.reload = False
        self.stop: Event | None = None
        self.examples: dict[Path, dict] = {}
        self.provider = tk.StringVar(value=app.t(str(PROVIDERS["ollama"]["label"])))
        self.endpoint = tk.StringVar(value=str(PROVIDERS["ollama"]["default_endpoint"]))
        self.model = tk.StringVar(value=str(PROVIDERS["ollama"]["default_model"]))
        self.format = tk.StringVar(value="auto")
        self.api_key = tk.StringVar(value="")
        self.key_env = tk.StringVar(value="")
        self.status = tk.StringVar()
        px = app.px
        frame.columnconfigure(1, weight=1)
        app.label(frame, "Additional embedding model", size=19, display=True).grid(
            row=0, column=0, columnspan=2, sticky="w"
        )
        hint = app.label(
            frame,
            "Choose a local server (Ollama, LM Studio) or an API provider (Google AI Studio, OpenAI, "
            "OpenRouter, Voyage, Cohere, Mistral). Enabling it powers hybrid semantic search for this vault.",
            size=10, color=MUTED,
        )
        hint.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(px(5), px(8)))
        wrap_label(hint)

        app.label(frame, "Provider", size=10, bold=True).grid(row=2, column=0, sticky="w", padx=(0, px(10)))
        self.provider_picker = ttk.Combobox(
            frame, textvariable=self.provider, state="readonly", style="Card.TCombobox"
        )
        self.provider_picker.grid(row=2, column=1, sticky="ew", pady=px(3))
        self.provider_picker.bind("<<ComboboxSelected>>", self.provider_changed)

        app.label(frame, "Endpoint URL", size=10, bold=True).grid(row=3, column=0, sticky="w", padx=(0, px(10)))
        self.endpoint_entry = ttk.Entry(frame, textvariable=self.endpoint, style="Backup.TEntry")
        self.endpoint_entry.grid(row=3, column=1, sticky="ew", pady=px(3))

        self.api_row = tk.Frame(frame, background=CARD)
        self.api_row.columnconfigure(0, weight=3)
        self.api_row.columnconfigure(1, weight=2)
        app.label(self.api_row, "API key (stored privately)", size=9, bold=True).grid(
            row=0, column=0, sticky="w", padx=(0, px(6))
        )
        app.label(self.api_row, "or environment variable", size=9, bold=True).grid(row=0, column=1, sticky="w")
        self.api_key_entry = ttk.Entry(self.api_row, textvariable=self.api_key, show="•", style="Backup.TEntry")
        self.api_key_entry.grid(row=1, column=0, sticky="ew", padx=(0, px(6)), pady=(px(3), 0))
        self.key_env_entry = ttk.Entry(self.api_row, textvariable=self.key_env, style="Backup.TEntry")
        self.key_env_entry.grid(row=1, column=1, sticky="ew", pady=(px(3), 0))
        self.api_row.grid(row=4, column=0, columnspan=2, sticky="ew", pady=(px(3), px(4)))

        app.label(frame, "Model name", size=10, bold=True).grid(row=5, column=0, sticky="w", padx=(0, px(10)))
        model_box = tk.Frame(frame, background=CARD)
        model_box.grid(row=5, column=1, sticky="ew", pady=px(3))
        model_box.columnconfigure(0, weight=1)
        self.model_picker = ttk.Combobox(model_box, textvariable=self.model, style="Card.TCombobox")
        self.model_picker.grid(row=0, column=0, sticky="ew", padx=(0, px(6)))
        self.list_button = app.caption(
            ttk.Button(model_box, command=self.list_models, style="CardQuiet.TButton"),
            "List models",
        )
        self.list_button.grid(row=0, column=1, sticky="e")

        app.label(frame, "Input format", size=10, bold=True).grid(row=6, column=0, sticky="w", padx=(0, px(10)))
        self.format_picker = ttk.Combobox(
            frame, textvariable=self.format, values=FORMATS, state="readonly", style="Card.TCombobox"
        )
        self.format_picker.grid(row=6, column=1, sticky="ew", pady=px(3))

        status = app.label(frame, variable=self.status, size=10, color=INK)
        status.grid(row=7, column=0, columnspan=2, sticky="ew", pady=(px(6), 0))
        wrap_label(status)

        btns = tk.Frame(frame, background=CARD)
        btns.grid(row=8, column=0, columnspan=2, sticky="ew", pady=(px(6), 0))
        for idx, (caption, action, style) in enumerate((
            ("Test model", self.test, "CardQuiet.TButton"),
            ("Build index and enable", self.enable, "Update.TButton"),
            ("Turn off model", self.disable, "CardQuiet.TButton"),
            ("Cancel indexing", self.cancel, "CardQuiet.TButton"),
        )):
            button = app.caption(ttk.Button(btns, command=action, style=style), caption)
            setattr(self, ("test_button", "enable_button", "off_button", "stop_button")[idx], button)
            button.grid(row=0, column=idx, sticky="w", padx=(0, px(6)))
        self.stop_button.grid_remove()
        self.incremental_button = app.caption(
            ttk.Button(btns, command=lambda: self.enable(incremental=True), style="CardQuiet.TButton"),
            "Update changed notes only",
        )
        self.incremental_button.grid(row=1, column=0, columnspan=3, sticky="w", pady=(px(5), 0))
        self.incremental_button.grid_remove()
        self.disclosure = app.label(frame, "", color=MUTED, size=9)
        self.disclosure.grid(row=9, column=0, columnspan=2, sticky="ew", pady=(px(5), 0))
        wrap_label(self.disclosure)

        self.fields = [
            self.provider_picker,
            self.endpoint_entry,
            self.api_key_entry,
            self.key_env_entry,
            self.model_picker,
            self.list_button,
            self.format_picker,
        ]
        self._apply_provider_defaults("ollama", keep_model=True)

    def provider_key(self) -> str:
        displayed = self.provider.get().strip()
        for key in PROVIDER_ORDER:
            label = str(PROVIDERS[key]["label"])
            if displayed == key or displayed == label or displayed == self.app.t(label):
                return key
        return "ollama"

    def _provider_label(self, key: str) -> str:
        return self.app.t(str(PROVIDERS.get(key, PROVIDERS["ollama"])["label"]))

    def _is_api_provider(self, key: str | None = None) -> bool:
        return (key or self.provider_key()) not in ec.LOCAL_PROVIDERS

    def _apply_provider_defaults(self, key: str, *, keep_model: bool = False) -> None:
        meta = PROVIDERS[key]
        self.provider.set(self._provider_label(key))
        self.endpoint.set(str(meta["default_endpoint"]))
        self.key_env.set(str(meta["default_key_env"]))
        self.api_key.set("")
        curated = tuple(meta.get("curated", ()))
        self.model_picker.configure(values=curated)
        if not keep_model or not self.model.get().strip():
            self.model.set(str(meta["default_model"]))
        self.format.set("auto")

    def provider_changed(self, _event=None) -> None:
        key = self.provider_key()
        self.api_key.set("")
        if self.active and self.active.get("provider") == key:
            self.endpoint.set(self.active.get("endpoint") or str(PROVIDERS[key]["default_endpoint"]))
            self.model.set(self.active.get("model") or str(PROVIDERS[key]["default_model"]))
            self.key_env.set(self.active.get("key_env") or str(PROVIDERS[key]["default_key_env"]))
            self.format.set(self.active.get("format") or "auto")
            self.model_picker.configure(values=tuple(PROVIDERS[key].get("curated", ())))
        else:
            self._apply_provider_defaults(key)
        self.render()

    def reset_for_vault(self, vault):
        self.vault, self.active = vault, None
        self._apply_provider_defaults("ollama")
        self.reload = False

    def apply_snapshot(self, vault, value):
        if vault != self.vault:
            return
        self.active = value
        if value:
            prov = value.get("provider") or "local-openai"
            if prov not in PROVIDERS:
                prov = "local-openai"
            self.provider.set(self._provider_label(prov))
            self.endpoint.set(value.get("endpoint") or str(PROVIDERS[prov]["default_endpoint"]))
            self.model.set(value.get("model") or "")
            self.format.set(value.get("format") or "auto")
            self.key_env.set(value.get("key_env") or str(PROVIDERS[prov]["default_key_env"]))
            self.api_key.set("")
            curated = list(PROVIDERS[prov].get("curated", ()))
            if value.get("model") and value["model"] not in curated:
                curated.insert(0, value["model"])
            self.model_picker.configure(values=tuple(curated))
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

            self.app.run(
                read,
                lambda value: self.apply_snapshot(vault, value),
                "Reading the embedding settings…",
                "Could not read the embedding settings.",
            )
        self.render()

    def render(self):
        app = self.app
        stop = self.stop
        enabled = self.vault is not None and not app.busy
        prov_choices = tuple(self._provider_label(k) for k in PROVIDER_ORDER)
        if tuple(self.provider_picker.cget("values")) != prov_choices:
            self.provider_picker.configure(values=prov_choices)
        prov_key = self.provider_key()
        prov_label = self._provider_label(prov_key)
        if self.provider.get() != prov_label:
            self.provider.set(prov_label)

        set_widget_state(self.provider_picker, "readonly" if enabled else "disabled")
        set_widget_state(self.endpoint_entry, "normal" if enabled else "disabled")
        set_widget_state(self.api_key_entry, "normal" if enabled else "disabled")
        set_widget_state(self.key_env_entry, "normal" if enabled else "disabled")
        set_widget_state(self.model_picker, "normal" if enabled else "disabled")
        set_widget_state(self.list_button, "normal" if enabled else "disabled")
        set_widget_state(self.format_picker, "readonly" if enabled else "disabled")
        set_visible(self.api_row, self._is_api_provider(prov_key))
        self.disclosure.configure(text=app.t(
            "Test uses example text. Indexing sends eligible note content to this API."
            if self._is_api_provider(prov_key) else
            "Test uses example text. Indexing runs on the local server."))

        for button in (self.test_button, self.enable_button):
            set_widget_state(button, "normal" if enabled else "disabled")
        set_widget_state(self.off_button, "normal" if enabled and self.active else "disabled")
        set_visible(self.incremental_button, bool(self.active) and stop is None)
        set_widget_state(self.incremental_button, "normal" if enabled and self.active else "disabled")
        set_visible(self.stop_button, stop is not None)
        if stop is not None:
            set_widget_state(self.stop_button, "disabled" if stop.is_set() else "normal")
        if self.vault is None:
            self.status.set(app.t("Select a vault to set up a model."))
        elif self.active:
            p_name = self._provider_label(self.active.get("provider") or "local-openai")
            dims = self.active.get("dimensions")
            dim_suffix = f" · {dims}d" if dims else ""
            key_suffix = (" · " + app.t("API key saved")) if self.active.get("has_saved_key") else ""
            self.status.set(
                app.t(
                    "Active: {provider} · {model} · {count} notes indexed",
                    provider=p_name,
                    model=self.active["model"],
                    count=self.active["indexed"],
                ) + dim_suffix + key_suffix
            )
        else:
            self.status.set(app.t("Additional model is off."))

    def settings(self):
        return (
            self.provider_key(),
            self.endpoint.get().strip(),
            self.model.get().strip(),
            self.format.get() or "auto",
            self.api_key.get().strip(),
            self.key_env.get().strip(),
        )

    def list_models(self):
        if self.vault is None or self.app.busy:
            return
        prov, endpoint, _, _, api_key, key_env = self.settings()
        vault, state = self.vault, self.app.desktop.state_dir

        def fetch():
            return list_available_models(prov, endpoint, api_key=api_key, key_env=key_env, vault=vault, state=state)

        def done(models):
            if not models:
                self.app.notice_text("No embedding models returned by this provider.", error=True)
                return
            self.model_picker.configure(values=tuple(models))
            if self.model.get().strip() not in models:
                self.model.set(models[0])
            self.app.notice_text(self.app.t("{count} embedding models found.", count=len(models)))

        self.app.run(fetch, done, "Listing embedding models…", "Could not list embedding models.")

    def test(self):
        if self.vault is None or self.app.busy:
            return
        prov, endpoint, model, style, api_key, key_env = self.settings()
        vault, state = self.vault, self.app.desktop.state_dir

        def check():
            try:
                return probe_model(
                    endpoint, model, style,
                    provider=prov, api_key=api_key, key_env=key_env,
                    vault=vault, state=state,
                )
            except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException) as error:
                raise ValueError(str(error) or "Check the endpoint, API key, and model name.") from error

        self.app.run(
            check,
            lambda size: self.app.notice_text(self.app.t("Model ready · {count} dimensions", count=size)),
            "Testing with example text…",
            "Model test failed.",
        )

    def enable(self, *, incremental=False):
        vault, state = self.vault, self.app.desktop.state_dir
        if vault is None or self.app.busy:
            return
        prov, endpoint, model, style, api_key, key_env = self.settings()
        if incremental and (not self.active or self.active["provider"] != prov
                or self.active["model"] != model.removeprefix("models/") or self.active["format"] != style
                or self.active["endpoint"] != (endpoint or PROVIDERS[prov]["default_endpoint"])):
            self.app.notice_text("Model settings changed or the index needs a full rebuild.", error=True)
            return
        cancelled = self.stop = Event()

        def build():
            try:
                return configure_model(
                    vault, state, endpoint, model, style,
                    cancelled=cancelled.is_set,
                    incremental=incremental,
                    provider=prov, api_key=api_key, key_env=key_env,
                )
            finally:
                self.stop = None

        def finish(result):
            if result is None:
                self.app.notice_text("Indexing cancelled.")
                return
            saved = {
                "provider": prov,
                "model": model,
                "endpoint": endpoint or str(PROVIDERS[prov]["default_endpoint"]),
                "format": style,
                "key_env": key_env,
                "has_saved_key": bool(self._is_api_provider(prov) and (api_key or
                                      (self.active and self.active.get("has_saved_key")
                                       and self.active.get("provider") == prov and self.active.get("endpoint") == endpoint))),
                "dimensions": result.get("dimensions"),
                "indexed": result["indexed"],
            }
            self.active = saved
            self.api_key.set("")
            reused = result.get("reused", 0)
            self.app.notice_text(self.app.t("Updated {updated} notes · Reused {reused}",
                                            updated=result["indexed"] - reused, reused=reused)
                                 if incremental else "The embedding model is enabled.")

        self.app.run(build, finish, "Building the embedding index…", "Could not enable the embedding model.")

    def disable(self):
        vault, state = self.vault, self.app.desktop.state_dir
        if vault is None or self.app.busy:
            return

        def work():
            disable_model(vault, state)

        def ready(_):
            self.active = None
            self.api_key.set("")
            self.app.notice_text("Additional model is off.")

        self.app.run(work, ready, "Turning off the model…", "Could not turn off the embedding model.")

    def cancel(self):
        stop = self.stop
        if stop is None:
            return False
        stop.set()
        self.app.notice_text("Cancelling indexing…")
        self.render()
        return True
