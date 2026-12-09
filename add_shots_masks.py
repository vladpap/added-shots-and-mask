"""Add rendered shots and their mattes to Resolve from inside Resolve.

Menu-script port of the external add_shots_and_masks.py tool: the same
source folder rules, resolution and integrity checks, and reporting, but
running inside the Resolve process (Workspace > Scripts > Utility).
Differences from the external version: the `resolve` API object is
injected (no connection code), console output is plain text (the Resolve
console does not render ANSI colors), the HTML report is replaced by a
cumulative plain-text report (import_reports.txt, one entry per
successful run, next to the script), and a small window follows the
to_clip_name.py pattern — a native folder picker (fusion.RequestDir) and
a colored status line. The last chosen source folder is remembered in
add_shots_masks_source.conf next to the scripts.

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

# The cumulative text report lives next to the script, in the same folder
# that holds the settings, and accumulates one entry per successful run.
# Each entry is headed by a rule line, the header (bin · project ·
# timestamp), and another rule line; the rules both mark the start of an
# entry and separate consecutive entries in the long file.
REPORT_FILE_NAME = "import_reports.txt"
REPORT_RULE = "=" * 80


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

    The report lives next to the script, in the same folder that holds
    the settings file.

    Returns:
        Absolute path of the report file.
    """
    return os.path.join(SETTINGS_DIRECTORY, REPORT_FILE_NAME)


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

    The file is created when missing; a failure is reported on the
    console and never raised — losing the report log must not break a
    run that already finished importing.

    Args:
        entry: the formatted entry text.

    Returns:
        None.
    """
    try:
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


def check_target_bin(current_bin, source_folder: Path) -> None:
    """Validate the currently selected bin against the spec rules.

    A bin name that differs from the source folder name is a warning only.
    A non-empty bin is a hard stop: nothing is imported.

    Raises:
        ImportRunError: when the bin is missing or non-empty.
    """
    if current_bin is None:
        raise ImportRunError("В media pool не выбран бин; выберите целевой бин.")
    bin_name = current_bin.GetName()
    if bin_name != source_folder.name:
        print(
            f"ПРЕДУПРЕЖДЕНИЕ: имя бина '{bin_name}' не совпадает с именем "
            f"папки-источника '{source_folder.name}'."
        )
    if current_bin.GetClipList():
        raise ImportRunError(
            f"Бин '{bin_name}' не пуст; скрипт требует пустой бин и "
            "прерывается до импорта."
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


def run_import(resolve, source_folder: Path) -> str:
    """Run the full shot and matte import; return a status summary string.

    Ports the external script's main flow: bin checks, reference settings,
    scan, per-shot resolution and integrity gates, import, matte attach,
    streamed results, and the final report. Skipped shots and mattes are
    reported but do not abort the run; fatal conditions raise. After a
    successful run, the run's captured console output is appended to the
    cumulative text report next to the script (import_reports.txt); a
    fatal run appends nothing.

    Args:
        resolve: the Resolve application object (the injected global).
        source_folder: the source folder to import from.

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
    check_target_bin(current_bin, source_folder)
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
            project, media_pool, media_storage, source_folder
        )
    finally:
        sys.stdout = collector.original_stream
    append_report_entry(
        format_report_entry(bin_name, project_name, collector.get_text())
    )
    return summary


