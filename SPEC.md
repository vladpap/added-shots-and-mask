# SPEC — added-shots-and-mask

Living specification for the Python script that adds rendered shots and their
mattes into a DaVinci Resolve media pool. Future changes to the script must
update this file in the same change.

Status: draft for review. Facts marked [verified] were checked on this machine
on 2026-12-07 against the installed DaVinci Resolve 20 and its official
scripting documentation.

## 1. Purpose

Given a source folder of rendered shots, populate the **currently selected,
empty** media pool bin with:

- one clip per shot folder (EXR sequence), and
- one matte clip per matte folder (TIFF or PNG sequence), attached to the
  shot clip as a matte.

The import only adds: it never renames, overwrites, or deletes bins or
clips, and it fills a bin the user prepared by hand. The one exception
(user instruction of 2026-12-13): the window script's "Добавить <имя
папки>" button creates an empty target bin named after the source folder
inside the bin currently selected in Resolve, behind a confirmation
window, and selects it — the import itself still only adds.

Two scripts share these rules: the external process
`add_shots_and_masks.py` and the in-Resolve window script
`add_shots_masks.py` (Workspace > Scripts). Window-specific behaviour is
marked below.

The external script is an **external Python process** (project venv) talking to an
already running DaVinci Resolve 20 with the target project open. It works on
the current project.

## 2. Runtime environment [verified]

- Resolve app: `/Applications/DaVinci Resolve/DaVinci Resolve.app`.
- Official scripting documentation (matches the installed version):
  `/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/README.txt`.
- Connection module, platform-dependent (same table as the official example
  `Examples/python_get_resolve.py`):
  - macOS: `/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules/DaVinciResolveScript.py`
  - Windows: `%PROGRAMDATA%\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting\Modules\DaVinciResolveScript.py`
  - Linux: `/opt/resolve/Developer/Scripting/Modules/DaVinciResolveScript.py`
  The module is first imported normally (it works when PYTHONPATH is
  set); the import is then checked for `scriptapp` — a shadowing file or
  a truncated copy imports cleanly without the API — and the per-platform
  path above is the fallback. The official bootstrap replaces its own
  sys.modules entry with the fusionscript library while it executes, so
  the fallback returns the swapped module, not the bootstrap object.
  Hardened 2026-12-07 after a field failure where an unset PYTHONPATH
  hit the fallback and the stale bootstrap object caused an
  `AttributeError` on `scriptapp`. Obtained via
  `DaVinciResolveScript.scriptapp("Resolve")`.
- Platform neutrality: the source folder comes from the command line and all
  filesystem work uses `pathlib` (no hardcoded POSIX paths), so the same
  script runs on macOS, Windows, and Linux.
- Execution: external Python 3.11 inside a venv created at the project root
  (`python3.11 -m venv .venv`). No third-party dependencies; standard
  library only.
- Resolve must be running with the target project open and the target bin
  selected in the media pool; otherwise the script exits with a clear error.
- [verified 2026-12-07] The matte Add methods (`AddClipMattesToMediaPool`,
  `AddTimelineMattesToMediaPool`) live on the **MediaStorage** object
  (`resolve.GetMediaStorage()`), not on MediaPool; the bundled README.txt
  (dated 2025-11-29) lists them under the MediaStorage section. They are
  present and callable on the installed Resolve 20.3.0.10, both from the
  internal console and from an external Python process. `GetClipMatteList`
  and `DeleteClipMattes` live on MediaPool. (An earlier same-day session
  looked for the Add methods on MediaPool and wrongly concluded the build
  lacked them; corrected.) The script pre-checks the MediaStorage method
  and exits before any import when it is missing.

## 3. Source folder layout [verified]

Example: `/Volumes/home01d/Work/FinalCredits/che3/20261203/20261203_1`.

- Shots arrive as EXR sequences: `<SHOT>_v<VER>.<FRAME>.exr`, frame numbers
  zero-padded to four digits (e.g. `1001`).
- Mattes arrive as TIFF or PNG sequences:
  `<SHOT>_matte[_<NN>]_v<VER>.<FRAME>.tiff` / `.png`, same padding.
- A shot may have zero, one, or several matte folders. Frame ranges normally
  equal the shot range, but the script computes each range from the files
  actually present, per folder.
- Matte detection uses two signals, because the artists sometimes get names
  wrong: the folder name contains `matte` or `mask`, or the directory directly
  contains a TIFF/TIF/PNG sequence. Matte folders may appear as nested subfolders at
  any depth; such directories are imported too. A name-only matte (no frames)
  falls under the frame-count rule and is reported as skipped.
