"""Add rendered shots and their mattes to Resolve from inside Resolve.

Menu-script port of the external add_shots_and_masks.py tool: the same
source folder rules, resolution and integrity checks, and reporting, but
running inside the Resolve process (Workspace > Scripts > Utility).
Differences from the external version: the `resolve` API object is
injected (no connection code), console output is plain text (the Resolve
console does not render ANSI colors), the HTML report is replaced by a
cumulative plain-text report (import_reports.txt, one entry per
successful run, in ~/Documents/Scripts), and a small window follows the
to_clip_name.py pattern — a native folder picker (fusion.RequestDir) and
a colored status line. The last chosen source folder is remembered in
add_shots_masks_source.conf next to the scripts. The bin row carries a
"Добавить <имя папки>" button (user instruction of 2026-12-13) that
creates a bin named after the chosen source folder inside the bin
currently selected in Resolve — after a confirmation window — and
selects it, so the import target can be prepared without leaving the
window. This extends the SPEC.md rule "the script does not create a
bin", which predates the button.

Environment facts verified by probe on 2026-12-08: embedded Python 3.12,
`resolve`/`fusion`/`bmd` globals present, full media pool API available,
temp files writable.

See SPEC.md for the full specification of the shared rules.
"""

import os
import re
import statistics
import struct
import sys
import zlib
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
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

# EXR sequences are not decompressed during the integrity check (too slow
# for large deliveries); instead, each file's size must stay within this
# many percent of the sequence's median file size. Measured legitimate
# spread on real deliveries is <= 6.1%, so 25% keeps a wide safety margin.
EXR_SIZE_DEVIATION_LIMIT_PERCENT = 25.0

# How many bytes of an EXR file are scanned while walking the header
# attribute list, and the upper bound for that walk.
EXR_HEADER_SCAN_CHUNK_BYTES = 65536
EXR_HEADER_MAX_SCAN_BYTES = 8 * 1024 * 1024

# TIFF compression codes that mean "deflate, stored as zlib or raw-deflate
# streams" and are therefore decompressed and verified with zlib's Adler-32.
# Uncompressed, LZW, and unknown codecs get structural checks only.
TIFF_DEFLATE_COMPRESSION_VALUES = (8, 32946)

# TIFF first-IFD tags for the pixel dimensions.
TIFF_WIDTH_TAG = 256
TIFF_HEIGHT_TAG = 257

# Per-shot result table: header labels, the columns that hold numbers
# (right-aligned), and the gap between columns. Borderless by design.
SHOT_TABLE_HEADERS = (
    "Шот",
    "Кадры",
    "Кадров",
    "Разрешение",
    "Кол-во масок",
)
SHOT_TABLE_RIGHT_ALIGNED_COLUMNS = (1, 2, 3, 4)
SHOT_TABLE_COLUMN_GAP = "  "

# The window remembers the last chosen source folder in a plain text file
# next to the scripts (the services.settings pattern, inlined): the folder
# is validated on load, and a save failure never breaks a running script.
SETTINGS_FILE_NAME = "add_shots_masks_source.conf"
SETTINGS_DIRECTORY = os.path.expanduser(
    "~/Library/Application Support/Blackmagic Design/DaVinci Resolve/"
    "Fusion/Scripts/Utility"
)

# The sibling script this window hands over to: place_shots.py lives
# next to this script in the Utility folder (user instruction of
# 2026-12-13).
PLACE_SHOTS_SCRIPT_NAME = "place_shots.py"

# The 16 named clip colors and their hex values — the same list and
# map place_shots.py uses (user design of 2026-12-13); copied rather
# than imported because menu scripts are standalone.
CLIP_COLORS = [
    "Orange", "Apricot", "Yellow", "Lime",
    "Olive", "Green", "Teal", "Navy",
    "Blue", "Purple", "Violet", "Pink",
    "Tan", "Beige", "Brown", "Chocolate",
]

# Approximate hex values for the preview icons in the marking rows.
COLOR_CLIP = {
    "Orange":    "#EB6E01",
    "Apricot":   "#FFA833",
    "Yellow":    "#D4AD1F",
    "Lime":      "#9FC615",
    "Olive":     "#5F9921",
    "Green":     "#448F65",
    "Teal":      "#019899",
    "Navy":      "#005278",
    "Blue":      "#4376A1",
    "Purple":    "#9972A0",
    "Violet":    "#D0568D",
    "Pink":      "#E98CB5",
    "Tan":       "#B9AF97",
    "Beige":     "#C4A07C",
    "Brown":     "#996601",
    "Chocolate": "#8C5A3F",
}

# Resolve's real flag palette — the API type stubs define FlagColor as
# this literal (same names as MarkerColor). The flag row's combo
# offers these names, not the clip labels (user instruction of
# 2026-12-13).
FLAG_COLORS = [
    "Blue", "Cyan", "Green", "Yellow", "Red", "Pink", "Purple", "Fuchsia",
    "Rose", "Lavender", "Sky", "Mint", "Lemon", "Sand", "Cocoa", "Cream",
]

# Approximate hex values for tinting the flag icon preview; the color
# name is what the flag feature applies (user instruction of
# 2026-12-13).
FLAG_COLOR_HEX = {
    "Blue":     "#3498DB",
    "Cyan":     "#1ABC9C",
    "Green":    "#2ECC71",
    "Yellow":   "#F1C40F",
    "Red":      "#E74C3C",
    "Pink":     "#F48FB1",
    "Purple":   "#9B59B6",
    "Fuchsia":  "#E0218A",
    "Rose":     "#FF6699",
    "Lavender": "#B57EDC",
    "Sky":      "#87CEEB",
    "Mint":     "#98FF98",
    "Lemon":    "#FDE74C",
    "Sand":     "#C2B280",
    "Cocoa":    "#8B5A3C",
    "Cream":    "#FFFDD0",
}

# The cumulative text report lives in the user's Documents/Scripts
# folder (user instruction of 2026-12-13 — the folder is created on
# demand by append_report_entry) and accumulates one entry per
# successful run. Each entry is headed by a rule line, the header
# (bin · project · timestamp), and another rule line; the rules both
# mark the start of an entry and separate consecutive entries in the
# long file.
REPORT_FILE_NAME = "import_reports.txt"
REPORT_DIRECTORY = os.path.expanduser("~/Documents/Scripts")
REPORT_RULE = "=" * 80

# Script version shown in the status bar credit ("by Vladimir Papin ·
# vX.Y.Z", user instruction of 2026-12-13). Bump it on every change that
# should be visible to the users of the window.
SCRIPT_VERSION = "1.6.0"

# Status messages longer than this are truncated with an ellipsis in the
# window and printed in full to the console. The status Label keeps the
# width measured for its text (UIREFERENCE quirk of 2026-12-12), and a
# RecalcLayout propagates that width to the window, so one long message
# — the full folder path after Browse — once widened the window for good
# (user report of 2026-12-13). The budget keeps the longest status plus
# the author credit inside the 455-px window width.
MAX_STATUS_CHARS = 34


# The logo PNG as raw base64. assets/logo.b64 in the project is the
# source of truth; the data is embedded because menu-run scripts have no
# __file__ to locate side-car assets with (verified 2026-12-12: NameError
# in Resolve).
LOGO_B64 = (
    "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"
    "G8y1/8Ivyfv/xXSjW0/Pi33nrNLT+txV7pWJ372f9t8b4Px3Lz/z35+Pty03ueLDd/zpO1vz8pfd6Ttc9+op+98W+l89d/Lr0uN/xfuOf/lo+9"
    "79fWXuX/1/5vufE9m99b/j+5zl8VN/GrooJ/Wt69yu+rn3/Sv334e3Hyx5/vOUd/v+/nD+cUX/7TFu/76bPrCbe/fzh3w/WWP+Pezwvhs7//VP"
    "r7TyGs/X7P/9/73vDh96X+Lq/ln3+6fVbv3r/U999WUO9J+MQgP/y+9rP8/d6/ye+9B/52z+dv9bcNn7/T3+65v9tHannnXpZLdTXLO1e0vPM7"
    "Pf3b7Xs/e892r73S+R9eg37eT6vX5d37f9Jzbl+XpdeP79v4f6XXsPG9pc8t/9+m79vinCf6/bN/97s7NwqLBsQ+UZMMUi7iaC9UmOX0Jz//jx"
    "QeAAAAAilZKo1R+ZOf/wdKDgAAAIGULMMqJ/3qv/43Sg4AAACBlCxfVTnpT/8LAgkAAACBlC47d7HJAG05AAAAAIEECtkjAAAABFLqDCgCAAAA"
    "BBJ8ys5L/zNAGwAAAIEEayx/8UcUAgAAAAIJAAAAAIEEAAAAgEACAAAAQCABAAAAIJCgKXpf/hkKAQAAAIGUNItdT/i1v/QXKTUAAAAEUtLcUA"
    "QAAAAIJKjJF79FBgkAAACBlDY7Z5B6X355ewAAAAACKVV+rHISWSQAAAAEUsrMqpzEQG0AAAAEUsrMq5xEBgkAAMCeLyiCduj1evPlcilT/fd2"
    "Oe/Xf+dvhp/9579//Mvxv8x6FtxXv/8H496v/6wfeuVCXXu9/Xn54f/+9H//j8kf/et/9Pqhz937e39w3vvZl4PPPqv3+eetXn85f3P8f//7v/"
    "hQH1/+1X/24osv//zo9j2bPuf252VY//uv/vh/ThfzFxc51+s/fPr7L/7sb/y5kRTIUot6eXv0Pvws/yy10PQt4Xf//T/ef+hzR3/hbw9+5+u/"
    "dn73mR/P+/ja+/Afq//78Y//383f/bf/9LiJ+7r6W//gKtxvVJsMN+z/m3+138h3//Zfv9rue3ulS+iF33v7h8//0/tfLnK2x9e/9zeuysbSWz"
    "OS3nLt9+L4w//1i8k/+ec/v9fP/J3nvzUoXs6JggAPUAiky2U1TjMvt35b5Va856rC5w7XPuOg4vW945lYXlcpuC0+d1jhY68avK/G76ntMi0Y"
    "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"
)


class ImageHeaderError(Exception):
    """Raised when an image file's header cannot be parsed as expected.

    The message names the offending file and the reason, so the caller can
    turn it into a console error with a clear path.
    """


class ImportRunError(Exception):
    """Raised for any fatal condition that aborts an import run.

    The message is a complete Russian sentence, ready for the console and
    the window status line. Replaces the external script's error_exit:
    inside Resolve's RunLoop a plain sys.exit would kill the whole script.
    """


def settings_path() -> str:
    """Return the full path of the file that stores the last source folder.

    Returns:
        Absolute path of the setting file next to the Resolve scripts.
    """
    return os.path.join(SETTINGS_DIRECTORY, SETTINGS_FILE_NAME)


