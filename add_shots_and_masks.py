"""Add rendered shots and their mattes to a DaVinci Resolve media pool bin.

Reads a source folder of rendered shots (EXR sequences per shot folder,
TIFF/PNG sequences per matte folder) and imports every shot as one sequence
clip into the currently selected media pool bin. Every matte sequence whose
frame count matches the shot's is attached to the shot clip as a matte;
mismatched mattes are skipped and reported. Unmatched mattes and unexpected
media files (e.g. mp4/mov) are reported but never imported. The script never
creates, renames, or deletes bins or clips.

See SPEC.md for the full specification.
"""

import argparse
import importlib.util
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Extensions that identify shot and matte sequences, and unexpected media
# files that are reported but never imported.
SHOT_EXTENSIONS = (".exr",)
MATTE_EXTENSIONS = (".tiff", ".tif", ".png")
UNEXPECTED_MEDIA_EXTENSIONS = (".mp4", ".mov", ".avi", ".mkv", ".mxf")

# Name markers that identify a matte folder. Artists sometimes get names
# wrong, so content (a mask sequence) is an equally valid signal.
MATTE_NAME_MARKERS = ("matte", "mask")

# Trailing version suffix of a shot folder name, e.g. the "_v007" of
# "CIR002_0010_v007"; removed to get the shot base name used for matching.
VERSION_SUFFIX_PATTERN = re.compile(r"_v\d+$")


@dataclass
class SequenceFolder:
    """One directory that directly contains a numbered image sequence.

    Attributes:
        path: the directory itself.
        extension: lowercase sequence extension, e.g. ".exr".
        frame_files: sequence files sorted by frame number; empty for a
            name-only matte folder with no frames.
        first_frame: lowest frame number, or None when there are no files.
        last_frame: highest frame number, or None when there are no files.
        padding: digit width of the frame numbers in the file names.
        template_path: first file's path with the frame number replaced by a
            printf template (e.g. "...%04d.exr"), for ImportMedia clipInfo.
    """

    path: Path
    extension: str
    frame_files: list = field(default_factory=list)
    first_frame: int | None = None
    last_frame: int | None = None
    padding: int = 0
    template_path: Path | None = None

    @property
    def frame_count(self) -> int:
        """Number of frames present in the folder."""
        return len(self.frame_files)


def contains_matte_marker(directory_name: str) -> bool:
    """Return True when the folder name carries a matte name marker."""
    lowered = directory_name.lower()
    return any(marker in lowered for marker in MATTE_NAME_MARKERS)


def build_sequence_info(
    directory: Path, file_names: list, extension: str
) -> SequenceFolder:
    """Build a SequenceFolder from the file names directly inside one folder.

    Frame numbers are taken from the last dot-separated part of each file
    name (e.g. "CIR002_0010_v007.1001.exr" -> 1001). Files whose name does
    not end with a numeric frame part are ignored.

    Args:
        directory: the folder holding the sequence files.
        file_names: names of the sequence files (not full paths).
        extension: sequence extension to record, e.g. ".exr".

    Returns:
        A SequenceFolder with sorted frames, range, padding, and the
        ImportMedia template path. Empty frames when nothing matches.
    """
    parsed = []
    for file_name in file_names:
        stem = Path(file_name).stem
        base_name, dot, frame_text = stem.rpartition(".")
        if not dot or not frame_text.isdigit():
            continue
        parsed.append((int(frame_text), frame_text, base_name, file_name))
    if not parsed:
        return SequenceFolder(path=directory, extension=extension)

    parsed.sort(key=lambda entry: entry[0])
    first_frame, first_text, first_base, first_name = parsed[0]
    last_frame = parsed[-1][0]
    frame_files = [directory / entry[3] for entry in parsed]
    padding = len(first_text)
    template_path = directory / f"{first_base}.%0{padding}d{extension}"
    return SequenceFolder(
        path=directory,
        extension=extension,
        frame_files=frame_files,
        first_frame=first_frame,
        last_frame=last_frame,
        padding=padding,
        template_path=template_path,
    )


def choose_matte_extension(file_names: list) -> str:
    """Pick the extension of the most common kind among matte file names."""
    counts = {extension: 0 for extension in MATTE_EXTENSIONS}
    for file_name in file_names:
        lowered = file_name.lower()
        for extension in MATTE_EXTENSIONS:
            if lowered.endswith(extension):
                counts[extension] += 1
                break
    return max(MATTE_EXTENSIONS, key=lambda extension: counts[extension])


