from __future__ import annotations

import math
import re

from splice.util import new_id


def clamp_threshold(profile_value: float, proposed: float, low: float, high: float) -> float:
    floor = max(low, profile_value / 2 if profile_value > 0 else low)
    ceiling = min(high, profile_value * 2 if profile_value > 0 else high)
    if ceiling < floor:
        ceiling = floor
    return max(floor, min(ceiling, proposed))


def resolve_controls(profile: dict, director: dict | None, reviewer: dict | None) -> tuple[dict, list[str]]:
    cutting = dict(profile["cutting"])
    camera = dict(profile["camera"])
    notes: list[str] = []
    if not isinstance(director, dict) or not director:
        notes.append("No director adjustment. Profile thresholds were used as stored.")
        return {"cutting": cutting, "camera": camera}, notes
    if isinstance(reviewer, dict) and reviewer.get("accept") is False:
        reason = reviewer.get("reason") or "no reason given"
        notes.append(f"Reviewer rejected the director adjustment: {reason}")
        return {"cutting": cutting, "camera": camera}, notes
    if "dead_air_tolerance_ms" in director:
        original = float(cutting["dead_air_tolerance_ms"])
        adjusted = clamp_threshold(original, float(director["dead_air_tolerance_ms"]), 200, 8000)
        cutting["dead_air_tolerance_ms"] = int(round(adjusted))
        notes.append(
            f"Director proposed dead-air tolerance {director['dead_air_tolerance_ms']} ms. "
            f"It was clamped to {cutting['dead_air_tolerance_ms']} ms around the profile value of {int(original)} ms."
        )
    if "zoom_per_minute" in director:
        original = float(camera.get("zoom_per_minute") or 0)
        if original <= 0:
            camera["zoom_per_minute"] = 0
            notes.append("Director proposed zooms. This profile's zoom rate is 0, so none were added.")
        else:
            adjusted = clamp_threshold(original, float(director["zoom_per_minute"]), 0, 30)
            camera["zoom_per_minute"] = round(adjusted, 3)
            notes.append(
                f"Director proposed {director['zoom_per_minute']} zooms per minute. "
                f"It was clamped to {camera['zoom_per_minute']}."
            )
    if director.get("reason"):
        notes.append(f"Director note: {director['reason']}")
    return {"cutting": cutting, "camera": camera}, notes


def plan_edit(
    analysis: dict,
    profile: dict,
    instruction: str = "",
    preferences: list[dict] | None = None,
    controls: dict | None = None,
    model: str = "deterministic",
    dead_air_factor: float = 1,
    caption_scale: float = 1,
) -> dict:
    preferences = preferences or []
    controls = controls or {"cutting": profile["cutting"], "camera": profile["camera"]}
    duration = int(analysis["duration_ms"])
    dead_air = int(round(float(controls["cutting"]["dead_air_tolerance_ms"]) * dead_air_factor))
    pad = int(profile["storytelling"].get("keep_context_ms") or 0)
    force_preserve = wants_preserve_silence(instruction)
    removes = removal_spans(
        analysis,
        dead_air,
        pad,
        bool(profile["restraint"].get("preserve_pauses_between_speech")),
        int(profile["restraint"].get("max_preserved_pause_ms") or 0),
        force_preserve,
    )
    keeps = subtract_ranges(duration, removes)
    zooms = place_zooms(analysis, keeps, controls["camera"], preferences)
    effects = place_effects(analysis, keeps, profile["effects"])
    sounds = place_sounds(keeps, profile["audio"])
    captions = place_captions(analysis, keeps, profile["captions"], caption_scale)
    notes = []
    if profile["captions"].get("enabled") and not captions:
        notes.append("Captions are enabled for this profile, but there is no transcript, so none were added.")
    if force_preserve:
        notes.append("Silence was kept because the instruction asked for it.")
    operations = build_operations(keeps, removes, zooms, effects, sounds, captions, model, analysis)
    return {
        "keep": keeps,
        "removes": removes,
        "zooms": zooms,
        "effects": effects,
        "sounds": sounds,
        "captions": captions,
        "operations": operations,
        "model": model,
        "notes": notes,
        "dead_air_tolerance_ms": dead_air,
    }


