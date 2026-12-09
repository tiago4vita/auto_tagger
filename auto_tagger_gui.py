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

VIBE_HELP = (
    ("warm", "Melodic, harmonic, soulful, uplifting, high tonal warmth"),
    ("chill", "Deep, laid-back, ambient, low energy, sparse"),
    ("hypnotic", "Trippy, repetitive, mid-energy, steady drone or loop"),
    ("dark", "Tense, industrial, brooding, dull spectrum, dissonant"),
    ("peak", "High-energy, explosive, dense, loud, bright transients"),
    ("release", "Energy falling through the slice, breakdown or outro"),
)
RHYTHM_HELP = (
    ("driving", "Steady 4/4 kick energy, strong onsets on the grid"),
    ("rolling", "Sub-heavy looping groove, smooth low end"),
    ("bouncy", "Swing and off-beat bass or hat movement"),
    ("broken", "Irregular kicks, breakbeat, electro, UKG"),
    ("minimal", "Sparse, stripped-back percussion"),
    ("percussive", "Dense drums, polyrhythm, bright transient activity"),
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
        self.events: queue.Queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.running = False
        self.pending_autostart = False
        self._count_job: str | None = None
        self._suppress_path = False
        self._closing = False
        self.csv_path: Path | None = None
        self.log_path: Path | None = None

        self.path_var = tk.StringVar()
        self.dry_var = tk.BooleanVar(value=dry_run)
        self.overwrite_var = tk.BooleanVar(value=overwrite)
        self.workers_var = tk.IntVar(value=max(1, workers))
        self.status_var = tk.StringVar(value="Drop a music folder to start. Subfolders are included.")
        self.progress_var = tk.DoubleVar(value=0.0)

        self._build()
        self._poll()
        if initial_path is not None:
            self.set_inputs([initial_path], autostart=False)
        self.dry_var.trace_add("write", lambda *_: self._refresh_run_button())
        self._refresh_run_button()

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
        ).pack(anchor="w")
        tk.Label(
            header,
            text="Vibe goes to Comment. Rhythm goes to Grouping and Comment 2, for Traktor Pro 4.",
            bg=BG,
            fg=MUTED,
            font=(self.font_family, 10),
        ).pack(anchor="w", pady=(2, 0))

        options = tk.Frame(self, bg=BG)
        options.pack(fill="x", padx=22, pady=(4, 8))
        self.preview_check = tk.Checkbutton(
            options,
            text="Preview only — analyze and save a CSV, don't write tags",
            variable=self.dry_var,
            bg=BG,
            fg=TEXT,
            activebackground=BG,
            activeforeground=TEXT,
            selectcolor=SURFACE_2,
            font=(self.font_family, 10),
            highlightthickness=0,
        )
        self.preview_check.pack(side="left")
        self.overwrite_check = tk.Checkbutton(
            options,
            text="Overwrite existing tags",
            variable=self.overwrite_var,
            bg=BG,
            fg=TEXT,
            activebackground=BG,
            activeforeground=TEXT,
            selectcolor=SURFACE_2,
            font=(self.font_family, 10),
            highlightthickness=0,
        )
        self.overwrite_check.pack(side="left", padx=(18, 0))

        worker_box = tk.Frame(options, bg=BG)
        worker_box.pack(side="right")
        tk.Label(
            worker_box,
            text="Workers",
            bg=BG,
            fg=MUTED,
            font=(self.font_family, 10),
        ).pack(side="left", padx=(0, 8))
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

        self.drop = tk.Canvas(
            self,
            height=108,
            bg=SURFACE,
            highlightthickness=0,
            bd=0,
        )
        self.drop.pack(fill="x", padx=22, pady=(4, 8))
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
        self.run_button = self._button(actions, "Preview", self.start, primary=True)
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
        columns = ("track", "bpm", "vibe", "rhythm", "status")
        self.tree = ttk.Treeview(
            table_wrap,
            columns=columns,
            show="headings",
            style="Tracks.Treeview",
            selectmode="browse",
        )
        headings = (
            ("track", "Track", 420),
            ("bpm", "BPM", 70),
            ("vibe", "Vibe", 110),
            ("rhythm", "Rhythm", 120),
            ("status", "Status", 130),
        )
        for key, title, width in headings:
            self.tree.heading(key, text=title)
            self.tree.column(key, width=width, minwidth=60, anchor="w", stretch=key == "track")
        scroll = ttk.Scrollbar(table_wrap, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.tag_configure("tagged", foreground=OK)
        self.tree.tag_configure("dry-run", foreground=PREVIEW)
        self.tree.tag_configure("dry-run (skip)", foreground=MUTED)
        self.tree.tag_configure("skipped", foreground=MUTED)
        self.tree.tag_configure("error", foreground=ERROR)

        self.details = tk.Text(
            self,
            height=7,
            bg=SURFACE,
            fg=TEXT,
            insertbackground=TEXT,
            relief="flat",
            highlightthickness=1,
            highlightbackground=BORDER,
            font=("Consolas", 9),
            wrap="word",
            padx=10,
            pady=8,
        )
        self.details.pack(fill="x", padx=22, pady=(0, 8))
        self.details.insert("1.0", "Select a track to see BPM, scores, and the measurements behind the labels.")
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
            self.status_var.set("Drag and drop is unavailable. Use Browse, then Run. Install tkinterdnd2 to drop folders.")

    def _style_tree(self) -> None:
        style = ttk.Style(self)
        try:
            style.theme_use("clam")
        except tk.TclError:
            pass
        style.configure(
            "Tracks.Treeview",
            background=SURFACE,
            fieldbackground=SURFACE,
            foreground=TEXT,
            borderwidth=0,
            rowheight=28,
            font=(self.font_family, 10),
        )
        style.configure(
            "Tracks.Treeview.Heading",
            background=SURFACE_2,
            foreground=MUTED,
            relief="flat",
            font=(self.font_family, 10, "bold"),
        )
        style.map(
            "Tracks.Treeview",
            background=[("selected", "#2c3548")],
            foreground=[("selected", "#ffffff")],
        )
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
            relief="flat",
            bd=0,
            padx=14,
            pady=6,
            font=(self.font_family, 10, "bold" if primary else "normal"),
            cursor="hand2",
        )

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
        self.drop.create_rectangle(
            6,
            6,
            width - 6,
            height - 6,
            outline=outline,
            width=2,
            dash=(5, 4),
        )
        title = "Drop a music folder here"
        subtitle = "mp3, flac, wav, aiff, m4a  ·  click to browse  ·  the run starts on drop"
        if self.inputs:
            first = self.inputs[0]
            title = first.name if first.exists() else str(first)
            count = len(self.cached_files)
            extra = f"  ·  {len(self.inputs)} items" if len(self.inputs) > 1 else ""
            subtitle = f"{count} audio file(s){extra}"
        self.drop.create_text(
            width / 2,
            height / 2 - 12,
            text=title,
            fill=TEXT,
            font=(self.font_family, 14, "bold"),
        )
        self.drop.create_text(
            width / 2,
            height / 2 + 14,
            text=subtitle,
            fill=MUTED,
            font=(self.font_family, 10),
        )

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
        dry_run = bool(self.dry_var.get())
        overwrite = bool(self.overwrite_var.get())
        if overwrite and not dry_run:
            proceed = messagebox.askyesno(
                "Overwrite tags",
                "Replace Comment and Grouping on tracks that already have both filled in?",
            )
            if not proceed:
                return
        self._begin_run(dry_run, overwrite, workers)

    def _begin_run(self, dry_run: bool, overwrite: bool, workers: int) -> None:
        self.running = True
        self.cancel_event.clear()
        self.results_by_id.clear()
        self.tree.delete(*self.tree.get_children())
        self.progress_var.set(0)
        self.csv_path = None
        self.csv_button.configure(state="disabled")
        self._set_busy(True)
        files = list(self.cached_files)
        roots = list(self.inputs)
        self.log_path = auto_tagger.log_file_for(roots or files)
        self.log_button.configure(state="normal")
        mode = "Previewing" if dry_run else "Tagging"
        capped = min(max(1, workers), 4)
        worker_note = f"{capped} worker(s)" if capped == workers else f"{capped} worker(s) (capped from {workers})"
        self.status_var.set(f"{mode} {len(files)} file(s) on {worker_note}…")
        self._set_details(
            f"Log: {self.log_path}\n\n"
            "Each track uses a 60 second mono slice at 22050 Hz, starting 35% of the way into the file. "
            "If a worker runs out of memory, that track is retried on its own and the reason is written to the log."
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
                "Tracks that already have both a Comment and a Grouping (or Comment 2)",
                "are skipped unless Overwrite is ticked.",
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
            _files, missing = event[1], event[2]
            self.cached_files = event[1]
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
            if self._closing:
                self.master.destroy()
        elif kind == "failed":
            self.running = False
            self._set_busy(False)
            self.status_var.set(event[1])
            messagebox.showerror("Auto Tagger", event[1])

    def _insert_result(self, result: auto_tagger.TrackResult) -> None:
        bpm = f"{result.bpm:.1f}" if result.bpm else ""
        tag = result.status if result.status in {"tagged", "dry-run", "dry-run (skip)", "skipped", "error"} else ""
        item = self.tree.insert(
            "",
            "end",
            values=(result.track, bpm, result.vibe or "", result.rhythm or "", result.status),
            tags=(tag,) if tag else (),
        )
        self.results_by_id[item] = result
        self.tree.see(item)

    def _on_select(self, _event) -> None:
        selected = self.tree.selection()
        if not selected:
            return
        result = self.results_by_id.get(selected[0])
        if result is None:
            return
        text = f"{result.path}\n{result.status} — {result.message}\n\n{result.details}".strip()
        self._set_details(text)

    def _set_details(self, text: str) -> None:
        self.details.delete("1.0", "end")
        self.details.insert("1.0", text)

    def _readonly_key(self, event) -> str | None:
        if event.state & 4 and event.keysym.lower() in {"c", "a"}:
            return None
        return "break"

    def _set_busy(self, busy: bool) -> None:
        state = "disabled" if busy else "normal"
        for widget in (
            self.run_button,
            self.browse_button,
            self.preview_check,
            self.overwrite_check,
            self.worker_spin,
            self.path_entry,
        ):
            widget.configure(state=state)
        self.cancel_button.configure(state="normal" if busy else "disabled")
        if not busy:
            self._refresh_run_button()

    def _refresh_run_button(self) -> None:
        if self.running:
            return
        if self.dry_var.get():
            self.run_button.configure(text="Preview", bg=ACCENT, fg="#1a1008", activebackground=ACCENT_ACTIVE)
        else:
            self.run_button.configure(text="Write tags", bg="#e25b2a", fg="#1a1008", activebackground=ACCENT_ACTIVE)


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
