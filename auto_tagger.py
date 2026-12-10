#!/usr/bin/env python3
"""Classify DJ tracks into a Vibe and a Rhythm, then store both in file tags.

Vibe is written to the Comment field. Rhythm is written to Grouping and to a
Comment 2 frame, which is what Traktor Pro 4 can show in the browser.

Analysis always uses the same window: 60 seconds of mono audio at 22050 Hz,
starting at 35% of the track. Vibe scores are a fixed table. Rhythm scores use
that table plus the per-rhythm preset in rhythm_presets.py.
"""

from __future__ import annotations

import argparse
import csv
import gc
import logging
import math
import multiprocessing
import os
import subprocess
import sys
import time
import traceback
import warnings
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, wait
from concurrent.futures.process import BrokenProcessPool
from dataclasses import dataclass, field, fields
from pathlib import Path

from rhythm_presets import SPECTRUM_BANDS, normalize_presets, rhythm_gates, spectrum_edges


def _limit_numeric_threads() -> None:
    """Keep each worker to one math thread.

    librosa pulls in NumPy, SciPy, and scikit-learn. With one process per core
    those libraries each open their own thread pool, and Windows then fails DLL
    loads because the paging file is too small.
    """

    for key in (
        "OMP_NUM_THREADS",
        "OPENBLAS_NUM_THREADS",
        "MKL_NUM_THREADS",
        "NUMEXPR_NUM_THREADS",
        "NUMBA_NUM_THREADS",
        "VECLIB_MAXIMUM_THREADS",
    ):
        os.environ.setdefault(key, "1")


_limit_numeric_threads()

import numpy as np

LOGGER = logging.getLogger("auto_tagger")
LAST_LOG_PATH: Path | None = None

__all__ = [
    "AUDIO_EXTENSIONS",
    "RHYTHMS",
    "VIBES",
    "TrackResult",
    "collect_audio",
    "default_worker_count",
    "preview_csv_path",
    "process_one",
    "run_batch",
    "write_preview_csv",
]

# Extensions the scanner picks up. ".aif" is the other common AIFF suffix.
AUDIO_EXTENSIONS = {".mp3", ".flac", ".wav", ".aiff", ".aif", ".m4a"}

# Controlled vocabulary. A field may also be "warm/peak" when the runner-up is within 10%.
VIBES = ("warm", "chill", "hypnotic", "dark", "peak", "release")
RHYTHMS = ("driving", "rolling", "bouncy", "broken", "minimal", "percussive")
LABEL_CLOSE = 0.10

# Exact score ties resolve toward the earlier label in these lists.
VIBE_TIEBREAK = ("peak", "dark", "warm", "hypnotic", "release", "chill")
RHYTHM_TIEBREAK = ("driving", "rolling", "bouncy", "broken", "percussive", "minimal")

SAMPLE_RATE = 22050
SLICE_SECONDS = 60.0
SLICE_START_RATIO = 0.35
HOP_LENGTH = 512
N_FFT = 2048

STATUS_TAGGED = "tagged"
STATUS_SKIPPED = "skipped"
STATUS_DRY = "dry-run"
STATUS_DRY_SKIP = "dry-run (skip)"
STATUS_ERROR = "error"

# Krumhansl-Kessler key profiles. Used only as a major/minor lean, not as a musical key.
_MAJOR_PROFILE = np.array(
    [6.35, 2.23, 3.48, 2.33, 4.38, 4.09, 2.52, 5.19, 2.39, 3.66, 2.29, 2.88],
    dtype=np.float64,
)
_MINOR_PROFILE = np.array(
    [6.33, 2.68, 3.52, 5.38, 2.60, 3.53, 2.54, 4.75, 3.98, 2.69, 3.34, 3.17],
    dtype=np.float64,
)

# Fixed normalization anchors for club-music slices at 22050 Hz.
# unit(x) = clip((x - LO) / (HI - LO), 0, 1). Documented next to each scorer.
RMS_LO, RMS_HI = 0.015, 0.18
RMS_STD_HI = 0.04
DROP_HI = 0.04  # fractional RMS change per second that counts as a full fade
DYN_LO, DYN_HI = 3.0, 20.0  # dB between the 5th and 95th percentile of RMS
ONSET_LO, ONSET_HI = 0.15, 2.0
DENSITY_LO, DENSITY_HI = 0.3, 8.0
CREST_LO, CREST_HI = 1.2, 5.5
CENTROID_LO, CENTROID_HI = 400.0, 4500.0
BANDWIDTH_LO, BANDWIDTH_HI = 200.0, 3500.0
CONTRAST_LO, CONTRAST_HI = 10.0, 35.0
FLATNESS_LO, FLATNESS_HI = 0.001, 0.25
HARM_LO, HARM_HI = 0.25, 0.85
CHROMA_LO, CHROMA_HI = 0.12, 0.40
SUB_LO, SUB_HI = 0.02, 0.55
SUB_CONT_LO, SUB_CONT_HI = 0.0, 0.90
SYNC_LO, SYNC_HI = 0.32, 0.70
PERC_LO, PERC_HI = 0.20, 0.80
CLARITY_LO, CLARITY_HI = 2.0, 9.0
HF_LOG_LO, HF_LOG_HI = -4.0, 0.5
# Shares of energy from 20 Hz up. Mid is the body of hand drums and funk percussion.
# High is the snare crack and hat band that an amen break uses to step off the grid.
MID_LO, MID_HI = 0.18, 0.55
HIGH_SHARE_LO, HIGH_SHARE_HI = 0.04, 0.30


@dataclass
class TrackResult:
    """One file after a scan. `details` explains the scores for the GUI."""

    path: str
    track: str
    bpm: float | None = None
    vibe: str | None = None
    rhythm: str | None = None
    existing_vibe: str = ""
    existing_rhythm: str = ""
    vibe_scores: dict[str, float] = field(default_factory=dict)
    rhythm_scores: dict[str, float] = field(default_factory=dict)
    measurements: dict[str, float] = field(default_factory=dict)
    status: str = STATUS_ERROR
    message: str = ""
    details: str = ""


@dataclass
class Features:
    """Raw measurements for one analysis slice. Scores are derived from these."""

    bpm: float
    rms_mean: float
    rms_std: float
    rel_slope: float
    dynamic_range_db: float
    onset_mean: float
    onset_density: float
    onset_crest: float
    centroid: float
    bandwidth: float
    contrast: float
    flatness: float
    harmonic_ratio: float
    chroma_strength: float
    majorness: float
    minorness: float
    sub_ratio: float
    sub_continuity: float
    beat_regularity: float
    syncopation: float
    swing: float
    ioi_entropy: float
    hf_transient: float
    mid_ratio: float
    high_ratio: float
    percussive_ratio: float
    tempogram_clarity: float
    spec_00: float
    spec_01: float
    spec_02: float
    spec_03: float
    spec_04: float
    spec_05: float
    spec_06: float
    spec_07: float
    spec_08: float
    spec_09: float
    spec_10: float
    spec_11: float
    spec_12: float
    spec_13: float
    spec_14: float
    spec_15: float
    phrase_volatility: float
    pitch_volatility: float
    bass_offbeat: float


@dataclass
class Scaled:
    """The same measurements mapped onto 0..1 with the anchors above."""

    rms: float
    rms_std: float
    drop: float
    dynamic: float
    onset: float
    density: float
    crest: float
    centroid: float
    bandwidth: float
    contrast: float
    flatness: float
    harmonic: float
    chroma: float
    major: float
    minor: float
    sub: float
    sub_cont: float
    regular: float
    sync: float
    swing: float
    ioi_ent: float
    hf: float
    mid: float
    high_share: float
    percussive: float


def default_worker_count() -> int:
    """Two tracks at a time.

    Each worker loads librosa, SciPy, and scikit-learn. Starting one of those
    per core exhausts the Windows paging file on a large folder.
    """

    cpu = os.cpu_count() or 1
    return 1 if cpu < 3 else 2


def log_file_for(paths: list[Path]) -> Path:
    """Session log sits in the folder being scanned."""

    for path in paths:
        if path.is_dir():
            return path / "auto_tagger.log"
    if paths:
        parent = paths[0] if paths[0].is_dir() else paths[0].parent
        return parent / "auto_tagger.log"
    return Path.cwd() / "auto_tagger.log"


def configure_file_log(path: Path) -> Path:
    """Append a debug log. Safe to call again in a worker process."""

    global LAST_LOG_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    resolved = str(path.resolve())
    LAST_LOG_PATH = path
    already = False
    for handler in LOGGER.handlers:
        existing = os.path.normcase(getattr(handler, "baseFilename", ""))
        if existing == os.path.normcase(resolved):
            already = True
            break
    if not already:
        handler = logging.FileHandler(path, encoding="utf-8")
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s pid=%(process)d %(message)s")
        )
        LOGGER.addHandler(handler)
    LOGGER.setLevel(logging.INFO)
    LOGGER.propagate = False
    return path


def collect_audio(paths: list[Path]) -> list[Path]:
    """Return audio files under each folder, plus any audio files passed directly."""

    found: list[Path] = []
    seen: set[str] = set()
    for item in paths:
        if item.is_dir():
            candidates = _scan_directory(item)
        elif item.is_file() and item.suffix.lower() in AUDIO_EXTENSIONS:
            candidates = [item]
        else:
            candidates = []
        for candidate in candidates:
            key = str(candidate.resolve()).lower()
            if key in seen:
                continue
            seen.add(key)
            found.append(candidate)
    return found


def preview_csv_path(root: Path) -> Path:
    """Dry-run report lives in the library folder the user pointed at."""

    folder = root if root.is_dir() else root.parent
    return folder / "tag_preview.csv"


