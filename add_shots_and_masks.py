"""Add rendered shots and their mattes to a DaVinci Resolve media pool bin.

Reads a source folder of rendered shots (EXR sequences per shot folder,
TIFF/PNG sequences per matte folder) and imports every shot as one sequence
clip into the currently selected media pool bin. Every matte sequence whose
frame count matches the shot's is attached to the shot clip as a matte;
mismatched mattes are skipped and reported. Unmatched mattes and unexpected
media files (e.g. mp4/mov) are reported but never imported. The script never
creates, renames, or deletes bins or clips.

Resolution rules, checked from the first frame of each sequence: a shot is
imported only when its EXR resolution is not smaller than the reference
resolution (the open timeline's, else the project's); a skipped shot and all
its mattes go into the final report. A matte is attached only when its
resolution equals the shot's; mismatches are skipped and reported. Image
files carry no frame rate of their own — Resolve imports sequences at the
project/timeline frame rate; a timeline frame rate differing from the
project's produces a warning only.

See SPEC.md for the full specification.
"""

import argparse
import importlib.util
import os
import re
import struct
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

# ANSI colors for terminal output. Errors and skipped mattes are red,
# warnings and report soft events are yellow, success lines are green.
COLOR_ERROR = "\033[31m"
COLOR_WARNING = "\033[33m"
COLOR_SUCCESS = "\033[32m"
COLOR_RESET = "\033[0m"

# Per-shot result table: header labels, the columns that hold numbers
# (right-aligned), and the gap between columns. Borderless by design.
# The table shows what the script did; a shot whose attached-matte count
# differs from the count Resolve reports goes into the report instead.
SHOT_TABLE_HEADERS = (
    "Шот",
    "Кадры",
    "Кадров",
    "Разрешение",
    "Кол-во масок",
)
SHOT_TABLE_RIGHT_ALIGNED_COLUMNS = (1, 2, 3, 4)
SHOT_TABLE_COLUMN_GAP = "  "


def colors_enabled() -> bool:
    """Return True when ANSI colors should be emitted.

    Colors are used only when stdout is a terminal and the NO_COLOR
    environment variable is not set.
    """
    if os.environ.get("NO_COLOR"):
        return False
    return sys.stdout.isatty()


def colored(text: str, color: str) -> str:
    """Wrap text in an ANSI color when colors are enabled, else plain."""
    if not colors_enabled():
        return text
    return f"{color}{text}{COLOR_RESET}"


def enable_windows_virtual_terminal() -> None:
    """Enable ANSI escape processing on the legacy Windows console.

    No-op on other platforms; on Windows 10+ terminals this is already on.
    """
    if not sys.platform.startswith("win"):
        return
    import ctypes

    kernel32 = ctypes.windll.kernel32
    handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
    mode = ctypes.c_uint32()
    if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
        kernel32.SetConsoleMode(handle, mode.value | 0x0004)


def error_exit(message: str) -> None:
    """Print a red error message to stderr and exit with code 1."""
    print(colored(message, COLOR_ERROR), file=sys.stderr)
    sys.exit(1)


def format_shot_table(rows: list) -> str:
    """Format per-shot result rows as a borderless aligned table.

    Every column is padded to the width of its widest cell including the
    header row, so all rows line up in clean vertical columns: the shot
    name is left-aligned, all numeric columns right-aligned. Columns are
    separated by SHOT_TABLE_COLUMN_GAP and no borders are drawn.

    Args:
        rows: one tuple per shot with five display strings, in the order
            of SHOT_TABLE_HEADERS.

    Returns:
        The full table text: a header row followed by one row per shot.
    """
    widths = [
        max([len(header)] + [len(row[column]) for row in rows])
        for column, header in enumerate(SHOT_TABLE_HEADERS)
    ]

    def align_cell(text: str, column: int) -> str:
        if column in SHOT_TABLE_RIGHT_ALIGNED_COLUMNS:
            return text.rjust(widths[column])
        return text.ljust(widths[column])

    def format_cells(cells) -> str:
        return SHOT_TABLE_COLUMN_GAP.join(
            align_cell(cell, column) for column, cell in enumerate(cells)
        ).rstrip()

    lines = [format_cells(SHOT_TABLE_HEADERS)]
    lines.extend(format_cells(row) for row in rows)
    return "\n".join(lines)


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


