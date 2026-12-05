"""Reference-video typography learning (typography spec section 13).

Given a *local* reference video, estimate the typography of the
captions burned into it — approximately, and honestly. Every field of
the estimate carries either a numeric confidence or an explicit
``not_measurable`` / ``uncertain`` marker. The estimator NEVER claims
an exact font match: it classifies what pixels can support (weight
class from stroke density, width class from glyph geometry, colours
from pixel clusters, position/size from the detected caption block)
and then lists the closest *bundled* registry families for those
attributes, with scores. Serif/sans classification and case usage
cannot be measured reliably from downscaled pixels, so they are
recorded as ``uncertain`` rather than guessed.

Method (numpy only, no new dependencies):
- Sample frames at a spread of timestamps (ffmpeg single-frame
  extraction to rawvideo, the same transport ``analyze.py`` uses).
- A pixel is a *text candidate* when it differs strongly from its
  8x8-block local background and is very bright or very dark — the
  signature of caption glyphs and their outlines.
- Caption rows persist across frames while gameplay moves, so the
  per-row candidate density is aggregated at the 75th percentile
  across frames; the strongest contiguous row block is the caption
  block. Colours come from the median frame's bright/dark candidate
  clusters inside the block.
- A background box is detected by *darkening*: a translucent black
  box halves the luminance of whatever is behind it, so non-text
  pixels inside the block are compared against a coarse (32 px)
  local background estimate.

Words-per-caption and caption duration are only measurable when a
transcript with word timings is supplied by the caller (e.g. one of
our own renders, whose captions are known); otherwise they are
``not_measurable`` — never invented.

Approval flow: an estimate is inert data. Only
``approve_estimate`` — given explicit user corrections — saves
anything, and what it saves is a Stage 5 typography profile plus a
Stage 6-format caption preset document built from the *corrected*
values.
"""
from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np

from .font_library import bundled_entries
from .font_registry import FontRegistry
from .media import probe_file
from .typography_profiles import TypographyProfileStore, build_profile, slugify

ESTIMATE_KIND = "reference_typography_estimate"
_SAMPLE_COUNT = 10
_MAX_WIDTH = 854
# Glyph cap height is typically ~0.70 of the font size for the Latin
# faces in the bundled library; the estimate divides by it and the
# confidence reflects that this is an assumption, not a measurement.
_CAP_HEIGHT_RATIO = 0.70


def _field(value, confidence: float | None, status: str = "measured") -> dict:
    return {"value": value, "confidence": confidence, "status": status}


def _not_measurable(reason: str) -> dict:
    return {"value": None, "confidence": None, "status": "not_measurable", "reason": reason}


def _uncertain(reason: str) -> dict:
    return {"value": None, "confidence": None, "status": "uncertain", "reason": reason}


# ---------------------------------------------------------------------------
# Frame sampling
# ---------------------------------------------------------------------------


def _sample_frames(path: Path, duration_ms: int, width: int, height: int) -> list[np.ndarray]:
    """Frames at a spread of timestamps, decoded to RGB arrays."""
    scale_w = min(width, _MAX_WIDTH)
    scale_h = max(2, int(round(height * scale_w / width)))
    if duration_ms <= 0:
        times = [0]
    else:
        start = duration_ms * 0.10
        end = duration_ms * 0.92
        times = [int(start + (end - start) * i / max(1, _SAMPLE_COUNT - 1)) for i in range(_SAMPLE_COUNT)]
    frames = []
    for ms in times:
        cmd = [
            "ffmpeg", "-v", "error", "-nostdin",
            "-ss", f"{ms / 1000:.3f}", "-i", str(path),
            "-frames:v", "1", "-vf", f"scale={scale_w}:{scale_h}",
            "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
        ]
        proc = subprocess.run(cmd, capture_output=True, check=False)
        expected = scale_w * scale_h * 3
        if proc.returncode == 0 and len(proc.stdout) >= expected:
            frames.append(np.frombuffer(proc.stdout[:expected], dtype=np.uint8).reshape(scale_h, scale_w, 3).astype(np.float64))
    return frames


