from __future__ import annotations

import copy

from splice import caption_presets, text_style
from splice.planner import reframe_size, timeline_spans
from splice.util import new_id

IMPLEMENTED = {
    "RetainRange",
    "RemoveRange",
    "AddZoom",
    "AddEffect",
    "AddCaption",
    "AddSoundEffect",
    "AddMusic",
    "SetAudioGain",
    "RemoveEffect",
    "SplitClip",
    "TrimClip",
    "ReframeSubject",
    "CreateMarker",
    "SetTransform",
    "InsertClip",
    "SetTrackState",
    "UpdateCaption",
    "SplitCaption",
    "MergeCaptions",
    "MoveClip",
}
NOT_IMPLEMENTED = {"AddTransition", "AddAudioAutomation", "AddOverlay"}


def build_timeline(media: dict, decision: dict, sequence: dict | None = None) -> dict:
    probe = media["probe"]
    width = int(probe.get("width") or 1280)
    height = int(probe.get("height") or 720)
    keeps = [tuple(item) for item in decision["keep"]]
    spans = timeline_spans(keeps)
    video_clips = []
    dialogue = []
    for (start, end), (timeline_start, timeline_end) in zip(keeps, spans):
        effects = []
        for effect in list(decision["zooms"]) + list(decision["effects"]):
            if not (effect["end_ms"] <= start or effect["start_ms"] >= end):
                effects.append(copy.deepcopy(effect))
        clip_id = new_id()
        video_clips.append(
            {
                "id": clip_id,
                "media_id": media["id"],
                "source_in_ms": start,
                "source_out_ms": end,
                "timeline_in_ms": timeline_start,
                "timeline_out_ms": timeline_end,
                "effects": effects,
                "gain_db": 0.0,
            }
        )
        if probe.get("audio_codec"):
            dialogue.append(
                {
                    "id": new_id(),
                    "media_id": media["id"],
                    "role": "dialogue",
                    "source_in_ms": start,
                    "source_out_ms": end,
                    "timeline_in_ms": timeline_start,
                    "timeline_out_ms": timeline_end,
                    "gain_db": 0.0,
                    "linked_clip_id": clip_id,
                }
            )
    sounds = []
    for sound in decision["sounds"]:
        sounds.append(
            {
                "id": sound["id"],
                "media_id": None,
                "role": "sfx",
                "asset": sound["kind"],
                "source_in_ms": 0,
                "source_out_ms": sound["duration_ms"],
                "timeline_in_ms": sound["timeline_in_ms"],
                "timeline_out_ms": sound["timeline_in_ms"] + sound["duration_ms"],
                "gain_db": sound["gain_db"],
            }
        )
    markers = []
    for start, end in decision["removes"]:
        mapped = _source_marker(start, keeps, spans)
        if mapped is None:
            continue
        markers.append({"id": new_id(), "at_ms": mapped, "comment": f"Removed source {start}–{end} ms", "source_removed": [start, end]})
    return {
        "revision": 1,
        "timebase": {"num": 1, "den": 1000},
        "width": width,
        "height": height,
        "fps_num": int(probe.get("fps_num") or 25),
        "fps_den": int(probe.get("fps_den") or 1),
        "sequence": sequence
        or {"aspect": "source", "width": width, "height": height, "crop_mode": "center"},
        "tracks": [
            track("v1", "video", "Video", video_clips),
            track("a1", "audio", "Dialogue", dialogue),
            track("a2", "audio", "Sound", sounds),
            track("c1", "captions", "Captions", decision["captions"]),
        ],
        "markers": markers,
        "audio": {"target_lufs": float(decision.get("target_lufs") or -16.0)},
    }


def track(track_id: str, kind: str, name: str, clips: list) -> dict:
    return {
        "id": track_id,
        "kind": kind,
        "name": name,
        "locked": False,
        "hidden": False,
        "mute": False,
        "solo": False,
        "clips": clips,
    }


def timeline_duration_ms(document: dict) -> int:
    ends = [clip["timeline_out_ms"] for item in document["tracks"] if item["kind"] == "video" for clip in item["clips"]]
    return max(ends) if ends else 0