def process_one(task: tuple) -> TrackResult:
    """Analyze one file and, unless this is a dry run, write its tags.

    The tuple is `(path, dry_run, overwrite)`, with an optional `lite` flag and
    an optional rhythm-preset dict. `lite` reads a 15 second slice after a
    memory failure. The preset is pickled with the task so a worker uses the
    same numbers as the window. The pool pickles this function into each worker.
    """

    path_str, dry_run, overwrite = task[0], bool(task[1]), bool(task[2])
    lite = bool(task[3]) if len(task) > 3 else False
    rhythm_presets = task[4] if len(task) > 4 else None
    path = Path(path_str)
    result = TrackResult(path=str(path), track=path.name)
    LOGGER.info("start %s lite=%s", path, lite)
    try:
        comment, grouping = read_tags(path)
        result.existing_vibe = comment.strip()
        result.existing_rhythm = grouping.strip()
        populated = bool(result.existing_vibe) and bool(result.existing_rhythm)

        duration = probe_duration(path)
        samples = load_analysis_slice(path, duration, lite=lite)
        features = extract_features(samples, SAMPLE_RATE)
        del samples
        vibe, vibe_scores = classify_vibe(features)
        rhythm, rhythm_scores = classify_rhythm(features, rhythm_presets)
        result.bpm = features.bpm if features.bpm > 0 else None
        result.vibe = vibe
        result.rhythm = rhythm
        result.vibe_scores = dict(vibe_scores)
        result.rhythm_scores = dict(rhythm_scores)
        result.measurements = {item.name: float(getattr(features, item.name)) for item in fields(Features)}
        result.details = describe_features(features, vibe, rhythm, vibe_scores, rhythm_scores)
        if result.existing_vibe or result.existing_rhythm:
            result.details = (
                f"Existing Comment: {result.existing_vibe or '—'}\n"
                f"Existing Grouping / Comment 2: {result.existing_rhythm or '—'}\n"
                + result.details
            )

        if dry_run or (populated and not overwrite):
            result.status = STATUS_DRY if dry_run else STATUS_SKIPPED
            if populated:
                result.message = (
                    f"Already {result.existing_vibe} / {result.existing_rhythm}. "
                    f"Predicted {vibe} / {rhythm}. Not written."
                )
            else:
                result.message = "Predicted. Nothing written."
            LOGGER.info(
                "done %s %s / %s bpm=%s %s existing=%s/%s",
                path.name,
                vibe,
                rhythm,
                result.bpm,
                result.status,
                result.existing_vibe or "-",
                result.existing_rhythm or "-",
            )
            return result

        write_tags(path, vibe, rhythm)
        result.status = STATUS_TAGGED
        result.message = "Wrote Comment, Grouping, and Comment 2"
        LOGGER.info("wrote %s %s / %s", path.name, vibe, rhythm)
        return result
    except Exception as exc:  # one bad file should not stop the batch
        result.status = STATUS_ERROR
        result.message = _short_error(exc)
        result.details = traceback.format_exc()
        LOGGER.error("failed %s — %s\n%s", path, result.message, result.details)
        return result


def apply_predictions(results: list[TrackResult]) -> int:
    """Write the vibe and rhythm already stored on each result. Returns how many files changed."""

    written = 0
    for result in results:
        if result.status == STATUS_ERROR or not result.vibe or not result.rhythm:
            continue
        if not _known_field(result.vibe, VIBES) or not _known_field(result.rhythm, RHYTHMS):
            continue
        try:
            write_tags(Path(result.path), result.vibe, result.rhythm)
        except Exception as exc:
            result.status = STATUS_ERROR
            result.message = _short_error(exc)
            result.details = traceback.format_exc()
            LOGGER.error("failed %s — %s\n%s", result.path, result.message, result.details)
            continue
        replaced = bool(result.existing_vibe or result.existing_rhythm)
        result.status = STATUS_TAGGED
        if replaced:
            result.message = f"Replaced {result.existing_vibe or '—'} / {result.existing_rhythm or '—'}."
        else:
            result.message = "Wrote Comment, Grouping, and Comment 2."
        LOGGER.info("wrote %s %s / %s", result.track, result.vibe, result.rhythm)
        written += 1
    return written


def run_batch(
    files: list[Path],
    *,
    dry_run: bool,
    overwrite: bool,
    workers: int,
    on_progress=None,
    cancel_event=None,
    log_path: Path | None = None,
    rhythm_presets: dict | None = None,
) -> list[TrackResult]:
    """Analyze files through a small queue.

    Only a few tracks are in the process pool at once. If a worker is killed
    (out of memory, paging file, a DLL that will not load), the unfinished
    files go back on the queue and the run continues with one worker, then
    in-process if that dies too. Memory errors are retried once on a 15 second
    slice. `on_progress(result, done, total)` runs on the caller for finished
    tracks only, so a retry does not add a second row.
    """

    if not files:
        return []
    destination = configure_file_log(log_path or log_file_for(files))
    requested = max(1, workers)
    # Hard ceiling: more than four librosa processes is what exhausted the
    # paging file on a full DJ folder.
    worker_count = min(requested, 4)
    LOGGER.info(
        "session start files=%d requested_workers=%d workers=%d dry_run=%s overwrite=%s log=%s",
        len(files),
        requested,
        worker_count,
        dry_run,
        overwrite,
        destination,
    )
    if worker_count != requested:
        LOGGER.warning(
            "capped workers from %d to %d so SciPy and scikit-learn can load",
            requested,
            worker_count,
        )

    remaining: deque[Path] = deque(files)
    retry_later: deque[Path] = deque()
    results: list[TrackResult] = []
    finished: set[str] = set()
    retried: set[str] = set()
    total = len(files)
    bar = None
    if on_progress is None:
        from tqdm import tqdm

        bar = tqdm(total=total, unit="track", dynamic_ncols=True)

    def emit(result: TrackResult) -> None:
        if result.path in finished:
            return
        finished.add(result.path)
        results.append(result)
        if bar is not None:
            bar.update(1)
            bar.set_postfix_str(result.track[:42], refresh=False)
        if on_progress is not None:
            on_progress(result, len(finished), total)

    def hold_for_retry(path: Path, message: str) -> None:
        key = str(path)
        if key in retried:
            LOGGER.error("giving up on %s after retry — %s", path, message)
            emit(
                TrackResult(
                    path=key,
                    track=path.name,
                    status=STATUS_ERROR,
                    message=message,
                    details=(
                        f"{message}\n\n"
                        "This file was tried again on its own with a shorter slice. "
                        f"The full traceback is in {destination}"
                    ),
                )
            )
            return
        retried.add(key)
        retry_later.append(path)
        LOGGER.warning("queued retry %s — %s", path, message)

    try:
        passes = 0
        while remaining and passes < 4:
            if cancel_event is not None and cancel_event.is_set():
                LOGGER.info("cancel requested, %d file(s) not started", len(remaining))
                break
            passes += 1
            if worker_count <= 0:
                LOGGER.warning("running %d file(s) in-process", len(remaining))
                _drain_in_process(
                    remaining,
                    dry_run=dry_run,
                    overwrite=overwrite,
                    lite=False,
                    rhythm_presets=rhythm_presets,
                    cancel_event=cancel_event,
                    emit=emit,
                    hold_for_retry=hold_for_retry,
                )
                break
            state = _drain_with_pool(
                remaining,
                worker_count=worker_count,
                dry_run=dry_run,
                overwrite=overwrite,
                rhythm_presets=rhythm_presets,
                log_path=destination,
                cancel_event=cancel_event,
                emit=emit,
                hold_for_retry=hold_for_retry,
            )
            if state != "broken":
                break
            if worker_count == 1:
                worker_count = 0
                LOGGER.error("the last worker was killed. The rest of the queue will run in this process.")
            else:
                worker_count = 1
                LOGGER.error("a worker was killed. Continuing the queue with 1 worker. %d left", len(remaining))
            gc.collect()
            time.sleep(1.0)

        if retry_later and not (cancel_event is not None and cancel_event.is_set()):
            LOGGER.info("in-process retry for %d file(s) that ran out of memory", len(retry_later))
            gc.collect()
            _drain_in_process(
                retry_later,
                dry_run=dry_run,
                overwrite=overwrite,
                lite=True,
                rhythm_presets=rhythm_presets,
                cancel_event=cancel_event,
                emit=emit,
                hold_for_retry=hold_for_retry,
            )
    finally:
        if bar is not None:
            bar.close()
    errors = sum(1 for result in results if result.status == STATUS_ERROR)
    for result in sorted(results, key=lambda item: item.track.lower()):
        LOGGER.info(
            "result %s bpm=%s vibe=%s rhythm=%s status=%s",
            result.track,
            _format_bpm(result.bpm) or "-",
            result.vibe or "-",
            result.rhythm or "-",
            result.status,
        )
    LOGGER.info("session done finished=%d errors=%d log=%s", len(results), errors, destination)
    return results


def _worker_init(log_path: str) -> None:
    """Runs once in each pool process, before any track is decoded."""

    _limit_numeric_threads()
    configure_file_log(Path(log_path))
    LOGGER.info("worker ready")


def _drain_with_pool(
    remaining: deque[Path],
    *,
    worker_count: int,
    dry_run: bool,
    overwrite: bool,
    rhythm_presets: dict | None,
    log_path: Path,
    cancel_event,
    emit,
    hold_for_retry,
) -> str:
    """Pull from `remaining` until it is empty. Returns "broken" if a worker dies."""

    context = multiprocessing.get_context("spawn")
    executor = ProcessPoolExecutor(
        max_workers=worker_count,
        mp_context=context,
        max_tasks_per_child=4,
        initializer=_worker_init,
        initargs=(str(log_path),),
    )
    inflight: dict = {}
    state = "ok"
    try:
        while remaining or inflight:
            if cancel_event is not None and cancel_event.is_set():
                LOGGER.info("cancel requested with %d waiting and %d in flight", len(remaining), len(inflight))
                break
            while remaining and len(inflight) < worker_count:
                path = remaining.popleft()
                future = executor.submit(
                    process_one, (str(path), dry_run, overwrite, False, rhythm_presets)
                )
                inflight[future] = path
            if not inflight:
                break
            try:
                done, _pending = wait(set(inflight), timeout=0.25, return_when=FIRST_COMPLETED)
            except BrokenProcessPool as exc:
                LOGGER.error("pool broke while waiting — %s", exc)
                for path in inflight.values():
                    remaining.appendleft(path)
                inflight.clear()
                state = "broken"
                break
            for future in done:
                path = inflight.pop(future)
                try:
                    result = future.result()
                except Exception as exc:
                    # A killed worker breaks every future still in the pool.
                    # Put those tracks back on the queue instead of marking them failed.
                    if isinstance(exc, BrokenProcessPool) or "terminated abruptly" in str(exc).lower():
                        LOGGER.error("worker terminated while reading %s — %s", path, exc)
                        remaining.appendleft(path)
                        for other in inflight.values():
                            remaining.appendleft(other)
                        inflight.clear()
                        state = "broken"
                        break
                    LOGGER.exception("no result for %s", path)
                    emit(
                        TrackResult(
                            path=str(path),
                            track=path.name,
                            status=STATUS_ERROR,
                            message=_short_error(exc),
                            details=traceback.format_exc(),
                        )
                    )
                    continue
                if result.status == STATUS_ERROR and _is_retryable(result.message):
                    hold_for_retry(path, result.message)
                else:
                    emit(result)
            if state == "broken":
                break
    finally:
        for future in inflight:
            future.cancel()
        # A dead pool must not be joined; the replacement pool is started by the caller.
        try:
            executor.shutdown(wait=state != "broken", cancel_futures=True)
        except Exception:
            LOGGER.exception("pool shutdown failed")
    return state