- Non-media nested folders exist in real deliveries (a `.rules` directory
  with `.json` files inside every shot/matte folder); they are ignored.
- Unexpected media files (e.g. `.mp4`, `.mov`) are never imported; they are
  listed in the final report.

## 4. Target bin rules [verified against user screenshot and user instruction]

- The import does **not** create a bin; it works on the bin currently
  selected in the media pool (`MediaPool.GetCurrentFolder()`, README line
  232). The window script's "Добавить <имя папки>" button is the separate,
  explicit, confirmation-gated bin creation described in section 1.
- **Desirable check (warning only):** the bin name equals the source folder
  base name (e.g. `20261203_1`). On mismatch the script prints a warning and
  continues.
- **Critical check (hard stop):** the bin must be **absolutely empty**
  (user instruction of 2026-12-13): no clips (`Folder.GetClipList()`), no
  sub-bins (`Folder.GetSubFolderList()`), and no timeline mattes
  (`MediaPool.GetTimelineMatteList()` when the build provides it). A bin
  holding any of them — including only nested bins — aborts the run before
  importing anything.
- **Hard rule:** a matte folder is imported only if its frame count and its
  resolution both equal the shot's. A matte folder that differs in either is
  never imported; the run skips it and continues with the next matte/shot.
  Every skipped matte is listed in the final report with the reason and both
  values.
- **Resolution gate:** a shot is imported only if its EXR resolution is not
  smaller than the reference resolution (the open timeline's, else the
  project's; first frame of the sequence). A smaller shot is not imported
  together with its mattes and appears in the final report; the run
  continues. See section 6, steps 4 and 7.
- Shot clip label: `<SHOT>_v<VER>.[<first>-<last>].exr` — the standard
  Resolve label for an imported image sequence. [verified live: the
  clipInfo import produced exactly `CIR002_0010_v007.[1001-1056].exr`.]
- Matte clip label: `<MATTE_FOLDER>.[<first>-<last>].<ext>`, where `<ext>` is
  `tiff` or `png` depending on the actual files; media pool type `Matte`,
  nested as a child of the shot clip in the bin.
- A shot without matte folders is valid: its clip stands alone.
- Shots are processed in alphabetical order of folder names.

## 5. API surface used [verified, README.txt line numbers]

- `MediaPool.GetCurrentFolder()` (line 232) — the bin currently selected in
  the media pool; `Folder.GetName()`, `Folder.GetClipList()` for the checks.
- `MediaPool.ImportMedia([{clipInfo}])` (lines 246–248). clipInfo keys:
  `FilePath` (printf-style template, e.g. `name.%04d.exr`), `StartIndex`,
  `EndIndex`. One clipInfo imports as one MediaPoolItem, label
  `name_[first-last].ext`. Format-agnostic (docs example uses `.dpx`).
  Caveat (line 247): if the Resolve setting *Show Individual Frames* is on,
  frames import individually. The API does not expose this setting; the user
  must keep it off.
- `MediaStorage.AddClipMattesToMediaPool(MediaPoolItem, [paths], stereoEye)`
  (README MediaStorage section, line 211) — adds media files as mattes of
  the given clip; the API equivalent of the Finder context menu *Add to
  Media Pool as a Matte*. Reached via `resolve.GetMediaStorage()`.
- `MediaPool.GetClipMatteList(MediaPoolItem)` (line 240) — verification.
- `MediaPool.AddSubFolder(folder, name)`, `MediaPool.SetCurrentFolder(folder)`,
  `Folder.GetSubFolderList()`, and `MediaPool.GetTimelineMatteList(folder)` —
  used by the window script's add-bin button (create and select the target
  bin) and by the absolutely-empty check (section 4). Listed in the Resolve
  scripting API reference (checked 2026-12-13); not yet live-probed.
- `Project:GetSetting(key)` and `Timeline:GetSetting(key)` (README section
  "Looking up Project and Clip properties"; a call without arguments returns
  a snapshot of all queryable keys). Keys used by the script:
  `timelineResolutionWidth`, `timelineResolutionHeight`,
  `timelineFrameRate`. [verified live 2026-12-07 on Resolve 20.3.0.10:
  width/height come back as strings, frame rate as float; the Timeline
  object exposes the same keys and currently matches the project, but may
  diverge when a timeline is adjusted by hand.]
