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
import html
import importlib.util
import os
import re
import statistics
import struct
import sys
import zlib
from dataclasses import dataclass, field
from datetime import datetime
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
# spread on real deliveries is <= 6.1%, so 25% keeps a wide safety margin
# (user decision of 2026-12-07).
EXR_SIZE_DEVIATION_LIMIT_PERCENT = 25.0

# How many bytes of an EXR file are scanned while walking the header
# attribute list, and the upper bound for that walk.
EXR_HEADER_SCAN_CHUNK_BYTES = 65536
EXR_HEADER_MAX_SCAN_BYTES = 8 * 1024 * 1024

# TIFF compression codes that mean "deflate, stored as zlib or raw-deflate
# streams" and are therefore decompressed and verified with zlib's Adler-32.
# Uncompressed, LZW, and unknown codecs get structural checks only.
TIFF_DEFLATE_COMPRESSION_VALUES = (8, 32946)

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


# Cumulative HTML report (user decision of 2026-12-07): one file next to
# the script, one accordion section per successful run, newest first, no
# CLI flag. Console ANSI colors map to darker CSS variants that stay
# readable on a white page; the body font is the system monospace stack.
HTML_REPORT_FILE_NAME = "import_reports.html"
HTML_SECTION_MARKER = "<!-- REPORT_SECTIONS -->"
ANSI_COLOR_TO_HTML_CLASS = {"31": "c-error", "33": "c-warning", "32": "c-success"}

# Main report text renders at 10px (user decision of 2026-12-07,
# replacing the initial half-of-browser-default rule). The root
# font-size is 10px and every other size below is rem-based or
# inherited, so they scale proportionally: h1 = 1.25rem = 12.5px,
# meta line = 0.85rem = 8.5px.
HTML_REPORT_STYLE = """
html { font-size: 10px; }
body {
    font-family: ui-monospace, "SF Mono", Menlo, Consolas, "Liberation Mono", monospace;
    background: #ffffff;
    color: #1a1a1a;
    margin: 2rem auto;
    max-width: 1200px;
    padding: 0 1rem;
}
h1 { font-size: 1.25rem; }
details {
    border: 1px solid #d0d0d0;
    border-radius: 6px;
    margin: 0.6rem 0;
    padding: 0.5rem 0.9rem;
    background: #fafafa;
}
summary { cursor: pointer; font-weight: bold; }
p.meta { color: #555555; font-size: 0.85rem; margin: 0.3rem 0 0; }
pre.console {
    white-space: pre;
    overflow-x: auto;
    font: inherit;
    line-height: 1.45;
    margin: 0.6rem 0 0.2rem;
}
.c-error { color: #b91c1c; }
.c-warning { color: #9a6700; }
.c-success { color: #15803d; }
"""

HTML_REPORT_SKELETON = (
    "<!DOCTYPE html>\n"
    '<html lang="ru">\n'
    "<head>\n"
    '<meta charset="utf-8">\n'
    "<title>Отчёты импорта шотов и масок</title>\n"
    f"<style>{HTML_REPORT_STYLE}</style>\n"
    "</head>\n"
    "<body>\n"
    "<h1>Отчёты импорта шотов и масок</h1>\n"
    "<!-- REPORT_SECTIONS -->\n"
    "</body>\n"
    "</html>\n"
)

# Migration: an existing report file keeps whatever style block it was
# created with; on every save the current style replaces it, so font and
# color changes reach older sections too.
HTML_STYLE_BLOCK_PATTERN = re.compile(r"<style>.*?</style>", re.DOTALL)


class OutputCollector:
    """Tee stdout writes to the real console and an internal buffer.

    Attributes:
        output_stream: the original stream that was wrapped; restore it
            to sys.stdout when the collector is no longer needed.
    """

    def __init__(self, output_stream):
        self.output_stream = output_stream
        self._buffer = []

    def write(self, text):
        self.output_stream.write(text)
        self._buffer.append(text)
        return len(text)

    def flush(self):
        self.output_stream.flush()

    def __getattr__(self, name):
        # Delegate stream attributes the wrapper does not define itself —
        # isatty() and friends — to the wrapped console stream. Guarding
        # the internal names prevents infinite recursion if they are ever
        # accessed before __init__ finishes.
        if name in ("output_stream", "_buffer"):
            raise AttributeError(name)
        return getattr(self.output_stream, name)

    def get_output(self) -> str:
        """Return everything written through the collector so far."""
        return "".join(self._buffer)