def _drain_in_process(
    remaining: deque[Path],
    *,
    dry_run: bool,
    overwrite: bool,
    lite: bool,
    rhythm_presets: dict | None,
    cancel_event,
    emit,
    hold_for_retry,
) -> None:
    """One file at a time in this process. Used after the pool has run out of memory."""

    while remaining:
        if cancel_event is not None and cancel_event.is_set():
            LOGGER.info("cancel requested, %d file(s) left in the in-process queue", len(remaining))
            return
        path = remaining.popleft()
        gc.collect()
        LOGGER.info("in-process %s lite=%s", path.name, lite)
        result = process_one((str(path), dry_run, overwrite, lite, rhythm_presets))
        if result.status == STATUS_ERROR and _is_retryable(result.message) and not lite:
            hold_for_retry(path, result.message)
        else:
            emit(result)


def _is_retryable(message: str) -> bool:
    """True when the failure is memory pressure, not a bad file."""

    text = message.lower()
    markers = (
        "memoryerror",
        "unable to allocate",
        "out of memory",
        "paging file",
        "not enough memory",
        "dll load failed",
        "terminated abruptly",
        "brokenprocesspool",
    )
    return any(marker in text for marker in markers)


def _short_error(exc: BaseException) -> str:
    text = str(exc).strip() or exc.__class__.__name__
    text = " ".join(text.split())
    if len(text) > 500:
        return text[:497] + "..."
    return text


def write_preview_csv(destination: Path, results: list[TrackResult]) -> None:
    """Save the dry-run table. UTF-8 BOM so Excel opens non-ASCII filenames."""

    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=["track", "path", "bpm", "vibe", "rhythm", "status", "message", "details"],
        )
        writer.writeheader()
        for result in results:
            writer.writerow(
                {
                    "track": result.track,
                    "path": result.path,
                    "bpm": _format_bpm(result.bpm),
                    "vibe": result.vibe or "",
                    "rhythm": result.rhythm or "",
                    "status": result.status,
                    "message": result.message,
                    "details": result.details,
                }
            )


def apply_display_names(results: list[TrackResult], roots: list[Path]) -> None:
    """Show paths relative to the folder the user selected, when that fits."""

    directories = [root for root in roots if root.is_dir()]
    for result in results:
        path = Path(result.path)
        display = path.name
        for root in directories:
            try:
                display = str(path.relative_to(root))
                break
            except ValueError:
                continue
        result.track = display


def probe_duration(path: Path) -> float:
    """Length in seconds, without decoding the whole file."""

    try:
        from mutagen import File as MutagenFile

        audio = MutagenFile(path)
        length = getattr(getattr(audio, "info", None), "length", None)
        if length and length > 0:
            return float(length)
    except Exception:
        pass
    try:
        import soundfile as sf

        return float(sf.info(str(path)).duration)
    except Exception:
        pass
    probed = _ffprobe_duration(path)
    if probed and probed > 0:
        return probed
    raise RuntimeError(f"Could not read the duration of {path.name}")


def slice_bounds(duration: float) -> tuple[float, float]:
    """Offset and length of the analysis window.

    Tracks shorter than 60 seconds are analyzed in full. Longer tracks use
    60 seconds starting at 35% of the duration, pulled back if that would
    run past the end.
    """

    if duration <= SLICE_SECONDS + 0.25:
        return 0.0, max(duration, 0.0)
    start = duration * SLICE_START_RATIO
    if start + SLICE_SECONDS > duration:
        start = max(0.0, duration - SLICE_SECONDS)
    return start, SLICE_SECONDS


def load_analysis_slice(path: Path, duration: float, *, lite: bool = False) -> np.ndarray:
    """Load the middle slice as mono float32 at 22050 Hz.

    soundfile reads just that window and downmixes it immediately, so a stereo
    file is not kept as a second copy. ffmpeg is next because it resamples in
    another process and only hands back mono samples. librosa.load is last: it
    allocates the stereo buffer first, which is the 22 MiB failure in the log
    when the machine is already low on memory. `lite` uses 15 seconds.
    """

    start, length = slice_bounds(duration)
    if lite:
        length = min(length if length > 0 else 15.0, 15.0)
        LOGGER.info("lite slice %s offset=%.2f length=%.2f", path.name, start, length)
    else:
        LOGGER.info("slice %s offset=%.2f length=%.2f", path.name, start, length)
    minimum = int(SAMPLE_RATE * 0.5)
    errors: list[str] = []
    memory_hit = False
    loaders = (
        ("soundfile", _load_with_soundfile),
        ("ffmpeg", _load_with_ffmpeg),
        ("librosa", _load_with_librosa),
    )
    for name, loader in loaders:
        if name == "librosa" and (lite or memory_hit):
            LOGGER.info("skipping librosa for %s after memory pressure", path.name)
            continue
        try:
            samples = loader(path, start, length)
        except Exception as exc:
            LOGGER.warning("%s could not decode %s — %s", name, path.name, _short_error(exc))
            errors.append(f"{name}: {_short_error(exc)}")
            if _is_memory_failure(exc):
                memory_hit = True
                gc.collect()
            continue
        if samples.size >= minimum:
            LOGGER.info("decoded %s with %s samples=%d", path.name, name, samples.size)
            return np.ascontiguousarray(samples, dtype=np.float32)
        errors.append(f"{name}: only {samples.size} samples")
    if memory_hit and not lite:
        LOGGER.warning("retrying %s with a 15s slice", path.name)
        gc.collect()
        return load_analysis_slice(path, duration, lite=True)
    detail = " | ".join(errors) if errors else "no samples"
    if memory_hit:
        raise MemoryError(
            f"Out of memory decoding {path.name}. Tried a shorter slice as well. "
            f"Set Workers to 1 and close other programs. {detail}"
        )
    raise RuntimeError(f"Could not decode {path.name}. {detail}")


def _is_memory_failure(exc: BaseException) -> bool:
    if isinstance(exc, MemoryError):
        return True
    return _is_retryable(str(exc))


def extract_features(samples: np.ndarray, sample_rate: int) -> Features:
    """Measure energy, tone, and groove on one mono slice."""

    import librosa

    _quiet_audio_warnings()
    y = np.ascontiguousarray(np.squeeze(samples), dtype=np.float32)
    if y.ndim != 1:
        y = np.mean(y, axis=-1).astype(np.float32, copy=False)
    if y.size < N_FFT:
        y = np.pad(y, (0, N_FFT - y.size))

    rms = np.squeeze(librosa.feature.rms(y=y, frame_length=N_FFT, hop_length=HOP_LENGTH))
    rms = np.atleast_1d(rms.astype(np.float64))
    rms_mean = float(np.mean(rms))
    rms_std = float(np.std(rms))
    rel_slope = _relative_slope(rms, sample_rate)
    low, high = np.percentile(rms, [5, 95])
    dynamic_range_db = float(20.0 * math.log10((high + 1e-9) / (low + 1e-9)))

    centroid_frames = np.squeeze(
        librosa.feature.spectral_centroid(y=y, sr=sample_rate, hop_length=HOP_LENGTH)
    )
    centroid_frames = np.atleast_1d(np.asarray(centroid_frames, dtype=np.float64))
    centroid = float(np.mean(centroid_frames)) if centroid_frames.size else 0.0
    phrase_volatility, pitch_volatility = _phrase_volatility(rms, centroid_frames)
    bandwidth = _feature_mean(
        librosa.feature.spectral_bandwidth(y=y, sr=sample_rate, hop_length=HOP_LENGTH)
    )
    contrast = float(
        np.mean(librosa.feature.spectral_contrast(y=y, sr=sample_rate, hop_length=HOP_LENGTH))
    )
    flatness = _feature_mean(librosa.feature.spectral_flatness(y=y, hop_length=HOP_LENGTH))

    harmonic, percussive, harmonic_ratio, percussive_ratio = _harmonic_split(y)
    # Onsets are measured on the percussive split so a steady tone or chord
    # does not look like a drum roll. Groove, density, and crest use that envelope.
    onset_env = np.squeeze(
        librosa.onset.onset_strength(y=percussive, sr=sample_rate, hop_length=HOP_LENGTH)
    )
    onset_env = np.atleast_1d(onset_env.astype(np.float64))
    onset_mean = float(np.mean(onset_env))
    onset_crest = float(np.percentile(onset_env, 95) / (onset_mean + 1e-9))
    onset_times = _percussive_onsets(onset_env, sample_rate, librosa)
    seconds = max(y.size / float(sample_rate), 1e-6)
    onset_density = float(len(onset_times) / seconds)

    chroma = librosa.feature.chroma_stft(y=harmonic, sr=sample_rate, hop_length=HOP_LENGTH)
    chroma_mean = np.mean(np.asarray(chroma, dtype=np.float64), axis=1)
    chroma_strength = float(np.max(chroma_mean) / (np.sum(chroma_mean) + 1e-9))
    majorness = _best_profile_corr(chroma_mean, _MAJOR_PROFILE)
    minorness = _best_profile_corr(chroma_mean, _MINOR_PROFILE)

    magnitudes = np.abs(librosa.stft(y, n_fft=N_FFT, hop_length=HOP_LENGTH))
    freqs = librosa.fft_frequencies(sr=sample_rate, n_fft=N_FFT)
    sub_ratio, sub_continuity = _sub_bass(magnitudes, freqs)
    mid_ratio, high_ratio = _band_shares(magnitudes, freqs)
    spectrum = _spectrum_shares(magnitudes, freqs)
    hf_transient = _high_frequency_flux(magnitudes, freqs)

    bpm, beat_regularity, syncopation, clarity, beats = _groove(onset_env, sample_rate, librosa)
    bass_env = _low_band_envelope(magnitudes, freqs)
    bass_offbeat = _syncopation(bass_env, beats)
    intervals = np.diff(np.asarray(onset_times, dtype=np.float64))
    swing = _swing_index(intervals)
    ioi_entropy = _interval_entropy(intervals)
    # Fewer than four real attacks is not a groove. Drop the tempo estimate
    # so a pad or a fade is not labeled as a steady 4/4.
    if onset_times.size < 4:
        bpm = 0.0
        beat_regularity = 0.0
        syncopation = 0.5
        swing = 0.0
        ioi_entropy = 0.0

    return Features(
        bpm=_finite(bpm),
        rms_mean=_finite(rms_mean),
        rms_std=_finite(rms_std),
        rel_slope=_finite(rel_slope),
        dynamic_range_db=_finite(dynamic_range_db),
        onset_mean=_finite(onset_mean),
        onset_density=_finite(onset_density),
        onset_crest=_finite(onset_crest, 1.0),
        centroid=_finite(centroid),
        bandwidth=_finite(bandwidth),
        contrast=_finite(contrast),
        flatness=_finite(flatness),
        harmonic_ratio=_finite(harmonic_ratio, 0.5),
        chroma_strength=_finite(chroma_strength),
        majorness=_finite(majorness),
        minorness=_finite(minorness),
        sub_ratio=_finite(sub_ratio),
        sub_continuity=_finite(sub_continuity),
        beat_regularity=float(np.clip(_finite(beat_regularity), 0.0, 1.0)),
        syncopation=float(np.clip(_finite(syncopation, 0.5), 0.0, 1.0)),
        swing=float(np.clip(_finite(swing), 0.0, 1.0)),
        ioi_entropy=float(np.clip(_finite(ioi_entropy), 0.0, 1.0)),
        hf_transient=_finite(hf_transient),
        mid_ratio=_finite(mid_ratio),
        high_ratio=_finite(high_ratio),
        percussive_ratio=float(np.clip(_finite(percussive_ratio, 0.5), 0.0, 1.0)),
        tempogram_clarity=_finite(clarity, 1.0),
        **{f"spec_{index:02d}": _finite(spectrum[index]) for index in range(SPECTRUM_BANDS)},
        phrase_volatility=float(np.clip(_finite(phrase_volatility), 0.0, 2.0)),
        pitch_volatility=float(np.clip(_finite(pitch_volatility), 0.0, 2.0)),
        bass_offbeat=float(np.clip(_finite(bass_offbeat, 0.5), 0.0, 1.0)),
    )