def removal_spans(analysis, dead_air, pad, preserve_between, max_preserve, force_preserve) -> list[tuple[int, int]]:
    speech = (analysis.get("speech") or {}).get("segments") or []
    removes = []
    for span in analysis.get("silences") or []:
        start, end = int(span["start_ms"]), int(span["end_ms"])
        if end - start <= dead_air:
            continue
        between = between_speech(start, end, speech)
        if force_preserve:
            continue
        if preserve_between and between and (end - start) <= max_preserve:
            continue
        cut_start, cut_end = start + pad, end - pad
        if cut_end - cut_start < 200:
            continue
        removes.append((cut_start, cut_end))
    return removes


def between_speech(start: int, end: int, segments: list[dict]) -> bool:
    before = any(int(item["end_ms"]) <= start + 200 for item in segments)
    after = any(int(item["start_ms"]) >= end - 200 for item in segments)
    return before and after


def subtract_ranges(duration: int, removes: list[tuple[int, int]], min_keep: int = 120) -> list[tuple[int, int]]:
    keeps = [(0, duration)]
    for start, end in removes:
        start = max(0, min(duration, start))
        end = max(0, min(duration, end))
        if end <= start:
            continue
        nxt = []
        for keep_start, keep_end in keeps:
            if end <= keep_start or start >= keep_end:
                nxt.append((keep_start, keep_end))
                continue
            if keep_start < start:
                nxt.append((keep_start, start))
            if end < keep_end:
                nxt.append((end, keep_end))
        keeps = nxt
    filtered = [(a, b) for a, b in keeps if b - a >= min_keep]
    return filtered or [(0, duration)]