def console_output_to_html(console_text: str) -> str:
    """Convert captured console text with ANSI colors to escaped HTML.

    ANSI color codes are mapped to CSS classes via ANSI_COLOR_TO_HTML_CLASS;
    every other character is HTML-escaped. The result is meant to live
    inside a <pre> block, so line breaks and the column alignment of the
    per-shot table survive verbatim in the system monospace font.

    Args:
        console_text: raw console output including ANSI escape sequences.

    Returns:
        HTML-safe text with <span> elements around colored segments.
    """
    pieces = []
    span_open = False
    tokens = re.split(r"\x1b\[(\d+)m", console_text)
    for index, token in enumerate(tokens):
        if index % 2 == 1:  # a captured ANSI code between text tokens
            if span_open:
                pieces.append("</span>")
                span_open = False
            css_class = ANSI_COLOR_TO_HTML_CLASS.get(token)
            if css_class is not None:
                pieces.append(f'<span class="{css_class}">')
                span_open = True
        else:
            pieces.append(html.escape(token))
    if span_open:
        pieces.append("</span>")
    return "".join(pieces)


def build_report_html_section(
    section_label: str, project_name: str, bin_name: str, source_folder: Path, console_text: str
) -> str:
    """Build one accordion section for the cumulative HTML report.

    The summary line carries the section label, the Resolve project name
    (user decision of 2026-12-07), and the local timestamp; a meta line
    shows the bin name and the source folder path, because the console
    output itself never prints the source path.

    Args:
        section_label: title for this run's accordion section.
        project_name: the Resolve project the run imported into.
        bin_name: the media pool bin the run imported into.
        source_folder: the source folder the run read from.
        console_text: the run's captured console output (ANSI colors).

    Returns:
        An HTML fragment: a <details> element with a colored <pre> block.
    """
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    return (
        "<details open>\n"
        f"<summary>{html.escape(section_label)} · проект "
        f"'{html.escape(project_name)}' · {timestamp}</summary>\n"
        f'<p class="meta">Бин: \'{html.escape(bin_name)}\' · '
        f"Источник: {html.escape(str(source_folder))}</p>\n"
        '<pre class="console">\n'
        f"{console_output_to_html(console_text)}\n"
        "</pre>\n"
        "</details>\n"
    )


def save_run_report_html(
    section_label: str, project_name: str, bin_name: str, source_folder: Path, console_text: str
):
    """Insert this run's section into the cumulative HTML report file.

    The report file lives next to the script (HTML_REPORT_FILE_NAME) and
    accumulates one accordion section per successful run, newest first;
    when a new section arrives, existing sections collapse so only the
    newest stays open. The file is created on the first run, and every
    write goes through a temporary file plus os.replace, so the report is
    never left half-written. On every save the current style block
    replaces the stored one, so font and color changes also reach older
    sections. A missing section marker (hand-edited or damaged file)
    triggers a rebuild with a console warning.

    Args:
        section_label: title for this run's accordion section.
        project_name: the Resolve project the run imported into.
        bin_name: the media pool bin the run imported into.
        source_folder: the source folder the run read from.
        console_text: the run's captured console output.

    Returns:
        The report file path on success, or None when the file could not
        be written; a yellow console warning is printed then and the run
        itself is unaffected.
    """
    report_path = Path(__file__).resolve().parent / HTML_REPORT_FILE_NAME
    new_section = build_report_html_section(
        section_label, project_name, bin_name, source_folder, console_text
    )
    try:
        if report_path.exists():
            existing_content = report_path.read_text(encoding="utf-8")
            if HTML_SECTION_MARKER not in existing_content:
                print(
                    colored(
                        f"ПРЕДУПРЕЖДЕНИЕ: в файле отчёта '{report_path}' не найден "
                        "маркер секций — файл пересоздан, прежние записи заменены.",
                        COLOR_WARNING,
                    )
                )
                existing_content = HTML_REPORT_SKELETON
            else:
                # Bring older sections up to the current style.
                existing_content = HTML_STYLE_BLOCK_PATTERN.sub(
                    f"<style>{HTML_REPORT_STYLE}</style>", existing_content, count=1
                )
            # Collapse older sections so only the newest stays open.
            existing_content = existing_content.replace("<details open>", "<details>")
            updated_content = existing_content.replace(
                HTML_SECTION_MARKER, HTML_SECTION_MARKER + "\n" + new_section, 1
            )
        else:
            updated_content = HTML_REPORT_SKELETON.replace(
                HTML_SECTION_MARKER, HTML_SECTION_MARKER + "\n" + new_section, 1
            )
        temporary_path = report_path.with_suffix(".tmp")
        temporary_path.write_text(updated_content, encoding="utf-8")
        os.replace(temporary_path, report_path)
    except OSError as error:
        print(
            colored(
                f"ПРЕДУПРЕЖДЕНИЕ: не удалось записать HTML-отчёт '{report_path}': {error}",
                COLOR_WARNING,
            )
        )
        return None
    return report_path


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