def classify_vibe(features: Features) -> tuple[str, dict[str, float]]:
    """Pick the vibe, or two of them when the runner-up is within 10%.

    Vibe is the emotion. Harmony splits warm from dark at the same loudness.
    Phrase volatility splits warm (even) from peak (a drop). A falling contour
    with medium phrase movement is release. A strict loop whose pitch still
    moves is hypnotic. Low tension with little phrase movement is chill, even
    when the minute is full of parts.

    Base scores are weighted sums of normalized features. The gates underneath
    add a fixed bonus when a definition is clearly met:

    - release: RMS falls by at least 2.5% of its mean every second
    - peak: RMS >= 0.13, onset strength >= 1.1, centroid >= 1600 Hz, and dynamic
      range >= 12 dB. A loud but flat wall is not a peak.
    - chill: RMS <= 0.04 and fewer than 1.5 percussive onsets per second
    - hypnotic: either a quiet steady loop (regularity >= 0.50, RMS std <= 0.015,
      RMS between 0.045 and 0.13, major lean below 0.62) or a loud flat wall
      (dynamic range <= 9 dB, slope near zero, flatness <= 0.015, regularity >= 0.50)
    - dark: noisy/dull (centroid <= 1600 Hz, flatness >= 0.015, major lean < 0.62,
      RMS >= 0.04, harmonic ratio < 0.85), or brooding and inharmonic
      (centroid <= 1200 Hz, flatness >= 0.02, major lean < 0.50, RMS >= 0.025,
      harmonic ratio < 0.92), or a low atonal body with no drum pattern
      (centroid <= 600 Hz, major lean < 0.25, minor lean < 0.30, RMS >= 0.03,
      harmonic ratio >= 0.55, onset density <= 1.2 /s). That last case also
      takes 0.80 off chill, so a dissonant sub does not read as a soft pad.
    - warm: a clear major chord (harmonic ratio >= 0.55, major lean >= 0.60,
      centroid 250..3200 Hz, flatness <= 0.04, RMS >= 0.04), or an open harmonic
      color that is neither major nor minor (both leans below 0.25) with a bright
      centroid and real dynamic range. Dub chords often miss the major profile.
    """

    scaled = _scale(features)
    mid_level = _bump(scaled.rms, 0.40, 0.22)
    warmth_band = _bump(features.centroid, 1300.0, 900.0)
    scores = {
        "warm": (
            1.30 * scaled.harmonic
            + 1.10 * scaled.chroma
            + 1.20 * scaled.major
            + 1.40 * warmth_band
            + 0.50 * scaled.contrast
            + 0.40 * _bump(scaled.rms, 0.45, 0.25)
            - 0.80 * scaled.flatness
        ),
        "chill": (
            1.70 * (1.0 - scaled.rms)
            + 1.20 * (1.0 - scaled.density)
            + 0.80 * (1.0 - scaled.onset)
            + 0.40 * (1.0 - scaled.flatness)
            + 0.30 * scaled.harmonic
        ),
        "hypnotic": (
            1.50 * scaled.regular
            + 1.20 * (1.0 - scaled.rms_std)
            + 1.00 * mid_level
            + 0.70 * scaled.harmonic
            + 0.40 * scaled.sub_cont
            - 0.50 * scaled.dynamic
        ),
        "dark": (
            1.20 * (1.0 - scaled.centroid) * scaled.flatness
            + 1.10 * scaled.flatness
            + 0.80 * scaled.minor * (1.0 - scaled.major)
            + 0.50 * (1.0 - scaled.chroma)
        ),
        "peak": (
            1.60 * scaled.rms
            + 1.30 * scaled.onset
            + 0.90 * scaled.centroid
            + 0.70 * scaled.density
            + 0.40 * scaled.bandwidth
        ),
        "release": (
            2.20 * scaled.drop
            + 0.70 * scaled.harmonic
            + 0.40 * scaled.chroma
            + 0.30 * (1.0 - scaled.onset)
        ),
    }
    if features.rel_slope <= -0.025:
        scores["release"] += 1.40
    if (
        features.rms_mean >= 0.13
        and features.onset_mean >= 1.1
        and features.centroid >= 1600.0
        and features.dynamic_range_db >= 12.0
    ):
        scores["peak"] += 1.00
    if (
        features.dynamic_range_db <= 9.0
        and abs(features.rel_slope) <= 0.008
        and features.beat_regularity >= 0.50
        and features.flatness <= 0.015
        and features.rms_mean >= 0.12
    ):
        scores["hypnotic"] += 1.20
        scores["peak"] -= 1.20
    if features.rms_mean <= 0.04 and features.onset_density <= 1.5:
        scores["chill"] += 1.10
    if (
        features.beat_regularity >= 0.50
        and features.rms_std <= 0.015
        and 0.045 <= features.rms_mean <= 0.13
        and features.majorness < 0.62
    ):
        scores["hypnotic"] += 0.90
    if (
        features.centroid <= 1600.0
        and features.flatness >= 0.015
        and features.majorness < 0.62
        and features.rms_mean >= 0.04
        and features.harmonic_ratio < 0.85
    ):
        scores["dark"] += 1.35
    if (
        features.centroid <= 1200.0
        and features.flatness >= 0.02
        and features.majorness < 0.50
        and features.rms_mean >= 0.025
        and features.harmonic_ratio < 0.92
    ):
        scores["dark"] += 2.20
    if (
        features.centroid <= 600.0
        and features.majorness < 0.25
        and features.minorness < 0.30
        and features.rms_mean >= 0.03
        and features.harmonic_ratio >= 0.55
        and features.onset_density <= 1.2
    ):
        scores["dark"] += 3.30
        scores["chill"] -= 0.80
    if (
        features.harmonic_ratio >= 0.55
        and features.majorness >= 0.60
        and 250.0 <= features.centroid <= 3200.0
        and features.flatness <= 0.04
        and features.rms_mean >= 0.04
    ):
        scores["warm"] += 1.25
    if (
        features.harmonic_ratio >= 0.72
        and features.majorness < 0.25
        and features.minorness < 0.25
        and features.flatness <= 0.04
        and features.centroid >= 1600.0
        and features.dynamic_range_db >= 12.0
        and features.onset_density >= 2.0
    ):
        scores["warm"] += 2.90
        scores["peak"] -= 0.90
    # Phrase movement is the emotion the loudness number cannot see.
    if features.phrase_volatility <= 0.14 and features.harmonic_ratio >= 0.55 and features.rms_mean >= 0.06:
        scores["warm"] += 1.35
        scores["peak"] -= 0.80
    if features.phrase_volatility <= 0.14 and features.rel_slope <= 0.008 and features.rms_mean <= 0.22:
        scores["chill"] += 1.15
    if (
        features.beat_regularity >= 0.55
        and features.pitch_volatility >= 0.10
        and features.phrase_volatility >= 0.10
    ):
        scores["hypnotic"] += 1.50
    if features.phrase_volatility >= 0.22 and features.rms_mean >= 0.10:
        scores["peak"] += 1.40
    if -0.04 <= features.rel_slope <= -0.008 and 0.10 <= features.phrase_volatility <= 0.32:
        scores["release"] += 1.25
    return _choose_field(scores, VIBE_TIEBREAK), scores