class ImageHeaderError(Exception):
    """Raised when an image file's header cannot be parsed as expected.

    The message names the offending file and the reason, so the caller can
    turn it into a console error with a clear path.
    """


def read_null_terminated_string(handle, file_path: Path) -> bytes:
    """Read one null-terminated ASCII string from an open file handle.

    Args:
        handle: the file handle positioned at the string's first byte.
        file_path: the file being read, used for error messages only.

    Returns:
        The string bytes without the terminating null.

    Raises:
        ImageHeaderError: when the end of the file is reached before the
            null byte (truncated header).
    """
    characters = bytearray()
    while True:
        character = handle.read(1)
        if not character:
            raise ImageHeaderError(f"{file_path}: header ends mid-string")
        if character == b"\x00":
            return bytes(characters)
        characters.extend(character)


def read_exr_frame_resolution(file_path: Path) -> tuple:
    """Read pixel width and height from one EXR file's header.

    Parses the OpenEXR attribute list: magic number, a version/flags word
    that is skipped, then null-terminated attribute name and type strings
    with little-endian sizes, ending with an empty name. The resolution is
    taken from the 'dataWindow' box2i attribute (falling back to
    'displayWindow'); the box extent gives (xMax - xMin + 1, yMax - yMin + 1),
    which is correct even when the window origin is negative.

    Args:
        file_path: path to the EXR file.

    Returns:
        (width, height) in pixels.

    Raises:
        ImageHeaderError: when the magic number, attribute structure, or
            window attribute is missing or malformed.
    """
    with open(file_path, "rb") as handle:
        if handle.read(4) != b"\x76\x2f\x31\x01":
            raise ImageHeaderError(f"{file_path}: not an EXR file (bad magic)")
        handle.read(4)  # version/flags word; the attribute walk only needs the skip
        fallback_resolution = None
        while True:
            attribute_name = read_null_terminated_string(handle, file_path)
            if not attribute_name:
                break  # an empty name marks the end of the header
            attribute_type = read_null_terminated_string(handle, file_path)
            size_bytes = handle.read(4)
            if len(size_bytes) != 4:
                raise ImageHeaderError(f"{file_path}: truncated attribute size")
            attribute_size = int.from_bytes(size_bytes, "little")
            attribute_value = handle.read(attribute_size)
            if len(attribute_value) != attribute_size:
                raise ImageHeaderError(f"{file_path}: truncated attribute value")
            if (
                attribute_type == b"box2i"
                and attribute_name in (b"dataWindow", b"displayWindow")
                and attribute_size >= 16
            ):
                x_min, y_min, x_max, y_max = struct.unpack("<4i", attribute_value[:16])
                resolution = (x_max - x_min + 1, y_max - y_min + 1)
                if attribute_name == b"dataWindow":
                    return resolution
                fallback_resolution = resolution
        if fallback_resolution is not None:
            return fallback_resolution
        raise ImageHeaderError(f"{file_path}: no dataWindow/displayWindow attribute")


def read_png_frame_resolution(file_path: Path) -> tuple:
    """Read pixel width and height from one PNG file's IHDR chunk.

    Verifies the 8-byte PNG signature, then the first chunk: it must be
    IHDR with at least 8 bytes of data, whose first two big-endian uint32
    values are the width and height.

    Args:
        file_path: path to the PNG file.

    Returns:
        (width, height) in pixels.

    Raises:
        ImageHeaderError: when the signature or the IHDR chunk is missing
            or malformed.
    """
    with open(file_path, "rb") as handle:
        if handle.read(8) != b"\x89PNG\r\n\x1a\n":
            raise ImageHeaderError(f"{file_path}: not a PNG file (bad signature)")
        chunk_length = int.from_bytes(handle.read(4), "big")
        if handle.read(4) != b"IHDR":
            raise ImageHeaderError(f"{file_path}: first chunk is not IHDR")
        if chunk_length < 8:
            raise ImageHeaderError(f"{file_path}: IHDR chunk too short")
        header = handle.read(chunk_length)
        width = int.from_bytes(header[0:4], "big")
        height = int.from_bytes(header[4:8], "big")
    return width, height


