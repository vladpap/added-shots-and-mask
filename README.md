# added-shots-and-mask

Python tool that imports rendered shots and their mattes into a DaVinci
Resolve 20 media pool bin.

What it does (the full rules live in SPEC.md):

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

The script never creates, renames, or deletes bins or clips. It runs as an
external Python process (venv) against an already running Resolve.

Status: implemented and verified against a live Resolve 20.3.0.10 run
(16 shots, 36 mattes, exit 0).

Docs:

- SPEC.md — living specification: rules, API surface, acceptance criteria.
- GUIDE.md — local setup and development guide.

Usage:

    python3.11 -m venv .venv   # once
    .venv/bin/python add_shots_and_masks.py <source_folder>

- `<source_folder>` is required: the full path to the folder containing the
  shot and matte folders. Running without arguments prints help (exit 2).
- Resolve must be running with the target project open and an empty bin
  selected; the bin name should match the folder name (a mismatch is a
  warning, a non-empty bin aborts before importing).
- Exit codes: 0 success; 2 CLI/argument errors; 1 fatal (Resolve not
  running, no project, non-empty bin, API failure).

Terminal output:

- Console messages are in Russian.
- Red — errors, skipped shots, and skipped mattes; yellow — warnings,
  unmatched mattes, unexpected media; green — the per-shot results and
  the report summary.
- Per-shot results stream to the terminal while the run proceeds: green
  table rows for imported shots, red lines for skipped shots — you see
  the progress live, then the final report.
- Colors appear only when stdout is a TTY and `NO_COLOR` is unset; the
  legacy Windows console enables virtual-terminal mode automatically.

HTML report:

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

Color helper:

For console output inside this project, reuse the helpers from
`add_shots_and_masks.py` instead of hardcoding escape codes:

    from add_shots_and_masks import COLOR_ERROR, COLOR_SUCCESS, colored, error_exit

    print(colored("шот CIR002_0010_v007 [1001-1056] кадров=56", COLOR_SUCCESS))
    error_exit("Бин не пуст; прерываюсь до импорта.")  # red to stderr, exit 1