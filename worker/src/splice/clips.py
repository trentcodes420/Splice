from __future__ import annotations

import copy
import re


def propose_windows(analysis: dict, profile: dict, count: int, target_ms: int, max_ms: int, rejected: list[dict] | None = None) -> list[dict]:
    duration = int(analysis["duration_ms"])
    if duration <= 0 or count <= 0:
        return []
    pad = int(profile.get("storytelling", {}).get("keep_context_ms") or 0)
    hook = 400
    limit = max(1500, min(int(max_ms), int(target_ms), duration))
    shots = _shots(analysis.get("cuts_ms") or [], duration)
    raw: list[dict] = []
    for start, end in shots:
        raw.append(_window(start - hook - pad, end + pad, duration, limit, analysis, "shot"))
    for index in range(len(shots) - 1):
        raw.append(_window(shots[index][0] - hook - pad, shots[index + 1][1] + pad, duration, limit, analysis, "pair"))
    for motion in analysis.get("motion") or []:
        mid = (int(motion["start_ms"]) + int(motion["end_ms"])) // 2
        raw.append(_window(mid - 700, mid + 800, duration, limit, analysis, "motion"))
    # Phase 4: candidate windows centred on the general gaming
    # detectors — broadband loud transients and excitement-proxy
    # speech segments are the strongest highlight evidence available.
    for transient in analysis.get("transients") or []:
        mid = (int(transient["start_ms"]) + int(transient["end_ms"])) // 2
        raw.append(_window(mid - 1200, mid + 1800, duration, limit, analysis, "transient"))
    for event in (analysis.get("excitement") or {}).get("events") or []:
        mid = (int(event["start_ms"]) + int(event["end_ms"])) // 2
        raw.append(_window(mid - 1200, mid + 1800, duration, limit, analysis, "excitement"))
    ranked = sorted(raw, key=lambda item: item["score"], reverse=True)
    kept: list[dict] = []
    for window in ranked:
        if any(_overlap_ratio(window, item) > 0.6 for item in kept):
            continue
        if any(_overlap_ratio(window, {"start_ms": int(item["start_ms"]), "end_ms": int(item["end_ms"])}) > 0.5 for item in rejected or []):
            continue
        kept.append(window)
        if len(kept) >= count:
            break
    for index, window in enumerate(kept, start=1):
        window["rank"] = index
    return kept


def slice_analysis(analysis: dict, start: int, end: int) -> dict:
    start = max(0, int(start))
    end = min(int(analysis["duration_ms"]), int(end))
    if end <= start:
        raise ValueError("empty clip window")
    cloned = copy.deepcopy(analysis)
    cloned["duration_ms"] = end - start
    cloned["silences"] = _shift_spans(analysis.get("silences") or [], start, end)
    cloned["motion"] = _shift_spans(analysis.get("motion") or [], start, end)
    cloned["transients"] = _shift_spans(analysis.get("transients") or [], start, end)
    excitement = copy.deepcopy(analysis.get("excitement") or {})
    if excitement:
        excitement["events"] = _shift_spans(excitement.get("events") or [], start, end)
        excitement["segments_scored"] = _shift_spans(excitement.get("segments_scored") or [], start, end)
        cloned["excitement"] = excitement
    activity = copy.deepcopy(analysis.get("speech_activity") or {})
    if activity:
        activity["segments"] = _shift_spans(activity.get("segments") or [], start, end)
        cloned["speech_activity"] = activity
    cloned["cuts_ms"] = [int(cut) - start for cut in analysis.get("cuts_ms") or [] if start < int(cut) < end]
    speech = analysis.get("speech") or {}
    cloned["speech"] = {
        "words": _shift_spans(speech.get("words") or [], start, end),
        "segments": _shift_spans(speech.get("segments") or [], start, end),
        "available": speech.get("available", False),
        "method": speech.get("method"),
    }
    return cloned


