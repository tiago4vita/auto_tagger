"""Window for Auto Tagger: drop a folder, pick options, watch the batch run."""

from __future__ import annotations

import ctypes
import queue
import sys
import threading
import tkinter as tk
import tkinter.font as tkfont
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import auto_tagger
import rhythm_presets

BG = "#101318"
SURFACE = "#181d27"
SURFACE_2 = "#212836"
BORDER = "#31384a"
TEXT = "#edf1f7"
MUTED = "#93a0b5"
ACCENT = "#ff8a3d"
ACCENT_ACTIVE = "#ffb080"
OK = "#3ecf8e"
PREVIEW = "#8eb6ff"
WARN = "#e7c15a"
ERROR = "#ff6b6b"
SELECT = "#2c3548"

# Cooler colors sit at the low end of each list, hotter colors at the high end.
VIBE_COLOR = {
    "chill": "#7eb6ff",
    "release": "#8eb6ff",
    "hypnotic": "#c4b5fd",
    "dark": "#a78bfa",
    "warm": "#ffb080",
    "peak": "#ff6b4a",
}
RHYTHM_COLOR = {
    "minimal": "#93a0b5",
    "rolling": "#6aa6ff",
    "bouncy": "#e7c15a",
    "broken": "#e7a0e0",
    "driving": "#ff8a3d",
    "percussive": "#ff5d73",
}
SECTION_COLOR = {
    "energy": "#ffb080",
    "tone": "#c4b5fd",
    "groove": "#7eb6ff",
}
WAS_WIDTH = 32
COMPARE_BG = "#1b2433"
SONG_SHADES = (
    ("#d6e4ff", "#243044"),
    ("#ffd8b8", "#32261c"),
    ("#c9f3de", "#1c3028"),
    ("#f3d0f0", "#2e2230"),
    ("#ffe7a8", "#302c18"),
    ("#ffcfcf", "#301e1e"),
)
LINK_COLORS = ("#7eb6ff", "#e7c15a", "#e7a0e0", "#3ecf8e", "#ff8a3d")

VIBE_HELP = (
    ("warm", "Melodic, harmonic, soulful, uplifting, high tonal warmth"),
    ("chill", "Deep, laid-back, ambient, low energy, sparse"),
    ("hypnotic", "Trippy, repetitive, mid-energy, steady drone or loop"),
    ("dark", "Tense, industrial, brooding, dull spectrum, dissonant"),
    ("peak", "High-energy, explosive, dense, loud, bright transients"),
    ("release", "Energy falling through the slice, breakdown or outro"),
)
RHYTHM_HELP = (
    ("driving", "Regular 4/4 with defined kick peaks, kicks and bass on the grid"),
    ("rolling", "Garage-like groove, heavy sub rolling under the drums"),
    ("bouncy", "Swung and funky, off-beat, wild bass that still repeats"),
    ("broken", "Amen-style peaks that leave the 4/4, energy in the high band"),
    ("minimal", "Sparse, each element a clear hit"),
    ("percussive", "Tribal, jungle-color, Brazilian funk: tropical tone in the mid band"),
)


def launch_gui(
    initial_path: Path | None = None,
    workers: int | None = None,
    dry_run: bool = True,
    overwrite: bool = False,
) -> None:
    """Open the tagger window. This call does not return until the window closes."""

    import multiprocessing

    multiprocessing.freeze_support()
    _enable_dpi()
    try:
        from tkinterdnd2 import TkinterDnD

        root = TkinterDnD.Tk()
        dnd_factory = TkinterDnD
    except Exception:
        root = tk.Tk()
        dnd_factory = None
    root.title("Auto Tagger")
    root.geometry("1100x760")
    root.minsize(880, 640)
    root.configure(bg=BG)
    app = AutoTaggerApp(
        root,
        dnd_factory=dnd_factory,
        initial_path=initial_path,
        workers=workers or auto_tagger.default_worker_count(),
        dry_run=dry_run,
        overwrite=overwrite,
    )
    app.pack(fill="both", expand=True)
    root.protocol("WM_DELETE_WINDOW", app.on_close)
    root.mainloop()


