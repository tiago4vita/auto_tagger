"""Per-rhythm definitions the classifier uses as a bonus on top of the base score.

Each rhythm has its own preset: the measurements it is looking for, and how many
points it gains when those measurements all match. The numbers ship with the
same defaults the classifier used before this file existed. A saved
`rhythm_presets.json` next to this module replaces them.
"""

from __future__ import annotations

import json
from pathlib import Path

PRESET_PATH = Path(__file__).with_name("rhythm_presets.json")

# op: how the track measurement compares with the preset number.
# ge_feature compares (feature - other) with the number, used for high band vs mid band.
RHYTHM_SPECS: dict[str, dict] = {
    "driving": {
        "blurb": (
            "A clear 4/4. The kicks have defined peaks and the bass sits on the bar, "
            "not in the holes and not as a sub that keeps rolling."
        ),
        "match": "all",
        "bonus": {"lo": 0.0, "hi": 4.0, "default": 1.15, "digits": 2, "help": "Points added when every condition below is true."},
        "pulls": [],
        "controls": [
            {"key": "regularity_min", "group": "4/4 grid", "feature": "beat_regularity", "op": ">=", "label": "Grid lock", "help": "How strictly the hits repeat on one tempo. 1 is a metronome.", "lo": 0.0, "hi": 1.0, "default": 0.55, "digits": 2},
            {"key": "crest_min", "group": "4/4 grid", "feature": "onset_crest", "op": ">=", "label": "Defined peaks", "help": "Peakiness of the attacks. Higher means each kick stands out from the bed.", "lo": 1.0, "hi": 8.0, "default": 2.2, "digits": 2},
            {"key": "swing_max", "group": "4/4 grid", "feature": "swing", "op": "<", "label": "Swing ceiling", "help": "Above this, the long-short pattern is swing, not a straight grid.", "lo": 0.0, "hi": 1.0, "default": 0.35, "digits": 2},
            {"key": "sync_max", "group": "4/4 grid", "feature": "syncopation", "op": "<=", "label": "Off-beat ceiling", "help": "Share of attack energy that sits between the beats. Low means the kicks are on the grid.", "lo": 0.0, "hi": 1.0, "default": 0.45, "digits": 2},
            {"key": "density_min", "group": "4/4 grid", "feature": "onset_density", "op": ">=", "label": "Fewest hits / second", "help": "Below this the pattern is too empty to be a kick grid.", "lo": 0.0, "hi": 12.0, "default": 1.0, "digits": 1},
            {"key": "density_max", "group": "4/4 grid", "feature": "onset_density", "op": "<=", "label": "Most hits / second", "help": "Above this the slice is a drum roll or hat chatter, not a 4/4 kick.", "lo": 0.0, "hi": 12.0, "default": 5.5, "digits": 1},
            {"key": "sub_min", "group": "Kick bass", "feature": "sub_ratio", "op": ">=", "label": "Bass present", "help": "Share of the spectrum in 20–120 Hz. Driving still has bass, locked to the kick.", "lo": 0.0, "hi": 1.0, "default": 0.10, "digits": 2},
            {"key": "sub_max", "group": "Kick bass", "feature": "sub_ratio", "op": "<", "label": "Bass ceiling", "help": "Above this the sub is the groove itself, which is rolling rather than driving.", "lo": 0.0, "hi": 1.0, "default": 0.40, "digits": 2},
            {"key": "continuity_max", "group": "Kick bass", "feature": "sub_continuity", "op": "<", "label": "Roll ceiling", "help": "How steadily the sub holds from one moment to the next. A rolling sub stays above this.", "lo": 0.0, "hi": 1.0, "default": 0.82, "digits": 2},
            {"key": "offbeat_max", "group": "Kick bass", "feature": "bass_offbeat", "op": "<=", "label": "Off-bar ceiling", "help": "How much of the 20–200 Hz energy sits between the beats. Driving keeps the bass on the bar.", "lo": 0.0, "hi": 1.0, "default": 0.58, "digits": 2},
        ],
    },
    "rolling": {
        "blurb": (
            "A heavy sub that keeps rolling, with the low end off the bar. "
            "That is the split from a kick-locked driving bass. Driving, bouncy, and broken take priority when they also match."
        ),
        "match": "all",
        "bonus": {"lo": 0.0, "hi": 4.0, "default": 2.20, "digits": 2, "help": "Points added when the sub is rolling and no stronger pattern already matched."},
        "pulls": [],
        "controls": [
            {"key": "sub_min", "group": "Rolling sub", "feature": "sub_ratio", "op": ">=", "label": "Sub share", "help": "How much of the spectrum sits in 20–120 Hz. Real mixes rarely reach 0.40.", "lo": 0.0, "hi": 1.0, "default": 0.18, "digits": 2},
            {"key": "continuity_min", "group": "Rolling sub", "feature": "sub_continuity", "op": ">=", "label": "Sub keeps rolling", "help": "1 means the low end never lets go. This is the roll, more than the raw amount of bass.", "lo": 0.0, "hi": 1.0, "default": 0.82, "digits": 2},
            {"key": "regularity_min", "group": "Rolling sub", "feature": "beat_regularity", "op": ">=", "label": "Still a groove", "help": "The drums above the sub still repeat. Below this it is not a rolling groove.", "lo": 0.0, "hi": 1.0, "default": 0.60, "digits": 2},
            {"key": "swing_max", "group": "Rolling sub", "feature": "swing", "op": "<", "label": "Swing ceiling", "help": "A clearly swung bass is bouncy, not this roll.", "lo": 0.0, "hi": 1.0, "default": 0.40, "digits": 2},
            {"key": "offbeat_min", "group": "Rolling sub", "feature": "bass_offbeat", "op": ">=", "label": "Off the bar", "help": "The low end sits between the beats. A kick with the bass locked on the bar is driving.", "lo": 0.0, "hi": 1.0, "default": 0.46, "digits": 2},
        ],
    },
    "bouncy": {
        "blurb": (
            "The low band jumps off the bar and then repeats, as in a trance two-note bass. "
            "A hat-bed swing still counts. Driving is the same grid with the bass on the kick."
        ),
        "match": "any",
        "bonus": {"lo": 0.0, "hi": 4.0, "default": 2.20, "digits": 2, "help": "Points added when either swing path matches."},
        "pulls": [
            {"key": "pull_driving", "default": 1.20, "lo": 0.0, "hi": 3.0, "digits": 2, "help": "Points taken off driving when bounce matches, so a swung grid does not stay driving."},
            {"key": "pull_rolling", "default": 0.80, "lo": 0.0, "hi": 3.0, "digits": 2, "help": "Points taken off rolling when bounce matches."},
        ],
        "controls": [
            {"key": "clear_sub_min", "group": "Clear swing", "feature": "sub_ratio", "op": ">=", "label": "Bass present", "help": "The bass is part of the bounce, not only the hats.", "lo": 0.0, "hi": 1.0, "default": 0.12, "digits": 2},
            {"key": "clear_regularity_min", "group": "Clear swing", "feature": "beat_regularity", "op": ">=", "label": "Still repeats", "help": "The pattern loops. Below this the swing falls apart.", "lo": 0.0, "hi": 1.0, "default": 0.35, "digits": 2},
            {"key": "clear_swing_min", "group": "Clear swing", "feature": "swing", "op": ">=", "label": "Swing amount", "help": "Long-short pairs in the hits. 0.40 is an obvious swing.", "lo": 0.0, "hi": 1.0, "default": 0.40, "digits": 2},
            {"key": "off_sub_min", "group": "Off-bar bass", "feature": "sub_ratio", "op": ">=", "label": "Bass present", "help": "The jump is in the low band, not only the hats.", "lo": 0.0, "hi": 1.0, "default": 0.12, "digits": 2},
            {"key": "off_regularity_min", "group": "Off-bar bass", "feature": "beat_regularity", "op": ">=", "label": "Line repeats", "help": "A trance bass keeps the same jump. Below this the pattern falls apart.", "lo": 0.0, "hi": 1.0, "default": 0.40, "digits": 2},
            {"key": "off_offbeat_min", "group": "Off-bar bass", "feature": "bass_offbeat", "op": ">=", "label": "Off the bar", "help": "Share of 20–200 Hz energy between the beats. This is the hole the bass jumps into.", "lo": 0.0, "hi": 1.0, "default": 0.55, "digits": 2},
            {"key": "off_continuity_max", "group": "Off-bar bass", "feature": "sub_continuity", "op": "<", "label": "Not a held sub", "help": "A sub that never lets go is rolling. Bounce is a jump, then a gap.", "lo": 0.0, "hi": 1.0, "default": 0.88, "digits": 2},
            {"key": "soft_sub_min", "group": "Swing under hats", "feature": "sub_ratio", "op": ">=", "label": "Bass present", "help": "Same bass requirement for the smaller swing.", "lo": 0.0, "hi": 1.0, "default": 0.12, "digits": 2},
            {"key": "soft_regularity_min", "group": "Swing under hats", "feature": "beat_regularity", "op": ">=", "label": "Still repeats", "help": "Even a loose funky grid still loops.", "lo": 0.0, "hi": 1.0, "default": 0.35, "digits": 2},
            {"key": "soft_swing_min", "group": "Swing under hats", "feature": "swing", "op": ">=", "label": "Smallest swing", "help": "Hats dilute the swing index. This is the lower swing that still counts when the grid is loose.", "lo": 0.0, "hi": 1.0, "default": 0.24, "digits": 2},
            {"key": "soft_regularity_max", "group": "Swing under hats", "feature": "beat_regularity", "op": "<=", "label": "Loose grid", "help": "The grid has to be less strict than a straight 4/4 for this smaller swing to count.", "lo": 0.0, "hi": 1.0, "default": 0.63, "digits": 2},
            {"key": "soft_density_min", "group": "Swing under hats", "feature": "onset_density", "op": ">=", "label": "Hat bed", "help": "Hits per second. A busy hat bed is what hides the swing.", "lo": 0.0, "hi": 12.0, "default": 4.0, "digits": 1},
        ],
    },
    "broken": {
        "blurb": (
            "Either amen-style peaks that step off the 4/4, "
            "or a tight repeating cell. The filter says which band those hits have to live in."
        ),
        "match": "any",
        "filter": {
            "type": 1,
            "lo": 2000.0,
            "hi": 8000.0,
            "level": 0.08,
            "help": "Where the break is allowed to live. Low pass keeps energy under the cutoff, high pass keeps it above, band pass keeps the span between the two frequencies.",
        },
        "bonus": {"lo": 0.0, "hi": 4.0, "default": 2.30, "digits": 2, "help": "Points added when either broken path matches."},
        "pulls": [
            {"key": "pull_driving", "default": 1.00, "lo": 0.0, "hi": 3.0, "digits": 2, "help": "Points taken off driving so a break does not stay a 4/4."},
            {"key": "pull_rolling", "default": 0.80, "lo": 0.0, "hi": 3.0, "digits": 2, "help": "Points taken off rolling."},
            {"key": "pull_percussive", "default": 0.60, "lo": 0.0, "hi": 3.0, "digits": 2, "help": "Points taken off percussive. High-band breaks are not the mid-band tropical pattern."},
        ],
        "controls": [
            {"key": "amen_crest_min", "group": "Off the grid", "feature": "onset_crest", "op": ">=", "label": "Defined peaks", "help": "The hits that leave the grid are still sharp.", "lo": 1.0, "hi": 8.0, "default": 2.0, "digits": 2},
            {"key": "amen_regularity_max", "group": "Off the grid", "feature": "beat_regularity", "op": "<=", "label": "Grid ceiling", "help": "Above this the pattern is too straight to be a break.", "lo": 0.0, "hi": 1.0, "default": 0.62, "digits": 2},
            {"key": "amen_ioi_min", "group": "Off the grid", "feature": "ioi_entropy", "op": ">=", "label": "Uneven gaps", "help": "How many different gaps sit between hits. Higher means the 4/4 is broken up.", "lo": 0.0, "hi": 1.0, "default": 0.45, "digits": 2},
            {"key": "cell_crest_min", "group": "Repeating cell", "feature": "onset_crest", "op": ">=", "label": "Sharp cell", "help": "The looped cell is made of defined peaks.", "lo": 1.0, "hi": 8.0, "default": 3.95, "digits": 2},
            {"key": "cell_regularity_min", "group": "Repeating cell", "feature": "beat_regularity", "op": ">=", "label": "Cell repeats", "help": "The same cell loops tightly.", "lo": 0.0, "hi": 1.0, "default": 0.72, "digits": 2},
            {"key": "cell_ioi_min", "group": "Repeating cell", "feature": "ioi_entropy", "op": ">=", "label": "Not a metronome", "help": "A pure click has almost no gap variety. The cell needs a little.", "lo": 0.0, "hi": 1.0, "default": 0.18, "digits": 2},
            {"key": "cell_ioi_max", "group": "Repeating cell", "feature": "ioi_entropy", "op": "<=", "label": "Gaps stay even", "help": "Above this the gaps are too random for a repeating cell.", "lo": 0.0, "hi": 1.0, "default": 0.34, "digits": 2},
            {"key": "cell_swing_min", "group": "Repeating cell", "feature": "swing", "op": ">=", "label": "A little swing", "help": "The cell is not perfectly straight.", "lo": 0.0, "hi": 1.0, "default": 0.15, "digits": 2},
            {"key": "cell_swing_max", "group": "Repeating cell", "feature": "swing", "op": "<", "label": "Swing ceiling", "help": "More swing than this is bouncy, not a break cell.", "lo": 0.0, "hi": 1.0, "default": 0.40, "digits": 2},
        ],
    },
    "minimal": {
        "blurb": "Few hits, and each one is clear. A quiet wash with no attacks is not minimal.",
        "match": "all",
        "bonus": {"lo": 0.0, "hi": 4.0, "default": 1.40, "digits": 2, "help": "Points added when the slice is sparse and the hits are defined."},
        "pulls": [],
        "controls": [
            {"key": "density_max", "group": "Sparse hits", "feature": "onset_density", "op": "<=", "label": "Most hits / second", "help": "Above this there is too much percussion to be minimal.", "lo": 0.0, "hi": 8.0, "default": 1.6, "digits": 1},
            {"key": "crest_min", "group": "Sparse hits", "feature": "onset_crest", "op": ">=", "label": "Each hit is clear", "help": "The few attacks have to stand out. A flat bed fails this.", "lo": 1.0, "hi": 8.0, "default": 2.0, "digits": 2},
        ],
    },
    "percussive": {
        "blurb": (
            "Tribal, jungle color, Brazilian funk: dense hits inside the filter, "
            "not a high crack. A broken match takes priority."
        ),
        "match": "all",
        "filter": {
            "type": 2,
            "lo": 200.0,
            "hi": 2000.0,
            "level": 0.22,
            "help": "Where the percussion is allowed to live. Band pass is the drum body between the two frequencies. Low pass and high pass use one cutoff.",
        },
        "bonus": {"lo": 0.0, "hi": 4.0, "default": 1.50, "digits": 2, "help": "Points added when the filtered percussion matches and broken did not."},
        "pulls": [],
        "controls": [
            {"key": "density_min", "group": "Tropical mid band", "feature": "onset_density", "op": ">=", "label": "Dense hits", "help": "Hits per second. Tribal and funk percussion stays busy.", "lo": 0.0, "hi": 12.0, "default": 3.0, "digits": 1},
            {"key": "percussive_min", "group": "Tropical mid band", "feature": "percussive_ratio", "op": ">=", "label": "Percussive share", "help": "How much of the sound is attack rather than a held tone.", "lo": 0.0, "hi": 1.0, "default": 0.35, "digits": 2},
        ],
    },
}


