"""Try CM1B setup and an MCP note handoff in a disposable local workspace."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
from uuid import uuid4

import anyio
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
import yaml

from setup import PAYLOAD, PKG, VAULT_DIRS, payload_mapping
from verify import call_tool


class DemoWorkspace:
    def __init__(self, root: Path):
        self.root = root.resolve(strict=True)
        self.vault = self.root / "CM1B Örnek Kasa"
        self.profile = self.root / "Hermes Örnek Profil"
        self.profile.mkdir()
        self.config = self.profile / "config.yaml"
        self.config.write_text("# CM1B demo profile\nmcp_servers: {}\n", encoding="utf-8")
        self.temp = self.root / "tmp"
        self.temp.mkdir()
        self.env = {name: os.environ[name] for name in
                    ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "LANG", "LC_ALL")
                    if name in os.environ}
        self.env.update({
            "HOME": str(self.root),
            "USERPROFILE": str(self.root),
            "APPDATA": str(self.root / "roaming"),
            "LOCALAPPDATA": str(self.root / "local"),
            "HERMES_HOME": str(self.root / "default-hermes"),
            "TMP": str(self.temp),
            "TEMP": str(self.temp),
            "TMPDIR": str(self.temp),
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
            "OBSIDIAN_ENV_FILE": str(self.root / ".env"),
            "OBSIDIAN_LOG_DIR": str(self.root / "logs"),
            "OBSIDIAN_SEARCH_SEMANTIC": "0",
        })

    def _check_paths(self) -> None:
        for path in (self.vault, self.profile, self.config, self.temp):
            if path.is_symlink() or path.resolve() != path:
                raise ValueError("Deneme klasörleri ve profil dosyası yerinde olmalı.")

    def _installer(self, *options: str) -> str:
        self._check_paths()
        result = subprocess.run(
            [sys.executable, "-B", str(PKG / "setup.py"), "--vault", str(self.vault), *options],
            cwd=self.root, env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
            encoding="utf-8", timeout=150,
        )
        output = "\n".join(part.strip() for part in (result.stdout, result.stderr) if part.strip())
        if result.returncode:
            raise RuntimeError(output or f"Kurulum komutu {result.returncode} koduyla sonlandı.")
        return output

    def setup(self, with_hermes: bool, *, apply: bool = False) -> str:
        options = ["--quick-start"]
        if with_hermes:
            options.extend(["--hermes-home", str(self.profile)])
        if apply:
            options.append("--apply")
        return self._installer(*options)

    def try_note(self, with_hermes: bool, text: str) -> tuple[str, str]:
        text = text.strip()
        if not 1 <= len(text) <= 2000:
            raise ValueError("Not metni 1–2000 karakter olmalı.")
        self._check_paths()
        for folder in (self.vault / name for name in VAULT_DIRS):
            if not folder.is_dir() or folder.is_symlink() or folder.resolve() != folder:
                raise ValueError("Not denemesi için önce örnek kasayı kur ve doğrula.")
        if with_hermes:
            entry = yaml.safe_load(self.config.read_bytes())["mcp_servers"]["obsidian"]
            expected_args = [str(payload_mapping(self.profile)[0][1])]
            expected_env = {"OBSIDIAN_VAULT_PATH": str(self.vault)}
        else:
            entry = json.loads(self._installer("--print-mcp-config"))["mcpServers"]["obsidian"]
            expected_args = ["-B", str(PAYLOAD / "mcp/server.py"), "--vault", str(self.vault)]
            expected_env = {}
        if (
            entry["command"] != sys.executable
            or entry["args"] != expected_args
            or entry.get("env", {}) != expected_env
        ):
            raise ValueError("MCP ayarları bu pencerenin deneme kasasıyla eşleşmiyor.")
        env = {**self.env, **entry.get("env", {})}
        if with_hermes:
            env["HERMES_HOME"] = str(self.profile)
        params = StdioServerParameters(
            command=entry["command"], args=entry["args"], env=env, cwd=self.root,
        )
        with tempfile.TemporaryFile(mode="w+", encoding="utf-8", dir=self.temp) as server_log:
            return anyio.run(note_handoff, params, text, server_log)


async def note_handoff(params: StdioServerParameters, text: str, server_log) -> tuple[str, str]:
    identifier = uuid4().hex[:12]
    fingerprint = sha256(text.encode("utf-8")).hexdigest()[:12]
    alias = f"CM1B {fingerprint}"
    path = f"Inbox/cm1b-{identifier}.md"
    note = {"title": f"CM1B örnek not {identifier}", "content": f"- {text}",
            "path": path, "aliases": [alias]}
    with anyio.fail_after(45):
        async with stdio_client(params, errlog=server_log) as (reader, writer), ClientSession(reader, writer) as client:
            await client.initialize()
            saved = await call_tool(client, "obsidian_save_note", note)
        if saved.get("saved") != path:
            detail = "Bu metne benzer bir not var." if saved.get("blocked") else "Not kasaya yazılamadı."
            raise RuntimeError(detail)
        async with stdio_client(params, errlog=server_log) as (reader, writer), ClientSession(reader, writer) as client:
            await client.initialize()
            search = await call_tool(client, "obsidian_search", {"query": alias, "limit": 5})
            read = await call_tool(client, "obsidian_read_note", {"path": path})
        if not any(hit["path"] == path for hit in search["results"]):
            raise RuntimeError("İkinci MCP süreci notu aramada bulamadı.")
        content = read.get("content", "")
        if text not in content or not read.get("rev"):
            raise RuntimeError("İkinci MCP süreci notu doğrulayamadı.")
        return path, content


def show_window(root, workspace: DemoWorkspace) -> None:
    import tkinter as tk
    from tkinter import font, ttk

    white, blue, ink, muted, rule = "#FFFFFF", "#002FA7", "#171B26", "#4B5263", "#D9DEE8"
    family = "Helvetica Neue" if "Helvetica Neue" in font.families(root) else "Arial"
    root.title("CM1B Kurulum Denemesi")
    root.geometry("860x600")
    root.minsize(710, 500)
    root.configure(background=white)
    root.option_add("*Font", (family, 11))
    style = ttk.Style(root)
    style.theme_use("clam")
    style.configure("TFrame", background=white)
    style.configure("TLabel", background=white, foreground=ink)
    style.configure("TCheckbutton", background=white, foreground=ink)
    style.configure("TButton", background="#F7F7F8", foreground=ink, padding=(14, 7))
    style.configure("Primary.TButton", background=blue, foreground=white)
    style.map("Primary.TButton", background=[("disabled", "#E8ECF4"), ("active", "#00267F")],
              foreground=[("disabled", muted)])
    style.map("TEntry", fieldbackground=[("readonly", white)])

    frame = ttk.Frame(root, padding=(28, 20, 28, 20))
    frame.pack(fill="both", expand=True)
    ttk.Label(frame, text="CM1B", font=(family, 11, "bold"), foreground=blue).pack(anchor="w")
    ttk.Label(frame, text="Kurulum denemesi", font=(family, 24, "bold")).pack(anchor="w", pady=(2, 12))
    tk.Frame(frame, height=1, background=blue).pack(fill="x")

    config = ttk.Frame(frame)
    config.pack(fill="x", pady=(10, 9))
    config.columnconfigure(1, weight=1)
    ttk.Label(config, text="Deneme kasası").grid(row=0, column=0, sticky="w", padx=(0, 15), pady=4)
    vault_path = ttk.Entry(config)
    vault_path.insert(0, str(workspace.vault))
    vault_path.configure(state="readonly")
    vault_path.grid(row=0, column=1, sticky="ew", pady=4)
    with_hermes = tk.BooleanVar()
    profile_path = ttk.Entry(config)
    profile_path.insert(0, str(workspace.profile))
    profile_path.configure(state="readonly")
    profile_path.grid(row=1, column=1, sticky="ew", pady=4)
    profile_path.grid_remove()

    actions = ttk.Frame(frame)
    actions.pack(fill="x")
    preview = ttk.Button(actions, text="Önizle", style="Primary.TButton")
    preview.pack(side="left")
    install = ttk.Button(actions, text="Kur ve doğrula")
    install.pack(side="left", padx=(8, 0))
    status = tk.StringVar(value="Deneme kasası henüz oluşturulmadı.")
    ttk.Label(actions, textvariable=status, foreground=muted).pack(side="left", padx=(14, 0))

    note = ttk.Frame(frame)
    note.pack(fill="x", pady=(16, 13))
    ttk.Label(note, text="Örnek not").pack(side="left", padx=(0, 12))
    note_text = ttk.Entry(note, width=32)
    note_text.insert(0, "İstanbul için bir okuma listesi hazırlıyorum.")
    note_text.pack(side="left", fill="x", expand=True)
    try_note = ttk.Button(note, text="Kaydet ve geri oku")
    try_note.pack(side="left", padx=(8, 0))

    ttk.Label(frame, text="İşlem çıktısı", font=(family, 11, "bold")).pack(anchor="w", pady=(0, 5))
    output = ttk.Frame(frame)
    output.pack(fill="both", expand=True)
    report = tk.Text(output, background=white, foreground=ink, wrap="char", height=7,
                     borderwidth=0, highlightthickness=1, highlightbackground=rule,
                     highlightcolor=blue, padx=10, pady=8, state="disabled")
    scrollbar = ttk.Scrollbar(output, orient="vertical", command=report.yview)
    report.configure(yscrollcommand=scrollbar.set)
    scrollbar.pack(side="right", fill="y")
    report.pack(side="left", fill="both", expand=True)

    stage = 0
    busy = False
    worker = ThreadPoolExecutor(max_workers=1)

    def controls() -> None:
        preview.configure(state="disabled" if busy else "normal",
                          style="Primary.TButton" if stage == 0 else "TButton")
        install.configure(state="normal" if not busy and stage >= 1 else "disabled",
                          style="Primary.TButton" if stage == 1 else "TButton")
        try_note.configure(state="normal" if not busy and stage == 2 else "disabled",
                           style="Primary.TButton" if stage == 2 else "TButton")
        note_text.configure(state="normal" if not busy and stage == 2 else "disabled")
        hermes.configure(state="disabled" if busy or stage == 2 else "normal")

    def show_output(message: str) -> None:
        report.configure(state="normal")
        report.delete("1.0", "end")
        report.insert("end", message)
        report.configure(state="disabled")

    def change_profile() -> None:
        nonlocal stage
        stage = 0
        if with_hermes.get():
            profile_path.grid()
        else:
            profile_path.grid_remove()
        show_output("")
        status.set("Kurulum planı önizlemeye hazır.")
        controls()

    def run(task, progress: str, done: str, next_stage: int) -> None:
        nonlocal busy
        busy = True
        status.set(progress)
        controls()
        future = worker.submit(task)

        def poll() -> None:
            nonlocal busy, stage
            if not future.done():
                root.after(80, poll)
                return
            busy = False
            try:
                show_output(future.result())
            except Exception as exc:
                show_output(str(exc) or type(exc).__name__)
                status.set("İşlem tamamlanamadı.")
            else:
                stage = next_stage
                status.set(done)
            controls()

        root.after(80, poll)

    def run_setup(apply: bool) -> None:
        selected = with_hermes.get()
        if apply:
            run(lambda: workspace.setup(selected, apply=True),
                "Kurulum doğrulanıyor…", "Kurulum doğrulandı.", 2)
        else:
            run(lambda: workspace.setup(selected), "Plan hazırlanıyor…", "Önizleme hazır.", max(stage, 1))

    def run_note() -> None:
        selected, text = with_hermes.get(), note_text.get()

        def readback() -> str:
            path, content = workspace.try_note(selected, text)
            return f"{path}\nİkinci MCP süreci notu buldu ve okudu.\n\n{content}"

        run(readback, "Not kaydediliyor ve okunuyor…", "Not doğrulandı.", 2)

    def close() -> None:
        if not busy:
            worker.shutdown(wait=False)
            root.destroy()

    hermes = ttk.Checkbutton(config, text="Örnek Hermes profili ekle", variable=with_hermes,
                             command=change_profile)
    hermes.grid(row=1, column=0, sticky="w", padx=(0, 15), pady=4)
    preview.configure(command=lambda: run_setup(False))
    install.configure(command=lambda: run_setup(True))
    try_note.configure(command=run_note)
    root.protocol("WM_DELETE_WINDOW", close)
    controls()
    preview.focus_set()


def main() -> int:
    try:
        import tkinter as tk
    except ImportError:
        print("Install Python with Tk support to open the setup demo.", file=sys.stderr)
        return 1
    root = tk.Tk()
    workspace = DemoWorkspace(Path(tempfile.mkdtemp(prefix="cm1b-demo-")))
    show_window(root, workspace)
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
