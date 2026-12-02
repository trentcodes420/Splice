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
    if kind == "motion":
        score = 0.15
        reason = "The window is a motion spike. It is ranked below a window that has content on both sides of a change."
        evidence = ["motion"]
    elif silence is not None:
        score = 0.92
        reason = (
            f"Measured content sits on both sides of a silence from {silence['start_ms']} to {silence['end_ms']} ms. "
            "The score is narrative completeness. It is not loudness and it is not an audience prediction."
        )
        evidence = ["silence", "shots"]
    elif cuts_inside or kind == "pair":
        score = 0.7
        reason = "The window covers more than one measured shot, so it can hold a setup and a later moment."
        evidence = ["shots"]
    else:
        score = 0.4
        reason = "The window is one measured shot."
        evidence = ["shot"]
    return {
        "start_ms": start,
        "end_ms": end,
        "score": round(score, 3),
        "reason": reason,
        "confidence": score,
        "model": "deterministic",
        "evidence": evidence,
        "kind": kind,
        "title": None,
        "description": None,
        "hashtags": [],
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
