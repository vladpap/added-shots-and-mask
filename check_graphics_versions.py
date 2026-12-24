"""Check graphics delivery versions against the checked reel timelines.

Menu script (Workspace > Scripts > Utility) of the added-shots-and-mask
family: it audits one media pool bin — the delivery bin the user picks
in the window — against the project timelines the user checks, and
reports every shot where the bin holds a newer version than the
timeline carries, so an outdated reel can be spotted before the next
placement run.

The check (agreed with the user on 2026-12-24):
- the source is resolved at run time (user instruction of 2026-12-24,
  the place_shots.py selection-first pattern): the clips selected in
  the media pool win — exactly those shots are checked; with no
  selection, the bin with the graphics is the source — the currently
  open bin, swept recursively through its sub-bins (the recursive
  sweep decision of 2026-12-24); the window's source line shows the
  blue label «Бин с графикой: » with the white bin name(s) (cut to
  one line with an ellipsis), or the blue phrase «Выбраны шоты в
  количестве N штук» when shots are selected (user instruction of
  2026-12-24);
- a clip carries a version when its name ends with the _vNNN suffix
  (two to four digits, case-insensitive — the same family as
  place_shots.py); the bracketed frame counters, the comp marker and
  the time-of-day suffix are stripped in place_shots' order before the
  match, so every delivery form reduces to its number; several
  versions of one shot in the bin compare with their highest;
- the timelines are checked with the place_shots window pattern: one
  checkable Tree row per project timeline;
- a timeline item matches a bin clip by the shot base name
  (match_key, case-folded — the place_shots.py matching of
  2026-12-14); the timeline side of the comparison is the HIGHEST
  version its items of that base carry;
- a shot is reported per timeline when the bin version is higher than
  the timeline's, with the timeline's track and timecode; a timeline
  with nothing to report gets no section at all — the timelines that
  are fine are listed on one final «всё ОК» line after the report
  (user instruction of 2026-12-24); the shots found on no checked
  timeline get their own section (user decision of 2026-12-24);
  clips and items without a version suffix are skipped and counted in
  the summary (user decision of 2026-12-24);
- the run is read-only: no clip, item, or timeline is modified, and
  no timeline is switched — the item lists are read straight from
  every checked Timeline object.

The report goes to the console in plain text (the Resolve console does
not render ANSI colors — the place_shots.py finding of 2026-12-08);
the window's status line carries the short summary.

Run from Workspace > Scripts > Utility after restarting Resolve; the
window is one narrow column (user instruction of 2026-12-24): the
source caption, the timeline checkbox list, the «Выбрать всё» /
«Снять всё» button pair on one line under the list, the check hint,
and the run button that activates once at least one timeline is
checked. The Fusion console is shown at startup and re-checked before
the run; the window Close closes the console and the window.
"""

import html
import re
from datetime import datetime
from enum import Enum

# Clip naming: "name_v007.[1001-1056].exr". The bracketed frame counters
# and the trailing version suffix are dropped to get the shot base name;
# the version may carry two to four digits and the frame counters are
# not important (user statements of 2026-12-08). The suffix is matched
# case-insensitively: comp deliveries carry uppercase "_V0001" inside
# hash-comp clip names (user delivery of 2026-12-24). The digits are a
# capture group here: the check compares and reports the number, while
# the suffix text as written in the name goes to the report.
VERSION_SUFFIX_PATTERN = re.compile(r"_v(\d+)$", re.IGNORECASE)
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

# The console report is headed by this rule line (the place_shots.py
# report pattern); the check itself writes to the console only — the
# user asked for a console report (user instruction of 2026-12-24).
REPORT_RULE = "=" * 80

# Script version shown in the status bar credit ("by Vladimir Papin ·
# vX.Y.Z"). Bump it on every change that should be visible to the
# users of the window.
SCRIPT_VERSION = "1.4.2"

# Status messages longer than this are truncated with an ellipsis in the
# window and printed in full to the console (the add_shots_masks.py fix
# of 2026-12-13). The value is below place_shots.py's 50 so the status
# row does not set a wider floor for the narrow window (user request
# of 2026-12-24).
MAX_STATUS_CHARS = 40

# The source line shows the bin name(s) or the shot count; names longer
# than this leave one line with a trailing ellipsis (user instruction
# of 2026-12-24).
SOURCE_NAMES_MAX_CHARS = 24