def load_last_source_folder() -> str:
    """Return the source folder saved by the previous run.

    A missing file, an unreadable file, or a saved path that no longer
    exists all give an empty string, so the caller asks the user again
    instead of failing.

    Returns:
        The saved directory when it still exists, otherwise "".
    """
    try:
        with open(settings_path(), "r", encoding="utf-8") as setting_file:
            directory = setting_file.read().strip()
    except FileNotFoundError:
        return ""
    except OSError as error:
        print(f"Не удалось прочитать сохранённый путь: {error}")
        return ""
    if directory and os.path.isdir(directory):
        return directory
    return ""


def save_last_source_folder(directory: str) -> None:
    """Save the source folder for the next run.

    A failure is reported on the console and never raised: a lost setting
    must not break the script that is already running.

    Args:
        directory: directory to remember.

    Returns:
        None.
    """
    try:
        os.makedirs(SETTINGS_DIRECTORY, exist_ok=True)
        with open(settings_path(), "w", encoding="utf-8") as setting_file:
            setting_file.write(directory)
    except OSError as error:
        print(f"Не удалось сохранить путь: {error}")


def report_file_path() -> str:
    """Return the full path of the cumulative text report file.

    The report lives in the user's Documents/Scripts folder; the folder
    is created on demand by append_report_entry.

    Returns:
        Absolute path of the report file.
    """
    return os.path.join(REPORT_DIRECTORY, REPORT_FILE_NAME)


class OutputTee:
    """Mirror writes to the original stream into an in-memory buffer.

    The run prints its progress and report to the console as usual; the
    tee keeps the same text for the cumulative text report. Attribute
    access falls back to the original stream, so the wrapper stands in
    for it everywhere; the embedded console stream lacks some attributes
    a real terminal has, so nothing about it may be assumed.

    Attributes:
        original_stream: the stream the wrapper replaces during a run.
    """

    def __init__(self, original_stream):
        self.original_stream = original_stream
        self._buffer = []

    def write(self, text):
        """Write to the original stream and keep a copy in the buffer."""
        self.original_stream.write(text)
        self._buffer.append(text)
        return len(text)

    def flush(self):
        """Flush the original stream."""
        self.original_stream.flush()

    def get_text(self) -> str:
        """Return everything captured so far, in order."""
        return "".join(self._buffer)

    def __getattr__(self, name):
        """Delegate unknown attributes to the original stream.

        Guarded against recursion for the wrapper's own slots, which may
        be accessed before __init__ assigns them.
        """
        if name in ("original_stream", "_buffer"):
            raise AttributeError(name)
        return getattr(self.original_stream, name)


def format_report_entry(bin_name: str, project_name: str, console_text: str) -> str:
    """Build one cumulative text report entry for a finished run.

    The entry starts like the HTML report's section header: the bin, the
    project, and the local timestamp on one line, between two rule
    lines. The rule lines both mark the start of an entry and separate
    consecutive entries. The run's captured console output follows.

    Args:
        bin_name: the media pool bin the run imported into.
        project_name: the Resolve project the run imported into.
        console_text: the run's captured console output.

    Returns:
        The full entry text, ending with two blank lines.
    """
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    header_line = (
        f"Бин: '{bin_name}' · Проект: '{project_name}' · {timestamp}"
    )
    return (
        f"{REPORT_RULE}\n{header_line}\n{REPORT_RULE}\n\n"
        f"{console_text.rstrip()}\n\n\n"
    )


def append_report_entry(entry: str) -> None:
    """Append one entry to the cumulative text report file.

    The Documents/Scripts folder and the file are created when missing;
    a failure is reported on the console and never raised — losing the
    report log must not break a run that already finished importing.

    Args:
        entry: the formatted entry text.

    Returns:
        None.
    """
    try:
        os.makedirs(REPORT_DIRECTORY, exist_ok=True)
        with open(report_file_path(), "a", encoding="utf-8") as report_file:
            report_file.write(entry)
    except OSError as error:
        print(f"Не удалось сохранить отчёт: {error}")


class StatusColor(Enum):
    """Named colors for the window status line, matching to_clip_name.py."""

    WARNING = "#F5B027"
    ERROR = "#E74C3C"
    SUCCESS = "#2ECC71"
    INFO = "#3498DB"

    def wrap(self, text: str) -> str:
        """Wrap the text in a font color tag for the window label."""
        return f"<font color='{self.value}'>{text}</font>"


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


def parse_exr_attributes(buffer: bytes, file_path: Path):
    """Walk the OpenEXR attribute list held in an in-memory buffer.

    The list starts after the 4-byte magic number and the version/flags
    word: null-terminated attribute name and type strings with
    little-endian sizes, ending with an empty name.

    Args:
        buffer: file bytes read so far; must contain the magic number.
        file_path: the file being parsed, used for error messages only.

    Returns:
        (attributes, header_end): attributes maps raw attribute-name bytes
        to (type_name, value_bytes); header_end is the offset just after
        the terminating empty name, where the line offset table of a
        scanline image begins. Both are None when the buffer ends in the
        middle of an attribute, so the caller can read more bytes.

    Raises:
        ImageHeaderError: on a bad magic number.
    """
    if len(buffer) < 8:
        return None, None
    if buffer[:4] != b"\x76\x2f\x31\x01":
        raise ImageHeaderError(f"{file_path}: not an EXR file (bad magic)")
    position = 8  # skip the version/flags word
    attributes = {}
    while True:
        name_end = buffer.find(b"\x00", position)
        if name_end == -1:
            return None, None
        attribute_name = buffer[position:name_end]
        if not attribute_name:
            return attributes, name_end + 1  # an empty name ends the header
        type_end = buffer.find(b"\x00", name_end + 1)
        if type_end == -1:
            return None, None
        attribute_type = buffer[name_end + 1:type_end]
        size_start = type_end + 1
        if size_start + 4 > len(buffer):
            return None, None
        attribute_size = int.from_bytes(buffer[size_start:size_start + 4], "little")
        value_start = size_start + 4
        value_end = value_start + attribute_size
        if value_end > len(buffer):
            return None, None
        attributes[attribute_name] = (attribute_type, buffer[value_start:value_end])
        position = value_end


def read_exr_attributes(file_path: Path):
    """Parse the full attribute list of one EXR file's header.

    Reads the file in chunks until the attribute list completes, so no
    pixel data is read for the walk itself.

    Args:
        file_path: path to the EXR file.

    Returns:
        (attributes, header_end), as returned by parse_exr_attributes.

    Raises:
        ImageHeaderError: on a bad magic number, a header truncated inside
            the file, or a header larger than EXR_HEADER_MAX_SCAN_BYTES.
    """
    buffer = b""
    with open(file_path, "rb") as handle:
        while True:
            chunk = handle.read(EXR_HEADER_SCAN_CHUNK_BYTES)
            if not chunk:
                raise ImageHeaderError(f"{file_path}: truncated EXR header")
            buffer += chunk
            attributes, header_end = parse_exr_attributes(buffer, file_path)
            if header_end is not None:
                return attributes, header_end
            if len(buffer) > EXR_HEADER_MAX_SCAN_BYTES:
                raise ImageHeaderError(
                    f"{file_path}: EXR header exceeds {EXR_HEADER_MAX_SCAN_BYTES} bytes"
                )


def read_exr_frame_resolution(file_path: Path) -> tuple:
    """Read pixel width and height from one EXR file's header.

    The resolution is taken from the 'dataWindow' box2i attribute
    (falling back to 'displayWindow'); the box extent gives
    (xMax - xMin + 1, yMax - yMin + 1), which is correct even when the
    window origin is negative.

    Args:
        file_path: path to the EXR file.

    Returns:
        (width, height) in pixels.

    Raises:
        ImageHeaderError: when the magic number, attribute structure, or
            window attribute is missing or malformed.
    """
    attributes, _header_end = read_exr_attributes(file_path)
    for window_name in (b"dataWindow", b"displayWindow"):
        window = attributes.get(window_name)
        if window is not None and window[0] == b"box2i" and len(window[1]) >= 16:
            x_min, y_min, x_max, y_max = struct.unpack("<4i", window[1][:16])
            return (x_max - x_min + 1, y_max - y_min + 1)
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
        if len(header) < 8:
            raise ImageHeaderError(f"{file_path}: truncated IHDR data")
        width = int.from_bytes(header[0:4], "big")
        height = int.from_bytes(header[4:8], "big")
    return width, height


def read_tiff_first_ifd(file_path: Path) -> dict:
    """Parse the first IFD of one TIFF file into a tag-value dictionary.

    Reads single-value SHORT/LONG tags as ints and same-type arrays as
    lists; other field types (e.g. RATIONAL) map to None, meaning "read
    as unsupported". Raises ImageHeaderError when the file is not a
    classic TIFF or an IFD entry is malformed.

    Args:
        file_path: path to the TIFF file.

    Returns:
        A {tag: int | list | None} dictionary of the first IFD.
    """
    with open(file_path, "rb") as handle:
        data = handle.read()
    if len(data) < 8:
        raise ImageHeaderError(f"{file_path}: file too short for a TIFF header")
    if data[:2] == b"II":
        endian = "<"
    elif data[:2] == b"MM":
        endian = ">"
    else:
        raise ImageHeaderError(f"{file_path}: not a TIFF file (bad byte order)")
    if struct.unpack(endian + "H", data[2:4])[0] != 42:
        raise ImageHeaderError(f"{file_path}: not a classic TIFF (magic != 42)")
    ifd_offset = struct.unpack(endian + "I", data[4:8])[0]
    if ifd_offset + 2 > len(data):
        raise ImageHeaderError(f"{file_path}: IFD offset beyond end of file (truncated?)")
    entry_count = struct.unpack(endian + "H", data[ifd_offset:ifd_offset + 2])[0]
    tags = {}
    for index in range(entry_count):
        entry = data[ifd_offset + 2 + index * 12:ifd_offset + 2 + (index + 1) * 12]
        if len(entry) != 12:
            raise ImageHeaderError(f"{file_path}: truncated IFD")
        tag, field_type, value_count = struct.unpack(endian + "HHI", entry[:8])
        if tag in tags:
            continue
        if field_type == 3 and value_count == 1:
            tags[tag] = struct.unpack(endian + "H", entry[8:10])[0]
        elif field_type == 4 and value_count == 1:
            tags[tag] = struct.unpack(endian + "I", entry[8:12])[0]
        elif field_type in (3, 4):
            code = "H" if field_type == 3 else "I"
            element_size = struct.calcsize(code)
            array_offset = struct.unpack(endian + "I", entry[8:12])[0]
            array_end = array_offset + value_count * element_size
            if array_end > len(data):
                raise ImageHeaderError(
                    f"{file_path}: tag {tag} array beyond end of file (truncated?)"
                )
            tags[tag] = list(
                struct.unpack(endian + f"{value_count}{code}", data[array_offset:array_end])
            )
        else:
            tags[tag] = None  # unsupported field type; callers skip verification
    return tags