def classify_rhythm(
    features: Features, presets: dict | None = None
) -> tuple[str, dict[str, float]]:
    """Pick the rhythm, or two of them when the runner-up is within 10%.

    The six labels are patterns, not genres. Base scores stay fixed. The preset
    for each rhythm decides which measurements count as a match and how many
    points that match is worth. Rolling steps aside when driving, bouncy, or
    broken already match. Percussive steps aside when broken matches.
    """

    scaled = _scale(features)
    scores = {
        "driving": (
            1.80 * scaled.regular
            + 1.10 * scaled.crest * scaled.regular
            + 0.70 * scaled.sub
            + 0.60 * (1.0 - scaled.sync)
            + 0.40 * (1.0 - scaled.swing)
            + 0.35 * (1.0 - scaled.ioi_ent)
            + 0.80 * (1.0 - _unit(features.bass_offbeat, 0.25, 0.70))
        ),
        "rolling": (
            1.70 * scaled.sub
            + 1.50 * scaled.sub_cont
            + 0.60 * scaled.regular
            + 0.50 * (1.0 - scaled.crest)
            + 0.30 * scaled.mid
            + 0.90 * _unit(features.bass_offbeat, 0.35, 0.75)
        ),
        "bouncy": (
            1.40 * scaled.swing
            + 0.70 * scaled.sync
            + 1.30 * _unit(features.bass_offbeat, 0.35, 0.80)
            + 0.70 * scaled.sub * (1.0 - 0.55 * scaled.sub_cont)
            + 0.50 * scaled.regular
        ),
        "broken": (
            1.40 * scaled.high_share * scaled.crest
            + 1.10 * scaled.ioi_ent
            + (0.90 * (1.0 - scaled.regular) + 0.50 * scaled.sync) * _unit(features.onset_density, 1.8, 5.0)
        ),
        "minimal": (
            1.50 * (1.0 - scaled.density)
            + 1.20 * scaled.crest
            + 0.40 * (1.0 - scaled.onset)
        ),
        "percussive": (
            1.70 * scaled.mid
            + 1.10 * scaled.density
            + 0.80 * scaled.percussive
            + 0.50 * (1.0 - scaled.high_share)
        ),
    }
    values = normalize_presets(presets)
    gates = rhythm_gates(features, values)
    for rhythm, matched in gates.items():
        if not matched:
            continue
        scores[rhythm] += float(values[rhythm]["bonus"])
        for key, amount in values[rhythm].items():
            if not key.startswith("pull_"):
                continue
            target = key.removeprefix("pull_")
            if target in scores:
                scores[target] -= float(amount)
    return _choose_field(scores, RHYTHM_TIEBREAK), scores


def describe_features(
    features: Features,
    vibe: str,
    rhythm: str,
    vibe_scores: dict[str, float],
    rhythm_scores: dict[str, float],
) -> str:
    """Short explanation shown when a row is selected in the window."""

    vibe_line = ", ".join(f"{name} {vibe_scores[name]:.2f}" for name in VIBES)
    rhythm_line = ", ".join(f"{name} {rhythm_scores[name]:.2f}" for name in RHYTHMS)
    return (
        f"Slice: {SLICE_SECONDS:.0f}s starting at {SLICE_START_RATIO:.0%} of the track, "
        f"{SAMPLE_RATE} Hz mono\n"
        f"BPM {features.bpm:.1f}   RMS {features.rms_mean:.3f}   "
        f"RMS change/s {features.rel_slope:+.3f}   dynamic range {features.dynamic_range_db:.1f} dB\n"
        f"Centroid {features.centroid:.0f} Hz   flatness {features.flatness:.3f}   "
        f"harmonic {features.harmonic_ratio:.2f}   major {features.majorness:.2f}   "
        f"minor {features.minorness:.2f}\n"
        f"Onsets {features.onset_density:.2f}/s   crest {features.onset_crest:.2f}   "
        f"sub-bass {features.sub_ratio:.2f}   sub continuity {features.sub_continuity:.2f}\n"
        f"Mid band {features.mid_ratio:.2f}   high band {features.high_ratio:.2f}   "
        f"percussive ratio {features.percussive_ratio:.2f}\n"
        f"Regularity {features.beat_regularity:.2f}   syncopation {features.syncopation:.2f}   "
        f"swing {features.swing:.2f}   off-bar bass {features.bass_offbeat:.2f}   "
        f"IOI entropy {features.ioi_entropy:.2f}\n"
        f"Phrase volatility {features.phrase_volatility:.2f}   "
        f"pitch volatility {features.pitch_volatility:.2f}   "
        f"HF flux {features.hf_transient:.4f}\n"
        f"Vibe scores: {vibe_line}\n"
        f"Rhythm scores: {rhythm_line}\n"
        f"Chosen {vibe} / {rhythm}"
    )


def read_tags(path: Path) -> tuple[str, str]:
    """Return (comment, grouping). Grouping also counts a populated Comment 2."""

    ext = path.suffix.lower()
    if ext == ".mp3":
        return _read_mp3(path)
    if ext == ".wav":
        return _read_wave(path)
    if ext in {".aiff", ".aif"}:
        return _read_aiff(path)
    if ext == ".flac":
        return _read_flac(path)
    if ext == ".m4a":
        return _read_mp4(path)
    return "", ""


def write_tags(path: Path, vibe: str, rhythm: str) -> None:
    """Write the two labels. Artwork, BPM, key, title, and artist are not edited.

    ID3 files are saved as v2.3 because Traktor Pro 4 reads COMM and TIT1 there.
    UTF-16 is used for the text frames so the v2.3 file stays valid.
    """

    if not _known_field(vibe, VIBES) or not _known_field(rhythm, RHYTHMS):
        raise RuntimeError(f"Refusing to write labels outside the vocabulary: {vibe}, {rhythm}")
    ext = path.suffix.lower()
    if ext == ".mp3":
        _write_mp3(path, vibe, rhythm)
    elif ext == ".wav":
        _write_wave(path, vibe, rhythm)
    elif ext in {".aiff", ".aif"}:
        _write_aiff(path, vibe, rhythm)
    elif ext == ".flac":
        _write_flac(path, vibe, rhythm)
    elif ext == ".m4a":
        _write_mp4(path, vibe, rhythm)
    else:
        raise RuntimeError(f"Unsupported file type: {ext}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="auto_tagger",
        description=(
            "Analyze a music folder and write a Vibe (Comment) and a Rhythm "
            "(Grouping and Comment 2) for Traktor Pro 4. With no arguments, a window opens."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  python auto_tagger.py\n"
            "  python auto_tagger.py --path D:\\DJ\\house --dry-run --workers 4\n"
            "  python auto_tagger.py --path D:\\DJ\\house --overwrite\n"
        ),
    )
    parser.add_argument("--path", type=Path, help="Music folder to scan, including subfolders")
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Analyze and write tag_preview.csv without modifying audio files",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Replace Comment and Grouping even when both are already filled in",
    )
    parser.add_argument(
        "--workers",
        type=_positive_int,
        default=None,
        help=f"Analysis processes (default: {default_worker_count()})",
    )
    parser.add_argument("--gui", action="store_true", help="Open the window instead of the CLI")
    return parser


def main(argv: list[str] | None = None) -> int:
    if sys.version_info < (3, 10):
        print("Python 3.10 or newer is required.", file=sys.stderr)
        return 2
    _configure_stdio()
    args = build_parser().parse_args(argv)
    if args.gui or args.path is None:
        from auto_tagger_gui import launch_gui

        launch_gui(
            initial_path=args.path,
            workers=args.workers,
            dry_run=True if args.path is None else args.dry_run,
            overwrite=args.overwrite,
        )
        return 0
    try:
        return run_cli(args)
    except KeyboardInterrupt:
        print("\nStopped.", file=sys.stderr)
        return 130


def run_cli(args: argparse.Namespace) -> int:
    root = args.path.expanduser()
    if not root.exists():
        print(f"Path not found: {root}", file=sys.stderr)
        return 2
    files = collect_audio([root])
    if not files:
        print(f"No audio files under {root}")
        return 0
    workers = args.workers or default_worker_count()
    used = min(max(1, workers), 4)
    mode = "Preview" if args.dry_run else "Tagging"
    log_path = log_file_for([root])
    worker_note = f"{used}" if used == workers else f"{used} (capped from {workers})"
    print(f"{mode} {len(files)} file(s) with {worker_note} worker(s)")
    print(f"Window: {SLICE_SECONDS:.0f}s from {SLICE_START_RATIO:.0%} of each track")
    print(f"Log: {log_path}")
    results = run_batch(
        files,
        dry_run=args.dry_run,
        overwrite=args.overwrite,
        workers=workers,
        log_path=log_path,
    )
    apply_display_names(results, [root])
    _sort_results(results)
    print()
    print(_format_table(results))
    print()
    print(_summarize(results))
    if args.dry_run:
        destination = preview_csv_path(root)
        write_preview_csv(destination, results)
        print(f"Saved {destination}")
    errors = sum(1 for result in results if result.status == STATUS_ERROR)
    return 1 if errors else 0


def _scan_directory(root: Path) -> list[Path]:
    found: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            if Path(name).suffix.lower() in AUDIO_EXTENSIONS:
                found.append(Path(dirpath) / name)
    return found