def validate_operation(raw: dict, duration_ms: int | None = None) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("operation must be an object")
    kind = raw.get("type")
    if kind in NOT_IMPLEMENTED:
        raise ValueError(f"{kind} is not implemented")
    if kind not in IMPLEMENTED:
        raise ValueError(f"unknown operation {kind}")
    start = int(raw.get("start_ms") or 0)
    end = int(raw.get("end_ms") or 0)
    params = dict(raw.get("params") or {})
    if kind in {"RemoveRange", "RetainRange", "AddZoom", "AddCaption", "TrimClip", "AddEffect"} and end <= start:
        raise ValueError("end_ms must be greater than start_ms")
    domain = params.get("domain", "source")
    if duration_ms is not None and kind in {"RemoveRange", "RetainRange"} and domain == "source":
        if start < 0 or end > duration_ms:
            raise ValueError("range is outside the source")
    if kind == "AddZoom":
        scale = float(params.get("scale") or raw.get("scale") or 0)
        if not 1.01 <= scale <= 2.5:
            raise ValueError("zoom scale must be between 1.01 and 2.5")
        params["scale"] = scale
    if kind == "RemoveEffect" and not params.get("effect_id"):
        raise ValueError("RemoveEffect needs params.effect_id")
    if kind == "ReframeSubject" and params.get("aspect") not in {"16:9", "9:16", "1:1", "4:5", "source"}:
        raise ValueError("unsupported aspect")
    if kind == "InsertClip" and not params.get("media_id"):
        raise ValueError("InsertClip needs params.media_id")
    if kind == "MoveClip":
        if not params.get("clip_id"):
            raise ValueError("MoveClip needs params.clip_id")
        target = params.get("timeline_in_ms", raw.get("start_ms"))
        if target is None or int(target) < 0:
            raise ValueError("MoveClip needs a non-negative target time")
        params["timeline_in_ms"] = int(target)
    return {
        "id": raw.get("id") or new_id(),
        "type": kind,
        "start_ms": start,
        "end_ms": end,
        "params": params,
        "evidence": list(raw.get("evidence") or ["user"]),
        "style_rule": raw.get("style_rule"),
        "reason": raw.get("reason") or "User operation.",
        "confidence": float(raw.get("confidence") or 1),
        "model": raw.get("model") or "user",
    }


