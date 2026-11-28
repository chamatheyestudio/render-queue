"""
Render Queue: queue up Blender projects and render them one after another in the background.
Built by Matte Black. Runs on Windows, macOS and Linux.
"""
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, font as tkfont, ttk

import engine as E
import updater as U

try:  # optional: drag .blend files onto the window
    from tkinterdnd2 import DND_FILES, TkinterDnD
except Exception:
    TkinterDnD = None

# ------------------------------------------------------------------------------------------ theme
import ui_blender as UI  # noqa: E402
from ui_blender import (ACCENT, ACCENT_DIM, ACCENT_TEXT, ALT, BAD, BG, FG, FIELD, GAP, LABEL, LINE,  # noqa: E402
                        LIST, MUTED, OK, PANEL, SEL, TOP, WARN)

STATUS_COLOR = {"Done": OK, "Failed": BAD, "Rendering": ACCENT_TEXT, "Making video": ACCENT_TEXT, "Starting": ACCENT_TEXT,
                "Retrying": WARN, "Stopped": WARN, "Interrupted": WARN, "Skipped": MUTED, "Checking": MUTED,
                "Waiting": FG, "Queued": FG, "Off": MUTED}
LIVE = ("Starting", "Rendering", "Retrying", "Making video")
ENGINES = [("", "From file"), ("CYCLES", "Cycles"), ("EEVEE", "Eevee"), ("WORKBENCH", "Workbench")]
EXISTING = [("replace", "Replace them"), ("skip", "Keep them, render the rest")]


def nice_engine(e):
    if not e:
        return "?"
    return {"CYCLES": "Cycles", "BLENDER_WORKBENCH": "Workbench"}.get(e, "Eevee" if "EEVEE" in e else e.title())