def read_tiff_frame_resolution(file_path: Path) -> tuple:
    """Read pixel width and height from one TIFF file's first IFD.

    Delegates to read_tiff_first_ifd, which validates the file structure
    and raises ImageHeaderError for malformed files; Big TIFF (64-bit
    offsets) and stripped formats are not supported.

    Args:
        file_path: path to the TIFF file.

    Returns:
        (width, height) in pixels.

    Raises:
        ImageHeaderError: when the file is not a classic TIFF or the
            width/height tags are missing or oddly typed.
    """
    tags = read_tiff_first_ifd(file_path)
    width = tags.get(TIFF_WIDTH_TAG)
    height = tags.get(TIFF_HEIGHT_TAG)
    if not isinstance(width, int) or not isinstance(height, int):
        raise ImageHeaderError(f"{file_path}: missing width/height tag")
    return width, height


def read_first_frame_resolution(sequence_folder) -> tuple:
    """Read the pixel resolution from a sequence folder's first frame.

    Dispatches on the folder's extension: EXR headers for shots, IHDR for
    PNG mattes, first-IFD tags for TIFF mattes. Only the first frame is
    read, by design.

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


def check_exr_file_structure(file_path: Path):
    """Structurally validate one EXR file; return None or a Russian reason.

    Parses the header attribute list and, for scanline images, verifies
    the line offset table: every offset must sit inside the file, and the
    last scanline record (its y/size header plus pixel data) must fit.
    This catches truncation and bogus offset tables without decompressing
    pixel data. Tiled or unknown image layouts get only the header check,
    since there is no standard-library tiled decoder.

    Args:
        file_path: path to the EXR file.

    Returns:
        None when the file passes, otherwise a Russian reason string.
    """
    try:
        attributes, header_end = read_exr_attributes(file_path)
    except ImageHeaderError as error:
        return f"не удалось разобрать заголовок EXR: {error}"
    file_size = file_path.stat().st_size
    image_type = attributes.get(b"type", (b"", b""))[1]
    data_window = attributes.get(b"dataWindow")
    if data_window is None or data_window[0] != b"box2i" or len(data_window[1]) < 16:
        return "в заголовке EXR нет корректного атрибута dataWindow"
    if image_type != b"scanlineimage":
        return None  # tiled or unknown layout: header parsed, nothing more to verify
    _x_min, y_min, _x_max, y_max = struct.unpack("<4i", data_window[1][:16])
    line_count = y_max - y_min + 1
    table_size = line_count * 8
    if header_end + table_size > file_size:
        return "таблица офсетов скан-линий не помещается в файл (файл обрезан?)"
    with open(file_path, "rb") as handle:
        handle.seek(header_end)
        offsets = struct.unpack(f"<{line_count}Q", handle.read(table_size))
        if any(offset >= file_size for offset in offsets):
            return "офсеты скан-линий указывают за пределы файла (файл обрезан?)"
        last_offset = max(offsets)
        handle.seek(last_offset)
        record_header = handle.read(8)
        if len(record_header) < 8:
            return "заголовок последней скан-линии обрезан"
        _line_y, pixel_data_size = struct.unpack("<ii", record_header)
        if last_offset + 8 + pixel_data_size > file_size:
            return "данные последней скан-линии выходят за пределы файла (файл обрезан?)"
    return None


def check_tiff_file_integrity(file_path: Path):
    """Validate one TIFF file; return None or a Russian reason.

    Structural: every strip's offset plus byte count must sit inside the
    file. Data: deflate strips (compression 8 or 32946) must decompress
    as a zlib or raw-deflate stream — zlib verifies each stream's Adler-32
    — and the decompressed total must equal the image's pixel byte count.
    Uncompressed and LZW files get the structural check only, since there
    is no standard-library LZW decoder.

    Args:
        file_path: path to the TIFF file.

    Returns:
        None when the file passes, otherwise a Russian reason string.
    """
    try:
        tags = read_tiff_first_ifd(file_path)
    except ImageHeaderError as error:
        return f"не удалось разобрать IFD TIFF: {error}"
    file_size = file_path.stat().st_size
    width = tags.get(256)
    height = tags.get(257)
    strip_offsets = tags.get(273)
    strip_byte_counts = tags.get(279)
    if not isinstance(width, int) or not isinstance(height, int):
        return "в TIFF нет тегов ширины/высоты"
    if (
        not isinstance(strip_offsets, list)
        or not isinstance(strip_byte_counts, list)
        or len(strip_offsets) != len(strip_byte_counts)
    ):
        return "нечитаемая таблица полос TIFF"
    for strip_index, (offset, count) in enumerate(zip(strip_offsets, strip_byte_counts)):
        if offset + count > file_size:
            return f"полоса {strip_index} TIFF выходит за пределы файла (файл обрезан?)"
    compression = tags.get(259)
    if compression not in TIFF_DEFLATE_COMPRESSION_VALUES:
        return None  # uncompressed, LZW, or unknown codec: structure is all we can verify
    bits_per_sample = tags.get(258)
    if isinstance(bits_per_sample, list):
        bits_per_sample = bits_per_sample[0]
    samples_per_pixel = tags.get(277)
    if not isinstance(bits_per_sample, int) or not isinstance(samples_per_pixel, int):
        return None  # cannot compute the expected volume; skip the data check
    expected_bytes = width * height * samples_per_pixel * bits_per_sample // 8
    with open(file_path, "rb") as handle:
        data = handle.read()
    decompressed_total = 0
    for strip_index, (offset, count) in enumerate(zip(strip_offsets, strip_byte_counts)):
        payload = data[offset:offset + count]
        try:
            decompressed = zlib.decompress(payload)
        except zlib.error:
            try:
                decompressed = zlib.decompress(payload, -15)  # raw deflate variant
            except zlib.error:
                return f"полоса {strip_index} TIFF не распаковывается (данные повреждены?)"
        decompressed_total += len(decompressed)
    if decompressed_total != expected_bytes:
        return (
            f"распакованный объём TIFF {decompressed_total} байт не равен "
            f"ожидаемым {expected_bytes} байт"
        )
    return None


def check_png_file_integrity(file_path: Path):
    """Validate one PNG file by verifying every chunk's CRC-32.

    Walks the chunks from after the signature to IEND and compares each
    stored CRC against zlib.crc32 of the chunk type and data — the
    format's own integrity information.

    Args:
        file_path: path to the PNG file.

    Returns:
        None when the file passes, otherwise a Russian reason string.
    """
    png_signature = b"\x89PNG\r\n\x1a\n"
    with open(file_path, "rb") as handle:
        data = handle.read()
    if not data.startswith(png_signature):
        return "не PNG (нет сигнатуры)"
    position = len(png_signature)
    while position < len(data):
        if position + 8 > len(data):
            return "обрезанная структура PNG"
        chunk_length = int.from_bytes(data[position:position + 4], "big")
        chunk_type = data[position + 4:position + 8]
        payload_end = position + 8 + chunk_length
        if payload_end + 4 > len(data):
            chunk_label = chunk_type.decode(errors="replace")
            return f"чанк PNG {chunk_label} не помещается в файл (файл обрезан?)"
        stored_crc = int.from_bytes(data[payload_end:payload_end + 4], "big")
        computed_crc = zlib.crc32(chunk_type + data[position + 8:payload_end]) & 0xFFFFFFFF
        if computed_crc != stored_crc:
            chunk_label = chunk_type.decode(errors="replace")
            return f"CRC-сумма чанка PNG {chunk_label} не совпадает"
        position = payload_end + 4
        if chunk_type == b"IEND":
            return None
    return "в PNG нет чанка IEND (структура повреждена?)"


def check_exr_size_outliers(sequence_folder):
    """Return a reason when any EXR file size deviates from the sequence median.

    Legitimate frame-to-frame size spread on real deliveries is small
    (measured <= 6.1%), so the configured limit keeps a wide safety margin
    and flags truncations, zero-byte files, and appended garbage.

    Args:
        sequence_folder: a SequenceFolder of EXR files.

    Returns:
        None when every size is within the limit, otherwise a Russian
        reason string naming the offending file.
    """
    sizes = [file_path.stat().st_size for file_path in sequence_folder.frame_files]
    median_size = statistics.median(sizes)
    limit = median_size * EXR_SIZE_DEVIATION_LIMIT_PERCENT / 100.0
    for file_path, size in zip(sequence_folder.frame_files, sizes):
        if abs(size - median_size) > limit:
            return (
                f"размер {size} байт отличается от медианы секвенции "
                f"{int(median_size)} байт более чем на "
                f"{EXR_SIZE_DEVIATION_LIMIT_PERCENT:g}% ({file_path.name})"
            )
    return None


def check_frame_continuity(sequence_folder):
    """Return a reason when a sequence has a gap in its frame numbering.

    The frames of a shot or a matte must run consecutively: every frame
    number between the first and the last must be present. A missing
    frame in the middle means the delivery is incomplete, so the
    sequence fails integrity for any format. Absence at the start or
    the end is not a gap: a legitimately shorter sequence still passes.

    Args:
        sequence_folder: the sequence to check.

    Returns:
        None when the numbering is consecutive, otherwise a Russian
        reason string naming the first missing frame.
    """
    frame_numbers = []
    for file_path in sequence_folder.frame_files:
        _base_name, _dot, frame_text = Path(file_path).stem.rpartition(".")
        frame_numbers.append(int(frame_text))
    frame_numbers.sort()
    for index in range(1, len(frame_numbers)):
        previous_frame = frame_numbers[index - 1]
        current_frame = frame_numbers[index]
        if current_frame != previous_frame + 1:
            return (
                f"разрыв нумерации кадров: отсутствует кадр {previous_frame + 1} "
                f"(между {previous_frame} и {current_frame})"
            )
    return None


def check_sequence_integrity(sequence_folder):
    """Run the integrity checks for one shot or matte sequence.

    The frame numbering must be consecutive: a gap in the middle (a
    missing frame) fails the sequence for any format; the continuity
    check runs first, at the very beginning, before every other check
    (user instruction of 2026-12-08). Per-file checks dispatch on the sequence
    extension: EXR files get a structural check (header plus line offset
    table), TIFF files a structural check plus deflate decompression
    with Adler-32, PNG files a per-chunk CRC walk. EXR sequences
    additionally get the statistical size check — EXR pixel data is not
    decompressed, which would be too slow for large deliveries. A
    zero-byte file fails for any format.

    Args:
        sequence_folder: the sequence to check.

    Returns:
        None when every file passes, otherwise a Russian reason string
        naming the first problem found.
    """
    # Continuity runs first, at the very beginning: a sequence with a
    # gap in the middle is invalid for any format, whatever its files
    # contain (user instruction of 2026-12-08).
    continuity_reason = check_frame_continuity(sequence_folder)
    if continuity_reason is not None:
        return continuity_reason
    files = sequence_folder.frame_files
    if not files:
        return None  # name-only folders are handled by the frame-count rule
    for file_path in files:
        if file_path.stat().st_size == 0:
            return f"пустой файл (0 байт): {file_path.name}"
    extension = sequence_folder.extension.lower()
    checker = {
        ".exr": check_exr_file_structure,
        ".tiff": check_tiff_file_integrity,
        ".tif": check_tiff_file_integrity,
        ".png": check_png_file_integrity,
    }.get(extension)
    if checker is None:
        return None  # unknown extension: nothing the standard library can verify
    for file_path in files:
        reason = checker(file_path)
        if reason is not None:
            return reason
    if extension == ".exr":
        return check_exr_size_outliers(sequence_folder)
    return None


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
    Project and Clip properties".

    Args:
        project: the current Resolve project object.

    Returns:
        ReferenceVideoSettings with integer width and height and a float
        frame rate.

    Raises:
        ImportRunError: when no usable reference can be read.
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
    raise ImportRunError(
        "Не удалось прочитать эталонные разрешение и частоту кадров из "
        "настроек проекта или таймлайна (ключи timelineResolutionWidth, "
        "timelineResolutionHeight, timelineFrameRate)."
    )


def warn_on_frame_rate_mismatch(project) -> None:
    """Warn when the open timeline's frame rate differs from the project's.

    Image sequences carry no frame rate of their own: Resolve imports them
    at the project/timeline frame rate. A timeline frame rate that differs
    from the project's is a warning only — the run continues.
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
            f"ПРЕДУПРЕЖДЕНИЕ: частота кадров таймлайна "
            f"'{timeline.GetName()}' ({timeline_value:g}) отличается от "
            f"частоты кадров проекта ({project_value:g})."
        )


