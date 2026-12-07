# Local guide

How to work with this repository locally.

## Prerequisites

- macOS with DaVinci Resolve 20 installed.
- External scripting enabled for Python in Resolve (see the official example
  `python_get_resolve.py` under
  `/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Examples/`).
- Resolve running with the target project open and the target bin selected
  in the media pool. The bin must be empty; its name should match the source
  folder name (a mismatch is a warning, not a failure).

## Setup

    python3 -m venv .venv
    source .venv/bin/activate

No third-party dependencies; standard library only.

## Running

Once the script is implemented:

    python add_shots_and_masks.py <source_folder>

## Connection

The script connects through the official module

    /Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules/DaVinciResolveScript.py

via `DaVinciResolveScript.scriptapp("Resolve")`.

## Working conventions

- SPEC.md is the single source of truth. Every behaviour change must update
  SPEC.md in the same change.
- Code and docs in simple English; descriptive names; docstrings on modules,
  classes, and public functions.
- No new dependencies without a SPEC.md update.

## Troubleshooting

- `Unable to find module DaVinciResolveScript` — check the module path above.
- Script exits with a connection error — Resolve is not running or no project
  is open.
- Script aborts on the bin check — select the bin in the media pool and make
  sure it is empty.