def apply_operation(document: dict, raw: dict, duration_ms: int | None = None) -> dict:
    operation = validate_operation(raw, duration_ms)
    timeline = copy.deepcopy(document)
    kind = operation["type"]
    if kind == "RemoveRange":
        domain = operation["params"].get("domain", "timeline")
        if domain == "timeline":
            ripple_remove(timeline, operation["start_ms"], operation["end_ms"])
        else:
            _remove_source_range(timeline, operation["start_ms"], operation["end_ms"])
    elif kind == "RemoveEffect":
        _remove_effect(timeline, operation["params"]["effect_id"])
    elif kind == "AddZoom":
        _add_effect_to_overlapping(timeline, {**operation["params"], "id": operation["id"], "type": "zoom", "start_ms": operation["start_ms"], "end_ms": operation["end_ms"]})
    elif kind == "AddEffect":
        effect = {**operation["params"], "id": operation["id"], "type": operation["params"].get("type") or "flash", "start_ms": operation["start_ms"], "end_ms": operation["end_ms"]}
        if effect["type"] not in {"flash", "shake", "speed", "color", "vignette"}:
            raise ValueError(f"effect {effect['type']} is not implemented")
        _add_effect_to_overlapping(timeline, effect)
    elif kind == "AddCaption":
        _caption_track(timeline)["clips"].append(
            {
                "id": operation["id"],
                "text": operation["params"].get("text") or "",
                "timeline_in_ms": operation["start_ms"],
                "timeline_out_ms": operation["end_ms"],
                "style": operation["params"].get("style") or {"font_size": 42, "outline": 2, "color": "#FFFFFF"},
                "words": list(operation["params"].get("words") or []),
            }
        )
    elif kind == "AddSoundEffect":
        _sound_track(timeline)["clips"].append(_audio_clip(operation, "sfx", operation["params"].get("asset") or "whoosh"))
    elif kind == "AddMusic":
        if not operation["params"].get("path") and not operation["params"].get("media_id"):
            raise ValueError("AddMusic needs a local file")
        _sound_track(timeline)["clips"].append(_audio_clip(operation, "music", "music"))
    elif kind == "SetAudioGain":
        _set_gain(timeline, operation)
    elif kind == "SplitClip":
        _split(timeline, operation["params"].get("clip_id"), operation["start_ms"])
    elif kind == "TrimClip":
        _trim(timeline, operation)
    elif kind == "ReframeSubject":
        _reframe(timeline, operation["params"]["aspect"])
    elif kind == "CreateMarker":
        timeline["markers"].append({"id": operation["id"], "at_ms": operation["start_ms"], "comment": operation["params"].get("comment") or operation["reason"]})
    elif kind == "SetTransform":
        _set_transform(timeline, operation)
    elif kind == "InsertClip":
        _insert(timeline, operation)
    elif kind == "SetTrackState":
        _set_track_state(timeline, operation)
    elif kind == "UpdateCaption":
        _update_caption(timeline, operation)
    elif kind == "SplitCaption":
        _split_caption(timeline, operation)
    elif kind == "MergeCaptions":
        _merge_captions(timeline, operation)
    elif kind == "MoveClip":
        _move_clip(timeline, operation)
    elif kind == "RetainRange":
        raise ValueError("RetainRange is produced by the planner. Rebuild the edit to change kept ranges.")
    timeline["revision"] = int(timeline.get("revision") or 0) + 1
    _assert_timeline(timeline)
    return timeline


def find_effect_near(document: dict, time_ms: int, window: int = 600) -> dict | None:
    best = None
    best_distance = window + 1
    for item in document["tracks"]:
        for clip in item["clips"]:
            if item["kind"] == "captions" or clip.get("role") in {"sfx", "music"}:
                distance = abs(int(clip["timeline_in_ms"]) - time_ms)
                if distance < best_distance:
                    best = {"id": clip["id"], "timeline_ms": clip["timeline_in_ms"]}
                    best_distance = distance
            for effect in clip.get("effects") or []:
                mapped = _effect_timeline(clip, effect)
                if mapped is None:
                    continue
                distance = abs(mapped - time_ms)
                if distance < best_distance:
                    best = {"id": effect["id"], "timeline_ms": mapped}
                    best_distance = distance
    if best is None or best_distance > window:
        return None
    return best


def scale_captions(document: dict, factor: float) -> int:
    changed = 0
    for clip in _caption_track(document)["clips"]:
        style = clip.setdefault("style", {})
        style["font_size"] = max(16, int(round(float(style.get("font_size") or 42) * factor)))
        changed += 1
    return changed


def ripple_remove(timeline: dict, start: int, end: int) -> None:
    if end <= start:
        raise ValueError("empty range")
    if _ripple_touches_locked(timeline, start, end):
        raise ValueError("track is locked")
    delta = end - start
    for item in timeline["tracks"]:
        updated = []
        for clip in item["clips"]:
            clip_start, clip_end = int(clip["timeline_in_ms"]), int(clip["timeline_out_ms"])
            if clip_end <= start:
                updated.append(clip)
            elif clip_start >= end:
                clip["timeline_in_ms"] = clip_start - delta
                clip["timeline_out_ms"] = clip_end - delta
                updated.append(clip)
            else:
                if clip_start < start:
                    left = copy.deepcopy(clip)
                    left["id"] = new_id()
                    left["timeline_out_ms"] = start
                    if left.get("media_id") is not None and "source_in_ms" in left:
                        left["source_out_ms"] = int(left["source_in_ms"]) + (start - clip_start)
                    updated.append(left)
                if clip_end > end:
                    right = copy.deepcopy(clip)
                    right["id"] = new_id()
                    if right.get("media_id") is not None and "source_in_ms" in right:
                        right["source_in_ms"] = int(right["source_in_ms"]) + (end - clip_start)
                    right["timeline_in_ms"] = start
                    right["timeline_out_ms"] = start + (clip_end - end)
                    updated.append(right)
        item["clips"] = [clip for clip in updated if clip["timeline_out_ms"] > clip["timeline_in_ms"]]
    for marker in timeline["markers"]:
        if marker["at_ms"] >= end:
            marker["at_ms"] -= delta