def _load_with_soundfile(path: Path, start: float, length: float) -> np.ndarray:
    """Read only the analysis window and collapse to mono before resampling."""

    import soundfile as sf

    info = sf.info(str(path))
    native_rate = int(info.samplerate)
    if native_rate <= 0:
        raise RuntimeError(f"soundfile could not read the sample rate of {path.name}")
    start_frame = max(0, int(start * native_rate))
    want = max(1, int((length if length > 0 else SLICE_SECONDS) * native_rate))
    # One second at a time. A full 60s stereo buffer is the 22 MiB allocation
    # that failed on long MP3s; downmixing each second keeps the peak small.
    chunk = max(native_rate, 1)
    pieces: list[np.ndarray] = []
    got = 0
    with sf.SoundFile(str(path)) as handle:
        if start_frame >= handle.frames:
            start_frame = max(0, handle.frames - want)
        handle.seek(start_frame)
        while got < want:
            block = handle.read(min(chunk, want - got), dtype="float32", always_2d=True)
            if block.size == 0:
                break
            if block.shape[1] == 1:
                pieces.append(np.ascontiguousarray(block[:, 0]))
            else:
                pieces.append(np.mean(block, axis=1, dtype=np.float32))
            got += int(block.shape[0])
            del block
    if not pieces:
        raise RuntimeError(f"soundfile returned no audio for {path.name}")
    mono = pieces[0] if len(pieces) == 1 else np.concatenate(pieces)
    if native_rate == SAMPLE_RATE:
        return mono
    import librosa

    _quiet_audio_warnings()
    resampled = librosa.resample(mono, orig_sr=native_rate, target_sr=SAMPLE_RATE)
    del mono
    return np.ascontiguousarray(resampled, dtype=np.float32)


def _load_with_librosa(path: Path, start: float, length: float) -> np.ndarray:
    import librosa

    _quiet_audio_warnings()
    duration = length if length > 0 else None
    samples, _sr = librosa.load(
        path,
        sr=SAMPLE_RATE,
        mono=True,
        offset=start,
        duration=duration,
    )
    return np.ascontiguousarray(np.squeeze(samples), dtype=np.float32)


def _load_with_ffmpeg(path: Path, start: float, length: float) -> np.ndarray:
    command = [
        "ffmpeg",
        "-nostdin",
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{start:.3f}",
        "-t",
        f"{max(length, 0.5):.3f}",
        "-i",
        str(path),
        "-vn",
        "-ac",
        "1",
        "-ar",
        str(SAMPLE_RATE),
        "-f",
        "f32le",
        "pipe:1",
    ]
    try:
        completed = _run_hidden(command)
    except FileNotFoundError as exc:
        raise RuntimeError(
            "ffmpeg is not on PATH. It is only needed when soundfile cannot decode the file (usually M4A/AAC). "
            "Install ffmpeg, then open a new terminal."
        ) from exc
    if completed.returncode != 0 or not completed.stdout:
        detail = completed.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(detail or "ffmpeg could not decode this file")
    raw = completed.stdout
    raw = raw[: len(raw) - (len(raw) % 4)]
    samples = np.frombuffer(raw, dtype="<f4").copy()
    if samples.size == 0:
        raise RuntimeError("ffmpeg returned no audio")
    return samples


def _ffprobe_duration(path: Path) -> float | None:
    command = [
        "ffprobe",
        "-v",
        "error",
        "-show_entries",
        "format=duration",
        "-of",
        "default=nw=1:nk=1",
        str(path),
    ]
    try:
        completed = _run_hidden(command)
    except FileNotFoundError:
        return None
    if completed.returncode != 0:
        return None
    text = completed.stdout.decode("utf-8", errors="replace").strip()
    try:
        return float(text)
    except ValueError:
        return None


def _run_hidden(command: list[str]) -> subprocess.CompletedProcess[bytes]:
    kwargs: dict = {"capture_output": True, "check": False}
    if sys.platform == "win32":
        kwargs["creationflags"] = subprocess.CREATE_NO_WINDOW
    return subprocess.run(command, **kwargs)


def _quiet_audio_warnings() -> None:
    warnings.filterwarnings("ignore", category=UserWarning, module="librosa")
    warnings.filterwarnings("ignore", category=FutureWarning, module="librosa")


def _feature_mean(values: np.ndarray) -> float:
    flat = np.asarray(values, dtype=np.float64).reshape(-1)
    if flat.size == 0:
        return 0.0
    return float(np.mean(flat))


def _relative_slope(rms: np.ndarray, sample_rate: int) -> float:
    """Fractional RMS change per second. Negative means the slice is getting quieter."""

    if rms.size < 2:
        return 0.0
    slope_per_frame = float(np.polyfit(np.arange(rms.size, dtype=np.float64), rms, 1)[0])
    slope_per_second = slope_per_frame * (sample_rate / HOP_LENGTH)
    return slope_per_second / (float(np.mean(rms)) + 1e-9)


def _harmonic_split(samples: np.ndarray) -> tuple[np.ndarray, np.ndarray, float, float]:
    import librosa

    try:
        harmonic, percussive = librosa.effects.hpss(samples)
        harmonic = np.asarray(harmonic, dtype=np.float32)
        percussive = np.asarray(percussive, dtype=np.float32)
    except Exception:
        harmonic = np.zeros_like(samples)
        percussive = np.asarray(samples, dtype=np.float32)
    harmonic_energy = float(np.sum(np.square(harmonic)))
    percussive_energy = float(np.sum(np.square(percussive)))
    total = harmonic_energy + percussive_energy + 1e-9
    return harmonic, percussive, harmonic_energy / total, percussive_energy / total


def _percussive_onsets(onset_env: np.ndarray, sample_rate: int, librosa_module) -> np.ndarray:
    """Keep attacks that stand out. A flat onset envelope contributes no onsets."""

    if onset_env.size < 3:
        return np.array([], dtype=np.float64)
    mean = float(np.mean(onset_env))
    peak = float(np.percentile(onset_env, 95))
    # Crest below 2.05 means the envelope is a wash, not a series of attacks.
    # A pure tone sits around 1.7. Kicks and hats sit well above 3.
    if peak <= 1e-8 or peak < mean * 2.05:
        return np.array([], dtype=np.float64)
    # onset_detect normalizes the envelope to 0..1 before peak picking, so the
    # default delta (0.07 on that scale) is the right threshold. Passing a raw
    # onset level as delta wipes every peak.
    times = librosa_module.onset.onset_detect(
        onset_envelope=onset_env,
        sr=sample_rate,
        hop_length=HOP_LENGTH,
        units="time",
        normalize=True,
    )
    return np.asarray(times, dtype=np.float64)


def _best_profile_corr(chroma_mean: np.ndarray, profile: np.ndarray) -> float:
    centered = chroma_mean - float(np.mean(chroma_mean))
    template = profile - float(np.mean(profile))
    denom = float(np.linalg.norm(centered) * np.linalg.norm(template) + 1e-9)
    best = 0.0
    for shift in range(12):
        coefficient = float(np.dot(centered, np.roll(template, shift)) / denom)
        if coefficient > best:
            best = coefficient
    return float(np.clip(best, 0.0, 1.0))


def _sub_bass(magnitudes: np.ndarray, freqs: np.ndarray) -> tuple[float, float]:
    band = (freqs >= 20.0) & (freqs <= 120.0)
    above = freqs >= 20.0
    if not np.any(band) or not np.any(above):
        return 0.0, 0.0
    sub_energy = float(np.sum(magnitudes[band]))
    total_energy = float(np.sum(magnitudes[above])) + 1e-9
    envelope = np.sum(magnitudes[band], axis=0).astype(np.float64)
    continuity = 0.0
    if envelope.size >= 3 and float(np.std(envelope)) > 0:
        coefficient = np.corrcoef(envelope[:-1], envelope[1:])[0, 1]
        if np.isfinite(coefficient):
            continuity = float(coefficient)
    return sub_energy / total_energy, continuity


def _band_shares(magnitudes: np.ndarray, freqs: np.ndarray) -> tuple[float, float]:
    """Mid-body and snare-crack shares of the spectrum from 20 Hz up.

    Mid is 200–2000 Hz (hand drums, wood, funk percussion). High is 2–8 kHz
    (amen snare crack and hats that step off a 4/4). Both are fractions of the
    energy at 20 Hz and above, so they can be compared with each other.
    """

    above = freqs >= 20.0
    mid = (freqs >= 200.0) & (freqs < 2000.0)
    high = (freqs >= 2000.0) & (freqs <= 8000.0)
    if not np.any(above):
        return 0.0, 0.0
    total = float(np.sum(magnitudes[above])) + 1e-9
    mid_ratio = float(np.sum(magnitudes[mid])) / total if np.any(mid) else 0.0
    high_ratio = float(np.sum(magnitudes[high])) / total if np.any(high) else 0.0
    return mid_ratio, high_ratio


def _spectrum_shares(magnitudes: np.ndarray, freqs: np.ndarray) -> list[float]:
    """Energy in each log band from 20 Hz to 8 kHz, as a share of that range."""

    edges = spectrum_edges()
    above = freqs >= 20.0
    total = float(np.sum(magnitudes[above])) + 1e-9 if np.any(above) else 1.0
    shares: list[float] = []
    for index in range(SPECTRUM_BANDS):
        start, end = edges[index], edges[index + 1]
        band = (freqs >= start) & (freqs < end if index < SPECTRUM_BANDS - 1 else freqs <= end)
        shares.append(float(np.sum(magnitudes[band])) / total if np.any(band) else 0.0)
    return shares


def _high_frequency_flux(magnitudes: np.ndarray, freqs: np.ndarray) -> float:
    high = freqs >= 5000.0
    if not np.any(high) or magnitudes.shape[1] < 2:
        return 0.0
    delta = np.diff(magnitudes, axis=1, prepend=magnitudes[:, :1])
    positive = np.maximum(delta, 0.0)
    return float(np.mean(positive[high]))


def _groove(onset_env: np.ndarray, sample_rate: int, librosa_module) -> tuple[float, float, float, float]:
    """BPM, beat regularity, syncopation, and tempogram clarity."""

    bpm = 0.0
    beats = np.array([], dtype=np.int64)
    try:
        tempo, tracked = librosa_module.beat.beat_track(
            onset_envelope=onset_env,
            sr=sample_rate,
            hop_length=HOP_LENGTH,
            units="frames",
        )
        bpm = float(np.atleast_1d(tempo).reshape(-1)[0])
        beats = np.asarray(tracked, dtype=np.int64).reshape(-1)
    except Exception:
        bpm = 0.0
        beats = np.array([], dtype=np.int64)

    max_lag = max(2, int(4 * sample_rate / HOP_LENGTH))
    autocorr = librosa_module.autocorrelate(onset_env, max_size=max_lag)
    autocorr = np.atleast_1d(np.asarray(autocorr, dtype=np.float64))
    clarity_bpm, clarity = _bpm_from_tempogram(onset_env, sample_rate, librosa_module)
    if bpm <= 0:
        bpm = clarity_bpm
    bpm = _fold_bpm(bpm, autocorr, sample_rate)
    if bpm > 0 and beats.size < 4:
        try:
            _tempo, tracked = librosa_module.beat.beat_track(
                onset_envelope=onset_env,
                sr=sample_rate,
                hop_length=HOP_LENGTH,
                units="frames",
                bpm=bpm,
            )
            beats = np.asarray(tracked, dtype=np.int64).reshape(-1)
        except Exception:
            pass
    regularity = _autocorr_at_bpm(autocorr, bpm, sample_rate)
    # Blend the beat-lag peak with how sharp the tempogram is.
    regularity = float(np.clip(0.70 * regularity + 0.30 * _unit(clarity, CLARITY_LO, CLARITY_HI), 0.0, 1.0))
    syncopation = _syncopation(onset_env, beats)
    return bpm, regularity, syncopation, clarity, beats


