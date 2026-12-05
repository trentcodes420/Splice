from __future__ import annotations

import copy
import statistics


CATEGORIES = ["cutting", "camera", "effects", "captions", "audio", "humor", "storytelling", "restraint"]


def empty_body() -> dict:
    return {
        "form": "long",
        "description": "",
        "genres": [],
        "formats": [],
        "references": [],
        "conflicts": [],
        "blend": None,
        "cutting": {
            "median_shot_ms": None,
            "mean_shot_ms": None,
            "shot_count": None,
            "dead_air_tolerance_ms": 1500,
            "silence_ratio": None,
            "opening_median_ms": None,
            "middle_median_ms": None,
            "ending_median_ms": None,
            "source": "template",
            "rule": None,
        },
        "camera": {
            "zoom_per_minute": 0.0,
            "zoom_scale": 1.2,
            "zoom_duration_ms": 400,
            "easing": "ease_in_out",
            "source": "template",
            "note": None,
        },
        "effects": {"flash_on_cuts": False, "shake_on_motion": False, "source": "template"},
        "captions": {
            "enabled": False,
            "font_size": 42,
            "margin_v": 48,
            "fade": False,
            "uppercase": False,
            "source": "template",
        },
        "audio": {
            "target_lufs": -16.0,
            "measured_lufs": None,
            "sfx_per_minute": 0.0,
            "music_gain_db": -18.0,
            "source": "template",
        },
        "humor": {"preserve_setup_payoff": True},
        "storytelling": {"keep_context_ms": 200},
        "restraint": {"preserve_pauses_between_speech": False, "max_preserved_pause_ms": 0},
        "confidence": {"cutting": 0.3, "camera": 0.0, "captions": 0.0, "notes": "Template until a reference is measured."},
        "evidence": None,
        "measured_v2": None,
    }


def normalize_profile_document(document) -> dict:
    """Fill documented defaults for any missing/misshaped profile fields.

    Read-time safety net: a profile document stored by ANY build of the
    worker (an older seed, a hand-edited import, a partial blend) must
    reach the desktop UI in the full shape it renders — description a
    string, genres/formats/references/conflicts as lists, and every
    category section (cutting, camera, effects, captions, audio, humor,
    storytelling, restraint, confidence) as a dict carrying its
    documented keys. Stored values win wherever they are present and
    well-typed; unknown extra keys (measured data, blend info, name)
    pass through untouched. The stored document is never modified —
    this only shapes what the API returns.
    """
    stored = document if isinstance(document, dict) else {}
    normalized = empty_body()
    for key, default in list(normalized.items()):
        if key not in stored:
            continue
        value = stored[key]
        if isinstance(default, dict):
            if isinstance(value, dict):
                merged = copy.deepcopy(default)
                merged.update(value)
                normalized[key] = merged
        elif isinstance(default, list):
            if isinstance(value, list):
                normalized[key] = value
        else:
            normalized[key] = value
    # references/conflicts are mapped over by the UI: keep only dicts.
    for key in ("references", "conflicts"):
        normalized[key] = [item for item in normalized.get(key) or [] if isinstance(item, dict)]
    for key in ("genres", "formats"):
        normalized[key] = [str(item) for item in normalized.get(key) or []]
    if not isinstance(normalized.get("description"), str):
        normalized["description"] = ""
    if normalized.get("form") not in {"short", "long"}:
        normalized["form"] = "long"
    for key, value in stored.items():
        if key not in normalized:
            normalized[key] = value
    return normalized