# The logo PNG as raw base64. assets/logo.b64 in the project is the
# source of truth; the data is embedded because menu-run scripts have no
# __file__ to locate side-car assets with (verified 2026-12-12: NameError
# in Resolve).
LOGO_B64 = (
        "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"
    "z+dv9bcNn7/T3+65v9tHannnXpZLdTXLO1e0vPM7Pf3b7Xs/e892r73S+R9eg37eT6vX5d37f9Jzbl+XpdeP79"
    "v4f6XXsPG9pc8t/9+m79vinCf6/bN/97s7NwqLBsQ+UZMMUi7iaC9UmOX0Jz//jxQeAAAAAilZKo1R+ZOf/wdK"
    "DgAAAIGULMMqJ/3qv/43Sg4AAACBlCxfVTnpT/8LAgkAAACBlC47d7HJAG05AAAAAIEECtkjAAAABFLqDCgCAA"
    "AABBJ8ys5L/zNAGwAAAIEEayx/8UcUAgAAAAIJAAAAAIEEAAAAgEACAAAAQCABAAAAIJCgKXpf/hkKAQAAAIGU"
    "NItdT/i1v/QXKTUAAAAEUtLcUAQAAAAIJKjJF79FBgkAAACBlDY7Z5B6X355ewAAAAACKVV+rHISWSQAAAAEUs"
    "rMqpzEQG0AAAAEUsrMq5xEBgkAAMCeLyiCduj1evPlcilT/fd2Oe/Xf+dvhp/9579//Mvxv8x6FtxXv/8H496v"
    "/6wfeuVCXXu9/Xn54f/+9H//j8kf/et/9Pqhz937e39w3vvZl4PPPqv3+eetXn85f3P8f//7v/hQH1/+1X/24o"
    "sv//zo9j2bPuf252VY//uv/vh/ThfzFxc51+s/fPr7L/7sb/y5kRTIUot6eXv0Pvws/yy10PQt4Xf//T/ef+hz"
    "R3/hbw9+5+u/dn73mR/P+/ja+/Afq//78Y//383f/bf/9LiJ+7r6W//gKtxvVJsMN+z/m3+138h3//Zfv9rue3"
    "ulS+iF33v7h8//0/tfLnK2x9e/9zeuysbSWzOS3nLt9+L4w//1i8k/+ec/v9fP/J3nvzUoXs6JggAPUAiky2U1"
    "TjMvt35b5Va856rC5w7XPuOg4vW945lYXlcpuC0+d1jhY68avK/G76ntMi0YZW6Lwzb8jLUtQnPQxdYu31c877"
    "vMy23o/PqqZvdE+A0yDkiSTR3gFhpnhp/h/gGBlIvjGkgWBcflE+k+rSGSXmRcrwe4BFcNsQMVrdgjAAKp80Aq"
    "QXRe8fRRjmWmDjsGx1VV/ObslF/gFVrxM9NQYWujnO1RM7l9rAcQSLZMCSZJCsPXFc+TbrbsgpJmRIe4A3d+5m"
    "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"
)


class CheckVersionsRunError(Exception):
    """Raised for a fatal condition that stops a version-check run.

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


def logo_data_uri() -> str:
    """Return the embedded logo as an HTML <img> data URI fragment.

    The window's logo is a read-only TextEdit showing this data URI —
    the edl_to_clip_name.py / place_shots.py pattern.

    Returns:
        The "data:image/png;base64,..." URI string.
    """
    return f"data:image/png;base64,{LOGO_B64}"


def truncate_display_text(text: str, max_chars: int) -> str:
    """Cut display text to a character budget with a trailing ellipsis.

    The source line of the narrow window must stay on one line (user
    instruction of 2026-12-24), so a long bin-name list is shortened.

    Args:
        text: the text to fit.
        max_chars: the total length budget, ellipsis included.

    Returns:
        The original text when it fits, otherwise a shortened copy
        with a trailing ellipsis.
    """
    if len(text) <= max_chars:
        return text
    return text[: max_chars - 1].rstrip() + "…"


def format_shot_count(count: int) -> str:
    """Return the Russian «N штука/штуки/штук» phrase for a count.

    Args:
        count: the number of selected shots.

    Returns:
        The number with its correctly inflected noun.
    """
    last_digits = count % 100
    if 11 <= last_digits <= 14:
        word = "штук"
    elif last_digits % 10 == 1:
        word = "штука"
    elif 2 <= last_digits % 10 <= 4:
        word = "штуки"
    else:
        word = "штук"
    return f"{count} {word}"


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
    comparison, so both sides always reduce to the same base form
    (the place_shots.py function of 2026-12-14).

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

    Args:
        clip_name: a pool clip name or a timeline item name.

    Returns:
        The case-folded base name.
    """
    return extract_base_name(clip_name).casefold()


def extract_version(clip_name: str):
    """Return the trailing version of a clip or timeline item name.

    The version is the digits of the trailing _vNNN suffix (two to four
    digits, case-insensitive — the same family as place_shots.py's
    VERSION_SUFFIX_PATTERN). The bracketed frame counters, the comp
    marker and the time-of-day suffix are stripped in the same order
    as extract_base_name, so every delivery form reduces to its number.

    Args:
        clip_name: a pool clip name or a timeline item name.

    Returns:
        (version, suffix): the version number as an int and the matched
        suffix text exactly as written in the name ("_v008", "_V0001"),
        or (None, None) when the name carries no version suffix.
    """
    stripped = RANGE_AND_EXTENSION_PATTERN.sub("", clip_name)
    comp_stripped = COMP_MARKER_PATTERN.sub("", stripped)
    candidates = (
        stripped,
        comp_stripped,
        TIME_SUFFIX_PATTERN.sub("", comp_stripped),
    )
    for candidate in candidates:
        match = VERSION_SUFFIX_PATTERN.search(candidate)
        if match is not None:
            return int(match.group(1)), match.group(0)
    return None, None