_POLES = {
    "beat_regularity": ("loose", "tight"),
    "onset_crest": ("soft", "sharp"),
    "swing": ("straight", "swung"),
    "syncopation": ("on-beat", "offbeat"),
    "onset_density": ("sparse", "busy"),
    "sub_ratio": ("dry", "heavy"),
    "sub_continuity": ("pulsed", "held"),
    "bass_offbeat": ("on-bar", "off-bar"),
    "ioi_entropy": ("clocked", "jagged"),
    "high_ratio": ("dim", "bright"),
    "percussive_ratio": ("tonal", "struck"),
}


def poles_for(spec: dict, key: str) -> tuple[str, str]:
    """The two ends of a control: the low number, then the high number."""

    if key == "bonus":
        return "none", "boost"
    if key.startswith("pull_"):
        return "none", "hard"
    if spec.get("other"):
        return "body", "crack"
    return _POLES.get(spec.get("feature", ""), ("low", "high"))


def default_presets() -> dict[str, dict[str, float]]:
    """The numbers the classifier ships with."""

    presets: dict[str, dict[str, float]] = {}
    for rhythm, spec in RHYTHM_SPECS.items():
        values = {"bonus": float(spec["bonus"]["default"])}
        for pull in spec["pulls"]:
            values[pull["key"]] = float(pull["default"])
        for control in spec["controls"]:
            values[control["key"]] = float(control["default"])
        filt = spec.get("filter")
        if filt:
            values["filter_type"] = float(filt["type"])
            values["filter_lo"] = float(filt["lo"])
            values["filter_hi"] = float(filt["hi"])
            values["filter_level"] = float(filt["level"])
        presets[rhythm] = values
    return presets


