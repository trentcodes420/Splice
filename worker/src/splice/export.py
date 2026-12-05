"""Timeline export: Premiere-compatible FCP XML (xmeml) and OTIO-style JSON.

Built 2026-12-03. Before this module Splice exported nothing but rendered
media (docs/PREMIERE_COMPATIBILITY.md: "FCP XML / OTIO — Not implemented").

Honesty limits, matching that doc:
- xmeml carries the video and audio clip structure (file, in/out, timeline
  placement), sequence settings, and markers. Effects, zooms and transforms
  are recorded in each clipitem's <filter> only as a Splice metadata comment
  where noted in metadata; they are NOT claimed to be editable in Premiere.
- Captions are not carried by xmeml (no standard caption track); they are
  included in the OTIO-style JSON as a caption track.
- The OTIO output follows the OpenTimelineIO schema shapes
  (Timeline.1 / Stack.1 / Track.1 / Clip.1 / RationalTime.1) as plain JSON;
  it does not depend on the `opentimelineio` package. Whether the real OTIO
  library or Premiere opens either file is unproven until tried on the Mac.
"""
from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from pathlib import Path
from urllib.parse import quote

FORMATS = {"premiere-xml", "otio-json"}


def export_timeline(timeline: dict, media_by_id: dict, dest: Path, fmt: str) -> dict:
    if fmt not in FORMATS:
        raise ValueError(f"unknown export format {fmt}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    if fmt == "premiere-xml":
        dest.write_text(to_xmeml(timeline, media_by_id), encoding="utf-8")
    else:
        dest.write_text(json.dumps(to_otio(timeline, media_by_id), indent=2), encoding="utf-8")
    if dest.stat().st_size <= 0:
        raise RuntimeError("export file is empty")
    return {"path": str(dest), "format": fmt, "bytes": dest.stat().st_size}


def _frames(ms: int, timeline: dict) -> int:
    num = int(timeline.get("fps_num") or 25)
    den = int(timeline.get("fps_den") or 1)
    return int(round(int(ms) * num / (1000 * den)))


def _rate(parent: ET.Element, timeline: dict) -> None:
    rate = ET.SubElement(parent, "rate")
    num = int(timeline.get("fps_num") or 25)
    den = int(timeline.get("fps_den") or 1)
    timebase = num // den if den and num % den == 0 else num
    ET.SubElement(rate, "timebase").text = str(timebase)
    ET.SubElement(rate, "ntsc").text = "FALSE"


def _file_element(clip: dict, media_by_id: dict, timeline: dict, seen: set) -> tuple[str, ET.Element | None]:
    media_id = clip.get("media_id")
    media = media_by_id.get(media_id) or {}
    file_id = f"file-{media_id}"
    if media_id in seen:
        return file_id, None
    seen.add(media_id)
    element = ET.Element("file", {"id": file_id})
    path = str(media.get("path") or "")
    ET.SubElement(element, "name").text = Path(path).name if path else str(media_id)
    ET.SubElement(element, "pathurl").text = "file://localhost" + quote(path)
    probe = media.get("probe") or {}
    duration_ms = int(probe.get("duration_ms") or (int(clip["source_out_ms"]) if "source_out_ms" in clip else 0))
    ET.SubElement(element, "duration").text = str(_frames(duration_ms, timeline))
    _rate(element, timeline)
    media_el = ET.SubElement(element, "media")
    if probe.get("video_codec"):
        video = ET.SubElement(media_el, "video")
        chars = ET.SubElement(video, "samplecharacteristics")
        ET.SubElement(chars, "width").text = str(int(probe.get("width") or timeline["width"]))
        ET.SubElement(chars, "height").text = str(int(probe.get("height") or timeline["height"]))
    if probe.get("audio_codec"):
        audio = ET.SubElement(media_el, "audio")
        ET.SubElement(audio, "channelcount").text = "2"
    return file_id, element


def to_xmeml(timeline: dict, media_by_id: dict) -> str:
    sequence = ET.Element("sequence", {"id": "splice-sequence"})
    ET.SubElement(sequence, "name").text = "Splice Timeline"
    duration = max(
        (_frames(int(clip["timeline_out_ms"]), timeline)
         for track in timeline["tracks"] if track["kind"] == "video"
         for clip in track["clips"]),
        default=0,
    )
    ET.SubElement(sequence, "duration").text = str(duration)
    _rate(sequence, timeline)
    media_el = ET.SubElement(sequence, "media")
    seen_files: set = set()
    file_elements: dict[str, ET.Element] = {}

    def clipitem(clip: dict, track_kind: str, index: int) -> ET.Element:
        item = ET.Element("clipitem", {"id": f"{track_kind}-{index}"})
        ET.SubElement(item, "name").text = str(clip.get("id"))
        ET.SubElement(item, "duration").text = str(_frames(int(clip["timeline_out_ms"]) - int(clip["timeline_in_ms"]), timeline))
        _rate(item, timeline)
        ET.SubElement(item, "start").text = str(_frames(int(clip["timeline_in_ms"]), timeline))
        ET.SubElement(item, "end").text = str(_frames(int(clip["timeline_out_ms"]), timeline))
        if "source_in_ms" in clip:
            ET.SubElement(item, "in").text = str(_frames(int(clip["source_in_ms"]), timeline))
            ET.SubElement(item, "out").text = str(_frames(int(clip["source_out_ms"]), timeline))
        if clip.get("media_id"):
            file_id, element = _file_element(clip, media_by_id, timeline, seen_files)
            if element is not None:
                file_elements[file_id] = element
                item.append(element)
            else:
                ET.SubElement(item, "file", {"id": file_id})
        effects = clip.get("effects") or []
        if effects:
            ET.SubElement(item, "comments").text = "splice-effects: " + ",".join(str(e.get("type")) for e in effects)
        return item

    video_el = ET.SubElement(media_el, "video")
    format_el = ET.SubElement(video_el, "format")
    chars = ET.SubElement(format_el, "samplecharacteristics")
    ET.SubElement(chars, "width").text = str(int(timeline["sequence"]["width"]))
    ET.SubElement(chars, "height").text = str(int(timeline["sequence"]["height"]))
    ET.SubElement(chars, "pixelaspectratio").text = "square"
    _rate(chars, timeline)
    for track in timeline["tracks"]:
        if track["kind"] != "video" or track.get("hidden"):
            continue
        track_el = ET.SubElement(video_el, "track")
        for index, clip in enumerate(sorted(track["clips"], key=lambda c: int(c["timeline_in_ms"]))):
            track_el.append(clipitem(clip, "vclip", index))
    audio_el = ET.SubElement(media_el, "audio")
    for track in timeline["tracks"]:
        if track["kind"] != "audio" or track.get("mute"):
            continue
        track_el = ET.SubElement(audio_el, "track")
        for index, clip in enumerate(sorted(track["clips"], key=lambda c: int(c["timeline_in_ms"]))):
            if clip.get("media_id") is None and not clip.get("asset_path"):
                continue
            track_el.append(clipitem(clip, "aclip", index))
    for marker in timeline.get("markers") or []:
        marker_el = ET.SubElement(sequence, "marker")
        ET.SubElement(marker_el, "comment").text = str(marker.get("comment") or "")
        ET.SubElement(marker_el, "name").text = str(marker.get("comment") or "marker")
        ET.SubElement(marker_el, "in").text = str(_frames(int(marker["at_ms"]), timeline))
        ET.SubElement(marker_el, "out").text = str(_frames(int(marker["at_ms"]), timeline))
    root = ET.Element("xmeml", {"version": "5"})
    root.append(sequence)
    ET.indent(root, space=" ")
    return '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE xmeml>\n' + ET.tostring(root, encoding="unicode") + "\n"


def _rational_time(ms: int, timeline: dict) -> dict:
    num = int(timeline.get("fps_num") or 25)
    den = int(timeline.get("fps_den") or 1)
    return {"OTIO_SCHEMA": "RationalTime.1", "value": _frames(ms, timeline), "rate": num / den}


def _time_range(start_ms: int, duration_ms: int, timeline: dict) -> dict:
    return {
        "OTIO_SCHEMA": "TimeRange.1",
        "start_time": _rational_time(start_ms, timeline),
        "duration": _rational_time(duration_ms, timeline),
    }


def to_otio(timeline: dict, media_by_id: dict) -> dict:
    tracks = []
    for track in timeline["tracks"]:
        children = []
        for clip in sorted(track["clips"], key=lambda c: int(c["timeline_in_ms"])):
            duration = int(clip["timeline_out_ms"]) - int(clip["timeline_in_ms"])
            child = {
                "OTIO_SCHEMA": "Clip.1",
                "name": str(clip.get("id")),
                "source_range": _time_range(int(clip.get("source_in_ms") or 0), int(clip.get("source_out_ms") or duration) - int(clip.get("source_in_ms") or 0), timeline)
                if "source_in_ms" in clip else _time_range(0, duration, timeline),
                "metadata": {
                    "splice": {
                        "clip_id": clip.get("id"),
                        "timeline_in_ms": int(clip["timeline_in_ms"]),
                        "timeline_out_ms": int(clip["timeline_out_ms"]),
                        "effects": clip.get("effects") or [],
                        "text": clip.get("text"),
                    }
                },
            }
            if clip.get("media_id"):
                media = media_by_id.get(clip["media_id"]) or {}
                child["media_reference"] = {
                    "OTIO_SCHEMA": "ExternalReference.1",
                    "target_url": str(media.get("path") or ""),
                    "available_range": _time_range(0, int((media.get("probe") or {}).get("duration_ms") or duration), timeline),
                }
            children.append(child)
        tracks.append(
            {
                "OTIO_SCHEMA": "Track.1",
                "name": track["name"],
                "kind": {"video": "Video", "audio": "Audio", "captions": "Video"}.get(track["kind"], "Video"),
                "children": children,
                "metadata": {"splice": {"track_id": track["id"], "source_kind": track["kind"], "locked": bool(track.get("locked"))}},
            }
        )
    return {
        "OTIO_SCHEMA": "Timeline.1",
        "name": "Splice Timeline",
        "tracks": {"OTIO_SCHEMA": "Stack.1", "children": tracks},
        "markers": [
            {
                "OTIO_SCHEMA": "Marker.1",
                "comment": str(marker.get("comment") or ""),
                "marked_range": _time_range(int(marker["at_ms"]), 0, timeline),
            }
            for marker in timeline.get("markers") or []
        ],
        "metadata": {
            "splice": {
                "revision": timeline.get("revision"),
                "width": timeline["sequence"]["width"],
                "height": timeline["sequence"]["height"],
                "note": "OTIO-shaped JSON written by Splice without the opentimelineio package; effects are metadata, not editable operations.",
            }
        },
    }