class AutoTaggerApp(tk.Frame):
    """Config on top, live results underneath, details for the selected track."""

    def __init__(
        self,
        master: tk.Misc,
        *,
        dnd_factory,
        initial_path: Path | None,
        workers: int,
        dry_run: bool,
        overwrite: bool,
    ) -> None:
        super().__init__(master, bg=BG)
        self.dnd_factory = dnd_factory
        self.font_family = _font_family(master)
        self.inputs: list[Path] = []
        self.cached_files: list[Path] = []
        self.results_by_id: dict[str, auto_tagger.TrackResult] = {}
        self.row_frames: dict[str, tk.Frame] = {}
        self.events: queue.Queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.running = False
        self.writing = False
        self.pending_autostart = False
        self._count_job: str | None = None
        self._suppress_path = False
        self._closing = False
        self.csv_path: Path | None = None
        self.log_path: Path | None = None
        self.selected_key: str | None = None
        self.compare_keys: list[str] = []
        self._hover_field: tuple[str, str] | None = None
        self.pending_results: list[auto_tagger.TrackResult] = []
        self.presets = rhythm_presets.load_presets()
        self.cal_rhythm = "driving"
        self._cal_rows: dict[str, dict[str, dict]] = {}
        self._cal_groups: dict[str, dict[str, tk.Label]] = {}
        self._save_job: str | None = None
        del dry_run, overwrite

        self.path_var = tk.StringVar()
        self.workers_var = tk.IntVar(value=max(1, workers))
        self.status_var = tk.StringVar(value="Drop a music folder to start. Subfolders are included.")
        self.progress_var = tk.DoubleVar(value=0.0)

        self._build()
        self._poll()
        if initial_path is not None:
            self.set_inputs([initial_path], autostart=False)

    def _build(self) -> None:
        self._style_tree()
        accent = tk.Frame(self, bg=ACCENT, height=3)
        accent.pack(fill="x")

        header = tk.Frame(self, bg=BG)
        header.pack(fill="x", padx=22, pady=(16, 8))
        tk.Label(
            header,
            text="Auto Tagger",
            bg=BG,
            fg=TEXT,
            font=(self.font_family, 22, "bold"),
        ).pack(side="left", anchor="w")
        worker_box = tk.Frame(header, bg=BG)
        worker_box.pack(side="right")
        tk.Label(worker_box, text="Workers", bg=BG, fg=MUTED, font=(self.font_family, 10)).pack(side="left", padx=(0, 8))
        self.worker_spin = tk.Spinbox(
            worker_box,
            from_=1,
            to=max(32, auto_tagger.default_worker_count()),
            textvariable=self.workers_var,
            width=4,
            bg=SURFACE,
            fg=TEXT,
            buttonbackground=SURFACE_2,
            insertbackground=TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            font=(self.font_family, 10),
        )
        self.worker_spin.pack(side="left")
        tk.Label(
            self,
            text="Vibe goes to Comment. Rhythm goes to Grouping and Comment 2, for Traktor Pro 4.",
            bg=BG,
            fg=MUTED,
            font=(self.font_family, 10),
            anchor="w",
        ).pack(fill="x", padx=22)

        nav = tk.Frame(self, bg=BG)
        nav.pack(fill="x", padx=22, pady=(2, 0))
        self.library_button = tk.Button(
            nav,
            text="Library",
            command=lambda: self._show_view("library"),
            bg=SURFACE_2,
            fg=TEXT,
            activebackground=SELECT,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=14,
            pady=6,
            font=(self.font_family, 10, "bold"),
            cursor="hand2",
        )
        self.library_button.pack(side="left")
        self.calibrate_button = tk.Button(
            nav,
            text="Calibrate",
            command=lambda: self._show_view("calibrate"),
            bg=BG,
            fg=MUTED,
            activebackground=SELECT,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=14,
            pady=6,
            font=(self.font_family, 10),
            cursor="hand2",
        )
        self.calibrate_button.pack(side="left", padx=(6, 0))

        self.library = tk.Frame(self, bg=BG)
        self.library.pack(fill="both", expand=True)
        self.drop = tk.Canvas(self.library, height=92, bg=SURFACE, highlightthickness=0, bd=0)
        self.drop.pack(fill="x", padx=22, pady=(12, 8))
        self.drop.bind("<Configure>", self._draw_drop)
        self.drop.bind("<Button-1>", lambda _event: self.browse())

        path_row = tk.Frame(self.library, bg=BG)
        path_row.pack(fill="x", padx=22, pady=(0, 8))
        self.path_entry = tk.Entry(
            path_row,
            textvariable=self.path_var,
            bg=SURFACE,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            font=(self.font_family, 10),
        )
        self.path_entry.pack(side="left", fill="x", expand=True, ipady=6)
        self.path_var.trace_add("write", self._on_path_edited)
        self.browse_button = self._button(path_row, "Browse", self.browse, primary=False)
        self.browse_button.pack(side="left", padx=(8, 0))
        self.help_button = self._button(path_row, "Labels", self.show_labels, primary=False)
        self.help_button.pack(side="left", padx=(8, 0))

        actions = tk.Frame(self.library, bg=BG)
        actions.pack(fill="x", padx=22, pady=(0, 8))
        self.run_button = self._button(actions, "Analyze", self.start, primary=True)
        self.run_button.pack(side="left")
        self.cancel_button = self._button(actions, "Cancel", self.cancel, primary=False)
        self.cancel_button.pack(side="left", padx=(8, 0))
        self.cancel_button.configure(state="disabled")
        self.csv_button = self._button(actions, "Open CSV", self.open_csv, primary=False)
        self.csv_button.pack(side="left", padx=(8, 0))
        self.csv_button.configure(state="disabled")
        self.log_button = self._button(actions, "Open log", self.open_log, primary=False)
        self.log_button.pack(side="left", padx=(8, 0))
        self.log_button.configure(state="disabled")

        progress_row = tk.Frame(self.library, bg=BG)
        progress_row.pack(fill="x", padx=22, pady=(0, 8))
        self.progress = ttk.Progressbar(
            progress_row,
            maximum=100,
            variable=self.progress_var,
            style="Accent.Horizontal.TProgressbar",
        )
        self.progress.pack(fill="x")

        self.detail_pane = tk.PanedWindow(
            self.library,
            orient="vertical",
            bg=BORDER,
            sashwidth=8,
            sashrelief="flat",
            sashcursor="sb_v_double_arrow",
            opaqueresize=True,
            bd=0,
            showhandle=False,
        )
        self.detail_pane.pack(fill="both", expand=True, padx=22, pady=(0, 8))
        table_wrap = tk.Frame(self.detail_pane, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        header = tk.Frame(table_wrap, bg=SURFACE_2)
        header.pack(fill="x")
        for text, width in (
            ("Track", 0),
            ("BPM", 8),
            ("Vibe", 12),
            ("Rhythm", 12),
            ("Was", WAS_WIDTH),
            ("", 12),
        ):
            label = tk.Label(
                header,
                text=text,
                bg=SURFACE_2,
                fg=MUTED,
                font=(self.font_family, 10, "bold"),
                anchor="w",
                padx=8,
                pady=6,
            )
            if width:
                label.pack(side="left")
                label.configure(width=width)
            else:
                label.pack(side="left", fill="x", expand=True)

        self.list_canvas = tk.Canvas(table_wrap, bg=SURFACE, highlightthickness=0, bd=0)
        scroll = ttk.Scrollbar(table_wrap, orient="vertical", command=self.list_canvas.yview)
        self.list_inner = tk.Frame(self.list_canvas, bg=SURFACE)
        self.list_window = self.list_canvas.create_window((0, 0), window=self.list_inner, anchor="nw")
        self.list_inner.bind("<Configure>", self._on_list_configure)
        self.list_canvas.bind("<Configure>", self._on_list_canvas_configure)
        self.list_canvas.configure(yscrollcommand=scroll.set)
        self.list_canvas.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.list_canvas.bind("<Enter>", lambda _e: self.list_canvas.bind_all("<MouseWheel>", self._on_list_wheel))
        self.list_canvas.bind("<Leave>", lambda _e: self.list_canvas.unbind_all("<MouseWheel>"))

        details_wrap = tk.Frame(self.detail_pane, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        self.details = tk.Text(
            details_wrap,
            height=8,
            bg=SURFACE,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            highlightthickness=0,
            font=("Consolas", 10),
            wrap="word",
            padx=12,
            pady=10,
        )
        details_scroll = ttk.Scrollbar(details_wrap, orient="vertical", command=self.details.yview)
        self.details.configure(yscrollcommand=details_scroll.set)
        self.details.pack(side="left", fill="both", expand=True)
        details_scroll.pack(side="right", fill="y")
        self.detail_pane.add(table_wrap, stretch="always", minsize=160, height=340)
        self.detail_pane.add(details_wrap, stretch="always", minsize=120, height=200)
        self._configure_detail_tags()
        self._set_details_plain("Select a track to see the scores and the measurements behind the labels.")
        self.details.bind("<Key>", self._readonly_key)

        footer = tk.Frame(self.library, bg=BG)
        footer.pack(fill="x", padx=22, pady=(0, 14))
        tk.Label(
            footer,
            textvariable=self.status_var,
            bg=BG,
            fg=MUTED,
            font=(self.font_family, 10),
            anchor="w",
        ).pack(fill="x")

        self._register_drop()
        if self.dnd_factory is None:
            self.status_var.set("Drag and drop is unavailable. Use Browse, then Analyze. Install tkinterdnd2 to drop folders.")
        self._build_calibrate()

    def _configure_detail_tags(self) -> None:
        mono = ("Consolas", 10)
        self.details.tag_configure("title", font=(self.font_family, 12, "bold"), foreground=TEXT)
        self.details.tag_configure("muted", font=mono, foreground=MUTED)
        self.details.tag_configure("body", font=mono, foreground=TEXT)
        self.details.tag_configure("error", font=mono, foreground=ERROR)
        for name, color in SECTION_COLOR.items():
            self.details.tag_configure(f"head_{name}", font=(self.font_family, 9, "bold"), foreground=color)
        self.details.tag_configure("head_scores", font=(self.font_family, 9, "bold"), foreground=TEXT)
        for name, color in VIBE_COLOR.items():
            self.details.tag_configure(f"vibe_{name}", font=(mono[0], 10, "bold"), foreground=color)
            self.details.tag_configure(f"vibe_dim_{name}", font=mono, foreground=color)
        for name, color in RHYTHM_COLOR.items():
            self.details.tag_configure(f"rhythm_{name}", font=(mono[0], 10, "bold"), foreground=color)
            self.details.tag_configure(f"rhythm_dim_{name}", font=mono, foreground=color)
        for index, (fg, bg) in enumerate(SONG_SHADES):
            self.details.tag_configure(f"song{index}", font=mono, foreground=fg, background=bg)

    def _style_tree(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Accent.Horizontal.TProgressbar",
            troughcolor=SURFACE_2,
            background=ACCENT,
            bordercolor=SURFACE_2,
            lightcolor=ACCENT,
            darkcolor=ACCENT,
        )

    def _button(self, parent: tk.Misc, text: str, command, *, primary: bool) -> tk.Button:
        if primary:
            bg, fg, active = ACCENT, "#1a1008", ACCENT_ACTIVE
        else:
            bg, fg, active = SURFACE_2, TEXT, "#2c3446"
        return tk.Button(
            parent,
            text=text,
            command=command,
            bg=bg,
            fg=fg,
            activebackground=active,
            activeforeground=fg,
            disabledforeground=MUTED,
            relief="flat",
            bd=0,
            padx=14,
            pady=6,
            font=(self.font_family, 10, "bold" if primary else "normal"),
            cursor="hand2",
        )

    def _on_list_configure(self, _event=None) -> None:
        self.list_canvas.configure(scrollregion=self.list_canvas.bbox("all"))

    def _on_list_canvas_configure(self, event) -> None:
        self.list_canvas.itemconfigure(self.list_window, width=event.width)

    def _on_list_wheel(self, event) -> None:
        self.list_canvas.yview_scroll(int(-event.delta / 120), "units")

    def _register_drop(self) -> None:
        if self.dnd_factory is None:
            return
        from tkinterdnd2 import DND_FILES

        for widget in (self.master, self, self.drop):
            try:
                widget.drop_target_register(DND_FILES)
                widget.dnd_bind("<<Drop>>", self._on_drop)
                widget.dnd_bind("<<DragEnter>>", lambda _event: self._set_drop_hot(True))
                widget.dnd_bind("<<DragLeave>>", lambda _event: self._set_drop_hot(False))
            except tk.TclError:
                continue
        self._drop_hot = False

    def _draw_drop(self, _event=None) -> None:
        self.drop.delete("all")
        width = max(self.drop.winfo_width(), 10)
        height = max(self.drop.winfo_height(), 10)
        outline = ACCENT if getattr(self, "_drop_hot", False) else "#46506a"
        self.drop.create_rectangle(6, 6, width - 6, height - 6, outline=outline, width=2, dash=(5, 4))
        title = "Drop a music folder here"
        subtitle = "mp3, flac, wav, aiff, m4a  ·  click to browse  ·  the run starts on drop"
        if self.inputs:
            first = self.inputs[0]
            title = first.name if first.exists() else str(first)
            count = len(self.cached_files)
            extra = f"  ·  {len(self.inputs)} items" if len(self.inputs) > 1 else ""
            subtitle = f"{count} audio file(s){extra}"
        self.drop.create_text(width / 2, height / 2 - 12, text=title, fill=TEXT, font=(self.font_family, 14, "bold"))
        self.drop.create_text(width / 2, height / 2 + 14, text=subtitle, fill=MUTED, font=(self.font_family, 10))

    def _set_drop_hot(self, hot: bool) -> None:
        self._drop_hot = hot
        self._draw_drop()

    def _on_drop(self, event) -> None:
        self._set_drop_hot(False)
        try:
            raw_paths = self.master.tk.splitlist(event.data)
        except tk.TclError:
            raw_paths = [event.data]
        paths = [Path(item) for item in raw_paths if str(item).strip()]
        if not paths:
            return
        self.set_inputs(paths, autostart=True)

    def browse(self) -> None:
        if self.running:
            return
        chosen = filedialog.askdirectory(title="Choose a music folder")
        if not chosen:
            return
        self.set_inputs([Path(chosen)], autostart=False)

    def set_inputs(self, paths: list[Path], *, autostart: bool) -> None:
        self.inputs = paths
        self.pending_autostart = autostart and not self.running
        display = str(paths[0]) if len(paths) == 1 else f"{len(paths)} dropped items — first: {paths[0]}"
        self._suppress_path = True
        self.path_var.set(display)
        self._suppress_path = False
        self._schedule_count()

    def _on_path_edited(self, *_args) -> None:
        if self._suppress_path or self.running:
            return
        text = self.path_var.get().strip().strip('"')
        self.inputs = [Path(text)] if text else []
        self.pending_autostart = False
        self._schedule_count()

    def _schedule_count(self) -> None:
        if self._count_job is not None:
            self.after_cancel(self._count_job)
        self._count_job = self.after(250, self._start_count)

    def _start_count(self) -> None:
        self._count_job = None
        inputs = list(self.inputs)
        threading.Thread(target=self._count_worker, args=(inputs,), daemon=True).start()

    def _count_worker(self, inputs: list[Path]) -> None:
        try:
            existing = [path for path in inputs if path.exists()]
            files = auto_tagger.collect_audio(existing) if existing else []
            missing = [str(path) for path in inputs if not path.exists()]
            self.events.put(("count", files, missing))
        except Exception as exc:
            self.events.put(("count-error", str(exc)))

    def start(self) -> None:
        if self.running:
            return
        if not self.cached_files:
            messagebox.showinfo("Auto Tagger", "Choose a folder that contains audio files first.")
            return
        try:
            workers = int(self.workers_var.get())
        except (tk.TclError, ValueError):
            messagebox.showerror("Auto Tagger", "Workers must be a whole number.")
            return
        if workers < 1:
            messagebox.showerror("Auto Tagger", "Use at least one worker.")
            return
        self.pending_results = []
        self._begin_run(True, False, workers)

    def _begin_run(self, dry_run: bool, overwrite: bool, workers: int) -> None:
        self.running = True
        self.cancel_event.clear()
        self._clear_rows()
        self.progress_var.set(0)
        self.csv_path = None
        self.csv_button.configure(state="disabled")
        self._set_busy(True)
        files = list(self.cached_files)
        roots = list(self.inputs)
        self.log_path = auto_tagger.log_file_for(roots or files)
        self.log_button.configure(state="normal")
        capped = min(max(1, workers), 4)
        worker_note = f"{capped} worker(s)" if capped == workers else f"{capped} worker(s) (capped from {workers})"
        self.status_var.set(f"Analyzing {len(files)} file(s) on {worker_note}…")
        self._set_details_plain(
            f"Log: {self.log_path}\n\n"
            "Each track uses a 60 second mono slice at 22050 Hz, starting 35% of the way into the file. "
            "Nothing is written until you press Write or Rewrite on that track."
        )
        thread = threading.Thread(
            target=self._run_worker,
            args=(
                files,
                roots,
                dry_run,
                overwrite,
                workers,
                rhythm_presets.normalize_presets(self.presets),
            ),
            daemon=False,
        )
        thread.start()

    def _run_worker(
        self,
        files: list[Path],
        roots: list[Path],
        dry_run: bool,
        overwrite: bool,
        workers: int,
        presets: dict,
    ) -> None:
        def on_progress(result, done: int, total: int) -> None:
            auto_tagger.apply_display_names([result], roots)
            self.events.put(("progress", result, done, total))

        try:
            results = auto_tagger.run_batch(
                files,
                dry_run=dry_run,
                overwrite=overwrite,
                workers=workers,
                on_progress=on_progress,
                cancel_event=self.cancel_event,
                log_path=self.log_path,
                rhythm_presets=presets,
            )
            auto_tagger.apply_display_names(results, roots)
            results.sort(key=lambda item: item.track.lower())
            csv_path = None
            if dry_run and results and roots:
                folder = next((path for path in roots if path.is_dir()), roots[0].parent)
                csv_path = auto_tagger.preview_csv_path(folder if folder.is_dir() else folder.parent)
                auto_tagger.write_preview_csv(csv_path, results)
            self.events.put(("done", results, csv_path, self.cancel_event.is_set()))
        except Exception as exc:
            self.events.put(("failed", str(exc)))

    def cancel(self) -> None:
        if not self.running:
            return
        self.cancel_event.set()
        self.status_var.set("Stopping after the tracks already in progress…")

    def open_csv(self) -> None:
        if self.csv_path is None:
            return
        self._open_path(self.csv_path)

    def open_log(self) -> None:
        if self.log_path is None:
            return
        self._open_path(self.log_path)

    def _open_path(self, path: Path) -> None:
        if not path.exists():
            return
        if sys.platform == "win32":
            import os

            os.startfile(path)  # type: ignore[attr-defined]
        else:
            import subprocess

            subprocess.Popen(["xdg-open", str(path)])

    def show_labels(self) -> None:
        window = tk.Toplevel(self)
        window.title("Vibe and Rhythm")
        window.configure(bg=BG)
        window.geometry("640x520")
        window.transient(self.master)
        tk.Label(
            window,
            text="One vibe and one rhythm are written on every track.",
            bg=BG,
            fg=TEXT,
            font=(self.font_family, 12, "bold"),
        ).pack(anchor="w", padx=18, pady=(16, 8))
        body = tk.Text(
            window,
            bg=SURFACE,
            fg=TEXT,
            relief="flat",
            font=(self.font_family, 10),
            wrap="word",
            padx=12,
            pady=10,
        )
        body.pack(fill="both", expand=True, padx=18, pady=(0, 16))
        lines = ["Vibe  →  Comment", ""]
        lines.extend(f"  {name:<12}{meaning}" for name, meaning in VIBE_HELP)
        lines.extend(["", "Rhythm  →  Grouping and Comment 2", ""])
        lines.extend(f"  {name:<12}{meaning}" for name, meaning in RHYTHM_HELP)
        lines.extend(
            [
                "",
                "Analyze always predicts, even when a file already has labels.",
                "Write or Rewrite on a row asks before that file is changed.",
            ]
        )
        body.insert("1.0", "\n".join(lines))
        body.configure(state="disabled")

    def on_close(self) -> None:
        self._closing = True
        if self.running:
            self.cancel_event.set()
            self.status_var.set("Stopping, then closing…")
            self.after(400, self._close_when_idle)
            return
        self.master.destroy()

    def _close_when_idle(self) -> None:
        if self.running:
            self.after(400, self._close_when_idle)
            return
        self.master.destroy()

    def _poll(self) -> None:
        if not self.winfo_exists():
            return
        if self._closing and not self.running:
            return
        try:
            while True:
                event = self.events.get_nowait()
                self._handle_event(event)
        except queue.Empty:
            pass
        if self.winfo_exists():
            self.after(80, self._poll)

    def _handle_event(self, event) -> None:
        kind = event[0]
        if kind == "count":
            self.cached_files = event[1]
            missing = event[2]
            self._draw_drop()
            if missing:
                self.status_var.set("Path not found: " + missing[0])
            elif not self.cached_files:
                self.status_var.set("No mp3, flac, wav, aiff, or m4a files in that folder.")
            else:
                self.status_var.set(f"{len(self.cached_files)} audio file(s) ready.")
            if self.pending_autostart:
                self.pending_autostart = False
                if self.cached_files and not self.running:
                    self.start()
        elif kind == "count-error":
            self.status_var.set(event[1])
        elif kind == "progress":
            result, done, total = event[1], event[2], event[3]
            self._insert_result(result)
            self.progress_var.set(100.0 * done / max(total, 1))
            self.status_var.set(f"{done} / {total}  ·  {result.track}")
        elif kind == "done":
            results, csv_path, cancelled = event[1], event[2], event[3]
            self.running = False
            self._set_busy(False)
            self.progress_var.set(100 if results else 0)
            self.csv_path = csv_path
            if csv_path is not None:
                self.csv_button.configure(state="normal")
            summary = _summary(results)
            if cancelled:
                summary = "Stopped. " + summary
            if csv_path is not None:
                summary += f"  CSV: {csv_path}"
            if self.log_path is not None:
                summary += f"  Log: {self.log_path}"
            self.status_var.set(summary)
            self.pending_results = list(results)
            self._show_track_report(results)
            if self._closing:
                self.master.destroy()
        elif kind == "written":
            result, written = event[1], event[2]
            self.writing = False
            self._set_busy(False)
            self._refresh_row(result)
            if self.selected_key == _key(result):
                self._show_result(result)
            verb = "Rewrote" if written and (result.existing_vibe or result.existing_rhythm) else "Wrote"
            self.status_var.set(f"{verb} {result.track}" if written else f"Could not write {result.track}")
        elif kind == "failed":
            self.running = False
            self.writing = False
            self._set_busy(False)
            self.status_var.set(event[1])
            messagebox.showerror("Auto Tagger", event[1])

    def _clear_rows(self) -> None:
        for child in self.list_inner.winfo_children():
            child.destroy()
        self.results_by_id.clear()
        self.row_frames.clear()
        self.selected_key = None
        self.compare_keys.clear()

    def _show_track_report(self, results: list[auto_tagger.TrackResult]) -> None:
        ordered = sorted(results, key=lambda item: item.track.lower())
        self._clear_rows()
        for result in ordered:
            self._insert_result(result, follow=False)
        self.list_canvas.yview_moveto(0)
        if ordered:
            self._select(_key(ordered[0]))
        else:
            self._set_details_plain("No tracks were analyzed.")

    def _insert_result(self, result: auto_tagger.TrackResult, *, follow: bool = True) -> None:
        key = _key(result)
        self.results_by_id[key] = result
        row = tk.Frame(self.list_inner, bg=SURFACE)
        row.pack(fill="x")
        self.row_frames[key] = row

        name = tk.Label(row, text=result.track, bg=SURFACE, fg=TEXT, anchor="w", font=(self.font_family, 10), padx=8)
        name.pack(side="left", fill="x", expand=True)
        bpm = f"{result.bpm:.1f}" if result.bpm else "—"
        bpm_label = tk.Label(row, text=bpm, bg=SURFACE, fg=TEXT, width=8, anchor="w", font=("Consolas", 10))
        bpm_label.pack(side="left")
        vibe = tk.Label(
            row,
            text=result.vibe or "—",
            bg=SURFACE,
            fg=_tone(VIBE_COLOR, result.vibe),
            width=12,
            anchor="w",
            font=(self.font_family, 10, "bold"),
        )
        vibe.pack(side="left")
        rhythm = tk.Label(
            row,
            text=result.rhythm or "—",
            bg=SURFACE,
            fg=_tone(RHYTHM_COLOR, result.rhythm),
            width=12,
            anchor="w",
            font=(self.font_family, 10, "bold"),
        )
        rhythm.pack(side="left")
        was = "—"
        if result.existing_vibe or result.existing_rhythm:
            was = f"{result.existing_vibe or '—'} / {result.existing_rhythm or '—'}"
        was_label = tk.Label(row, text=was, bg=SURFACE, fg=MUTED, width=WAS_WIDTH, anchor="w", font=(self.font_family, 9))
        was_label.pack(side="left")
        action = "Rewrite" if result.existing_vibe or result.existing_rhythm else "Write"
        if result.status == auto_tagger.STATUS_TAGGED:
            action = "Rewrite"
        button = self._button(row, action, lambda r=result: self.write_track(r), primary=False)
        button.pack(side="right", padx=(4, 8), pady=3)
        compare = self._button(row, "Compare", lambda item=key: self._toggle_compare(item), primary=False)
        compare.pack(side="right", padx=4, pady=3)
        compare.configure(state="disabled")
        if result.status == auto_tagger.STATUS_ERROR or not result.vibe or not result.rhythm:
            button.configure(state="disabled")
        row.action_button = button  # type: ignore[attr-defined]
        row.compare_button = compare  # type: ignore[attr-defined]

        for widget in (row, name, bpm_label, vibe, rhythm, was_label):
            widget.bind("<Button-1>", lambda _event, item=result: self._select(_key(item)))
        if follow:
            self.list_canvas.update_idletasks()
            self.list_canvas.yview_moveto(1.0)
        self._paint_row(key)
        self._update_compare_buttons()

    def _refresh_row(self, result: auto_tagger.TrackResult) -> None:
        key = _key(result)
        frame = self.row_frames.get(key)
        if frame is None:
            return
        self.results_by_id[key] = result
        labels = [child for child in frame.winfo_children() if isinstance(child, tk.Label)]
        if len(labels) >= 5:
            labels[1].configure(text=f"{result.bpm:.1f}" if result.bpm else "—")
            labels[2].configure(text=result.vibe or "—", fg=_tone(VIBE_COLOR, result.vibe))
            labels[3].configure(text=result.rhythm or "—", fg=_tone(RHYTHM_COLOR, result.rhythm))
        button = getattr(frame, "action_button", None)
        if button is not None:
            button.configure(text="Rewrite" if result.status == auto_tagger.STATUS_TAGGED or result.existing_vibe or result.existing_rhythm else "Write")

    def _paint_row(self, key: str) -> None:
        frame = self.row_frames.get(key)
        if frame is None:
            return
        if key == self.selected_key:
            bg = SELECT
        elif key in self.compare_keys:
            bg = COMPARE_BG
        else:
            bg = SURFACE
        frame.configure(bg=bg)
        for child in frame.winfo_children():
            if isinstance(child, tk.Label):
                child.configure(bg=bg)

    def _select(self, key: str) -> None:
        previous = self.selected_key
        if key in self.compare_keys:
            self.compare_keys.remove(key)
        self.selected_key = key
        if previous:
            self._paint_row(previous)
        self._paint_row(key)
        self._update_compare_buttons()
        self._render_details(self._compared_results())
        self._refresh_calibrate()

    def _toggle_compare(self, key: str) -> None:
        if self.running or key == self.selected_key or key not in self.results_by_id:
            return
        if key in self.compare_keys:
            self.compare_keys.remove(key)
        else:
            self.compare_keys.append(key)
        self._paint_row(key)
        self._update_compare_buttons()
        self._render_details(self._compared_results())

    def _compared_results(self) -> list[auto_tagger.TrackResult]:
        keys: list[str] = []
        if self.selected_key and self.selected_key in self.results_by_id:
            keys.append(self.selected_key)
        for key in self.compare_keys:
            if key not in keys and key in self.results_by_id:
                keys.append(key)
        return [self.results_by_id[key] for key in keys]

    def _update_compare_buttons(self, busy: bool = False) -> None:
        unlocked = self.selected_key is not None and not busy and not self.running
        for key, frame in self.row_frames.items():
            button = getattr(frame, "compare_button", None)
            if button is None:
                continue
            if not unlocked:
                button.configure(state="disabled", text="Compare", bg=SURFACE_2, fg=MUTED)
            elif key == self.selected_key:
                button.configure(state="normal", text="Base", bg=SURFACE_2, fg=TEXT)
            elif key in self.compare_keys:
                button.configure(state="normal", text="Added", bg=SELECT, fg=TEXT)
            else:
                button.configure(state="normal", text="Compare", bg=SURFACE_2, fg=TEXT)

    def _show_result(self, result: auto_tagger.TrackResult) -> None:
        self._render_details(self._compared_results() or [result])

    def _render_details(self, results: list[auto_tagger.TrackResult]) -> None:
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        if not results:
            self._put("Select a track to see the scores and the measurements behind the labels.", "body")
            self.details.configure(state="disabled")
            return
        self._put("Chosen\n", "head_scores")
        self._put(f"{'':<22}{'vibe':<16}  {'rhythm':<18}  was\n", "muted")
        for index, result in enumerate(results):
            was = "—"
            if result.existing_vibe or result.existing_rhythm:
                was = f"{result.existing_vibe or '—'} / {result.existing_rhythm or '—'}"
            line = f"{_short_name(result.track):<22}{(result.vibe or '—'):<16}  {(result.rhythm or '—'):<18}  {was}\n"
            self._put(line, f"song{index % len(SONG_SHADES)}")
        self._put("\n", "body")
        sections = (
            ("Energy", "energy", (("BPM", "bpm", "{:.1f}"), ("RMS", "rms_mean", "{:.3f}"), ("slope", "rel_slope", "{:+.3f}"), ("dyn", "dynamic_range_db", "{:.1f}"))),
            ("Tone", "tone", (("cent", "centroid", "{:.0f}"), ("flat", "flatness", "{:.3f}"), ("harm", "harmonic_ratio", "{:.2f}"), ("maj", "majorness", "{:.2f}"), ("min", "minorness", "{:.2f}"))),
            ("Groove", "groove", (("onsets", "onset_density", "{:.2f}"), ("crest", "onset_crest", "{:.2f}"), ("sub", "sub_ratio", "{:.2f}"), ("hold", "sub_continuity", "{:.2f}"), ("off", "bass_offbeat", "{:.2f}"), ("grid", "beat_regularity", "{:.2f}"), ("swing", "swing", "{:.2f}"), ("phrase", "phrase_volatility", "{:.2f}"), ("pitch", "pitch_volatility", "{:.2f}"))),
        )
        for title, section, fields in sections:
            self._put(title + "\n", f"head_{section}")
            self._put(f"{'':<22}" + "".join(f"{label:>8}" for label, _key, _fmt in fields) + "\n", "muted")
            for index, result in enumerate(results):
                if result.status == auto_tagger.STATUS_ERROR or not result.measurements:
                    line = f"{_short_name(result.track):<22}{result.message or 'no measurements'}\n"
                else:
                    cells = []
                    for _label, field, fmt in fields:
                        cells.append(fmt.format(float(result.measurements.get(field, 0.0))))
                    line = f"{_short_name(result.track):<22}" + "".join(f"{cell:>8}" for cell in cells) + "\n"
                self._put(line, f"song{index % len(SONG_SHADES)}")
            self._put("\n", "body")
        if any(item.vibe_scores for item in results):
            self._put("Vibe scores\n", "head_scores")
            self._put(f"{'':<22}" + "".join(f"{name:>8}" for name in auto_tagger.VIBES) + "\n", "muted")
            for index, result in enumerate(results):
                cells = [f"{result.vibe_scores.get(name, 0.0):.2f}" for name in auto_tagger.VIBES]
                self._put(f"{_short_name(result.track):<22}" + "".join(f"{cell:>8}" for cell in cells) + "\n", f"song{index % len(SONG_SHADES)}")
            self._put("\n", "body")
        if any(item.rhythm_scores for item in results):
            self._put("Rhythm scores\n", "head_scores")
            self._put(f"{'':<22}" + "".join(f"{name:>10}" for name in auto_tagger.RHYTHMS) + "\n", "muted")
            for index, result in enumerate(results):
                cells = [f"{result.rhythm_scores.get(name, 0.0):.2f}" for name in auto_tagger.RHYTHMS]
                self._put(f"{_short_name(result.track):<22}" + "".join(f"{cell:>10}" for cell in cells) + "\n", f"song{index % len(SONG_SHADES)}")
        self.details.configure(state="disabled")

    def _put(self, text: str, tag: str) -> None:
        self.details.insert("end", text, tag)

    def _put_label(self, name: str | None, kind: str, *, bold: bool) -> None:
        label = name or "—"
        known = VIBE_COLOR if kind == "vibe" else RHYTHM_COLOR
        if label not in known:
            self._put(label, "body")
            return
        tag = f"{kind}_{label}" if bold else f"{kind}_dim_{label}"
        self._put(label, tag)

    def _put_scores(self, scores: dict[str, float], order: tuple[str, ...], kind: str, chosen: str | None) -> None:
        top = max(scores.values()) if scores else 1.0
        for index, name in enumerate(order):
            if index:
                self._put("    ", "body")
            value = scores.get(name, 0.0)
            strong = name == chosen or (top > 0 and value >= top - 0.05)
            tag = f"{kind}_{name}" if strong else f"{kind}_dim_{name}"
            self._put(f"{name} {value:.2f}", tag)
        self._put("\n", "body")

    def _set_details_plain(self, text: str) -> None:
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self.details.insert("1.0", text, "body")
        self.details.configure(state="disabled")

    def _readonly_key(self, event) -> str | None:
        if event.state & 4 and event.keysym.lower() in {"c", "a"}:
            return None
        return "break"

    def write_track(self, result: auto_tagger.TrackResult) -> None:
        """Ask, then write this one track."""

        if self.running or self.writing or self._closing:
            return
        if result.status == auto_tagger.STATUS_ERROR or not result.vibe or not result.rhythm:
            return
        replacing = bool(result.existing_vibe or result.existing_rhythm)
        verb = "Rewrite" if replacing else "Write"
        lines = [f"{verb} {result.track}?", ""]
        if replacing:
            lines.append(
                f"{result.existing_vibe or '—'} / {result.existing_rhythm or '—'}    →    {result.vibe} / {result.rhythm}"
            )
        else:
            lines.append(f"{result.vibe} / {result.rhythm}")
        if not messagebox.askyesno(verb, "\n".join(lines), parent=self.master):
            return
        self.writing = True
        self._set_busy(True)
        self.status_var.set(f"Writing {result.track}…")
        threading.Thread(target=self._write_worker, args=(result,), daemon=False).start()

    def _write_worker(self, result: auto_tagger.TrackResult) -> None:
        try:
            written = auto_tagger.apply_predictions([result])
            self.events.put(("written", result, written))
        except Exception as exc:
            self.events.put(("failed", str(exc)))

    def _set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        for widget in (self.run_button, self.browse_button, self.worker_spin, self.path_entry):
            widget.configure(state=state)
        self.cancel_button.configure(state="normal" if busy else "disabled")
        for key, frame in self.row_frames.items():
            button = getattr(frame, "action_button", None)
            result = self.results_by_id.get(key)
            if button is None or result is None:
                continue
            writable = bool(result.vibe and result.rhythm and result.status != auto_tagger.STATUS_ERROR)
            button.configure(state="disabled" if busy or not writable else "normal")
        self._update_compare_buttons(busy=busy)

    def _show_view(self, name: str) -> None:
        if name == "calibrate":
            self.library.pack_forget()
            self.calibrate.pack(fill="both", expand=True)
            self.library_button.configure(bg=BG, fg=MUTED, font=(self.font_family, 10))
            self.calibrate_button.configure(bg=SURFACE_2, fg=TEXT, font=(self.font_family, 10, "bold"))
            self._refresh_calibrate()
            return
        self.calibrate.pack_forget()
        self.library.pack(fill="both", expand=True)
        self.calibrate_button.configure(bg=BG, fg=MUTED, font=(self.font_family, 10))
        self.library_button.configure(bg=SURFACE_2, fg=TEXT, font=(self.font_family, 10, "bold"))

    def _build_calibrate(self) -> None:
        self.calibrate = tk.Frame(self, bg=BG)
        bar = tk.Frame(self.calibrate, bg=BG)
        bar.pack(fill="x", padx=16, pady=(8, 0))
        self.cal_buttons: dict[str, tk.Button] = {}
        for rhythm, _help in RHYTHM_HELP:
            button = tk.Button(
                bar,
                text=rhythm,
                command=lambda chosen=rhythm: self._show_rhythm(chosen),
                bg=SURFACE,
                fg=RHYTHM_COLOR[rhythm],
                activebackground=SELECT,
                activeforeground=RHYTHM_COLOR[rhythm],
                relief="flat",
                bd=0,
                padx=10,
                pady=4,
                font=(self.font_family, 10, "bold"),
                cursor="hand2",
            )
            button.pack(side="left", padx=(0, 4))
            self.cal_buttons[rhythm] = button
            self._bind_hover(button, lambda chosen=rhythm: rhythm_presets.RHYTHM_SPECS[chosen]["blurb"])
        self.cal_preview = tk.Label(bar, text="", bg=BG, fg=MUTED, anchor="w", font=(self.font_family, 10, "bold"))
        self.cal_preview.pack(side="left", padx=(10, 8), fill="x", expand=True)
        reset = tk.Button(
            bar,
            text="reset",
            command=self._reset_rhythm,
            bg=SURFACE_2,
            fg=MUTED,
            activebackground=SELECT,
            activeforeground=TEXT,
            relief="flat",
            bd=0,
            padx=10,
            pady=4,
            font=(self.font_family, 9),
            cursor="hand2",
        )
        reset.pack(side="right")
        self._bind_hover(reset, lambda: "Put this rhythm back to the numbers it shipped with.")

        self.cal_face = tk.Frame(self.calibrate, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        self.cal_face.pack(fill="x", padx=16, pady=(8, 4))
        self.cal_pages: dict[str, tk.Frame] = {}
        for rhythm, _help in RHYTHM_HELP:
            page = tk.Frame(self.cal_face, bg=SURFACE)
            self._build_rhythm_page(page, rhythm)
            self.cal_pages[rhythm] = page

        self.cal_lcd = tk.Label(
            self.calibrate,
            text="",
            bg=BG,
            fg=MUTED,
            anchor="w",
            justify="left",
            height=2,
            font=("Consolas", 9),
        )
        self.cal_lcd.pack(fill="x", padx=18, pady=(2, 8))
        self._assign_links()
        self._show_rhythm("driving")

    def _build_rhythm_page(self, page: tk.Frame, rhythm: str) -> None:
        spec = rhythm_presets.RHYTHM_SPECS[rhythm]
        self._cal_rows[rhythm] = {}
        self._cal_groups[rhythm] = {}
        color = RHYTHM_COLOR[rhythm]
        tk.Frame(page, bg=color, width=3).pack(side="left", fill="y")
        body = tk.Frame(page, bg=SURFACE)
        body.pack(side="left", fill="both", expand=True, padx=8, pady=6)
        if spec.get("filter"):
            self._add_filter(body, rhythm, spec["filter"])

        groups: list[tuple[str, list[dict]]] = []
        for control in spec["controls"]:
            name = control.get("group") or rhythm
            if not groups or groups[-1][0] != name:
                groups.append((name, []))
            groups[-1][1].append(control)
        gain = [dict(spec["bonus"], key="bonus", label="boost")]
        for pull in spec["pulls"]:
            gain.append(dict(pull, label=pull["key"].removeprefix("pull_")))
        groups.append(("output", gain))

        for name, controls in groups:
            strip = tk.Frame(body, bg=SURFACE)
            strip.pack(fill="x", pady=1)
            head = tk.Frame(strip, bg=SURFACE)
            head.pack(fill="x")
            led = tk.Canvas(head, width=8, height=8, bg=SURFACE, highlightthickness=0, bd=0)
            led.pack(side="left", padx=(2, 6), pady=2)
            title = tk.Label(head, text=name.upper(), bg=SURFACE, fg=color, font=(self.font_family, 8, "bold"))
            title.pack(side="left")
            self._cal_groups[rhythm][name] = led
            match = "either path can match" if spec.get("match") == "any" and name != "output" else "every control in this strip must match"
            if name == "output":
                match = "Points added when the strip matches. Pulls take points off the named rhythm."
            self._bind_hover(head, lambda text=f"{name}. {match}": text)
            self._bind_hover(title, lambda text=f"{name}. {match}": text)
            row = tk.Frame(strip, bg=SURFACE)
            row.pack(fill="x")
            for control in controls:
                self._add_mod(row, rhythm, control)

    def _add_filter(self, body: tk.Frame, rhythm: str, filt: dict) -> None:
        color = RHYTHM_COLOR[rhythm]
        strip = tk.Frame(body, bg=SURFACE)
        strip.pack(fill="x", pady=(0, 2))
        head = tk.Frame(strip, bg=SURFACE)
        head.pack(fill="x")
        led = tk.Canvas(head, width=8, height=8, bg=SURFACE, highlightthickness=0, bd=0)
        led.pack(side="left", padx=(2, 6), pady=2)
        title = tk.Label(head, text="LISTEN", bg=SURFACE, fg=color, font=(self.font_family, 8, "bold"))
        title.pack(side="left")
        self._cal_groups[rhythm]["listen"] = led
        help_text = filt["help"]
        self._bind_hover(head, lambda text=help_text: text)
        self._bind_hover(title, lambda text=help_text: text)
        row = tk.Frame(strip, bg=SURFACE)
        row.pack(fill="x")
        types = tk.Frame(row, bg=SURFACE)
        types.pack(side="left", padx=(2, 8), pady=8)
        tk.Label(types, text="filter", bg=SURFACE, fg=TEXT, font=(self.font_family, 8)).pack()
        buttons: dict[int, tk.Button] = {}
        self._filter_types = getattr(self, "_filter_types", {})
        for value, label in ((rhythm_presets.FILTER_LP, "low pass"), (rhythm_presets.FILTER_HP, "high pass"), (rhythm_presets.FILTER_BP, "band pass")):
            button = tk.Button(
                types,
                text=label,
                command=lambda chosen=rhythm, kind=value: self._set_filter_type(chosen, kind),
                bg=SURFACE_2,
                fg=TEXT,
                activebackground=ACCENT,
                activeforeground="#1a1008",
                relief="flat",
                bd=0,
                padx=8,
                pady=3,
                font=(self.font_family, 8),
                cursor="hand2",
            )
            button.pack(fill="x", pady=1)
            buttons[value] = button
            self._bind_hover(button, lambda text=help_text: text)
        self._filter_types[rhythm] = buttons
        self._add_mod(row, rhythm, {
            "key": "filter_lo",
            "label": "low" if int(filt["type"]) == rhythm_presets.FILTER_BP else "cutoff",
            "feature": "filter_edge",
            "lo": 40.0,
            "hi": 8000.0,
            "digits": 0,
            "scale": "log",
            "help": "Low edge of a band pass, or the cutoff of a low pass or high pass.",
        })
        self._add_mod(row, rhythm, {
            "key": "filter_hi",
            "label": "high",
            "feature": "filter_edge",
            "lo": 40.0,
            "hi": 8000.0,
            "digits": 0,
            "scale": "log",
            "help": "Top of the band pass. Hidden for low pass and high pass.",
        })
        self._add_mod(row, rhythm, {
            "key": "filter_level",
            "label": "amount",
            "op": ">=",
            "lo": 0.0,
            "hi": 1.0,
            "digits": 2,
            "help": "Share of the 20 Hz–8 kHz energy that has to sit inside the filter.",
        })
        if int(filt["type"]) != rhythm_presets.FILTER_BP:
            self._cal_rows[rhythm]["filter_hi"]["block"].pack_forget()

    def _set_filter_type(self, rhythm: str, kind: int) -> None:
        self.presets[rhythm]["filter_type"] = float(kind)
        if self._save_job is not None:
            self.after_cancel(self._save_job)
        self._save_job = self.after(200, self._save_presets)
        self._sync_filter(rhythm)
        if rhythm == self.cal_rhythm:
            self._refresh_calibrate()

    def _sync_filter(self, rhythm: str) -> None:
        if rhythm not in getattr(self, "_filter_types", {}):
            return
        kind = int(round(self.presets[rhythm]["filter_type"]))
        for value, button in self._filter_types[rhythm].items():
            selected = value == kind
            button.configure(bg=ACCENT if selected else SURFACE_2, fg="#1a1008" if selected else TEXT)
        self._cal_rows[rhythm]["filter_lo"]["name"].configure(text="low" if kind == rhythm_presets.FILTER_BP else "cutoff")
        high = self._cal_rows[rhythm]["filter_hi"]["block"]
        level = self._cal_rows[rhythm]["filter_level"]["block"]
        if kind == rhythm_presets.FILTER_BP:
            if not high.winfo_manager():
                high.pack(side="left", padx=3, before=level)
        elif high.winfo_manager():
            high.pack_forget()

    def _add_mod(self, row: tk.Frame, rhythm: str, spec: dict) -> None:
        key = spec["key"]
        kind = self._mod_kind(spec, key)
        low, high = rhythm_presets.poles_for(spec, key)
        block = tk.Frame(row, bg=SURFACE)
        block.pack(side="left", padx=3, pady=0)
        name = tk.Label(
            block,
            text=spec.get("label", key),
            bg=SURFACE,
            fg=TEXT,
            anchor="center",
            justify="center",
            wraplength=96,
            font=(self.font_family, 8),
        )
        name.pack(fill="x")
        canvas = tk.Canvas(block, width=100, height=58, bg=SURFACE, highlightthickness=0, bd=0, cursor="hand2")
        canvas.pack()
        axis = tk.Frame(block, bg=SURFACE)
        axis.pack(fill="x", padx=2)
        low_label = tk.Label(axis, text=low, bg=SURFACE, fg=MUTED, font=(self.font_family, 7))
        low_label.pack(side="left")
        tk.Frame(axis, height=1, bg=BORDER).pack(side="left", fill="x", expand=True, padx=3, pady=7)
        high_label = tk.Label(axis, text=high, bg=SURFACE, fg=MUTED, font=(self.font_family, 7))
        high_label.pack(side="right")
        value = tk.Label(block, text="", bg=SURFACE, fg=ACCENT, font=("Consolas", 8))
        value.pack()
        row_info = {
            "spec": spec,
            "kind": kind,
            "canvas": canvas,
            "value": value,
            "name": name,
            "block": block,
            "low": low,
            "high": high,
        }
        self._cal_rows[rhythm][key] = row_info
        for widget in (block, name, canvas, axis, low_label, high_label, value):
            self._bind_hover(widget, lambda chosen=rhythm, field=key: self._hover_line(chosen, field), rhythm=rhythm, key=key)
        canvas.bind("<ButtonPress-1>", lambda event, chosen=rhythm, field=key: self._mod_press(event, chosen, field))
        canvas.bind("<B1-Motion>", self._mod_drag)
        canvas.bind("<ButtonRelease-1>", lambda _event: setattr(self, "_mod_drag_state", None))
        canvas.bind("<MouseWheel>", lambda event, chosen=rhythm, field=key: self._mod_wheel(event, chosen, field))

    def _mod_kind(self, spec: dict, key: str) -> str:
        if key == "bonus" or key.startswith("pull_") or spec.get("feature") in {"onset_density", "onset_crest"}:
            return "fader"
        if spec.get("other") or float(spec["lo"]) < 0 < float(spec["hi"]):
            return "rocker"
        return "knob"

    def _bind_hover(self, widget: tk.Misc, text_of, rhythm: str | None = None, key: str | None = None) -> None:
        def _enter(_event, source=text_of) -> None:
            self.cal_lcd.configure(text=source(), fg=TEXT)
            if rhythm and key:
                self._hover_field = (rhythm, key)
                self._repaint_mods()

        def _leave(_event) -> None:
            self.cal_lcd.configure(text="", fg=MUTED)
            if rhythm and key and self._hover_field == (rhythm, key):
                self._hover_field = None
                self._repaint_mods()

        widget.bind("<Enter>", _enter)
        widget.bind("<Leave>", _leave)

    def _assign_links(self) -> None:
        for rhythm, rows in self._cal_rows.items():
            groups: dict[str, list[str]] = {}
            for key, row in rows.items():
                feature = row["spec"].get("feature")
                if feature:
                    groups.setdefault(feature, []).append(key)
            color_index = 0
            for keys in groups.values():
                if len(keys) < 2:
                    continue
                color = LINK_COLORS[color_index % len(LINK_COLORS)]
                color_index += 1
                for key in keys:
                    rows[key]["link"] = color

    def _hover_line(self, rhythm: str, key: str) -> str:
        row = self._cal_rows[rhythm][key]
        spec = row["spec"]
        value = self.presets[rhythm][key]
        shown = self._format_preset(spec, value)
        line = f"{spec.get('label', key)}    {row['low']}  →  {row['high']}    {shown}"
        help_text = spec.get("help", "")
        if help_text:
            line += f"    {help_text}"
        measured = row.get("measured")
        if measured is not None and spec.get("feature"):
            mark = "pass" if row.get("ok") else "miss"
            line += f"    Track {measured:.2f}, needs {self._op_symbol(spec)} {shown}, {mark}."
        elif key == "bonus":
            line += "    Added only when this rhythm matches."
        elif key.startswith("pull_"):
            line += "    Taken off that rhythm when this one matches."
        return line

    def _mod_press(self, event, rhythm: str, key: str) -> None:
        self._mod_drag_state = (rhythm, key, event.x_root, event.y_root, self.presets[rhythm][key])

    def _mod_drag(self, event) -> None:
        state = getattr(self, "_mod_drag_state", None)
        if not state:
            return
        rhythm, key, x0, y0, start = state
        spec = self._cal_rows[rhythm][key]["spec"]
        if spec.get("scale") == "log":
            start_unit = self._value_to_unit(spec, start)
            delta = (event.x_root - x0) / 140.0 if self._cal_rows[rhythm][key]["kind"] == "rocker" else (y0 - event.y_root) / 140.0
            raw = self._unit_to_value(spec, start_unit + delta)
        else:
            span = float(spec["hi"]) - float(spec["lo"]) or 1.0
            if self._cal_rows[rhythm][key]["kind"] == "rocker":
                raw = start + (event.x_root - x0) / 110.0 * span
            else:
                raw = start + (y0 - event.y_root) / 110.0 * span
        self._on_cal_change(rhythm, key, raw, spec)

    def _mod_wheel(self, event, rhythm: str, key: str):
        spec = self._cal_rows[rhythm][key]["spec"]
        direction = 1 if event.delta > 0 else -1
        current = self.presets[rhythm][key]
        if spec.get("scale") == "log":
            raw = current * (1.06 if direction > 0 else 1 / 1.06)
        else:
            raw = current + direction * self._slider_step(spec)
        self._on_cal_change(rhythm, key, raw, spec)
        return "break"

    def _show_rhythm(self, rhythm: str) -> None:
        self.cal_rhythm = rhythm
        for name, button in self.cal_buttons.items():
            button.configure(bg=SELECT if name == rhythm else SURFACE)
        for name, page in self.cal_pages.items():
            if name == rhythm:
                page.pack(fill="x")
            else:
                page.pack_forget()
        self._sync_filter(rhythm)
        self._refresh_calibrate()

    def _on_cal_change(self, rhythm: str, key: str, raw, spec: dict) -> None:
        try:
            value = float(raw)
        except (TypeError, ValueError):
            return
        step = self._slider_step(spec)
        value = float(spec["lo"]) + round((value - float(spec["lo"])) / step) * step
        value = min(float(spec["hi"]), max(float(spec["lo"]), value))
        self.presets[rhythm][key] = value
        if self._save_job is not None:
            self.after_cancel(self._save_job)
        self._save_job = self.after(200, self._save_presets)
        if rhythm == self.cal_rhythm:
            self._refresh_calibrate()

    def _save_presets(self) -> None:
        self._save_job = None
        rhythm_presets.save_presets(self.presets)

    def _reset_rhythm(self) -> None:
        rhythm = self.cal_rhythm
        self.presets[rhythm] = dict(rhythm_presets.default_presets()[rhythm])
        self._save_presets()
        self._refresh_calibrate()

    def _refresh_calibrate(self) -> None:
        if not hasattr(self, "cal_preview") or getattr(self, "_refreshing", False):
            return
        self._refreshing = True
        try:
            self._refresh_calibrate_body()
        finally:
            self._refreshing = False

    def _refresh_calibrate_body(self) -> None:
        rhythm = self.cal_rhythm
        features, result = self._selected_features()
        if features is None or result is None:
            self.cal_preview.configure(text="no track", fg=MUTED)
        else:
            chosen, scores = auto_tagger.classify_rhythm(features, self.presets)
            self.cal_preview.configure(
                text=f"{result.track}  →  {chosen}  {scores[chosen]:.2f}",
                fg=RHYTHM_COLOR.get(chosen, TEXT),
            )
        groups = rhythm_presets.group_results(features, rhythm, self.presets[rhythm]) if features is not None else []
        passed = {name: ok for name, ok, _group in groups}
        rule_ok = {control["key"]: ok for _name, _group_ok, rules in groups for control, ok in rules}
        rhythm_on = rhythm_presets.rhythm_gates(features, self.presets).get(rhythm, False) if features is not None else False
        for name, led in self._cal_groups[rhythm].items():
            if name == "output":
                color = OK if rhythm_on else BORDER
            elif name == "listen":
                if features is None:
                    color = BORDER
                else:
                    color = OK if rhythm_presets.filter_passes(features, rhythm, self.presets[rhythm]) else WARN
            elif features is None:
                color = BORDER
            else:
                color = OK if passed.get(name) else WARN
            self._paint_led(led, color)
        self._sync_filter(rhythm)
        for key, row in self._cal_rows[rhythm].items():
            spec = row["spec"]
            value = self.presets[rhythm][key]
            measured = None
            ok = rule_ok.get(key)
            if key == "filter_level" and features is not None:
                measured = rhythm_presets.filter_share(features, self.presets[rhythm])
                ok = measured is not None and measured >= value
            elif features is not None and spec.get("feature") and spec["feature"] != "filter_edge":
                measured = rhythm_presets.measured_value(features, spec)
            if key == "bonus" or key.startswith("pull_"):
                ok = rhythm_on if features is not None else None
            row["measured"] = measured
            row["ok"] = ok
            row["value"].configure(text=self._format_preset(spec, value))
            self._paint_mod(row["canvas"], row["kind"], spec, value, measured, ok, row.get("link"), self._link_hot(rhythm, key))

    def _paint_led(self, canvas: tk.Canvas, color: str) -> None:
        canvas.delete("all")
        canvas.create_oval(1, 1, 7, 7, fill=color, outline="")

    def _repaint_mods(self) -> None:
        rhythm = getattr(self, "cal_rhythm", None)
        if not rhythm or rhythm not in self._cal_rows or getattr(self, "_refreshing", False):
            return
        for key, row in self._cal_rows[rhythm].items():
            self._paint_mod(
                row["canvas"],
                row["kind"],
                row["spec"],
                self.presets[rhythm][key],
                row.get("measured"),
                row.get("ok"),
                row.get("link"),
                self._link_hot(rhythm, key),
            )

    def _link_hot(self, rhythm: str, key: str) -> bool:
        color = self._cal_rows[rhythm][key].get("link")
        if not color or not self._hover_field or self._hover_field[0] != rhythm:
            return False
        other = self._cal_rows[rhythm].get(self._hover_field[1])
        return bool(other and other.get("link") == color)

    def _paint_mod(
        self,
        canvas: tk.Canvas,
        kind: str,
        spec: dict,
        value: float,
        measured: float | None,
        ok: bool | None,
        link: str | None = None,
        hot: bool = False,
    ) -> None:
        canvas.delete("all")
        unit = self._value_to_unit(spec, value)
        measured_unit = None if measured is None else self._value_to_unit(spec, measured)
        if kind == "knob":
            self._paint_knob(canvas, spec, unit, measured_unit, ok, link, hot)
        elif kind == "rocker":
            self._paint_rocker(canvas, unit, measured_unit, ok)
        else:
            self._paint_fader(canvas, unit, measured_unit, ok, link, hot)

    def _paint_knob(
        self,
        canvas: tk.Canvas,
        spec: dict,
        unit: float,
        measured: float | None,
        ok: bool | None,
        link: str | None = None,
        hot: bool = False,
    ) -> None:
        import math

        cx, cy, radius = 50, 29, 18
        canvas.create_oval(cx - 24, cy - 24, cx + 24, cy + 24, fill=SURFACE_2, outline=link or BORDER, width=3 if hot and link else 1)
        canvas.create_arc(cx - radius, cy - radius, cx + radius, cy + radius, start=225, extent=-270, style="arc", outline=BORDER, width=3)
        if "op" in spec:
            higher = spec["op"] in {">=", ">", "ge_feature"}
            if higher:
                canvas.create_arc(
                    cx - radius, cy - radius, cx + radius, cy + radius,
                    start=225 - unit * 270, extent=-(1 - unit) * 270, style="arc", outline="#1e3d34", width=3,
                )
            else:
                canvas.create_arc(
                    cx - radius, cy - radius, cx + radius, cy + radius,
                    start=225, extent=-unit * 270, style="arc", outline="#1e3d34", width=3,
                )
        angle = math.radians(225 - unit * 270)
        canvas.create_line(cx, cy, cx + math.cos(angle) * (radius - 2), cy - math.sin(angle) * (radius - 2), fill=ACCENT, width=2)
        canvas.create_oval(cx - 4, cy - 4, cx + 4, cy + 4, fill=BG, outline=ACCENT)
        if measured is None:
            return
        mark = math.radians(225 - measured * 270)
        x = cx + math.cos(mark) * (radius + 5)
        y = cy - math.sin(mark) * (radius + 5)
        color = OK if ok else WARN
        canvas.create_oval(x - 3, y - 3, x + 3, y + 3, fill=color, outline="")

    def _paint_fader(
        self,
        canvas: tk.Canvas,
        unit: float,
        measured: float | None,
        ok: bool | None,
        link: str | None = None,
        hot: bool = False,
    ) -> None:
        x, top, bottom = 50, 6, 52
        canvas.create_line(x, top, x, bottom, fill=BORDER, width=4, capstyle="round")
        if measured is not None:
            mark = bottom - measured * (bottom - top)
            canvas.create_line(x - 10, mark, x + 10, mark, fill=OK if ok else WARN, width=2)
        cap = bottom - unit * (bottom - top)
        canvas.create_rectangle(x - 9, cap - 5, x + 9, cap + 5, fill=ACCENT, outline=link or BG, width=3 if hot and link else 1)

    def _paint_rocker(self, canvas: tk.Canvas, unit: float, measured: float | None, ok: bool | None) -> None:
        left, right, y = 6, 94, 29
        canvas.create_line(left, y, right, y, fill=BORDER, width=4, capstyle="round")
        center = (left + right) / 2
        canvas.create_line(center, y - 7, center, y + 7, fill=MUTED, width=1)
        if measured is not None:
            mark = left + measured * (right - left)
            color = OK if ok else WARN
            canvas.create_oval(mark - 3, y - 3, mark + 3, y + 3, fill=color, outline="")
        thumb = left + unit * (right - left)
        canvas.create_rectangle(thumb - 4, y - 9, thumb + 4, y + 9, fill=ACCENT, outline=BG)

    def _selected_features(self):
        result = self.results_by_id.get(self.selected_key) if self.selected_key else None
        if result is None or not result.measurements:
            return None, result
        try:
            from dataclasses import fields as feature_fields

            data = {item.name: 0.0 for item in feature_fields(auto_tagger.Features)}
            data.update(result.measurements)
            return auto_tagger.Features(**data), result
        except TypeError:
            return None, result

    @staticmethod
    def _format_preset(spec: dict, value: float) -> str:
        if spec.get("scale") == "log":
            return f"{value:.0f} Hz"
        return f"{value:.{int(spec['digits'])}f}"

    @staticmethod
    def _value_to_unit(spec: dict, value: float) -> float:
        import math

        lo = float(spec["lo"])
        hi = float(spec["hi"])
        if spec.get("scale") == "log" and lo > 0 and hi > lo and value > 0:
            return max(0.0, min(1.0, math.log(value / lo) / math.log(hi / lo)))
        span = hi - lo or 1.0
        return max(0.0, min(1.0, (value - lo) / span))

    @staticmethod
    def _unit_to_value(spec: dict, unit: float) -> float:
        import math

        unit = max(0.0, min(1.0, unit))
        lo = float(spec["lo"])
        hi = float(spec["hi"])
        if spec.get("scale") == "log" and lo > 0 and hi > lo:
            return lo * ((hi / lo) ** unit)
        return lo + unit * (hi - lo)

    @staticmethod
    def _slider_step(spec: dict) -> float:
        if spec.get("scale") == "log":
            return 1.0
        if int(spec["digits"]) <= 1:
            return 0.1
        if float(spec["hi"]) - float(spec["lo"]) <= 1.5:
            return 0.01
        return 0.05

    @staticmethod
    def _op_symbol(control: dict) -> str:
        return {">=": "≥", ">": ">", "<=": "≤", "<": "<", "ge_feature": "≥"}.get(control["op"], control["op"])


def _key(result: auto_tagger.TrackResult) -> str:
    return result.path


def _tone(table: dict[str, str], label: str | None) -> str:
    primary = (label or "").split("/")[0]
    return table.get(primary, MUTED)


def _short_name(track: str) -> str:
    stem = track.rsplit(".", 1)[0]
    if len(stem) <= 20:
        return stem
    return stem[:19] + "…"


def _measurement_groups(details: str) -> list[tuple[str, str, str]]:
    """Pull the plain measurement lines into Energy, Tone, and Groove."""

    energy: list[str] = []
    tone: list[str] = []
    groove: list[str] = []
    for raw in details.splitlines():
        line = raw.strip()
        if not line or line.startswith("Existing") or line.startswith("Slice:") or line.startswith("Chosen"):
            continue
        if line.startswith("Vibe scores") or line.startswith("Rhythm scores"):
            continue
        if line.startswith("BPM") or line.startswith("RMS"):
            energy.append(line)
        elif line.startswith("Centroid") or line.startswith("harmonic"):
            tone.append(line)
        else:
            groove.append(line)
    groups = []
    if energy:
        groups.append(("Energy", "energy", "    ".join(energy)))
    if tone:
        groups.append(("Tone", "tone", "    ".join(tone)))
    if groove:
        groups.append(("Groove", "groove", "    ".join(groove)))
    return groups


def _summary(results: list[auto_tagger.TrackResult]) -> str:
    counts: dict[str, int] = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    parts = [f"{len(results)} track(s)"]
    for status in ("tagged", "dry-run", "dry-run (skip)", "skipped", "error"):
        if counts.get(status):
            parts.append(f"{counts[status]} {status}")
    return " · ".join(parts)


def _font_family(master: tk.Misc) -> str:
    try:
        families = set(tkfont.families(master))
    except tk.TclError:
        return "TkDefaultFont"
    if "Segoe UI" in families:
        return "Segoe UI"
    return "TkDefaultFont"


def _enable_dpi() -> None:
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


if __name__ == "__main__":
    launch_gui()
