# Local guide

How to work with this repository locally.

## Prerequisites

- DaVinci Resolve 20 installed (macOS, Windows, or Linux).
- External scripting enabled for Python in Resolve (see the official example
  `python_get_resolve.py` under
  `/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Examples/`).
- Resolve running with the target project open and the target bin selected
  in the media pool. The bin must be empty; its name should match the source
  folder name (a mismatch is a warning, not a failure).

## Setup

    python3.11 -m venv .venv
    source .venv/bin/activate

No third-party dependencies; standard library only.

## Running

Once the script is implemented:

    python add_shots_and_masks.py <source_folder>

Every successful run appends its console output as one accordion section
(newest first) to `import_reports.html` next to the script; fatal exits
write no report.

## Connection

The script connects through the official module `DaVinciResolveScript`,
located per platform (same table as the official example
`python_get_resolve.py`):

- macOS: `/Library/Application Support/Blackmagic Design/DaVinci Resolve/Developer/Scripting/Modules/`
- Windows: `%PROGRAMDATA%\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting\Modules\`
- Linux: `/opt/resolve/Developer/Scripting/Modules/`

obtained via `DaVinciResolveScript.scriptapp("Resolve")`.

Setting PYTHONPATH is not required: when the ordinary import fails, or
yields a module without the `scriptapp` API (a shadowing file on the
Python path), the script loads the module directly from the platform
directory.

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