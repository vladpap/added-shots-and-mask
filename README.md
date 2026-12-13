<p align="center">
  <img src="https://raw.githubusercontent.com/vladpap/added-shots-and-mask/main/assets/logo.png" alt="NIKA digital" width="200">
</p>

<h1 align="center">added-shots-and-mask</h1>

<p align="center">
  Rendered shots and mattes into a DaVinci Resolve 20 media pool —<br>
  from the terminal or from a window inside Resolve.
</p>

<p align="center">
  <img src="https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white" alt="Python 3.11">
  <img src="https://img.shields.io/badge/DaVinci_Resolve-20-16161D?logo=blackmagicdesign&logoColor=white" alt="DaVinci Resolve 20">
  <img src="https://img.shields.io/badge/macOS-tested-lightgrey?logo=apple&logoColor=white" alt="macOS tested">
  <img src="https://img.shields.io/badge/dependencies-stdlib_only-success" alt="Standard library only">
  <img src="https://img.shields.io/badge/spec-SPEC.md-007ec6" alt="SPEC.md">
  <img src="https://img.shields.io/badge/status-implemented-brightgreen" alt="Status: implemented">
</p>

Python tools that import rendered shots and their mattes into a DaVinci
Resolve 20 media pool bin. Two scripts share the same rules (SPEC.md);
`place_shots.py` is a companion window script that stacks imported clips
onto the project's timelines.

<table>
  <tr>
    <td align="center"><img src="https://raw.githubusercontent.com/vladpap/added-shots-and-mask/main/assets/logo_python.png" alt="Python" width="64"></td>
    <td align="center"><img src="https://raw.githubusercontent.com/vladpap/added-shots-and-mask/main/assets/logo_resolve.png" alt="DaVinci Resolve" width="64"></td>
    <td align="center"><img src="https://raw.githubusercontent.com/vladpap/added-shots-and-mask/main/assets/scripts.png" alt="Script" width="72"></td>
  </tr>
  <tr>
    <td align="center"><b>External script</b><br>
      <code>add_shots_and_masks.py</code><br>
      CLI against a running Resolve</td>
    <td align="center"><b>Window script</b><br>
      <code>add_shots_masks.py</code>, <code>place_shots.py</code><br>
      windows inside Resolve</td>
    <td align="center"><b>Scripts helper</b><br>
      <code>link_script_to_resolve.sh</code><br>
      symlinks scripts into Resolve</td>
  </tr>
</table>

What the import does (the full rules live in SPEC.md):

- reads a source folder of rendered shots: EXR sequences per shot folder,
  TIFF/PNG sequences per matte folder (mattes may be nested subfolders);
- imports each shot as one sequence clip into the currently selected bin,
  but only when its EXR resolution is not smaller than the reference
  resolution (the open timeline's, else the project's); a skipped shot and
  all its mattes go into the report;
- attaches each matte sequence to its shot clip as a matte, but only when
  its frame count and resolution equal the shot's;
- checks the integrity of every sequence file: EXR — structure (header and
  line offset table) plus file size against the sequence median (±25%);
  TIFF — deflate decompression with Adler-32; PNG — per-chunk CRC-32; a
  zero-byte file fails for any format;
- skips mattes that differ from the shot's or are corrupted, and reports
  them, along with skipped shots (resolution or corruption), unmatched
  mattes, unexpected media files (e.g. mp4/mov), and any mismatch between
  the mattes the script attached and the mattes Resolve reports for a
  shot, in a final report; the run continues through corrupted files;
- warns when the open timeline's frame rate differs from the project's;
  image files carry no FPS of their own — Resolve imports sequences at the
  project/timeline frame rate.

The import only adds: it never renames, overwrites, or deletes bins or
clips. The one bin creation is the window script's explicit,
confirmation-gated "Добавить <имя папки>" button (see below).

Status: implemented and verified against a live Resolve 20.3.0.10 run
(16 shots, 36 mattes, exit 0). The window script ran live on 2026-12-13:
a full import with the integrity check switched off (that run predates
the report move, so its entry is in the old scripts-folder report; the
new location is verified by test, not by a live run yet).

Docs:

- SPEC.md — living specification: rules, API surface, acceptance criteria.
- GUIDE.md — local setup and development guide.

## Window script (add_shots_masks.py)

Install: put the file in Resolve's Fusion Scripts folder (Utility) and
restart Resolve, then run Workspace > Scripts > Utility > add_shots_masks.
From the terminal, `link_script_to_resolve.sh` does the linking:

    ./link_script_to_resolve.sh add_shots_masks.py