- `Project:GetCurrentTimeline()` — the open timeline or None; decides
  whether the timeline or the project is the reference.

Not used, reserved for future discussion: `MediaPool.DeleteClipMattes`
(line 242), `MediaPool.DeleteClips` (line 234), `MediaPoolItem:GetClipProperty`
(which does report `FPS` and `Resolution` per clip — available for future
post-import verification, but not used: the FPS check is warning-only by
user decision of 2026-12-07).

## 6. Script behaviour

Invocation: `python add_shots_and_masks.py <source_folder>`.

- `<source_folder>` is a required positional argument: the full path to the
  source folder. The script validates that the path exists and is a
  directory; otherwise it exits with a clear error.
- Run without arguments: the script prints help (usage and a short
  description) and exits with a non-zero code.
- Console messages (help, warnings, errors, per-shot lines, final report)
  are printed in Russian (user instruction of 2026-12-07); code, comments,
  and docs stay in English.
- Terminal output is colored (user instruction of 2026-12-07): errors and
  skipped mattes are red; warnings, unmatched mattes, and unexpected media
  are yellow; shot lines and the report summary are green. Coloring is
  active only when stdout is a TTY and NO_COLOR is unset; the legacy
  Windows console gets virtual-terminal mode enabled via ctypes.

1. Connect to Resolve; fail fast with a clear message if unavailable or no
   project is open.
2. Get the currently selected bin; fail if there is none.
3. Run the bin checks from section 4: warn on name mismatch, abort on a
   non-empty bin. Then verify the running build provides
   `MediaStorage.AddClipMattesToMediaPool`; exit before scanning or
   importing when it does not.
4. Read the reference video settings: the open timeline's
   `timelineResolutionWidth`/`timelineResolutionHeight` when a timeline is
   open, otherwise the project's (user decision of 2026-12-07); print the
   reference in green. When an open timeline's `timelineFrameRate` differs
   from the project's, print a yellow warning and continue (warning only,
   user decision of 2026-12-07). Image files carry no frame rate of their
   own — Resolve imports sequences at the project/timeline frame rate. Exit
   with a clear error when no usable reference can be read.
5. Scan the source tree and classify directories:
   - shot: a directory directly containing an `.exr` sequence;
   - matte: a directory whose name contains `matte` or `mask`, or that
     directly contains a `.tiff`/`.tif`/`.png` sequence, at any depth (top
     level or nested inside another folder);
   - ignored: directories with neither (e.g. the `.rules` folders with `.json`
     metadata seen in real deliveries).
   Shots are processed in alphabetical order.
6. Match each matte to the shot whose base name (the shot folder name minus
   the trailing `_v<VER>`) is a prefix of the matte folder name; a matte
   without a matching shot is reported as unmatched and not imported.
7. Per-shot resolution gate (user decision of 2026-12-07): parse the first
   EXR frame's resolution (the `dataWindow` attribute, falling back to
   `displayWindow`). When it is smaller than the reference resolution in
   either dimension, the shot is not imported together with all of its
   mattes; it is recorded for the final report with the reason and its
   matte folders, and the run continues with the next shot. An unparsable
   first-frame header counts as corruption: the shot is skipped and
   reported the same way (not fatal, user decision of 2026-12-07).
8. Integrity check of every shot that passed the resolution gate, before
   import (user decision of 2026-12-07). The frame-continuity check runs
   first, at the very beginning of the integrity check (user instruction
   of 2026-12-08): the sequence's numbering must be consecutive — a gap
   in the middle (a missing frame between the first and the last) fails
   it for any format; absence at the start or the end is not a gap. A
   shot failing continuity is skipped together with all of its mattes,
   none of them imported; a matte failing continuity is skipped alone
   (user instruction of 2026-12-08). Everything lands in the report
   either way and the run continues. The same continuity rule applies to
   every matte (step 10). Each EXR file then gets a structural check
   (header attribute walk plus the line offset table — every offset and
   the last scanline record must fit inside the file), and the sequence
   gets a statistical size check (each file's size must stay within
   `EXR_SIZE_DEVIATION_LIMIT_PERCENT` = 25% of the sequence's median
   file size; the measured legitimate spread on real deliveries is
   <= 6.1%). EXR pixel data is deliberately not decompressed — too slow
   for large deliveries; a same-size bit flip therefore goes undetected
   (accepted trade-off). A zero-byte file fails for any format. A
   corrupted shot is not imported together with all of its mattes;
   everything goes into the report and the run continues. The window
   script adds a "Проверка целостности файлов" checkbox, on by default
   (user instruction of 2026-12-13): with it off, the per-file integrity
   checks are skipped for shots and mattes alike — a plain import — while
   the resolution gate and the matte matching stay on. The run output
   carries a rule-delimited warning right after the setup block, and the
   report's summary line records "проверка целостности: отключена".