def compute_shot_table_widths(shots: list) -> list:
    """Compute the per-shot table column widths before the import loop.

    Rows are printed one by one while the run proceeds, so the widths
    must be fixed up front. They cover the header labels, the shot
    folder names, and the frame ranges — all known right after the
    scan. The remaining columns (frame count, resolution, matte count)
    are always narrower than their own headers, so the header width
    dominates there.

    Args:
        shots: the scanned shot SequenceFolders.

    Returns:
        One width per column, index-aligned with SHOT_TABLE_HEADERS.
    """
    widths = [len(header) for header in SHOT_TABLE_HEADERS]
    for shot in shots:
        widths[0] = max(widths[0], len(shot.path.name))
        widths[1] = max(widths[1], len(f"[{shot.first_frame}-{shot.last_frame}]"))
    return widths


def format_shot_table_header(widths: list) -> str:
    """Format the table header row with pre-computed column widths."""
    return format_shot_table_row(SHOT_TABLE_HEADERS, widths)


def format_shot_table_row(cells, widths: list) -> str:
    """Format one table row so it aligns with the pre-computed widths.

    The shot-name column is left-aligned, the numeric columns
    right-aligned; columns are separated by SHOT_TABLE_COLUMN_GAP and no
    borders are drawn.

    Args:
        cells: one display string per column, in SHOT_TABLE_HEADERS order.
        widths: column widths from compute_shot_table_widths.

    Returns:
        The formatted row, right-trimmed.
    """
    parts = []
    for column, cell in enumerate(cells):
        if column in SHOT_TABLE_RIGHT_ALIGNED_COLUMNS:
            parts.append(cell.rjust(widths[column]))
        else:
            parts.append(cell.ljust(widths[column]))
    return SHOT_TABLE_COLUMN_GAP.join(parts).rstrip()


def media_pool_bin_is_empty(media_pool, current_bin) -> bool:
    """Return True when the bin holds nothing at all.

    The hard stop counts three kinds of contents (user instruction of
    2026-12-13: the bin must be absolutely empty): clips directly in the
    bin, sub-bins nested inside it, and timeline mattes attached at the
    bin level. A bin holding any of them is not empty. The timeline
    matte lookup is optional: builds without GetTimelineMatteList are
    checked for clips and sub-bins only.

    Args:
        media_pool: the project's media pool object.
        current_bin: the Folder to check.

    Returns:
        True when the bin has no clips, no sub-bins, and no timeline
        mattes (the last check only when the API exists).
    """
    if current_bin.GetClipList():
        return False
    if current_bin.GetSubFolderList():
        return False
    get_timeline_mattes = getattr(media_pool, "GetTimelineMatteList", None)
    if callable(get_timeline_mattes) and get_timeline_mattes(current_bin):
        return False
    return True


def check_target_bin(media_pool, current_bin, source_folder: Path) -> None:
    """Validate the currently selected bin against the spec rules.

    A bin name that differs from the source folder name is a warning only.
    A bin that is not absolutely empty is a hard stop: nothing is
    imported.

    Raises:
        ImportRunError: when the bin is missing or not absolutely empty.
    """
    if current_bin is None:
        raise ImportRunError("В media pool не выбран бин; выберите целевой бин.")
    bin_name = current_bin.GetName()
    if bin_name != source_folder.name:
        print(
            f"ПРЕДУПРЕЖДЕНИЕ: имя бина '{bin_name}' не совпадает с именем "
            f"папки-источника '{source_folder.name}'."
        )
    if not media_pool_bin_is_empty(media_pool, current_bin):
        raise ImportRunError(
            f"Бин '{bin_name}' не абсолютно пуст: в нём есть клипы, вложенные "
            "бины или таймлайн-маски; скрипт прерывается до импорта."
        )


def ensure_matte_api_available(media_storage) -> None:
    """Raise early when the running build cannot attach mattes.

    The matte Add methods live on the MediaStorage object
    (resolve.GetMediaStorage()), not on MediaPool — the scripting README
    lists them under the MediaStorage section. Checking up front keeps the
    bin empty on failure instead of leaving a partially filled bin behind.

    Raises:
        ImportRunError: when the matte API is missing.
    """
    if not callable(getattr(media_storage, "AddClipMattesToMediaPool", None)):
        raise ImportRunError(
            "В текущей сборке DaVinci Resolve нет MediaStorage."
            "AddClipMattesToMediaPool; маски не могут быть подцеплены. "
            "Обновите DaVinci Resolve до сборки со скриптовым API, "
            "содержащим matte-методы."
        )


def import_shot_clip(media_pool, shot: SequenceFolder):
    """Import one shot sequence as a single clip; return its MediaPoolItem.

    Uses the clipInfo form of ImportMedia so the sequence arrives as one
    clip labelled like "name.[first-last].ext".

    Raises:
        ImportRunError: when ImportMedia returns no clip.
    """
    clip_info = {
        "FilePath": str(shot.template_path),
        "StartIndex": shot.first_frame,
        "EndIndex": shot.last_frame,
    }
    items = media_pool.ImportMedia([clip_info])
    if not items:
        raise ImportRunError(f"ImportMedia не вернул клип для шота '{shot.path.name}'.")
    return items[0]


def attach_matte(media_storage, shot_item, matte: SequenceFolder) -> None:
    """Attach one matte sequence to a shot clip as a matte.

    Uses MediaStorage.AddClipMattesToMediaPool (the API equivalent of the
    Finder context menu "Add to Media Pool as a Matte"). Passes every
    frame of the matte sequence so the matte arrives as a full sequence:
    verified live on 2026-12-09 that passing all frame paths makes Resolve
    store the matte as the range template "name.[first-last].ext", while
    passing only the first frame stored a single-frame matte.

    Raises:
        ImportRunError: when the API refuses.
    """
    matte_frame_paths = [str(frame_path) for frame_path in matte.frame_files]
    if not media_storage.AddClipMattesToMediaPool(shot_item, matte_frame_paths):
        raise ImportRunError(
            f"AddClipMattesToMediaPool не сработал для маски "
            f"'{matte.path.name}' на шоте '{shot_item.GetName()}'."
        )


def run_import(
    resolve, source_folder: Path, check_integrity: bool = True,
    clip_color: str | None = None, flag_color: str | None = None,
) -> str:
    """Run the full shot and matte import; return a status summary string.

    Ports the external script's main flow: bin checks, reference settings,
    scan, per-shot resolution and integrity gates, import, matte attach,
    streamed results, and the final report. Skipped shots and mattes are
    reported but do not abort the run; fatal conditions raise. After a
    successful run, the run's captured console output is appended to the
    cumulative text report in ~/Documents/Scripts (import_reports.txt);
    a fatal run appends nothing.

    Args:
        resolve: the Resolve application object (the injected global).
        source_folder: the source folder to import from.
        check_integrity: False skips the per-file integrity checks
        clip_color: clip-color name applied to every imported shot
            (None skips the coloring); flag_color: flag-color name
            applied to every imported shot that has a matte (None
            skips the flagging) — the window's marking rows (user
            instruction of 2026-12-14).
            (EXR structure, TIFF decompression, PNG CRC, EXR size
            outliers, frame continuity) for shots and mattes alike —
            the window's "Проверка целостности файлов" checkbox, off
            means a plain import (user instruction of 2026-12-13). The
            resolution gates and the matte matching stay on either way.

    Returns:
        A short Russian summary for the window status line.

    Raises:
        ImportRunError: on any fatal condition (no project, no bin,
            non-empty bin, missing matte API, unreadable reference
            settings, failed import or attach).
    """
    if not source_folder.is_dir():
        raise ImportRunError(
            f"'{source_folder}' не существует или не является директорией."
        )
    project = resolve.GetProjectManager().GetCurrentProject()
    if project is None:
        raise ImportRunError("В Resolve не открыт проект.")
    media_pool = project.GetMediaPool()
    if media_pool is None:
        raise ImportRunError("У проекта нет media pool.")
    current_bin = media_pool.GetCurrentFolder()
    check_target_bin(media_pool, current_bin, source_folder)
    media_storage = resolve.GetMediaStorage()
    ensure_matte_api_available(media_storage)

    # Capture the run's console output for the cumulative text report:
    # the tee mirrors every print into a buffer, the finally block
    # restores the stream even when a fatal condition raises, and the
    # entry is appended only after a successful run.
    bin_name = current_bin.GetName()
    project_name = project.GetName()
    collector = OutputTee(sys.stdout)
    sys.stdout = collector
    try:
        summary = _run_import_body(
            project, media_pool, media_storage, source_folder,
            check_integrity, clip_color, flag_color,
        )
    finally:
        sys.stdout = collector.original_stream
    append_report_entry(
        format_report_entry(bin_name, project_name, collector.get_text())
    )
    return summary