def normalize_presets(raw: dict | None) -> dict[str, dict[str, float]]:
    """Fill any missing key from the defaults so an older save still runs."""

    presets = default_presets()
    if not raw:
        return presets
    for rhythm, values in raw.items():
        if rhythm not in presets or not isinstance(values, dict):
            continue
        for key, value in values.items():
            if key in presets[rhythm]:
                try:
                    presets[rhythm][key] = float(value)
                except (TypeError, ValueError):
                    continue
    return presets


def load_presets(path: Path | None = None) -> dict[str, dict[str, float]]:
    destination = path or PRESET_PATH
    if not destination.exists():
        return default_presets()
    try:
        raw = json.loads(destination.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return default_presets()
    return normalize_presets(raw if isinstance(raw, dict) else None)


def save_presets(presets: dict[str, dict[str, float]], path: Path | None = None) -> None:
    destination = path or PRESET_PATH
    clean = normalize_presets(presets)
    destination.write_text(json.dumps(clean, indent=2), encoding="utf-8")


def measured_value(features, control: dict) -> float:
    """The number the meter compares with this control."""

    value = float(getattr(features, control["feature"]))
    other = control.get("other")
    if other:
        value -= float(getattr(features, other))
    return value


def rule_passes(features, control: dict, threshold: float) -> bool:
    measured = measured_value(features, control)
    op = control["op"]
    if op in {">=", "ge_feature"}:
        return measured >= threshold
    if op == ">":
        return measured > threshold
    if op == "<=":
        return measured <= threshold
    if op == "<":
        return measured < threshold
    return False


def group_results(features, rhythm: str, values: dict[str, float]) -> list[tuple[str, bool, list[tuple[dict, bool]]]]:
    """Each definition group, whether it matched, and each rule inside it."""

    spec = RHYTHM_SPECS[rhythm]
    grouped: dict[str, list] = {}
    order: list[str] = []
    for control in spec["controls"]:
        name = control.get("group") or rhythm
        if name not in grouped:
            grouped[name] = []
            order.append(name)
        ok = rule_passes(features, control, float(values[control["key"]]))
        grouped[name].append((control, ok))
    return [(name, all(ok for _control, ok in grouped[name]), grouped[name]) for name in order]


SPECTRUM_BANDS = 16
SPECTRUM_LO = 20.0
SPECTRUM_HI = 8000.0
FILTER_LP = 0
FILTER_HP = 1
FILTER_BP = 2


def spectrum_edges() -> list[float]:
    """Log-spaced edges from 20 Hz to 8 kHz. One more edge than there are bands."""

    import math

    log_lo = math.log(SPECTRUM_LO)
    log_hi = math.log(SPECTRUM_HI)
    return [math.exp(log_lo + (log_hi - log_lo) * i / SPECTRUM_BANDS) for i in range(SPECTRUM_BANDS + 1)]


def spectrum_total(features) -> float:
    total = 0.0
    for index in range(SPECTRUM_BANDS):
        total += float(getattr(features, f"spec_{index:02d}", 0.0) or 0.0)
    return total


def filter_edges(values: dict[str, float]) -> tuple[float, float]:
    """The Hz span the rhythm is listening through."""

    kind = int(round(float(values.get("filter_type", FILTER_HP))))
    lo = float(values.get("filter_lo", 2000.0))
    hi = float(values.get("filter_hi", SPECTRUM_HI))
    if kind == FILTER_LP:
        return SPECTRUM_LO, max(SPECTRUM_LO + 1.0, lo)
    if kind == FILTER_BP:
        start, end = sorted((lo, hi))
        return start, max(start + 1.0, end)
    return min(lo, SPECTRUM_HI - 1.0), SPECTRUM_HI


def filter_share(features, values: dict[str, float]) -> float | None:
    """Fraction of the 20 Hz–8 kHz energy inside the filter. None without a spectrum."""

    if spectrum_total(features) <= 1e-8:
        return None
    lo, hi = filter_edges(values)
    edges = spectrum_edges()
    share = 0.0
    for index in range(SPECTRUM_BANDS):
        start, end = edges[index], edges[index + 1]
        overlap = min(end, hi) - max(start, lo)
        width = end - start
        if overlap > 0.0 and width > 0.0:
            share += float(getattr(features, f"spec_{index:02d}")) * (overlap / width)
    return share


def _legacy_filter(features, rhythm: str, level: float) -> bool:
    """Older analyses have no spectrum. Keep the shipped band split for those."""

    if rhythm == "broken":
        return features.high_ratio >= level and features.high_ratio >= features.mid_ratio
    if rhythm == "percussive":
        return features.mid_ratio > features.high_ratio and features.mid_ratio >= level
    return True


def filter_passes(features, rhythm: str, values: dict[str, float]) -> bool:
    if "filter" not in RHYTHM_SPECS[rhythm]:
        return True
    level = float(values.get("filter_level", RHYTHM_SPECS[rhythm]["filter"]["level"]))
    share = filter_share(features, values)
    if share is None:
        return _legacy_filter(features, rhythm, level)
    return share >= level


def definition_matches(features, rhythm: str, values: dict[str, float]) -> bool:
    groups = group_results(features, rhythm, values)
    if not groups:
        return False
    matched = [ok for _name, ok, _rules in groups]
    if RHYTHM_SPECS[rhythm].get("match") == "any":
        rules = any(matched)
    else:
        rules = all(matched)
    return rules and filter_passes(features, rhythm, values)


def rhythm_gates(features, presets: dict[str, dict[str, float]] | None = None) -> dict[str, bool]:
    """Which rhythm definitions the slice meets, after the priority rules."""

    values = normalize_presets(presets)
    gates = {rhythm: definition_matches(features, rhythm, values[rhythm]) for rhythm in RHYTHM_SPECS}
    if gates["driving"] or gates["bouncy"] or gates["broken"]:
        gates["rolling"] = False
    if gates["broken"]:
        gates["percussive"] = False
    return gates