# TIFF first-IFD tags for the pixel dimensions, and the field types that
# hold them as single values.
TIFF_WIDTH_TAG = 256
TIFF_HEIGHT_TAG = 257
TIFF_SHORT_TYPE = 3
TIFF_LONG_TYPE = 4


def read_tiff_tag_value(entry: bytes, endian: str, file_path: Path) -> int:
    """Return the value of one TIFF IFD entry read here.

    Supports the single-value SHORT (type 3) and LONG (type 4) forms; the
    SHORT value lives in the first two bytes of the 4-byte value field.

    Args:
        entry: the 12-byte IFD entry.
        endian: '<' for little-endian files, '>' for big-endian ones.
        file_path: the file being read, used for error messages only.

    Returns:
        The entry's integer value.

    Raises:
        ImageHeaderError: when the field type or count is not a supported
            single-value form.
    """
    field_type, value_count = struct.unpack(endian + "HI", entry[2:8])
    if field_type == TIFF_SHORT_TYPE and value_count == 1:
        return struct.unpack(endian + "H", entry[8:10])[0]
    if field_type == TIFF_LONG_TYPE and value_count == 1:
        return struct.unpack(endian + "I", entry[8:12])[0]
    raise ImageHeaderError(
        f"{file_path}: unsupported TIFF tag type {field_type} with count {value_count}"
    )


def read_tiff_frame_resolution(file_path: Path) -> tuple:
    """Read pixel width and height from one TIFF file's first IFD.

    Reads the byte order ('II' little-endian, 'MM' big-endian), the 42
    magic, then seeks to the first IFD and scans its entries for tag 256
    (ImageWidth) and tag 257 (ImageLength). Big TIFF (64-bit offsets) and
    stripped formats are not supported.

    Args:
        file_path: path to the TIFF file.

    Returns:
        (width, height) in pixels.

    Raises:
        ImageHeaderError: when the file is not a classic TIFF or the
            width/height tags are missing or oddly typed.
    """
    with open(file_path, "rb") as handle:
        byte_order = handle.read(2)
        if byte_order == b"II":
            endian = "<"
        elif byte_order == b"MM":
            endian = ">"
        else:
            raise ImageHeaderError(f"{file_path}: not a TIFF file (bad byte order)")
        if struct.unpack(endian + "H", handle.read(2))[0] != 42:
            raise ImageHeaderError(f"{file_path}: not a classic TIFF (magic != 42)")
        ifd_offset = struct.unpack(endian + "I", handle.read(4))[0]
        handle.seek(ifd_offset)
        entry_count = struct.unpack(endian + "H", handle.read(2))[0]
        width = None
        height = None
        for _entry_index in range(entry_count):
            entry = handle.read(12)
            if len(entry) != 12:
                raise ImageHeaderError(f"{file_path}: truncated IFD")
            tag = struct.unpack(endian + "H", entry[:2])[0]
            if tag == TIFF_WIDTH_TAG:
                width = read_tiff_tag_value(entry, endian, file_path)
            elif tag == TIFF_HEIGHT_TAG:
                height = read_tiff_tag_value(entry, endian, file_path)
        if width is None or height is None:
            raise ImageHeaderError(f"{file_path}: missing width/height tag")
    return width, height


def read_first_frame_resolution(sequence_folder) -> tuple:
    """Read the pixel resolution from a sequence folder's first frame.

    Dispatches on the folder's extension: EXR headers for shots, IHDR for
    PNG mattes, first-IFD tags for TIFF mattes. Only the first frame is
    read, by design (user decision of 2026-12-07).

    Args:
        sequence_folder: a SequenceFolder with at least one frame file.

    Returns:
        (width, height) in pixels.

    Raises:
        ImageHeaderError: when the folder has no frames, the extension is
            unknown, or the header cannot be parsed.
    """
    if not sequence_folder.frame_files:
        raise ImageHeaderError(f"{sequence_folder.path}: sequence has no frames")
    first_frame_path = sequence_folder.frame_files[0]
    extension = sequence_folder.extension.lower()
    if extension == ".exr":
        return read_exr_frame_resolution(first_frame_path)
    if extension == ".png":
        return read_png_frame_resolution(first_frame_path)
    if extension in (".tiff", ".tif"):
        return read_tiff_frame_resolution(first_frame_path)
    raise ImageHeaderError(
        f"{first_frame_path}: unsupported sequence extension '{extension}'"
    )