def _remove_source_range(timeline: dict, start: int, end: int) -> None:
    for item in timeline["tracks"]:
        if item["kind"] not in {"video", "audio"}:
            continue
        for clip in list(item["clips"]):
            if clip.get("media_id") is None:
                continue
            src_in, src_out = int(clip["source_in_ms"]), int(clip["source_out_ms"])
            overlap_start = max(src_in, start)
            overlap_end = min(src_out, end)
            if overlap_end <= overlap_start:
                continue
            timeline_start = int(clip["timeline_in_ms"]) + (overlap_start - src_in)
            timeline_end = int(clip["timeline_in_ms"]) + (overlap_end - src_in)
            ripple_remove(timeline, timeline_start, timeline_end)
            return


def _remove_effect(timeline: dict, effect_id: str) -> None:
    for item in timeline["tracks"]:
        hit = any(
            clip.get("id") == effect_id or any(effect.get("id") == effect_id for effect in clip.get("effects") or [])
            for clip in item["clips"]
        )
        if hit and item.get("locked"):
            raise ValueError("track is locked")
    for item in timeline["tracks"]:
        for clip in item["clips"]:
            if clip.get("effects"):
                clip["effects"] = [effect for effect in clip["effects"] if effect.get("id") != effect_id]
        if item["kind"] in {"captions", "audio"}:
            item["clips"] = [clip for clip in item["clips"] if clip.get("id") != effect_id]


def _add_effect_to_overlapping(timeline: dict, effect: dict) -> None:
    placed = False
    for item in timeline["tracks"]:
        if item["kind"] != "video":
            continue
        for clip in item["clips"]:
            if effect["end_ms"] <= clip["source_in_ms"] or effect["start_ms"] >= clip["source_out_ms"]:
                continue
            if item.get("locked"):
                raise ValueError("track is locked")
            clip.setdefault("effects", []).append(effect)
            placed = True
    if not placed:
        raise ValueError("effect range does not overlap a video clip")


def _audio_clip(operation: dict, role: str, asset: str) -> dict:
    duration = max(1, operation["end_ms"] - operation["start_ms"])
    return {
        "id": operation["id"],
        "media_id": operation["params"].get("media_id"),
        "role": role,
        "asset": asset,
        "asset_path": operation["params"].get("path"),
        "source_in_ms": int(operation["params"].get("source_in_ms") or 0),
        "source_out_ms": int(operation["params"].get("source_out_ms") or duration),
        "timeline_in_ms": operation["start_ms"],
        "timeline_out_ms": operation["end_ms"],
        "gain_db": float(operation["params"].get("gain_db") or -8),
    }


def _set_gain(timeline: dict, operation: dict) -> None:
    target = operation["params"].get("clip_id")
    _require_unlocked(timeline, target)
    found = False
    for item in timeline["tracks"]:
        if item["kind"] != "audio":
            continue
        for clip in item["clips"]:
            if target is None or clip["id"] == target:
                clip["gain_db"] = float(operation["params"]["gain_db"])
                found = True
    if not found:
        raise ValueError("audio clip not found")


def _split(timeline: dict, clip_id: str | None, at: int) -> None:
    if not clip_id:
        raise ValueError("SplitClip needs params.clip_id")
    _require_unlocked(timeline, clip_id)
    for item in timeline["tracks"]:
        for index, clip in enumerate(item["clips"]):
            if clip["id"] != clip_id:
                continue
            if not (clip["timeline_in_ms"] < at < clip["timeline_out_ms"]):
                raise ValueError("split time is outside the clip")
            right = copy.deepcopy(clip)
            offset = at - clip["timeline_in_ms"]
            clip["timeline_out_ms"] = at
            if clip.get("media_id") is not None:
                clip["source_out_ms"] = int(clip["source_in_ms"]) + offset
                right["source_in_ms"] = clip["source_out_ms"]
            right["id"] = new_id()
            right["timeline_in_ms"] = at
            item["clips"].insert(index + 1, right)
            return
    raise ValueError("clip not found")


