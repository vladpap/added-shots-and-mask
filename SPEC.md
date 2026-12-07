# SPEC — added_shots_and_mask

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

The script never creates, renames, or deletes bins or clips. It only adds
mattes' clips into a bin the user prepared by hand.

The script is an **external Python process** (project venv) talking to an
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
  The module is first imported normally (it works when PYTHONPATH is set);
  the per-platform path above is the fallback. Obtained via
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

- The script does **not** create a bin. It works on the bin currently selected
  in the media pool (`MediaPool.GetCurrentFolder()`, README line 232).
- **Desirable check (warning only):** the bin name equals the source folder
  base name (e.g. `20261203_1`). On mismatch the script prints a warning and
  continues.
- **Critical check (hard stop):** the bin must be empty
  (`Folder.GetClipList()` returns no items). If it is not empty, the script
  aborts before importing anything.
- **Hard rule:** a matte folder is imported only if its frame count equals
  the shot's frame count. A matte folder with a different count is never
  imported; the run skips it and continues with the next matte/shot. Every
  skipped matte is listed in the final report.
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

Not used, reserved for future discussion: `MediaPool.DeleteClipMattes`
(line 242), `MediaPool.DeleteClips` (line 234).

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
4. Scan the source tree and classify directories:
   - shot: a directory directly containing an `.exr` sequence;
   - matte: a directory whose name contains `matte` or `mask`, or that
     directly contains a `.tiff`/`.tif`/`.png` sequence, at any depth (top
     level or nested inside another folder);
   - ignored: directories with neither (e.g. the `.rules` folders with `.json`
     metadata seen in real deliveries).
   Shots are processed in alphabetical order.
5. Match each matte to the shot whose base name (the shot folder name minus
   the trailing `_v<VER>`) is a prefix of the matte folder name; a matte
   without a matching shot is reported as unmatched and not imported.
6. For each shot, compare every matched matte folder's frame count (computed
   from its files) against the shot's count. Mismatches are recorded for the
   final report; those matte folders are skipped during import.
7. For each shot: compute the frame range from its files; import one clipInfo
   entry via `ImportMedia`.
8. For each matched matte folder of the shot: if its frame count differs from
   the shot's, skip it (already recorded for the report); otherwise collect
   the sorted frame paths, attach them with `AddClipMattesToMediaPool`, and
   verify with `GetClipMatteList`.
9. Print a per-shot summary (frame range, imported matte count), then a final
   report listing: skipped mattes (shot, matte folder, both counts),
   unmatched mattes, and unexpected media files found anywhere in the tree
   (e.g. `.mp4`, `.mov`) with their paths. Exit code 0 on success, non-zero
   with a message on failure.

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

- PNG matte sequences are not covered by any real delivery yet; the PNG path
  is implemented per spec but untested live.

## 8. Acceptance criteria

- After the run, the bin matches the reference structure: clip labels, matte
  nesting, frame ranges, alphabetical order.
- Running on a non-empty bin aborts with a clear message and imports nothing.
- A matte folder whose frame count differs from its shot's is not imported,
  the run continues, and the final report lists it with both counts.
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

Bin creation, timeline assembly, rendering, color, proxies, and any
destructive cleanup or resume of a partially filled bin.