def _bpm_from_tempogram(onset_env: np.ndarray, sample_rate: int, librosa_module) -> tuple[float, float]:
    try:
        tempogram = librosa_module.feature.tempogram(
            onset_envelope=onset_env,
            sr=sample_rate,
            hop_length=HOP_LENGTH,
        )
    except Exception:
        return 0.0, 1.0
    profile = np.mean(np.abs(np.asarray(tempogram, dtype=np.float64)), axis=1)
    if profile.size < 3:
        return 0.0, 1.0
    best_bpm = 0.0
    best_value = -1.0
    for lag in range(1, profile.size):
        period = lag * HOP_LENGTH / float(sample_rate)
        if period <= 0:
            continue
        candidate = 60.0 / period
        if 70.0 <= candidate <= 180.0 and profile[lag] > best_value:
            best_value = float(profile[lag])
            best_bpm = candidate
    body = profile[1:]
    clarity = float(body.max() / (body.mean() + 1e-9)) if body.size else 1.0
    return best_bpm, clarity


def _fold_bpm(bpm: float, autocorr: np.ndarray, sample_rate: int) -> float:
    """Prefer the 75–180 BPM octave when its onset autocorrelation is stronger."""

    if bpm <= 0 or autocorr.size < 2:
        return max(bpm, 0.0)
    best = bpm
    best_score = _autocorr_at_bpm(autocorr, bpm, sample_rate)
    for factor in (2.0, 0.5, 1.5, 2.0 / 3.0):
        candidate = bpm * factor
        if not 90.0 <= candidate <= 180.0:
            continue
        score = _autocorr_at_bpm(autocorr, candidate, sample_rate)
        # 3/2 catches a tracker that locked to a dotted kick (92 heard as 138).
        margin = 0.02 if factor in (1.5, 2.0 / 3.0) else 0.05
        if score > best_score + margin:
            best_score = score
            best = candidate
    return best


def _autocorr_at_bpm(autocorr: np.ndarray, bpm: float, sample_rate: int) -> float:
    if bpm <= 0 or autocorr.size < 2 or autocorr[0] <= 0:
        return 0.0
    lag = int(round((60.0 / bpm) * sample_rate / HOP_LENGTH))
    if lag <= 0 or lag >= autocorr.size:
        return 0.0
    peak = float(autocorr[lag] / autocorr[0])
    return float(np.clip(peak, 0.0, 1.0))


def _low_band_envelope(magnitudes: np.ndarray, freqs: np.ndarray) -> np.ndarray:
    """Frame energy from 20–200 Hz. This is the bass the off-bar test listens to."""

    band = (freqs >= 20.0) & (freqs <= 200.0)
    if not np.any(band):
        return np.zeros(magnitudes.shape[1], dtype=np.float64)
    return np.sum(magnitudes[band], axis=0).astype(np.float64)


def _phrase_volatility(energy: np.ndarray, pitch: np.ndarray) -> tuple[float, float]:
    """How much loudness and mid-band pitch move across eight phrases of the slice.

    The value is the standard deviation of the phrase means divided by their
    average. A flat minute is near 0. A drop or a moving acid line is higher.
    """

    def variation(series: np.ndarray) -> float:
        series = np.atleast_1d(np.asarray(series, dtype=np.float64))
        if series.size < 16:
            return 0.0
        means = np.array([float(np.mean(chunk)) for chunk in np.array_split(series, 8) if chunk.size])
        center = float(np.mean(np.abs(means)))
        if means.size < 4 or center <= 1e-9:
            return 0.0
        return float(np.std(means) / center)

    return variation(energy), variation(pitch)