def _local_background(gray: np.ndarray, block: int) -> np.ndarray:
    h, w = gray.shape
    hh, ww = (h // block) * block, (w // block) * block
    cropped = gray[:hh, :ww]
    means = cropped.reshape(hh // block, block, ww // block, block).mean(axis=(1, 3))
    return np.repeat(np.repeat(means, block, axis=0), block, axis=1)


def _candidate_mask(frame: np.ndarray) -> np.ndarray:
    gray = frame.mean(axis=2)
    bg = _local_background(gray, 8)
    hh, ww = bg.shape
    gray = gray[:hh, :ww]
    contrast = np.abs(gray - bg)
    return (contrast > 45) & ((gray > 170) | (gray < 60))


# ---------------------------------------------------------------------------
# Block analysis
# ---------------------------------------------------------------------------


def _find_caption_block(frames: list[np.ndarray]) -> dict | None:
    if not frames:
        return None
    masks = [_candidate_mask(frame) for frame in frames]
    h = min(mask.shape[0] for mask in masks)
    w = min(mask.shape[1] for mask in masks)
    masks = [mask[:h, :w] for mask in masks]
    row_density = np.percentile(np.stack([mask.mean(axis=1) for mask in masks]), 75, axis=0)
    peak = float(row_density.max()) if row_density.size else 0.0
    if peak < 0.02:
        return None
    threshold = max(0.008, peak * 0.12)
    rows = np.where(row_density > threshold)[0]
    groups: list[tuple[int, int]] = []
    start = prev = int(rows[0])
    for row in rows[1:]:
        row = int(row)
        if row - prev > 3:
            groups.append((start, prev))
            start = row
        prev = row
    groups.append((start, prev))
    groups = [(a, b) for a, b in groups if 0.02 * h < (b - a + 1) < 0.35 * h]
    if not groups:
        return None
    a, b = max(groups, key=lambda ab: float(row_density[ab[0] : ab[1] + 1].sum()))
    return {"top": a, "bottom": b, "height": b - a + 1, "frame_height": h, "frame_width": w, "peak_density": peak}


def _analyse_block(frames: list[np.ndarray], block: dict) -> dict:
    median = np.median(np.stack(frames), axis=0)
    h, w = block["frame_height"], block["frame_width"]
    median = median[:h, :w]
    a, b = block["top"], block["bottom"]
    sub = median[a : b + 1]
    gray = sub.mean(axis=2)
    hh, ww = (gray.shape[0] // 8) * 8, (gray.shape[1] // 8) * 8
    gray_c = gray[:hh, :ww]
    sub_c = sub[:hh, :ww]
    bg = _local_background(gray_c, 8)
    contrast = np.abs(gray_c - bg)
    cand = (contrast > 45) & ((gray_c > 170) | (gray_c < 60))
    bright = cand & (gray_c > 170)
    dark = cand & (gray_c < 60)

    def mean_colour(mask: np.ndarray) -> list[int] | None:
        if int(mask.sum()) < 10:
            return None
        return [int(round(float(channel))) for channel in sub_c[mask].mean(axis=0)]

    # Stroke density: average bright-run length relative to block height.
    runs: list[int] = []
    for r in range(bright.shape[0]):
        run = 0
        for value in bright[r]:
            if value:
                run += 1
            elif run:
                runs.append(run)
                run = 0
        if run:
            runs.append(run)
    run_ratio = float(np.mean(runs)) / block["height"] if runs else 0.0

    # Glyph width: column clusters of candidate pixels; the average
    # cluster width relative to block height is the advance proxy.
    col_has = cand.any(axis=0)
    clusters: list[int] = []
    run = 0
    for value in col_has:
        if value:
            run += 1
        elif run:
            clusters.append(run)
            run = 0
    if run:
        clusters.append(run)
    clusters = [c for c in clusters if c >= 2]
    # Column clusters only separate glyphs when letters do not touch;
    # tight display faces merge whole words into one cluster, and a
    # word's width says nothing about glyph width. Clusters much
    # wider than the text height are merged letter groups, so the
    # width ratio uses the median of glyph-sized clusters only, and
    # only when at least half the clusters are glyph-sized.
    glyph_widths = [c for c in clusters if c <= 1.2 * block["height"]]
    if len(glyph_widths) >= 8 and len(glyph_widths) >= 0.5 * len(clusters):
        width_ratio = float(np.median(glyph_widths)) / block["height"]
    else:
        width_ratio = None

    # Box detection by edge darkening. A caption background box is a
    # rectangle that extends a few pixels beyond the glyphs, so the
    # strips immediately above/below the caption block are darkened
    # relative to strips a little farther away. (Comparing the
    # block's interior against a coarse background does NOT work:
    # outlines and shadows darken the interior of unboxed captions
    # too — measured false positives of 0.42-0.63 on unboxed renders
    # during Stage 9 calibration.)
    full_gray = median.mean(axis=2)
    full_mask = _candidate_mask(median)
    block_rows = full_mask[block["top"] : block["bottom"] + 1]
    cols = np.where(block_rows.any(axis=0))[0]
    box = {"present": False, "darkening": None}
    if len(cols) > 5:
        c0, c1 = int(cols.min()), int(cols.max())
        fh = full_gray.shape[0]

        def strip(r0: int, r1: int) -> float | None:
            r0, r1 = max(0, r0), min(fh, r1)
            if r1 - r0 < 2:
                return None
            return float(full_gray[r0:r1, c0 : c1 + 1].mean())

        a, b = block["top"], block["bottom"]
        near = [v for v in (strip(a - 6, a), strip(b + 1, b + 7)) if v is not None]
        far = [v for v in (strip(a - 26, a - 8), strip(b + 9, b + 27)) if v is not None]
        if near and far and float(np.mean(far)) > 1:
            darkening = float(1.0 - np.mean(near) / np.mean(far))
            box = {"present": bool(darkening > 0.15), "darkening": round(darkening, 3)}

    return {
        "text_colour": mean_colour(bright),
        "outline_colour": mean_colour(dark),
        "bright_count": int(bright.sum()),
        "dark_count": int(dark.sum()),
        "run_ratio": run_ratio,
        "width_ratio": width_ratio,
        "glyph_clusters": len(clusters),
        "box": box,
        "col_extent": (int(cols.min()), int(cols.max())) if len(cols) else None,
    }


def _temporal_persistence(frames: list[np.ndarray], block: dict) -> dict:
    """How static the block's candidate mask is across distant frames.

    Captions change: different words at different times, so the glyph
    mask inside the caption block differs between frames sampled far
    apart. A HUD element does not change: its mask is nearly identical
    in every frame. The median IoU of the block mask between
    first-third and last-third frames was tried (Phase 3B) as the
    discrimination for the known false positive where a persistent
    game HUD matched the caption-block signature — and measured
    inconclusive on both ground truths (HUD over moving gameplay:
    IoU 0.24; one long-held caption: IoU 0.71). It is recorded as
    evidence; callers must not treat it as a HUD/caption verdict.
    """
    masks = [_candidate_mask(frame) for frame in frames]
    h = min(mask.shape[0] for mask in masks)
    w = min(mask.shape[1] for mask in masks)
    top, bottom = int(block["top"]), int(block["bottom"])
    if bottom >= h or len(masks) < 4:
        return {"distant_mask_iou": None, "static": None, "reason": "too few comparable frames for a persistence measurement"}
    blocks = [mask[:h, :w][top : bottom + 1] for mask in masks]
    third = max(1, len(blocks) // 3)
    ious = []
    for early in blocks[:third]:
        for late in blocks[-third:]:
            union = int(np.logical_or(early, late).sum())
            if union <= 0:
                continue
            ious.append(float(np.logical_and(early, late).sum()) / union)
    if not ious:
        return {"distant_mask_iou": None, "static": None, "reason": "caption block masks were empty in the sampled frames"}
    median_iou = float(np.median(ious))
    return {
        "distant_mask_iou": round(median_iou, 4),
        "static": bool(median_iou > 0.6),
        "method": "block_mask_iou_first_vs_last_third_frames",
    }


# ---------------------------------------------------------------------------
# Classification + candidate matching
# ---------------------------------------------------------------------------


def _weight_class(run_ratio: float) -> str:
    if run_ratio < 0.09:
        return "regular"
    if run_ratio <= 0.17:
        return "bold"
    return "heavy"


def _width_class(width_ratio: float) -> str:
    if width_ratio < 0.55:
        return "condensed"
    if width_ratio > 0.95:
        return "wide"
    return "normal"


def _family_attributes(entry: dict) -> dict:
    weights = [int(w) for w in entry.get("weights") or [] if isinstance(w, (int, float))]
    tags = {str(t).casefold() for t in entry.get("ai_tags") or []}
    name = entry["family"].casefold()
    # Effective weights the family can actually render at: its listed
    # weights, plus — for a single-weight display face tagged bold —
    # the bold rendering its one file produces when the renderer sets
    # the bold flag (e.g. Anton ships one 400 file and renders bold).
    effective = list(weights) or [400]
    if len(effective) == 1 and ("bold" in tags or "black" in tags):
        effective.append(700)
    if "condensed" in name or "condensed" in tags:
        width = "condensed"
    elif "wide" in name or "expanded" in name:
        width = "wide"
    else:
        width = "normal"
    return {"effective_weights": effective, "width": width, "tags": tags}


def candidate_families(registry: FontRegistry, classification: dict, limit: int = 5) -> list[dict]:
    """Closest *bundled* families for the measured attributes.

    Bundled only: verified redistributable with files in the library
    (``font_library.bundled_entries``). Detect-only and
    not-yet-downloaded families are never proposed as the learned
    style's font, because Splice could not render with them from its
    own library.
    """
    weight_class = classification.get("weight_class")
    width_class = classification.get("width_class")
    target_weight = {"light": 300, "regular": 400, "bold": 700, "heavy": 900}.get(weight_class or "", 400)
    scored = []
    for entry in bundled_entries(registry):
        attrs = _family_attributes(entry)
        # Closest effective weight: a family that offers the measured
        # weight anywhere in its range matches it, however wide its
        # full range is.
        weight_gap = min(abs(w - target_weight) for w in attrs["effective_weights"])
        weight_score = max(0.0, 1.0 - weight_gap / 600.0)
        if width_class is None:
            width_score = 0.4  # width unmeasured: neutral for everyone
        elif attrs["width"] == width_class:
            width_score = 1.0
        elif width_class == "normal" or attrs["width"] == "normal":
            width_score = 0.4
        else:
            width_score = 0.0
        score = round(0.65 * weight_score + 0.35 * width_score, 4)
        scored.append(
            {
                "family": entry["family"],
                "registry_id": entry["id"],
                "score": score,
                "closest_weight": min(attrs["effective_weights"], key=lambda w: abs(w - target_weight)),
                "width_class": attrs["width"],
                "resolution": "bundled",
            }
        )
    scored.sort(key=lambda item: (-item["score"], item["family"]))
    return scored[:limit]


# ---------------------------------------------------------------------------
# The estimator
# ---------------------------------------------------------------------------


def estimate_reference_typography(
    path: Path,
    registry: FontRegistry | None = None,
    known_captions: list[dict] | None = None,
) -> dict:
    """Estimate the burned-in caption typography of a local video file.

    ``known_captions`` — optional list of {text, start_ms, end_ms}
    for references whose captions are known (e.g. our own renders);
    only then are words-per-caption and caption duration measured.
    """
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"reference video not found: {path}")
    registry = registry or FontRegistry.load_default()
    probe = probe_file(path)
    width = int(probe.get("width") or 0)
    height = int(probe.get("height") or 0)
    duration_ms = int(probe.get("duration_ms") or 0)
    if not width or not height:
        raise ValueError("reference has no video stream to analyse")
    frames = _sample_frames(path, duration_ms, width, height)
    block = _find_caption_block(frames)
    temporal = _temporal_persistence(frames, block) if block is not None else None

    estimate: dict = {
        "kind": ESTIMATE_KIND,
        "source": {"path": str(path), "width": width, "height": height, "duration_ms": duration_ms},
        "exact_font_match_claimed": False,
        "caption_detected": block is not None,
        "temporal_persistence": temporal,
        # Whether the block's glyph mask is static across distant
        # frames. Recorded as evidence only: Phase 3B measured it on
        # both ground truths and it does NOT separate HUD from
        # captions (a HUD over moving gameplay changes; a long-held
        # caption is static). No verdict is derived from it.
        "block_mask_static": bool(temporal and temporal.get("static")),
    }
    if block is None:
        estimate["position"] = _not_measurable("no persistent high-contrast caption block found in the sampled frames")
        estimate["font_size"] = _not_measurable("no caption block detected")
        estimate["text_colour"] = _not_measurable("no caption block detected")
        estimate["outline_colour"] = _not_measurable("no caption block detected")
        estimate["background_box"] = _not_measurable("no caption block detected")
        estimate["classification"] = {
            "weight_class": _uncertain("no caption block detected"),
            "width_class": _uncertain("no caption block detected"),
            "style_class": _uncertain("serif/sans cannot be measured reliably from downscaled pixels"),
            "case_usage": _uncertain("letter case cannot be measured reliably without OCR"),
        }
        estimate["candidates"] = []
    else:
        stats = _analyse_block(frames, block)
        frame_h = block["frame_height"]
        height_fraction = block["height"] / frame_h
        bottom_margin_fraction = (frame_h - 1 - block["bottom"]) / frame_h
        if bottom_margin_fraction <= 0.34:
            alignment, vertical = 2, "bottom"
        elif block["top"] / frame_h <= 0.34:
            alignment, vertical = 8, "top"
        else:
            alignment, vertical = 5, "middle"
        estimate["position"] = _field(
            {
                "alignment": alignment,
                "vertical": vertical,
                "margin_v_fraction": round(bottom_margin_fraction, 4) if vertical == "bottom" else None,
                "block_top_fraction": round(block["top"] / frame_h, 4),
                "block_bottom_fraction": round((block["bottom"] + 1) / frame_h, 4),
            },
            0.8,
        )
        estimate["font_size"] = _field(
            {
                "text_height_fraction": round(height_fraction, 4),
                "approx_font_size_px": int(round(block["height"] / _CAP_HEIGHT_RATIO)),
                "at_resolution": f"{width}x{height}",
                "assumption": f"glyph height ~= {_CAP_HEIGHT_RATIO} x font size",
            },
            0.5,
        )
        estimate["text_colour"] = (
            _field("#%02X%02X%02X" % tuple(stats["text_colour"]), 0.85)
            if stats["text_colour"]
            else _not_measurable("no bright text-coloured candidate pixels in the caption block")
        )
        estimate["outline_colour"] = (
            _field("#%02X%02X%02X" % tuple(stats["outline_colour"]), 0.7)
            if stats["outline_colour"]
            else _not_measurable("no dark outline-coloured candidate pixels in the caption block")
        )
        box = stats["box"]
        estimate["background_box"] = _field(
            {"present": box["present"], "darkening": box["darkening"]},
            0.6 if box["darkening"] is not None else None,
            "measured" if box["darkening"] is not None else "not_measurable",
        )
        if box["darkening"] is None:
            estimate["background_box"] = _not_measurable("not enough plain background inside the caption block to test for a box")
        weight = _weight_class(stats["run_ratio"])
        if stats["width_ratio"] is None:
            width_field = _uncertain(
                "glyphs could not be separated into letter clusters (tight/merged letterforms); glyph width is not measurable"
            )
            width_class = None
        else:
            width_class = _width_class(stats["width_ratio"])
            width_field = _field(width_class, 0.45)
        estimate["classification"] = {
            "weight_class": _field(weight, 0.65),
            "width_class": width_field,
            "style_class": _uncertain("serif/sans cannot be measured reliably from downscaled pixels"),
            "case_usage": _uncertain("letter case cannot be measured reliably without OCR"),
            "stroke_run_ratio": round(stats["run_ratio"], 4),
            "glyph_width_ratio": round(stats["width_ratio"], 4) if stats["width_ratio"] is not None else None,
            "glyph_clusters": stats["glyph_clusters"],
        }
        estimate["candidates"] = candidate_families(
            registry,
            {"weight_class": weight, "width_class": width_class},
        )
    if known_captions:
        counts = [len(str(c.get("text") or "").split()) for c in known_captions if str(c.get("text") or "").strip()]
        durations = [
            (int(c["end_ms"]) - int(c["start_ms"])) / 1000.0
            for c in known_captions
            if c.get("end_ms") is not None and c.get("start_ms") is not None
        ]
        estimate["words_per_caption"] = (
            _field(round(sum(counts) / len(counts), 2), 0.95) if counts else _not_measurable("supplied captions have no text")
        )
        estimate["caption_duration_s"] = (
            _field(round(sum(durations) / len(durations), 2), 0.95)
            if durations
            else _not_measurable("supplied captions have no timings")
        )
        estimate["caption_source"] = "supplied_known_captions"
    else:
        estimate["words_per_caption"] = _not_measurable(
            "no transcript or known captions supplied; word counts cannot be read from pixels reliably"
        )
        estimate["caption_duration_s"] = _not_measurable(
            "no transcript or known captions supplied; caption timing cannot be read from sampled frames reliably"
        )
        estimate["caption_source"] = None
    return estimate


# ---------------------------------------------------------------------------
# Approval flow
# ---------------------------------------------------------------------------


def approve_estimate(
    estimate: dict,
    corrections: dict | None = None,
    *,
    name: str,
    store: TypographyProfileStore,
    registry: FontRegistry | None = None,
) -> dict:
    """Save an estimate as a reusable profile + preset — ONLY on approval.

    ``corrections`` may override: ``family`` (must be one of the
    estimate's candidate families, or any bundled family), colours,
    ``font_size_px``, ``background`` (bool). Without a family (from
    corrections or the top candidate) nothing is saved. The returned
    document records both the estimate and the corrections applied,
    so what was machine-guessed and what the user decided stay
    distinguishable.
    """
    if not isinstance(estimate, dict) or estimate.get("kind") != ESTIMATE_KIND:
        raise ValueError("not a reference typography estimate")
    if not estimate.get("caption_detected"):
        raise ValueError("cannot approve an estimate with no detected caption block")
    corrections = dict(corrections or {})
    registry = registry or FontRegistry.load_default()
    bundled = {entry["family"] for entry in bundled_entries(registry)}
    family = corrections.get("family")
    if family is None and estimate.get("candidates"):
        family = estimate["candidates"][0]["family"]
    if not family:
        raise ValueError("no font family chosen and the estimate has no candidates")
    if family not in bundled:
        raise ValueError(f"approved family {family!r} is not a bundled registry family")

    def estimated(field: str, key: str | None = None):
        record = estimate.get(field) or {}
        if record.get("status") != "measured":
            return None
        value = record.get("value")
        return value.get(key) if key and isinstance(value, dict) else value

    font_size = corrections.get("font_size_px") or estimated("font_size", "approx_font_size_px") or 48
    text_colour = corrections.get("text_colour") or estimated("text_colour") or "#FFFFFF"
    outline_colour = corrections.get("outline_colour") or estimated("outline_colour") or "#000000"
    box_value = estimated("background_box", "present")
    background = corrections.get("background")
    if background is None:
        background = bool(box_value)
    position = estimated("position") or {}
    height = int((estimate.get("source") or {}).get("height") or 0)
    margin_v = corrections.get("margin_v_px")
    if margin_v is None and position.get("margin_v_fraction") is not None and height:
        margin_v = int(round(position["margin_v_fraction"] * height))
    weight = (estimate.get("classification") or {}).get("weight_class", {}).get("value")

    preset = {
        "id": f"learned-{slugify(name)}",
        "name": f"{name} (learned from reference)",
        "category": "learned reference",
        "usage": "Typography learned from an approved reference-video estimate (Stage 9).",
        "style": {
            "font_family": family,
            "font_size": int(font_size),
            "bold": weight in ("bold", "heavy"),
            "color": text_colour,
            "highlight_color": text_colour,
            "outline": 4 if outline_colour else 0,
            "outline_color": outline_colour,
            "shadow": 1,
            "background": bool(background),
            "background_color": "#000000" if background else None,
            "alignment": int(position.get("alignment") or 2),
            "margin_v": int(margin_v) if margin_v is not None else 48,
            "text_transform": "none",
        },
        "animations": [],
        "learned_from_reference": {
            "source": estimate.get("source"),
            "corrections": corrections,
            "exact_font_match_claimed": False,
        },
    }
    # The preset must be a valid Stage 6-format document: its style
    # passes the same validation the renderer applies to presets.
    from .text_style import validate_style

    validate_style(dict(preset["style"]))
    profile = build_profile(
        registry,
        profile_id=f"typo-learned-{slugify(name)}",
        name=f"{name} — Learned Typography",
        kind="custom",
        primary=family,
        secondary=family,
        special=family,
        categories=["learned reference"],
        source="reference_learning",
        notes="Built from an approved reference-video typography estimate; the estimate is an approximation, not an exact font identification.",
    )
    saved = store.save_custom(profile, reason="approved reference typography estimate")
    return {"profile": saved, "preset": preset, "estimate": estimate, "corrections": corrections}