# TIFF first-IFD tags for the pixel dimensions.
TIFF_WIDTH_TAG = 256
TIFF_HEIGHT_TAG = 257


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


def resolve_script_has_api(module) -> bool:
    """Return True when an imported DaVinciResolveScript exposes scriptapp.

    A shadowing file, an empty namespace package, or a truncated copy of
    the official bootstrap imports cleanly yet carries none of the API;
    scriptapp is the minimal marker that the real module — or the
    fusionscript library swapped in by the official bootstrap — is in
    place.
    """
    return callable(getattr(module, "scriptapp", None))


def load_resolve_script_from_modules_directory():
    """Load DaVinciResolveScript.py directly from the platform Modules directory.

    Used when the ordinary import fails or yields a module without the
    API. The official bootstrap replaces its own sys.modules entry with
    the loaded fusionscript library while it executes, so the swapped
    module is returned — the bootstrap object itself carries no API.

    Returns:
        The module exposing the scripting API.

    Exits with a clear message when the platform directory or the module
    file is missing, or when the bootstrap cannot load its library.
    """
    modules_directory = scripting_modules_directory()
    module_path = (
        modules_directory / "DaVinciResolveScript.py" if modules_directory else None
    )
    if module_path is None or not module_path.exists():
        error_exit(
            "Не найден модуль DaVinciResolveScript; Resolve установлен? "
            f"Ожидаемый путь: {module_path}"
        )
    spec = importlib.util.spec_from_file_location(
        "DaVinciResolveScript", module_path
    )
    bootstrap_module = importlib.util.module_from_spec(spec)
    sys.modules["DaVinciResolveScript"] = bootstrap_module
    try:
        spec.loader.exec_module(bootstrap_module)
    except ImportError as error:
        error_exit(
            f"Не удалось загрузить DaVinciResolveScript из '{module_path}': {error}. "
            "Проверьте, что DaVinci Resolve установлен целиком."
        )
    return sys.modules["DaVinciResolveScript"]