9. For each shot: compute the frame range from its files; import one clipInfo
   entry via `ImportMedia`.
10. For each matched matte folder of the shot: first compare frame counts —
    a difference from the shot's skips the matte (recorded for the report).
    Then run the integrity checks: frame-number continuity first (step
    8), then the per-format checks (TIFF: structural plus deflate
    decompression with Adler-32; PNG: per-chunk CRC-32 walk). A matte
    failing any of them is skipped alone — the shot and its other mattes
    are unaffected — with everything recorded in the report (user
    instruction of 2026-12-08). Otherwise parse the first frame's
    resolution; a difference from the shot's resolution also skips the
    matte (recorded for the report with both resolutions). Otherwise
    collect the sorted frame paths and attach the whole sequence with
    `AddClipMattesToMediaPool` (a first-frame-only attach stores a
    single-frame matte; verified 2026-12-09), and verify with
    `GetClipMatteList`. Only the first frame of each sequence is parsed
    (user decision of 2026-12-07).
11. Stream the per-shot results to the terminal as each shot completes, so
    the run shows live progress (user decision of 2026-12-07): the
    borderless table header prints before the first imported shot; each
    imported shot prints its aligned green row immediately (columns: shot,
    frame range, frame count, resolution, matte count; the shot name
    left-aligned, the numeric columns right-aligned; column widths are
    pre-computed from the scan so streamed rows line up); each skipped
    shot prints a red line with its reason right away. Then print the
    final report listing: skipped shots
    (with the reason — resolution or corruption — and their matte folders),
    skipped mattes (shot, matte folder, reason — frame count, resolution,
    or corruption, with both values where applicable), unmatched mattes,
    and unexpected media files found anywhere in the tree (e.g. `.mp4`,
    `.mov`) with their paths. When a shot's attached-matte count differs
    from the count `GetClipMatteList` reports for it, a red line with both
    numbers is printed at the end of the report (user instruction of
    2026-12-07). Exit code 0 on success — skipped shots and mattes do not
    change it; non-zero with a message on failure.
12. On success, append the run's captured console output as one accordion
    section to the cumulative HTML report next to the script
    (`import_reports.html`), always automatic and without a flag (user
    decision of 2026-12-07): the newest section comes first and stays
    open, older sections collapse. The accordion header carries the
    section title — the bin name, or, when the bin name differs from the
    source folder name, the last folder of the source path — followed by
    the Resolve project name and the run timestamp (user decision of
    2026-12-07); a meta line shows the bin name and the source path.
    Main text renders at 10px (root font-size 10px, user decision of
    2026-12-07, replacing the initial half-of-browser-default rule);
    headings and the meta line scale proportionally (1.25rem /
    0.85rem); the page body font is the system monospace
    stack; console colors map to darker CSS variants readable on a white
    page; the file is self-contained (no external CSS/JS) and written
    atomically through a temporary file. On every save the current style
    block replaces the stored one, so style changes also reach older
    sections. A missing section marker rebuilds the file with a warning;
    a write failure is a warning only. Fatal exits bypass the report by
    design: it records completed runs. The window script
    (`add_shots_masks.py`) has no HTML report: it appends one plain-text
    entry per successful run to the cumulative report in
    `~/Documents/Scripts/import_reports.txt` (user instruction of
    2026-12-13 — moved out of the scripts folder; the folder is created on
    demand). Each entry is headed by a rule line, the header (bin · project
    · timestamp), and another rule line, followed by the run's captured
    console output; a write failure is a console warning only.

Safety invariant: the script only adds. It never deletes, renames, or
overwrites existing media pool items. A non-empty bin is an error, not a
resume point: re-running the script on a bin it filled aborts by design.

## 7. Live run results (2026-12-07, Resolve 20.3.0.10)

Resolved by the live run on the `20261203_1` delivery (16 shots, 36 mattes,
exit 0):

- `AddClipMattesToMediaPool` accepts a single first-frame path and creates
  one sequence matte per folder: `GetClipMatteList` counts equal the matte
  folder counts per shot.