def starters() -> list[tuple[str, str, dict]]:
    specs = [
        (
            "starter-scorchy",
            "Scorchy — VR Comedy",
            "Character interactions, impressions, awkward encounters, and reaction timing. Guidance only; nothing here is tied to one game.",
            ["vr", "comedy", "multiplayer"],
            ["funny moments", "multiplayer", "vr"],
            dict(dead_air=800, zoom=5, zoom_ms=320, scale=1.28, sfx=4, captions=True, preserve=True, pause=2200, context=180),
        ),
        (
            "starter-scorchin",
            "Scorchin — Horror and Variety",
            "Suspense, buildup, and room for a real reaction. Long pauses can stay.",
            ["horror", "variety"],
            ["horror", "variety"],
            dict(dead_air=2400, zoom=1.5, zoom_ms=700, scale=1.12, sfx=2, captions=False, preserve=True, pause=3000, context=400, shake=True),
        ),
        (
            "starter-open-world",
            "Open-World Gaming",
            "Discoveries, interactions, and enough context that a viewer can follow the session.",
            ["open world"],
            ["long-form", "highlights"],
            dict(dead_air=1600, zoom=2, zoom_ms=480, scale=1.18, sfx=1, captions=False, preserve=True, pause=1600, context=350),
        ),
        (
            "starter-cinematic",
            "Cinematic Gaming",
            "Slower pacing, occasional slow zooms, and restrained effects.",
            ["cinematic"],
            ["cinematic", "no commentary"],
            dict(dead_air=2500, zoom=1.2, zoom_ms=900, scale=1.12, sfx=0.4, captions=False, preserve=True, pause=2500, context=500),
        ),
        (
            "starter-funny",
            "Funny Moments",
            "Setups, reactions, and punchlines. Silence between lines can be the joke.",
            ["comedy"],
            ["funny moments", "highlights"],
            dict(dead_air=700, zoom=6, zoom_ms=280, scale=1.3, sfx=4, captions=True, preserve=True, pause=1800, context=160),
        ),
        (
            "starter-competitive",
            "Competitive Highlights",
            "Clear action and momentum. Flashes only on hard cuts.",
            ["competitive"],
            ["highlights"],
            dict(dead_air=600, zoom=4, zoom_ms=240, scale=1.22, sfx=3, captions=False, preserve=False, pause=0, context=120, flash=True),
        ),
        (
            "starter-longform",
            "Long-Form Gaming",
            "Storytelling and context. Fewer zooms, longer breaths.",
            ["long-form"],
            ["lets play", "walkthrough"],
            dict(dead_air=2200, zoom=0.8, zoom_ms=500, scale=1.15, sfx=0.4, captions=False, preserve=True, pause=2000, context=800),
        ),
        (
            "starter-minimal",
            "Minimal Editing",
            "Leave the recording alone except for genuine dead space of several seconds.",
            ["any"],
            ["no commentary", "long-form"],
            dict(dead_air=8000, zoom=0, zoom_ms=400, scale=1.1, sfx=0, captions=False, preserve=False, pause=0, context=200),
        ),
        (
            "starter-shorts",
            "Gaming Shorts",
            "Short cuts, vertical-friendly captions, and a higher zoom rate when the picture actually changes.",
            ["shorts"],
            ["shorts", "tiktok", "reels"],
            dict(dead_air=450, zoom=8, zoom_ms=220, scale=1.35, sfx=4, captions=True, preserve=False, pause=0, context=80),
        ),
        (
            "starter-custom",
            "Custom Reference Profile",
            "Empty measured profile. It learns from references you import and does not impose a fixed cut interval.",
            [],
            [],
            dict(dead_air=1500, zoom=0, zoom_ms=400, scale=1.2, sfx=0, captions=False, preserve=False, pause=0, context=200),
        ),
    ]
    built = []
    for pid, name, description, genres, formats, knobs in specs:
        body = empty_body()
        body["description"] = description
        body["genres"] = genres
        body["formats"] = formats
        body["cutting"]["dead_air_tolerance_ms"] = knobs["dead_air"]
        body["camera"]["zoom_per_minute"] = knobs["zoom"]
        body["camera"]["zoom_duration_ms"] = knobs["zoom_ms"]
        body["camera"]["zoom_scale"] = knobs["scale"]
        body["audio"]["sfx_per_minute"] = knobs["sfx"]
        body["captions"]["enabled"] = knobs["captions"]
        body["restraint"]["preserve_pauses_between_speech"] = knobs["preserve"]
        body["restraint"]["max_preserved_pause_ms"] = knobs["pause"]
        body["storytelling"]["keep_context_ms"] = knobs["context"]
        body["effects"]["flash_on_cuts"] = bool(knobs.get("flash"))
        body["effects"]["shake_on_motion"] = bool(knobs.get("shake"))
        body["form"] = "short" if pid == "starter-shorts" else "long"
        if pid == "starter-shorts":
            body["captions"]["font_size"] = 64
            body["captions"]["margin_v"] = 140
            body["captions"]["fade"] = True
        body["name"] = name
        built.append((pid, name, body))
    return built


