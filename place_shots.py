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
  bracketed frame counters and without the _vNNN version suffix)
  matches a timeline item; the clip lands whole on the timeline's top
  video track at the matched item's start frame;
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
startup and re-checked before the run; the close button and the window
Close both close the console and the window.
"""

import os
import re
import sys
from datetime import datetime
from enum import Enum

# Clip naming: "name_v007.[1001-1056].exr". The bracketed frame counters
# and the trailing version suffix are dropped to get the shot base name;
# the version may carry two to four digits and the frame counters are
# not important (user statements of 2026-12-08).
VERSION_SUFFIX_PATTERN = re.compile(r"_v\d+$")
# ".[1001-1056].exr" tail: dot, bracketed counters, dot, extension, end.
RANGE_AND_EXTENSION_PATTERN = re.compile(r"\.\[[^\]]*\]\.[^.]*$")

# The cumulative text report lives in the user's Documents/Scripts
# folder (user instruction of 2026-12-13, same move as
# add_shots_masks.py — the folder is created on demand by
# append_report_entry). Each entry is headed by a rule line, the header
# (project · timelines · timestamp), and another rule line.
REPORT_FILE_NAME = "place_shots_reports.txt"
REPORT_DIRECTORY = os.path.expanduser("~/Documents/Scripts")
REPORT_RULE = "=" * 80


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


def extract_base_name(clip_name: str) -> str:
    """Extract the shot base name from a clip or timeline item name.

    Clip names look like "name_v007.[1001-1056].exr": the bracketed
    frame counters and the trailing version suffix are dropped, leaving
    the base ("name"). Names without those parts return unchanged
    (plain "CIR003_0930", "Text", camera originals), so non-shot items
    never collide with shot bases by accident.

    Args:
        clip_name: a pool clip name or a timeline item name.

    Returns:
        The base name used for matching.
    """
    without_range = RANGE_AND_EXTENSION_PATTERN.sub("", clip_name)
    return VERSION_SUFFIX_PATTERN.sub("", without_range)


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
    """Map every timeline item base name to its track and start frame.

    Scans all video tracks. When a base appears on several tracks
    (version stacks share their position), the first found wins.

    Args:
        timeline: the Timeline object to index.

    Returns:
        {base_name: (track_index, start_frame)} for all video items.
    """
    bases = {}
    for track in range(1, timeline.GetTrackCount("video") + 1):
        for item in timeline.GetItemListInTrack("video", track) or []:
            base_name = extract_base_name(item.GetName())
            if base_name not in bases:
                bases[base_name] = (track, item.GetStart(False))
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
    project, media_pool, source_clips, source_description, timelines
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
                base_name = extract_base_name(clip.GetName())
                matched = bases.get(base_name)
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
    return (
        f"Передано: {len(source_clips)}; "
        f"подставлено: {placed_count}; "
        f"не подставлено: {len(not_placed_names)}"
    )


def run_placement(resolve, source_clips, source_description, timelines) -> str:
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
            project, media_pool, source_clips, source_description, timelines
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
    alphabetical order (the current one is marked), and processes the
    checked timelines in that order; the «Добавить треки» button adds
    an empty top video track on every checked timeline, and the run
    button activates once at least one timeline is checked. The source is resolved at run
    time: selected clips, or the current bin's clips. The Fusion console is shown at startup and
    re-checked before the run whenever it is closed (ShowConsole
    toggles, so it is only called while the console is hidden). The
    close button and the window Close both close the console and the
    window. The placement runs synchronously inside the run handler;
    the action buttons are disabled while it runs so queued clicks
    cannot fire after it.

    Returns:
        None.
    """
    ui = fusion.UIManager
    disp = bmd.UIDispatcher(ui)

    project = resolve.GetProjectManager().GetCurrentProject()
    media_pool = project.GetMediaPool() if project is not None else None
    current_timeline = project.GetCurrentTimeline() if project is not None else None
    current_name = current_timeline.GetName() if current_timeline is not None else None

    # One checkbox per project timeline, displayed in alphabetical order;
    # the object map keeps the same order so the run processes the
    # checked timelines in the order they are shown (user request of
    # 2026-12-08).
    timeline_objects = {}
    timeline_entries = []
    if project is not None:
        for index in range(1, project.GetTimelineCount() + 1):
            timeline = project.GetTimelineByIndex(index)
            display_name = timeline.GetName()
            if display_name == current_name:
                display_name += "  (текущий)"
            timeline_entries.append(
                (
                    timeline.GetName().lower(),
                    index,
                    timeline,
                    ui.CheckBox({"ID": f"TimelineCheck_{index}", "Text": display_name}),
                )
            )
        timeline_entries.sort(key=lambda entry: entry[0])
    timeline_rows = [entry[3] for entry in timeline_entries]
    for _sort_key, index, timeline, _checkbox in timeline_entries:
        timeline_objects[index] = timeline

    win = disp.AddWindow({
        "ID": "Main_window",
        "WindowTitle": "Расставить шоты на таймлайны",
        "Geometry": [500, 200, 680, 560],
    }, [
        ui.VGroup([
            ui.VGroup({"Spacing": 4}, [
                ui.VGap(6),
                make_label(
                    ui,
                    "Таймлайны проекта (отметить галочками)",
                    color=StatusColor.INFO,
                ),
            ] + timeline_rows + [
                ui.VGap(4),
                make_label(
                    ui,
                    "Источник: выбранные клипы; если ничего не выбрано — "
                    "клипы текущего бина.",
                ),
                ui.VGap(4),
                ui.HGroup([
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
                    ui.HGap({"Weight": 1}),
                    ui.Button({"ID": "CloseBtn", "Text": "Закрыть"}),
                ]),
            ]),
            ui.VGap({"Weight": 1}),
            make_label(
                ui,
                "Отметьте хотя бы один таймлайн",
                color=StatusColor.WARNING,
                label_id="Status",
            ),
        ]),
    ])

    items = win.GetItems()

    def set_status(text: str, color) -> None:
        """Show one message in the bottom status label."""
        items["Status"].Text = color.wrap(text)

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
        """Return the Timeline objects whose checkbox is checked."""
        checked = []
        for index, timeline in timeline_objects.items():
            checkbox = items.get(f"TimelineCheck_{index}")
            if checkbox is not None and checkbox.Checked:
                checked.append(timeline)
        return checked

    def update_action_buttons_state() -> None:
        """Enable the add-tracks and run buttons once a timeline is checked."""
        has_checked_timeline = bool(checked_timelines())
        items["AddTracksBtn"].Enabled = has_checked_timeline
        items["RunBtn"].Enabled = has_checked_timeline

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
        for button_id in ("AddTracksBtn", "RunBtn", "CloseBtn"):
            items[button_id].Enabled = not running
            repaint_element(items[button_id])

    def on_checkbox_clicked(ev) -> None:
        """Re-evaluate the action buttons after a checkbox changes."""
        update_action_buttons_state()

    def on_add_tracks_clicked(ev) -> None:
        """Add an empty top video track on every checked timeline."""
        timelines = checked_timelines()
        if not timelines:
            set_status("Отметьте хотя бы один таймлайн", StatusColor.WARNING)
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

        Bound to both the title-bar Close and the "Закрыть" button: the
        script opened the console, so closing the window closes it too.
        ShowConsole toggles the console, so it is called only while the
        console is visible.
        """
        if fusion.IsConsoleShowing():
            fusion.ShowConsole()
        disp.ExitLoop()

    def on_run_clicked(ev) -> None:
        """Run the placement for the checked timelines; report the outcome."""
        timelines = checked_timelines()
        if not timelines:
            set_status("Отметьте хотя бы один таймлайн", StatusColor.WARNING)
            return
        source_clips, source_description = resolve_source_clips(media_pool)
        if not source_clips:
            set_status(f"Источник пуст: {source_description}", StatusColor.ERROR)
            return
        set_status("Выполняется расстановка... (прогресс — в консоли)", StatusColor.INFO)
        repaint_element(items["Status"])
        # Make sure the console with the run progress is visible before
        # the event loop blocks for the synchronous placement.
        if not fusion.IsConsoleShowing():
            fusion.ShowConsole()
        set_buttons_during_run(True)
        try:
            summary = run_placement(
                resolve, source_clips, source_description, timelines
            )
            set_status(f"Готово. {summary}", StatusColor.SUCCESS)
        except PlaceShotsRunError as error:
            set_status(f"Остановлено. {error}", StatusColor.ERROR)
            print(f"ОШИБКА: {error}")
        finally:
            set_buttons_during_run(False)

    for index in timeline_objects:
        win.On[f"TimelineCheck_{index}"].Clicked = on_checkbox_clicked
    win.On["Main_window"].Close = on_close
    win.On.AddTracksBtn.Clicked = on_add_tracks_clicked
    win.On.RunBtn.Clicked = on_run_clicked
    win.On.CloseBtn.Clicked = on_close

    update_action_buttons_state()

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