class App:
    def __init__(self):
        UI.prepare_process()
        self.root = TkinterDnD.Tk() if TkinterDnD else tk.Tk()
        self.root.title("Render Queue")
        self.root.geometry("1220x760")
        self.root.minsize(980, 600)
        self.events = queue.Queue()
        self.store = E.Store()
        self.runner = E.Runner(self.store, on_change=lambda j: self.events.put(("job", j)),
                               on_line=lambda j, l: self.events.put(("line", (j, l))),
                               on_done=lambda s: self.events.put(("done", s)))
        self.inspect_q = queue.Queue()
        self.inspecting = set()
        self.estimating = set()
        self.est_gen = 0
        self.est_proc = None
        self.est_current = None
        self.selected = None
        self.loading_editor = False
        self.rates = {}
        self.pending_render = False
        self._recheck_after = None
        self._style()
        self._build()
        self._refresh_all()
        threading.Thread(target=self._inspect_loop, daemon=True).start()
        threading.Thread(target=self._scan_blenders, daemon=True).start()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)
        self.root.after(150, self._pump)
        self.update_info = None
        self.updating = False
        U.after_update(sys.argv)
        if "--updated" in sys.argv:
            self.top_note.configure(text="Updated to version %s" % E.APP_VERSION)
            self._banner("Updated to Render Queue %s. Your queue and settings are just as you left them."
                         % E.APP_VERSION, None, None, OK)
        elif "--update-failed" in sys.argv:
            self._banner("The update couldn't be installed, so you're still on version %s. Nothing was lost. "
                         "The reason is in the logs folder (updates.log)." % E.APP_VERSION, None, None, WARN)
        elif self.store.was_interrupted:
            self._banner("The last queue was interrupted before it finished. Rendering continues from the last "
                         "finished frame.", "Continue rendering", self.render_all, WARN)
        if self.store.settings.get("check_updates", True):
            self.root.after(4000, lambda: self.check_updates(silent=True))

    # ----------------------------------------------------------------------------------- styling
    def _style(self):
        UI.apply_style(self)

    # ------------------------------------------------------------------------------------ layout
    def _build(self):
        px = self.painter.px
        self.root.configure(bg=GAP)

        # Top bar
        top = tk.Frame(self.root, bg=TOP)
        top.pack(fill="x")
        tk.Label(top, text="Render Queue", bg=TOP, fg=FG, font=self.f_bold).pack(side="left", padx=(px(12), px(8)),
                                                                             pady=px(7))
        tk.Label(top, text=E.CREDIT, bg=TOP, fg=MUTED, font=self.f_small).pack(side="left")
        self.top_note = tk.Label(top, text="", bg=TOP, fg=OK, font=self.f_small)
        self.top_note.pack(side="left", padx=(px(14), 0))
        self.btn_settings = ttk.Button(top, text="Settings", command=self.open_settings)
        self.btn_settings.pack(side="right", padx=(px(4), px(8)), pady=px(5))
        self.btn_render = ttk.Button(top, text="Render All", style="Accent.TButton", command=self.render_all)
        self.btn_render.pack(side="right", padx=px(4))
        self.btn_check = ttk.Button(top, text="Check", command=self.check_all)
        self.btn_check.pack(side="right", padx=px(4))
        ttk.Button(top, text="Add Files", command=self.add_files).pack(side="right", padx=px(4))

        # Status bar (packed early so it keeps its place at the bottom)
        bar = tk.Frame(self.root, bg=TOP)
        bar.pack(side="bottom", fill="x")
        self.v_shutdown = tk.BooleanVar(value=self.store.settings.get("shutdown_when_done", False))
        self.v_awake = tk.BooleanVar(value=self.store.settings.get("keep_awake", True))
        ttk.Checkbutton(bar, text="Shut down when finished", variable=self.v_shutdown,
                        style="Bar.TCheckbutton", command=self._save_toggles).pack(side="left", padx=(px(10), 0),
                                                                                   pady=px(4))
        ttk.Checkbutton(bar, text="Keep computer awake", variable=self.v_awake,
                        style="Bar.TCheckbutton", command=self._save_toggles).pack(side="left", padx=(px(14), 0))
        self.status = tk.Label(bar, text="", bg=TOP, fg=LABEL, font=self.f_small)
        self.status.pack(side="left", padx=(px(18), 0))
        logs = tk.Label(bar, text="Open Logs", bg=TOP, fg=MUTED, cursor="hand2", font=self.f_small)
        logs.pack(side="right", padx=(px(12), px(10)))
        logs.bind("<Button-1>", lambda e: E.open_path(os.path.join(E.data_dir(), "logs")))
        logs.bind("<Enter>", lambda e: logs.configure(fg=FG))
        logs.bind("<Leave>", lambda e: logs.configure(fg=MUTED))
        self.overall = ttk.Progressbar(bar, style="Horizontal.TProgressbar", length=px(180), maximum=1.0)
        self.overall.pack(side="right")

        # Blender's output, like the Info editor
        con = tk.Frame(self.root, bg=BG)
        con.pack(side="bottom", fill="x", padx=px(2), pady=(px(2), px(2)))
        self.console = tk.Text(con, height=5, bg=BG, fg=MUTED, bd=0, padx=px(10), pady=px(7), font=self.f_mono,
                               wrap="none", highlightthickness=0, insertbackground=FG)
        self.console.pack(fill="x")
        self.console.tag_configure("err", foreground=BAD)
        self.console.tag_configure("warn", foreground=WARN)
        self.console.insert("end", "Blender's output shows here while rendering.\n")
        self.console.configure(state="disabled")

        self.banner = tk.Frame(self.root, bg=TOP)

        body = tk.PanedWindow(self.root, orient="horizontal", bg=GAP, sashwidth=px(3), bd=0, sashrelief="flat")
        body.pack(fill="both", expand=True, padx=px(2), pady=(px(2), 0))
        self.body = body

        # Queue list (like the Outliner)
        left = tk.Frame(body, bg=BG)
        cols = ("n", "file", "blender", "frames", "status", "time", "progress")
        inner = tk.Frame(left, bg=LIST)
        inner.pack(fill="both", expand=True, padx=px(6), pady=(px(4), px(6)))
        self.tree = ttk.Treeview(inner, columns=cols, show="headings", selectmode="browse")
        for c, label, w, anchor, stretch in (("n", "#", 34, "center", False), ("file", "Project", 260, "w", True),
                                             ("blender", "Blender", 70, "w", False),
                                             ("frames", "Frames", 90, "w", False),
                                             ("status", "Status", 105, "w", False),
                                             ("time", "Time", 85, "w", False),
                                             ("progress", "Progress", 150, "w", False)):
            self.tree.heading(c, text=label, anchor=anchor)
            self.tree.column(c, width=px(w), anchor=anchor, stretch=stretch, minwidth=px(30))
        self.tree.tag_configure("odd", background=ALT)
        for st, col in STATUS_COLOR.items():
            self.tree.tag_configure(st, foreground=col)
        self.tree.tag_configure("off", foreground=MUTED)
        self.tree.tag_configure("Needs", foreground=BAD)
        sb = ttk.Scrollbar(inner, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y", padx=(px(2), px(2)))
        self.empty = tk.Label(inner, text="Add .blend files to start a queue\n\nUse Add Files, or drag them here",
                              bg=LIST, fg=MUTED, justify="center")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Delete>", lambda e: self.remove_selected())
        self.tree.bind("<BackSpace>", lambda e: self.remove_selected())
        self.tree.bind("<Control-Up>", lambda e: (self.move(-1), "break")[1])
        self.tree.bind("<Control-Down>", lambda e: (self.move(1), "break")[1])
        self.tree.bind("<Button-3>", self._menu)
        self.tree.bind("<Button-2>" if E.IS_MAC else "<Control-Button-1>", self._menu)
        self.tree.bind("<ButtonPress-1>", self._drag_start, add="+")
        self.tree.bind("<B1-Motion>", self._drag_move, add="+")
        if TkinterDnD:
            for w in (self.tree, self.empty):
                w.drop_target_register(DND_FILES)
                w.dnd_bind("<<Drop>>", self._on_drop)
        body.add(left, minsize=px(520), stretch="always")

        # Job settings (like the Properties editor)
        right_outer = tk.Frame(body, bg=BG)
        canvas = tk.Canvas(right_outer, bg=BG, highlightthickness=0, width=px(380))
        vs = ttk.Scrollbar(right_outer, orient="vertical", command=canvas.yview)
        self.editor = tk.Frame(canvas, bg=BG)
        self.editor.bind("<Configure>", lambda e: canvas.configure(scrollregion=canvas.bbox("all")))
        win = canvas.create_window((0, 0), window=self.editor, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfigure(win, width=e.width))
        canvas.configure(yscrollcommand=vs.set)
        canvas.pack(side="left", fill="both", expand=True, padx=(px(6), 0), pady=px(4))
        vs.pack(side="right", fill="y", padx=px(2), pady=px(4))
        self._wheel(canvas)
        self._build_editor()
        body.add(right_outer, minsize=px(360), width=px(410))

    def _wheel(self, canvas):
        def on_wheel(e):
            if e.num == 4:
                canvas.yview_scroll(-3, "units")
            elif e.num == 5:
                canvas.yview_scroll(3, "units")
            else:
                canvas.yview_scroll(int(-e.delta / (1 if E.IS_MAC else 120)) * 3, "units")
        canvas.bind("<Enter>", lambda e: (canvas.bind_all("<MouseWheel>", on_wheel),
                                          canvas.bind_all("<Button-4>", on_wheel),
                                          canvas.bind_all("<Button-5>", on_wheel)))
        canvas.bind("<Leave>", lambda e: (canvas.unbind_all("<MouseWheel>"), canvas.unbind_all("<Button-4>"),
                                          canvas.unbind_all("<Button-5>")))

    def _build_editor(self):
        px = self.painter.px
        ed = self.editor
        head = tk.Frame(ed, bg=BG)
        head.pack(fill="x", padx=px(4), pady=(px(4), px(8)))
        self.e_name = tk.Label(head, text="No project selected", bg=BG, fg=FG, font=self.f_title, anchor="w")
        self.e_name.pack(fill="x")
        self.e_path = tk.Label(head, text="Pick a project in the queue to change how it renders.", bg=BG, fg=MUTED,
                               font=self.f_small, anchor="w", justify="left", wraplength=px(360))
        self.e_path.pack(fill="x", pady=(px(2), 0))
        self.e_est = tk.Label(head, text="", bg=BG, fg=ACCENT_TEXT, font=self.f_small, anchor="w", justify="left",
                              wraplength=px(360))
        self.e_est.pack(fill="x", pady=(px(4), 0))
        self.w, self.v, self.hint, self.ph = {}, {}, {}, {}

        def panel(title):
            p = UI.Panel(self, ed, title)
            p.outer.pack(fill="x", pady=(0, px(4)))
            return p

        def combo(p, key, label, style="TCombobox"):
            v = tk.StringVar()
            cb = ttk.Combobox(p.body, textvariable=v, state="readonly", style=style)
            cb.bind("<<ComboboxSelected>>", lambda e, k=key: self._edited(k))
            p.row(label, cb)
            self.w[key], self.v[key] = cb, v
            return cb

        def entry(p, key, label, num=True, pady=2):
            v = tk.StringVar()
            en = ttk.Entry(p.body, textvariable=v, style="Num.TEntry" if num else "TEntry",
                           justify="center" if num else "left")
            v.trace_add("write", lambda *_a, k=key: self._edited(k))
            p.row(label, en, pady=pady)
            self.w[key], self.v[key] = en, v
            if num:
                self.ph[key] = UI.Placeholder(en, v)
            return en

        p = panel("Blender")
        combo(p, "blender", "Version")
        self.hint["blender"] = p.hint()

        p = panel("Scene")
        combo(p, "scene", "Scene")
        combo(p, "camera", "Camera")

        p = panel("Frame Range")
        entry(p, "frame_start", "Frame Start", pady=(2, 0))
        entry(p, "frame_end", "End", pady=(1, 0))
        entry(p, "frame_step", "Step", pady=(1, 2))
        self.hint["frames"] = p.hint()

        p = panel("Format")
        entry(p, "res_x", "Resolution X", pady=(2, 0))
        entry(p, "res_y", "Y", pady=(1, 0))
        entry(p, "res_pct", "%", pady=(1, 2))
        self.hint["res"] = p.hint()

        p = panel("Render")
        combo(p, "engine", "Engine")
        entry(p, "samples", "Samples")
        self.hint["samples"] = p.hint()

        p = panel("Output")
        row = tk.Frame(p.body, bg=PANEL)
        row.columnconfigure(0, weight=1)
        v = tk.StringVar()
        en = ttk.Entry(row, textvariable=v)
        en.grid(row=0, column=0, sticky="ew")
        v.trace_add("write", lambda *_a: self._edited("output_dir"))
        self.w["output_dir"], self.v["output_dir"] = en, v
        self.w["browse"] = ttk.Button(row, text="Browse", style="Panel.Small.TButton", command=self._browse_out)
        self.w["browse"].grid(row=0, column=1, padx=(px(4), 0))
        p.row("Folder", row)
        entry(p, "output_name", "Name", num=False)
        combo(p, "existing", "Existing")
        self.hint["output"] = p.hint()

        p = panel("Safety")
        for key, text in (("safe_video", "Frames first for video files"),
                          ("redirect_file_outputs", "Send compositor files to job folder"),
                          ("allow_scripts", "Allow scripts and drivers")):
            v = tk.BooleanVar()
            cb = ttk.Checkbutton(p.body, text=text, variable=v, command=lambda k=key: self._edited(k))
            p.row("", cb, pady=1)
            self.w[key], self.v[key] = cb, v

        p = panel("Before Rendering")
        self.issues = tk.Text(p.body, height=4, bg=PANEL, fg=FG, bd=0, wrap="word", highlightthickness=0,
                              font=self.f_small, padx=0, pady=px(2), cursor="arrow", width=10)
        self.issues.grid(row=0, column=0, columnspan=2, sticky="ew", padx=(px(6), 0))
        for lvl, col in (("block", BAD), ("warn", WARN), ("info", LABEL), ("ok", OK)):
            self.issues.tag_configure(lvl, foreground=col)
        self.issues.tag_configure("dot", font=self.f_small)
        self.issues.configure(state="disabled")

        btns = tk.Frame(ed, bg=BG)
        btns.pack(fill="x", pady=(px(6), px(10)))
        self.w["open_out"] = ttk.Button(btns, text="Open Output", style="Area.Small.TButton",
                                        command=lambda: self.selected and E.open_path(E.output_folder(self.selected)))
        self.w["open_out"].pack(side="left")
        self.w["open_log"] = ttk.Button(btns, text="Open Log", style="Area.Small.TButton", command=self._open_log)
        self.w["open_log"].pack(side="left", padx=px(4))
        self.w["again"] = ttk.Button(btns, text="Render Again", style="Area.Small.TButton",
                                     command=self._render_again)
        self.w["again"].pack(side="left")
        self._set_editor_state(False)

    # ----------------------------------------------------------------------------------- the list
    def _row_values(self, i, j):
        rep = j.get("report") or {}
        scene = E.job_scene(j)
        name = os.path.basename(j["path"])
        if j.get("scene"):
            name += "  ·  " + j["scene"]
        if j.get("camera"):
            name += "  ·  " + j["camera"]
        exe, _ = E.resolve_blender(j, self.store.settings)
        ver = ""
        for b in self.store.settings.get("blenders", []):
            if exe and E.norm_key(b["path"]) == E.norm_key(exe):
                ver = E.vstr(b["version"][:2])
        if not ver:
            ver = E.vstr(j.get("file_version")) if j.get("file_version") else "?"
        fl = E.frame_list(j, scene) if scene else []
        frames = ("%d to %d" % (fl[0], fl[-1]) if len(fl) > 1 else str(fl[0])) if fl else "..."
        status = j["status"] if j["enabled"] else "Off"
        if j["status"] in ("Queued", "Waiting") and j["enabled"]:
            if j["id"] in self.inspecting:
                status = "Reading..."
            elif any(l == "block" for l, _ in j.get("issues", [])):
                status = "Needs a fix"
            elif any(l == "warn" for l, _ in j.get("issues", [])):
                status = "Ready (check)"
            elif rep:
                status = "Ready"
        prog = ""
        total = j.get("total") or len(fl)
        if j.get("done") and total:
            prog = "%d / %d" % (j["done"], total)
            if j["status"] in LIVE:
                left = self._job_left(j, live_only=True)
                if left is not None:
                    prog += "   " + E.fmt_duration(left) + " left"
        elif j["status"] == "Done":
            prog = "Finished"
        return (i, name, ver, frames, status, self._time_cell(j), prog)

    def _job_left(self, j, live_only=False):
        """Seconds left for one job: measured while it renders, otherwise its estimate."""
        if j["status"] in LIVE:
            r = self.rates.get(j["id"])
            now = time.time()
            if not r:
                self.rates[j["id"]] = (now, j.get("done") or 0)
            elif (j.get("done") or 0) > r[1] and now - r[0] >= 1:
                per = (now - r[0]) / ((j.get("done") or 0) - r[1])
                return per * max(0, (j.get("total") or 0) - (j.get("done") or 0))
            if live_only:
                return None
        secs, _ = E.job_estimate(j, self.store.settings, self.runner.history)
        return secs

    @staticmethod
    def _dur(secs):
        if secs < 60:
            return "< 1m"
        m = int(round(secs / 60.0))
        return "%dm" % m if m < 60 else "%dh %02dm" % divmod(m, 60)

    def _about(self, secs):
        """'about 42m' or 'under a minute', for use in sentences."""
        return "under a minute" if secs < 60 else "about " + self._dur(secs)

    def _time_cell(self, j):
        if j["status"] == "Done" and j.get("started") and j.get("finished"):
            return "took " + self._dur(j["finished"] - j["started"])
        if j["id"] in self.estimating:
            return "Timing..."
        if j["status"] in LIVE or not j["enabled"] or j["status"] in ("Done", "Skipped"):
            return ""
        secs = self._job_left(j)
        return "≈ " + self._dur(secs) if secs is not None else ""

    def _queue_left(self):
        total, unknown = 0.0, 0
        for j in self.store.jobs:
            if not j["enabled"] or j["status"] in ("Done", "Skipped"):
                continue
            if self.runner.running and j["status"] in ("Queued",):
                continue  # not part of this run
            secs = self._job_left(j)
            if secs is None:
                unknown += 1
            else:
                total += secs
        return total, unknown

    def _show_estimate(self, j):
        if not j:
            self.e_est.configure(text="")
            return
        if j["status"] == "Done" and j.get("started") and j.get("finished"):
            text = "Took %s to render." % self._dur(j["finished"] - j["started"])
        elif j["id"] in self.estimating:
            text = "Timing a test frame..."
        elif j["status"] in LIVE:
            left = self._job_left(j, live_only=True)
            text = (self._about(left).capitalize() + " left.") if left is not None else "Measuring speed..."
        else:
            secs, src = E.job_estimate(j, self.store.settings, self.runner.history)
            est = j.get("est") or {}
            if src == "test":
                text = ("%s to render. From a test frame on this computer: %s a frame, plus %s to start."
                        % (self._about(secs).capitalize(), self._per(est["spf"]), self._per(est.get("overhead") or 0)))
            elif src == "history":
                text = "%s to render, going by the last time it rendered with these settings." % \
                       self._about(secs).capitalize()
                if est:
                    text += " Settings changed since the test frame: press Check to time it again."
            elif j.get("est_error"):
                text = "Couldn't time a test frame: %s" % j["est_error"]
            elif est:
                text = "Settings or the file changed since the test frame. Press Check to time it again."
            else:
                text = "Press Check to time a test frame and see how long this will take."
        self.e_est.configure(text=text)

    @staticmethod
    def _per(secs):
        if secs < 1:
            return "%.1fs" % secs
        if secs < 60:
            return "%ds" % round(secs)
        return E.fmt_duration(secs)

    def _refresh_all(self):
        sel = self.selected["id"] if self.selected else None
        self.tree.delete(*self.tree.get_children())
        for i, j in enumerate(self.store.jobs, 1):
            vals = self._row_values(i, j)
            tag = vals[4] if vals[4] in STATUS_COLOR else ("Needs" if vals[4] == "Needs a fix" else "Queued")
            self.tree.insert("", "end", iid=j["id"], values=vals,
                             tags=(tag if j["enabled"] else "off", "odd" if i % 2 == 0 else "even"))
        if self.store.jobs:
            self.empty.place_forget()
        else:
            self.empty.place(relx=0.5, rely=0.45, anchor="center")
        if sel and self.tree.exists(sel):
            self.tree.selection_set(sel)
        self._update_status()

    def _refresh_job(self, j):
        if not self.tree.exists(j["id"]):
            return self._refresh_all()
        i = self.store.jobs.index(j) + 1
        vals = self._row_values(i, j)
        tag = vals[4] if vals[4] in STATUS_COLOR else ("Needs" if vals[4] == "Needs a fix" else "Queued")
        self.tree.item(j["id"], values=vals, tags=(tag if j["enabled"] else "off", "odd" if i % 2 == 0 else "even"))
        if self.selected is j:
            self._show_issues(j)
            self._show_estimate(j)
            self._set_editor_state(j["status"] not in LIVE and j["status"] != "Waiting")
        self._update_status()

    def _update_status(self):
        jobs = [j for j in self.store.jobs if j["enabled"]]
        if self.runner.running:
            cur = self.runner.current
            done = sum(1 for j in jobs if j["status"] == "Done")
            frac = 0.0
            tot = sum(max(1, j.get("total") or 1) for j in jobs)
            frac = sum((j.get("done") or 0) if j["status"] != "Done" else max(1, j.get("total") or 1)
                       for j in jobs) / float(tot or 1)
            self.overall["value"] = frac
            txt = "Rendering %d of %d" % (min(done + 1, len(jobs)), len(jobs))
            if cur:
                txt += ":  %s" % os.path.basename(cur["path"])
                if cur.get("device"):
                    txt += "  on " + cur["device"]
            left, unknown = self._queue_left()
            if left:
                txt += "     %s left, done around %s" % (self._about(left).capitalize(), E.clock_time(left))
                if unknown:
                    txt += " (plus %d not timed)" % unknown
            self.status.configure(text=txt)
            self.btn_render.configure(text="Stop", style="Stop.TButton", command=self.stop)
        else:
            self.overall["value"] = 0
            ready = sum(1 for j in jobs if j["status"] != "Done")
            n_bl = len(self.store.settings.get("blenders", []))
            if not n_bl:
                self.status.configure(text="Looking for Blender on this computer...")
            elif self.estimating:
                self.status.configure(text="Timing test frames: %s (%d left)..." % (
                    self.est_current or "starting", len(self.estimating)))
            else:
                txt = "%d in the queue, %d to render." % (len(self.store.jobs), ready)
                left, unknown = self._queue_left()
                if left:
                    txt += "   Whole queue: %s, done around %s if you start now." % (
                        self._about(left), E.clock_time(left))
                    if unknown:
                        txt += " %d not timed yet." % unknown
                elif ready:
                    txt += "   Press Check to time a test frame of each project."
                self.status.configure(text=txt)
            self.btn_render.configure(text="Render All", style="Accent.TButton", command=self.render_all)

    # ------------------------------------------------------------------------------------ editor
    def _set_editor_state(self, on):
        for k, w in self.w.items():
            if k in ("open_out", "open_log"):
                w.state(["!disabled"] if self.selected else ["disabled"])
                continue
            if k == "again":
                w.state(["!disabled"] if (on and self.selected and self.selected["status"] in
                                          ("Done", "Failed", "Stopped", "Skipped")) else ["disabled"])
                continue
            if isinstance(w, ttk.Combobox):
                w.configure(state="readonly" if on else "disabled")
            else:
                w.state(["!disabled"] if on else ["disabled"])
        for ph in getattr(self, "ph", {}).values():
            ph.set_bg(UI.NUM if on else "#424242")

    def _on_select(self, _e=None):
        sel = self.tree.selection()
        job = next((j for j in self.store.jobs if sel and j["id"] == sel[0]), None)
        if job is self.selected:
            return
        self.selected = job
        self._load_editor()

    def _load_editor(self):
        j = self.selected
        self.loading_editor = True
        try:
            if not j:
                self.e_name.configure(text="No project selected")
                self.e_path.configure(text="Pick a project in the queue to change how it renders.")
                self.e_est.configure(text="")
                for k, v in self.v.items():
                    v.set(False if isinstance(v, tk.BooleanVar) else "")
                for h in self.hint.values():
                    h.configure(text="")
                self.issues.configure(state="normal")
                self.issues.delete("1.0", "end")
                self.issues.configure(state="disabled")
                self._set_editor_state(False)
                return
            rep = j.get("report") or {}
            scene = E.job_scene(j) or {}
            self.e_name.configure(text=os.path.basename(j["path"]))
            saved = "Saved in Blender %s" % E.vstr(j.get("file_version")) if j.get("file_version") else ""
            self.e_path.configure(text=os.path.dirname(j["path"]) + ("\n" + saved if saved else ""))
            self._show_estimate(j)
            # Blender choice
            bl = self.store.settings.get("blenders", [])
            auto, note = E.pick_blender(j.get("file_version"), bl)
            opts = ["Match the file" + (" (uses %s)" % E.vstr(auto["version"]) if auto else "")]
            self._bl_paths = [""] + [b["path"] for b in bl]
            opts += ["Blender %s  ·  %s" % (E.vstr(b["version"]), b["path"]) for b in bl]
            self.w["blender"]["values"] = opts
            idx = self._bl_paths.index(j["blender"]) if j.get("blender") in self._bl_paths else 0
            self.v["blender"].set(opts[idx])
            self.hint["blender"].configure(text=note if idx == 0 else "", foreground=WARN if note else MUTED)
            # Scene & camera
            scenes = [s["name"] for s in rep.get("scenes", [])]
            self._scene_vals = [""] + scenes
            self.w["scene"]["values"] = ["From file (%s)" % rep.get("active_scene", "...")] + scenes
            self.v["scene"].set(self.w["scene"]["values"][self._scene_vals.index(j["scene"])]
                                if j.get("scene") in self._scene_vals else self.w["scene"]["values"][0])
            cams = scene.get("cameras", [])
            self._cam_vals = [""] + cams
            self.w["camera"]["values"] = ["From file (%s)" % (scene.get("camera") or "none")] + cams
            self.v["camera"].set(self.w["camera"]["values"][self._cam_vals.index(j["camera"])]
                                 if j.get("camera") in self._cam_vals else self.w["camera"]["values"][0])
            for k in ("frame_start", "frame_end", "frame_step", "res_x", "res_y", "res_pct", "samples",
                      "output_dir", "output_name"):
                self.v[k].set(str(j.get(k) or ""))
            self.w["engine"]["values"] = ["From file (%s)" % nice_engine(scene.get("engine"))] + [
                n for _, n in ENGINES[1:]]
            ei = [e for e, _ in ENGINES].index(j.get("engine") or "")
            self.v["engine"].set(self.w["engine"]["values"][ei])
            self.w["existing"]["values"] = [n for _, n in EXISTING]
            self.v["existing"].set(dict(EXISTING).get(j.get("existing") or "replace"))
            for k in ("safe_video", "redirect_file_outputs", "allow_scripts"):
                self.v[k].set(bool(j.get(k)))
            self._hints(j, scene)
            self._show_issues(j)
            self._set_editor_state(j["status"] not in LIVE and j["status"] != "Waiting")
        finally:
            self.loading_editor = False

    def _hints(self, j, scene):
        if not scene:
            for ph in self.ph.values():
                ph.set("")
            for h in ("frames", "res", "samples", "output"):
                self.hint[h].configure(text="Reading the file..." if j["id"] in self.inspecting else "")
            return
        for key in ("frame_start", "frame_end", "frame_step", "res_x", "res_y", "res_pct", "samples"):
            self.ph[key].set(scene.get(key))
        self.hint["frames"].configure(text="Grey values come from the file. Type to change them.")
        self.hint["res"].configure(text="")
        self.hint["samples"].configure(text="" if scene.get("samples") is not None else
                                       "Samples only apply to Cycles and Eevee")
        out = E.predicted_output(j, scene)
        where = os.path.join(out[0], out[1]) if out else ""
        txt = ("Leave empty to use the file's output.\nSaves to: " if not j.get("output_dir") else "Saves to: ") + where
        if scene.get("is_movie"):
            txt += "\nThe file saves a video (%s)." % scene.get("file_format")
        self.hint["output"].configure(text=txt)

    def _show_issues(self, j):
        self.issues.configure(state="normal")
        self.issues.delete("1.0", "end")
        if j.get("message"):
            lvl = "block" if j["status"] == "Failed" else "warn" if j["status"] in ("Stopped", "Interrupted",
                                                                                     "Skipped") else "info"
            self.issues.insert("end", "●  ", (lvl, "dot"))
            self.issues.insert("end", j["message"] + "\n\n", lvl)
        if j.get("failure_log") and j["status"] == "Failed":
            self.issues.insert("end", "Full log saved next to the render: %s\n\n" % j["failure_log"], "info")
        items = j.get("issues") or []
        if not items and j.get("report"):
            self.issues.insert("end", "●  ", ("ok", "dot"))
            self.issues.insert("end", "No problems found.\n", "ok")
        order = {"block": 0, "warn": 1, "info": 2}
        for lvl, text in sorted(items, key=lambda x: order.get(x[0], 3)):
            self.issues.insert("end", "●  ", (lvl, "dot"))
            self.issues.insert("end", text + "\n", lvl if lvl != "info" else "info")
        lines = int(self.issues.index("end-1c").split(".")[0])
        self.issues.configure(height=max(3, min(18, lines + 1)), state="disabled")

    def _edited(self, key):
        if self.loading_editor or not self.selected:
            return
        j = self.selected
        if key in ("safe_video", "redirect_file_outputs", "allow_scripts"):
            j[key] = bool(self.v[key].get())
        elif key == "blender":
            j["blender"] = self._bl_paths[self.w["blender"].current()]
        elif key == "scene":
            j["scene"] = self._scene_vals[self.w["scene"].current()]
            j["camera"] = ""
            self._load_editor()
        elif key == "camera":
            j["camera"] = self._cam_vals[self.w["camera"].current()]
        elif key == "engine":
            j["engine"] = ENGINES[self.w["engine"].current()][0]
        elif key == "existing":
            j["existing"] = EXISTING[self.w["existing"].current()][0]
        else:
            val = self.v[key].get().strip()
            if key not in ("output_dir", "output_name") and val and not val.isdigit():
                return
            j[key] = val
        if key == "blender":
            j["report"] = None
            self._queue_inspect(j)
        self.store.save()
        self._schedule_recheck()

    def _schedule_recheck(self):
        if self._recheck_after:
            self.root.after_cancel(self._recheck_after)
        self._recheck_after = self.root.after(350, self._recheck)

    def _recheck(self):
        self._recheck_after = None
        E.check_jobs(self.store.jobs, self.store.settings)
        self.store.save()
        for j in self.store.jobs:
            self._refresh_job(j)
        if self.selected:
            self._hints(self.selected, E.job_scene(self.selected))

    def _browse_out(self):
        if not self.selected:
            return
        d = filedialog.askdirectory(title="Choose where the renders go",
                                    initialdir=self.selected.get("output_dir") or os.path.dirname(self.selected["path"]))
        if d:
            self.v["output_dir"].set(os.path.normpath(d))

    def _open_log(self):
        j = self.selected
        if j and j.get("log") and os.path.exists(j["log"]):
            E.open_path(j["log"])
        else:
            E.open_path(os.path.join(E.data_dir(), "logs"))

    def _render_again(self):
        if self.selected:
            self.store.reset(self.selected)
            self.rates.pop(self.selected["id"], None)
            self._recheck()
            self._load_editor()

    # ----------------------------------------------------------------------------- queue actions
    def add_files(self):
        paths = filedialog.askopenfilenames(title="Add Blender files", filetypes=[("Blender files", "*.blend")])
        self._add(paths)

    def _on_drop(self, e):
        paths = []
        for p in self.root.tk.splitlist(e.data):
            if os.path.isdir(p):
                for base, _d, files in os.walk(p):
                    paths += [os.path.join(base, f) for f in files if f.lower().endswith(".blend")]
            else:
                paths.append(p)
        self._add(paths)

    def _add(self, paths):
        added = self.store.add([p for p in paths if p.lower().endswith(".blend")])
        for j in added:
            self._queue_inspect(j)
        self._refresh_all()
        if added:
            self.tree.selection_set(added[0]["id"])
            self.tree.focus(added[0]["id"])

    def remove_selected(self):
        j = self.selected
        if not j or j["status"] in LIVE or j["status"] == "Waiting":
            return
        idx = self.store.jobs.index(j)
        self.store.jobs.remove(j)
        self.store.save()
        self.selected = None
        self._refresh_all()
        if self.store.jobs:
            self.tree.selection_set(self.store.jobs[min(idx, len(self.store.jobs) - 1)]["id"])
        else:
            self._load_editor()
        self._schedule_recheck()

    def move(self, d):
        j = self.selected
        if not j:
            return
        i = self.store.jobs.index(j)
        k = max(0, min(len(self.store.jobs) - 1, i + d))
        if k != i:
            self.store.jobs.insert(k, self.store.jobs.pop(i))
            self.store.save()
            self._refresh_all()
            self._schedule_recheck()

    def _drag_start(self, e):
        self._drag_from = self.tree.identify_row(e.y)

    def _drag_move(self, e):
        src = getattr(self, "_drag_from", None)
        dst = self.tree.identify_row(e.y)
        if not src or not dst or src == dst:
            return
        jobs = self.store.jobs
        a = next(i for i, j in enumerate(jobs) if j["id"] == src)
        b = next(i for i, j in enumerate(jobs) if j["id"] == dst)
        jobs.insert(b, jobs.pop(a))
        self.store.save()
        self._refresh_all()
        self.tree.selection_set(src)
        self._schedule_recheck()

    def _menu(self, e):
        iid = self.tree.identify_row(e.y)
        if not iid:
            return
        self.tree.selection_set(iid)
        self._on_select()
        j = self.selected
        live = j["status"] in LIVE or j["status"] == "Waiting"
        m = tk.Menu(self.root, tearoff=0)
        m.add_command(label="Move up", command=lambda: self.move(-1))
        m.add_command(label="Move down", command=lambda: self.move(1))
        m.add_separator()
        m.add_command(label="Duplicate (render another scene or camera)", command=self._duplicate)
        m.add_command(label="Turn off" if j["enabled"] else "Turn on", command=self._toggle,
                      state="disabled" if live else "normal")
        m.add_command(label="Render again from scratch", command=self._render_again,
                      state="disabled" if live else "normal")
        m.add_command(label="Read the file again", command=lambda: (j.update(report=None), self._queue_inspect(j)),
                      state="disabled" if live else "normal")
        m.add_separator()
        m.add_command(label="Open output folder", command=lambda: E.open_path(E.output_folder(j)))
        m.add_command(label="Open log", command=self._open_log)
        m.add_command(label="Show the .blend file", command=lambda: E.open_path(os.path.dirname(j["path"])))
        m.add_separator()
        m.add_command(label="Remove", command=self.remove_selected, state="disabled" if live else "normal")
        m.tk_popup(e.x_root, e.y_root)

    def _duplicate(self):
        if self.selected:
            twin = self.store.duplicate(self.selected)
            self._refresh_all()
            self.tree.selection_set(twin["id"])
            self._schedule_recheck()

    def _toggle(self):
        j = self.selected
        j["enabled"] = not j["enabled"]
        self.store.save()
        self._refresh_job(j)
        self._schedule_recheck()

    def _save_toggles(self):
        self.store.settings["shutdown_when_done"] = bool(self.v_shutdown.get())
        self.store.settings["keep_awake"] = bool(self.v_awake.get())
        self.store.save()

    # -------------------------------------------------------------------------------- inspection
    def _queue_inspect(self, j):
        if j["id"] not in self.inspecting:
            self.inspecting.add(j["id"])
            self.inspect_q.put(("inspect", j, None))
            self._refresh_job(j)

    def _queue_estimate(self, j):
        if j["id"] not in self.estimating:
            self.estimating.add(j["id"])
            self.inspect_q.put(("estimate", j, self.est_gen))
            self._refresh_job(j)

    def _cancel_estimates(self):
        self.est_gen += 1
        self.estimating.clear()
        p = self.est_proc
        if p and p.poll() is None:
            try:
                p.kill()
            except Exception:
                pass

    def _run_estimate(self, j, gen):
        if gen != self.est_gen or self.runner.running:
            self.estimating.discard(j["id"])
            return
        try:
            if not j.get("report"):
                E.inspect_job(j, self.store.settings)
            est = j.get("est") or {}
            if est.get("key") != E.estimate_key(j, self.store.settings, with_file=True):
                self.est_current = os.path.basename(j["path"])
                self.events.put(("est_progress", j))
                E.estimate_job(j, self.store.settings, on_proc=lambda p: setattr(self, "est_proc", p))
            j["est_error"] = ""
        except Exception as exc:
            if gen == self.est_gen and str(exc) != "cancelled":
                j["est_error"] = str(exc)
        finally:
            self.est_current = None
            if gen == self.est_gen:
                self.estimating.discard(j["id"])
            self.store.save()
            self.events.put(("inspected", j))

    def _inspect_loop(self):
        while True:
            item = self.inspect_q.get()
            kind, j, gen = item
            if not self.store.settings.get("blenders"):
                time.sleep(1.5)
                self.inspect_q.put(item)
                continue
            if kind == "estimate":
                self._run_estimate(j, gen)
                continue
            try:
                E.inspect_job(j, self.store.settings)
                if j.get("message", "").startswith("Couldn't read"):
                    j["message"] = ""
                # The real version is now known: read again with the matching Blender if it changed
                exe, _ = E.resolve_blender(j, self.store.settings)
                if exe and (j.get("report") or {}).get("_exe") != exe:
                    E.inspect_job(j, self.store.settings)
            except Exception as exc:
                j["report"] = None
                j["message"] = "Couldn't read this file. " + str(exc)
            self.inspecting.discard(j["id"])
            self.events.put(("inspected", j))

    def _scan_blenders(self):
        E.scan_blenders(self.store.settings)
        self.store.save()
        self.events.put(("blenders", None))

    def check_all(self):
        for j in self.store.jobs:
            if j["status"] not in LIVE:
                if j.get("report") and os.path.exists(j["path"]) and \
                        os.path.getmtime(j["path"]) != j.get("report_mtime"):
                    j["report"] = None
                if not j.get("report"):
                    self._queue_inspect(j)
        if not self.runner.running:
            for j in self.store.jobs:
                if j["enabled"] and j["status"] not in LIVE and j["status"] not in ("Done", "Skipped"):
                    self._queue_estimate(j)
        self._recheck()

    # --------------------------------------------------------------------------------- rendering
    def render_all(self):
        self._hide_banner()
        if self.runner.running:
            return
        if self.estimating:
            self._cancel_estimates()
        jobs = [j for j in self.store.jobs if j["enabled"] and j["status"] != "Done"]
        if not jobs:
            self._toast("Nothing to render. Add files, or use Render again on a finished job.")
            return
        for j in jobs:
            if j.get("report") and os.path.exists(j["path"]) and os.path.getmtime(j["path"]) != j.get("report_mtime"):
                j["report"] = None
            if not j.get("report") and j["id"] not in self.inspecting:
                self._queue_inspect(j)
        if any(j["id"] in self.inspecting for j in jobs):
            self.pending_render = True
            self.status.configure(text="Reading files before rendering...")
            return
        E.check_jobs(self.store.jobs, self.store.settings)
        self.store.save()
        blocked = [j for j in jobs if any(l == "block" for l, _ in j["issues"])]
        warned = [j for j in jobs if j not in blocked and any(l == "warn" for l, _ in j["issues"])]
        ready = [j for j in jobs if j not in blocked]
        if blocked or warned:
            self._confirm(blocked, warned, ready)
        else:
            self._start(ready, [])

    def _start(self, ready, blocked):
        for j in blocked:
            j["status"] = "Skipped"
            j["message"] = "Skipped: " + "; ".join(t for l, t in j["issues"] if l == "block")
        if not ready:
            self._refresh_all()
            return
        self.rates.clear()
        self.console.configure(state="normal")
        self.console.delete("1.0", "end")
        self.console.configure(state="disabled")
        self.runner.start(ready)
        self._refresh_all()

    def stop(self):
        self.status.configure(text="Stopping...")
        threading.Thread(target=self.runner.stop, daemon=True).start()

    def _confirm(self, blocked, warned, ready):
        d = self._dialog("Before you render")
        txt = tk.Text(d.body, width=78, height=16, bg=TOP, fg=FG, bd=0, wrap="word", highlightthickness=0,
                      padx=4, pady=4, font=tkfont.nametofont("TkDefaultFont"))
        txt.tag_configure("h", font=self.f_bold)
        txt.tag_configure("block", foreground=BAD)
        txt.tag_configure("warn", foreground=WARN)
        if blocked:
            txt.insert("end", "These can't render until fixed, so they will be skipped:\n\n", "h")
            for j in blocked:
                txt.insert("end", os.path.basename(j["path"]) + "\n", "h")
                for l, t in j["issues"]:
                    if l == "block":
                        txt.insert("end", "   ●  " + t + "\n", "block")
                txt.insert("end", "\n")
        if warned:
            txt.insert("end", "Worth a look before you leave it running:\n\n", "h")
            for j in warned:
                txt.insert("end", os.path.basename(j["path"]) + "\n", "h")
                for l, t in j["issues"]:
                    if l == "warn":
                        txt.insert("end", "   ●  " + t + "\n", "warn")
                txt.insert("end", "\n")
        txt.configure(state="disabled")
        txt.pack(fill="both", expand=True)
        label = "Render %d project%s" % (len(ready), "" if len(ready) == 1 else "s")
        if ready:
            ttk.Button(d.buttons, text=label, style="Accent.TButton",
                       command=lambda: (d.destroy(), self._start(ready, blocked))).pack(side="right")
        ttk.Button(d.buttons, text="Go back and fix", command=d.destroy).pack(side="right", padx=8)

    def _finished(self, summary):
        self._refresh_all()
        msg = "Queue finished in %s.  %d done" % (E.fmt_duration(summary["seconds"]), summary["done"])
        if summary["failed"]:
            msg += ", %d failed (logs saved next to their renders)" % summary["failed"]
        if summary["stopped"]:
            msg = "Stopped. Render All continues from the last finished frame."
        self.status.configure(text=msg)
        if self.update_info and not self.store.settings.get("shutdown_when_done"):
            self._offer_update(self.update_info)
        if summary["stopped"] or not self.store.settings.get("shutdown_when_done"):
            return
        self._shutdown_countdown(60)

    def _shutdown_countdown(self, seconds):
        d = self._dialog("Shutting down")
        lab = ttk.Label(d.body, text="", style="Panel.TLabel", font=self.f_bold)
        lab.pack(anchor="w", pady=(0, 6))
        ttk.Label(d.body, text="The queue is finished. Cancel if you're still using the computer.",
                  style="Muted.TLabel").pack(anchor="w")
        state = {"left": seconds, "cancel": False}

        def tick():
            if state["cancel"]:
                return
            if state["left"] <= 0:
                d.destroy()
                E.shutdown_now()
                return
            lab.configure(text="Shutting down in %d seconds" % state["left"])
            state["left"] -= 1
            self.root.after(1000, tick)

        def cancel():
            state["cancel"] = True
            d.destroy()
        ttk.Button(d.buttons, text="Cancel shutdown", style="Accent.TButton", command=cancel).pack(side="right")
        tick()

    # --------------------------------------------------------------------------------- settings
    def open_settings(self):
        d = self._dialog("Settings", modal=False)
        st = self.store.settings
        ttk.Label(d.body, text="Blender versions on this computer", style="Head.TLabel").pack(anchor="w")
        ttk.Label(d.body, text="Each project renders with the Blender version it was saved in. If that version "
                               "isn't here, the closest newer one is used.", style="Muted.TLabel",
                  wraplength=560, justify="left").pack(anchor="w", pady=(2, 6))
        tv = ttk.Treeview(d.body, columns=("v", "p"), show="headings", height=5, selectmode="browse")
        tv.heading("v", text="Version", anchor="w")
        tv.heading("p", text="Location", anchor="w")
        tv.column("v", width=80, stretch=False)
        tv.column("p", width=480)
        tv.pack(fill="x")

        def fill():
            tv.delete(*tv.get_children())
            for b in st.get("blenders", []):
                tv.insert("", "end", iid=b["path"], values=(E.vstr(b["version"]),
                                                             b["path"] + ("   (added by you)" if b.get("manual") else "")))
        fill()
        row = ttk.Frame(d.body, style="Panel.TFrame")
        row.pack(fill="x", pady=(6, 12))

        def add():
            ft = [("Blender", "blender.exe")] if E.IS_WIN else []
            p = filedialog.askopenfilename(parent=d, title="Find blender.exe" if E.IS_WIN else "Find Blender",
                                           filetypes=ft + [("All files", "*")])
            if E.IS_MAC and p.endswith(".app"):
                p = os.path.join(p, "Contents", "MacOS", "Blender")
            if not p:
                return
            ver = E.blender_version_of(p)
            if not ver:
                self._toast("That doesn't look like Blender.")
                return
            st["blenders"] = [b for b in st.get("blenders", []) if E.norm_key(b["path"]) != E.norm_key(p)]
            st["blenders"].append({"path": p, "version": list(ver), "mtime": os.path.getmtime(p), "manual": True})
            st["blenders"].sort(key=lambda b: b["version"], reverse=True)
            self.store.save()
            fill()
            self._after_blenders()

        def remove():
            sel = tv.selection()
            if sel:
                st["blenders"] = [b for b in st["blenders"] if b["path"] != sel[0]]
                self.store.save()
                fill()
                self._after_blenders()

        def rescan():
            def work():
                E.scan_blenders(st)
                self.store.save()
                self.events.put(("blenders", None))
                self.root.after(0, fill)
            threading.Thread(target=work, daemon=True).start()
        ttk.Button(row, text="Add Blender...", style="Small.TButton", command=add).pack(side="left")
        ttk.Button(row, text="Remove", style="Small.TButton", command=remove).pack(side="left", padx=6)
        ttk.Button(row, text="Search again", style="Small.TButton", command=rescan).pack(side="left")

        ttk.Label(d.body, text="When something goes wrong", style="Head.TLabel").pack(anchor="w", pady=(6, 4))
        grid = ttk.Frame(d.body, style="Panel.TFrame")
        grid.pack(fill="x")
        v_retry = tk.StringVar(value=str(st.get("retries", 2)))
        v_freeze = tk.StringVar(value=str(st.get("freeze_minutes", 30)))
        ttk.Label(grid, text="Retries after a crash", style="Panel.TLabel").grid(row=0, column=0, sticky="w")
        ttk.Spinbox(grid, from_=0, to=5, width=5, textvariable=v_retry).grid(row=0, column=1, sticky="w", padx=8)
        ttk.Label(grid, text="Treat Blender as stuck after this many silent minutes",
                  style="Panel.TLabel").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Spinbox(grid, from_=5, to=600, width=5, textvariable=v_freeze).grid(row=1, column=1, sticky="w", padx=8)
        ttk.Label(grid, text="If a file is saved again after Render All", style="Panel.TLabel").grid(
            row=2, column=0, sticky="w")
        opts = [("latest", "Render the latest save"), ("skip", "Skip it and flag it")]
        cb = ttk.Combobox(grid, state="readonly", values=[n for _, n in opts], width=24, style="Dlg.TCombobox")
        cb.set(dict(opts).get(st.get("edited_files", "latest")))
        cb.grid(row=2, column=1, sticky="w", padx=8)

        if E.IS_WIN:
            ttk.Label(d.body, text="Overnight renders", style="Head.TLabel").pack(anchor="w", pady=(14, 4))
            ttk.Label(d.body, text="The app stops the computer from sleeping, but no app can block a forced "
                                   "Windows Update restart. Pause updates before a long queue. If a restart still "
                                   "happens, open Render Queue and press Render All: it continues from the last "
                                   "finished frame.", style="Muted.TLabel", wraplength=560,
                      justify="left").pack(anchor="w")
            ttk.Button(d.body, text="Open Windows Update settings", style="Small.TButton",
                       command=lambda: os.startfile("ms-settings:windowsupdate")).pack(anchor="w", pady=6)

        ttk.Label(d.body, text="Updates", style="Head.TLabel").pack(anchor="w", pady=(14, 4))
        urow = ttk.Frame(d.body, style="Panel.TFrame")
        urow.pack(fill="x")
        v_upd = tk.BooleanVar(value=st.get("check_updates", True))
        ttk.Checkbutton(urow, text="Check for updates when the app opens", variable=v_upd,
                        style="Bar.TCheckbutton").pack(side="left")
        ttk.Button(urow, text="Check now", style="Small.TButton",
                   command=lambda: self.check_updates(silent=False)).pack(side="left", padx=10)

        ttk.Label(d.body, text="Render Queue %s  ·  %s  ·  %s" % (E.APP_VERSION, E.CREDIT, E.system_name()),
                  style="Muted.TLabel").pack(anchor="w", pady=(14, 0))

        def save():
            try:
                st["retries"] = max(0, min(5, int(v_retry.get())))
                st["freeze_minutes"] = max(5, min(600, int(v_freeze.get())))
            except ValueError:
                pass
            st["edited_files"] = opts[cb.current()][0] if cb.current() >= 0 else "latest"
            st["check_updates"] = bool(v_upd.get())
            self.store.save()
            d.destroy()
        ttk.Button(d.buttons, text="Done", style="Accent.TButton", command=save).pack(side="right")

    # ----------------------------------------------------------------------------------- updates
    def check_updates(self, silent=True):
        def work():
            try:
                info = U.check()
                self.events.put(("update_found", info) if info else ("update_none", silent))
            except Exception as exc:
                self.events.put(("update_error", (silent, str(exc))))
        threading.Thread(target=work, daemon=True).start()

    def _offer_update(self, info):
        self.update_info = info
        if self.updating:
            return
        note = ""
        for line in (info.get("notes") or "").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            line = line.lstrip("*-• ").strip()
            if line and not line.lower().startswith(("what's changed", "full changelog", "**full changelog")):
                note = "  " + line
                break
        if info["automatic"]:
            self._banner("Render Queue %s is ready.%s" % (info["version"], note), "Update now",
                         self.install_update, ACCENT)
        else:
            self._banner("Render Queue %s is available.%s" % (info["version"], note), "Download",
                         lambda: __import__("webbrowser").open(info["page"]), ACCENT)

    def install_update(self):
        info = self.update_info
        if not info or self.updating:
            return
        if self.runner.running:
            self._banner("The update will be ready to install when this queue finishes. Updating now would stop "
                         "the render.", None, None, ACCENT)
            return
        ready = getattr(self, "update_path", None)
        if ready and os.path.exists(ready):
            self._restart_into_update(ready)
            return
        self.updating = True
        self._banner("Downloading Render Queue %s..." % info["version"], None, None, ACCENT)

        def work():
            try:
                path = U.download(info, progress=lambda g, t: self.events.put(("update_progress", (g, t))))
                self.events.put(("update_ready", path))
            except Exception as exc:
                self.events.put(("update_failed", str(exc)))
        threading.Thread(target=work, daemon=True).start()

    def _restart_into_update(self, path):
        self.update_path = path
        if self.runner.running:  # a queue was started while downloading: keep it running
            self.updating = False
            self._banner("The update is downloaded and will install after this queue.", None, None, ACCENT)
            return
        try:
            self.store.save()
            U.start_install(path)
        except Exception as exc:
            self.updating = False
            self._banner("The update couldn't start: %s" % exc, "Try again", self.install_update, WARN)
            return
        self.root.destroy()

    def _after_blenders(self):
        for j in self.store.jobs:
            if j["status"] not in LIVE and (not j.get("report") or
                                            (j["report"].get("_exe") != E.resolve_blender(j, self.store.settings)[0])):
                self._queue_inspect(j)
        self._refresh_all()
        self._load_editor()

    # ----------------------------------------------------------------------------------- helpers
    def _dialog(self, title, modal=True):
        d = tk.Toplevel(self.root, bg=TOP)
        d.title(title)
        d.transient(self.root)
        d.configure(padx=18, pady=16)
        ttk.Label(d, text=title, style="Panel.TLabel", font=self.f_title).pack(anchor="w", pady=(0, 10))
        d.body = ttk.Frame(d, style="Panel.TFrame")
        d.body.pack(fill="both", expand=True)
        d.buttons = ttk.Frame(d, style="Panel.TFrame")
        d.buttons.pack(fill="x", pady=(14, 0))
        d.update_idletasks()
        x = self.root.winfo_rootx() + 120
        y = self.root.winfo_rooty() + 90
        d.geometry("+%d+%d" % (x, y))
        if modal:
            d.grab_set()
        return d

    def _banner(self, text, action, cmd, color):
        for w in self.banner.winfo_children():
            w.destroy()
        tk.Frame(self.banner, bg=color, width=4).pack(side="left", fill="y")
        self.banner_text = tk.Label(self.banner, text=text, bg=TOP, fg=FG, padx=12, pady=8, anchor="w",
                                    justify="left")
        self.banner_text.pack(side="left", fill="x", expand=True)
        if action:
            ttk.Button(self.banner, text=action, style="Accent.TButton", command=cmd).pack(side="right", padx=10)
        close = tk.Label(self.banner, text="✕", bg=TOP, fg=MUTED, padx=10, cursor="hand2")
        close.pack(side="right")
        close.bind("<Button-1>", lambda e: self._hide_banner())
        self.banner.pack(fill="x", padx=2, pady=(2, 0), before=self.body)

    def _hide_banner(self):
        self.banner.pack_forget()

    def _toast(self, text):
        self.status.configure(text=text)

    def _console(self, line):
        c = self.console
        c.configure(state="normal")
        tag = "err" if ("Error" in line or "error" in line.split(":")[0]) else ("warn" if "Warning" in line else None)
        c.insert("end", line + "\n", tag)
        if int(c.index("end-1c").split(".")[0]) > 600:
            c.delete("1.0", "100.0")
        c.see("end")
        c.configure(state="disabled")

    def _pump(self):
        try:
            seen = set()
            for _ in range(400):
                kind, data = self.events.get_nowait()
                if kind == "job":
                    if data["id"] not in seen:
                        seen.add(data["id"])
                        self._refresh_job(data)
                elif kind == "line":
                    self._console(data[1])
                elif kind == "done":
                    self._finished(data)
                elif kind == "inspected":
                    E.check_jobs(self.store.jobs, self.store.settings)
                    self.store.save()
                    for j in self.store.jobs:
                        self._refresh_job(j)
                    if self.selected is data:
                        self._load_editor()
                    if self.pending_render and not self.inspecting:
                        self.pending_render = False
                        self.render_all()
                elif kind == "est_progress":
                    self._refresh_job(data)
                elif kind == "update_found":
                    self._offer_update(data)
                elif kind == "update_none":
                    if not data:
                        self._toast("You're on the latest version (%s)." % E.APP_VERSION)
                elif kind == "update_error":
                    if not data[0]:
                        self._toast("Couldn't check for updates: %s" % data[1])
                elif kind == "update_progress":
                    got, total = data
                    if getattr(self, "banner_text", None):
                        pct = " %d%%" % (got * 100 // total) if total else ""
                        self.banner_text.configure(text="Downloading Render Queue %s...%s"
                                                   % (self.update_info["version"], pct))
                elif kind == "update_ready":
                    self._restart_into_update(data)
                elif kind == "update_failed":
                    self.updating = False
                    self._banner("The update wasn't installed: %s Your current version is untouched." % data,
                                 "Try again", self.install_update, WARN)
                elif kind == "blenders":
                    if not self.store.settings.get("blenders"):
                        self._banner("Blender wasn't found on this computer. Add it in Settings.", "Open Settings",
                                     self.open_settings, BAD)
                    self._after_blenders()
        except queue.Empty:
            pass
        self.root.after(150, self._pump)

    def _on_close(self):
        self._cancel_estimates()  # never leave a test frame running in the background
        if not self.runner.running:
            self.root.destroy()
            return
        d = self._dialog("Stop rendering?")
        ttk.Label(d.body, text="Closing stops the current render. Next time, Render All continues from the last "
                               "finished frame.", style="Panel.TLabel", wraplength=420,
                  justify="left").pack(anchor="w")

        def close():
            d.destroy()
            self.status.configure(text="Stopping...")
            self.root.update()
            self.runner.stop()
            for j in self.store.jobs:
                if j["status"] == "Waiting":
                    j["status"] = "Queued"
            self.store.save()
            self.root.destroy()
        ttk.Button(d.buttons, text="Stop and close", style="Stop.TButton", command=close).pack(side="right")
        ttk.Button(d.buttons, text="Keep rendering", command=d.destroy).pack(side="right", padx=8)

    def run(self):
        if len(sys.argv) > 1:
            self._add([a for a in sys.argv[1:] if a.lower().endswith(".blend")])
        self.root.mainloop()


if __name__ == "__main__":
    if "--apply-update" in sys.argv:  # this is the new version putting itself in place
        U.apply_update(sys.argv)
        sys.exit(0)
    App().run()