def scan_source_tree(source_root: Path):
    """Classify every directory under the source root.

    A directory directly containing .exr files is a shot. A directory whose
    name carries a matte marker or that directly contains a tiff/tif/png
    sequence is a matte, at any depth. Directories with neither are ignored
    (e.g. the .rules folders with .json metadata seen in real deliveries).
    Unexpected media files found anywhere are collected for the report.

    Args:
        source_root: the source folder given on the command line.

    Returns:
        (shots, mattes, unexpected_media): shots and mattes as
        SequenceFolder lists sorted by folder name, and unexpected media
        paths sorted alphabetically.
    """
    shots = []
    mattes = []
    unexpected_media = []
    for directory_path, _directory_names, file_names in os.walk(source_root):
        directory = Path(directory_path)
        shot_names = sorted(
            name for name in file_names if name.lower().endswith(SHOT_EXTENSIONS)
        )
        matte_names = sorted(
            name for name in file_names if name.lower().endswith(MATTE_EXTENSIONS)
        )
        for file_name in file_names:
            if file_name.lower().endswith(UNEXPECTED_MEDIA_EXTENSIONS):
                unexpected_media.append(directory / file_name)
        if shot_names:
            shots.append(build_sequence_info(directory, shot_names, SHOT_EXTENSIONS[0]))
        elif contains_matte_marker(directory.name) or matte_names:
            extension = choose_matte_extension(matte_names)
            mattes.append(build_sequence_info(directory, matte_names, extension))
    shots.sort(key=lambda info: info.path.name)
    mattes.sort(key=lambda info: info.path.name)
    unexpected_media.sort()
    return shots, mattes, unexpected_media


def match_matte_to_shot(matte: SequenceFolder, shots: list):
    """Return the shot whose base name prefixes the matte folder name.

    The shot base name is the shot folder name without its trailing
    "_v<VER>" suffix. Returns None when no shot matches.
    """
    for shot in shots:
        base_name = VERSION_SUFFIX_PATTERN.sub("", shot.path.name)
        if matte.path.name.startswith(base_name):
            return shot
    return None


def scripting_modules_directory() -> Path | None:
    """Return the platform-dependent official scripting Modules directory.

    Same table as the official example python_get_resolve.py. Returns None
    on an unknown platform.
    """
    if sys.platform.startswith("darwin"):
        return Path(
            "/Library/Application Support/Blackmagic Design/DaVinci "
            "Resolve/Developer/Scripting/Modules"
        )
    if sys.platform.startswith("win") or sys.platform.startswith("cygwin"):
        program_data = os.environ.get("PROGRAMDATA", "")
        return (
            Path(program_data)
            / "Blackmagic Design"
            / "DaVinci Resolve"
            / "Support"
            / "Developer"
            / "Scripting"
            / "Modules"
        )
    if sys.platform.startswith("linux"):
        return Path("/opt/resolve/Developer/Scripting/Modules")
    return None


def connect_to_resolve():
    """Connect to the running DaVinci Resolve application.

    Imports the official DaVinciResolveScript module, falling back to the
    platform-dependent Modules directory when it is not on sys.path.

    Returns:
        The Resolve application object.

    Exits with a clear message when Resolve cannot be reached or no project
    is open.
    """
    try:
        import DaVinciResolveScript as resolve_script
    except ImportError:
        modules_directory = scripting_modules_directory()
        module_path = (
            modules_directory / "DaVinciResolveScript.py"
            if modules_directory
            else None
        )
        if module_path is None or not module_path.exists():
            sys.exit(
                "Unable to find the DaVinciResolveScript module; is Resolve "
                "installed? Expected path: "
                f"{module_path}"
            )
        spec = importlib.util.spec_from_file_location(
            "DaVinciResolveScript", module_path
        )
        resolve_script = importlib.util.module_from_spec(spec)
        sys.modules["DaVinciResolveScript"] = resolve_script
        spec.loader.exec_module(resolve_script)

    resolve = resolve_script.scriptapp("Resolve")
    if resolve is None:
        sys.exit("Unable to connect to Resolve; is it running?")

    project = resolve.GetProjectManager().GetCurrentProject()
    if project is None:
        sys.exit("No project is open in Resolve.")
    return resolve, project


def check_target_bin(current_bin, source_folder: Path) -> None:
    """Validate the currently selected bin against the spec rules.

    A bin name that differs from the source folder name is a warning only.
    A non-empty bin is a hard stop: nothing is imported.

    Exits with a clear message when the bin is missing or non-empty.
    """
    if current_bin is None:
        sys.exit("No bin is selected in the media pool; select the target bin.")
    bin_name = current_bin.GetName()
    if bin_name != source_folder.name:
        print(
            f"WARNING: bin name '{bin_name}' differs from source folder "
            f"name '{source_folder.name}'."
        )
    if current_bin.GetClipList():
        sys.exit(
            f"Bin '{bin_name}' is not empty; the script requires an empty "
            "bin and aborts before importing anything."
        )