- Clip selection is irrelevant: the API takes the MediaPoolItem explicitly.
- *Show Individual Frames* is off in this project: every clipInfo import
  produced one clip with a `[first-last]` label.

Still open:

- PNG matte sequences are not covered by any real delivery yet; the PNG
  path is implemented per spec and unit-tested with synthetic clean and
  corrupt PNGs, but no live delivery has contained PNG mattes.
- The FPS-mismatch warning is mock-tested only: the project and the open
  timeline currently share 24 fps, so a real mismatch has not been
  observed.
- EXR pixel data is not decompressed during the integrity check (accepted
  trade-off): a same-size bit flip inside EXR data goes undetected.
- A rerun on 2026-12-07 with the resolution and frame-rate checks enabled
  (bin `20261203_1`, 16 shots, 36 mattes, exit 0) confirmed the new checks
  live: every shot and matte parsed to 2048x858, equal to the open
  timeline's reference (`REEL_F_260708`, 24 fps, so no mismatch warning);
  nothing was skipped. The reference line reads the open timeline first:
  "Эталон: 2048x858 @ 24 fps (таймлайн 'REEL_F_260708')". The resolution
  skip branches were exercised by a synthetic delivery on the same day:
  SMALL_0010_v001 (1024x429, smaller than the reference) was skipped with
  its matte, and CIR003_0260_matte_badres_v004 (1920x1080) was skipped
  with both resolutions reported.
- A synthetic delivery with deliberate corruption (2026-12-07) exercised
  the integrity branches live: a truncated EXR shot (offset table beyond
  end of file) and a size-outlier EXR shot (+2 MB vs the sequence median)
  were each skipped together with their mattes, a matte with a corrupt
  deflate strip was skipped and reported with the reason, clean shots
  imported with their mattes; exit 0. Unit-level checks additionally
  caught a zero-byte file and a corrupt PNG chunk CRC, and confirmed the
  real delivery's 57 folders all pass.

## 8. Acceptance criteria

- After the run, the bin matches the reference structure: clip labels, matte
  nesting, frame ranges, alphabetical order.
- Running on a non-empty bin aborts with a clear message and imports nothing.
- A bin holding clips, nested bins, or timeline mattes is not absolutely
  empty: the run aborts with a clear message and imports nothing (section 4).
- With the window's integrity checkbox off, the run imports without the
  per-file integrity checks, and both the run output and the report record
  that the check was disabled.
- The cumulative text report lives in `~/Documents/Scripts/
  import_reports.txt`; the folder is created on demand.
- A matte folder whose frame count differs from its shot's is not imported,
  the run continues, and the final report lists it with both counts.
- A matte folder whose resolution differs from its shot's is not imported,
  the run continues, and the final report lists it with both resolutions.
- A shot whose EXR resolution is smaller than the reference resolution (the
  open timeline's, else the project's) is not imported; it and its matte
  folders appear in the final report and the run continues.
- An open timeline whose frame rate differs from the project's produces a
  yellow warning; the run continues.
- An unreadable reference resolution/frame rate produces a clear error and
  a non-zero exit code.
- A sequence file that fails an integrity check (EXR structure or size
  outlier, TIFF deflate data, PNG chunk CRC, zero-byte file) skips its
  matte and is reported; a corrupted shot skips the shot and all of its
  mattes, both appear in the report, and the run continues.
- An unparsable first-frame header skips the shot or matte and is reported
  like corruption; it is no longer a fatal error.
- A shot whose attached-matte count differs from the count Resolve reports
  for it produces a red report line at the end with both numbers.
- Each successful run appends one accordion section to the cumulative HTML
  report next to the script, mirroring the console output with its colors;
  a second run adds a second section and collapses the first.
- A PNG matte sequence is imported the same way as a TIFF one.
- A nested mask subfolder is imported as a matte of the matching shot.
- `.mp4`/`.mov` files are not imported and appear in the final report.
- A bin name that differs from the folder name produces a warning but does
  not block the run.
- Missing Resolve, closed project, or no selected bin produce a clear error
  message and a non-zero exit code.
- Running without arguments prints help and exits non-zero; a path that does
  not exist or is not a directory produces a clear error and a non-zero exit
  code.

## 9. Out of scope

Timeline assembly, rendering, color, proxies, and any destructive cleanup
or resume of a partially filled bin. Bin creation is out of scope for the
import itself; the sole bin creation is the window script's explicit,
confirmation-gated add-bin button (section 1, user instruction of
2026-12-13).