"""Inline review workspace. Provider and vault work stay off Tk's event thread."""
from __future__ import annotations

from datetime import datetime
from threading import Event
import tkinter as tk
from tkinter import ttk

from .. import ai_review as ai
from .appearance import round_panel
from .window import CARD, PAPER, INK, MUTED, CLAY_DEEP, RULE, SELECTED, OBSIDIAN, COPPER, BRIGHT, ASH


class ReviewAssistant(tk.Frame):
    def __init__(self, panel, *, rejected=False):
        app = self.app = panel.app
        px = app.px
        super().__init__(panel, bg=PAPER)
        self.panel = panel
        self.service = panel.service()
        self.tr = app.language == "tr"
        self.model = None
        self.running = False
        self.job = None
        self.stop = Event()
        self.chosen = set()
        self.rows = {}
        self.eligible = set()
        self.confirming = False
        self.auto = tk.BooleanVar(self, False)
        self.columnconfigure(0, weight=1)
        self.rowconfigure(3, weight=1)
        top = tk.Frame(self, bg=PAPER)
        top.grid(row=0, column=0, sticky="ew", pady=(0, px(6)))
        top.columnconfigure(0, weight=1)
        self.title = self.label(top, self.t("AI review", "AI ile incele"), size=16, bold=True)
        self.title.configure(font=app.face(21, display=True))
        self.title.grid(row=0, column=0, sticky="w")
        self.history = self.button(top, self.t("History", "Geçmiş"), self.show_history)
        self.history.grid(row=0, column=1)
        self.back = self.button(top, self.t("Back", "Geri"), self.dismiss)
        self.back.grid(row=0, column=2, padx=(px(6), 0))
        self.info = self.label(self, "", color=MUTED)
        self.info.grid(row=1, column=0, sticky="ew", pady=(0, px(7)))
        self.info.bind("<Configure>", lambda e: app.wrap(self.info, e.width))
        bar = self.bar = tk.Frame(self, bg=PAPER)
        bar.grid(row=2, column=0, sticky="ew", pady=(0, px(7)))
        self.select_all = self.button(bar, "", self.toggle_all)
        self.select_all.pack(side="left")
        self.count = self.label(bar, "", color=CLAY_DEEP, bold=True)
        self.count.pack(side="left", padx=px(10))
        self.open_button = self.button(bar, self.t("Open draft", "Taslağı aç"),
                                       lambda: self.open_row(self.list.focus()))
        self.undo_button = self.button(bar, self.t("Undo batch", "Toplu geri al"), self.confirm_undo)
        style = ttk.Style(self)
        style.configure("Decisions.Treeview", font=app.face(10), background=CARD, fieldbackground=CARD,
                        foreground=INK, borderwidth=0, rowheight=px(45), indent=px(6))
        style.map("Decisions.Treeview", background=[("selected", SELECTED)], foreground=[("selected", INK)])
        style.configure("Decisions.Treeview.Heading", background="#F1E8DE", foreground=CLAY_DEEP,
                        font=app.face(9, bold=True), relief="flat", padding=(px(9),px(7)))
        self.icons = [self.checkbox(False), self.checkbox(True)]
        self.body = tk.Frame(self, bg=PAPER)
        self.body.grid(row=3, column=0, sticky="nsew")
        self.body.columnconfigure(0, weight=1)
        self.body.rowconfigure(0, weight=1)
        table = tk.Frame(self.body, bg=RULE, padx=1, pady=1)
        table.grid(row=0, column=0, sticky="nsew")
        table.columnconfigure(0, weight=1)
        table.rowconfigure(0, weight=1)
        self.list = view = ttk.Treeview(table, style="Decisions.Treeview", selectmode="browse",
                                       columns=("reason",), height=3, show="tree headings")
        view.column("#0", width=px(210), minwidth=px(116))
        view.column("reason", width=px(175), minwidth=px(90))
        scroll = ttk.Scrollbar(table, orient="vertical", command=view.yview, style="Apps.Vertical.TScrollbar")
        view.configure(yscrollcommand=lambda a,b: app.show_scrollbar(scroll,a,b))
        view.tag_configure("stripe", background="#FAF5EF")
        view.tag_configure("ready", foreground=CLAY_DEEP, font=app.face(10, bold=True))
        view.tag_configure("saved", foreground="#226843")
        view.tag_configure("hold", foreground=MUTED)
        view.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")
        view.bind("<ButtonRelease-1>", self.click)
        view.bind("<Double-Button-1>", lambda e: self.open_row(view.identify_row(e.y))
                  if self.screen == "result" else None)
        view.bind("<space>", lambda _: self.toggle(view.focus()))
        view.bind("<Return>", lambda _: self.open_row(view.focus()))
        view.bind("<Control-a>", self.select_everything)
        if view.tk.call("tk", "windowingsystem") == "aqua":
            view.bind("<Command-a>", self.select_everything)
        view.bind("<<TreeviewSelect>>", self.describe)
        self.detail = self.label(self, "", color=MUTED, size=9)
        self.detail.grid(row=4, column=0, sticky="ew", pady=(px(5), 0))
        self.detail.bind("<Configure>", lambda e: app.wrap(self.detail, e.width))
        self.mode = ttk.Checkbutton(self, variable=self.auto, style="Updates.TCheckbutton",
            text=self.t("Apply safe changes after backup", "Yedekten sonra güvenli değişiklikleri uygula"),
            command=self.update_count)
        self.mode.grid(row=5, column=0, sticky="w", pady=(px(6), 0))
        footer = tk.Frame(self, bg=PAPER)
        footer.grid(row=6, column=0, sticky="ew", pady=(px(7), 0))
        footer.columnconfigure(0, weight=1)
        self.message = self.label(footer, "", bold=True, size=9)
        self.message.grid(row=0, column=0, sticky="ew", padx=(0, px(6)))
        self.message.bind("<Configure>", lambda e: app.wrap(self.message, e.width))
        self.alt = self.button(footer, "", self.show_selection)
        self.alt.grid(row=0, column=1, padx=(0, px(6)))
        self.primary = self.button(footer, "", self.start, "PaperPrimary.TButton")
        self.primary.grid(row=0, column=2)
        if rejected:
            self.build_reader()
            self.show_rejected()
        else:
            self.show_selection()
        panel.panes.grid_remove()
        panel.heading.grid_remove()
        panel.hint.grid_remove()

    def t(self, en, tr):
        return tr if self.tr else en

    def label(self, parent, text, *, color=INK, bold=False, size=10):
        return tk.Label(parent, text=text, anchor="w", justify="left", background=PAPER, foreground=color,
                        font=self.app.face(size, bold=bold), width=1 if not text else 0)

    def button(self, parent, text, action, style="Quiet.TButton"):
        return ttk.Button(parent, text=text, command=action, style=style)

    def checkbox(self, selected):
        n = self.app.px(16)
        image = tk.PhotoImage(master=self, width=n, height=n)
        image.put(CLAY_DEEP if selected else MUTED, to=(1, 1, n-1, n-1))
        if selected:
            for x in range(n//4, n*4//5):
                y = n*2//3 - abs(x - n*2//5)
                image.put(CARD, to=(x, y, x+1, y+2))
        else:
            image.put(CARD, to=(2, 2, n-2, n-2))
        return image

    def clear(self, mode):
        self.screen = mode
        self.confirming = False
        self.chosen.clear()
        self.eligible.clear()
        for button in (self.open_button, self.undo_button):
            button.pack_forget()
        self.alt.configure(state="normal")
        self.select_all.configure(state="normal")
        self.history.configure(text=self.t("History", "Geçmiş"), command=self.show_history)
        self.list.delete(*self.list.get_children())
        self.list.heading("#0", text=self.t("Draft", "Taslak"), anchor="w")
        self.list.heading("reason", text=self.t("Reason", "Neden"), anchor="w")
        self.detail.configure(text="")
        self.message.configure(text="")
        self.primary.configure(state="normal")
        self.alt.grid_remove()
        self.bar.grid_remove()
        self.mode.grid_remove()
        self.history.configure(state="normal")
        self.back.configure(command=self.dismiss if mode in ("choose", "rejected", "archive") else self.show_selection)
        self.count.configure(width=0)

    def show_selection(self):
        if self.running:
            return
        self.clear("choose")
        self.title.configure(text=self.t("Review pending notes with AI", "Bekleyen notları AI ile incele"))
        self.auto.set(False)
        self.mode.grid()
        self.bar.grid()
        self.job = None
        self.chosen.clear()
        self.rows = {}
        self.model = None
        try:
            self.rows = {k: v for k, v in self.service.queue.read()["drafts"].items() if v["status"] == "pending"}
            if self.app.desktop.sandbox is None:
                self.model = ai.model_for(self.service)
        except (OSError, ValueError, ai.ReviewError):
            self.message.configure(text=self.t("Cannot read local review settings.", "İnceleme ayarları okunamadı."))
        key = self.panel.selected_id
        self.eligible = set(self.rows)
        if key in self.rows:
            self.chosen.add(key)
        for i, (k, row) in enumerate(self.rows.items()):
            reason = ai.reason_for(row)
            label = ai.LABELS.get(reason, ai.LABELS["verify"])[self.tr]
            self.list.insert("", "end", iid=k, image=self.icons[k in self.chosen], text="  " + row["title"],
                             values=(label,), tags=("stripe",) if i % 2 else ())
        if self.chosen:
            self.list.selection_set(key)
            self.list.focus(key)
            self.list.see(key)
        self.count.configure(width=0)
        self.update_count()
        self.list.focus_set()

    def update_count(self):
        n = len(self.chosen)
        m = len(self.eligible)
        self.count.configure(text=self.t(f"{n} of {m} selected", f"{n} / {m} seçili"))
        self.select_all.configure(text=self.t("Clear selection", "Seçimi kaldır") if n and n == m
                                  else self.t("Select all", "Tümünü seç"))
        self.select_all.configure(state="normal" if m else "disabled")
        if self.screen in ("result","rejected","archive"):
            self.primary.configure(state="normal" if n else "disabled")
            self.alt.configure(state="normal" if n else "disabled")
            if self.screen == "result":
                self.primary.configure(text=self.t("Apply all", "Tümünü uygula") if n == m and n > 1
                                       else self.t("Apply selected", "Seçilenleri uygula"), command=self.confirm_apply)
                self.message.configure(text=self.t("Select suggestions to apply. Other drafts stay pending.",
                                                   "Uygulanacak önerileri seçin. Diğerleri beklemede kalır.")
                                       if m else self.t("No changes to apply. Open a draft to decide manually.",
                                                        "Uygulanacak değişiklik yok. Elle karar vermek için taslağı açın."))
            return
        self.primary.configure(text=self.t("Let AI decide", "AI karar versin") if self.auto.get()
                               else self.t("Get suggestions", "Önerileri getir"),
                               command=self.start, state="normal" if n else "disabled")
        if self.model:
            head = f"{self.model.provider} / {self.model.model}"
            if self.model.provider == "chat-api":
                from urllib.parse import urlsplit
                head += " · " + str(urlsplit(self.model.endpoint).hostname)
            self.info.configure(text=head + "   ·   " + self.t(
                "Selected text, note excerpts and decision counts go to the model. Sensitive drafts stay local. You confirm uncertain claims.",
                "Seçtiğiniz metinler, not kesitleri ve karar sayıları modele gider. Hassas taslaklar yerel kalır. Belirsiz bilgiyi siz onaylarsınız."))
            self.message.configure(text=self.t("Can create or append. Never deletes or rejects.", "Oluşturabilir veya ekleyebilir. Silmez, reddetmez.")
                                   if self.auto.get() else self.t("Suggestions only. No vault changes.", "Yalnızca öneri. Kasaya yazılmaz."))
        else:
            self.info.configure(text=self.t("Select a maintenance model in Settings. Guarded drafts stay manual.",
                                            "Ayarlar’dan bir bakım modeli seçin. Korumalı taslaklar elle incelenir."))
            self.primary.configure(text=self.t("Settings", "Ayarlar"), command=self.settings, state="normal")
            if self.app.desktop.sandbox:
                self.info.configure(text=self.t("Sandbox preview. No provider calls.", "Deneme modu. Modele veri gönderilmez."))
                self.primary.configure(state="disabled")
        if not self.rows:
            self.message.configure(text=self.t("No local drafts awaiting review.", "Bekleyen yerel taslak yok."))

    def settings(self):
        self.dismiss()
        self.app.open_view(self.app.settings)

    def select_everything(self, event):
        if self.eligible and self.chosen != self.eligible:
            self.toggle_all()
        return "break"

    def toggle_all(self):
        if self.running or self.confirming or not self.eligible:
            return
        self.chosen = set(self.eligible) if self.chosen != self.eligible else set()
        for key in self.eligible:
            self.list.item(key, image=self.icons[key in self.chosen])
        self.update_count()

    def click(self, event):
        key = self.list.identify_row(event.y)
        if key:
            self.toggle(key)

    def toggle(self, key):
        if not key or self.running or self.confirming:
            return
        if key not in self.eligible:
            if self.screen == "history":
                self.open_row(key)
            return
        if key in self.chosen:
            self.chosen.remove(key)
        else:
            self.chosen.add(key)
        self.list.item(key, image=self.icons[key in self.chosen])
        self.update_count()

    def describe(self, event=None):
        key = self.list.focus()
        if self.screen == "result":
            self.open_button.configure(state="normal" if key in self.panel.rows and not self.confirming else "disabled")
        if self.screen in ("archive", "rejected"):
            self.preview_rejection(self.rows.get(key))
            return
        if key in self.rows:
            row = self.rows[key]
            text = " ".join(row["body"].split())
            if len(text) > 115:
                text = text[:114] + "…"
            if self.screen == "result":
                record = self.job["results"].get(key, {})
                text = " · ".join(filter(None, [record.get("path", ""), text]))
                hint = {
                    "scope": ("Keep only rules that should apply next time too.",
                              "Yalnızca sonraki seferlerde de geçerli olmasını istediğiniz kuralları saklayın."),
                    "cause": ("If the cause is unconfirmed, keep only the symptom and the observed result.",
                              "Nedenden emin değilseniz yalnızca gördüğünüz hatayı ve sonucu saklayın."),
                    "approval": ("Check which actions require your permission before saving the rule.",
                                 "Kuralı kaydetmeden önce hangi işlemler için onayınızın gerektiğini kontrol edin."),
                    "sensitive": ("Check private details before saving. Leave pending if unsure.",
                                  "Kaydetmeden önce özel bilgileri kontrol edin. Emin değilseniz bekletin."),
                }.get(record.get("reason"))
                if hint:
                    self.detail.configure(text=self.t(*hint))
                    return
            if len(row["title"]) > 30:
                text = row["title"] + " · " + text
            self.detail.configure(text=text[:155] + ("…" if len(text) > 155 else ""))

    def open_row(self, key):
        if self.running or self.confirming:
            return
        if self.screen == "history" and key in self.jobs:
            self.show_results(self.jobs[key])
        elif self.screen == "result" and key in self.panel.rows:
            record = self.job["results"].get(key, {})
            self.dismiss()
            self.panel.list.selection_set(key)
            self.panel.select()
            if (record.get("action") == "append" and record.get("path")
                    and self.panel.rows[key].status == "pending"):
                self.panel.reset_detail((self.app.t("Append to note"), record["path"]))
        elif self.screen in ("choose","rejected","archive"):
            self.toggle(key)

    def start(self, resume=None):
        if self.app.busy or not self.model or not self.chosen:
            return
        self.running = True
        self.stop.clear()
        self.mode.state(["disabled"])
        self.history.state(["disabled"])
        self.back.state(["disabled"])
        self.select_all.state(["disabled"])
        self.alt.grid_remove()
        self.primary.configure(command=self.pause, text=self.t("Pause", "Duraklat"))
        self.message.configure(text=self.t("Checking selected drafts…", "Seçili taslaklar inceleniyor…"))
        auto, keys = self.auto.get(), tuple(k for k in self.rows if k in self.chosen)
        self.progress = (0, len(keys))

        def done(result):
            self.running = False
            for widget in (self.mode, self.history, self.back, self.select_all):
                widget.state(["!disabled"])
            self.panel.refresh(force=True)
            self.app.notice_text("")
            if isinstance(result, dict):
                self.show_results(result)
            else:
                self.show_selection()
                self.message.configure(text=self.t("Review unavailable. Check the model and history.",
                                                   "İnceleme yapılamadı. Modeli ve geçmişi kontrol edin."))

        def work():
            try:
                return ai.run(self.service, keys, self.model, auto=auto, resume=resume, stop=self.stop,
                              progress=lambda a, b: setattr(self, "progress", (a, b)))
            except Exception:
                return None

        self.app.run(work, done, self.t("Reviewing drafts…", "Taslaklar inceleniyor…"), "Review failed.")
        self.tick()

    def tick(self):
        if self.running:
            a, b = self.progress
            self.message.configure(text=self.t("Pausing after this request…", "Bu istekten sonra duracak…")
                                   if self.stop.is_set() else self.t(f"Reviewing · {a}/{b}", f"İnceleniyor · {a}/{b}"))
            self.after(400, self.tick)

    def pause(self):
        self.stop.set()
        self.primary.state(["disabled"])

    def show_history(self):
        if self.app.busy:
            return
        self.clear("history")
        self.title.configure(text=self.t("Review history", "İnceleme geçmişi"))
        self.info.configure(text=self.t("Select a review for decisions, usage and undo.", "Kararlar, kullanım ve geri alma için bir inceleme seçin."))
        self.jobs = {j["id"]: j for j in ai.history(self.service)}
        self.list.heading("#0", text=self.t("Time", "Zaman"))
        self.list.heading("reason", text=self.t("Reviewed · Model", "İncelenen · Model"))
        for key, j in self.jobs.items():
            self.list.insert("", "end", iid=key, text=j["started"][:16].replace("T", " ") + " UTC",
                             values=(f"{len(j['results'])}/{len(j['keys'])} · {j['model']}",))
        self.primary.configure(command=self.show_selection, text=self.t("New review", "Yeni inceleme"))
        if not self.jobs:
            self.message.configure(text=self.t("No previous reviews.", "Henüz inceleme yok."))

    def open_latest(self, key):
        data = self.service.queue.read()
        latest = ai.latest_reviews(data).get(key)
        if latest:
            self.show_results(data["ai_reviews"][latest[0]])
            self.list.selection_set(key)
            self.list.focus(key)
            self.list.see(key)
            self.describe()

    def show_results(self, job):
        self.clear("result")
        data = self.service.queue.read()
        self.rows = data["drafts"]
        self.job = job = data.get("ai_reviews", {}).get(job["id"], job)
        self.eligible = ai.applicable(data, job)
        results = job["results"]
        done = sum(r["result"] in ("saved", "warning") for r in results.values())
        n, total = len(results), len(job["keys"])
        title = self.t(f"{n}/{total} reviewed", f"{n}/{total} taslak incelendi")
        self.title.configure(text=title)
        tokens = (self.t(f"{job['tokens']} tokens", f"{job['tokens']} token")
                  if job["metered"] == job["requests"] else self.t("Token count unavailable", "Token sayısı bildirilmedi"))
        count = job["requests"]
        mode = self.t("Auto-apply", "Otomatik uygulama") if job["auto"] else self.t("Suggestions", "Öneriler")
        self.info.configure(text=f"{job['provider']} / {job['model']}    ·    {mode}   ·   " +
                            self.t(f"{count} requests · {tokens}", f"{count} istek · {tokens}"))
        self.bar.grid()
        self.open_button.pack(side="right")
        self.list.heading("reason", text=self.t("Decision and reason", "Karar ve neden"))
        for i, key in enumerate(job["keys"]):
            r = results.get(key)
            status = self.t("Not processed", "İşlenmedi")
            tag = "hold"
            if r:
                code = r["result"] if r["result"] != "deferred" else r["action"]
                meaning = ai.LABELS.get(code, ai.LABELS["verify"])[self.tr]
                reason = ai.LABELS.get(r["reason"], ai.LABELS["verify"])[self.tr]
                status = meaning if meaning == reason else f"{meaning} · {reason}"
                if r.get("local"):
                    status = self.t("Local check", "Yerel kontrol") + " · " + reason
                if key in self.eligible:
                    tag = "ready"
                elif code in ("saved", "warning"):
                    tag = "saved"
                elif code in ("create", "append", "reject"):
                    status = meaning + self.t(" · Check manually", " · Elle kontrol edin")
            title = self.rows.get(key, {}).get("title", "")
            self.list.insert("", "end", iid=key, text="  " + title, values=(status,),
                             image=self.icons[False] if key in self.eligible else "",
                             tags=(tag, "stripe") if i % 2 else (tag,))
        self.alt.configure(command=lambda: self.apply_selection(skip=True), text=self.t("Skip selected", "Seçimi atla"))
        self.alt.grid()
        self.update_count()
        focus = next((k for k in job["keys"] if k in self.eligible), job["keys"][0])
        self.list.focus(focus)
        self.list.selection_set(focus)
        self.list.focus_set()
        self.describe()
        if job["status"] in ("paused", "quota", "running", "error", "backup"):
            note = {"quota": self.t("Provider quota reached.", "Sağlayıcı kotası doldu."),
                    "backup": self.t("Backup failed. Check the vault and available space.", "Yedek alınamadı. Kasayı ve boş alanı kontrol edin."),
                    "error": self.t("Check backup, model or response.", "Yedeği, modeli veya yanıtı kontrol edin.")}
            self.message.configure(text=note.get(job["status"], self.t("Paused", "Duraklatıldı")))
            self.alt.grid_remove()
            self.primary.configure(command=self.resume, state="normal", text=self.t("Resume and apply", "Sürdür ve uygula")
                                   if job["auto"] else self.t("Resume", "Sürdür"))
        if done:
            self.undo_button.pack(side="right", padx=self.app.px(5))
            if job["status"] == "done":
                self.message.configure(text=self.t(f"{done} saved. Undo affects all saved notes in this batch.",
                                                   f"{done} kayıt yapıldı. Geri alma tüm kaydedilen notları kapsar."))

    def run_edit(self, work, done, progress):
        self.running = True
        for button in (self.history, self.back, self.select_all, self.open_button, self.undo_button,
                       self.alt, self.primary):
            button.state(["disabled"])

        def finished(result):
            self.running = False
            for button in (self.history, self.back, self.select_all, self.open_button, self.undo_button,
                           self.alt, self.primary):
                button.state(["!disabled"])
            done(result)

        def safe():
            try:
                return work()
            except Exception:
                return None

        self.app.run(safe, finished, progress, "Review failed.")

    def confirm_apply(self):
        if not self.chosen or self.app.busy:
            return
        self.confirming = True
        rejected = sum(self.job["results"][key]["action"] == "reject" for key in self.chosen)
        writes = len(self.chosen) - rejected
        self.bar.grid_remove()
        self.message.configure(text=self.t(f"Back up first, then save {writes} and reject {rejected}?",
                                           f"Yedek alınıp {writes} taslak kaydedilsin, {rejected} taslak reddedilsin mi?"))
        self.alt.configure(text=self.t("Cancel", "İptal"), command=lambda: self.show_results(self.job))
        self.primary.configure(text=self.t("Confirm", "Onayla"), command=self.apply_selection)

    def apply_selection(self, *, skip=False):
        if self.app.busy or not self.chosen or (not skip and not self.confirming):
            return
        keys, job = tuple(self.chosen), self.job
        self.confirming = True
        self.message.configure(text=self.t("Updating decisions…", "Kararlar güncelleniyor…"))
        def work():
            return ai.decide(self.service, job["id"], keys, skip=skip)
        def done(result):
            self.panel.refresh(force=True)
            self.app.notice_text("")
            self.show_results(result or job)
            if not result:
                self.message.configure(text=self.t("Stopped. Check backup and review changed drafts again.",
                                                   "İşlem durdu. Yedeği kontrol edin ve değişen taslakları yeniden inceleyin."))
            elif skip:
                self.message.configure(text=self.t("Skipped. Drafts remain pending.", "Uygulanmadı. Taslaklar beklemede."))
            else:
                saved = sum(result["results"][k]["result"] in ("saved","warning") for k in keys)
                rejected = sum(result["results"][k]["result"] == "rejected" for k in keys)
                held = len(keys) - saved - rejected
                self.message.configure(text=self.t(f"Saved {saved} · Rejected {rejected} · Pending {held}",
                                                   f"{saved} kayıt · {rejected} ret · {held} bekleyen"))
        self.run_edit(work, done, self.t("Checking decisions…", "Kararlar denetleniyor…"))

    def build_reader(self):
        px = self.app.px
        self.detail.grid_remove()
        self.list.column("reason", width=px(132), minwidth=px(110), stretch=False)
        self.body.columnconfigure(0, weight=54, uniform="drafts")
        self.body.columnconfigure(1, weight=46, uniform="drafts")
        self.reader = tk.Frame(self.body, bg=OBSIDIAN, padx=px(18), pady=px(17))
        self.reader.grid(row=0, column=1, sticky="nsew", padx=(px(12), 0))
        self.reader.columnconfigure(0, weight=1)
        self.reader.rowconfigure(1, weight=1)
        round_panel(self.reader, px(14), PAPER)
        self.badge = tk.Label(self.reader, bg=OBSIDIAN, fg=COPPER, font=self.app.face(9, bold=True),
                              anchor="w", width=1)
        self.badge.grid(row=0, column=0, columnspan=2, sticky="ew", pady=(0, px(10)))
        self.reader_text = text = tk.Text(self.reader, bg=OBSIDIAN, fg=BRIGHT, font=self.app.face(10),
                                         wrap="word", height=2, width=1, spacing2=px(3), borderwidth=0,
                                         highlightthickness=0, cursor="arrow", state="disabled")
        text.grid(row=1, column=0, sticky="nsew")
        text.tag_configure("title", font=self.app.face(18, display=True), spacing3=px(9))
        text.tag_configure("empty", foreground=ASH)
        bar = ttk.Scrollbar(self.reader, orient="vertical", command=text.yview, style="Ink.Vertical.TScrollbar")
        bar.grid(row=1, column=1, sticky="ns")
        text.configure(yscrollcommand=lambda a, b: self.app.show_scrollbar(bar, a, b))
        self.body.bind("<Configure>", self.layout_reader)
        self.stacked = False

    def layout_reader(self, event):
        narrow = event.width < self.app.px(730)
        if self.stacked == narrow:
            return
        self.stacked = narrow
        self.body.columnconfigure(1, weight=0 if narrow else 46, uniform="" if narrow else "drafts")
        self.body.rowconfigure(1, weight=int(narrow))
        gap = self.app.px(9)
        self.reader.grid_configure(row=int(narrow), column=int(not narrow),
                                   padx=(0 if narrow else gap, 0), pady=(gap if narrow else 0, 0))

    def preview_rejection(self, row):
        archived = self.screen == "archive"
        self.badge.configure(text=self.t("ARCHIVE", "ARŞİV") if archived else self.t("REJECTED", "REDDEDİLDİ"))
        text = self.reader_text
        text.configure(state="normal")
        text.delete("1.0", "end")
        if row:
            text.insert("end", row["title"] + "\n", "title")
            text.insert("end", row["body"])
        else:
            text.insert("end", (self.t("Archive is empty", "Arşiv boş") if archived else
                                self.t("No rejected drafts", "Reddedilen taslak yok")) + "\n", "title")
            text.insert("end", self.t("Archived drafts appear here. You can return them to Pending Notes.",
                                      "Arşivlediğiniz taslakları buradan Bekleyen Notlar’a geri taşıyabilirsiniz.")
                        if archived else self.t("Drafts you reject will appear here for review.",
                                                "Reddettiğiniz taslakları buradan inceleyebilirsiniz."), "empty")
        text.configure(state="disabled")
        text.yview_moveto(0)

    def show_rejected(self, archived=False):
        if self.running:
            return
        self.clear("archive" if archived else "rejected")
        self.bar.grid()
        self.rows = {}
        self.eligible = set()
        try:
            data = self.service.queue.read()["drafts"]
        except (OSError, ValueError, ai.ReviewError):
            self.preview_rejection(None)
            self.info.configure(text=self.t("Could not read drafts. Go back and try again.",
                                            "Taslaklar okunamadı. Geri dönüp tekrar deneyin."))
            self.history.configure(state="disabled")
            self.update_count()
            return
        rejected = {k:v for k,v in data.items() if v["status"] == "rejected"}
        self.rows = {k:v for k,v in rejected.items() if bool(v.get("archived_at")) == archived}
        self.eligible = set(self.rows)
        others = len(rejected) - len(self.rows)
        caption = self.t("Archive", "Arşiv") if archived else self.t("Rejected drafts", "Reddedilen taslaklar")
        self.title.configure(text=f"{caption} ({len(self.rows)})")
        switch = self.t("Rejected", "Reddedilenler") if archived else self.t("Archive", "Arşiv")
        self.history.configure(text=f"{switch} ({others})", command=lambda: self.show_rejected(not archived))
        self.info.configure(text=self.t("Unarchive to keep a rejection, or undo it to return the draft to Pending Notes.",
                                        "Arşivden çıkarırsanız taslak reddedilmiş kalır. Reddi geri alırsanız Bekleyen Notlar’a döner.")
                            if archived else self.t("Archive drafts for later or return them to Pending Notes. No vault edits.",
                                                     "Taslakları arşivleyin veya Bekleyen Notlar’a geri alın. Kasa değişmez."))
        self.list.heading("reason", text=self.t("Archived", "Arşivlendi") if archived else self.t("Rejected", "Reddedildi"))
        field = "archived_at" if archived else "rejected_at"
        ordered = sorted(self.rows, key=lambda k:self.rows[k].get(field,""), reverse=True)
        for i,key in enumerate(ordered):
            row = self.rows[key]
            try:
                local = datetime.fromisoformat(row.get(field, "").replace("Z", "+00:00")).astimezone()
                stamp = local.strftime("%d.%m.%Y  %H:%M" if self.tr else "%Y-%m-%d  %H:%M")
            except (AttributeError, OSError, OverflowError, ValueError):
                stamp = "—"
            self.list.insert("", "end", iid=key, text="  "+row["title"], image=self.icons[False],
                             values=(stamp,), tags=("stripe",) if i%2 else ())
        if ordered:
            first = self.panel.selected_id if self.panel.selected_id in self.rows else ordered[0]
            self.list.focus(first)
            self.list.selection_set(first)
            self.list.see(first)
            if not archived and first == self.panel.selected_id:
                self.chosen.add(first)
                self.list.item(first, image=self.icons[True])
        self.preview_rejection(self.rows.get(self.list.focus()))
        self.list.focus_set()
        self.alt.configure(text=self.t("Undo rejection", "Reddi geri al"),command=lambda: self.move("reopen"))
        self.alt.grid()
        self.primary.configure(text=self.t("Unarchive", "Arşivden çıkar") if archived else
                               self.t("Archive selected", "Seçilenleri arşivle"),
                               command=lambda: self.move("unarchive" if archived else "archive"))
        self.update_count()

    def move(self, action):
        if self.app.busy or not self.chosen:
            return
        selected = {k:ai.digest(self.rows[k]) for k in self.chosen}
        archived = self.screen == "archive"
        def work():
            try:
                self.service.manage_rejected(selected,action)
                return True
            except (OSError, RuntimeError, ValueError, ai.ReviewError):
                return False
        def done(ok):
            self.panel.refresh(force=True)
            self.app.notice_text("")
            self.show_rejected(archived)
            n = len(selected)
            self.message.configure(text=self.t(f"{n} drafts updated.", f"{n} taslak güncellendi.") if ok else
                                   self.t("Drafts changed. Select again.", "Taslaklar değişti. Tekrar seçin."))
        self.run_edit(work, done, self.t("Updating drafts…", "Taslaklar güncelleniyor…"))

    def resume(self):
        if self.model and self.job["route"] == ai.digest(self.model.route):
            self.chosen = set(self.job["keys"])
            self.auto.set(self.job["auto"])
            self.start(self.job["id"])
        else:
            self.message.configure(text=self.t("Original model required.", "Önceki model gerekli."))

    def confirm_undo(self):
        if self.app.busy:
            return
        self.confirming = True
        self.bar.grid_remove()
        self.message.configure(text=self.t("Restore original files and return drafts to pending?",
                                           "Dosyalar önceki hâline, taslaklar bekleyenlere dönsün mü?"))
        self.alt.configure(text=self.t("Cancel", "İptal"), state="normal", command=lambda: self.show_results(self.job))
        self.alt.grid()
        self.primary.configure(text=self.t("Confirm undo", "Geri almayı onayla"), state="normal", command=self.undo)

    def undo(self):
        if self.app.busy:
            return
        batch = self.job["id"]
        def done(ok):
            self.panel.refresh(force=True)
            self.app.notice_text("")
            self.show_selection()
            self.message.configure(text=self.t("Changes undone.", "Değişiklikler geri alındı.") if ok else
                                   self.t("Undo stopped. Check changed files.", "Geri alma durdu. Değişen dosyaları kontrol edin."))
        def work():
            try:
                return ai.undo(self.service, batch)
            except Exception:
                return 0
        self.run_edit(work, done, self.t("Undoing changes…", "Geri alınıyor…"))

    def destroy(self):
        # A worker can trigger cyclic collection later. Release Tcl resources
        # on the UI thread as soon as the page's widgets are gone.
        super().destroy()
        self.icons.clear()
        self.auto = None

    def dismiss(self):
        self.panel.ai = None
        self.destroy()
        self.panel.panes.grid()
        self.panel.heading.grid()
        self.panel.hint.grid()
        self.panel.list.focus_set()