def connect_to_resolve():
    """Connect to the running DaVinci Resolve application.

    Imports the official DaVinciResolveScript module and checks the
    result for the scriptapp API: a shadowing file on sys.path, an empty
    namespace package, or a truncated copy imports cleanly without it.
    Such a module — and an ordinary ImportError — both lead to loading
    the module directly from the platform-dependent Modules directory
    (hardening after a field failure where an unset PYTHONPATH hit the
    fallback; user decision of 2026-12-07).

    Returns:
        The Resolve application object.

    Exits with a clear message when Resolve cannot be reached, no project
    is open, or the scripting API is unavailable.
    """
    try:
        resolve_script = importlib.import_module("DaVinciResolveScript")
    except ImportError:
        resolve_script = None
    if resolve_script is not None and not resolve_script_has_api(resolve_script):
        print(
            colored(
                "ПРЕДУПРЕЖДЕНИЕ: импортированный модуль DaVinciResolveScript не "
                "содержит scriptapp — его затравил другой файл на пути Python "
                "или копия модуля повреждена; пробую загрузку из каталога "
                "Modules.",
                COLOR_WARNING,
            )
        )
        resolve_script = None
    if resolve_script is None:
        resolve_script = load_resolve_script_from_modules_directory()
    if not resolve_script_has_api(resolve_script):
        error_exit(
            "Модуль DaVinciResolveScript загружен, но не содержит scriptapp — "
            "проверьте установку DaVinci Resolve и отсутствие сторонних "
            "файлов с этим именем на пути Python."
        )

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
    Finder context menu "Add to Media Pool as a Matte"). Passes every
    frame of the matte sequence so the matte arrives as a full sequence:
    verified live on 2026-12-09 that passing all frame paths makes Resolve
    store the matte as the range template "name.[first-last].ext", while
    passing only the first frame stored a single-frame matte. Exits with a
    clear message when the API refuses.
    """
    matte_frame_paths = [str(frame_path) for frame_path in matte.frame_files]
    if not media_storage.AddClipMattesToMediaPool(shot_item, matte_frame_paths):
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

    # Capture every console line of the run so the cumulative HTML report
    # can mirror it verbatim (user decision of 2026-12-07). Fatal exits
    # (error_exit) bypass the report by design: it records completed runs.
    output_collector = OutputCollector(sys.stdout)
    sys.stdout = output_collector

    resolve, project = connect_to_resolve()
    media_pool = project.GetMediaPool()
    if media_pool is None:
        error_exit("У проекта нет media pool.")
    current_bin = media_pool.GetCurrentFolder()
    check_target_bin(current_bin, source_folder)
    report_bin_name = current_bin.GetName()
    report_project_name = project.GetName()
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
    matte_count_mismatches = []
    # Column widths are fixed before the loop so rows can stream out one
    # by one and still line up (user decision of 2026-12-07).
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
            print(colored(f"  {shot.path.name}: {reason}", COLOR_ERROR))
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
            print(colored(f"  {shot.path.name}: {reason}", COLOR_ERROR))
            skipped_shots.append((shot, reason, shot_mattes))
            continue
        corruption_reason = check_sequence_integrity(shot)
        if corruption_reason is not None:
            reason = f"повреждение файла: {corruption_reason}"
            print(colored(f"  {shot.path.name}: {reason}", COLOR_ERROR))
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
        # Stream the shot's result as soon as it is fully processed: the
        # header goes out before the first row so the table reads top-down
        # while the run proceeds.
        if not table_header_printed:
            print(colored(format_shot_table_header(shot_table_widths), COLOR_SUCCESS))
            table_header_printed = True
        print(
            colored(
                format_shot_table_row(
                    (
                        shot.path.name,
                        f"[{shot.first_frame}-{shot.last_frame}]",
                        str(shot.frame_count),
                        f"{shot_resolution[0]}x{shot_resolution[1]}",
                        str(attached_count),
                    ),
                    shot_table_widths,
                ),
                COLOR_SUCCESS,
            )
        )

    summary_parts = [f"импортировано шотов: {imported_shots}"]
    if skipped_shots:
        summary_parts.append(f"пропущено шотов: {len(skipped_shots)}")
    summary_parts.append(f"найдено папок масок: {len(mattes)}")
    print(colored("\nОтчёт: " + ", ".join(summary_parts) + ".", COLOR_SUCCESS))
    if skipped_shots:
        print(colored("Пропущенные шоты:", COLOR_ERROR))
        for shot, reason, shot_mattes in skipped_shots:
            print(colored(f"  {shot.path.name}: {reason}", COLOR_ERROR))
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
                "Пропущенные маски (кадры, разрешение или повреждение):",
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

    console_snapshot = output_collector.get_output()
    sys.stdout = output_collector.output_stream
    # Section title: the bin name, or — when the bin name differs from the
    # source folder name — the last folder of the source path (user rule
    # of 2026-12-07).
    section_label = (
        report_bin_name if report_bin_name == source_folder.name else source_folder.name
    )
    report_path = save_run_report_html(
        section_label, report_project_name, report_bin_name, source_folder, console_snapshot
    )
    if report_path is not None:
        print(colored(f"HTML-отчёт сохранён: {report_path}", COLOR_SUCCESS))
    return 0


if __name__ == "__main__":
    sys.exit(main())