def ensure_matte_api_available(media_storage) -> None:
    """Exit early when the running build cannot attach mattes.

    The matte Add methods live on the MediaStorage object
    (resolve.GetMediaStorage()), not on MediaPool — the scripting README
    lists them under the MediaStorage section. Verified present on
    Resolve 20.3.0.10. Checking up front keeps the bin empty on failure
    instead of leaving a partially filled bin behind.
    """
    if not callable(getattr(media_storage, "AddClipMattesToMediaPool", None)):
        sys.exit(
            "The running DaVinci Resolve build does not provide "
            "MediaStorage.AddClipMattesToMediaPool; mattes cannot be "
            "attached. Update DaVinci Resolve to a build whose scripting "
            "API includes the matte methods."
        )


def import_shot_clip(media_pool, shot: SequenceFolder):
    """Import one shot sequence as a single clip; return its MediaPoolItem.

    Uses the clipInfo form of ImportMedia so the sequence arrives as one
    clip labelled like "name.[first-last].ext".
    """
    clip_info = {
        "FilePath": str(shot.template_path),
        "StartIndex": shot.first_frame,
        "EndIndex": shot.last_frame,
    }
    items = media_pool.ImportMedia([clip_info])
    if not items:
        sys.exit(f"ImportMedia returned no item for shot '{shot.path.name}'.")
    return items[0]


def attach_matte(media_storage, shot_item, matte: SequenceFolder) -> None:
    """Attach one matte sequence to a shot clip as a matte.

    Uses MediaStorage.AddClipMattesToMediaPool (the API equivalent of the
    Finder context menu "Add to Media Pool as a Matte"). Passes the first
    frame only, mirroring that menu, which Resolve sequence-detects from a
    single file. Exits with a clear message when the API refuses.
    """
    first_frame_path = str(matte.frame_files[0])
    if not media_storage.AddClipMattesToMediaPool(shot_item, [first_frame_path]):
        sys.exit(
            f"AddClipMattesToMediaPool failed for matte '{matte.path.name}' "
            f"on shot '{shot_item.GetName()}'."
        )


def build_parser() -> argparse.ArgumentParser:
    """Return the command-line parser with usage and description."""
    parser = argparse.ArgumentParser(
        prog="add_shots_and_masks.py",
        description=(
            "Import rendered shots (EXR sequences) and their mattes "
            "(TIFF/PNG sequences) from a source folder into the currently "
            "selected, empty DaVinci Resolve media pool bin."
        ),
    )
    parser.add_argument(
        "source_folder",
        help="full path to the source folder that contains shot and matte "
        "folders",
    )
    return parser


def main(argv=None) -> int:
    """Run the script; return the process exit code."""
    parser = build_parser()
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        parser.print_help()
        return 2
    args = parser.parse_args(argv)

    source_folder = Path(args.source_folder)
    if not source_folder.is_dir():
        print(f"ERROR: '{source_folder}' is not an existing directory.")
        return 2

    resolve, project = connect_to_resolve()
    media_pool = project.GetMediaPool()
    if media_pool is None:
        sys.exit("The project has no media pool.")
    current_bin = media_pool.GetCurrentFolder()
    check_target_bin(current_bin, source_folder)
    media_storage = resolve.GetMediaStorage()
    ensure_matte_api_available(media_storage)

    shots, mattes, unexpected_media = scan_source_tree(source_folder)
    skipped_mattes = []
    unmatched_mattes = []
    for matte in mattes:
        if match_matte_to_shot(matte, shots) is None:
            unmatched_mattes.append(matte)

    imported_shots = 0
    for shot in shots:
        shot_item = import_shot_clip(media_pool, shot)
        imported_shots += 1
        attached_count = 0
        for matte in mattes:
            if match_matte_to_shot(matte, shots) is not shot:
                continue
            if matte.frame_count != shot.frame_count:
                skipped_mattes.append((shot, matte))
                continue
            attach_matte(media_storage, shot_item, matte)
            attached_count += 1
        attached_mattes = media_pool.GetClipMatteList(shot_item)
        print(
            f"shot {shot.path.name} [{shot.first_frame}-{shot.last_frame}] "
            f"frames={shot.frame_count} mattes_attached={attached_count} "
            f"mattes_in_pool={len(attached_mattes)}"
        )

    print(f"\nReport: imported {imported_shots} shots, {len(mattes)} matte folders found.")
    if skipped_mattes:
        print("Skipped mattes (frame count differs from shot):")
        for shot, matte in skipped_mattes:
            print(
                f"  {matte.path.name}: matte frames={matte.frame_count}, "
                f"shot frames={shot.frame_count}"
            )
    if unmatched_mattes:
        print("Unmatched mattes (no shot with matching name prefix):")
        for matte in unmatched_mattes:
            print(f"  {matte.path.name}")
    if unexpected_media:
        print("Unexpected media files (not imported):")
        for path in unexpected_media:
            print(f"  {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())