def _syncopation(onset_env: np.ndarray, beats: np.ndarray) -> float:
    """Off-beat onset energy divided by on-beat plus off-beat energy. ~0 sits on the grid."""

    if beats.size < 4 or onset_env.size < 4:
        return 0.5
    limit = onset_env.size - 1
    on_beat = onset_env[np.clip(beats, 0, limit)]
    off_values = []
    for start, end in zip(beats[:-1], beats[1:]):
        if end <= start:
            continue
        middle = int((int(start) + int(end)) // 2)
        off_values.append(onset_env[min(middle, limit)])
    if not off_values:
        return 0.5
    on_energy = float(np.sum(on_beat))
    off_energy = float(np.sum(off_values))
    return off_energy / (on_energy + off_energy + 1e-9)


def _swing_index(intervals: np.ndarray) -> float:
    """1 when onsets alternate long and short near a swung ratio, else near 0."""

    if intervals.size < 6:
        return 0.0
    left = intervals[:-1]
    right = intervals[1:]
    small = np.minimum(left, right)
    large = np.maximum(left, right)
    ratio = large / np.clip(small, 1e-3, None)
    swung_pair = (ratio >= 1.35) & (ratio <= 2.40)
    fraction = float(np.mean(swung_pair))
    sign = np.sign(left - right)
    if sign.size < 2:
        return 0.0
    flips = float(np.mean(sign[1:] * sign[:-1] < 0))
    return float(np.clip(fraction * flips, 0.0, 1.0))


def _interval_entropy(intervals: np.ndarray) -> float:
    """0 for a metronome, closer to 1 when the gaps between onsets are irregular."""

    if intervals.size < 4:
        return 0.0
    counts, _edges = np.histogram(intervals, bins=10, range=(0.05, 1.2))
    total = float(np.sum(counts))
    if total <= 0:
        return 0.0
    probability = counts.astype(np.float64) / total
    probability = probability[probability > 0]
    entropy = float(-np.sum(probability * np.log(probability)))
    return float(np.clip(entropy / math.log(10.0), 0.0, 1.0))


def _scale(features: Features) -> Scaled:
    hf_log = math.log10(features.hf_transient + 1e-8) if features.hf_transient >= 0 else HF_LOG_LO
    return Scaled(
        rms=_unit(features.rms_mean, RMS_LO, RMS_HI),
        rms_std=_unit(features.rms_std, 0.0, RMS_STD_HI),
        drop=_unit(-features.rel_slope, 0.0, DROP_HI),
        dynamic=_unit(features.dynamic_range_db, DYN_LO, DYN_HI),
        onset=_unit(features.onset_mean, ONSET_LO, ONSET_HI),
        density=_unit(features.onset_density, DENSITY_LO, DENSITY_HI),
        crest=_unit(features.onset_crest, CREST_LO, CREST_HI),
        centroid=_unit(features.centroid, CENTROID_LO, CENTROID_HI),
        bandwidth=_unit(features.bandwidth, BANDWIDTH_LO, BANDWIDTH_HI),
        contrast=_unit(features.contrast, CONTRAST_LO, CONTRAST_HI),
        flatness=_unit(features.flatness, FLATNESS_LO, FLATNESS_HI),
        harmonic=_unit(features.harmonic_ratio, HARM_LO, HARM_HI),
        chroma=_unit(features.chroma_strength, CHROMA_LO, CHROMA_HI),
        major=float(np.clip(features.majorness, 0.0, 1.0)),
        minor=float(np.clip(features.minorness, 0.0, 1.0)),
        sub=_unit(features.sub_ratio, SUB_LO, SUB_HI),
        sub_cont=_unit(features.sub_continuity, SUB_CONT_LO, SUB_CONT_HI),
        regular=float(np.clip(features.beat_regularity, 0.0, 1.0)),
        sync=_unit(features.syncopation, SYNC_LO, SYNC_HI),
        swing=float(np.clip(features.swing, 0.0, 1.0)),
        ioi_ent=float(np.clip(features.ioi_entropy, 0.0, 1.0)),
        hf=_unit(hf_log, HF_LOG_LO, HF_LOG_HI),
        mid=_unit(features.mid_ratio, MID_LO, MID_HI),
        high_share=_unit(features.high_ratio, HIGH_SHARE_LO, HIGH_SHARE_HI),
        percussive=_unit(features.percussive_ratio, PERC_LO, PERC_HI),
    )


def _unit(value: float, low: float, high: float) -> float:
    if not math.isfinite(value) or high <= low:
        return 0.0
    scaled = (value - low) / (high - low)
    if scaled < 0.0:
        return 0.0
    if scaled > 1.0:
        return 1.0
    return float(scaled)


def _bump(value: float, center: float, width: float) -> float:
    """Gaussian bump in 0..1, used for 'mid energy' and 'warm brightness'."""

    if not math.isfinite(value) or width <= 0:
        return 0.0
    zed = (value - center) / width
    return float(math.exp(-0.5 * zed * zed))


def _rank_labels(scores: dict[str, float], tie_order: tuple[str, ...]) -> list[str]:
    def sort_key(label: str) -> tuple[float, int]:
        return (round(scores[label], 6), -tie_order.index(label))

    return sorted(tie_order, key=sort_key, reverse=True)


def _choose(scores: dict[str, float], tie_order: tuple[str, ...]) -> str:
    return _rank_labels(scores, tie_order)[0]


def _choose_field(scores: dict[str, float], tie_order: tuple[str, ...]) -> str:
    """Winner, plus the runner-up when it reaches 90% of the winner."""

    ranked = _rank_labels(scores, tie_order)
    first, second = ranked[0], ranked[1]
    top = scores[first]
    if top > 0 and scores[second] >= top * (1.0 - LABEL_CLOSE):
        return f"{first}/{second}"
    return first


def _known_field(value: str, vocabulary: tuple[str, ...]) -> bool:
    parts = [part.strip() for part in value.split("/") if part.strip()]
    return 1 <= len(parts) <= 2 and len(set(parts)) == len(parts) and all(part in vocabulary for part in parts)


def _finite(value: float, default: float = 0.0) -> float:
    if value is None or not math.isfinite(value):
        return default
    return float(value)


def _read_mp3(path: Path) -> tuple[str, str]:
    from mutagen.id3 import ID3, ID3NoHeaderError

    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        return "", ""
    return _comment_from_id3(tags), _grouping_from_id3(tags)


def _read_wave(path: Path) -> tuple[str, str]:
    from mutagen.id3 import ID3, ID3NoHeaderError
    from mutagen.wave import WAVE

    audio = WAVE(path)
    if audio.tags is not None:
        return _comment_from_id3(audio.tags), _grouping_from_id3(audio.tags)
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        return "", ""
    return _comment_from_id3(tags), _grouping_from_id3(tags)


def _read_aiff(path: Path) -> tuple[str, str]:
    from mutagen.aiff import AIFF
    from mutagen.id3 import ID3, ID3NoHeaderError

    audio = AIFF(path)
    if audio.tags is not None:
        return _comment_from_id3(audio.tags), _grouping_from_id3(audio.tags)
    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        return "", ""
    return _comment_from_id3(tags), _grouping_from_id3(tags)


def _read_flac(path: Path) -> tuple[str, str]:
    from mutagen.flac import FLAC

    audio = FLAC(path)
    comment = _vorbis_value(audio, "COMMENT")
    grouping = _vorbis_value(audio, "GROUPING") or _vorbis_value(audio, "COMMENT2")
    return comment, grouping


def _read_mp4(path: Path) -> tuple[str, str]:
    from mutagen.mp4 import MP4

    audio = MP4(path)
    comment = _mp4_text(audio, "\xa9cmt")
    grouping = _mp4_text(audio, "\xa9grp") or _mp4_freeform(audio, "COMMENT2")
    return comment, grouping


def _write_mp3(path: Path, vibe: str, rhythm: str) -> None:
    from mutagen.id3 import ID3, ID3NoHeaderError

    try:
        tags = ID3(path)
    except ID3NoHeaderError:
        tags = ID3()
    _apply_id3(tags, vibe, rhythm)
    _save_id3(tags, path)


def _write_wave(path: Path, vibe: str, rhythm: str) -> None:
    from mutagen.wave import WAVE

    audio = WAVE(path)
    if audio.tags is None:
        audio.add_tags()
    _apply_id3(audio.tags, vibe, rhythm)
    # WAVE.tags.save writes the ID3 chunk inside the RIFF file. It does not
    # touch the audio data chunk. v2_version=3 keeps Traktor's reader happy.
    _save_id3(audio.tags, path)


def _write_aiff(path: Path, vibe: str, rhythm: str) -> None:
    from mutagen.aiff import AIFF

    audio = AIFF(path)
    if audio.tags is None:
        audio.add_tags()
    _apply_id3(audio.tags, vibe, rhythm)
    _save_id3(audio.tags, path)


def _write_flac(path: Path, vibe: str, rhythm: str) -> None:
    from mutagen.flac import FLAC

    audio = FLAC(path)
    if audio.tags is None:
        audio.add_tags()
    # Replacing these three keys leaves TITLE, ARTIST, BPM, and pictures alone.
    audio["COMMENT"] = [vibe]
    audio["GROUPING"] = [rhythm]
    audio["COMMENT2"] = [rhythm]
    audio.save()


def _write_mp4(path: Path, vibe: str, rhythm: str) -> None:
    from mutagen.mp4 import AtomDataType, MP4, MP4FreeForm

    audio = MP4(path)
    if audio.tags is None:
        audio.add_tags()
    audio["\xa9cmt"] = [vibe]
    audio["\xa9grp"] = [rhythm]
    audio["----:com.apple.iTunes:COMMENT2"] = [
        MP4FreeForm(rhythm.encode("utf-8"), dataformat=AtomDataType.UTF8)
    ]
    audio.save()


def _apply_id3(tags, vibe: str, rhythm: str) -> None:
    from mutagen.id3 import COMM, TIT1, TXXX, Encoding

    kept_comments = []
    for frame in list(tags.getall("COMM")):
        description = (frame.desc or "").strip().lower()
        # Replace the main comment and any previous vibe comment. Keep other
        # descriptions (for example a lyrics or gapless frame) intact.
        if description in {"", "comment", "vibe"}:
            continue
        kept_comments.append(frame)
    tags.setall("COMM", kept_comments)
    tags.add(COMM(encoding=Encoding.UTF16, lang="eng", desc="", text=vibe))

    tags.delall("TIT1")
    tags.add(TIT1(encoding=Encoding.UTF16, text=rhythm))

    kept_custom = []
    for frame in list(tags.getall("TXXX")):
        key = (frame.desc or "").strip().upper()
        if key in {"COMMENT2", "COMMENT 2"}:
            continue
        kept_custom.append(frame)
    tags.delall("TXXX")
    for frame in kept_custom:
        tags.add(frame)
    tags.add(TXXX(encoding=Encoding.UTF16, desc="COMMENT2", text=rhythm))
    tags.add(TXXX(encoding=Encoding.UTF16, desc="Comment 2", text=rhythm))


def _save_id3(tags, path: Path) -> None:
    if hasattr(tags, "update_to_v23"):
        tags.update_to_v23()
    tags.save(str(path), v2_version=3)


def _comment_from_id3(tags) -> str:
    frames = list(tags.getall("COMM"))
    frames.sort(key=lambda frame: 0 if (frame.desc or "") == "" else 1)
    return _first_frame_text(frames)


def _grouping_from_id3(tags) -> str:
    grouping = _first_frame_text(tags.getall("TIT1"))
    if grouping:
        return grouping
    comment2 = []
    for frame in tags.getall("TXXX"):
        key = (frame.desc or "").strip().upper()
        if key in {"COMMENT2", "COMMENT 2"}:
            comment2.append(frame)
    return _first_frame_text(comment2)


def _first_frame_text(frames) -> str:
    for frame in frames:
        text = getattr(frame, "text", "")
        if isinstance(text, (list, tuple)):
            joined = " ".join(str(part).strip() for part in text if str(part).strip())
        else:
            joined = str(text).strip()
        if joined:
            return joined
    return ""


def _vorbis_value(audio, key: str) -> str:
    try:
        values = audio.get(key, [])
    except Exception:
        return ""
    if isinstance(values, str):
        return values.strip()
    return " ".join(str(value).strip() for value in values if str(value).strip()).strip()


def _mp4_text(audio, key: str) -> str:
    values = audio.get(key, [])
    if not values:
        return ""
    return " ".join(str(value).strip() for value in values if str(value).strip()).strip()


def _mp4_freeform(audio, name: str) -> str:
    values = audio.get(f"----:com.apple.iTunes:{name}", [])
    for value in values:
        if isinstance(value, bytes):
            text = value.decode("utf-8", errors="replace").strip()
        else:
            text = str(value).strip()
        if text:
            return text
    return ""


def _result_from_future(future, path_str: str) -> TrackResult:
    try:
        return future.result()
    except Exception as exc:
        path = Path(path_str)
        return TrackResult(
            path=str(path),
            track=path.name,
            status=STATUS_ERROR,
            message=str(exc).strip() or exc.__class__.__name__,
            details=str(exc),
        )


def _sort_results(results: list[TrackResult]) -> None:
    results.sort(key=lambda result: result.track.lower())


def _format_bpm(bpm: float | None) -> str:
    if bpm is None or not math.isfinite(bpm) or bpm <= 0:
        return ""
    return f"{bpm:.1f}"


def format_track_report(results: list[TrackResult]) -> str:
    """One result per track, shown when a run finishes."""

    if not results:
        return "No tracks were analyzed."
    lines = []
    for result in results:
        bpm = _format_bpm(result.bpm) or "—"
        vibe = result.vibe or "—"
        rhythm = result.rhythm or "—"
        was = ""
        if result.existing_vibe or result.existing_rhythm:
            was = f"   was {result.existing_vibe or '—'} / {result.existing_rhythm or '—'}"
        line = f"{result.track}\n  {bpm}   {vibe} / {rhythm}{was}   {result.status}"
        if result.status == STATUS_ERROR and result.message:
            line += f"\n  {result.message}"
        lines.append(line)
    return "\n".join(lines)


def _format_table(results: list[TrackResult]) -> str:
    rows = [
        (
            result.track,
            _format_bpm(result.bpm),
            result.vibe or "",
            result.rhythm or "",
        )
        for result in results
    ]
    headers = ("Track", "BPM", "Vibe", "Rhythm")
    widths = [len(header) for header in headers]
    for row in rows:
        for index, cell in enumerate(row):
            widths[index] = max(widths[index], min(52 if index == 0 else 16, len(cell)))
    rule = "-+-".join("-" * width for width in widths)

    def paint(row: tuple[str, ...]) -> str:
        cells = []
        for index, cell in enumerate(row):
            cells.append(_clip(cell, widths[index]).ljust(widths[index]))
        return " | ".join(cells)

    lines = [paint(headers), rule]
    lines.extend(paint(row) for row in rows)
    return "\n".join(lines)


def _clip(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    if width <= 3:
        return text[:width]
    return text[: width - 3] + "..."


def _summarize(results: list[TrackResult]) -> str:
    counts: dict[str, int] = {}
    for result in results:
        counts[result.status] = counts.get(result.status, 0) + 1
    parts = [f"{len(results)} track(s)"]
    for status in (STATUS_TAGGED, STATUS_DRY, STATUS_DRY_SKIP, STATUS_SKIPPED, STATUS_ERROR):
        if counts.get(status):
            parts.append(f"{counts[status]} {status}")
    return " · ".join(parts)


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("workers must be an integer") from exc
    if value < 1:
        raise argparse.ArgumentTypeError("workers must be at least 1")
    return value


def _configure_stdio() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


if __name__ == "__main__":
    multiprocessing.freeze_support()
    sys.exit(main())