PROFILE_VERSION = 2


def _field(value, confidence, source: str = "measured") -> dict:
    """One v2 measured field with its provenance."""
    return {"value": value, "confidence": confidence, "source": source}


def measured_v2(analysis: dict) -> dict:
    """Build the v2 style-transfer block from an analysis document.

    Every field carries value + confidence + source. Fields that
    cannot be measured honestly (zoom on non-static footage, caption
    density without a transcript) are recorded as not_identified /
    not_measured with the reason — never filled with a guess.
    """
    duration = int(analysis.get("duration_ms") or 0)
    segments = []
    for segment in analysis.get("pacing_segments") or []:
        median = segment.get("median_shot_ms")
        # Boundary provenance from the analysis (Phase 3B): sidecar
        # truth, frame difference, or audio joins — each with its own
        # confidence. Fabricated/legacy segments without provenance
        # keep the v2 defaults ("measured", 1.0).
        seg_source = segment.get("source") or "measured"
        seg_conf = segment.get("confidence")
        if seg_conf is None:
            seg_conf = 1.0 if median else None
        tolerance = max(300, min(8000, int(median * 0.5))) if median else None
        segments.append(
            {
                "name": segment["name"],
                "start_fraction": segment["start_fraction"],
                "end_fraction": segment["end_fraction"],
                "median_shot_ms": _field(median, seg_conf if median else None, seg_source if median else "not_measured"),
                "mean_shot_ms": _field(segment.get("mean_shot_ms"), seg_conf if segment.get("mean_shot_ms") else None, seg_source if segment.get("mean_shot_ms") else "not_measured"),
                "cut_rate_per_minute": _field(segment.get("cut_rate_per_minute"), seg_conf),
                "shot_count": segment.get("shot_count"),
                "dead_air_tolerance_ms": _field(tolerance, 0.8 if tolerance else None, "derived_from_median_shot" if tolerance else "not_measured"),
            }
        )
    silence = analysis.get("silence_pattern") or {}
    motion = analysis.get("motion_density") or {}
    color = analysis.get("color") or {}
    zoom = analysis.get("zoom_evidence") or {}
    captions_ref = analysis.get("reference_captions") or {}
    words = ((analysis.get("speech") or {}).get("words")) or []
    caption_density = None
    caption_density_field = _field(None, None, "not_measured")
    if words and duration:
        groups = 0
        length = 0
        for word in words:
            token = str(word.get("text") or "")
            if length and length + len(token) + 1 > 32:
                groups += 1
                length = 0
            length += len(token) + 1
        if length:
            groups += 1
        caption_density = round(groups / (duration / 60000), 3)
        caption_density_field = _field(caption_density, 0.8)
    zoom_field = (
        _field(zoom.get("zoom_per_minute"), zoom.get("confidence", 0.5))
        if zoom.get("status") == "measured"
        else {"value": None, "confidence": None, "source": "not_identified", "reason": zoom.get("reason") or "zoom could not be measured on this reference"}
    )
    return {
        "version": PROFILE_VERSION,
        "segments": segments,
        "silence": {
            "ratio": _field(silence.get("silence_ratio"), 1.0 if silence else None, "measured" if silence else "not_measured"),
            "mean_pause_ms": _field(silence.get("mean_pause_ms"), 1.0 if silence.get("mean_pause_ms") else None, "measured" if silence.get("mean_pause_ms") else "not_measured"),
            "pattern": _field(silence.get("pattern"), 0.8 if silence else None, "derived" if silence else "not_measured"),
        },
        "loudness": {
            "target_lufs": _field(analysis.get("loudness_lufs"), 1.0 if analysis.get("loudness_lufs") is not None else None, "measured" if analysis.get("loudness_lufs") is not None else "not_measured"),
        },
        "motion": {
            "events_per_minute": _field(motion.get("events_per_minute"), 1.0 if motion else None, "measured" if motion else "not_measured"),
            "coverage_ratio": _field(motion.get("coverage_ratio"), 1.0 if motion else None, "measured" if motion else "not_measured"),
        },
        "zoom": {
            "status": zoom.get("status") or "not_identified",
            "per_minute": zoom_field,
            "mean_abs_scale_rate_per_second": _field(zoom.get("mean_abs_scale_rate_per_second"), zoom.get("confidence") if zoom.get("status") == "measured" else None, "measured" if zoom.get("status") == "measured" else "not_identified"),
            "candidates": zoom.get("candidates") or [],
            "method": zoom.get("method"),
        },
        "color": {
            "saturation_mean": _field(color.get("saturation_mean"), color.get("confidence", 0.9) if color else None, "measured" if color else "not_measured"),
            "brightness_mean": _field(color.get("brightness_mean"), color.get("confidence", 0.9) if color else None, "measured" if color else "not_measured"),
            "contrast_std": _field(color.get("contrast_std"), color.get("confidence", 0.9) if color else None, "measured" if color else "not_measured"),
        },
        "captions": {
            "burned_in_present": _field(captions_ref.get("present"), captions_ref.get("confidence"), captions_ref.get("source", "not_measured") if captions_ref else "not_measured"),
            "density_per_minute": caption_density_field,
        },
    }