def collect_bin_clips(folder, folder_path):
    """Return (clip, clip_folder_path) pairs for a bin and its sub-bins.

    Walks the bin and every sub-bin below it (the recursive sweep is
    the user decision of 2026-12-24) and collects the clips of every
    folder with that folder's display path, so the report can say
    where a clip came from. The walk is iterative — a deep bin tree
    cannot exhaust the call stack.

    Args:
        folder: the MediaFolder the sweep starts at.
        folder_path: that folder's display path, e.g. "Master/Delivery".

    Returns:
        The list of (MediaPoolItem, path) pairs.
    """
    collected = []
    pending = [(folder, folder_path)]
    while pending:
        current_folder, current_path = pending.pop()
        for clip in current_folder.GetClipList() or []:
            collected.append((clip, current_path))
        for subfolder in current_folder.GetSubFolderList() or []:
            pending.append((subfolder, f"{current_path}/{subfolder.GetName()}"))
    return collected


def resolve_source_bins(media_pool):
    """Return the selected bin or bins of the media pool.

    Resolve 20's public API exposes only the currently open bin
    (GetCurrentFolder); the optional GetSelectedFolders call covers
    builds that provide it, returning one Folder per selected bin.
    The rest of the script treats the result as a list, so a
    multi-bin selection reported by the API becomes a comma-separated
    source with no further change (user instruction of 2026-12-24).

    Args:
        media_pool: the project's media pool.

    Returns:
        The list of selected Folder objects; empty when no bin is open.
    """
    selected_folders_getter = getattr(media_pool, "GetSelectedFolders", None)
    if callable(selected_folders_getter):
        try:
            selected_folders = selected_folders_getter()
        except Exception:
            # The Resolve API proxy answers unknown attributes with None
            # rather than an exception on some builds; a failed optional
            # probe must fall back to the open bin, never break the label.
            selected_folders = None
        if selected_folders:
            return list(selected_folders)
    current_bin = media_pool.GetCurrentFolder()
    return [current_bin] if current_bin is not None else []


def resolve_source_clips(media_pool):
    """Return the source clips and a description of where they came from.

    Selected shots win (the place_shots.py pattern of 2026-12-08,
    confirmed by the user on 2026-12-24): when clips are selected in
    the media pool, exactly those shots are the source. With no
    selection, the selected bin or bins with the graphics are the
    source, each swept recursively through its sub-bins (the recursive
    sweep decision of 2026-12-24).

    Args:
        media_pool: the project's media pool.

    Returns:
        (source_pairs, description): the source as (MediaPoolItem,
        path) pairs — the path is "" for selected clips, since the
        selection carries no bin of its own — and a short Russian
        description of the source for the report header. The list is
        empty when neither selection nor bin provides clips.
    """
    selected_clips = media_pool.GetSelectedClips()
    if selected_clips:
        selected_pairs = [(clip, "") for clip in selected_clips]
        return selected_pairs, "выбранные шоты"
    source_bins = resolve_source_bins(media_pool)
    if not source_bins:
        return [], "бин не выбран"
    bin_pairs = []
    for source_bin in source_bins:
        bin_pairs.extend(
            collect_bin_clips(source_bin, source_bin.GetName())
        )
    if len(source_bins) == 1:
        bin_names = f"бин «{source_bins[0].GetName()}»"
        empty_description = f"{bin_names} пуст"
    else:
        bin_names = "бины " + ", ".join(
            f"«{folder.GetName()}»" for folder in source_bins
        )
        empty_description = f"{bin_names} пусты"
    if not bin_pairs:
        return [], empty_description
    return bin_pairs, f"{bin_names}, рекурсивно с подбинами"


def build_source_label_html(media_pool):
    """Return the window's source line HTML for the current pool state.

    The source line has two states (user instruction of 2026-12-24):
    - selected shots: the blue phrase «Выбраны шоты в количестве » with
      the white count «N» and the blue noun «штук»;
    - no shot selection: the blue label «Бин с графикой: » followed by
      the white name(s) of the selected bin(s), comma-separated, cut to
      SOURCE_NAMES_MAX_CHARS with a trailing ellipsis.

    Args:
        media_pool: the project's media pool, or None when no project
            is open.

    Returns:
        The Label HTML string.
    """
    if media_pool is None:
        return StatusColor.INFO.wrap("Бин с графикой: ") + "не выбран"
    selected_clips = media_pool.GetSelectedClips()
    if selected_clips:
        count_text = format_shot_count(len(selected_clips))
        count_number, _separator, count_noun = count_text.partition(" ")
        return (
            StatusColor.INFO.wrap("Выбраны шоты в количестве ")
            + f"<font color='#FFFFFF'>{count_number}</font>"
            + StatusColor.INFO.wrap(f" {count_noun}")
        )
    source_bins = resolve_source_bins(media_pool)
    if not source_bins:
        names = "не выбран"
    else:
        names = truncate_display_text(
            ", ".join(folder.GetName() for folder in source_bins),
            SOURCE_NAMES_MAX_CHARS,
        )
    return (
        StatusColor.INFO.wrap("Бин с графикой: ")
        + f"<font color='#FFFFFF'>{html.escape(names)}</font>"
    )