def _run_import_body(project, media_pool, media_storage, source_folder: Path) -> str:
    """Run the scan, gates, import, and report of one import.

    The console-facing part of run_import, separated so the caller can
    wrap it in the output tee. Prints the reference settings line, the
    streamed per-shot results, and the final report; returns the summary
    string. Fatal conditions raise ImportRunError.

    Args:
        project: the current Resolve project object.
        media_pool: the project's media pool.
        media_storage: the application's media storage (matte API).
        source_folder: the source folder to import from.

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

    shots, mattes, unexpected_media = scan_source_tree(source_folder)
    skipped_mattes = []
    unmatched_mattes = [
        matte for matte in mattes if match_matte_to_shot(matte, shots) is None
    ]

    imported_shots = 0
    skipped_shots = []
    matte_count_mismatches = []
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
        corruption_reason = check_sequence_integrity(shot)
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
            corruption_reason = check_sequence_integrity(matte)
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

    return f"Импортировано шотов: {imported_shots}, пропущено: {len(skipped_shots)}"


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


def make_label(ui, text: str, color=None, label_id: str = None):
    """Build a window Label, optionally wrapped in a status color.

    Args:
        ui: the fusion.UIManager object.
        text: the label text (HTML when color is given).
        color: a StatusColor member, or None for plain text.
        label_id: element ID to bind events to, or None.

    Returns:
        The constructed Label element.
    """
    label_text = color.wrap(text) if color is not None else text
    properties = {"Text": label_text}
    if label_id is not None:
        properties["ID"] = label_id
    return ui.Label(properties)


def read_target_bin_state(resolve):
    """Return the name and emptiness of the bin currently selected in Resolve.

    Reads the live selection through the media pool, so the window shows
    where graphics would be imported and can gate the Run button. The
    name is "" when no project, media pool, or bin is available; emptiness
    is True only when the bin exists and holds no clips.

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
    return current_bin.GetName(), not current_bin.GetClipList()