def offset_decision(decision: dict, origin: int) -> dict:
    if origin == 0:
        return decision
    decision["keep"] = [(start + origin, end + origin) for start, end in decision["keep"]]
    decision["removes"] = [(start + origin, end + origin) for start, end in decision["removes"]]
    for item in list(decision["zooms"]) + list(decision["effects"]):
        item["start_ms"] = int(item["start_ms"]) + origin
        item["end_ms"] = int(item["end_ms"]) + origin
    for operation in decision["operations"]:
        if operation.get("type") in {"RetainRange", "RemoveRange", "AddZoom", "AddEffect"}:
            operation["start_ms"] = int(operation["start_ms"]) + origin
            operation["end_ms"] = int(operation["end_ms"]) + origin
    return decision


def apply_model_decisions(windows: list[dict], payload: dict, model_id: str) -> tuple[list[dict], list[str]]:
    notes = []
    decisions = payload.get("decisions") if isinstance(payload, dict) else None
    if not isinstance(decisions, list):
        notes.append("The model returned no per-window decisions, so the measured ranking was kept.")
        return windows, notes
    kept = []
    for window in windows:
        match = _match_decision(window, decisions)
        if match is None:
            kept.append(window)
            continue
        if match.get("accept") is False:
            notes.append(
                f"The model rejected {window['start_ms']}–{window['end_ms']} ms. {match.get('reason') or 'No reason was given.'}"
            )
            continue
        updated = dict(window)
        updated["model"] = model_id
        if match.get("reason"):
            updated["reason"] = f"{window['reason']} Model note: {match['reason']}"
        allowed = _evidence_words(window)
        title = str(match.get("title") or "")
        description = str(match.get("description") or "")
        if title and not _outside_evidence(title, allowed):
            updated["title"] = title[:140]
        elif title:
            notes.append("A title was dropped because it added words that were not in the measured evidence.")
        if description and not _outside_evidence(description, allowed):
            updated["description"] = description[:500]
        elif description:
            notes.append("A description was dropped because it added words that were not in the measured evidence.")
        if isinstance(match.get("hashtags"), list):
            tags = []
            for tag in match["hashtags"][:8]:
                text = str(tag)[:40]
                if text and not _outside_evidence(text, allowed):
                    tags.append(text)
            updated["hashtags"] = tags
        kept.append(updated)
    invented = 0
    for decision in decisions:
        if not isinstance(decision, dict):
            continue
        if _match_decision({"start_ms": int(decision.get("start_ms") or -1), "end_ms": int(decision.get("end_ms") or -1)}, windows) is None:
            if "start_ms" in decision or "end_ms" in decision:
                invented += 1
    if invented:
        notes.append(f"Ignored {invented} model time range(s) that were not measured.")
    return kept, notes


def review_messages(windows: list[dict], instruction: str) -> list[dict]:
    summary = [
        {
            "start_ms": item["start_ms"],
            "end_ms": item["end_ms"],
            "score": item["score"],
            "reason": item["reason"],
            "evidence": item["evidence"],
        }
        for item in windows
    ]
    return [
        {
            "role": "system",
            "content": (
                "You review candidate short-form windows from one gaming recording. "
                "Return JSON {\"decisions\":[{\"start_ms\":0,\"end_ms\":0,\"accept\":true,\"title\":\"\",\"description\":\"\",\"hashtags\":[],\"reason\":\"\"}]}. "
                "Accept or reject only windows in the list. Do not invent times. "
                "Titles may describe only the evidence text. Do not claim virality, a joke, or a clutch unless those words are already in the evidence."
            ),
        },
        {
            "role": "user",
            "content": f"Instruction: {instruction or 'Find distinct moments.'}\nWindows: {summary}",
        },
    ]