def list_bin_versions(bin_clips):
    """Group the bin clips by shot base and keep the highest version.

    Args:
        bin_clips: the (clip, path) pairs from collect_bin_clips.

    Returns:
        (entries, versionless_clip_count): entries is one dict per
        shot base that has a version — {"clip_name", "version",
        "suffix", "base_key"} of the highest-version clip of that
        base (several deliveries of one shot compare with their
        newest); versionless_clip_count counts the clips without a
        version suffix, which the check skips and the summary reports
        (user decision of 2026-12-24).
    """
    best_by_base = {}
    versionless_clip_count = 0
    for clip, _clip_path in bin_clips:
        clip_name = clip.GetName()
        version, suffix = extract_version(clip_name)
        if version is None:
            versionless_clip_count += 1
            continue
        base_key = match_key(clip_name)
        current = best_by_base.get(base_key)
        if current is None or version > current["version"]:
            best_by_base[base_key] = {
                "clip_name": clip_name,
                "version": version,
                "suffix": suffix,
                "base_key": base_key,
            }
    return list(best_by_base.values()), versionless_clip_count


def index_timeline_versions(timeline):
    """Map every timeline item base key to its highest version and place.

    Scans all video tracks (the place_shots.py indexing of 2026-12-08).
    A base whose items carry versions gets the highest version and the
    item that carries it; items without a version suffix never win the
    comparison but are counted, so the summary can report them (user
    decision of 2026-12-24).

    Args:
        timeline: the Timeline object to index.

    Returns:
        {base_key: {"max_version": int | None, "suffix": str | None,
        "item_name": str | None, "track": int | None,
        "start_frame": int | None, "versionless_items": int}}.
    """
    index = {}
    for track in range(1, timeline.GetTrackCount("video") + 1):
        for item in timeline.GetItemListInTrack("video", track) or []:
            item_name = item.GetName()
            base_key = match_key(item_name)
            version, suffix = extract_version(item_name)
            entry = index.get(base_key)
            if entry is None:
                entry = {
                    "max_version": None,
                    "suffix": None,
                    "item_name": None,
                    "track": None,
                    "start_frame": None,
                    "versionless_items": 0,
                }
                index[base_key] = entry
            if version is None:
                entry["versionless_items"] += 1
            elif entry["max_version"] is None or version > entry["max_version"]:
                entry["max_version"] = version
                entry["suffix"] = suffix
                entry["item_name"] = item_name
                entry["track"] = track
                entry["start_frame"] = item.GetStart(False)
    return index


def compare_versions(entries, timeline_indexes):
    """Compare the bin shots against every checked timeline.

    A base found on at least one checked timeline is never "not
    found"; the absence of a shot on one timeline while another
    checked timeline carries it is not reported — a reel holds only
    its own shots, and the user's "not on the timelines at all"
    section (user decision of 2026-12-24) is about the global case.

    Args:
        entries: the bin side from list_bin_versions (one dict per
            shot base that has a version).
        timeline_indexes: the checked timelines as (timeline, name,
            index) triples, index from index_timeline_versions, in
            the order the window shows them.

    Returns:
        The result dict:
        {"higher_by_timeline": [(timeline_name, [(entry,
        timeline_entry, timeline), ...]), ...] — one section per
        checked timeline, in check order;
        "not_found": [entry, ...] — bases on no checked timeline;
        "compared": int — pairs where both sides carry a version;
        "ok_count": int — of those, the pairs where the timeline is
        not lower than the bin;
        "timeline_versionless": int — pairs where the timeline item
        exists but carries no version, so no comparison was possible.
    """
    found_base_keys = set()
    for _timeline, _name, index in timeline_indexes:
        found_base_keys.update(index.keys())
    not_found = [
        entry for entry in entries if entry["base_key"] not in found_base_keys
    ]

    higher_by_timeline = []
    compared_count = 0
    ok_count = 0
    timeline_versionless = 0
    for timeline, timeline_name, index in timeline_indexes:
        higher_rows = []
        for entry in entries:
            timeline_entry = index.get(entry["base_key"])
            if timeline_entry is None:
                # Not on this timeline; the global section covers the
                # "nowhere at all" case.
                continue
            if timeline_entry["max_version"] is None:
                timeline_versionless += 1
                continue
            compared_count += 1
            if entry["version"] > timeline_entry["max_version"]:
                higher_rows.append((entry, timeline_entry, timeline))
            else:
                ok_count += 1
        higher_by_timeline.append((timeline_name, higher_rows))

    return {
        "higher_by_timeline": higher_by_timeline,
        "not_found": not_found,
        "compared": compared_count,
        "ok_count": ok_count,
        "timeline_versionless": timeline_versionless,
    }


