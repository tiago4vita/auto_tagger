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
        self.pending_results: list[auto_tagger.TrackResult] = []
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

        self.drop = tk.Canvas(self, height=92, bg=SURFACE, highlightthickness=0, bd=0)
        self.drop.pack(fill="x", padx=22, pady=(12, 8))
        self.drop.bind("<Configure>", self._draw_drop)
        self.drop.bind("<Button-1>", lambda _event: self.browse())

        path_row = tk.Frame(self, bg=BG)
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

        actions = tk.Frame(self, bg=BG)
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

        progress_row = tk.Frame(self, bg=BG)
        progress_row.pack(fill="x", padx=22, pady=(0, 8))
        self.progress = ttk.Progressbar(
            progress_row,
            maximum=100,
            variable=self.progress_var,
            style="Accent.Horizontal.TProgressbar",
        )
        self.progress.pack(fill="x")

        table_wrap = tk.Frame(self, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        table_wrap.pack(fill="both", expand=True, padx=22, pady=(0, 8))
        header = tk.Frame(table_wrap, bg=SURFACE_2)
        header.pack(fill="x")
        for text, width in (
            ("Track", 0),
            ("BPM", 8),
            ("Vibe", 12),
            ("Rhythm", 12),
            ("Was", 18),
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

        details_wrap = tk.Frame(self, bg=SURFACE, highlightbackground=BORDER, highlightthickness=1)
        details_wrap.pack(fill="x", padx=22, pady=(0, 8))
        self.details = tk.Text(
            details_wrap,
            height=12,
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
        self._configure_detail_tags()
        self._set_details_plain("Select a track to see the scores and the measurements behind the labels.")
        self.details.bind("<Key>", self._readonly_key)

        footer = tk.Frame(self, bg=BG)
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
            args=(files, roots, dry_run, overwrite, workers),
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
            fg=VIBE_COLOR.get(result.vibe or "", MUTED),
            width=12,
            anchor="w",
            font=(self.font_family, 10, "bold"),
        )
        vibe.pack(side="left")
        rhythm = tk.Label(
            row,
            text=result.rhythm or "—",
            bg=SURFACE,
            fg=RHYTHM_COLOR.get(result.rhythm or "", MUTED),
            width=12,
            anchor="w",
            font=(self.font_family, 10, "bold"),
        )
        rhythm.pack(side="left")
        was = "—"
        if result.existing_vibe or result.existing_rhythm:
            was = f"{result.existing_vibe or '—'} / {result.existing_rhythm or '—'}"
        was_label = tk.Label(row, text=was, bg=SURFACE, fg=MUTED, width=18, anchor="w", font=(self.font_family, 9))
        was_label.pack(side="left")
        action = "Rewrite" if result.existing_vibe or result.existing_rhythm else "Write"
        if result.status == auto_tagger.STATUS_TAGGED:
            action = "Rewrite"
        button = self._button(row, action, lambda r=result: self.write_track(r), primary=False)
        button.pack(side="right", padx=8, pady=3)
        if result.status == auto_tagger.STATUS_ERROR or not result.vibe or not result.rhythm:
            button.configure(state="disabled")
        row.action_button = button  # type: ignore[attr-defined]

        for widget in (row, name, bpm_label, vibe, rhythm, was_label):
            widget.bind("<Button-1>", lambda _event, item=result: self._select(_key(item)))
        if follow:
            self.list_canvas.update_idletasks()
            self.list_canvas.yview_moveto(1.0)
        self._paint_row(key)

    def _refresh_row(self, result: auto_tagger.TrackResult) -> None:
        key = _key(result)
        frame = self.row_frames.get(key)
        if frame is None:
            return
        self.results_by_id[key] = result
        labels = [child for child in frame.winfo_children() if isinstance(child, tk.Label)]
        if len(labels) >= 5:
            labels[1].configure(text=f"{result.bpm:.1f}" if result.bpm else "—")
            labels[2].configure(text=result.vibe or "—", fg=VIBE_COLOR.get(result.vibe or "", MUTED))
            labels[3].configure(text=result.rhythm or "—", fg=RHYTHM_COLOR.get(result.rhythm or "", MUTED))
        button = getattr(frame, "action_button", None)
        if button is not None:
            button.configure(text="Rewrite" if result.status == auto_tagger.STATUS_TAGGED or result.existing_vibe or result.existing_rhythm else "Write")

    def _paint_row(self, key: str) -> None:
        frame = self.row_frames.get(key)
        if frame is None:
            return
        bg = SELECT if key == self.selected_key else SURFACE
        frame.configure(bg=bg)
        for child in frame.winfo_children():
            if isinstance(child, tk.Label):
                child.configure(bg=bg)

    def _select(self, key: str) -> None:
        previous = self.selected_key
        self.selected_key = key
        if previous:
            self._paint_row(previous)
        self._paint_row(key)
        result = self.results_by_id.get(key)
        if result is not None:
            self._show_result(result)

    def _show_result(self, result: auto_tagger.TrackResult) -> None:
        self.details.configure(state="normal")
        self.details.delete("1.0", "end")
        self._put(result.track + "\n", "title")
        status = result.status
        if result.status == auto_tagger.STATUS_ERROR:
            self._put(f"{status} — {result.message}\n\n", "error")
            self._put(result.details or "", "muted")
            self.details.configure(state="disabled")
            return
        self._put(f"{status} — {result.message}\n\n", "muted")
        self._put("Chosen\n", "head_scores")
        self._put_label(result.vibe, "vibe", bold=True)
        self._put("   /   ", "body")
        self._put_label(result.rhythm, "rhythm", bold=True)
        self._put("\n\n", "body")
        if result.existing_vibe or result.existing_rhythm:
            self._put("Already on the file\n", "head_scores")
            self._put_label(result.existing_vibe, "vibe", bold=False)
            self._put("   /   ", "body")
            self._put_label(result.existing_rhythm, "rhythm", bold=False)
            self._put("\n\n", "body")
        measurements = _measurement_groups(result.details)
        for title, section, line in measurements:
            self._put(title + "\n", f"head_{section}")
            self._put(line + "\n\n", "body")
        if result.vibe_scores:
            self._put("Vibe scores\n", "head_scores")
            self._put_scores(result.vibe_scores, auto_tagger.VIBES, "vibe", result.vibe)
            self._put("\n", "body")
        if result.rhythm_scores:
            self._put("Rhythm scores\n", "head_scores")
            self._put_scores(result.rhythm_scores, auto_tagger.RHYTHMS, "rhythm", result.rhythm)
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


def _key(result: auto_tagger.TrackResult) -> str:
    return result.path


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