def _trim(timeline: dict, operation: dict) -> None:
    clip_id = operation["params"].get("clip_id")
    _require_unlocked(timeline, clip_id)
    for item in timeline["tracks"]:
        for clip in item["clips"]:
            if clip["id"] != clip_id:
                continue
            new_in = int(operation["params"].get("timeline_in_ms", clip["timeline_in_ms"]))
            new_out = int(operation["params"].get("timeline_out_ms", clip["timeline_out_ms"]))
            if new_out <= new_in:
                raise ValueError("trim produced an empty clip")
            delta_in = new_in - clip["timeline_in_ms"]
            delta_out = clip["timeline_out_ms"] - new_out
            clip["timeline_in_ms"] = new_in
            clip["timeline_out_ms"] = new_out
            if clip.get("media_id") is not None:
                clip["source_in_ms"] = int(clip["source_in_ms"]) + delta_in
                clip["source_out_ms"] = int(clip["source_out_ms"]) - delta_out
            return
    raise ValueError("clip not found")


def _move_clip(timeline: dict, operation: dict) -> None:
    clip_id = operation["params"].get("clip_id")
    new_in = int(operation["params"]["timeline_in_ms"])
    _require_unlocked(timeline, clip_id)
    for item in timeline["tracks"]:
        for clip in item["clips"]:
            if clip["id"] != clip_id:
                continue
            duration = int(clip["timeline_out_ms"]) - int(clip["timeline_in_ms"])
            new_out = new_in + duration
            for other in item["clips"]:
                if other["id"] == clip_id:
                    continue
                if new_in < int(other["timeline_out_ms"]) and int(other["timeline_in_ms"]) < new_out:
                    raise ValueError("move would overlap another clip on the track")
            delta = new_in - int(clip["timeline_in_ms"])
            clip["timeline_in_ms"] = new_in
            clip["timeline_out_ms"] = new_out
            item["clips"].sort(key=lambda entry: int(entry["timeline_in_ms"]))
            if delta:
                _move_linked(timeline, clip_id, delta)
            return
    raise ValueError("clip not found")


def _move_linked(timeline: dict, clip_id: str, delta: int) -> None:
    for item in timeline["tracks"]:
        matches = [clip for clip in item["clips"] if clip.get("linked_clip_id") == clip_id]
        if not matches:
            continue
        if item.get("locked"):
            raise ValueError("track is locked")
        for clip in matches:
            clip["timeline_in_ms"] = int(clip["timeline_in_ms"]) + delta
            clip["timeline_out_ms"] = int(clip["timeline_out_ms"]) + delta
        item["clips"].sort(key=lambda entry: int(entry["timeline_in_ms"]))


def _reframe(timeline: dict, aspect: str) -> None:
    if aspect == "source":
        timeline["sequence"] = {"aspect": "source", "width": timeline["width"], "height": timeline["height"], "crop_mode": "center"}
        return
    aw, ah = (int(part) for part in aspect.split(":"))
    width, height = reframe_size(int(timeline["width"]), int(timeline["height"]), aw, ah)
    timeline["sequence"] = {"aspect": aspect, "width": width, "height": height, "crop_mode": "center"}


def _set_track_state(timeline: dict, operation: dict) -> None:
    track_id = operation["params"].get("track_id")
    for item in timeline["tracks"]:
        if item["id"] != track_id:
            continue
        for key in ("locked", "hidden", "mute", "solo"):
            if key in operation["params"]:
                item[key] = bool(operation["params"][key])
        return
    raise ValueError("track not found")