Window controls:

- **Папка с графикой для импорта** — Browse opens the native folder
  dialog; the last chosen folder seeds the next dialog.
- **Бин для импорта графики** — the bin currently selected in Resolve,
  read live; «⟲ Обновить» re-reads it. The bin must be **absolutely
  empty**: no clips, no sub-bins, no timeline mattes — a bin holding any
  of them aborts the run.
- **«Добавить <имя папки>»** — creates a bin named after the chosen source
  folder inside the currently selected bin, behind a confirmation window,
  and selects it; activates as soon as a folder is chosen.
- **«Выполнить импорт»** — runs the import; progress streams to the Fusion
  console, the status line shows the final summary.
- **«Проверка целостности файлов»** checkbox — on by default. Off means a
  plain import: the per-file integrity checks (EXR structure, TIFF
  decompression, PNG CRC, EXR size outliers, frame continuity) are
  skipped for shots and mattes alike; the resolution gate and the matte
  matching stay on. The run output and the report both record that the
  check was off.
- Status bar: the current message on the left, the credit
  «by Vladimir Papin · v<SCRIPT_VERSION>» on the right.

Reports (window scripts): one plain-text entry per successful run in
`~/Documents/Scripts/` — `import_reports.txt` for the importer,
`place_shots_reports.txt` for the timeline stacker (the folder is created
on demand). Each entry is headed by rule lines with the bin/project ·
timestamp; a write failure is a console warning only. Reports that used
to live next to the scripts stay where they were.

## place_shots.py

Window script (same install path): a checkbox per project timeline
stacks the imported clips onto the checked timelines; «Добавить треки»
adds an empty top video track on every checked timeline first. Its
cumulative text report lives in `~/Documents/Scripts/
place_shots_reports.txt`.

## link_script_to_resolve.sh

Terminal helper that symlinks a script file into Resolve's Utility
Scripts folder so it shows up under Workspace > Scripts (after a Resolve
restart). It checks that the folder exists, never overwrites a real file
at the link path, and is idempotent:

    ./link_script_to_resolve.sh <path-to-script>

## Usage (external script)

    python3.11 -m venv .venv   # once
    .venv/bin/python add_shots_and_masks.py <source_folder>

- `<source_folder>` is required: the full path to the folder containing the
  shot and matte folders. Running without arguments prints help (exit 2).
- Resolve must be running with the target project open and an empty bin
  selected; the bin name should match the folder name (a mismatch is a
  warning, a non-empty bin aborts before importing).
- Exit codes: 0 success; 2 CLI/argument errors; 1 fatal (Resolve not
  running, no project, non-empty bin, API failure).

## Terminal output

- Console messages are in Russian.
- Red — errors, skipped shots, and skipped mattes; yellow — warnings,
  unmatched mattes, unexpected media; green — the per-shot results and
  the report summary.
- Per-shot results stream to the terminal while the run proceeds: green
  table rows for imported shots, red lines for skipped shots — you see
  the progress live, then the final report.
- Colors appear only when stdout is a TTY and `NO_COLOR` is unset; the
  legacy Windows console enables virtual-terminal mode automatically.
  The in-Resolve console does not render ANSI colors, so the window
  scripts print plain text.

## HTML report (external script)

- every successful run appends one accordion section to
  `import_reports.html` next to the script — always automatic, no flag;
  the newest section is first and open, older ones collapse;
- the accordion header carries the section title — the bin name, or the
  source folder name when the bin name differs — plus the project name
  and the run timestamp; a meta line shows the bin and the source path;
- main text renders at 10px (headings 12.5px, meta line 8.5px); the
  section mirrors
  the console output verbatim: system monospace font, console colors
  mapped to darker variants readable on a white page; style updates
  reach older sections on the next save;
- the file is self-contained (no external CSS/JS) and works offline; it
  is written atomically, and a failed write is a warning only. Fatal
  exits write no report — it records completed runs.

## Color helper

For console output inside this project, reuse the helpers from
`add_shots_and_masks.py` instead of hardcoding escape codes:

    from add_shots_and_masks import COLOR_ERROR, COLOR_SUCCESS, colored, error_exit

    print(colored("шот CIR002_0010_v007 [1001-1056] кадров=56", COLOR_SUCCESS))
    error_exit("Бин не пуст; прерываюсь до импорта.")  # red to stderr, exit 1