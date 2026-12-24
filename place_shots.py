"""Place delivery shots onto reel timelines from inside Resolve.

Menu script (Workspace > Scripts > Utility) of the added-shots-and-mask
family: it takes the shots already imported into the media pool and
stacks new versions onto the checked reel timelines, directly under the
items they replace. The source is the current clip selection when clips
are selected, otherwise every clip of the current bin.

Placement rules (agreed with the user on 2026-12-08):
- every checked timeline is pre-checked for an empty top video track;
  when any checked timeline has no empty top track, the run reports
  the full list of unready timelines and stops without placing anything;
- a source clip is placed when its base name (clip name without the
  bracketed frame counters, the comp marker and the _vNNN version
  suffix) matches a timeline item (item name without its trailing
  time-of-day suffix); the comparison ignores letter case (user
  instruction of 2026-12-14); the clip lands whole on the timeline's
  top video track at the matched item's start frame;
- a source clip without a match is not placed; the final report lists
  the number of clips submitted, the number placed, and the names of
  the clips not placed; a timeline without any match reports
  «Таймлайн 'имя': Нет совпадений», and a placed clip reports its
  timecode on the target timeline (user refinement of 2026-12-08);
- mattes are not touched: they are attached to the pool clip at import
  time and travel with it.

API mechanics verified live on 2026-12-08 on a temporary ZZ_test
timeline (since removed): project.SetCurrentTimeline switches the
current timeline; media_pool.AppendToTimeline with clipInfo keys
mediaPoolItem, trackIndex and recordFrame places a whole clip on the
given video track at the given start frame; CreateEmptyTimeline and
DeleteTimelines clean up. The Resolve console does not render ANSI
colors, so output is plain text. The run is captured for the cumulative
text report place_shots_reports.txt in ~/Documents/Scripts (the
import_reports.txt pattern of add_shots_masks.py); the entry is
appended after a successful run and after a gate stop, but not after an
unexpected crash.

Run from Workspace > Scripts > Utility after restarting Resolve; the
window offers a checkbox per project timeline in alphabetical order
(the current one is marked), the «Добавить треки» button adds an empty top video track on
every checked timeline (automating the prep step before the run), the
run button activates once at least one timeline is checked, and the
status line reports the outcome. The Fusion console is shown at
startup and re-checked before the run; the window Close closes the
console and the window (the in-window close button is removed, user
instruction of 2026-12-13).
"""

import json
import os
import re
import sys
from datetime import datetime
from enum import Enum

# Clip naming: "name_v007.[1001-1056].exr". The bracketed frame counters
# and the trailing version suffix are dropped to get the shot base name;
# the version may carry two to four digits and the frame counters are
# not important (user statements of 2026-12-08). The suffix is matched
# case-insensitively: comp deliveries carry uppercase "_V0001" inside
# hash-comp clip names (user delivery of 2026-12-24).
VERSION_SUFFIX_PATTERN = re.compile(r"_v\d+$", re.IGNORECASE)
# ".[1001-1056].exr" tail: dot, bracketed counters, dot, extension, end.
RANGE_AND_EXTENSION_PATTERN = re.compile(r"\.\[[^\]]*\]\.[^.]*$")
# Trailing time-of-day suffix of a timeline item name, e.g. the " 12:06"
# of "002_0010_SET 12:06" (user delivery of 2026-12-24); dropped together
# with the other name parts to get the shot base name.
TIME_SUFFIX_PATTERN = re.compile(r"\s\d{1,2}:\d{2}$")
# Comp render marker of a clip name: "_comp__main" or "_comp_<hex>"
# (user delivery of 2026-12-24); dropped together with the version suffix
# so comp clips reduce to the same base name as their timeline items.
COMP_MARKER_PATTERN = re.compile(r"_comp(?:__main)?(?:_[0-9a-f]{6,})?$")

# The cumulative text report lives in the user's Documents/Scripts
# folder (user instruction of 2026-12-13, same move as
# add_shots_masks.py — the folder is created on demand by
# append_report_entry). Each entry is headed by a rule line, the header
# (project · timelines · timestamp), and another rule line.
REPORT_FILE_NAME = "place_shots_reports.txt"
REPORT_DIRECTORY = os.path.expanduser("~/Documents/Scripts")
REPORT_RULE = "=" * 80

# The per-project settings file lives next to the scripts (user
# instruction of 2026-12-13), in the folder the sibling scripts keep
# their settings in. One JSON record per project: the clip-color
# checkbox, the selected color, and the checked timeline names.
SETTINGS_DIRECTORY = os.path.expanduser(
    "~/Library/Application Support/Blackmagic Design/DaVinci Resolve/"
    "Fusion/Scripts/Utility"
)
PROJECT_SETTINGS_FILE_NAME = "place_shots_projects.json"

# Script version shown in the status bar credit ("by Vladimir Papin ·
# vX.Y.Z"). Bump it on every change that should be visible to the
# users of the window.
SCRIPT_VERSION = "1.5.0"

# Status messages longer than this are truncated with an ellipsis in the
# window and printed in full to the console (the add_shots_masks.py fix
# of 2026-12-13): the status Label keeps the width measured for its
# text and a RecalcLayout propagates that width to the window, so one
# long message would widen the window for good. Extended to a round
# 50 on 2026-12-14 (user instruction); the window's
# MaximumSize width cap still bounds the real width.
MAX_STATUS_CHARS = 50

# The 16 named clip colors that DaVinci Resolve supports — the list
# to_clip_name.py (edl_to_clip_name.py) uses (user pointer of
# 2026-12-13).
CLIP_COLORS = [
    "Orange", "Apricot", "Yellow", "Lime",
    "Olive", "Green", "Teal", "Navy",
    "Blue", "Purple", "Violet", "Pink",
    "Tan", "Beige", "Brown", "Chocolate",
]

# Approximate hex values for the color preview in the window.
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
# this literal (same names as MarkerColor). The flag row's combo offers
# these names (user instruction of 2026-12-14).
FLAG_COLORS = [
    "Blue", "Cyan", "Green", "Yellow", "Red", "Pink", "Purple", "Fuchsia",
    "Rose", "Lavender", "Sky", "Mint", "Lemon", "Sand", "Cocoa", "Cream",
]

# Approximate hex values for tinting the flag glyph preview; the color
# name is what the flag feature applies.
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


class PlaceShotsRunError(Exception):
    """Raised for a fatal condition that stops a placement run.

    The message is a complete Russian sentence, ready for the console
    and the window status line. Inside Resolve's RunLoop a plain
    sys.exit would kill the whole script.
    """


class StatusColor(Enum):
    """Named colors for the window status line, matching add_shots_masks.py."""

    WARNING = "#F5B027"
    ERROR = "#E74C3C"
    SUCCESS = "#2ECC71"
    INFO = "#3498DB"

    def wrap(self, text: str) -> str:
        """Wrap the text in a font color tag for the window label."""
        return f"<font color='{self.value}'>{text}</font>"


def status_color_rgb(color) -> dict:
    """Convert a StatusColor hex value to a TreeItem TextColor dict.

    TreeItem.TextColor takes {"R", "G", "B", "A"} components (the
    user's example of 2026-12-13), not a hex string — a hex string
    left the row text uncoloured in a live check.

    Args:
        color: a StatusColor member.

    Returns:
        Dict of 0-1 float components with alpha 1.0.
    """
    hex_value = color.value.lstrip("#")
    return {
        "R": int(hex_value[0:2], 16) / 255.0,
        "G": int(hex_value[2:4], 16) / 255.0,
        "B": int(hex_value[4:6], 16) / 255.0,
        "A": 1.0,
    }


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