def frame_to_timecode(timeline, frame: int) -> str:
    """Return the timecode string for a frame position on a timeline.

    Computes from the timeline's start timecode and start frame with
    the timeline frame rate; exact for integer rates such as the 24 fps
    of the current project (verified 2026-12-08), output non-drop
    "HH:MM:SS:FF". A drop-frame start timecode is parsed leniently (the
    semicolon is ignored), which drifts a few frames over long
    durations (the place_shots.py function of 2026-12-08).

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


def print_version_report(
    project_name: str, source_description: str, source_clip_total: int,
    versioned_clip_total: int, versionless_clip_count: int,
    entries: list, result: dict,
) -> int:
    """Print the full version-check report to the console.

    Plain text only — the Resolve console does not render ANSI colors
    (the place_shots.py finding of 2026-12-08). The report carries one
    section per checked timeline whose bin version is higher
    somewhere (each row with the timeline's track and timecode), the
    shots found on no checked timeline, and the summary counts. A
    timeline with nothing to report gets no section (user instruction
    of 2026-12-24): the fine timelines are listed on one final
    «всё ОК» line after the report, which is skipped when every
    checked timeline had a finding.

    Args:
        project_name: the Resolve project the check ran in.
        source_description: where the source clips came from, from
            resolve_source_clips («выбранные шоты» or the bin
            description).
        source_clip_total: clips collected from the source.
        versioned_clip_total: clips whose name carries a version.
        versionless_clip_count: clips without a version suffix.
        entries: the bin side from list_bin_versions.
        result: the compare_versions result dict.

    Returns:
        The total number of "bin version higher" rows across all
        checked timelines, for the status summary.
    """
    timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(REPORT_RULE)
    print(f"Проверка версий графики · проект «{project_name}» · {timestamp}")
    print(
        f"Источник: {source_description} — клипов: {source_clip_total} "
        f"(с версией: {versioned_clip_total}, "
        f"без версии: {versionless_clip_count}); "
        f"уникальных шотов с версией: {len(entries)}"
    )
    print(REPORT_RULE)

    # Only the timelines with a finding get a section; the fine ones
    # are collected for the single «всё ОК» line at the very end
    # (user instruction of 2026-12-24).
    ok_timeline_names = []
    for timeline_name, higher_rows in result["higher_by_timeline"]:
        if not higher_rows:
            ok_timeline_names.append(timeline_name)
            continue
        print(
            f"\nТаймлайн «{timeline_name}»: в бине версия выше — "
            f"{len(higher_rows)}"
        )
        for entry, timeline_entry, timeline in higher_rows:
            timecode = frame_to_timecode(
                timeline, timeline_entry["start_frame"]
            )
            print(
                f"  {entry['clip_name']} — бин {entry['suffix']} > "
                f"таймлайн {timeline_entry['suffix']} "
                f"(V{timeline_entry['track']}, {timecode}, "
                f"«{timeline_entry['item_name']}»)"
            )

    not_found = result["not_found"]
    print(
        "\nШоты, отсутствующие на всех отмеченных таймлайнах: "
        f"{len(not_found)}"
    )
    if not not_found:
        print("  Все шоты бина найдены на таймлайнах.")
    for entry in not_found:
        print(f"  {entry['clip_name']} — {entry['suffix']}")

    higher_total = sum(
        len(rows) for _name, rows in result["higher_by_timeline"]
    )
    print(
        f"\nИтог: сверено пар «шот × таймлайн»: {result['compared']} — "
        f"в бине версия выше: {higher_total}, версия не ниже: "
        f"{result['ok_count']}."
    )
    print(
        f"Не найдено на отмеченных таймлайнах: {len(not_found)}; "
        f"элементов таймлайна без версии: "
        f"{result['timeline_versionless']}; "
        f"клипов бина без версии: {versionless_clip_count}."
    )
    # The final line (user instruction of 2026-12-24): the timelines
    # whose sections never appeared, listed once as «всё ОК»; the
    # line is skipped when every checked timeline had a finding.
    if ok_timeline_names:
        print(
            "Остальные таймлайны — всё ОК: "
            + ", ".join(f"«{name}»" for name in ok_timeline_names)
            + "."
        )
    return higher_total


def run_version_check(resolve, timelines: list) -> str:
    """Run the whole version check; print the report; return a summary.

    Checks the fatal preconditions, resolves the source (the selected
    shots, or the current bin with the graphics), indexes every
    checked timeline, compares, prints the console report, and
    returns the short Russian summary for the window status line.

    Args:
        resolve: the Resolve application object (the injected global).
        timelines: the checked Timeline objects (non-empty).

    Returns:
        A short Russian summary string for the status line.

    Raises:
        CheckVersionsRunError: on a fatal precondition — including an
            empty source, when neither the selection nor the bin
            provides clips.
    """
    project = resolve.GetProjectManager().GetCurrentProject()
    if project is None:
        raise CheckVersionsRunError("В Resolve не открыт проект.")
    media_pool = project.GetMediaPool()
    if media_pool is None:
        raise CheckVersionsRunError("У проекта нет media pool.")
    if not timelines:
        raise CheckVersionsRunError("Не отмечен ни один таймлайн.")

    source_pairs, source_description = resolve_source_clips(media_pool)
    if not source_pairs:
        raise CheckVersionsRunError(f"Источник пуст: {source_description}")
    entries, versionless_clip_count = list_bin_versions(source_pairs)
    versioned_clip_total = len(source_pairs) - versionless_clip_count

    timeline_indexes = [
        (timeline, timeline.GetName(), index_timeline_versions(timeline))
        for timeline in timelines
    ]
    result = compare_versions(entries, timeline_indexes)
    higher_total = print_version_report(
        project.GetName(), source_description, len(source_pairs),
        versioned_clip_total, versionless_clip_count, entries, result,
    )
    return (
        f"Выше: {higher_total}; "
        f"нет: {len(result['not_found'])}; "
        f"пар: {result['compared']}"
    )


def make_label(ui, text: str, color=None, label_id: str = None, **extra_properties):
    """Build a window Label, optionally wrapped in a status color.

    Args:
        ui: the fusion.UIManager object.
        text: the label text (HTML when color is given).
        color: a StatusColor member, or None for plain text.
        label_id: element ID to bind events to, or None.
        extra_properties: additional Label attributes, e.g. WordWrap=True.

    Returns:
        The constructed Label element.
    """
    label_text = color.wrap(text) if color is not None else text
    properties = {"Text": label_text, "Weight": 0}
    if label_id is not None:
        properties["ID"] = label_id
    properties.update(extra_properties)
    return ui.Label(properties)


def build_window() -> None:
    """Build and run the version-check window; blocks until the window closes.

    The window is one narrow column (user instruction of 2026-12-24):
    the source line — blue «Бин с графикой: » with the white bin
    name(s), or the blue selected-shots phrase — refreshed on the
    window's timeline-row and block-button clicks and before each
    run (the place_shots.py selection-first source pattern) — above
    the project timeline
    checkbox list in alphabetical order (the current one is tinted
    the caption blue); under the list, the «Выбрать всё» / «Снять
    всё» pair on one line; then the two-line check hint and the run
    button, which activates once at least one timeline is checked.
    The labels are left-aligned (user instruction of 2026-12-24).
    The timeline list is the only stretchable element, so it fills
    the window height instead of leaving a blank absorber below the
    run button (user instruction of 2026-12-24). The run is read-only
    and its report streams to the Fusion console. The console is
    shown at startup and re-checked before the run; the window Close
    closes the console and the window. The status bar carries the
    short summary on the left and the "by Vladimir Papin ·
    v<SCRIPT_VERSION>" credit on the right.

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
    # timelines in the order they are shown (the place_shots.py
    # pattern of 2026-12-08).
    timeline_entries = []
    if project is not None:
        for index in range(1, project.GetTimelineCount() + 1):
            timeline = project.GetTimelineByIndex(index)
            timeline_entries.append(
                (timeline.GetName().lower(), timeline, timeline.GetName())
            )
        timeline_entries.sort(key=lambda entry: entry[0])

    # The source line starts with the pool state at window build time;
    # it is refreshed on the window's own clicks (timeline rows, block
    # buttons) and before every run, so switching between selected
    # shots and the open bin while the window is up is shown without a
    # restart (user instruction of 2026-12-24). The window-level
    # FocusIn event is deliberately NOT enabled: adding an Events map to
    # the Window replaced its default Close handler and the window
    # stopped closing (reported by the user on 2026-12-24).
    initial_source_label = build_source_label_html(media_pool)

    win = disp.AddWindow({
        "ID": "CgvWindow",
        "WindowTitle": "Проверка версий графики",
        # One narrow column (user instruction of 2026-12-24): the
        # width drops from the place_shots 510 to 400. MinimumSize
        # (300) lets the column shrink further: the hint is two short
        # lines and the source names are cut, so no long label sets a
        # wider floor, and the status summary is kept short
        # (MAX_STATUS_CHARS).
        "Geometry": [420, 200, 400, 450],
        "MinimumSize": [300, 340],
        # Pins the width: a RecalcLayout re-fits the window to the
        # layout's width, and the status label's measured width would
        # otherwise stretch it (the add_shots_masks.py fix of
        # 2026-12-13, the place_shots.py value of 2026-12-13).
        "MaximumSize": [430, 1000],
    }, [
        ui.VGroup({"Spacing": 8}, [
            # Logo: read-only TextEdit with an HTML <img> data URI —
            # the place_shots.py pattern; the PNG itself is embedded as
            # base64 (LOGO_B64 above). The divider below separates the
            # logo header from the form.
            ui.TextEdit({
                "ID": "CgvLogo",
                "HTML": '<p align="right"><img src="%s" width="111" '
                        'height="64"></p>' % logo_data_uri(),
                "ReadOnly": True,
                "FrameStyle": 0,
                "MaximumSize": [1000, 74],
                "MinimumSize": [150, 74],
                "Weight": 0,
            }),
            ui.Label({"Weight": 0, "FrameStyle": 4}),
            # The source line (replaces the «Бин поставки» combo of
            # v1.0–1.1, user instruction of 2026-12-24): blue label
            # part plus white bin names, or the blue selected-shots
            # phrase; aligned left (user instruction of 2026-12-24).
            ui.HGroup({"Weight": 0}, [
                make_label(
                    ui, initial_source_label,
                    label_id="CgvSourceLabel",
                ),
                ui.HGap({"Weight": 1}),
            ]),
            # The timeline section is the only flexible child of the
            # column (Weight 1): the Tree absorbs every spare pixel,
            # so the list grows with the window instead of a blank
            # absorber below the run button (user instruction of
            # 2026-12-24). The Tree element ignores Minimum/MaximumSize
            # in this build (two live checks of 2026-12-13), so the
            # height comes from the layout stretch chain instead (the
            # place_shots.py finding).
            ui.VGroup({"Spacing": 4, "Weight": 1}, [
                # One column (user instruction of 2026-12-24): the
                # «Таймлайны проекта» caption aligned left above the
                # list.
                ui.HGroup({"Weight": 0}, [
                    make_label(
                        ui, "Таймлайны проекта",
                        color=StatusColor.INFO,
                    ),
                    ui.HGap({"Weight": 1}),
                ]),
                # The timeline list: a checkable Tree scrolls natively
                # (user instruction of 2026-12-13); the wrapper carries
                # the stretch and the Tree fills it — no size
                # constraints anywhere in this chain.
                ui.VGroup({"Spacing": 0, "Weight": 1}, [
                    ui.Tree({
                        "ID": "CgvTimelineTree",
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
            ]),
            # The block button pair on one line under the list
            # (user instruction of 2026-12-24), left-aligned with the
            # labels (user instruction of 2026-12-24); the 8 px inside
            # the pair is the family convention (user instruction of
            # 2026-12-14). The emoji icons are the user's chosen pair
            # (user decision of 2026-12-13) — keep them as set.
            ui.HGroup({"Spacing": 8, "Weight": 0}, [
                ui.Button({
                    "ID": "CgvSelectAllBtn",
                    "Text": "☑ Выбрать всё",
                    "Weight": 0,
                }),
                ui.Button({
                    "ID": "CgvClearAllBtn",
                    "Text": "☐     Снять всё",
                    "Weight": 0,
                }),
                ui.HGap({"Weight": 1}),
            ]),
            # The check hint in two short lines: a single wrapped
            # Label clipped its second line in this build (live check
            # of 2026-12-24), so each line is its own Label and the
            # block carries no stretch of its own.
            ui.VGroup({"Spacing": 0, "Weight": 0}, [
                make_label(
                    ui, "Сверка: версия шота в источнике",
                ),
                make_label(
                    ui,
                    "против самой свежей версии на таймлайне.",
                ),
            ]),
            # Left-aligned action row (user instruction of 2026-12-24):
            # the trailing weighted HGap takes the remaining width and
            # Weight 0 keeps the row at the button's own height.
            ui.HGroup({"Weight": 0}, [
                ui.Button({
                    "ID": "CgvRunBtn",
                    "Text": "Проверить версии",
                    "Enabled": False,
                }),
                ui.HGap({"Weight": 1}),
            ]),
            # Divider above the status bar — always present (the skill's
            # layout rule, user instruction of 2026-12-13).
            ui.Label({"Weight": 0, "FrameStyle": 4}),
            # Status bar: the dynamic message on the left, the author
            # credit with the script version pinned on the right.
            ui.HGroup([
                ui.HGap(4),
                ui.Label({
                    "ID": "CgvStatus",
                    "Text": StatusColor.WARNING.wrap(
                        "Выберите тайм-линию"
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

    # Fill the timeline Tree: one checkable row per timeline,
    # alphabetical; the parallel lists map row indexes to the Timeline
    # objects and their names.
    timeline_tree = items["CgvTimelineTree"]
    timeline_row_timelines = []
    timeline_row_names = []
    for _sort_key, timeline, display_name in timeline_entries:
        row = timeline_tree.NewItem()
        row.Text[0] = display_name
        row.CheckState[0] = "Unchecked"
        if timeline.GetName() == current_name:
            # The current timeline's row carries the same INFO blue as
            # the caption (the place_shots.py pattern of 2026-12-13);
            # TextColor wants an RGB component dict.
            row.TextColor[0] = status_color_rgb(StatusColor.INFO)
        timeline_tree.AddTopLevelItem(row)
        timeline_row_timelines.append(timeline)
        timeline_row_names.append(timeline.GetName())

    def set_status(text: str, color) -> None:
        """Show one message in the bottom status label.

        A Label keeps the width measured for its previous text, so the
        layout is recalculated after every change (the add_shots_masks.py
        lesson of 2026-12-13). Text longer than MAX_STATUS_CHARS is
        truncated with an ellipsis and the full text goes to the
        console.
        """
        if len(text) > MAX_STATUS_CHARS:
            print(text)
            text = text[:MAX_STATUS_CHARS - 1] + "…"
        items["CgvStatus"].Text = color.wrap(text)
        win.RecalcLayout()

    def refresh_source_label() -> None:
        """Re-read the media pool selection and update the source line.

        The media pool selection can change while the window is open,
        so the line is refreshed on the window's own clicks (timeline
        rows, block buttons) and before each run (user instruction of
        2026-12-24).
        """
        items["CgvSourceLabel"].Text = build_source_label_html(media_pool)
        win.RecalcLayout()

    def repaint_element(element) -> None:
        """Force an element's visual update while the event loop is blocked.

        The check runs inside the run handler, so queued repaints do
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
        run always sees the current selection — scrolled-out rows
        included.
        """
        checked = []
        for row_index in range(timeline_tree.TopLevelItemCount()):
            row = timeline_tree.TopLevelItem(row_index)
            if row.CheckState[0] == "Checked":
                checked.append(timeline_row_timelines[row_index])
        return checked

    def update_action_buttons_state() -> None:
        """Enable the run button once there is something to do.

        The run needs a checked timeline; the source is resolved at
        run time (the selected shots, or the current bin with the
        graphics), so no window control gates it further — the
        place_shots.py pattern.
        """
        items["CgvRunBtn"].Enabled = bool(checked_timelines())

    def set_buttons_during_run(running: bool) -> None:
        """Disable the buttons while the check runs.

        Clicks made during the blocked run would be queued until it
        finishes; disabled buttons drop those queued clicks. The
        Repaint calls apply the visual state immediately.

        Args:
            running: True while the check runs, False when it is over.

        Returns:
            None.
        """
        for button_id in ("CgvRunBtn", "CgvSelectAllBtn", "CgvClearAllBtn"):
            items[button_id].Enabled = not running
            repaint_element(items[button_id])

    def on_tree_row_changed(ev) -> None:
        """Re-evaluate the run button and source line after a row click."""
        refresh_source_label()
        update_action_buttons_state()

    def set_all_timelines_checked(checked: bool) -> None:
        """Check or uncheck every timeline Tree row at once.

        The two block buttons in the left column share this: «Выбрать
        всё» passes True, «Снять всё» passes False (the place_shots.py
        pattern of 2026-12-13).
        """
        check_state = "Checked" if checked else "Unchecked"
        for row_index in range(timeline_tree.TopLevelItemCount()):
            timeline_tree.TopLevelItem(row_index).CheckState[0] = check_state
        refresh_source_label()
        update_action_buttons_state()

    def on_select_all_clicked(ev) -> None:
        """Check every timeline Tree row at once."""
        set_all_timelines_checked(True)

    def on_clear_all_clicked(ev) -> None:
        """Uncheck every timeline Tree row at once."""
        set_all_timelines_checked(False)

    def on_close(ev) -> None:
        """Close the console (when open) and leave the run loop.

        Bound to the title-bar Close: the script opened the console, so
        closing the window closes it too. ShowConsole toggles the
        console, so it is called only while the console is visible.
        """
        if fusion.IsConsoleShowing():
            fusion.ShowConsole()
        disp.ExitLoop()

    def on_run_clicked(ev) -> None:
        """Run the version check; report the outcome in the status line.

        The full report streams to the Fusion console, which is made
        visible before the event loop blocks for the synchronous run.
        """
        timelines = checked_timelines()
        if not timelines:
            set_status("Выберите тайм-линию", StatusColor.WARNING)
            return
        refresh_source_label()
        set_status("Проверка версий...", StatusColor.INFO)
        repaint_element(items["CgvStatus"])
        if not fusion.IsConsoleShowing():
            fusion.ShowConsole()
        set_buttons_during_run(True)
        try:
            summary = run_version_check(resolve, timelines)
            set_status(f"Готово. {summary}", StatusColor.SUCCESS)
        except CheckVersionsRunError as error:
            set_status(f"Остановлено. {error}", StatusColor.ERROR)
            print(f"ОШИБКА: {error}")
        finally:
            set_buttons_during_run(False)
            update_action_buttons_state()

    win.On["CgvWindow"].Close = on_close
    win.On.CgvRunBtn.Clicked = on_run_clicked
    win.On.CgvSelectAllBtn.Clicked = on_select_all_clicked
    win.On.CgvClearAllBtn.Clicked = on_clear_all_clicked
    # The Tree's row events, bound at window level like every other
    # handler in this script (the documented win.On[id].Event form).
    win.On["CgvTimelineTree"].ItemChanged = on_tree_row_changed
    win.On["CgvTimelineTree"].ItemClicked = on_tree_row_changed

    update_action_buttons_state()

    win.Show()
    # The pool selection may have changed between the build and the
    # show; refresh once and run the layout again.
    refresh_source_label()
    win.RecalcLayout()
    # Show the console when it is closed: it is where the report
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
        "Workspace → Scripts → Utility → check_graphics_versions."
    )