def place_zooms(analysis, keeps, camera, preferences) -> list[dict]:
    rate = float(camera.get("zoom_per_minute") or 0)
    for pref in preferences:
        if pref.get("key") == "zoom_per_minute_scale" and float(pref.get("confidence") or 0) >= 0.7 and pref.get("scope") in {"profile", "global"}:
            rate *= float(pref["value"])
    if rate <= 0:
        return []
    target = rate * int(analysis["duration_ms"]) / 60000
    count = 0 if target < 0.5 else int(math.floor(target + 0.5))
    if count <= 0:
        return []
    candidates = []
    for motion in analysis.get("motion") or []:
        mid = (int(motion["start_ms"]) + int(motion["end_ms"])) // 2
        if inside(mid, keeps):
            candidates.append((float(motion.get("score") or 0), mid))
    for word in (analysis.get("speech") or {}).get("words") or []:
        at = int(word["start_ms"])
        if inside(at, keeps):
            candidates.append((5.0, at))
    candidates.sort(key=lambda item: (-item[0], item[1]))
    chosen: list[int] = []
    for _score, at in candidates:
        if any(abs(at - other) < 1500 for other in chosen):
            continue
        chosen.append(at)
        if len(chosen) >= count:
            break
    duration = int(camera.get("zoom_duration_ms") or 400)
    scale = float(camera.get("zoom_scale") or 1.2)
    zooms = []
    for at in chosen:
        zooms.append(
            {
                "id": new_id(),
                "type": "zoom",
                "start_ms": max(0, at - duration // 2),
                "end_ms": at + duration // 2,
                "scale": scale,
                "easing": camera.get("easing") or "ease_in_out",
                "cx": 0.5,
                "cy": 0.5,
            }
        )
    return zooms


def place_effects(analysis, keeps, effects) -> list[dict]:
    placed = []
    if effects.get("flash_on_cuts"):
        for cut in analysis.get("cuts_ms") or []:
            if inside(int(cut), keeps):
                placed.append({"id": new_id(), "type": "flash", "start_ms": int(cut), "end_ms": int(cut) + 80})
    if effects.get("shake_on_motion"):
        motions = []
        for motion in analysis.get("motion") or []:
            mid = (int(motion["start_ms"]) + int(motion["end_ms"])) // 2
            if inside(mid, keeps):
                motions.append(motion)
        if motions:
            best = max(motions, key=lambda item: item.get("score") or 0)
            mid = (int(best["start_ms"]) + int(best["end_ms"])) // 2
            placed.append({"id": new_id(), "type": "shake", "start_ms": mid, "end_ms": mid + 280, "pixels": 8})
    return placed


def place_sounds(keeps, audio) -> list[dict]:
    rate = float(audio.get("sfx_per_minute") or 0)
    if rate <= 0 or len(keeps) < 2:
        return []
    total = sum(end - start for start, end in keeps)
    target = rate * total / 60000
    if target < 0.5:
        return []
    count = int(math.floor(target + 0.5))
    cursor = 0
    joins = []
    for start, end in keeps:
        cursor += end - start
        joins.append(cursor)
    joins = joins[:-1]
    sounds = []
    for at in joins[:count]:
        sounds.append({"id": new_id(), "kind": "whoosh", "timeline_in_ms": at, "duration_ms": 250, "gain_db": -8})
    return sounds


def place_captions(analysis, keeps, captions, caption_scale: float) -> list[dict]:
    if not captions.get("enabled"):
        return []
    words = (analysis.get("speech") or {}).get("words") or []
    if not words:
        return []
    groups: list[list[dict]] = []
    current: list[dict] = []
    length = 0
    for word in words:
        token = str(word["text"])
        if current and length + len(token) + 1 > 32:
            groups.append(current)
            current = []
            length = 0
        current.append(word)
        length += len(token) + 1
    if current:
        groups.append(current)
    spans = timeline_spans(keeps)
    size = max(16, int(round(float(captions.get("font_size") or 42) * caption_scale)))
    placed = []
    for group in groups:
        start = source_to_timeline(int(group[0]["start_ms"]), keeps, spans)
        end = source_to_timeline(int(group[-1]["end_ms"]), keeps, spans, endpoint=True)
        if start is None or end is None or end <= start:
            continue
        placed.append(
            {
                "id": new_id(),
                "text": " ".join(str(word["text"]) for word in group),
                "timeline_in_ms": start,
                "timeline_out_ms": max(end, start + 120),
                "style": {
                    "font_size": size,
                    "outline": 2,
                    "color": "#FFFFFF",
                    "margin_v": int(captions.get("margin_v") or 48),
                    "fade": bool(captions.get("fade")),
                },
            }
        )
    return placed


def timeline_spans(keeps: list[tuple[int, int]]) -> list[tuple[int, int]]:
    cursor = 0
    spans = []
    for start, end in keeps:
        duration = end - start
        spans.append((cursor, cursor + duration))
        cursor += duration
    return spans


def source_to_timeline(ms: int, keeps, spans, endpoint: bool = False) -> int | None:
    for (start, end), (timeline_start, _timeline_end) in zip(keeps, spans):
        if start <= ms < end or (endpoint and ms == end):
            return timeline_start + (ms - start)
    return None


def inside(ms: int, keeps: list[tuple[int, int]]) -> bool:
    return any(start <= ms < end for start, end in keeps)


def build_operations(keeps, removes, zooms, effects, sounds, captions, model, analysis) -> list[dict]:
    ops = []
    for start, end in keeps:
        ops.append(operation("RetainRange", start, end, "Kept after the dead-air rule.", model, evidence=["measured silence and shot timing"]))
    for start, end in removes:
        ops.append(
            operation(
                "RemoveRange",
                start,
                end,
                "Removed silence longer than the profile dead-air tolerance, leaving the context pad.",
                model,
                style_rule="cutting.dead_air_tolerance_ms",
                evidence=[f"silence spans in analysis; duration {analysis['duration_ms']} ms"],
            )
        )
    for zoom in zooms:
        ops.append(operation("AddZoom", zoom["start_ms"], zoom["end_ms"], "Zoom placed on a measured motion or speech event.", model, params=zoom, style_rule="camera.zoom_per_minute"))
    for effect in effects:
        ops.append(operation("AddEffect", effect["start_ms"], effect["end_ms"], f"Added {effect['type']} on measured evidence.", model, params=effect))
    for sound in sounds:
        ops.append(operation("AddSoundEffect", sound["timeline_in_ms"], sound["timeline_in_ms"] + sound["duration_ms"], "Whoosh at a cut. The sound is generated, not taken from a reference.", model, params=sound))
    for caption in captions:
        ops.append(operation("AddCaption", caption["timeline_in_ms"], caption["timeline_out_ms"], "Caption from word timestamps mapped through the kept ranges.", model, params=caption))
    return ops


def operation(kind, start, end, reason, model, params=None, evidence=None, style_rule=None) -> dict:
    return {
        "id": new_id(),
        "type": kind,
        "start_ms": int(start),
        "end_ms": int(end),
        "params": params or {},
        "evidence": evidence or [],
        "style_rule": style_rule,
        "reason": reason,
        "confidence": 1.0 if model == "deterministic" else 0.6,
        "model": model,
    }


def wants_preserve_silence(instruction: str) -> bool:
    text = instruction.lower()
    return "silence" in text and ("keep" in text or "preserve" in text)


def interpret(message: str) -> dict:
    text = message.strip()
    lower = text.lower()
    clock = re.search(r"(\d+):(\d{2})(?:\.(\d+))?", text)
    if "effect" in lower and ("remove" in lower or "delete" in lower) and clock:
        ms = int(clock.group(1)) * 60_000 + int(clock.group(2)) * 1000
        if clock.group(3):
            ms += int(clock.group(3).ljust(3, "0")[:3])
        return {"kind": "remove_effect", "time_ms": ms}
    if "caption" in lower and ("less aggressive" in lower or "smaller" in lower or "less" in lower):
        return {"kind": "caption_scale", "scale": 0.75}
    if "vertical" in lower or "9:16" in lower or "short" in lower and "highlight" in lower:
        return {"kind": "reframe", "aspect": "9:16"}
    if "shorter" in lower:
        return {"kind": "reedit", "dead_air_factor": 0.5, "instruction": text}
    if "waiting" in lower and "remove" in lower:
        return {"kind": "reedit", "dead_air_factor": 0.5, "instruction": text}
    if wants_preserve_silence(lower):
        return {"kind": "reedit", "preserve_silence": True, "instruction": text}
    if "cinematic" in lower:
        return {"kind": "reedit", "profile_query": "cinematic", "instruction": text}
    if "funny" in lower or "funnier" in lower:
        return {"kind": "reedit", "profile_query": "funny", "instruction": text}
    if "horror" in lower or "suspense" in lower:
        return {"kind": "reedit", "profile_query": "horror", "instruction": text}
    return {"kind": "reedit", "instruction": text}


def models_for(quality: str, tags: list[dict]) -> dict:
    names = {item.get("name") for item in tags}
    director = "qwen3.8:27b-mlx" if "qwen3.8:27b-mlx" in names else None
    vision = "qwen3-vl:8b" if "qwen3-vl:8b" in names else None
    if "gemma4:31b-mlx" in names:
        reviewer, fallback = "gemma4:31b-mlx", False
    elif "qwen3:8b" in names:
        reviewer, fallback = "qwen3:8b", True
    else:
        reviewer, fallback = None, False
    if quality == "fast":
        return {"director": None, "reviewer": None, "vision": None, "num_ctx": 0, "reviewer_fallback": False, "speech": None}
    num_ctx = 16384 if quality == "maximum" else 8192
    return {
        "director": director,
        "reviewer": reviewer,
        "vision": vision,
        "num_ctx": num_ctx,
        "reviewer_fallback": fallback,
        "speech": "large-v3" if quality == "maximum" else "large-v3-turbo",
    }


def reframe_size(src_w: int, src_h: int, aspect_w: int, aspect_h: int) -> tuple[int, int]:
    if src_w <= 0 or src_h <= 0:
        raise ValueError("source frame is unknown")
    if (src_w / src_h) > (aspect_w / aspect_h):
        out_h = src_h
        out_w = int(src_h * aspect_w / aspect_h)
    else:
        out_w = src_w
        out_h = int(src_w * aspect_h / aspect_w)
    out_w -= out_w % 2
    out_h -= out_h % 2
    return max(2, out_w), max(2, out_h)