def _run_import_body(
    project, media_pool, media_storage, source_folder: Path,
    check_integrity: bool = True,
    clip_color: str | None = None, flag_color: str | None = None,
) -> str:
    """Run the scan, gates, import, and report of one import.

    The console-facing part of run_import, separated so the caller can
    wrap it in the output tee. Prints the reference settings line, the
    streamed per-shot results, and the final report; returns the summary
    string. Fatal conditions raise ImportRunError. With check_integrity
    off, the per-file integrity checks are skipped for shots and mattes
    (a warning line records it for the report); the resolution gates and
    the matte matching stay on.

    Args:
        project: the current Resolve project object.
        media_pool: the project's media pool.
        media_storage: the application's media storage (matte API).
        source_folder: the source folder to import from.
        check_integrity: False skips check_sequence_integrity for every
            shot and matte.

    Returns:
        The short Russian summary string for the status line.

    Raises:
        ImportRunError: on a failed import or matte attach.
    """
    reference = get_reference_video_settings(project)
    print(
        f"Эталон: {reference.width}x{reference.height} @ "
        f"{reference.frame_rate:g} fps ({reference.source_description})."
    )
    warn_on_frame_rate_mismatch(project)
    if not check_integrity:
        # The note stands out in the cumulative report the way the entry
        # header does: delimited by the same rule lines, right after the
        # setup block (entry header + Эталон line). User instruction of
        # 2026-12-13.
        print(REPORT_RULE)
        print(
            "ПРЕДУПРЕЖДЕНИЕ: проверка целостности файлов отключена — "
            "импорт без проверок EXR/TIFF/PNG."
        )
        print(REPORT_RULE)

    shots, mattes, unexpected_media = scan_source_tree(source_folder)
    skipped_mattes = []
    unmatched_mattes = [
        matte for matte in mattes if match_matte_to_shot(matte, shots) is None
    ]

    imported_shots = 0
    skipped_shots = []
    matte_count_mismatches = []
    # Marking counters (user instruction of 2026-12-14): how many
    # shots got the clip color and how many masked shots got the flag.
    colored_count = 0
    flagged_count = 0
    shot_table_widths = compute_shot_table_widths(shots)
    table_header_printed = False
    for shot in shots:
        shot_mattes = [
            matte for matte in mattes if match_matte_to_shot(matte, shots) is shot
        ]
        try:
            shot_resolution = read_first_frame_resolution(shot)
        except ImageHeaderError as error:
            reason = f"не удалось прочитать заголовок: {error}"
            print(f"  {shot.path.name}: {reason}")
            skipped_shots.append((shot, reason, shot_mattes))
            continue
        if (
            shot_resolution[0] < reference.width
            or shot_resolution[1] < reference.height
        ):
            reason = (
                f"разрешение {shot_resolution[0]}x{shot_resolution[1]} меньше "
                f"эталонного {reference.width}x{reference.height}"
            )
            print(f"  {shot.path.name}: {reason}")
            skipped_shots.append((shot, reason, shot_mattes))
            continue
        corruption_reason = (
            check_sequence_integrity(shot) if check_integrity else None
        )
        if corruption_reason is not None:
            reason = f"повреждение файла: {corruption_reason}"
            print(f"  {shot.path.name}: {reason}")
            skipped_shots.append((shot, reason, shot_mattes))
            continue
        shot_item = import_shot_clip(media_pool, shot)
        imported_shots += 1
        attached_count = 0
        for matte in shot_mattes:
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
            corruption_reason = (
                check_sequence_integrity(matte) if check_integrity else None
            )
            if corruption_reason is not None:
                skipped_mattes.append(
                    (shot, matte, f"повреждение файла: {corruption_reason}")
                )
                continue
            try:
                matte_resolution = read_first_frame_resolution(matte)
            except ImageHeaderError as error:
                skipped_mattes.append(
                    (shot, matte, f"не удалось прочитать заголовок: {error}")
                )
                continue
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
        # The marking rows applied per shot (user instruction of
        # 2026-12-14): the color on every imported shot, the flag on
        # every shot whose matte list is non-empty — the same list the
        # mismatch check above uses.
        if clip_color:
            if shot_item.SetClipColor(clip_color):
                colored_count += 1
            else:
                print(f"  {shot.path.name}: SetClipColor не сработал.")
        if flag_color and attached_mattes:
            if shot_item.AddFlag(flag_color):
                flagged_count += 1
            else:
                print(f"  {shot.path.name}: AddFlag не сработал.")
        if not table_header_printed:
            print(format_shot_table_header(shot_table_widths))
            table_header_printed = True
        print(
            format_shot_table_row(
                (
                    shot.path.name,
                    f"[{shot.first_frame}-{shot.last_frame}]",
                    str(shot.frame_count),
                    f"{shot_resolution[0]}x{shot_resolution[1]}",
                    str(attached_count),
                ),
                shot_table_widths,
            )
        )

    summary_parts = [f"импортировано шотов: {imported_shots}"]
    if skipped_shots:
        summary_parts.append(f"пропущено шотов: {len(skipped_shots)}")
    summary_parts.append(f"найдено папок масок: {len(mattes)}")
    if not check_integrity:
        # The report must record that the integrity checks were off
        # (user instruction of 2026-12-13); the warning near the top of
        # the run output says it too, this line makes it unmissable.
        summary_parts.append("проверка целостности: отключена")
    if clip_color:
        summary_parts.append(f"окрашено шотов: {colored_count}")
    if flag_color:
        summary_parts.append(f"под флагов: {flagged_count}")
    print("\nОтчёт: " + ", ".join(summary_parts) + ".")
    if skipped_shots:
        print("Пропущенные шоты:")
        for shot, reason, shot_mattes in skipped_shots:
            print(f"  {shot.path.name}: {reason}")
            for matte in shot_mattes:
                print(f"    не импортирована маска: {matte.path.name}")
    if skipped_mattes:
        print("Пропущенные маски (кадры, разрешение или повреждение):")
        for shot, matte, reason in skipped_mattes:
            print(f"  {matte.path.name}: {reason}")
    if unmatched_mattes:
        print("Несопоставленные маски (нет шота с нужным префиксом имени):")
        for matte in unmatched_mattes:
            print(f"  {matte.path.name}")
    if unexpected_media:
        print("Неожиданные медиафайлы (не импортированы):")
        for path in unexpected_media:
            print(f"  {path}")
    if matte_count_mismatches:
        print(
            "Несовпадение числа масок (сколько подцепил скрипт / "
            "сколько сообщает Resolve):"
        )
        for shot_name, attached_count, reported_count in matte_count_mismatches:
            print(
                f"  {shot_name}: подцеплено {attached_count}, "
                f"в бине {reported_count}"
            )

    summary = (
        f"Импортировано шотов: {imported_shots}, "
        f"пропущено: {len(skipped_shots)}"
    )
    if clip_color:
        summary += f", окрашено: {colored_count}"
    if flag_color:
        summary += f", флагов: {flagged_count}"
    return summary


def short_path_display(full_path: str) -> str:
    """Return the folder-field display form of a path.

    Long paths show as an ellipsis, a slash, and the last three folders
    (for example ".../che3/20261203/20261203_1"); paths that are already
    three folders or shorter are shown unchanged. The full path stays
    available for the import itself and the status line.

    Args:
        full_path: the absolute path to shorten for display.

    Returns:
        The display string for the folder LineEdit.
    """
    components = [part for part in full_path.replace("\\", "/").split("/") if part]
    if len(components) > 3:
        return ".../" + "/".join(components[-3:])
    return full_path





def read_target_bin_state(resolve):
    """Return the name and emptiness of the bin currently selected in Resolve.

    Reads the live selection through the media pool, so the window shows
    where graphics would be imported and can gate the Run button. The
    name is "" when no project, media pool, or bin is available; emptiness
    is True only when the bin exists and is absolutely empty — no clips,
    no sub-bins, no timeline mattes (media_pool_bin_is_empty).

    Args:
        resolve: the Resolve application object.

    Returns:
        (bin_name, bin_is_empty) tuple.
    """
    project = resolve.GetProjectManager().GetCurrentProject()
    if project is None:
        return "", True
    media_pool = project.GetMediaPool()
    if media_pool is None:
        return "", True
    current_bin = media_pool.GetCurrentFolder()
    if current_bin is None:
        return "", True
    return current_bin.GetName(), media_pool_bin_is_empty(media_pool, current_bin)


def create_target_bin(media_pool, parent_bin, bin_name: str):
    """Create a bin named bin_name inside parent_bin and select it.

    The action behind the window's "Добавить <имя папки>" button: the
    import spec works on the bin currently selected in Resolve, so
    creating the target bin and selecting it in one step saves the
    manual round trip. Checks the build's API surface first
    (AddSubFolder, SetCurrentFolder), refuses a duplicate name inside
    the same parent, then creates the subfolder and makes it the media
    pool's current folder.

    Args:
        media_pool: the project's media pool object.
        parent_bin: the Folder the new bin is created inside.
        bin_name: name for the new bin.

    Returns:
        (new_bin, auto_selected): the created Folder, and whether it
        became the current folder (False only when SetCurrentFolder
        reports failure — the bin exists either way).

    Raises:
        ImportRunError: when the API is missing, the parent already
            holds a bin with this name, or AddSubFolder refuses.
    """
    for method_name in ("AddSubFolder", "SetCurrentFolder"):
        if not callable(getattr(media_pool, method_name, None)):
            raise ImportRunError(
                f"В текущей сборке DaVinci Resolve нет MediaPool.{method_name}; "
                "бин не может быть создан автоматически."
            )
    parent_name = parent_bin.GetName()
    for subfolder in parent_bin.GetSubFolderList():
        if subfolder.GetName() == bin_name:
            raise ImportRunError(
                f"Бин '{bin_name}' уже существует внутри бина '{parent_name}'."
            )
    new_bin = media_pool.AddSubFolder(parent_bin, bin_name)
    if new_bin is None:
        raise ImportRunError(
            f"AddSubFolder не вернул бин '{bin_name}' внутри бина '{parent_name}'."
        )
    auto_selected = bool(media_pool.SetCurrentFolder(new_bin))
    return new_bin, auto_selected


def logo_data_uri() -> str:
    """Return the project logo as a PNG data URI for Fusion HTML widgets.

    The logo is shown through a read-only TextEdit's HTML <img> tag — the
    pattern of edl_to_clip_name.py and fusion_ui_native_demo.py — because
    the Icon element needs a file path and menu-run scripts have no
    __file__ to build one from.

    Returns:
        A "data:image/png;base64,..." string for the HTML image tag.
    """
    return "data:image/png;base64," + LOGO_B64


def launch_place_shots() -> bool:
    """Run place_shots.py in-process after this window's loop ended.

    The handover (user instruction of 2026-12-13): place_shots needs
    the fusion/bmd/resolve objects Resolve injects into menu scripts,
    so its source is executed in an isolated globals dict carrying
    them — a subprocess would have no injected objects and its own
    guard would refuse. Called only after the caller's RunLoop
    returned, so the two windows never share one loop (the skill's
    nested-loop lesson).

    Returns:
        True when place_shots ran, False when its file is missing.
    """
    script_path = os.path.join(SETTINGS_DIRECTORY, PLACE_SHOTS_SCRIPT_NAME)
    if not os.path.isfile(script_path):
        print(
            f"ОШИБКА: {script_path} не найден — расстановка шотов "
            "не запущена."
        )
        return False
    with open(script_path, encoding="utf-8") as script_file:
        source = script_file.read()
    exec(
        compile(source, script_path, "exec"),
        {
            "fusion": fusion,
            "bmd": bmd,
            "resolve": resolve,
            "__name__": "__main__",
        },
    )
    return True