def _window(start: int, end: int, duration: int, limit: int, analysis: dict, kind: str) -> dict:
    start = max(0, int(start))
    end = min(duration, int(end))
    if end - start > limit:
        middle = (start + end) // 2
        start = max(0, middle - limit // 2)
        end = min(duration, start + limit)
    if end - start < 800:
        end = min(duration, start + 800)
    silence = _interior_silence(start, end, analysis.get("silences") or [])
    cuts_inside = [cut for cut in analysis.get("cuts_ms") or [] if start + 150 < int(cut) < end - 150]
    if kind in ("motion", "transient", "excitement"):
        base = 0.15
        reason = f"The window is centred on a measured {kind} event."
        evidence = [kind]
    elif silence is not None:
        base = 0.92
        reason = (
            f"Measured content sits on both sides of a silence from {silence['start_ms']} to {silence['end_ms']} ms. "
            "The score is narrative completeness. It is not loudness and it is not an audience prediction."
        )
        evidence = ["silence", "shots"]
    elif cuts_inside or kind == "pair":
        base = 0.7
        reason = "The window covers more than one measured shot, so it can hold a setup and a later moment."
        evidence = ["shots"]
    else:
        base = 0.4
        reason = "The window is one measured shot."
        evidence = ["shot"]
    # Phase 4 composite highlight scoring. The old base heuristic is
    # kept but down-weighted (x0.35) and combined with per-event-type
    # points; every component is recorded in ``score_breakdown`` so a
    # rank is explainable. Event weights: excitement (proxy) and loud
    # transients carry the most, then motion, speech coverage, and
    # the narrative-silence structure. A window overlapping NO
    # recorded event scores at most 0.35 * 0.92 = 0.322, while any
    # window overlapping at least one event is floored at 0.5 — so
    # filler features alone can never outrank an event window.
    breakdown = _score_breakdown(start, end, analysis, base, silence is not None)
    score = breakdown["total"]
    notes = []
    if breakdown["transient_points"] > 0:
        notes.append(f"{breakdown['transient_count']} loud transient(s) inside")
    if breakdown["excitement_points"] > 0:
        notes.append(f"{breakdown['excitement_count']} excitement-proxy segment(s) inside")
    if breakdown["speech_points"] > 0:
        notes.append("speech covers part of the window")
    if breakdown["motion_points"] > 0 and kind != "motion":
        notes.append("motion overlaps the window")
    if notes:
        reason = f"{reason} Events: {'; '.join(notes)}."
        for tag in ("transient", "excitement", "speech", "motion"):
            if breakdown[f"{tag}_points"] > 0 and tag not in evidence:
                evidence = evidence + [tag]
    return {
        "start_ms": start,
        "end_ms": end,
        "score": round(score, 3),
        "reason": reason,
        "confidence": round(score, 3),
        "score_breakdown": breakdown,
        "model": "deterministic",
        "evidence": evidence,
        "kind": kind,
        "title": None,
        "description": None,
        "hashtags": [],
    }


def _overlap_ms(start: int, end: int, span: dict) -> int:
    return max(0, min(end, int(span["end_ms"])) - max(start, int(span["start_ms"])))


def _score_breakdown(start: int, end: int, analysis: dict, base: float, has_interior_silence: bool) -> dict:
    """Composite highlight score components for one window.

    Weights (points, before the event floor): transient 0.5 each
    (cap 1.0), excitement 0.6 x confidence each (cap 1.0), speech
    0.3 x coverage fraction, motion 0.3 when any motion overlaps,
    interior silence 0.25 (narrative structure). Base heuristic
    contributes 0.35 x base. Any window with at least one event
    component is floored at 0.5, above the 0.322 ceiling of a
    no-event window.
    """
    transients = [t for t in analysis.get("transients") or [] if _overlap_ms(start, end, t) > 0]
    excitements = [e for e in (analysis.get("excitement") or {}).get("events") or [] if _overlap_ms(start, end, e) > 0]
    speech_segments = (analysis.get("speech_activity") or {}).get("segments") or (analysis.get("speech") or {}).get("segments") or []
    speech_overlap = sum(_overlap_ms(start, end, s) for s in speech_segments)
    speech_coverage = speech_overlap / max(1, end - start)
    motion_hit = any(_overlap_ms(start, end, m) > 0 for m in analysis.get("motion") or [])
    transient_points = min(1.0, 0.5 * len(transients))
    excitement_points = min(1.0, sum(0.6 * float(e.get("confidence") or 0.5) for e in excitements))
    speech_points = 0.3 * min(1.0, speech_coverage)
    motion_points = 0.3 if motion_hit else 0.0
    silence_points = 0.25 if has_interior_silence else 0.0
    base_weighted = 0.35 * base
    raw = base_weighted + transient_points + excitement_points + speech_points + motion_points + silence_points
    has_event = any(value > 0 for value in (transient_points, excitement_points, speech_points, motion_points, silence_points))
    floor_applied = bool(has_event and raw < 0.5)
    total = max(raw, 0.5) if has_event else raw
    return {
        "base": round(base, 3),
        "base_weighted": round(base_weighted, 3),
        "transient_points": round(transient_points, 3),
        "transient_count": len(transients),
        "excitement_points": round(excitement_points, 3),
        "excitement_count": len(excitements),
        "speech_points": round(speech_points, 3),
        "speech_coverage": round(speech_coverage, 3),
        "motion_points": round(motion_points, 3),
        "silence_points": round(silence_points, 3),
        "event_floor_applied": floor_applied,
        "total": round(total, 3),
    }


def _shots(cuts: list, duration: int) -> list[tuple[int, int]]:
    points = [0]
    for cut in sorted(int(item) for item in cuts):
        if 0 < cut < duration and cut != points[-1]:
            points.append(cut)
    points.append(duration)
    return [(points[index], points[index + 1]) for index in range(len(points) - 1) if points[index + 1] > points[index]]


def _interior_silence(start: int, end: int, silences: list[dict]) -> dict | None:
    for span in silences:
        left, right = int(span["start_ms"]), int(span["end_ms"])
        if left >= start + 200 and right <= end - 200 and right - left >= 300:
            return span
    return None


def _overlap_ratio(left: dict, right: dict) -> float:
    start = max(int(left["start_ms"]), int(right["start_ms"]))
    end = min(int(left["end_ms"]), int(right["end_ms"]))
    if end <= start:
        return 0.0
    shorter = min(int(left["end_ms"]) - int(left["start_ms"]), int(right["end_ms"]) - int(right["start_ms"]))
    if shorter <= 0:
        return 0.0
    return (end - start) / shorter


def _shift_spans(items: list[dict], start: int, end: int) -> list[dict]:
    shifted = []
    for item in items:
        left, right = int(item["start_ms"]), int(item["end_ms"])
        if right <= start or left >= end:
            continue
        copied = dict(item)
        copied["start_ms"] = max(0, left - start)
        copied["end_ms"] = min(end - start, right - start)
        if copied["end_ms"] > copied["start_ms"]:
            shifted.append(copied)
    return shifted


def _evidence_words(window: dict) -> set[str]:
    text = " ".join([str(window.get("reason") or "")] + [str(item) for item in window.get("evidence") or []])
    return set(re.findall(r"[a-z0-9]+", text.lower()))


def _outside_evidence(text: str, allowed: set[str]) -> list[str]:
    skip = {"with", "from", "that", "this", "into", "over", "under", "after", "before", "between", "moment", "window", "short", "clip"}
    return [word for word in re.findall(r"[a-z0-9]+", text.lower()) if len(word) > 3 and word not in allowed and word not in skip]


def _match_decision(window: dict, decisions: list) -> dict | None:
    for decision in decisions:
        if not isinstance(decision, dict) or "start_ms" not in decision or "end_ms" not in decision:
            continue
        if abs(int(decision["start_ms"]) - int(window["start_ms"])) <= 200 and abs(int(decision["end_ms"]) - int(window["end_ms"])) <= 200:
            return decision
    return None
