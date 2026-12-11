# Auto Tagger

Auto Tagger listens to a folder of DJ audio and writes two labels into each file:

- **Vibe** goes in the Comment field.
- **Rhythm** goes in Grouping and in Comment 2.

Traktor Pro 4 can show those fields in the browser. The labels come from a fixed list. When the runner-up score is within 10% of the winner, the field holds both, winner first, as in `warm/peak`.

With no arguments, a window opens. You can also run it from the command line.

## Setup

Python 3.10 or newer is required.

```powershell
cd C:\Users\tiago\Desktop\ferramentas\auto_tagger
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
```

WAV, AIFF, and FLAC decode directly. MP3 decodes when the installed `soundfile` build includes MPEG support (the current Windows wheels do). M4A needs **ffmpeg** on `PATH`. If an MP3 will not open, install ffmpeg as well, then open a new terminal so the command is visible:

```powershell
ffmpeg -version
```

## Window

```powershell
python auto_tagger.py
```

The window always analyzes every track, including ones that already have Comment and Grouping. Nothing is written during that pass.

- **Workers** is how many tracks are analyzed at once. The default is 2. Each worker loads the audio libraries, and more than a couple at once can exhaust the Windows paging file. The run never starts more than 4.
- **Analyze** predicts a vibe and a rhythm for every file. The **Was** column shows the labels already in the file.
- Each row has **Write** or **Rewrite**, and **Compare** once a track is selected. Compare adds that song to the detail panel. Each measurement is one block with a shaded row per song. Drag the bar between the list and the detail panel to give either side more room.
- **Calibrate** is one preset per rhythm: knobs, short faders, and a listen filter (low pass, high pass, or band pass, plus frequency). Knobs that share a measurement draw a matching ring; hovering one brightens the set. Hover a control for what it means. The library list updates on the next Analyze. The numbers are saved in `rhythm_presets.json` next to the app. Reset restores one rhythm. The underlying score weights stay fixed.

Drop a music folder onto the dashed area. The scan includes subfolders, then analysis starts. You can also paste a path or use **Browse**, then press **Analyze**.

The list and the panel under it show one result per track. Click a row to make it the base, then **Compare** on other rows to stack them in the detail panel, one shaded row per song. Drag the divider to resize that panel. **Cancel** finishes the tracks already in progress. **Labels** lists the vocabulary. **Open CSV** appears after an analysis.

## Command line

Preview a library and write `tag_preview.csv` into that folder. Nothing in the audio files is changed:

```powershell
python auto_tagger.py --path "D:\DJ\house" --dry-run --workers 4
```

The table is `Track | BPM | Vibe | Rhythm`. Write the tags for real:

```powershell
python auto_tagger.py --path "D:\DJ\house" --workers 4
```

Rewrite files that already have both a Comment and a Grouping (or Comment 2):

```powershell
python auto_tagger.py --path "D:\DJ\house" --overwrite
```

`--gui` opens the window. `--gui --path "D:\DJ\house"` opens it with that folder filled in.

## Labels

Vibe is written to Comment (`COMM` on ID3, `COMMENT` on FLAC, `©cmt` on M4A):

| Label | Meaning |
| --- | --- |
| `warm` | Melodic, harmonic, soulful, uplifting, high tonal warmth |
| `chill` | Deep, laid-back, ambient, low energy, sparse |
| `hypnotic` | Trippy, repetitive, mid-energy, steady drone or loop |
| `dark` | Tense, industrial, brooding, dull spectrum, dissonant |
| `peak` | High-energy, explosive, dense, loud, bright transients |
| `release` | Energy falling through the analyzed slice, breakdown or outro |

Rhythm is written to Grouping and Comment 2 (`TIT1` plus `TXXX:COMMENT2` and `TXXX:Comment 2` on ID3, `GROUPING` and `COMMENT2` on FLAC, `©grp` and a freeform `COMMENT2` atom on M4A):

| Label | Meaning |
| --- | --- |
| `driving` | Clear regular 4/4, defined kick peaks, kicks and bass on the grid |
| `rolling` | Garage-like groove with a heavy sub rolling under the drums |
| `bouncy` | Swung, funky, off-beat; the bass moves a lot but the pattern repeats |
| `broken` | Amen-style peaks that step off the 4/4, energy in the high band (2–8 kHz) |
| `minimal` | Sparse, and each element is a well defined hit |
| `percussive` | Tribal, jungle-color, Brazilian funk: tropical timbre in the mid band (200 Hz–2 kHz) |

## How a track is classified

Each file is read as mono at 22050 Hz. The sample is 60 seconds starting at 35% of the track. Tracks shorter than that are used in full. Title, artist, artwork, BPM, and key tags are not part of the decision, and writing the new labels does not remove them.

`librosa` measures loudness, spectral brightness, harmonic versus percussive energy, sub-bass, onset density, beat regularity, swing, and how uneven the gaps between hits are. Each label gets a score from those measurements. The highest score wins. Exact ties break in a fixed order (`peak` before `dark` before `warm`, and `driving` before `rolling` before `bouncy`).

The gates that add a bonus on top of the base score:

- **release** — loudness falls by at least 2.5% of its mean every second inside the slice
- **peak** — RMS at least 0.13, onset strength at least 1.1, spectral centroid at least 1600 Hz, and dynamic range at least 12 dB. A loud flat wall is not a peak.
- **chill** — RMS at most 0.04 and fewer than 1.5 percussive onsets per second
- **warm** — a clear major chord (harmonic ratio at least 0.55, major lean at least 0.60), or an open chord color that matches neither major nor minor (both leans under 0.25) with a bright centroid and real dynamic range
- **hypnotic** — a quiet steady loop, or a loud wall whose dynamic range stays under 9 dB with almost no slope and very low flatness
- **dark** — dull and noisy, or low and atonal with no drum pattern
- **driving** — regularity at least 0.55, onset crest at least 2.2, swing under 0.35, onsets between 1 and 5.5 per second, sub-bass ratio from 0.10 up to 0.40, and sub continuity under 0.82. A sub that keeps rolling is not this label.
- **rolling** — sub-bass ratio at least 0.18 and sub continuity at least 0.82, regularity at least 0.60, swing under 0.40. Continuity is the roll; a real mix rarely puts 40% of its energy in the sub.
- **bouncy** — sub-bass ratio at least 0.12 and regularity at least 0.35, plus either a clear swing (index at least 0.40) or a smaller swing (at least 0.24) on a loose grid (regularity at most 0.63, at least 4 onsets per second).
- **broken** — either uneven high-band peaks that leave the grid, or a tight repeating high-band cell (high band leads the mid band, crest at least 3.95, regularity at least 0.72, gaps slightly uneven rather than a pure metronome).
- **minimal** — at most 1.6 onsets per second and onset crest at least 2.0, so the hits are few and each one is clear.
- **percussive** — mid-band share above the high-band share, at least 3 onsets per second, percussive ratio at least 0.35. Not used when the broken gate already matched.

The weights and the rest of the gates are next to `classify_vibe` and `classify_rhythm` in `auto_tagger.py`. The same file always gets the same labels.

`release` describes the analyzed minute, not the whole arrangement. A breakdown that sits in the last few seconds of the track is outside that window.

## What gets skipped

Every file is analyzed, including ones that already have Comment and Grouping. On the command line, those files are not written unless you pass `--overwrite`. In the window, writing is a separate step: after the results are on screen, confirm the replacement. Existing words do not have to be from this vocabulary.

When a file is tagged, the main Comment is replaced with the vibe. Other comment frames that have their own description are kept. Artwork, BPM, key, title, and artist are left as they are. ID3 tags are saved as **v2.3** with UTF-16 text, which is the version Traktor Pro 4 reads for `COMM` and `TIT1`.

## Traktor Pro 4

### Show the columns

1. Open a playlist or the folder you tagged.
2. Right-click a column header in the track list.
3. Tick **Comment**. Tick **Comment 2**. Tick **Grouping** if that column is in the list.
4. Drag a header sideways if you want the columns next to BPM.

Vibe is the Comment. Rhythm is Grouping, and the same word is also stored as Comment 2.

You can build a Smartlist from these fields: right-click **Playlists**, choose **Create Smartlist**, and filter on **Comment** or **Comment2**.

### Read the new tags

Traktor keeps a copy of some tags in its collection. Comment in particular is often read from the file on the first import and then stored in `collection.nml`. A later edit on disk does not always replace that copy.

Check the file itself first:

1. In the browser tree, open **Explorer** and go to the folder you tagged.
2. The Explorer list reads the file. Comment should show the vibe. Grouping, when the column is available, shows the rhythm.

Then refresh the collection:

1. Right-click **Track Collection** in the browser tree.
2. Choose **Check Consistency**.
3. Read the report. This is the maintenance command in the Traktor Pro 4 manual. It repairs missing files and can pick up tag changes, but it does not guarantee a new Comment for tracks that were already in the collection.

If the Explorer view is right and the collection still shows the old Comment, Traktor is using the value it stored earlier. Some builds also put **Read File Tags** (or **Import Tags**) on the track right-click menu. Use that if you see it: it reloads metadata and does not rebuild the beatgrid.

If that item is not there and Check Consistency left the old Comment in place:

- Removing the tracks from the collection and importing them again reads the file. Cue points and grids that live only in the collection can be lost. Lock a grid in Traktor before you do this if you need to keep it, and prefer this only for tracks whose cues you can rebuild.
- Leave Traktor completely quit before any outside edit of `collection.nml`. The Comment value is an attribute on each track entry. Cue points and the beatgrid are separate data, so a careful comment-only edit does not touch them. Do not edit that file while Traktor is open. Traktor will overwrite it on quit.

Rhythm in Grouping (`TIT1` / `GROUPING` / `©grp`) is the file field other DJ software also calls Grouping. Traktor's **Comment 2** column is often kept inside the collection rather than read back from `TXXX:COMMENT2`. The tag is still written, so a tool that reads ID3 will see it, and Traktor will show it when it maps that frame or when you use Grouping.

## Files

- `auto_tagger.py` — analysis, tagging, and the command line
- `auto_tagger_gui.py` — the window
- `requirements.txt` — `librosa`, `numpy`, `mutagen`, `tqdm`, `soundfile`, `tkinterdnd2`

The first tracks in a batch are slower. Numba compiles the audio functions once per worker, then the rest of the folder moves faster.

## Log

Every run appends to `auto_tagger.log` in the folder you scanned. **Open log** in the window opens that file. Each line is a timestamp, the process id, and either a decode step or a full traceback.

If a worker is killed or a file runs out of memory, that track goes back on the queue. The run continues with one worker, then in this process if needed, and the file is tried again on a 15 second slice. Tracks that only failed because a neighbor crashed are not left as errors. A real decode failure (for example an M4A file when ffmpeg is not installed) is logged once and shown in the table.