def build_window() -> None:
    """Build and run the import window; blocks until the window closes.

    Follows the to_clip_name.py pattern: a Browse button opens the native
    folder dialog (fusion.RequestDir when the build provides it), the
    window Close closes the console and the window (the in-window
    "Закрыть" button is parked, user instruction of 2026-12-13), and the
    project logo sits at the top of the window as an embedded base64 PNG.
    The folder
    field starts empty on every launch; the remembered folder only seeds
    the next dialog's starting location. update_window_state is the single
    place that keeps the destination field, the Run button, and the status
    line in sync: the button activates only when the source folder exists
    and the selected bin is empty; the status names the current blocker or
    says the run is ready (green), with a yellow "разные имена" warning
    when the bin name differs from the folder name. The «Подставить
    шоты» button hands the session over to place_shots.py (user
    instruction of 2026-12-13): it stays hidden until an import
    succeeds for the current folder and bin, hides again when either
    changes, and on press closes this window and, after its RunLoop
    ends, runs place_shots in-process. Above the Run button sit two
    clip-marking rows (user design of 2026-12-13): checkbox, preview
    icon, combo and caption — clip color from Resolve's label palette
    (default Green) and flag for clips with a mask from Resolve's flag
    palette (default Fuchsia), the flag's icon a tinted text glyph;
    with a checkbox on, the run colors every imported shot with the
    clip color and flags every shot that has a matte with the flag
    color (user instruction of 2026-12-14). The Refresh button
    re-reads the state because the scripting API has no change events for
    the selection. Next to it, the "Добавить <имя папки>" button creates
    a bin named after the chosen source folder inside the bin currently
    selected in Resolve, after a confirmation window — a pre-created
    hidden window shown on demand, because the blocking AddDialog+Exec
    pattern hung Resolve inside the running loop (user report of
    2026-12-13) — and selects the new bin so the run conditions
    re-evaluate immediately; it activates as soon as a folder is
    chosen. The layout
    follows the skill's resize-tolerant skeleton: Weight 0 on every real
    element and container group, group Spacing for fixed gaps, one
    weighted VGap above the FrameStyle-4 separator and status bar,
    RecalcLayout after Show and after dynamic text changes. A
    FrameStyle-4 divider separates the logo header from the form, and
    the window's MaximumSize pins its width so the add-bin button's
    label growing with the folder name cannot widen the window. The
    status
    bar carries the dynamic message on the left and the author credit
    "by Vladimir Papin" with SCRIPT_VERSION on the right. The import
    runs synchronously inside the Run handler:
    console output streams the progress, the status line shows the final
    summary. The Fusion console is opened at startup and re-checked
    before the import whenever it is closed, so the streamed progress
    is always visible (fusion.ShowConsole / IsConsoleShowing, verified
    present in build 20.3.0.10 by introspection; ShowConsole toggles,
    so it is only called while the console is hidden). While the
    import runs, the action buttons are disabled so queued clicks
    cannot fire after it (no double-run, no mid-run cancel). The
    «Проверка целостности файлов» checkbox (on by default) switches
    the per-file integrity checks off for a plain import; both the
    run output and the cumulative report record when it was off.

    Returns:
        None.
    """
    ui = fusion.UIManager
    disp = bmd.UIDispatcher(ui)

    # Resize-tolerant skeleton from the skill: every real element and
    # container group carries Weight 0, fixed spacing comes from the
    # groups' Spacing, one weighted VGap absorbs extra window height
    # above the status bar, and the status bar ends in a FrameStyle-4
    # separator line. The width is a third narrower than the pre-logo
    # layout (user instruction of 2026-12-13); the height leaves
    # headroom for the logo and the unrendered-rows quirk. MaximumSize
    # pins the width: without it the window re-fits to the layout's
    # width on every RecalcLayout, and the "Добавить <имя папки>"
    # button label growing with the folder name made the window jump
    # wider (observed by the user on 2026-12-13).
    win = disp.AddWindow({
        "ID": "Main_window",
        "WindowTitle": "Добавить шоты и маски",
        "Geometry": [500, 300, 455, 460],
        "MaximumSize": [455, 1000],
    }, [
        ui.VGroup({"Spacing": 12, "Weight": 0}, [
            # Logo: read-only TextEdit with an HTML <img> data URI — the
            # edl_to_clip_name.py / fusion_ui_native_demo.py pattern; the
            # PNG itself is embedded as base64 (LOGO_B64 above).
            ui.TextEdit({
                "ID": "logoImage",
                "HTML": '<p align="right"><img src="%s" width="111" '
                        'height="64"></p>' % logo_data_uri(),
                "ReadOnly": True,
                "FrameStyle": 0,
                "MaximumSize": [1000, 74],
                "MinimumSize": [150, 74],
                "Weight": 0,
            }),
            # Divider between the logo header and the form (the user
            # asked for it after the logo): the same native separator
            # the status bar uses.
            ui.Label({"Weight": 0, "FrameStyle": 4}),
            ui.VGroup({"Spacing": 6, "Weight": 0}, [
                ui.Label({"Text": "Папка с графикой для импорта", "Weight": 0}),
                ui.HGroup({"Spacing": 8, "Weight": 0}, [
                    ui.LineEdit({
                        "ID": "SourceDir",
                        "Text": "",
                        "ReadOnly": True,
                        "Weight": 3,
                        # TextChanged is not enabled by default on elements.
                        "Events": {"TextChanged": True},
                    }),
                    ui.Button({"ID": "BrowseBtn", "Text": "Browse", "Weight": 1}),
                ]),
            ]),
            ui.VGroup({"Spacing": 6, "Weight": 0}, [
                ui.Label({"Text": "Бин для импорта графики", "Weight": 0}),
                ui.HGroup({"Spacing": 8, "Weight": 0}, [
                    ui.LineEdit({
                        "ID": "DestinationBin",
                        "Text": "",
                        "ReadOnly": True,
                        "Weight": 3,
                    }),
                    ui.Button({"ID": "RefreshBtn", "Text": "⟲ Обновить", "Weight": 1}),
                    # The label shows "Добавить <имя папки>" once a folder
                    # is chosen; update_window_state keeps it in sync.
                    ui.Button({
                        "ID": "AddBinBtn",
                        "Text": "Добавить бин",
                        "Enabled": False,
                        "Weight": 1,
                    }),
                ]),
            ]),
            # Extra air above the action row (user instruction of
            # 2026-12-13). Weight 0 keeps the spacer fixed while the
            # weighted VGap below absorbs resizing; the fixed size rides
            # MinimumSize because the skill takes fixed spacing from
            # group Spacing, and a per-child gap is what Spacing cannot
            # express. Verify the gap height on the live build.
            # The two clip-marking rows above the Run button (user
            # design of 2026-12-13): checkbox, preview icon, combo,
            # caption. The color row previews with the solid square
            # tinted to its selection; the flag row uses the 🏴 emoji,
            # which color emoji fonts cannot tint. The combos offer
            # Resolve's real palettes: clip labels for the color, flag
            # colors for the flag. Defaults: Green and Fuchsia (user
            # instruction of 2026-12-13). The application rules for
            # the checkboxes follow in a later change.
            ui.HGroup({"Spacing": 8, "Weight": 0}, [
                ui.CheckBox({"ID": "ClipColorCheck", "Text": "", "Weight": 0}),
                ui.Label({"ID": "ClipColorIcon", "Text": "█", "Weight": 0}),
                ui.ComboBox({"ID": "ClipColorCombo", "Weight": 0}),
                ui.Label({"Text": "Цвет клипа", "Weight": 0}),
            ]),
            ui.HGroup({"Spacing": 8, "Weight": 0}, [
                ui.CheckBox({"ID": "FlagMaskCheck", "Text": "", "Weight": 0}),
                # The flag icon is the text flag glyph ⚑ enlarged
                # through the font-size tag and tinted through the
                # color tag (user instruction of 2026-12-13): the
                # emoji route was rejected, color emoji cannot be
                # tinted, and the TextEdit image route fought the
                # layout twice.
                ui.Label({
                    "ID": "FlagMaskIcon",
                    "Text": (
                        f"<font color='{FLAG_COLOR_HEX['Fuchsia']}' "
                        "size='5'>⚑</font>"
                    ),
                    "Weight": 0,
                }),
                ui.ComboBox({"ID": "FlagMaskCombo", "Weight": 0}),
                ui.Label({"Text": "Флаг для клипа с маской", "Weight": 0}),
            ]),
            # No fixed gap above the action row: the outer Spacing 12
            # is the air the user wants (2026-12-13 — the row must sit
            # close under the marking rows).
            ui.HGroup({"Spacing": 8, "Weight": 0}, [
                # The Run button starts disabled; update_window_state
                # enables it once all run conditions are met.
                ui.Button({
                    "ID": "RunBtn",
                    "Text": "Выполнить импорт",
                    "Enabled": False,
                    "Weight": 0,
                }),
                # Integrity-check switch (user instruction of
                # 2026-12-13): on by default; off means the run imports
                # without the per-file EXR/TIFF/PNG integrity checks.
                ui.CheckBox({
                    "ID": "IntegrityCheck",
                    "Text": "Проверка целостности файлов",
                    "Checked": True,
                    "Weight": 0,
                }),
                # The "Закрыть" button is parked for now (user
                # instruction of 2026-12-13); the window still closes
                # from the title bar.
                # ui.Button({"ID": "CancelBtn", "Text": "Закрыть", "Weight": 0}),
                ui.HGap({"Weight": 1}),
            ]),
            # The handover button on its own row below the action row,
            # pinned to the right edge (user instruction of
            # 2026-12-13): closes this window and runs place_shots.py
            # in-process. Starts hidden; it appears only after a
            # successful import and hides again when the folder or the
            # bin changes.
            ui.HGroup({"Spacing": 8, "Weight": 0}, [
                ui.HGap({"Weight": 1}),
                ui.Button({
                    "ID": "PlaceShotsBtn",
                    "Text": "🔗 ➤ Подставить шоты",
                    "Enabled": False,
                    "Visible": False,
                    "Weight": 0,
                }),
            ]),
            ui.VGap({"Weight": 1}),
            ui.Label({"Weight": 0, "FrameStyle": 4}),
            # Status bar: the dynamic message on the left, the author
            # credit with the script version pinned on the right (user
            # instruction of 2026-12-13); the weighted HGap between them
            # keeps the credit at the far end at any window width.
            ui.HGroup([
                ui.HGap(4),
                ui.Label({
                    "ID": "Status",
                    "Text": StatusColor.WARNING.wrap("Выберите папку"),
                    "Weight": 0,
                }),
                ui.HGap({"Weight": 1}),
                ui.Label({
                    "Text": f"by Vladimir Papin · v{SCRIPT_VERSION}",
                    "Weight": 0,
                }),
                ui.HGap(4),
            ], {"Weight": 0}),
        ]),
    ])

    # The bin-creation confirmation: a real window, created once and
    # left hidden, shown on demand and hidden again. The
    # AddDialog+Exec version of this confirmation blocked inside the
    # running run loop and hung Resolve (user report of 2026-12-13);
    # Show()/Hide() on a pre-created window block nothing, and the main
    # window's buttons freeze while it is up (the stand-in for
    # modality, in set_confirm_window_open).
    confirm_win = disp.AddWindow({
        "ID": "ConfirmBin_window",
        "WindowTitle": "Создание бина",
        "Geometry": [560, 380, 480, 170],
    }, [
        ui.VGroup({"Spacing": 12, "Weight": 0}, [
            # Alignment 4 is Qt::AlignHCenter (UIManager is Qt-based and
            # the manual lists Alignment without values, so the Qt 5 flag
            # value is used): the question reads centered in the window.
            ui.Label({
                "ID": "ConfirmBinText",
                "Text": "",
                "Weight": 0,
                "Alignment": 4,
            }),
            ui.HGroup({"Spacing": 8, "Weight": 0}, [
                ui.HGap({"Weight": 1}),
                ui.Button({
                    "ID": "ConfirmYesBtn",
                    "Text": "Создать бин",
                    "Weight": 0,
                }),
                ui.Button({
                    "ID": "ConfirmNoBtn",
                    "Text": "Отмена",
                    "Weight": 0,
                }),
                ui.HGap({"Weight": 1}),
            ]),
        ]),
    ])

    items = win.GetItems()
    # Set by the «Подставить шоты» button; the handover to place_shots
    # runs after this window's RunLoop ends (user instruction of
    # 2026-12-13).
    place_shots_handoff = False
    # The handover button's session state: the import flag and the
    # folder/bin configuration it succeeded for; the button is
    # visible only while the configuration still matches (user
    # instruction of 2026-12-13).
    place_shots_import_done = False
    place_shots_configuration = None
    confirm_items = confirm_win.GetItems()
    # The full path chosen in the dialog; the LineEdit shows a shortened
    # form, the import uses this value.
    selected_folder = ""
    # The bin name the confirmation window is waiting on; set when the
    # confirmation opens, read when it is answered.
    pending_bin_name = ""

    def set_status(text: str, color) -> None:
        """Show one message in the bottom status label.

        Text longer than MAX_STATUS_CHARS is truncated with an ellipsis
        and the full text goes to the console: the Label keeps the width
        measured for its text and RecalcLayout propagates that width to
        the window, so a single long message would widen the window for
        good (the bug the truncation exists for).
        """
        if len(text) > MAX_STATUS_CHARS:
            print(text)
            text = text[:MAX_STATUS_CHARS - 1] + "…"
        items["Status"].Text = color.wrap(text)
        win.RecalcLayout()

    def current_source_path() -> str:
        """Return the full source path: the dialog choice, or the typed text.

        Dialog mode keeps the full path in selected_folder while the
        LineEdit shows a shortened display, so the typed text is only the
        source in manual-entry mode (no fusion.RequestDir in the build).
        """
        return selected_folder or items["SourceDir"].Text

    def update_window_state(write_status: bool = True) -> None:
        """Keep the destination field, the Run button, and the status in sync.

        Rules (status text and color, then Run button state):
        - no folder chosen: "Выберите папку" (warning), disabled;
        - folder path is not an existing directory: "Папка не существует"
          (error), disabled;
        - no bin selected in Resolve: "Бин не выбран" (warning), disabled;
        - bin is not absolutely empty (clips, sub-bins, or timeline
          mattes): "Бин не пустой" (error), disabled;
        - bin empty but its name differs from the folder name: "Разные
          имена — готов к запуску" (warning), enabled;
        - bin empty and names match: "Готов к запуску" (success), enabled.

        The «Подставить шоты» button is visible only after a successful
        import whose folder and bin configuration still matches; any
        change hides it (user instruction of 2026-12-13).

        The "Добавить бин" button is synced here too: it activates as
        soon as a folder is chosen (independent of the bin state), and
        its label shows the chosen folder's name so the user sees what
        would be created.

        Called at startup, after Browse, after Refresh, on text changes,
        after every run, and after the bin-creation button. write_status
        =False refreshes the fields and the buttons without touching the
        status, so a run's final summary stays on screen.

        Args:
            write_status: whether the status line may be rewritten.

        Returns:
            None.
        """
        bin_name, bin_is_empty = read_target_bin_state(resolve)
        items["DestinationBin"].Text = bin_name if bin_name else "бин не выбран"
        source_path = current_source_path()
        # The handover button is visible only after a successful
        # import in this session and only while the import folder and
        # the bin still match the configuration the import succeeded
        # for (user instruction of 2026-12-13): any change — folder,
        # bin, or a newly created bin — hides it again.
        handover_available = (
            place_shots_import_done
            and place_shots_configuration == (source_path, bin_name)
        )
        items["PlaceShotsBtn"].Visible = handover_available
        items["PlaceShotsBtn"].Enabled = handover_available
        # The add-bin button depends only on the folder choice: label it
        # with the folder name and activate it. A Label/Button keeps the
        # width of its previous text, so recalc after the label change.
        add_bin_button = items["AddBinBtn"]
        if source_path:
            add_bin_button.Text = f"Добавить {Path(source_path).name}"
            add_bin_button.Enabled = True
        else:
            add_bin_button.Text = "Добавить бин"
            add_bin_button.Enabled = False
        win.RecalcLayout()
        if not source_path:
            if write_status:
                set_status("Выберите папку", StatusColor.WARNING)
            items["RunBtn"].Enabled = False
            return
        if not os.path.isdir(source_path):
            if write_status:
                set_status("Папка не существует", StatusColor.ERROR)
            items["RunBtn"].Enabled = False
            return
        if not bin_name:
            if write_status:
                set_status("Бин не выбран", StatusColor.WARNING)
            items["RunBtn"].Enabled = False
            return
        if not bin_is_empty:
            if write_status:
                set_status("Бин не пустой", StatusColor.ERROR)
            items["RunBtn"].Enabled = False
            return
        if bin_name != Path(source_path).name:
            if write_status:
                set_status("Разные имена — готов к запуску", StatusColor.WARNING)
            items["RunBtn"].Enabled = True
            return
        if write_status:
            set_status("Готов к запуску", StatusColor.SUCCESS)
        items["RunBtn"].Enabled = True

    def repaint_element(element) -> None:
        """Force an element's visual update while the event loop is blocked.

        The import runs inside the Run handler, so queued repaints do not
        happen until it returns; Repaint forces an immediate one. Not
        every build's elements expose it, and a failure here must never
        break the run, so any error is ignored: the element still redraws
        when the loop resumes.

        Args:
            element: the window element to repaint.

        Returns:
            None.
        """
        try:
            element.Repaint()
        except Exception:
            pass

    def set_buttons_during_run(running: bool) -> None:
        """Disable the action buttons and the checkbox while the import runs.

        Clicks made during the blocked import would be queued until it
        finishes; disabled buttons drop those queued clicks, which
        prevents a double-run. RunBtn is disabled at the start and left
        to update_window_state when the run finishes, so it returns to
        the state the conditions require. The parked "Закрыть" button
        (user instruction of 2026-12-13) is not among the ids: it no
        longer exists in the window.

        Args:
            running: True while the import runs, False when it is over.

        Returns:
            None.
        """
        for button_id in (
            "BrowseBtn", "RefreshBtn", "AddBinBtn", "IntegrityCheck",
        ):
            items[button_id].Enabled = not running
            repaint_element(items[button_id])
        if running:
            items["RunBtn"].Enabled = False
            repaint_element(items["RunBtn"])

    def set_confirm_window_open(confirm_open: bool) -> None:
        """Freeze the main window while the confirmation window is up.

        The confirmation window cannot be truly modal without blocking
        the run loop, so the main window's action buttons are disabled
        while it shows — the stand-in for modality. Closing it re-syncs
        the add-bin and Run buttons through update_window_state.

        Args:
            confirm_open: True while the confirmation window is visible.

        Returns:
            None.
        """
        items["BrowseBtn"].Enabled = not confirm_open
        items["RefreshBtn"].Enabled = not confirm_open
        if confirm_open:
            items["AddBinBtn"].Enabled = False
            items["RunBtn"].Enabled = False
        else:
            update_window_state(write_status=False)

    def open_bin_confirmation(folder_name: str, parent_bin_name: str) -> None:
        """Show the confirmation window for creating one bin.

        Nothing blocks: the window was created hidden before the run
        loop and is only shown now, so the dispatcher keeps dispatching
        its buttons. The AddDialog+Exec version of this confirmation
        blocked inside the running loop and hung Resolve (user report
        of 2026-12-13).

        Args:
            folder_name: the bin name the confirmation proposes.
            parent_bin_name: the bin it would be created inside.

        Returns:
            None.
        """
        nonlocal pending_bin_name
        pending_bin_name = folder_name
        confirm_items["ConfirmBinText"].Text = (
            f"Создать бин '{folder_name}' внутри бина '{parent_bin_name}'?"
        )
        # The label keeps the width of its previous text; recalc so the
        # question is not clipped at the old measurement.
        confirm_win.RecalcLayout()
        set_confirm_window_open(True)
        confirm_win.Show()

    def create_pending_bin() -> None:
        """Run the bin creation the confirmation window approved.

        Re-reads the project, media pool, and current bin at confirm
        time: the confirmation window is not app-modal, so the selection
        in Resolve may have changed while it was up.

        Returns:
            None.
        """
        folder_name = pending_bin_name
        project = resolve.GetProjectManager().GetCurrentProject()
        if project is None:
            set_status("Ошибка. В Resolve не открыт проект.", StatusColor.ERROR)
            return
        media_pool = project.GetMediaPool()
        if media_pool is None:
            set_status("Ошибка. У проекта нет media pool.", StatusColor.ERROR)
            return
        current_bin = media_pool.GetCurrentFolder()
        if current_bin is None:
            set_status(
                "Выберите целевой бин в media pool", StatusColor.WARNING
            )
            return
        try:
            _new_bin, auto_selected = create_target_bin(
                media_pool, current_bin, folder_name
            )
        except ImportRunError as error:
            set_status(f"Ошибка. {error}", StatusColor.ERROR)
            print(f"ОШИБКА: {error}")
            return
        if auto_selected:
            set_status(
                f"Бин '{folder_name}' создан и выбран", StatusColor.SUCCESS
            )
        else:
            set_status(
                f"Бин '{folder_name}' создан, но не выбрался автоматически — "
                "выберите его в media pool",
                StatusColor.WARNING,
            )
        # Refresh the destination field and the Run button against the
        # new bin without overwriting the status just written.
        update_window_state(write_status=False)

    def on_confirm_yes(ev) -> None:
        """Create the pending bin, then hide the confirmation window."""
        confirm_win.Hide()
        set_confirm_window_open(False)
        create_pending_bin()

    def on_confirm_cancel(ev) -> None:
        """Hide the confirmation window without creating anything."""
        confirm_win.Hide()
        set_confirm_window_open(False)
        set_status("Создание бина отменено", StatusColor.WARNING)

    def on_close(ev) -> None:
        """Close the console (when open) and leave the run loop.

        Bound to the title-bar Close (the in-window "Закрыть" button is
        parked, user instruction of 2026-12-13): the script opened the
        console, so closing the window closes it too. ShowConsole
        toggles the console, so it is called only while the console is
        visible (guarded by IsConsoleShowing). The confirmation window
        is a separate window; hide it so it cannot outlive the script.
        """
        confirm_win.Hide()
        if fusion.IsConsoleShowing():
            fusion.ShowConsole()
        disp.ExitLoop()

    def on_place_shots_clicked(ev) -> None:
        """Close this window and hand the session over to place_shots.

        The flag is set here and the loop exits through the same close
        path as the title bar; build_window launches place_shots only
        after its RunLoop returned, so the two windows never share a
        loop (user instruction of 2026-12-13).
        """
        nonlocal place_shots_handoff
        place_shots_handoff = True
        on_close(ev)

    def tint_marking_rows() -> None:
        """Tint the clip-color row's preview square to its combo color.

        The flag row's 🏴 is a color emoji: font tags cannot tint it,
        so it stays as drawn (user instruction of 2026-12-13).
        """
        selected_index = items["ClipColorCombo"].CurrentIndex
        if 0 <= selected_index < len(CLIP_COLORS):
            hex_color = COLOR_CLIP[CLIP_COLORS[selected_index]]
            items["ClipColorIcon"].Text = (
                f"<font color='{hex_color}'>█</font>"
            )

    def on_marking_color_changed(ev) -> None:
        """Re-tint the marking rows' icons after a combo change."""
        tint_marking_rows()

    def on_flag_color_changed(ev) -> None:
        """Re-tint the enlarged flag glyph to the combo's selection.

        The icon is the text flag glyph ⚑ in an enlarged font tag;
        both color and size follow the combo (user instruction of
        2026-12-13).
        """
        selected_index = items["FlagMaskCombo"].CurrentIndex
        if 0 <= selected_index < len(FLAG_COLORS):
            hex_color = FLAG_COLOR_HEX[FLAG_COLORS[selected_index]]
            items["FlagMaskIcon"].Text = (
                f"<font color='{hex_color}' size='5'>⚑</font>"
            )

    def on_refresh_clicked(ev) -> None:
        """Re-read the window state; the bin may have changed in Resolve."""
        update_window_state()

    def on_add_bin_clicked(ev) -> None:
        """Validate the inputs and open the bin-creation confirmation.

        The bin itself is created only after the confirmation window
        says yes (user instruction of 2026-12-13); this handler checks
        the prerequisites and shows the confirmation, nothing blocks.
        """
        source_path = current_source_path()
        if not source_path:
            set_status("Сначала выберите папку", StatusColor.WARNING)
            return
        folder_name = Path(source_path).name
        project = resolve.GetProjectManager().GetCurrentProject()
        if project is None:
            set_status("Ошибка. В Resolve не открыт проект.", StatusColor.ERROR)
            return
        media_pool = project.GetMediaPool()
        if media_pool is None:
            set_status("Ошибка. У проекта нет media pool.", StatusColor.ERROR)
            return
        current_bin = media_pool.GetCurrentFolder()
        if current_bin is None:
            set_status(
                "Выберите целевой бин в media pool",
                StatusColor.WARNING,
            )
            return
        open_bin_confirmation(folder_name, current_bin.GetName())

    def on_source_dir_changed(ev) -> None:
        """Re-evaluate the window state after the path field changes."""
        update_window_state()

    def on_browse_clicked(ev) -> None:
        """Ask the user for the source folder and remember it."""
        nonlocal selected_folder
        if not hasattr(fusion, "RequestDir"):
            set_status(
                "fusion.RequestDir недоступен — введите путь к папке вручную",
                StatusColor.WARNING,
            )
            return
        start_directory = load_last_source_folder()
        folder = fusion.RequestDir(
            start_directory, "", {"FReqS_Title": "Выберите папку поставки"}
        )
        if folder:
            selected_folder = folder
            items["SourceDir"].Text = short_path_display(folder)
            # Remember the folder so the next dialog opens there.
            save_last_source_folder(folder)
            # Short status: the full path would widen the status Label
            # (and the window) for good; the console gets the full line.
            set_status("Папка выбрана", StatusColor.INFO)
            print(f"Выбрана папка: {folder}")
            update_window_state()
        else:
            set_status("Выбор папки отменён", StatusColor.WARNING)
            print("Выбор папки отменён")

    def selected_clip_color():
        """Return the clip-color combo selection when the checkbox is on."""
        if not items["ClipColorCheck"].Checked:
            return None
        selected_index = items["ClipColorCombo"].CurrentIndex
        if 0 <= selected_index < len(CLIP_COLORS):
            return CLIP_COLORS[selected_index]
        return None

    def selected_flag_color():
        """Return the flag combo selection when the checkbox is on."""
        if not items["FlagMaskCheck"].Checked:
            return None
        selected_index = items["FlagMaskCombo"].CurrentIndex
        if 0 <= selected_index < len(FLAG_COLORS):
            return FLAG_COLORS[selected_index]
        return None

    def on_run_clicked(ev) -> None:
        """Run the import for the chosen folder and report the outcome.

        A successful run also unlocks the handover button for the
        folder/bin configuration it succeeded for (user instruction of
        2026-12-13).
        """
        nonlocal place_shots_import_done, place_shots_configuration
        # Dialog mode keeps the full path in selected_folder while the
        # LineEdit shows the shortened form; manual-entry mode uses the text.
        source_text = selected_folder or items["SourceDir"].Text
        if not source_text:
            set_status("Сначала выберите папку", StatusColor.WARNING)
            return
        source_folder = Path(source_text)
        set_status("Выполняется импорт... (прогресс — в консоли)", StatusColor.INFO)
        repaint_element(items["Status"])
        # Make sure the console with the run progress is visible before
        # the event loop blocks for the synchronous import.
        if not fusion.IsConsoleShowing():
            fusion.ShowConsole()
        # The integrity switch is read once, at the start of the run;
        # toggling it mid-run (the checkbox freezes during the run)
        # cannot affect the run that is already under way.
        check_integrity = bool(items["IntegrityCheck"].Checked)
        set_buttons_during_run(True)
        try:
            summary = run_import(
                resolve, source_folder, check_integrity,
                selected_clip_color(), selected_flag_color(),
            )
            # The handover button appears only after a successful
            # import: remember the configuration it succeeded for.
            place_shots_import_done = True
            place_shots_configuration = (
                current_source_path(),
                read_target_bin_state(resolve)[0],
            )
            set_status(f"Готово. {summary}", StatusColor.SUCCESS)
        except ImportRunError as error:
            set_status(f"Ошибка. {error}", StatusColor.ERROR)
            print(f"ОШИБКА: {error}")
        finally:
            set_buttons_during_run(False)
            # A successful run fills the bin; refresh the Run button and
            # the destination field without overwriting the final summary.
            update_window_state(write_status=False)

    win.On["Main_window"].Close = on_close
    win.On.BrowseBtn.Clicked = on_browse_clicked
    win.On.RunBtn.Clicked = on_run_clicked
    # The "Закрыть" button is parked for now (user instruction of
    # 2026-12-13); the title-bar Close above still closes the window.
    # win.On.CancelBtn.Clicked = on_close
    win.On.RefreshBtn.Clicked = on_refresh_clicked
    win.On.AddBinBtn.Clicked = on_add_bin_clicked
    win.On.PlaceShotsBtn.Clicked = on_place_shots_clicked
    win.On.SourceDir.TextChanged = on_source_dir_changed
    # The confirmation window: its buttons create or cancel the pending
    # bin; its title-bar Close counts as cancel — it must never reach
    # ExitLoop, which would close the whole script with the main window.
    confirm_win.On.ConfirmYesBtn.Clicked = on_confirm_yes
    confirm_win.On.ConfirmNoBtn.Clicked = on_confirm_cancel
    confirm_win.On["ConfirmBin_window"].Close = on_confirm_cancel

    if not hasattr(fusion, "RequestDir"):
        # No native folder dialog in this build: allow typing the path;
        # the status line already guides with "Выберите папку".
        items["SourceDir"].ReadOnly = False

    # The folder field starts empty on every launch; the remembered folder
    # only seeds the next dialog's starting location. The initial state of
    # the destination field, the Run button, and the status is computed in
    # this single place.
    # Fill the two marking combos with Resolve's real palettes and set
    # the defaults: clip color Green, flag Fuchsia (user instruction
    # of 2026-12-13).
    items["ClipColorCombo"].AddItems(CLIP_COLORS)
    items["FlagMaskCombo"].AddItems(FLAG_COLORS)
    items["ClipColorCombo"].CurrentIndex = CLIP_COLORS.index("Green")
    items["FlagMaskCombo"].CurrentIndex = FLAG_COLORS.index("Fuchsia")
    win.On["ClipColorCombo"].CurrentIndexChanged = on_marking_color_changed
    win.On["FlagMaskCombo"].CurrentIndexChanged = on_flag_color_changed
    tint_marking_rows()

    update_window_state()

    win.Show()
    # A window opened at its requested Geometry can leave the last rows
    # of a taller-than-window layout unrendered until a manual resize;
    # forcing a recalculation right after Show mitigates it (the
    # UIREFERENCE quirk of 2026-12-12).
    win.RecalcLayout()
    # Show the console when it is closed: it is where the run progress
    # streams. ShowConsole toggles the console when it is already visible,
    # so it must not be called unconditionally.
    if not fusion.IsConsoleShowing():
        fusion.ShowConsole()
    try:
        disp.RunLoop()
    except KeyError:
        # Teardown quirk: a trailing event can raise KeyError 'who'
        # after the window is gone; treat it as a normal exit.
        pass
    win.Hide()
    print("Окно закрыто; работа скрипта завершена.")
    # The handover to place_shots runs only now, with the caller's
    # RunLoop finished: the two windows never share one loop (the
    # skill's nested-loop lesson, user instruction of 2026-12-13).
    if place_shots_handoff:
        launch_place_shots()


# Resolve injects `fusion`, `bmd`, and `resolve` into menu scripts; the
# window builds only when all three are present, so the module also imports
# cleanly elsewhere for local testing of the logic functions.
if all(name in globals() for name in ("fusion", "bmd", "resolve")):
    build_window()
else:
    print(
        "Этот скрипт запускается из DaVinci Resolve: "
        "Workspace → Scripts → Utility → add_shots_masks."
    )