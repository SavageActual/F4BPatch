"""F4BPatch desktop UI (tkinter, ships inside F4BPatch.exe)."""
from __future__ import annotations

import os
import queue
import shutil
import subprocess
import sys
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from . import __version__, mo2
from .driver import Converter, default_cache, find_game_exe, run
from .options import CONFLICT_POLICIES, Options, load_settings, save_settings

PAD = {"padx": 8, "pady": 3}
CONVERTERS = {"native": "Built-in (reads Fallout4.exe) — recommended", "hkxpack": "HKXPack (external, needs Java)"}


def friendly(where: str) -> str:
    """'ROOT>hkbBehaviorGraph:X>...>hkbClipGenerator:IdleClip.playbackSpeed'
    -> 'RootSM › Idle › IdleClip.playbackSpeed'"""
    if not where.startswith("ROOT"):
        return where
    parts = where.split(">")[1:] or [where]
    names = [p.split(":", 1)[1] if ":" in p else p for p in parts]
    return " › ".join(names[-3:])


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"F4BPatch {__version__} — Fallout 4 Behaviour Merger")
        self.geometry("1100x760")
        self.minsize(900, 700)
        style = ttk.Style(self)
        for theme in ("vista", "clam"):
            if theme in style.theme_names():
                style.theme_use(theme)
                break
        style.configure("Head.TLabel", font=("Segoe UI", 13, "bold"))
        style.configure("Hint.TLabel", foreground="#666")
        style.configure("Accent.TButton", font=("Segoe UI", 10, "bold"))
        style.configure("Side.TButton", padding=(6, 1))

        s = load_settings()
        self.opts = Options.from_dict(s.get("options"))
        self.mods = s.get("mods", [])           # [{name, path, enabled, files}]
        self.v_vanilla = tk.StringVar(value=s.get("vanilla", ""))
        self.v_output = tk.StringVar(value=s.get("output", ""))
        self.conflicts = []
        self.reviewed = False
        self.queue = queue.Queue()
        self.cancel = threading.Event()
        self.worker = None

        self._build()
        self._load_opts_into_vars()
        self._refresh_mods()
        self.protocol("WM_DELETE_WINDOW", self._close)
        self.after(100, self._poll)

    # ------------------------------------------------------------------ layout
    def _build(self):
        head = ttk.Frame(self)
        head.pack(fill="x", padx=12, pady=(10, 0))
        ttk.Label(head, text="Fallout 4 Behaviour Merger", style="Head.TLabel").pack(side="left")
        ttk.Label(head, text="Merges behaviour graphs (.hkx) edited by several mods into one.",
                  style="Hint.TLabel").pack(side="left", padx=12)

        self._bar = ttk.Frame(self)
        self._bar.pack(side="bottom", fill="x", padx=12, pady=(0, 10))
        self.nb = ttk.Notebook(self)
        self.nb.pack(fill="both", expand=True, padx=12, pady=8)
        self.tab_setup, self.tab_opts = ttk.Frame(self.nb), ttk.Frame(self.nb)
        self.tab_conf, self.tab_log = ttk.Frame(self.nb), ttk.Frame(self.nb)
        for t, name in ((self.tab_setup, "  1. Setup  "), (self.tab_opts, "  2. Options  "),
                        (self.tab_conf, "  3. Conflicts  "), (self.tab_log, "  4. Log  ")):
            self.nb.add(t, text=name)
        self._build_setup()
        self._build_options()
        self._build_conflicts()
        self._build_log()

        bar = self._bar
        self.b_open = ttk.Button(bar, text="Open output", command=self._open_output)
        self.b_cancel = ttk.Button(bar, text="Cancel", command=self.cancel.set,
                                   state="disabled")
        self.b_build = ttk.Button(bar, text="Build merged behaviours", style="Accent.TButton",
                                  command=lambda: self._start(dry_run=False))
        self.b_analyse = ttk.Button(bar, text="Analyse (dry run)",
                                    command=lambda: self._start(dry_run=True))
        for b in (self.b_open, self.b_cancel, self.b_build, self.b_analyse):
            b.pack(side="right", padx=(4, 0))
        self.progress = ttk.Progressbar(bar, mode="determinate", length=220)
        self.progress.pack(side="left")
        self.v_status = tk.StringVar(value="Ready.")
        ttk.Label(bar, textvariable=self.v_status).pack(side="left", padx=10, fill="x",
                                                        expand=True)

    def _path_row(self, parent, row, label, var, browse, hint=None):
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", **PAD)
        ttk.Entry(parent, textvariable=var).grid(row=row, column=1, sticky="ew", **PAD)
        ttk.Button(parent, text="Browse…", command=browse).grid(row=row, column=2, **PAD)
        if hint:
            ttk.Label(parent, text=hint, style="Hint.TLabel").grid(
                row=row + 1, column=1, columnspan=2, sticky="w", padx=8)

    def _build_setup(self):
        f = self.tab_setup
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)

        src = ttk.LabelFrame(f, text="Vanilla behaviours")
        src.grid(row=0, column=0, sticky="ew", padx=8, pady=6)
        src.columnconfigure(1, weight=1)
        self._path_row(src, 0, "Game Data folder\nor extracted folder", self.v_vanilla,
                       lambda: self._browse_dir(self.v_vanilla),
                       "Point at Fallout 4\\Data and vanilla graphs are read straight from "
                       "the game archives (cached), or at a folder of extracted vanilla files.")

        mods = ttk.LabelFrame(f, text="Behaviour mods (load order, top first) — all are "
                                      "combined; order only breaks a tie on a clashing value")
        mods.grid(row=1, column=0, sticky="nsew", padx=8, pady=6)
        mods.columnconfigure(0, weight=1)
        mods.rowconfigure(0, weight=1)
        cols = ("on", "name", "files", "path")
        self.tree = ttk.Treeview(mods, columns=cols, show="headings", selectmode="extended",
                                 height=3)
        for c, t, w in (("on", "Use", 50), ("name", "Mod", 260), ("files", "Graphs", 70),
                        ("path", "Meshes folder", 480)):
            self.tree.heading(c, text=t)
            self.tree.column(c, width=w, stretch=c == "path",
                             anchor="center" if c in ("on", "files") else "w")
        self.tree.grid(row=0, column=0, sticky="nsew", padx=(8, 0), pady=6)
        sb = ttk.Scrollbar(mods, orient="vertical", command=self.tree.yview)
        sb.grid(row=0, column=1, sticky="ns", pady=6)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.bind("<Double-1>", lambda e: self._toggle())
        btns = ttk.Frame(mods)
        btns.grid(row=0, column=2, sticky="n", padx=8, pady=6)
        for text, cmd in (("Add mod folder…", self._add_mod),
                          ("Import MO2 profile…", self._import_mo2),
                          ("Move up", lambda: self._move(-1)),
                          ("Move down", lambda: self._move(1)),
                          ("Enable / disable", self._toggle),
                          ("Remove", self._remove),
                          ("Clear list", self._clear)):
            if text is None:
                ttk.Separator(btns).pack(fill="x", pady=3)
            else:
                ttk.Button(btns, text=text, command=cmd, width=20,
                           style="Side.TButton").pack(pady=1)

        out = ttk.LabelFrame(f, text="Output and tools")
        out.grid(row=2, column=0, sticky="ew", padx=8, pady=6)
        out.columnconfigure(1, weight=1)
        self._path_row(out, 0, "Output Meshes folder", self.v_output,
                       lambda: self._browse_dir(self.v_output),
                       "Use a Meshes folder inside a mod that loads after all behaviour mods, "
                       "e.g. MO2\\mods\\Behaviour Merge\\Meshes")
        self.v_game = tk.StringVar()
        self.v_hkxpack = tk.StringVar()
        self.v_java = tk.StringVar()
        self._path_row(out, 2, "Fallout 4 game folder", self.v_game,
                       lambda: self._browse_dir(self.v_game),
                       "The built-in .hkx converter reads Havok class layouts from Fallout4.exe "
                       "(read only). Filled in from the Data folder automatically.")
        self._path_row(out, 4, "HKXPack jar (optional)", self.v_hkxpack, self._browse_jar)
        ttk.Label(out, text="Java (HKXPack only)").grid(row=5, column=0, sticky="w", **PAD)
        jf = ttk.Frame(out)
        jf.grid(row=5, column=1, columnspan=2, sticky="ew")
        ttk.Entry(jf, textvariable=self.v_java, width=30).pack(side="left", padx=8, pady=4)
        ttk.Button(jf, text="Test tools", command=self._test_tools).pack(side="left")
        ttk.Label(jf, text="HKXPack is only needed if you pick it as the converter in Options.",
                  style="Hint.TLabel").pack(side="left", padx=8)
        self.v_vanilla.trace_add("write", lambda *_: self._guess_game())

    def _build_options(self):
        f = self.tab_opts
        f.columnconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)
        self.ov = {}

        c = ttk.LabelFrame(f, text="True clashes only: two mods set one field to different values")
        c.grid(row=0, column=0, columnspan=2, sticky="ew", padx=8, pady=6)
        self.v_policy = tk.StringVar()
        cb = ttk.Combobox(c, textvariable=self.v_policy, state="readonly", width=40,
                          values=list(CONFLICT_POLICIES.values()))
        cb.grid(row=0, column=0, sticky="w", **PAD)
        ttk.Label(c, style="Hint.TLabel", wraplength=560, justify="left", text=(
            "Everything else is combined: every mod's states, transitions, events, variables "
            "and bindings, and edits to different fields of the same node (even single flag "
            "bits). Only one field given two different values needs a tiebreak."
        )).grid(row=0, column=1, sticky="w", **PAD)

        def checks(frame, items):
            for i, (key, text, hint) in enumerate(items):
                v = tk.BooleanVar()
                self.ov[key] = v
                ttk.Checkbutton(frame, text=text, variable=v).grid(row=2 * i, column=0,
                                                                   sticky="w", **PAD)
                ttk.Label(frame, text=hint, style="Hint.TLabel", wraplength=420,
                          justify="left").grid(row=2 * i + 1, column=0, sticky="w",
                                               padx=30, pady=(0, 4))

        m = ttk.LabelFrame(f, text="Merging")
        m.grid(row=1, column=0, sticky="nsew", padx=8, pady=6)
        checks(m, [
            ("only_conflicting", "Only merge graphs touched by two or more mods",
             "Single-mod graphs already work as-is."),
            ("detect_moves", "Detect nodes a mod moved",
             "Moved nodes still receive other mods' edits."),
            ("honour_reorder", "Apply list re-ordering",
             "Keep a mod's new order; other additions stay."),
            ("prune_removed", "Remove events/variables a mod deleted",
             "Only when nothing in the merged graph still uses them."),
        ])
        o = ttk.LabelFrame(f, text="Output")
        o.grid(row=1, column=1, sticky="nsew", padx=8, pady=6)
        self.v_format = tk.StringVar()
        fr = ttk.Frame(o)
        fr.grid(row=0, column=0, sticky="w", **PAD)
        ttk.Label(fr, text="Write as").pack(side="left")
        ttk.Radiobutton(fr, text=".hkx (game-ready)", value="hkx",
                        variable=self.v_format).pack(side="left", padx=6)
        ttk.Radiobutton(fr, text=".xml", value="xml", variable=self.v_format).pack(side="left")
        inner = ttk.Frame(o)
        inner.grid(row=1, column=0, sticky="w")
        checks(inner, [
            ("write_report", "Write report files",
             "f4bpatch_report.txt / .json in the output folder."),
            ("export_patches", "Export each mod's changes as patch files",
             ".f4bpatch.json files under _patches\\."),
            ("keep_xml", "Keep merged .xml next to each .hkx", "Handy for debugging."),
        ])

        a = ttk.LabelFrame(f, text="Advanced")
        a.grid(row=2, column=0, columnspan=2, sticky="ew", padx=8, pady=6)
        a.columnconfigure(1, weight=1)
        self.v_conv = tk.StringVar()
        ttk.Label(a, text=".hkx converter").grid(row=0, column=0, sticky="w", **PAD)
        ttk.Combobox(a, textvariable=self.v_conv, state="readonly", width=46,
                     values=list(CONVERTERS.values())).grid(row=0, column=1, sticky="ew", **PAD)
        ttk.Label(a, text="built-in needs no Java; HKXPack is the external tool",
                  style="Hint.TLabel").grid(row=0, column=2, sticky="w", **PAD)
        self.v_evf, self.v_varf = tk.StringVar(), tk.StringVar()
        self.v_filter, self.v_cache = tk.StringVar(), tk.StringVar()
        rows = (("Extra event-index fields", self.v_evf,
                 "comma-separated; fields ending in EventId/EventIndex are found automatically"),
                ("Extra variable-index fields", self.v_varf,
                 "comma-separated; fields ending in VariableIndex are found automatically"),
                ("Archive filter", self.v_filter,
                 "which .hkx in the BA2s count as behaviour graphs (';'-separated)"),
                ("Cache folder", self.v_cache, f"blank = {default_cache()}"))
        for i, (label, var, hint) in enumerate(rows, start=1):
            ttk.Label(a, text=label).grid(row=i, column=0, sticky="w", **PAD)
            ttk.Entry(a, textvariable=var).grid(row=i, column=1, sticky="ew", **PAD)
            ttk.Label(a, text=hint, style="Hint.TLabel").grid(row=i, column=2, sticky="w", **PAD)
        bf = ttk.Frame(a)
        bf.grid(row=len(rows) + 1, column=0, columnspan=3, sticky="w")
        ttk.Button(bf, text="Clear cache", command=self._clear_cache).pack(side="left", **PAD)
        ttk.Button(bf, text="Reset options to defaults", command=self._reset_opts).pack(side="left", **PAD)

    def _build_conflicts(self):
        f = self.tab_conf
        f.columnconfigure(0, weight=1)
        f.rowconfigure(1, weight=1)
        self.v_conf_info = tk.StringVar(value="Run Analyse to list conflicts.")
        ttk.Label(f, textvariable=self.v_conf_info).grid(row=0, column=0, sticky="w", **PAD)
        cols = ("graph", "where", "mods", "winner")
        self.ctree = ttk.Treeview(f, columns=cols, show="headings")
        for c, t, w in (("graph", "Graph", 190), ("where", "Node › field", 420),
                        ("mods", "Mods involved", 220), ("winner", "Winner", 190)):
            self.ctree.heading(c, text=t)
            self.ctree.column(c, width=w, stretch=c == "where")
        self.ctree.grid(row=1, column=0, sticky="nsew", padx=(8, 0), pady=4)
        sb = ttk.Scrollbar(f, orient="vertical", command=self.ctree.yview)
        sb.grid(row=1, column=1, sticky="ns", pady=4)
        self.ctree.configure(yscrollcommand=sb.set)
        self.ctree.bind("<<TreeviewSelect>>", lambda e: self._conf_selected())
        bot = ttk.Frame(f)
        bot.grid(row=2, column=0, columnspan=2, sticky="ew", **PAD)
        ttk.Label(bot, text="Winner for selected:").pack(side="left")
        self.v_winner = tk.StringVar()
        self.cb_winner = ttk.Combobox(bot, textvariable=self.v_winner, state="readonly",
                                      width=30)
        self.cb_winner.pack(side="left", padx=6)
        ttk.Button(bot, text="Set winner", command=self._set_winner).pack(side="left")
        ttk.Button(bot, text="Clear my choices", command=self._clear_resolutions).pack(
            side="left", padx=6)
        self.v_detail = tk.StringVar()
        ttk.Label(f, textvariable=self.v_detail, style="Hint.TLabel", wraplength=960,
                  justify="left").grid(row=3, column=0, columnspan=2, sticky="w", **PAD)

    def _build_log(self):
        f = self.tab_log
        self.log = ScrolledText(f, height=20, font=("Consolas", 9), wrap="none")
        self.log.pack(fill="both", expand=True, padx=8, pady=8)
        self.log.tag_configure("bad", foreground="#b00020")
        self.log.tag_configure("warn", foreground="#a15c00")
        self.log.tag_configure("ok", foreground="#1b6e20")
        b = ttk.Frame(f)
        b.pack(fill="x", padx=8, pady=(0, 8))
        ttk.Button(b, text="Open report", command=self._open_report).pack(side="left")
        ttk.Button(b, text="Clear log", command=lambda: self.log.delete("1.0", "end")).pack(
            side="left", padx=6)

    # ------------------------------------------------------------------ options <-> vars
    def _load_opts_into_vars(self):
        o = self.opts
        self.v_policy.set(CONFLICT_POLICIES.get(o.conflict_policy, CONFLICT_POLICIES["later"]))
        for k, v in self.ov.items():
            v.set(bool(getattr(o, k)))
        self.v_format.set(o.output_format)
        self.v_hkxpack.set(o.hkxpack)
        self.v_java.set(o.java)
        self.v_game.set(o.game_dir)
        self.v_conv.set(CONVERTERS.get(o.converter, CONVERTERS["native"]))
        self.v_evf.set(", ".join(o.extra_event_fields))
        self.v_varf.set(", ".join(o.extra_var_fields))
        self.v_filter.set(o.ba2_filter)
        self.v_cache.set(o.cache_dir)

    def _vars_into_opts(self):
        o = self.opts
        rev = {v: k for k, v in CONFLICT_POLICIES.items()}
        o.conflict_policy = rev.get(self.v_policy.get(), "later")
        for k, v in self.ov.items():
            setattr(o, k, bool(v.get()))
        o.output_format = self.v_format.get() or "hkx"
        o.hkxpack, o.java = self.v_hkxpack.get().strip(), self.v_java.get().strip() or "java"
        o.game_dir = self.v_game.get().strip()
        o.converter = {v: k for k, v in CONVERTERS.items()}.get(self.v_conv.get(), "native")
        split = lambda s: [x.strip() for x in s.split(",") if x.strip()]  # noqa: E731
        o.extra_event_fields, o.extra_var_fields = split(self.v_evf.get()), split(self.v_varf.get())
        o.ba2_filter = self.v_filter.get().strip() or Options().ba2_filter
        o.cache_dir = self.v_cache.get().strip()
        return o

    def _save(self):
        self._vars_into_opts()
        save_settings({"vanilla": self.v_vanilla.get(), "output": self.v_output.get(),
                       "mods": self.mods, "options": self.opts.to_dict()})

    def _reset_opts(self):
        keep = (self.opts.hkxpack, self.opts.java, self.opts.resolutions)
        self.opts = Options(hkxpack=keep[0], java=keep[1], resolutions=keep[2])
        self._load_opts_into_vars()

    # ------------------------------------------------------------------ mod list
    def _refresh_mods(self, select=None):
        self.tree.delete(*self.tree.get_children())
        for i, m in enumerate(self.mods):
            self.tree.insert("", "end", iid=str(i), values=(
                "✔" if m.get("enabled", True) else "—", m["name"], m.get("files", "?"),
                m["path"]))
        if select is not None:
            self.tree.selection_set([str(i) for i in select])

    def _sel(self):
        return sorted(int(i) for i in self.tree.selection())

    def _add_mod(self):
        d = filedialog.askdirectory(title="Choose a mod folder (or its Meshes folder)")
        if not d:
            return
        p = Path(d)
        meshes = p if p.name.lower() == "meshes" else (mo2.find_meshes(p) or p)
        name = meshes.parent.name if meshes.name.lower() == "meshes" else p.name
        n = mo2.has_behaviours(meshes)
        if not n and not messagebox.askyesno(
                "No behaviour files", f"No behaviour graphs were found in\n{meshes}\n\nAdd it anyway?"):
            return
        self.mods.append({"name": name, "path": str(meshes), "enabled": True, "files": n})
        self._refresh_mods([len(self.mods) - 1])

    def _import_mo2(self):
        d = filedialog.askdirectory(title="Choose your Mod Organizer 2 instance folder "
                                          "(the one with mods\\ and profiles\\)")
        if not d:
            return
        inst = Path(d)
        profiles = mo2.list_profiles(inst)
        if not profiles:
            messagebox.showerror("Mod Organizer 2", f"No profiles found under {inst}.")
            return
        prof = profiles[0] if len(profiles) == 1 else self._pick("MO2 profile",
                                                                  "Import which profile?",
                                                                  profiles)
        if not prof:
            return
        out_mod = Path(self.v_output.get()).parent.name if self.v_output.get() else ""
        found = mo2.load_profile(inst, prof, exclude=[out_mod] if out_mod else [])
        if not found:
            messagebox.showinfo("Mod Organizer 2", "No enabled mods with behaviour files.")
            return
        if self.mods and messagebox.askyesno("Mod Organizer 2",
                                             "Replace the current mod list?"):
            self.mods = []
        self.mods += [{"name": n, "path": str(p), "enabled": True, "files": c}
                      for n, p, c in found]
        if not self.v_output.get():
            self.v_output.set(str(inst / "mods" / "Behaviour Merge" / "Meshes"))
        self._refresh_mods()
        self._log(f"Imported {len(found)} behaviour mods from MO2 profile '{prof}'.")

    def _pick(self, title, prompt, values):
        win = tk.Toplevel(self)
        win.title(title)
        win.transient(self)
        win.grab_set()
        ttk.Label(win, text=prompt).pack(padx=12, pady=(12, 4))
        v = tk.StringVar(value=values[0])
        ttk.Combobox(win, textvariable=v, values=values, state="readonly",
                     width=40).pack(padx=12, pady=4)
        res = {}
        bf = ttk.Frame(win)
        bf.pack(pady=10)
        ttk.Button(bf, text="OK", command=lambda: (res.setdefault("v", v.get()),
                                                   win.destroy())).pack(side="left", padx=4)
        ttk.Button(bf, text="Cancel", command=win.destroy).pack(side="left")
        self.wait_window(win)
        return res.get("v")

    def _move(self, d):
        sel = self._sel()
        if not sel or (d < 0 and sel[0] == 0) or (d > 0 and sel[-1] == len(self.mods) - 1):
            return
        for i in (sel if d < 0 else reversed(sel)):
            self.mods[i], self.mods[i + d] = self.mods[i + d], self.mods[i]
        self._refresh_mods([i + d for i in sel])

    def _toggle(self):
        sel = self._sel()
        for i in sel:
            self.mods[i]["enabled"] = not self.mods[i].get("enabled", True)
        self._refresh_mods(sel)

    def _remove(self):
        for i in reversed(self._sel()):
            del self.mods[i]
        self._refresh_mods()

    def _clear(self):
        if self.mods and messagebox.askyesno("Clear", "Remove every mod from the list?"):
            self.mods = []
            self._refresh_mods()

    # ------------------------------------------------------------------ misc actions
    def _browse_dir(self, var):
        d = filedialog.askdirectory(initialdir=var.get() or None)
        if d:
            var.set(os.path.normpath(d))

    def _browse_jar(self):
        f = filedialog.askopenfilename(title="hkxpack-cli.jar",
                                       filetypes=[("Java archive", "*.jar"), ("All", "*.*")])
        if f:
            self.v_hkxpack.set(os.path.normpath(f))

    def _guess_game(self):
        if self.v_game.get().strip():
            return
        exe = find_game_exe(self.v_vanilla.get().strip())
        if exe:
            self.v_game.set(str(exe.parent))

    def _test_tools(self):
        self._vars_into_opts()
        lines = []
        exe = find_game_exe(self.opts.game_dir, self.v_vanilla.get().strip())
        if exe:
            try:
                self.config(cursor="watch")
                self.update()
                conv = Converter(self.opts, game_hint=self.v_vanilla.get().strip())
                db = conv.db
                lines.append(f"Built-in converter: ready — {len(db.classes)} classes and "
                             f"{len(db.structs)} structs read from {exe.name}")
            except Exception as e:  # report, don't crash
                lines.append(f"Built-in converter: FAILED — {e}")
            finally:
                self.config(cursor="")
        else:
            lines.append("Built-in converter: game folder not set (needs Fallout4.exe)")
        jar = self.v_hkxpack.get().strip()
        if jar:
            java = self.v_java.get().strip() or "java"
            try:
                r = subprocess.run([java, "-version"], capture_output=True, text=True, timeout=20,
                                   creationflags=0x08000000 if os.name == "nt" else 0)
                jv = (r.stderr or r.stdout).strip().splitlines()[0]
                lines.append(f"HKXPack: {'found' if Path(jar).is_file() else 'jar not found'}; Java: {jv}")
            except (OSError, subprocess.SubprocessError, IndexError) as e:
                lines.append(f"HKXPack: Java could not be started ({e})")
        else:
            lines.append("HKXPack: not set (optional)")
        messagebox.showinfo("Tools", "\n".join(lines))

    def _clear_cache(self):
        c = Path(self.v_cache.get().strip()) if self.v_cache.get().strip() else default_cache()
        if c.exists() and messagebox.askyesno("Clear cache", f"Delete {c}?"):
            shutil.rmtree(c, ignore_errors=True)
            self._log(f"Cache cleared: {c}")

    def _open_path(self, p: Path):
        if not p.exists():
            messagebox.showinfo("Open", f"{p} does not exist yet.")
            return
        if os.name == "nt":
            os.startfile(p)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["xdg-open", str(p)])

    def _open_output(self):
        if self.v_output.get():
            self._open_path(Path(self.v_output.get()))

    def _open_report(self):
        if self.v_output.get():
            self._open_path(Path(self.v_output.get()) / "f4bpatch_report.txt")

    # ------------------------------------------------------------------ conflicts tab
    def _show_conflicts(self):
        self.ctree.delete(*self.ctree.get_children())
        res = self.opts.resolutions
        for n, c in enumerate(self.conflicts):
            key = f"{c['graph']}::{c['where']}"
            win = res.get(key, c["winner"])
            mark = " (your choice)" if key in res else ""
            self.ctree.insert("", "end", iid=str(n), values=(
                Path(c["graph"]).name, friendly(c["where"]), ", ".join(c["mods"]), win + mark))
        n = len(self.conflicts)
        chosen = sum(f"{c['graph']}::{c['where']}" in res for c in self.conflicts)
        self.v_conf_info.set(f"{n} conflict(s); {chosen} decided by you, the rest by the "
                             f"conflict policy." if n else "No conflicts. 🎉")

    def _conf_selected(self):
        sel = self.ctree.selection()
        if not sel:
            return
        c = self.conflicts[int(sel[0])]
        self.cb_winner["values"] = c["mods"]
        self.v_winner.set(self.opts.resolutions.get(f"{c['graph']}::{c['where']}",
                                                    c["winner"]))
        vals = "    ".join(f"{m} = {c['values'].get(m, '?')[:80]}" for m in c["mods"])
        self.v_detail.set(f"{c['graph']}  ·  {friendly(c['where'])}\n{vals}")

    def _set_winner(self):
        w = self.v_winner.get()
        for i in self.ctree.selection():
            c = self.conflicts[int(i)]
            if w in c["mods"]:
                self.opts.resolutions[f"{c['graph']}::{c['where']}"] = w
        self._show_conflicts()

    def _clear_resolutions(self):
        self.opts.resolutions.clear()
        self._show_conflicts()

    # ------------------------------------------------------------------ running
    def _validate(self, dry_run):
        errs = []
        if not self.v_vanilla.get() or not Path(self.v_vanilla.get()).is_dir():
            errs.append("Choose the vanilla source folder (Setup tab).")
        if not [m for m in self.mods if m.get("enabled", True)]:
            errs.append("Add at least one behaviour mod.")
        if not dry_run and not self.v_output.get():
            errs.append("Choose an output folder.")
        if self.opts.converter == "native" and not find_game_exe(self.opts.game_dir,
                                                                 self.v_vanilla.get()):
            errs.append("Set the Fallout 4 game folder (Setup) — the built-in converter reads "
                        "Fallout4.exe. Or choose HKXPack as the converter in Options.")
        elif self.opts.converter == "hkxpack" and not self.opts.hkxpack:
            errs.append("Set the HKXPack jar (Setup), or use the built-in converter.")
        if errs:
            messagebox.showwarning("Not ready", "\n".join(errs))
        return not errs

    def _start(self, dry_run):
        if self.worker and self.worker.is_alive():
            return
        self._vars_into_opts()
        if not self._validate(dry_run):
            return
        if not dry_run and self.opts.conflict_policy == "ask" and not self.reviewed:
            dry_run, self._then_review = True, True
        else:
            self._then_review = False
        self._save()
        self.cancel.clear()
        self._busy(True)
        self.nb.select(self.tab_log)
        mods = [(m["name"], Path(m["path"])) for m in self.mods if m.get("enabled", True)]
        opts = Options.from_dict(self.opts.to_dict())
        args = (Path(self.v_vanilla.get()), mods,
                Path(self.v_output.get() or "."), opts, dry_run)
        self._log(("Analysing" if dry_run else "Building") + f" {len(mods)} mods…", "ok")
        self.worker = threading.Thread(target=self._work, args=args, daemon=True)
        self.worker.start()

    def _work(self, vanilla, mods, out, opts, dry_run):
        q = self.queue
        try:
            reps = run(vanilla, mods, out, opts, dry_run,
                       log=lambda s: q.put(("log", s)),
                       progress=lambda i, n, g: q.put(("progress", (i, n, g))),
                       cancel=self.cancel.is_set)
            q.put(("done", (dry_run, reps)))
        except Exception as e:  # surface anything unexpected in the UI
            q.put(("error", f"{type(e).__name__}: {e}"))

    def _poll(self):
        try:
            while True:
                kind, data = self.queue.get_nowait()
                if kind == "log":
                    tag = ("bad" if data.startswith(("FAILED", "CONFLICT")) else
                           "warn" if data.startswith(("resolved", "skipped")) else
                           "ok" if data.startswith("ok ") else None)
                    self._log(data, tag)
                elif kind == "progress":
                    i, n, g = data
                    self.progress["maximum"] = max(n, 1)
                    self.progress["value"] = i
                    self.v_status.set(f"{i}/{n}  {g}" if g else f"{i}/{n}")
                elif kind == "done":
                    self._finished(*data)
                elif kind == "error":
                    self._busy(False)
                    self._log(data, "bad")
                    messagebox.showerror("F4BPatch", data)
        except queue.Empty:
            pass
        self.after(100, self._poll)

    def _finished(self, dry_run, reps):
        self._busy(False)
        self.conflicts = [c for r in reps for c in r.get("conflicts", [])]
        failed = [r for r in reps if r.get("error")]
        self._show_conflicts()
        n_out = sum(1 for r in reps if r.get("output"))
        msg = (f"{len(reps)} graph(s) analysed, {len(self.conflicts)} conflict(s), "
               f"{len(failed)} failed." if dry_run else
               f"{n_out} merged graph(s) written, {len(self.conflicts)} conflict(s), "
               f"{len(failed)} failed.")
        self.v_status.set(msg)
        self._log(msg, "bad" if failed else "ok")
        if self._then_review:
            self.reviewed = True
            self.nb.select(self.tab_conf)
            messagebox.showinfo("Review conflicts", "Choose a winner for any conflict you "
                                "want to decide yourself, then click Build again.\n"
                                "Undecided conflicts go to the later mod.")
        elif dry_run and self.conflicts:
            self.nb.select(self.tab_conf)
        if not dry_run:
            self.reviewed = False

    def _busy(self, on):
        for b in (self.b_build, self.b_analyse):
            b.configure(state="disabled" if on else "normal")
        self.b_cancel.configure(state="normal" if on else "disabled")
        if on:
            self.progress["value"] = 0

    def _log(self, text, tag=None):
        self.log.insert("end", text + "\n", tag or ())
        self.log.see("end")

    def _close(self):
        try:
            self._save()
        finally:
            self.destroy()


def main():
    if sys.platform == "win32":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except (AttributeError, OSError):
            pass
    App().mainloop()


if __name__ == "__main__":
    main()