def read_resolution_or_exit(sequence_folder) -> tuple:
    """Read a sequence's first-frame resolution; exit with a clear message on failure.

    A header that cannot be parsed means corrupt delivery data; the run
    stops instead of importing unverifiable media.

    Args:
        sequence_folder: the sequence whose first frame defines the
            resolution.

    Returns:
        (width, height) in pixels.
    """
    try:
        return read_first_frame_resolution(sequence_folder)
    except ImageHeaderError as error:
        error_exit(f"Не удалось прочитать разрешение файла: {error}")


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
            error_exit(
                "Не найден модуль DaVinciResolveScript; Resolve установлен? "
                f"Ожидаемый путь: {module_path}"
            )
        spec = importlib.util.spec_from_file_location(
            "DaVinciResolveScript", module_path
        )
        resolve_script = importlib.util.module_from_spec(spec)
        sys.modules["DaVinciResolveScript"] = resolve_script
        spec.loader.exec_module(resolve_script)

    resolve = resolve_script.scriptapp("Resolve")
    if resolve is None:
        error_exit("Не удалось подключиться к Resolve; он запущен?")

    project = resolve.GetProjectManager().GetCurrentProject()
    if project is None:
        error_exit("В Resolve не открыт проект.")
    return resolve, project


def check_target_bin(current_bin, source_folder: Path) -> None:
    """Validate the currently selected bin against the spec rules.

    A bin name that differs from the source folder name is a warning only.
    A non-empty bin is a hard stop: nothing is imported.

    Exits with a clear message when the bin is missing or non-empty.
    """
    if current_bin is None:
        error_exit("В media pool не выбран бин; выберите целевой бин.")
    bin_name = current_bin.GetName()
    if bin_name != source_folder.name:
        print(
            colored(
                f"ПРЕДУПРЕЖДЕНИЕ: имя бина '{bin_name}' не совпадает с "
                f"именем папки-источника '{source_folder.name}'.",
                COLOR_WARNING,
            )
        )
    if current_bin.GetClipList():
        error_exit(
            f"Бин '{bin_name}' не пуст; скрипт требует пустой бин и "
            "прерывается до импорта."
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
        error_exit(
            "В текущей сборке DaVinci Resolve нет MediaStorage."
            "AddClipMattesToMediaPool; маски не могут быть подцеплены. "
            "Обновите DaVinci Resolve до сборки со скриптовым API, "
            "содержащим matte-методы."
        )


@dataclass(frozen=True)
class ReferenceVideoSettings:
    """Resolution and frame rate that imported media is checked against.

    Attributes:
        width: reference width in pixels.
        height: reference height in pixels.
        frame_rate: reference frame rate in frames per second.
        source_description: human-readable label of where the values came
            from (the open timeline or the project settings).
    """

    width: int
    height: int
    frame_rate: float
    source_description: str


def read_video_setting(settings_object, key: str):
    """Return one GetSetting value, or None when it is absent or blank.

    Args:
        settings_object: a Resolve Project or Timeline object exposing
            GetSetting.
        key: the setting key to read.

    Returns:
        The raw setting value, or None when the key yields nothing usable.
    """
    value = settings_object.GetSetting(key)
    if value is None or value == "":
        return None
    return value


def get_reference_video_settings(project) -> ReferenceVideoSettings:
    """Return the reference resolution and frame rate for the checks.

    The open timeline is the reference when one is open; otherwise the
    project settings are. A timeline that lacks usable resolution values
    falls back to the project. Both objects expose the same keys
    ('timelineResolutionWidth', 'timelineResolutionHeight',
    'timelineFrameRate'); see the scripting README section "Looking up
    Project and Clip properties". Verified live on Resolve 20.3.0.10.

    Args:
        project: the current Resolve project object.

    Returns:
        ReferenceVideoSettings with integer width and height and a float
        frame rate.

    Exits with a clear message when no usable reference can be read.
    """
    timeline = project.GetCurrentTimeline()
    candidate_objects = []
    if timeline is not None:
        candidate_objects.append((timeline, f"таймлайн '{timeline.GetName()}'"))
    candidate_objects.append((project, "проект"))
    for settings_object, source_description in candidate_objects:
        width = read_video_setting(settings_object, "timelineResolutionWidth")
        height = read_video_setting(settings_object, "timelineResolutionHeight")
        frame_rate = read_video_setting(settings_object, "timelineFrameRate")
        if width is None or height is None or frame_rate is None:
            continue
        try:
            return ReferenceVideoSettings(
                width=int(width),
                height=int(height),
                frame_rate=float(frame_rate),
                source_description=source_description,
            )
        except (TypeError, ValueError):
            continue
    error_exit(
        "Не удалось прочитать эталонные разрешение и частоту кадров из "
        "настроек проекта или таймлайна (ключи timelineResolutionWidth, "
        "timelineResolutionHeight, timelineFrameRate)."
    )


def warn_on_frame_rate_mismatch(project) -> None:
    """Warn when the open timeline's frame rate differs from the project's.

    Image sequences carry no frame rate of their own: Resolve imports them
    at the project/timeline frame rate. A timeline frame rate that differs
    from the project's is a warning only — the run continues (user
    decision of 2026-12-07).
    """
    timeline = project.GetCurrentTimeline()
    if timeline is None:
        return
    project_frame_rate = read_video_setting(project, "timelineFrameRate")
    timeline_frame_rate = read_video_setting(timeline, "timelineFrameRate")
    if project_frame_rate is None or timeline_frame_rate is None:
        return
    try:
        project_value = float(project_frame_rate)
        timeline_value = float(timeline_frame_rate)
    except (TypeError, ValueError):
        return
    if project_value != timeline_value:
        print(
            colored(
                f"ПРЕДУПРЕЖДЕНИЕ: частота кадров таймлайна "
                f"'{timeline.GetName()}' ({timeline_value:g}) отличается от "
                f"частоты кадров проекта ({project_value:g}).",
                COLOR_WARNING,
            )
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
        error_exit(f"ImportMedia не вернул клип для шота '{shot.path.name}'.")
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
        error_exit(
            f"AddClipMattesToMediaPool не сработал для маски "
            f"'{matte.path.name}' на шоте '{shot_item.GetName()}'."
        )


def build_parser() -> argparse.ArgumentParser:
    """Return the command-line parser with usage and description."""
    parser = argparse.ArgumentParser(
        prog="add_shots_and_masks.py",
        description=(
            "Импортирует отрендеренные шоты (EXR-секвенции) и их маски "
            "(TIFF/PNG-секвенции) из папки-источника в текущий выбранный "
            "пустой бин media pool DaVinci Resolve."
        ),
    )
    parser.add_argument(
        "source_folder",
        help="полный путь к папке-источнику, содержащему папки шотов и масок",
    )
    return parser


def main(argv=None) -> int:
    """Run the script; return the process exit code."""
    enable_windows_virtual_terminal()
    parser = build_parser()
    if argv is None:
        argv = sys.argv[1:]
    if not argv:
        parser.print_help()
        return 2
    args = parser.parse_args(argv)

    source_folder = Path(args.source_folder)
    if not source_folder.is_dir():
        print(
            colored(
                f"ОШИБКА: '{source_folder}' не существует или не является "
                "директорией.",
                COLOR_ERROR,
            )
        )
        return 2

    resolve, project = connect_to_resolve()
    media_pool = project.GetMediaPool()
    if media_pool is None:
        error_exit("У проекта нет media pool.")
    current_bin = media_pool.GetCurrentFolder()
    check_target_bin(current_bin, source_folder)
    media_storage = resolve.GetMediaStorage()
    ensure_matte_api_available(media_storage)

    reference = get_reference_video_settings(project)
    print(
        colored(
            f"Эталон: {reference.width}x{reference.height} @ "
            f"{reference.frame_rate:g} fps ({reference.source_description}).",
            COLOR_SUCCESS,
        )
    )
    warn_on_frame_rate_mismatch(project)

    shots, mattes, unexpected_media = scan_source_tree(source_folder)
    skipped_mattes = []
    unmatched_mattes = []
    for matte in mattes:
        if match_matte_to_shot(matte, shots) is None:
            unmatched_mattes.append(matte)

    imported_shots = 0
    skipped_shots = []
    shot_table_rows = []
    matte_count_mismatches = []
    for shot in shots:
        shot_resolution = read_resolution_or_exit(shot)
        if (
            shot_resolution[0] < reference.width
            or shot_resolution[1] < reference.height
        ):
            shot_mattes = [
                matte for matte in mattes if match_matte_to_shot(matte, shots) is shot
            ]
            skipped_shots.append((shot, shot_resolution, shot_mattes))
            continue
        shot_item = import_shot_clip(media_pool, shot)
        imported_shots += 1
        attached_count = 0
        for matte in mattes:
            if match_matte_to_shot(matte, shots) is not shot:
                continue
            if matte.frame_count != shot.frame_count:
                skipped_mattes.append(
                    (
                        shot,
                        matte,
                        f"кадров у маски={matte.frame_count}, "
                        f"кадров у шота={shot.frame_count}",
                    )
                )
                continue
            matte_resolution = read_resolution_or_exit(matte)
            if matte_resolution != shot_resolution:
                skipped_mattes.append(
                    (
                        shot,
                        matte,
                        f"разрешение маски {matte_resolution[0]}x"
                        f"{matte_resolution[1]} не совпал с разрешением "
                        f"шота {shot_resolution[0]}x{shot_resolution[1]}",
                    )
                )
                continue
            attach_matte(media_storage, shot_item, matte)
            attached_count += 1
        attached_mattes = media_pool.GetClipMatteList(shot_item)
        if attached_count != len(attached_mattes):
            matte_count_mismatches.append(
                (shot.path.name, attached_count, len(attached_mattes))
            )
        shot_table_rows.append(
            (
                shot.path.name,
                f"[{shot.first_frame}-{shot.last_frame}]",
                str(shot.frame_count),
                f"{shot_resolution[0]}x{shot_resolution[1]}",
                str(attached_count),
            )
        )

    if shot_table_rows:
        print(colored(format_shot_table(shot_table_rows), COLOR_SUCCESS))

    summary_parts = [f"импортировано шотов: {imported_shots}"]
    if skipped_shots:
        summary_parts.append(f"пропущено шотов: {len(skipped_shots)}")
    summary_parts.append(f"найдено папок масок: {len(mattes)}")
    print(colored("\nОтчёт: " + ", ".join(summary_parts) + ".", COLOR_SUCCESS))
    if skipped_shots:
        print(
            colored(
                f"Пропущенные шоты (разрешение меньше эталонного "
                f"{reference.width}x{reference.height}):",
                COLOR_ERROR,
            )
        )
        for shot, shot_resolution, shot_mattes in skipped_shots:
            print(
                colored(
                    f"  {shot.path.name}: разрешение "
                    f"{shot_resolution[0]}x{shot_resolution[1]}",
                    COLOR_ERROR,
                )
            )
            for matte in shot_mattes:
                print(
                    colored(
                        f"    не импортирована маска: {matte.path.name}",
                        COLOR_ERROR,
                    )
                )
    if skipped_mattes:
        print(
            colored(
                "Пропущенные маски (кадры или разрешение не совпали с шотом):",
                COLOR_ERROR,
            )
        )
        for shot, matte, reason in skipped_mattes:
            print(
                colored(f"  {matte.path.name}: {reason}", COLOR_ERROR)
            )
    if unmatched_mattes:
        print(
            colored(
                "Несопоставленные маски (нет шота с нужным префиксом имени):",
                COLOR_WARNING,
            )
        )
        for matte in unmatched_mattes:
            print(colored(f"  {matte.path.name}", COLOR_WARNING))
    if unexpected_media:
        print(colored("Неожиданные медиафайлы (не импортированы):", COLOR_WARNING))
        for path in unexpected_media:
            print(colored(f"  {path}", COLOR_WARNING))
    if matte_count_mismatches:
        print(
            colored(
                "Несовпадение числа масок (сколько подцепил скрипт / "
                "сколько сообщает Resolve):",
                COLOR_ERROR,
            )
        )
        for shot_name, attached_count, reported_count in matte_count_mismatches:
            print(
                colored(
                    f"  {shot_name}: подцеплено {attached_count}, "
                    f"в бине {reported_count}",
                    COLOR_ERROR,
                )
            )
    return 0


if __name__ == "__main__":
    sys.exit(main())