def build_window() -> None:
    """Build and run the import window; blocks until the window closes.

    Follows the to_clip_name.py pattern: a Browse button opens the native
    folder dialog (fusion.RequestDir when the build provides it), and the
    "Закрыть" button and the window Close both close the console and the
    window. The folder
    field starts empty on every launch; the remembered folder only seeds
    the next dialog's starting location. update_window_state is the single
    place that keeps the destination field, the Run button, and the status
    line in sync: the button activates only when the source folder exists
    and the selected bin is empty; the status names the current blocker or
    says the run is ready (green), with a yellow "разные имена" warning
    when the bin name differs from the folder name. The Refresh button
    re-reads the state because the scripting API has no change events for
    the selection. The import runs synchronously inside the Run handler:
    console output streams the progress, the status line shows the final
    summary. The Fusion console is opened at startup and re-checked
    before the import whenever it is closed, so the streamed progress
    is always visible (fusion.ShowConsole / IsConsoleShowing, verified
    present in build 20.3.0.10 by introspection; ShowConsole toggles,
    so it is only called while the console is hidden). While the
    import runs, the action buttons are disabled so queued clicks
    cannot fire after it (no double-run, no mid-run cancel).

    Returns:
        None.
    """
    ui = fusion.UIManager
    disp = bmd.UIDispatcher(ui)

    win = disp.AddWindow({
        "ID": "Main_window",
        "WindowTitle": "Добавить шоты и маски",
        "Geometry": [500, 300, 640, 240],
    }, [
        ui.VGroup([
            ui.VGroup({"Spacing": 4}, [
                ui.VGap(6),
                make_label(ui, "Папка с графикой для импорта",),
                ui.HGroup({"MaximumSize": [1020, 24]}, [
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
                ui.VGap(2),
                make_label(ui, "Бин для импорта графики",),
                ui.HGroup({"MaximumSize": [1020, 24]}, [
                    ui.LineEdit({
                        "ID": "DestinationBin",
                        "Text": "",
                        "ReadOnly": True,
                        "Weight": 3,
                        # TextChanged is not enabled by default on elements.
                        "Events": {"TextChanged": True},
                    }),
                    ui.Button({"ID": "RefreshBtn", "Text": "⟲ Обновить", "Weight": 1}),
                ]),
                make_label(ui," ",),
                ui.VGap(4),
                ui.HGroup([

                    # The Run button starts disabled; update_window_state
                    # enables it once all run conditions are met.
                    ui.Button({
                        "ID": "RunBtn",
                        "Text": "Выполнить импорт",
                        "Enabled": False,
                    }),
                    ui.HGap({"Weight": 1}),
                    ui.Button({
                        "ID": "CancelBtn",
                        "Text": "Закрыть",
                        "Enabled": True,
                    }),
                    #ui.HGap({"Weight": 1}),
                ]),
            ]),
            ui.VGap({"Weight": 1}),
            make_label(
                ui,
                "Выберите папку",
                color=StatusColor.WARNING,
                label_id="Status",
            ),
        ]),
    ])

    items = win.GetItems()
    # The full path chosen in the dialog; the LineEdit shows a shortened
    # form, the import uses this value.
    selected_folder = ""

    def set_status(text: str, color) -> None:
        """Show one message in the bottom status label."""
        items["Status"].Text = color.wrap(text)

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
        - bin holds clips: "Бин не пустой" (error), disabled;
        - bin empty but its name differs from the folder name: "Разные
          имена — готов к запуску" (warning), enabled;
        - bin empty and names match: "Готов к запуску" (success), enabled.

        Called at startup, after Browse, after Refresh, on text changes,
        and after every run. write_status=False refreshes the field and
        the button without touching the status, so a run's final summary
        stays on screen.

        Args:
            write_status: whether the status line may be rewritten.

        Returns:
            None.
        """
        bin_name, bin_is_empty = read_target_bin_state(resolve)
        items["DestinationBin"].Text = bin_name if bin_name else "бин не выбран"
        source_path = current_source_path()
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
        """Disable the action buttons while the import runs, restore after.

        Clicks made during the blocked import would be queued until it
        finishes; disabled buttons drop those queued clicks, which
        prevents a double-run and keeps a mid-run Cancel from closing
        the window before its summary is seen. RunBtn is disabled at the
        start and left to update_window_state when the run finishes, so
        it returns to the state the conditions require.

        Args:
            running: True while the import runs, False when it is over.

        Returns:
            None.
        """
        for button_id in ("BrowseBtn", "CancelBtn", "RefreshBtn"):
            items[button_id].Enabled = not running
            repaint_element(items[button_id])
        if running:
            items["RunBtn"].Enabled = False
            repaint_element(items["RunBtn"])

    def on_close(ev) -> None:
        """Close the console (when open) and leave the run loop.

        Bound to both the title-bar Close and the "Закрыть" button: the
        script opened the console, so closing the window closes it too.
        ShowConsole toggles the console, so it is called only while the
        console is visible (guarded by IsConsoleShowing).
        """
        if fusion.IsConsoleShowing():
            fusion.ShowConsole()
        disp.ExitLoop()

    def on_refresh_clicked(ev) -> None:
        """Re-read the window state; the bin may have changed in Resolve."""
        update_window_state()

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
            set_status(f"Выбрана папка: {folder}", StatusColor.INFO)
            print(f"Выбрана папка: {folder}")
            update_window_state()
        else:
            set_status("Выбор папки отменён", StatusColor.WARNING)
            print("Выбор папки отменён")

    def on_run_clicked(ev) -> None:
        """Run the import for the chosen folder and report the outcome."""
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
        set_buttons_during_run(True)
        try:
            summary = run_import(resolve, source_folder)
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
    # The "Закрыть" button closes like the title-bar Close.
    win.On.CancelBtn.Clicked = on_close
    win.On.RefreshBtn.Clicked = on_refresh_clicked
    win.On.SourceDir.TextChanged = on_source_dir_changed

    if not hasattr(fusion, "RequestDir"):
        # No native folder dialog in this build: allow typing the path;
        # the status line already guides with "Выберите папку".
        items["SourceDir"].ReadOnly = False

    # The folder field starts empty on every launch; the remembered folder
    # only seeds the next dialog's starting location. The initial state of
    # the destination field, the Run button, and the status is computed in
    # this single place.
    update_window_state()

    win.Show()
    # Show the console when it is closed: it is where the run progress
    # streams. ShowConsole toggles the console when it is already visible,
    # so it must not be called unconditionally.
    if not fusion.IsConsoleShowing():
        fusion.ShowConsole()
    disp.RunLoop()
    win.Hide()
    print("Окно закрыто; работа скрипта завершена.")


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