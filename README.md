# added_shots_and_mask

Python tool that imports rendered shots and their mattes into a DaVinci
Resolve 20 media pool bin.

What it does (the full rules live in SPEC.md):

- reads a source folder of rendered shots: EXR sequences per shot folder,
  TIFF/PNG sequences per matte folder (mattes may be nested subfolders);
- imports each shot as one sequence clip into the currently selected bin;
- attaches each matte sequence to its shot clip as a matte;
- skips mattes whose frame count differs from the shot's and reports them,
  unmatched mattes, and unexpected media files (e.g. mp4/mov) in a final
  report.

The script never creates, renames, or deletes bins or clips. It runs as an
external Python process (venv) against an already running Resolve.

Status: specification complete; the script is in development.

Docs:

- SPEC.md — living specification: rules, API surface, acceptance criteria.
- GUIDE.md — local setup and development guide.

Planned quick start (after the script lands):

    python3.11 -m venv .venv
    .venv/bin/python add_shots_and_masks.py <source_folder>