def format_report_entry(
    project_name: str, timeline_names: list, console_text: str
) -> str:
    """Build one cumulative text report entry for a finished run.

    The entry starts like the sibling scripts' entries: the project,
    the checked timeline names, and the local timestamp on one line,
    between two rule lines. The run's captured console output follows.

    Args:
        project_name: the Resolve project the run placed into.
        timeline_names: names of the checked timelines, in run order.
        console_text: the run's captured console output.

    Returns:
        The full entry text, ending with two blank lines.
    """
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    timeline_list = ", ".join(f"'{name}'" for name in timeline_names)
    header_line = (
        f"Проект: '{project_name}' · Таймлайны: {timeline_list} · {timestamp}"
    )
    return (
        f"{REPORT_RULE}\n{header_line}\n{REPORT_RULE}\n\n"
        f"{console_text.rstrip()}\n\n\n"
    )


def append_report_entry(entry: str) -> None:
    """Append one entry to the cumulative text report file.

    The Documents/Scripts folder and the file are created when missing;
    a failure is reported on the console and never raised — losing the
    report log must not break a run that already finished.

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


def project_settings_path() -> str:
    """Return the full path of the per-project settings file.

    The file lives next to the scripts (SETTINGS_DIRECTORY) and holds
    one JSON record per project: the clip-color checkbox, the selected
    color, the flag checkbox, the selected flag color, and the checked
    timeline names (user instruction of 2026-12-13, flag fields
    2026-12-14). Records written before the flag fields lack those
    keys; the reader falls back to the defaults via .get, so old
    records stay valid.

    Returns:
        Absolute path of the settings file.
    """
    return os.path.join(SETTINGS_DIRECTORY, PROJECT_SETTINGS_FILE_NAME)


def load_project_settings(project_name: str):
    """Return the stored record for one project, or None.

    A missing file yields None silently; an unreadable file yields
    None after a console warning — the window then starts from its
    defaults instead of failing.

    Args:
        project_name: the current Resolve project name.

    Returns:
        The stored record dict, or None when there is none.
    """
    path = project_settings_path()
    if not os.path.isfile(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as settings_file:
            data = json.load(settings_file)
    except (OSError, ValueError) as error:
        print(f"ПРЕДУПРЕЖДЕНИЕ: не удалось прочитать {path}: {error}")
        return None
    record = data.get("projects", {}).get(project_name)
    return record if isinstance(record, dict) else None


def save_project_settings(project_name: str, record: dict) -> bool:
    """Store one project's record, keeping the other projects intact.

    The whole file is rewritten with only this project's record
    replaced — the save is strictly per project (user instruction of
    2026-12-13). A missing file is created; an unreadable existing
    file is replaced after a warning. JSON only, no third-party
    libraries.

    Args:
        project_name: the current Resolve project name.
        record: the dict to store for this project.

    Returns:
        True when the file was written, False otherwise.
    """
    path = project_settings_path()
    data = {"projects": {}}
    if os.path.isfile(path):
        try:
            with open(path, "r", encoding="utf-8") as settings_file:
                loaded = json.load(settings_file)
            if isinstance(loaded, dict) and isinstance(
                loaded.get("projects"), dict
            ):
                data = loaded
        except (OSError, ValueError) as error:
            print(f"ПРЕДУПРЕЖДЕНИЕ: {path} нечитаем, перезаписываю: {error}")
    data["projects"][project_name] = record
    try:
        with open(path, "w", encoding="utf-8") as settings_file:
            json.dump(data, settings_file, ensure_ascii=False, indent=2)
            settings_file.write("\n")
    except OSError as error:
        print(f"ОШИБКА: не удалось сохранить {path}: {error}")
        return False
    return True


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


def extract_base_name(clip_name: str) -> str:
    """Extract the shot base name from a clip or timeline item name.

    Clip names look like "name_v007.[1001-1056].exr" or carry a comp
    render marker ("name_comp__main_v004", "name_comp_687b3922a6"); the
    bracketed frame counters, the comp marker and the trailing version
    suffix are dropped, leaving the base ("name"). Timeline items may
    carry a trailing time-of-day suffix ("name 12:06"); it is dropped too.
    Names without those parts return unchanged (plain "CIR003_0930",
    "Text", camera originals), so non-shot items never collide with shot
    bases by accident. The same function runs on both sides of every
    comparison, so both sides always reduce to the same base form.

    Args:
        clip_name: a pool clip name or a timeline item name.

    Returns:
        The base name used for matching.
    """
    without_range = RANGE_AND_EXTENSION_PATTERN.sub("", clip_name)
    without_version = VERSION_SUFFIX_PATTERN.sub("", without_range)
    without_comp = COMP_MARKER_PATTERN.sub("", without_version)
    without_time = TIME_SUFFIX_PATTERN.sub("", without_comp)
    return VERSION_SUFFIX_PATTERN.sub("", without_time)


def match_key(clip_name: str) -> str:
    """The comparison key for matching a clip to a timeline item.

    The shot base name (extract_base_name) case-folded: the match
    ignores letter case (user instruction of 2026-12-14), so "PRT_0660"
    and "prt_0660" are the same shot. Both sides of every comparison
    (timeline items and source clips) run through this function.
    """
    return extract_base_name(clip_name).casefold()


def resolve_source_clips(media_pool):
    """Return the source clips and a description of where they came from.

    Selected clips win: when clips are selected in the media pool,
    exactly those are the source. With no selection, every clip of the
    current bin is the source (user decision of 2026-12-08).

    Args:
        media_pool: the project's media pool.

    Returns:
        (clips, description): the source MediaPoolItem list and a short
        Russian description of the source for the status line. The list
        is empty when neither selection nor bin provides clips.
    """
    selected_clips = media_pool.GetSelectedClips()
    if selected_clips:
        return list(selected_clips), f"выбранные клипы ({len(selected_clips)})"
    current_bin = media_pool.GetCurrentFolder()
    if current_bin is None:
        return [], "бин не выбран"
    bin_clips = current_bin.GetClipList()
    if not bin_clips:
        return [], f"бин '{current_bin.GetName()}' пуст"
    return list(bin_clips), f"бин '{current_bin.GetName()}' ({len(bin_clips)} клипов)"


def collect_unready_timelines(timelines: list) -> list:
    """Return the checked timelines whose top video track is not empty.

    The user prepares every checked timeline before the run (clears the
    top track or adds a new one — user statement of 2026-12-08), so a
    non-empty top track means the timeline is not ready and the whole
    run stops with the list reported.

    Args:
        timelines: the checked Timeline objects.

    Returns:
        The list of not-ready Timeline objects, in the given order.
    """
    unready = []
    for timeline in timelines:
        top_track = timeline.GetTrackCount("video")
        if top_track < 1:
            continue  # a timeline without video tracks cannot conflict
        top_items = timeline.GetItemListInTrack("video", top_track) or []
        if top_items:
            unready.append(timeline)
    return unready


def index_timeline_bases(timeline) -> dict:
    """Map every timeline item match key to its track and start frame.

    Scans all video tracks. Keys are match_key values (base name,
    case-folded), so lookups ignore letter case. When a base appears
    on several tracks (version stacks share their position), the first
    found wins.

    Args:
        timeline: the Timeline object to index.

    Returns:
        {base_key: (track_index, start_frame)} for all video items.
    """
    bases = {}
    for track in range(1, timeline.GetTrackCount("video") + 1):
        for item in timeline.GetItemListInTrack("video", track) or []:
            base_key = match_key(item.GetName())
            if base_key not in bases:
                bases[base_key] = (track, item.GetStart(False))
    return bases


def place_clip(media_pool, clip, track_index: int, start_frame: int):
    """Append one pool clip at an exact video track and start frame.

    Uses AppendToTimeline with trackIndex and recordFrame (mechanics
    verified live on 2026-12-08); startFrame/endFrame are omitted so
    the whole clip is used.

    Args:
        media_pool: the project's media pool.
        clip: the MediaPoolItem to place.
        track_index: the target video track (1-based).
        start_frame: the timeline frame the clip starts at.

    Returns:
        The appended TimelineItem, or None when the API refused.
    """
    appended_items = media_pool.AppendToTimeline([
        {"mediaPoolItem": clip, "trackIndex": track_index, "recordFrame": start_frame}
    ])
    if not appended_items:
        return None
    return appended_items[0]


def add_top_video_tracks(timelines: list) -> tuple:
    """Add one empty video track on top of each given timeline.

    AddTrack("video") was verified on 2026-12-08 to insert the new
    track above the existing ones (the new track becomes the highest
    index, the empty top track) and to work on timelines that are not
    current, so no timeline switching is needed. This automates the
    user's prep step of giving every checked timeline an empty top
    track before the run.

    Args:
        timelines: the checked Timeline objects.

    Returns:
        (added_names, failed_names): timeline names whose top track was
        added, and those the API refused, in the given order.
    """
    added_names = []
    failed_names = []
    for timeline in timelines:
        if timeline.AddTrack("video"):
            added_names.append(timeline.GetName())
        else:
            failed_names.append(timeline.GetName())
    return added_names, failed_names


def frame_to_timecode(timeline, frame: int) -> str:
    """Return the timecode string for a frame position on a timeline.

    Computes from the timeline's start timecode and start frame with
    the timeline frame rate; exact for integer rates such as the 24 fps
    of the current project (verified 2026-12-08), output non-drop
    "HH:MM:SS:FF". A drop-frame start timecode is parsed leniently (the
    semicolon is ignored), which drifts a few frames over long
    durations.

    Args:
        timeline: the Timeline object whose timecode base to use.
        frame: the absolute timeline frame.

    Returns:
        The "HH:MM:SS:FF" timecode string for that frame.
    """
    start_timecode = timeline.GetStartTimecode().replace(";", ":")
    hours, minutes, seconds, frames = (
        int(part) for part in start_timecode.split(":")[:4]
    )
    frame_rate = round(float(timeline.GetSetting("timelineFrameRate")))
    total_frames = (
        (hours * 3600 + minutes * 60 + seconds) * frame_rate + frames
        + frame - timeline.GetStartFrame()
    )
    hours, remainder = divmod(total_frames, frame_rate * 3600)
    minutes, remainder = divmod(remainder, frame_rate * 60)
    seconds, frames = divmod(remainder, frame_rate)
    return f"{int(hours):02d}:{int(minutes):02d}:{int(seconds):02d}:{int(frames):02d}"


def _run_placement_body(
    project, media_pool, source_clips, source_description, timelines,
    clip_color: str | None = None, flag_color: str | None = None,
    clear_old_flags: bool = False,
) -> str:
    """Run the pre-check gate and the placement; return the summary.

    Prints the source line, the gate result, and one line per placed
    clip with its timecode on the target timeline; a timeline without
    any match reports «Таймлайн 'имя': Нет совпадений». The final
    report lists the number of clips submitted, the number placed, and
    the names of the clips not placed. The gate stops the whole run
    when any checked timeline has no empty top video track, after
    reporting the full unready list. The original current timeline is
    restored when the placement phase ends.

    Args:
        project: the current Resolve project object.
        media_pool: the project's media pool.
        source_clips: the source MediaPoolItem list (non-empty).
        source_description: where the source clips came from.
        timelines: the checked Timeline objects (non-empty).
        clip_color: color name for the source clips (None skips the
            coloring); every source MediaPoolItem gets it through
            SetClipColor after the gate, with the failures reported by
            name.
        flag_color: flag name for the source clips that have a matte
            (None skips the flagging); each such clip gets it through
            AddFlag, with the failures reported by name.
        clear_old_flags: with the flag feature on, clear every flagged
            clip's existing flags (ClearFlags("All")) before writing
            the new one; a clip whose clearing fails is skipped and
            reported, so the new flag never lands on top of old ones
            (user instruction of 2026-12-14).

    Returns:
        The short Russian summary string for the status line.

    Raises:
        PlaceShotsRunError: when checked timelines are not ready (the
            full unready list is reported first).
    """
    print(f"Источник: {source_description}.")
    timeline_names = ", ".join(f"'{timeline.GetName()}'" for timeline in timelines)
    print(f"Таймлайнов отмечено: {len(timelines)} ({timeline_names}).")

    unready_timelines = collect_unready_timelines(timelines)
    if unready_timelines:
        print("Не готовы таймлайны (верхний видеотрек не пуст):")
        for timeline in unready_timelines:
            print(f"  '{timeline.GetName()}'")
        raise PlaceShotsRunError(
            "нет пустого верхнего трека на таймлайнах: "
            + ", ".join(f"'{timeline.GetName()}'" for timeline in unready_timelines)
        )
    print("Все отмеченные таймлайны готовы: верхний видеотрек пуст.")

    # Clip coloring (user instruction of 2026-12-13): with clip_color
    # set, every source MediaPoolItem gets the color through
    # SetClipColor — the timeline clips inherit the media pool clip's
    # color. Done after the gate: a run that commits places this
    # delivery and colors it as one.
    colored_count = 0
    color_failed_names = []
    color_api_missing = False
    if clip_color:
        for clip in source_clips:
            if not callable(getattr(clip, "SetClipColor", None)):
                color_api_missing = True
                break
            if clip.SetClipColor(clip_color):
                colored_count += 1
            else:
                color_failed_names.append(clip.GetName())
        if color_api_missing:
            print(
                "ПРЕДУПРЕЖДЕНИЕ: SetClipColor недоступен в этой "
                "сборке — окрашивание клипов пропущено."
            )

    # Flag application (user instruction of 2026-12-14): the shots
    # that have a matte get the flag color through AddFlag; the matte
    # list is the one Resolve reports for the clip.
    flagged_count = 0
    flag_failed_names = []
    flag_api_missing = False
    if flag_color:
        for clip in source_clips:
            if not callable(getattr(clip, "AddFlag", None)):
                flag_api_missing = True
                break
            if clear_old_flags and not callable(
                getattr(clip, "ClearFlags", None)
            ):
                flag_api_missing = True
                break
            if not media_pool.GetClipMatteList(clip):
                continue
            # Clear first, then write the new flag (user instruction
            # of 2026-12-14): a clip whose old flags refuse to clear
            # is skipped, so the new flag never stacks on old ones.
            if clear_old_flags and not clip.ClearFlags("All"):
                flag_failed_names.append(clip.GetName())
                continue
            if clip.AddFlag(flag_color):
                flagged_count += 1
            else:
                flag_failed_names.append(clip.GetName())
        if flag_api_missing:
            print(
                "ПРЕДУПРЕЖДЕНИЕ: AddFlag недоступен в этой "
                "сборке — флаги клипов пропущены."
            )

    original_timeline = project.GetCurrentTimeline()
    # placed_flags marks the source clips actually placed on at least
    # one timeline; the rest are reported by name at the end.
    placed_flags = [False] * len(source_clips)
    try:
        for timeline in timelines:
            timeline_name = timeline.GetName()
            top_track = timeline.GetTrackCount("video")
            if not project.SetCurrentTimeline(timeline):
                print(
                    f"  ОШИБКА: не удалось сделать таймлайн "
                    f"'{timeline_name}' текущим — пропущен."
                )
                continue
            bases = index_timeline_bases(timeline)
            matches = []
            for clip_index, clip in enumerate(source_clips):
                base_key = match_key(clip.GetName())
                matched = bases.get(base_key)
                if matched is not None:
                    matches.append((clip_index, clip, matched[1]))
            if not matches:
                print(f"\nТаймлайн '{timeline_name}': Нет совпадений")
                continue
            print(f"\nТаймлайн '{timeline_name}': верхний видеотрек V{top_track}.")
            for clip_index, clip, start_frame in matches:
                appended_item = place_clip(media_pool, clip, top_track, start_frame)
                if appended_item is None:
                    print(
                        f"  {clip.GetName()}: AppendToTimeline не вернул "
                        "item — пропущен."
                    )
                    continue
                placed_flags[clip_index] = True
                print(
                    f"  {clip.GetName()} → V{top_track} [{start_frame}] "
                    f"({frame_to_timecode(timeline, start_frame)})."
                )
    finally:
        if original_timeline is not None:
            project.SetCurrentTimeline(original_timeline)

    placed_count = sum(1 for flag in placed_flags if flag)
    not_placed_names = [
        source_clips[index].GetName()
        for index, flag in enumerate(placed_flags)
        if not flag
    ]
    print(
        f"\nОтчёт: передано в расстановку: {len(source_clips)}; "
        f"подставлено: {placed_count}; "
        f"не подставлено: {len(not_placed_names)}."
    )
    for clip_name in not_placed_names:
        print(f"  {clip_name}")
    if clip_color:
        if color_api_missing:
            print(
                f"Цвет клипов '{clip_color}': окрашивание пропущено "
                "(нет SetClipColor)."
            )
        else:
            print(
                f"Окрашено клипов цветом '{clip_color}': {colored_count}"
                + (
                    f"; не окрашено: {len(color_failed_names)}"
                    if color_failed_names
                    else ""
                )
                + "."
            )
            for clip_name in color_failed_names:
                print(f"  {clip_name}")
    if flag_color:
        if flag_api_missing:
            print(f"Флаги '{flag_color}': пропущено (нет AddFlag).")
        else:
            print(
                f"Под флагов '{flag_color}': {flagged_count}"
                + (
                    f"; не под флагов: {len(flag_failed_names)}"
                    if flag_failed_names
                    else ""
                )
                + "."
            )
            for clip_name in flag_failed_names:
                print(f"  {clip_name}")
    summary = (
        f"Передано: {len(source_clips)}; "
        f"подставлено: {placed_count}; "
        f"не подставлено: {len(not_placed_names)}"
    )
    if flag_color:
        summary += f"; флагов: {flagged_count}"
    return summary


def run_placement(
    resolve, source_clips, source_description, timelines,
    clip_color: str | None = None, flag_color: str | None = None,
    clear_old_flags: bool = False,
) -> str:
    """Run the full placement; return a status summary string.

    Checks the fatal preconditions, captures the run's console output
    through an OutputTee, and appends the entry to the cumulative text
    report — after a successful run and after a gate stop (the unready
    list is part of the run history), but not after an unexpected
    crash. The stream is always restored, even when the body raises.

    Args:
        resolve: the Resolve application object (the injected global).
        source_clips: the source MediaPoolItem list.
        source_description: where the source clips came from.
        timelines: the checked Timeline objects.
        clip_color: color name for the source clips (None skips the
            coloring) — the window's «Изменить цвет клипов» checkbox
            and its combo (user instruction of 2026-12-13).
        flag_color: flag name for the source clips that have a matte
            (None skips the flagging) — the window's «Установить флаг
            (шот с маской)» checkbox and its combo (user instruction
            of 2026-12-14).
        clear_old_flags: clear the flagged clips' old flags before
            writing the new one — the window's «Очистить старые флаги»
            checkbox (user instruction of 2026-12-14).

    Returns:
        A short Russian summary for the window status line.

    Raises:
        PlaceShotsRunError: on a fatal precondition or when checked
            timelines are not ready; propagated after the report entry
            is appended.
    """
    project = resolve.GetProjectManager().GetCurrentProject()
    if project is None:
        raise PlaceShotsRunError("В Resolve не открыт проект.")
    media_pool = project.GetMediaPool()
    if media_pool is None:
        raise PlaceShotsRunError("У проекта нет media pool.")
    if not source_clips:
        raise PlaceShotsRunError("Источник пуст: нет клипов.")
    if not timelines:
        raise PlaceShotsRunError("Не отмечен ни один таймлайн.")

    project_name = project.GetName()
    timeline_names = [timeline.GetName() for timeline in timelines]
    collector = OutputTee(sys.stdout)
    sys.stdout = collector
    run_error = None
    summary = ""
    try:
        summary = _run_placement_body(
            project, media_pool, source_clips, source_description,
            timelines, clip_color, flag_color, clear_old_flags,
        )
    except PlaceShotsRunError as error:
        run_error = error
        summary = str(error)
    finally:
        sys.stdout = collector.original_stream
    append_report_entry(
        format_report_entry(project_name, timeline_names, collector.get_text())
    )
    if run_error is not None:
        raise run_error
    return summary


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


def build_window() -> None:
    """Build and run the placement window; blocks until the window closes.

    The window lists every project timeline with a checkbox in
    alphabetical order (the current one is tinted the caption blue);
    the list is a checkable Tree in the right column
    of a two-column block with native scrolling (user instruction of
    2026-12-13); the «Таймлайны проекта» caption sits right-aligned
    right below the logo divider; the block's left column holds the
    block buttons — «Выбрать всё» / «Снять всё» check or uncheck every
    checkbox at once; under «Изменить цвет клипов» — the feature flag
    for the future clip coloring — sits the always-visible color
    selection (preview square plus the 16-color list, the
    to_clip_name.py pattern); «Сохранить для этого проекта» stores
    this project's checkbox, color, and checked timelines in one JSON
    record per project next to the scripts (user instruction of
    2026-12-13) and the window re-applies them at startup; the save
    button is a dirty check — disabled while the window state matches
    the baseline (settings just read or just saved) — and the run
    processes the checked
    timelines in the order they are shown; with «Изменить цвет клипов»
    on, every source MediaPoolItem is colored with the combo's
    selection through SetClipColor before the placement phase; with
    «Установить флаг (шот с маской)» on, every source clip that has a
    matte gets the flag combo's selection through AddFlag (user
    instruction of 2026-12-14); «Очистить старые флаги» appears under
    it while the flag checkbox is on, joins the save button's dirty
    check and the project settings, and at run time clears the
    flagged clips' old flags (ClearFlags("All")) before the new one
    is written (user instruction of 2026-12-14); the «Добавить треки» button
    adds an empty top video track on every checked timeline, and the run
    button activates once at least one timeline is checked. The source is resolved at run
    time: selected clips, or the current bin's clips. The Fusion console is shown at startup and
    re-checked before the run whenever it is closed (ShowConsole
    toggles, so it is only called while the console is hidden). The
    window Close closes the console and the window (the in-window
    «Закрыть» button is removed, user instruction of 2026-12-13). The
    placement runs synchronously inside the run handler;
    the action buttons are disabled while it runs so queued clicks
    cannot fire after it. The window header carries the embedded NIKA
    logo above a FrameStyle-4 divider, and the status bar shows the
    dynamic message on the left with the "by Vladimir Papin ·
    v<SCRIPT_VERSION>" credit on the right — the first step of the
    add_shots_masks.py window redesign (user instruction of 2026-12-13).

    Returns:
        None.
    """
    ui = fusion.UIManager
    disp = bmd.UIDispatcher(ui)

    project = resolve.GetProjectManager().GetCurrentProject()
    media_pool = project.GetMediaPool() if project is not None else None
    current_timeline = project.GetCurrentTimeline() if project is not None else None
    current_name = current_timeline.GetName() if current_timeline is not None else None

    # One Tree row per project timeline, in alphabetical order; the
    # entries keep the same order so the run processes the checked
    # timelines in the order they are shown (user request of
    # 2026-12-08). The rows are checkable TreeItems, not CheckBox
    # widgets: the Tree scrolls natively (user instruction of
    # 2026-12-13).
    timeline_entries = []
    if project is not None:
        for index in range(1, project.GetTimelineCount() + 1):
            timeline = project.GetTimelineByIndex(index)
            # No "(текущий)" suffix any more: the current timeline is
            # marked by the caption-blue row text instead (user
            # instruction of 2026-12-13).
            timeline_entries.append(
                (timeline.GetName().lower(), timeline, timeline.GetName())
            )
        timeline_entries.sort(key=lambda entry: entry[0])

    win = disp.AddWindow({
        "ID": "Main_window",
        "WindowTitle": "Расставить шоты на таймлайны",
        "Geometry": [500, 200, 510, 600],
        # Pins the width: a RecalcLayout re-fits the window to the
        # layout's width, and the status label's measured width would
        # otherwise stretch it (the add_shots_masks.py fix of 2026-12-13).
        # 510 = 680 minus the 25% the user asked for (2026-12-13).
        "MaximumSize": [510, 1000],
    }, [
        ui.VGroup([
            # Logo: read-only TextEdit with an HTML <img> data URI — the
            # edl_to_clip_name.py / fusion_ui_native_demo.py pattern; the
            # PNG itself is embedded as base64 (LOGO_B64 above). The
            # divider below separates the logo header from the form —
            # the first step of the add_shots_masks.py window redesign
            # applied here (user instruction of 2026-12-13).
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
            ui.Label({"Weight": 0, "FrameStyle": 4}),
            # The «Таймлайны проекта» caption lives right below the
            # logo divider, pinned to the right edge above the timeline
            # list (user instruction of 2026-12-13); the weighted HGap
            # pushes it to the right like the status credit does.
            ui.HGroup({"Weight": 0}, [
                ui.HGap({"Weight": 1}),
                make_label(ui, "Таймлайны проекта", color=StatusColor.INFO),
            ]),
            # The section takes the window's extra height (Weight 1):
            # the timeline Tree needs it — the Tree element ignores
            # Minimum/MaximumSize in this build (two live checks of
            # 2026-12-13), so the height comes from the layout stretch
            # chain instead. The weighted VGap absorber below was
            # removed for the same reason: it would eat the height the
            # Tree needs.
            ui.VGroup({"Spacing": 4, "Weight": 1}, [
                ui.VGap(6),
                # Two-column block (user instruction of 2026-12-13):
                # block buttons on the left — «Выбрать всё» for now,
                # more buttons will join this column — and the timeline
                # checkboxes on the right. The left column keeps its
                # natural width (Weight 0); the right one absorbs the
                # extra width (Weight 1). The wide column gap (24) is
                # the user's request for more air between the columns.
                # The row fills the section's height (Weight 1) so the
                # right column and its Tree get the stretch chain.
                ui.HGroup({"Spacing": 24, "Weight": 1}, [
                    # Spacing 12 gives the air between the two buttons;
                    # the fixed VGap above the first button adds the top
                    # air (user request of 2026-12-13) — Weight 0 keeps
                    # the spacer from stretching, MinimumSize its height.
                    # The column carries no spacing of its own (user
                    # instruction of 2026-12-14): every gap is an
                    # explicit empty-Label spacer — 8 px between the
                    # block buttons, 24 px at the group breaks, 4 px
                    # inside the color/flag groups (checkbox and its
                    # selection row) and between the two color groups.
                    # The minimum height pins the column to the row:
                    # the HGroup centers a child at its size-hint
                    # height, and a column shorter than the row
                    # floated mid-row (2026-12-14 screenshot); with
                    # the floor the column fills the row and the
                    # trailing weighted VGap absorbs the leftover.
                    # The column's air comes from nested VGroup
                    # Spacings only (user instruction of 2026-12-14):
                    # 8 px inside the button pair, 4 px inside each
                    # color/flag pair, 24 px at the group breaks from
                    # this group's own Spacing. The empty-Label
                    # spacers are gone: in a stretched column they
                    # competed with the trailing weighted VGap for the
                    # leftover space and rendered as uniform ~25 px
                    # gaps (2026-12-14 screenshots); now the VGap is
                    # the only leftover-space candidate.
                    ui.VGroup({"Spacing": 24, "Weight": 0}, [
                        ui.VGroup({"Spacing": 8, "Weight": 0}, [
                            # Emoji checkboxes on the block buttons; the
                            # icons and the caption spacing are the user's
                            # chosen pair (user decision of 2026-12-13) —
                            # keep them as set, do not "rebalance".
                            ui.Button({
                                "ID": "SelectAllBtn",
                                "Text": "☑ Выбрать всё",
                                "Weight": 0,
                            }),
                            ui.Button({
                                "ID": "ClearAllBtn",
                                "Text": "☐     Снять всё",
                                "Weight": 0,
                            }),
                        ]),
                        ui.VGroup({"Spacing": 4, "Weight": 0}, [
                            # The clip-color checkbox with the color
                            # selection right under it — the colored
                            # preview square plus the list of the 16 clip
                            # colors — the to_clip_name.py pattern
                            # stacked vertically (user instruction of
                            # 2026-12-13). The color controls are always
                            # visible: the checkbox is the feature flag
                            # for the clip coloring, not a visibility
                            # gate.
                            ui.CheckBox({
                                "ID": "ColorClipsCheck",
                                "Text": "Изменить цвет клипов",
                                "Checked": False,
                                "Weight": 0,
                            }),
                            ui.HGroup({"Spacing": 8, "Weight": 0}, [
                                ui.Label({
                                    "ID": "Label_color",
                                    "Text": "█",
                                    "Weight": 0,
                                }),
                                ui.ComboBox({"ID": "ColorCombo", "Weight": 0}),
                            ]),
                        ]),
                        ui.VGroup({"Spacing": 4, "Weight": 0}, [
                            # The flag row (user instruction of
                            # 2026-12-14): checkbox with the caption, then
                            # the enlarged tinted flag glyph and the flag
                            # palette combo; at run time the shots that
                            # have a matte get the flag color.
                            ui.CheckBox({
                                "ID": "FlagMaskCheck",
                                "Text": "Установить флаг (шот с маской)",
                                "Weight": 0,
                            }),
                            ui.HGroup({"Spacing": 8, "Weight": 0}, [
                                ui.Label({
                                    "ID": "FlagMaskIcon",
                                    "Text": (
                                        f"<font color='{FLAG_COLOR_HEX['Fuchsia']}' "
                                        "size='5'>⚑</font>"
                                    ),
                                    "Weight": 0,
                                }),
                                ui.ComboBox({"ID": "FlagMaskCombo", "Weight": 0}),
                            ]),
                            # The clear-flags checkbox (user
                            # instruction of 2026-12-14): sits under
                            # the flag row and is visible only while
                            # the flag checkbox is on.
                            ui.CheckBox({
                                "ID": "ClearOldFlagsCheck",
                                "Text": "Очистить старые флаги",
                                "Weight": 0,
                                "Visible": False,
                            }),
                        ]),
                        # Saves this project's checkbox, color, and
                        # checked timelines next to the scripts (user
                        # instruction of 2026-12-13); the window
                        # re-applies them at startup. A dirty check:
                        # disabled while the state matches the loaded
                        # baseline — settings just read have nothing
                        # to store.
                        ui.Button({
                            "ID": "SaveForProjectBtn",
                            "Text": "Сохранить для этого проекта",
                            "Enabled": False,
                            "Weight": 0,
                        }),
                        ui.VGap({"Weight": 1}),
                    ]),
                    # Vertical divider between the columns (user
                    # instruction of 2026-12-13): the native VLine
                    # pattern of UIREFERENCE — a Label with FrameStyle 5
                    # between inline items of an HGroup.
                    ui.Label({"Weight": 0, "FrameStyle": 5}),
                    # The right column is the scroll list only: the
                    # «Таймлайны проекта» caption moved above the
                    # section, pinned to the right edge (user
                    # instruction of 2026-12-13), and the column keeps
                    # a single child so the leftover column height
                    # falls below the list instead of splitting into
                    # the empty bands of earlier attempts.
                    ui.VGroup({"Spacing": 4, "Weight": 1}, [
                        # The timeline list: a checkable Tree scrolls
                        # natively (user instruction of 2026-12-13).
                        # The Tree's own Minimum/MaximumSize and a
                        # fixed-height wrapper both failed in live
                        # checks (2026-12-13 screenshots), so the
                        # wrapper carries the stretch (Weight 1) and
                        # the Tree fills it — no size constraints
                        # anywhere in this chain.
                        ui.VGroup({"Spacing": 0, "Weight": 1}, [
                            ui.Tree({
                                "ID": "TimelineTree",
                                "ColumnCount": 1,
                                "HeaderHidden": True,
                                "RootIsDecorated": False,
                                "SelectionMode": "NoSelection",
                                "Events": {
                                    "ItemChanged": True,
                                    "ItemClicked": True,
                                },
                                "Weight": 1,
                            }),
                        ]),
                        # The wrapper is the column's only child
                        # (user instruction of 2026-12-13): with a
                        # single child the leftover column height
                        # falls below the list instead of splitting
                        # into the empty bands seen with two children.
                    ]),
                ]),
                ui.VGap(4),
                make_label(
                    ui,
                    "Источник: выбранные клипы; если ничего не выбрано — "
                    "клипы текущего бина.",
                ),
                # Air between the source hint and the action row (user
                # request of 2026-12-13): the empty-Label spacer pattern
                # that proved itself in the button column.
                ui.Label({
                    "Weight": 0,
                    "MinimumSize": [0, 16],
                    "MaximumSize": [1000, 16],
                }),
                ui.HGroup([
                    # Right-aligned action row (user instruction of
                    # 2026-12-13): the leading weighted HGap pushes the
                    # buttons to the right edge. The "Закрыть" button
                    # is removed entirely; the window still closes from
                    # the title bar.
                    ui.HGap({"Weight": 1}),
                    ui.Button({
                        "ID": "AddTracksBtn",
                        "Text": "Добавить треки",
                        "Enabled": False,
                    }),
                    # The action buttons start disabled;
                    # update_action_buttons_state enables them once at
                    # least one timeline is checked.
                    ui.Button({
                        "ID": "RunBtn",
                        "Text": "Выполнить расстановку",
                        "Enabled": False,
                    }),
                ]),
            ]),
            # The weighted VGap absorber after the action row: without
            # it the leftover window height stretches every unweighted
            # child (the giant buttons of the 2026-12-13 tall-window
            # screenshot); with it the source hint and the buttons stay
            # pinned under the section and the empty band sits here,
            # above the status divider. The section keeps Weight 1 so
            # the timeline Tree still grows with the window.
            ui.VGap({"Weight": 1}),
            # Divider above the status bar — always present (the skill's
            # layout rule, user instruction of 2026-12-13).
            ui.Label({"Weight": 0, "FrameStyle": 4}),
            # Status bar: the dynamic message on the left, the author
            # credit with the script version pinned on the right (same
            # redesign as add_shots_masks.py); the weighted HGap keeps
            # the credit at the far end at any window width.
            ui.HGroup([
                ui.HGap(4),
                ui.Label({
                    "ID": "Status",
                    "Text": StatusColor.WARNING.wrap(
                        "Отметьте один таймлайн"
                    ),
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

    items = win.GetItems()
    # The baseline for the save button's dirty check (user
    # instruction of 2026-12-13): the state loaded at startup, or
    # None until the init section sets it.
    baseline_state = None

    # Fill the Tree: one checkable row per timeline, alphabetical;
    # the parallel lists map row indexes to the Timeline objects and
    # their names (the row text and the records use the same raw
    # name).
    timeline_tree = items["TimelineTree"]
    timeline_row_timelines = []
    timeline_row_names = []
    for _sort_key, timeline, display_name in timeline_entries:
        row = timeline_tree.NewItem()
        row.Text[0] = display_name
        row.CheckState[0] = "Unchecked"
        if timeline.GetName() == current_name:
            # The current timeline's row carries the same INFO blue as
            # the caption (user instruction of 2026-12-13); TextColor
            # wants an RGB component dict, a hex string stayed
            # invisible in a live check.
            row.TextColor[0] = status_color_rgb(StatusColor.INFO)
        timeline_tree.AddTopLevelItem(row)
        timeline_row_timelines.append(timeline)
        timeline_row_names.append(timeline.GetName())

    def set_status(text: str, color) -> None:
        """Show one message in the bottom status label.

        A Label keeps the width measured for its previous text, so the
        layout is recalculated after every change (the add_shots_masks.py
        lesson of 2026-12-13). Text longer than MAX_STATUS_CHARS is
        truncated with an ellipsis and the full text goes to the console:
        an unbounded status label once made the window jump wider for
        good (same bug, same fix as in add_shots_masks.py).
        """
        if len(text) > MAX_STATUS_CHARS:
            print(text)
            text = text[:MAX_STATUS_CHARS - 1] + "…"
        items["Status"].Text = color.wrap(text)
        win.RecalcLayout()

    def repaint_element(element) -> None:
        """Force an element's visual update while the event loop is blocked.

        The placement runs inside the run handler, so queued repaints do
        not happen until it returns; Repaint forces an immediate one.
        Not every build's elements expose it, and a failure here must
        never break the run, so any error is ignored.

        Args:
            element: the window element to repaint.

        Returns:
            None.
        """
        try:
            element.Repaint()
        except Exception:
            pass

    def checked_timelines() -> list:
        """Return the Timeline objects whose Tree row is checked.

        The check state is read from the Tree rows on demand, so the
        run and the save button always see the current selection —
        scrolled-out rows included.
        """
        checked = []
        for row_index in range(timeline_tree.TopLevelItemCount()):
            row = timeline_tree.TopLevelItem(row_index)
            if row.CheckState[0] == "Checked":
                checked.append(timeline_row_timelines[row_index])
        return checked

    def update_action_buttons_state() -> None:
        """Enable the action buttons once there is something to do.

        The add-tracks and run buttons need a checked timeline. The
        save button is a dirty check (user instruction of 2026-12-13):
        enabled only while the window state differs from the baseline —
        settings just read or just saved have nothing to store.
        """
        has_checked_timeline = bool(checked_timelines())
        items["AddTracksBtn"].Enabled = has_checked_timeline
        items["RunBtn"].Enabled = has_checked_timeline
        items["SaveForProjectBtn"].Enabled = (
            current_settings_state() != baseline_state
        )

    def set_buttons_during_run(running: bool) -> None:
        """Disable the buttons while the placement runs.

        Clicks made during the blocked run would be queued until it
        finishes; disabled buttons drop those queued clicks. The
        Repaint calls apply the visual state immediately.

        Args:
            running: True while the placement runs, False when it is over.

        Returns:
            None.
        """
        for button_id in (
            "AddTracksBtn", "RunBtn", "SelectAllBtn", "ClearAllBtn",
            "SaveForProjectBtn",
        ):
            items[button_id].Enabled = not running
            repaint_element(items[button_id])

    def on_tree_row_changed(ev) -> None:
        """Re-evaluate the buttons after a Tree row changes.

        The checked state lives in the Tree rows, so a check toggle
        (ItemChanged) or a plain row click re-reads it and keeps the
        action and save buttons in sync (user instruction of
        2026-12-13 Tree list).
        """
        update_action_buttons_state()

    def on_color_check_clicked(ev) -> None:
        """Re-evaluate the save button after the color checkbox changes."""
        update_action_buttons_state()

    def set_all_timelines_checked(checked: bool) -> None:
        """Check or uncheck every timeline Tree row at once.

        The two block buttons in the left column share this: «Выбрать
        всё» passes True, «Снять всё» passes False (user instruction of
        2026-12-13; the short name is the antonym pair of «Выбрать всё»).
        Checking or unchecking changes nothing by itself — the action
        buttons re-evaluate through update_action_buttons_state as usual.
        """
        check_state = "Checked" if checked else "Unchecked"
        for row_index in range(timeline_tree.TopLevelItemCount()):
            timeline_tree.TopLevelItem(row_index).CheckState[0] = check_state
        update_action_buttons_state()

    def on_select_all_clicked(ev) -> None:
        """Check every timeline Tree row at once."""
        set_all_timelines_checked(True)

    def on_clear_all_clicked(ev) -> None:
        """Uncheck every timeline Tree row at once."""
        set_all_timelines_checked(False)

    def selected_clip_color():
        """Return the combo's selected color name, or None."""
        selected_index = items["ColorCombo"].CurrentIndex
        if 0 <= selected_index < len(CLIP_COLORS):
            return CLIP_COLORS[selected_index]
        return None

    def selected_flag_color():
        """Return the flag combo's selected color name, or None."""
        selected_index = items["FlagMaskCombo"].CurrentIndex
        if 0 <= selected_index < len(FLAG_COLORS):
            return FLAG_COLORS[selected_index]
        return None

    def tint_flag_icon() -> None:
        """Tint the flag glyph to the flag combo's selection."""
        selected_index = items["FlagMaskCombo"].CurrentIndex
        if 0 <= selected_index < len(FLAG_COLORS):
            hex_color = FLAG_COLOR_HEX[FLAG_COLORS[selected_index]]
            items["FlagMaskIcon"].Text = (
                f"<font color='{hex_color}' size='5'>⚑</font>"
            )

    def on_flag_color_changed(ev) -> None:
        """Re-tint the flag glyph and re-evaluate the save button.

        A flag color change is unsaved state, so the dirty check wakes
        up with it (user instruction of 2026-12-14).
        """
        tint_flag_icon()
        update_action_buttons_state()

    def on_flag_check_clicked(ev) -> None:
        """Re-evaluate the save button after the flag checkbox changes.

        The clear-flags checkbox is visible only while the flag
        checkbox is on (user instruction of 2026-12-14).
        """
        items["ClearOldFlagsCheck"].Visible = items["FlagMaskCheck"].Checked
        update_action_buttons_state()

    def on_clear_flags_check_clicked(ev) -> None:
        """Re-evaluate the save button after the clear-flags checkbox."""
        update_action_buttons_state()

    def current_settings_state() -> tuple:
        """Return the window's saveable state as a comparable tuple.

        The tuple is the save button's dirty-check currency: equal to
        the baseline (the state loaded at startup or stored by the
        last save) means there is nothing to store.
        """
        return (
            bool(items["ColorClipsCheck"].Checked),
            selected_clip_color(),
            bool(items["FlagMaskCheck"].Checked),
            selected_flag_color(),
            bool(items["ClearOldFlagsCheck"].Checked),
            tuple(sorted(
                timeline.GetName() for timeline in checked_timelines()
            )),
        )

    def on_save_for_project_clicked(ev) -> None:
        """Store this project's window state next to the scripts.

        The record holds the clip-color checkbox, the selected color,
        the flag checkbox, the selected flag color, the clear-old-flags
        checkbox, and the checked timeline names; only the current project's
        record is touched, the others stay as they are (user
        instruction of 2026-12-13, flag fields 2026-12-14). The file is JSON next to the
        scripts, one record per project. A successful save moves the
        baseline to the stored state, so the button falls back to
        disabled — there is nothing left to store.
        """
        nonlocal baseline_state
        if project is None:
            set_status("Ошибка. В Resolve не открыт проект.", StatusColor.ERROR)
            return
        record = {
            "color_check": bool(items["ColorClipsCheck"].Checked),
            "color": selected_clip_color(),
            # The flag fields (user instruction of 2026-12-14); old
            # records written before them simply lack the keys, and the
            # startup reader falls back to the defaults via .get.
            "flag_check": bool(items["FlagMaskCheck"].Checked),
            "flag": selected_flag_color(),
            "clear_old_flags": bool(items["ClearOldFlagsCheck"].Checked),
            "timelines": [
                timeline.GetName() for timeline in checked_timelines()
            ],
        }
        if save_project_settings(project.GetName(), record):
            baseline_state = current_settings_state()
            update_action_buttons_state()
            set_status("Настройки проекта сохранены", StatusColor.SUCCESS)
            print(
                f"Сохранено: {project_settings_path()} "
                f"(проект '{project.GetName()}')."
            )
        else:
            set_status("Ошибка сохранения настроек", StatusColor.ERROR)

    def update_color_preview() -> None:
        """Recolor the preview square to the selected clip color.

        The label is just the colored rectangle — no wording, no color
        name: the combo carries the name alone (user instructions of
        2026-12-13).
        """
        selected_index = items["ColorCombo"].CurrentIndex
        if 0 <= selected_index < len(CLIP_COLORS):
            hex_color = COLOR_CLIP.get(CLIP_COLORS[selected_index], "#FFFFFF")
            # The square marker takes the color of the selected clip.
            items["Label_color"].Text = f"<font color='{hex_color}'>█</font>"

    def on_color_changed(ev) -> None:
        """Recolor the preview and re-evaluate the save button.

        A color change is unsaved state, so the dirty check wakes up
        with it (user instruction of 2026-12-13).
        """
        update_color_preview()
        update_action_buttons_state()

    def on_add_tracks_clicked(ev) -> None:
        """Add an empty top video track on every checked timeline."""
        timelines = checked_timelines()
        if not timelines:
            set_status("Отметьте один таймлайн", StatusColor.WARNING)
            return
        added_names, failed_names = add_top_video_tracks(timelines)
        if added_names and not failed_names:
            set_status(
                "Добавлен верхний трек: "
                + ", ".join(f"'{name}'" for name in added_names),
                StatusColor.SUCCESS,
            )
        else:
            status_parts = []
            if added_names:
                status_parts.append(
                    "добавлен: " + ", ".join(f"'{name}'" for name in added_names)
                )
            if failed_names:
                status_parts.append(
                    "ОШИБКА добавления: "
                    + ", ".join(f"'{name}'" for name in failed_names)
                )
            set_status("; ".join(status_parts), StatusColor.WARNING)
        if added_names:
            print(
                "Добавлен верхний трек: "
                + ", ".join(f"'{name}'" for name in added_names)
            )
        if failed_names:
            print(
                "ОШИБКА добавления трека: "
                + ", ".join(f"'{name}'" for name in failed_names)
            )

    def on_close(ev) -> None:
        """Close the console (when open) and leave the run loop.

        Bound to the title-bar Close (the in-window «Закрыть» button is
        removed, user instruction of 2026-12-13): the script opened the
        console, so closing the window closes it too. ShowConsole
        toggles the console, so it is called only while the console is
        visible.
        """
        if fusion.IsConsoleShowing():
            fusion.ShowConsole()
        disp.ExitLoop()

    def on_run_clicked(ev) -> None:
        """Run the placement for the checked timelines; report the outcome."""
        timelines = checked_timelines()
        if not timelines:
            set_status("Отметьте один таймлайн", StatusColor.WARNING)
            return
        source_clips, source_description = resolve_source_clips(media_pool)
        if not source_clips:
            set_status(f"Источник пуст: {source_description}", StatusColor.ERROR)
            return
        # The clip-color flag and selection, read once at the start of
        # the run (user instruction of 2026-12-13): None when the
        # checkbox is off — the run then places without coloring.
        clip_color = (
            selected_clip_color() if items["ColorClipsCheck"].Checked else None
        )
        # The flag row, read the same way (user instruction of
        # 2026-12-14): None when the checkbox is off.
        flag_color = (
            selected_flag_color() if items["FlagMaskCheck"].Checked else None
        )
        # Short message: long ones are truncated to MAX_STATUS_CHARS
        # anyway, and the console carries the progress.
        set_status("Выполняется расстановка...", StatusColor.INFO)
        repaint_element(items["Status"])
        # Make sure the console with the run progress is visible before
        # the event loop blocks for the synchronous placement.
        if not fusion.IsConsoleShowing():
            fusion.ShowConsole()
        set_buttons_during_run(True)
        try:
            summary = run_placement(
                resolve, source_clips, source_description, timelines,
                clip_color, flag_color,
                bool(items["ClearOldFlagsCheck"].Checked),
            )
            set_status(f"Готово. {summary}", StatusColor.SUCCESS)
        except PlaceShotsRunError as error:
            set_status(f"Остановлено. {error}", StatusColor.ERROR)
            print(f"ОШИБКА: {error}")
        finally:
            set_buttons_during_run(False)
            # set_buttons_during_run restores the buttons enabled; the
            # save button goes back to its "something to store" rule.
            update_action_buttons_state()

    win.On["Main_window"].Close = on_close
    win.On.AddTracksBtn.Clicked = on_add_tracks_clicked
    win.On.RunBtn.Clicked = on_run_clicked
    win.On.SelectAllBtn.Clicked = on_select_all_clicked
    win.On.ClearAllBtn.Clicked = on_clear_all_clicked
    win.On.SaveForProjectBtn.Clicked = on_save_for_project_clicked
    win.On.ColorClipsCheck.Clicked = on_color_check_clicked
    win.On.FlagMaskCheck.Clicked = on_flag_check_clicked
    win.On.ClearOldFlagsCheck.Clicked = on_clear_flags_check_clicked
    win.On.ColorCombo.CurrentIndexChanged = on_color_changed
    win.On["FlagMaskCombo"].CurrentIndexChanged = on_flag_color_changed
    # The Tree's row events, bound at window level like every other
    # handler in this script (the documented win.On[id].Event form).
    win.On["TimelineTree"].ItemChanged = on_tree_row_changed
    win.On["TimelineTree"].ItemClicked = on_tree_row_changed

    # Fill the color list; the controls are always visible — the
    # checkbox is the feature flag, not a visibility gate. The preview
    # starts coloured to match the combo's initial selection.
    items["ColorCombo"].AddItems(CLIP_COLORS)
    # Defaults for a project without saved settings (user instruction
    # of 2026-12-14): clip color Green, flag Fuchsia; a saved record,
    # when it exists, overwrites both below.
    items["ColorCombo"].CurrentIndex = CLIP_COLORS.index("Green")
    # The flag row: fill the palette, start at Fuchsia, tint the glyph.
    items["FlagMaskCombo"].AddItems(FLAG_COLORS)
    items["FlagMaskCombo"].CurrentIndex = FLAG_COLORS.index("Fuchsia")
    tint_flag_icon()
    update_color_preview()

    # Apply the stored per-project state when there is one (user
    # instruction of 2026-12-13): the checkbox, the color selection,
    # and the checked timelines of this project.
    if project is not None:
        record = load_project_settings(project.GetName())
        if record:
            items["ColorClipsCheck"].Checked = bool(
                record.get("color_check", False)
            )
            color_name = record.get("color")
            if color_name in CLIP_COLORS:
                items["ColorCombo"].CurrentIndex = CLIP_COLORS.index(color_name)
            update_color_preview()
            # The flag fields are new (user instruction of
            # 2026-12-14): records written before them lack the keys,
            # so .get falls back to "off" and the combo keeps its
            # default — old settings stay readable.
            items["FlagMaskCheck"].Checked = bool(
                record.get("flag_check", False)
            )
            flag_name = record.get("flag")
            if flag_name in FLAG_COLORS:
                items["FlagMaskCombo"].CurrentIndex = FLAG_COLORS.index(
                    flag_name
                )
            tint_flag_icon()
            # The clear-flags checkbox is new (user instruction of
            # 2026-12-14): old records lack the key and .get falls
            # back to off; its visibility follows the flag checkbox.
            items["ClearOldFlagsCheck"].Checked = bool(
                record.get("clear_old_flags", False)
            )
            items["ClearOldFlagsCheck"].Visible = bool(
                record.get("flag_check", False)
            )
            saved_timelines = record.get("timelines", [])
            for row_index, timeline_name in enumerate(timeline_row_names):
                if timeline_name in saved_timelines:
                    timeline_tree.TopLevelItem(row_index).CheckState[0] = (
                        "Checked"
                    )

    # The baseline is the state as applied: with settings read (or the
    # empty default) the window matches it and the save button stays
    # disabled — there is nothing to store until the user changes
    # something (user instruction of 2026-12-13).
    baseline_state = current_settings_state()

    update_action_buttons_state()

    # Settings with checked timelines are applied: the initial warning
    # must not stay on screen (user instruction of 2026-12-14).
    if checked_timelines():
        set_status("", StatusColor.INFO)

    win.Show()
    # Show the console when it is closed: it is where the run progress
    # streams. ShowConsole toggles, so only call it while hidden.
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
        "Workspace → Scripts → Utility → place_shots."
    )