def profile_from_analysis(name: str, analysis: dict, media_id: str) -> dict:
    if not analysis["modalities"].get("video"):
        raise ValueError("a style profile needs analyzed video, not metadata alone")
    body = empty_body()
    body["form"] = "short" if int(analysis["duration_ms"]) <= 90_000 else "long"
    body["name"] = name
    body["description"] = "Measured from a local reference (profile v2). Pacing segments, silence pattern, loudness, motion density and colour signature are measurements. Zoom is an edge-spread estimate only where a static-ish shot supports it, otherwise not_identified. Caption presence is block detection; caption density needs a transcript."
    shots = analysis["shots_ms"] or [analysis["duration_ms"]]
    median = int(statistics.median(shots))
    mean = int(round(sum(shots) / len(shots)))
    silence_ms = sum(item["end_ms"] - item["start_ms"] for item in analysis["silences"])
    silence_ratio = (silence_ms / analysis["duration_ms"]) if analysis["duration_ms"] else 0
    tolerance = max(300, min(8000, int(median * 0.5)))
    rule = "dead_air_tolerance_ms = clamp(median_shot_ms / 2, 300, 8000)"
    if silence_ratio > 0.2:
        tolerance = max(tolerance, 2000)
        rule += "; raised because the reference silence ratio exceeds 0.2"
    thirds = _thirds(shots)
    body["cutting"].update(
        {
            "median_shot_ms": median,
            "mean_shot_ms": mean,
            "shot_count": len(shots),
            "dead_air_tolerance_ms": tolerance,
            "silence_ratio": round(silence_ratio, 4),
            "opening_median_ms": thirds[0],
            "middle_median_ms": thirds[1],
            "ending_median_ms": thirds[2],
            "source": "measured",
            "rule": rule,
        }
    )
    v2 = measured_v2(analysis)
    body["measured_v2"] = v2
    zoom_v2 = v2["zoom"]
    if zoom_v2["status"] == "measured" and zoom_v2["per_minute"]["value"]:
        body["camera"].update(
            {
                "zoom_per_minute": float(zoom_v2["per_minute"]["value"]),
                "source": "measured_edge_spread",
                "note": "Zoom rate estimated from edge-spread trends on static-ish shots (confidence 0.5). It is an estimate, not a direct observation of editorial intent.",
            }
        )
    else:
        body["camera"].update(
            {
                "zoom_per_minute": 0.0,
                "source": "not_identified",
                "note": "Frame differences cannot separate an editorial zoom from gameplay camera movement, and no static-ish shot showed a measurable scale trend, so this profile does not add zooms.",
            }
        )
    body["captions"]["enabled"] = False
    body["captions"]["source"] = "not_present"
    body["audio"]["measured_lufs"] = analysis.get("loudness_lufs")
    if analysis.get("loudness_lufs") is not None:
        # The render loudness target follows the reference's measured
        # integrated loudness, clamped to a sane delivery range.
        body["audio"]["target_lufs"] = round(max(-24.0, min(-12.0, float(analysis["loudness_lufs"]))), 2)
    body["audio"]["source"] = "measured" if analysis.get("loudness_lufs") is not None else "unavailable"
    body["audio"]["sfx_per_minute"] = 0.0
    body["storytelling"]["keep_context_ms"] = 100
    body["references"] = [{"media_id": media_id, "weight": 1, "modalities": analysis["modalities"]}]
    body["confidence"] = {
        "cutting": (analysis.get("pacing_source") or {}).get("confidence") if (analysis.get("pacing_source") or {}).get("confidence") is not None else 1.0,
        "camera": 0.5 if v2["zoom"]["status"] == "measured" else 0.0,
        "captions": 0.8 if v2["captions"]["density_per_minute"]["value"] else 0.0,
        "color": 0.9 if analysis.get("color") else 0.0,
        "notes": "Per-field confidence and provenance live in measured_v2. Zoom is estimated only from static-ish shots; caption density only from a transcript.",
    }
    pacing_source = analysis.get("pacing_source") or {"source": "frame_difference", "confidence": 1.0}
    body["evidence"] = {
        "cuts_ms": analysis["cuts_ms"],
        "joins_ms": analysis.get("joins_ms") or [],
        "segment_boundaries_ms": analysis.get("segment_boundaries_ms") or analysis["cuts_ms"],
        "shots_ms": shots,
        "sample_fps": analysis["sample_fps"],
        "detector": pacing_source.get("source") or "frame_difference",
        "pacing_source": pacing_source,
        "edit_map": analysis.get("edit_map"),
        "loudness_lufs": analysis.get("loudness_lufs"),
        "pacing_segments": analysis.get("pacing_segments"),
        "color": analysis.get("color"),
        "zoom_evidence_status": (analysis.get("zoom_evidence") or {}).get("status"),
    }
    return body