def _update_caption(timeline: dict, operation: dict) -> None:
    params = operation["params"]
    clip_id = params.get("clip_id")
    if not clip_id:
        raise ValueError("UpdateCaption needs params.clip_id")
    _require_unlocked(timeline, clip_id)
    for item in timeline["tracks"]:
        if item["kind"] != "captions":
            continue
        for clip in item["clips"]:
            if clip["id"] != clip_id:
                continue
            if "text" in params:
                clip["text"] = str(params.get("text") or "")
            style = clip.setdefault("style", {})
            for key in ("font_size", "font_family", "color", "outline", "fade", "margin_v", "shadow", "motion", "preset_id", "animations", "alignment", "bold", "background", "background_color", "highlight_color", "outline_color", "text_transform",
                        # Stage 8 professional text controls (spec section 9).
                        # Unsupported keys are copied too, so validation
                        # below raises on them instead of dropping silently.
                        *text_style.STYLE_KEYS, *text_style.UNSUPPORTED_KEYS):
                if key in params:
                    style[key] = params[key]
            # Stage 8 gate: a bad or unsupported control fails the
            # operation (the timeline copy is discarded), never a render.
            text_style.validate_style(caption_presets.apply_preset(style) if style.get("preset_id") else style)
            if "timeline_in_ms" in params:
                clip["timeline_in_ms"] = int(params["timeline_in_ms"])
            if "timeline_out_ms" in params:
                clip["timeline_out_ms"] = int(params["timeline_out_ms"])
            if int(clip["timeline_out_ms"]) <= int(clip["timeline_in_ms"]):
                raise ValueError("caption duration is empty")
            return
    raise ValueError("caption not found")


def _split_caption(timeline: dict, operation: dict) -> None:
    clip_id = operation["params"].get("clip_id")
    if not clip_id:
        raise ValueError("SplitCaption needs params.clip_id")
    at = int(operation["start_ms"])
    _require_unlocked(timeline, clip_id)
    for item in timeline["tracks"]:
        if item["kind"] != "captions":
            continue
        for index, clip in enumerate(item["clips"]):
            if clip["id"] != clip_id:
                continue
            start = int(clip["timeline_in_ms"])
            end = int(clip["timeline_out_ms"])
            if not start < at < end:
                raise ValueError("split is outside the caption")
            words = list(clip.get("words") or [])
            if words:
                left = [word for word in words if int(word["end_ms"]) <= at]
                right = [word for word in words if int(word["start_ms"]) >= at]
                if not left or not right:
                    raise ValueError("split misses the caption words")
                clip["words"] = left
                clip["text"] = " ".join(str(word["text"]) for word in left)
                clip["timeline_out_ms"] = int(left[-1]["end_ms"])
                item["clips"].insert(index + 1, _caption_copy(clip, right, at if int(right[0]["start_ms"]) < at else int(right[0]["start_ms"]), end))
            else:
                clip["timeline_out_ms"] = at
                item["clips"].insert(index + 1, _caption_copy(clip, [], at, end))
            return
    raise ValueError("caption not found")


def _merge_captions(timeline: dict, operation: dict) -> None:
    ids = list(operation["params"].get("clip_ids") or [])
    if len(ids) != 2:
        raise ValueError("MergeCaptions needs two clip ids")
    for clip_id in ids:
        _require_unlocked(timeline, clip_id)
    for item in timeline["tracks"]:
        if item["kind"] != "captions":
            continue
        chosen = [clip for clip in item["clips"] if clip["id"] in ids]
        if len(chosen) != 2:
            continue
        chosen.sort(key=lambda clip: int(clip["timeline_in_ms"]))
        first, second = chosen
        words = list(first.get("words") or []) + list(second.get("words") or [])
        first["words"] = words
        first["text"] = " ".join(part for part in (str(first.get("text") or ""), str(second.get("text") or "")) if part).strip()
        first["timeline_out_ms"] = max(int(first["timeline_out_ms"]), int(second["timeline_out_ms"]))
        item["clips"] = [clip for clip in item["clips"] if clip["id"] != second["id"]]
        return
    raise ValueError("caption not found")


