"""Edit maps for Splice's own renders (Phase 3B, Track A).

A rendered file's editorial joins are not reliably recoverable from
its pixels: silence removals inside continuous footage leave
near-identical frames across the join (see PHASE3_STYLE_TRANSFER.md).
So a Splice render carries its own edit map instead of asking a
future analysis to re-derive the cuts:

- a sidecar JSON next to the render (``<stem>.splice.json``) with the
  timeline's clip boundaries (source in/out and timeline in/out per
  clip), the profile used when known, and the render settings;
- basic ffmpeg metadata tags embedded in the file itself naming it a
  Splice render and pointing at the sidecar.

Reference analysis checks for the sidecar first. When one is present
and valid, pacing measurement uses the TRUE segment boundaries at
confidence 1.0 with source ``sidecar``. A missing sidecar is normal
(external references); a corrupt one is recorded and analysis falls
back to detection — the fallback is part of the record, never silent.
"""
from __future__ import annotations

import json
from pathlib import Path

KIND = "splice_edit_map"
VERSION = 1
SIDECAR_SUFFIX = ".splice.json"


def sidecar_path(render_path: Path) -> Path:
    """``preview-ab12.mp4`` -> ``preview-ab12.splice.json``."""
    render_path = Path(render_path)
    return render_path.with_name(f"{render_path.stem}{SIDECAR_SUFFIX}")


def build_edit_map(timeline: dict, preset: str | None = None, profile: dict | None = None, render_settings: dict | None = None) -> dict:
    """The edit-map document for a timeline about to be rendered.

    Segments are the timeline's own video clips, in timeline order —
    the boundaries a pacing measurement should use are the clips'
    timeline in/out points in the rendered file.
    """
    segments = []
    for track in timeline.get("tracks") or []:
        if track.get("kind") != "video" or track.get("hidden"):
            continue
        for clip in track.get("clips") or []:
            segments.append(
                {
                    "clip_id": clip.get("id"),
                    "media_id": clip.get("media_id"),
                    "source_in_ms": int(clip["source_in_ms"]),
                    "source_out_ms": int(clip["source_out_ms"]),
                    "timeline_in_ms": int(clip["timeline_in_ms"]),
                    "timeline_out_ms": int(clip["timeline_out_ms"]),
                }
            )
    segments.sort(key=lambda s: s["timeline_in_ms"])
    sequence = timeline.get("sequence") or {}
    settings = {
        "preset": preset,
        "width": int(timeline.get("width") or sequence.get("width") or 0) or None,
        "height": int(timeline.get("height") or sequence.get("height") or 0) or None,
        "fps_num": timeline.get("fps_num"),
        "fps_den": timeline.get("fps_den"),
        "target_lufs": (timeline.get("audio") or {}).get("target_lufs"),
        "timeline_revision": timeline.get("revision"),
    }
    if render_settings:
        settings.update(render_settings)
    return {
        "kind": KIND,
        "version": VERSION,
        "profile": profile,
        "render_settings": settings,
        "segments": segments,
        "duration_ms": max((s["timeline_out_ms"] for s in segments), default=0),
    }


def write_edit_map(render_path: Path, timeline: dict, preset: str | None = None, profile: dict | None = None, render_settings: dict | None = None) -> dict:
    """Write the sidecar for a finished render; returns the document
    plus where it landed."""
    document = build_edit_map(timeline, preset=preset, profile=profile, render_settings=render_settings)
    path = sidecar_path(render_path)
    path.write_text(json.dumps(document, indent=2), encoding="utf-8")
    return {**document, "sidecar_path": str(path)}


def load_edit_map(media_path: Path) -> tuple[dict | None, dict]:
    """Load the sidecar for a media file, if it has one.

    Returns ``(document, status)``. Status is one of:
    - ``present``: parsed and structurally valid;
    - ``missing``: no sidecar (the normal case for external media);
    - ``corrupt``: a sidecar exists but cannot be used — the reason
      is recorded so the detection fallback is never silent.
    """
    path = sidecar_path(media_path)
    if not path.is_file():
        return None, {"status": "missing", "path": str(path)}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return None, {"status": "corrupt", "path": str(path), "reason": f"sidecar is not valid JSON: {exc}"}
    problem = _validate(document)
    if problem:
        return None, {"status": "corrupt", "path": str(path), "reason": problem}
    return document, {"status": "present", "path": str(path)}


def segment_boundaries(document: dict) -> tuple[list[int], list[int]]:
    """(cuts_ms, shots_ms) in the rendered file's own timeline.

    Cuts are the timeline-in points of every clip after the first;
    shots are the clip durations in timeline order.
    """
    segments = sorted(document.get("segments") or [], key=lambda s: int(s["timeline_in_ms"]))
    cuts = [int(s["timeline_in_ms"]) for s in segments[1:] if int(s["timeline_in_ms"]) > 0]
    shots = [int(s["timeline_out_ms"]) - int(s["timeline_in_ms"]) for s in segments if int(s["timeline_out_ms"]) > int(s["timeline_in_ms"])]
    return cuts, shots


def _validate(document) -> str | None:
    if not isinstance(document, dict):
        return "sidecar is not a JSON object"
    if document.get("kind") != KIND:
        return f"sidecar kind is {document.get('kind')!r}, not {KIND!r}"
    segments = document.get("segments")
    if not isinstance(segments, list) or not segments:
        return "sidecar has no segments"
    for segment in segments:
        if not isinstance(segment, dict):
            return "sidecar segment is not an object"
        for key in ("source_in_ms", "source_out_ms", "timeline_in_ms", "timeline_out_ms"):
            value = segment.get(key)
            if not isinstance(value, (int, float)) or isinstance(value, bool):
                return f"sidecar segment is missing a numeric {key}"
        if int(segment["timeline_out_ms"]) <= int(segment["timeline_in_ms"]):
            return "sidecar segment has a non-positive timeline span"
    return None