def add_reference_measurement(profile: dict, analysis: dict, media_id: str, weight: float = 1) -> dict:
    if any(item["media_id"] == media_id for item in profile["references"]):
        raise ValueError("that reference is already part of this profile")
    incoming = profile_from_analysis(profile.get("name") or "Reference", analysis, media_id)
    updated = copy.deepcopy(profile)
    updated["references"].append({"media_id": media_id, "weight": weight, "modalities": analysis["modalities"]})
    existing = updated["cutting"].get("median_shot_ms")
    new_median = incoming["cutting"]["median_shot_ms"]
    if existing and new_median and (max(existing, new_median) / max(1, min(existing, new_median))) > 1.75:
        updated["conflicts"].append(
            {
                "field": "cutting.median_shot_ms",
                "existing": existing,
                "incoming": new_median,
                "media_id": media_id,
                "resolution": "kept the existing measured value because the references disagree",
            }
        )
        return updated
    if existing and new_median:
        total = 1 + weight
        combined = int(round((existing + new_median * weight) / total))
        updated["cutting"]["median_shot_ms"] = combined
        updated["cutting"]["mean_shot_ms"] = int(round(((updated["cutting"].get("mean_shot_ms") or existing) + incoming["cutting"]["mean_shot_ms"] * weight) / total))
        updated["cutting"]["dead_air_tolerance_ms"] = max(300, min(8000, int(combined * 0.5)))
        updated["cutting"]["source"] = "measured"
        updated["cutting"]["rule"] = "weighted median of agreeing references; references that disagree by more than 1.75x are not averaged"
    return updated


def blend_profiles(name: str, items: list[dict], lookup: dict[str, dict]) -> dict:
    body = empty_body()
    body["name"] = name
    body["description"] = "Each category is copied from the profile with the highest weight for that category."
    chosen = {}
    for category in CATEGORIES:
        best_id = None
        best_weight = 0.0
        for item in items:
            weight = float(item["weights"].get(category, 0))
            if weight > best_weight:
                best_weight = weight
                best_id = item["id"]
        if best_id is None:
            continue
        body[category] = copy.deepcopy(lookup[best_id][category])
        chosen[category] = {"profile_id": best_id, "weight": best_weight}
    body["blend"] = {"sources": items, "chosen": chosen}
    body["confidence"] = {"notes": "Blended by category weight. This is not an average of prompts."}
    return body


def deep_merge(base: dict, patch: dict) -> dict:
    merged = copy.deepcopy(base)
    for key, value in patch.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _thirds(shots: list[int]) -> tuple[int | None, int | None, int | None]:
    if not shots:
        return None, None, None
    size = max(1, len(shots) // 3)
    groups = [shots[:size], shots[size : size * 2] or shots[size:], shots[size * 2 :] or shots[-size:]]
    medians = []
    for group in groups:
        medians.append(int(statistics.median(group)) if group else None)
    return medians[0], medians[1], medians[2]