def _caption_copy(source: dict, words: list[dict], start: int, end: int) -> dict:
    return {
        "id": new_id(),
        "text": " ".join(str(word["text"]) for word in words) if words else str(source.get("text") or ""),
        "timeline_in_ms": start,
        "timeline_out_ms": end,
        "style": copy.deepcopy(source.get("style") or {}),
        "words": words,
    }


def _require_unlocked(timeline: dict, clip_id: str | None) -> None:
    if not clip_id:
        return
    for item in timeline["tracks"]:
        for clip in item["clips"]:
            if clip["id"] == clip_id:
                if item.get("locked"):
                    raise ValueError("track is locked")
                return


def _ripple_touches_locked(timeline: dict, start: int, end: int) -> bool:
    for item in timeline["tracks"]:
        if not item.get("locked"):
            continue
        for clip in item["clips"]:
            if int(clip["timeline_out_ms"]) > start:
                return True
    return False


def _set_transform(timeline: dict, operation: dict) -> None:
    clip_id = operation["params"].get("clip_id")
    _require_unlocked(timeline, clip_id)
    for item in timeline["tracks"]:
        if item["kind"] != "video":
            continue
        for clip in item["clips"]:
            if clip_id and clip["id"] != clip_id:
                continue
            clip["transform"] = {
                "cx": float(operation["params"].get("cx", 0.5)),
                "cy": float(operation["params"].get("cy", 0.5)),
                "scale": float(operation["params"].get("scale", 1)),
            }
            return
    raise ValueError("video clip not found")


def _insert(timeline: dict, operation: dict) -> None:
    params = operation["params"]
    at = operation["start_ms"]
    source_in = int(params.get("source_in_ms") or 0)
    source_out = int(params.get("source_out_ms") or operation["end_ms"])
    duration = source_out - source_in
    if duration <= 0:
        raise ValueError("insert duration must be positive")
    for item in timeline["tracks"]:
        for clip in item["clips"]:
            if clip["timeline_in_ms"] >= at:
                clip["timeline_in_ms"] += duration
                clip["timeline_out_ms"] += duration
    video = next(item for item in timeline["tracks"] if item["kind"] == "video")
    video["clips"].append(
        {
            "id": operation["id"],
            "media_id": params["media_id"],
            "source_in_ms": source_in,
            "source_out_ms": source_out,
            "timeline_in_ms": at,
            "timeline_out_ms": at + duration,
            "effects": [],
            "gain_db": 0.0,
        }
    )
    video["clips"].sort(key=lambda clip: clip["timeline_in_ms"])


def _assert_timeline(timeline: dict) -> None:
    for item in timeline["tracks"]:
        for clip in item["clips"]:
            if int(clip["timeline_out_ms"]) < int(clip["timeline_in_ms"]):
                raise ValueError("clip has a negative duration")
            if clip.get("media_id") is not None and int(clip["source_out_ms"]) < int(clip["source_in_ms"]):
                raise ValueError("clip source range is negative")


def _caption_track(timeline: dict) -> dict:
    return next(item for item in timeline["tracks"] if item["kind"] == "captions")


def _sound_track(timeline: dict) -> dict:
    for item in timeline["tracks"]:
        if item["kind"] == "audio" and item["name"] == "Sound":
            return item
    raise ValueError("sound track is missing")


def _effect_timeline(clip: dict, effect: dict) -> int | None:
    if "source_in_ms" not in clip:
        return int(effect.get("start_ms") or clip.get("timeline_in_ms") or 0)
    start = int(effect["start_ms"])
    if start < int(clip["source_in_ms"]) or start > int(clip["source_out_ms"]):
        return None
    return int(clip["timeline_in_ms"]) + (start - int(clip["source_in_ms"]))


def _source_marker(source_ms: int, keeps, spans) -> int | None:
    for (start, end), (timeline_start, _timeline_end) in zip(keeps, spans):
        if start >= source_ms:
            return timeline_start
        if start <= source_ms <= end:
            return timeline_start + (source_ms - start)
    return spans[-1][1] if spans else 0
