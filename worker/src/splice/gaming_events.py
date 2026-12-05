"""General gaming detectors (Phase 4 — gaming brain).

Game-agnostic event detectors that sit on top of the measured
analysis in ``splice.analyze``. There is no game database and no
per-title logic anywhere in this module (per GAMING_INTELLIGENCE.md):
every detector works from signal statistics of the clip itself.

Detectors here:

- **Loud transients** (``detect_transients``): abrupt broadband
  energy spikes — explosions, shots, impacts, big hits — from
  spectral flux at 10 ms resolution. A candidate must be an isolated
  flux spike, must raise the broadband level by >= 5 dB against the
  preceding 200 ms, and must carry flux in at least 3 of 4 frequency
  bands (a narrowband beep or a single instrument note is not a
  broadband hit). Sustained loudness alone never fires: a constant
  loud passage has no flux spike and no level jump.

- **Excitement proxy** (``detect_excitement``): a *statistical proxy*
  over VAD speech segments. Each segment's speech-band energy and
  median F0 are compared to the same speaker's own baseline (median
  across that speaker's segments). A segment that is much louder AND
  higher-pitched than that speaker's baseline is scored as a possible
  reaction/hype moment. This is a proxy, not emotion recognition: it
  is labelled ``experimental`` and its confidence is capped low
  wherever it is recorded. It cannot tell excitement from anger, a
  raised voice over game noise, or a different microphone distance.

- **HUD text / OCR** (``detect_hud_text``): full-frame OCR over
  sparse frame samples with tesseract, when the binary is present.
  Any text found is recorded verbatim as a ``hud_text`` event with
  word positions; nothing interprets what the text means or what
  game it belongs to. When tesseract is absent the pass is recorded
  as deferred with the reason — no OCR stack is installed implicitly.
"""
from __future__ import annotations

import shutil
import subprocess
import tempfile
from pathlib import Path

import numpy as np

from splice.vad import SAMPLE_RATE, decode_mono_16k

# ------------------------------------------------------------------
# Loud transients
# ------------------------------------------------------------------

_TRANSIENT_WIN = 512  # 32 ms at 16 kHz
_TRANSIENT_HOP = 160  # 10 ms
_BAND_EDGES_HZ = (20.0, 200.0, 1000.0, 4000.0, 8000.0)
_MIN_JUMP_DB = 5.0
_MIN_BANDS = 3
_MERGE_MS = 200


def _frame_spectra(samples: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """(per-frame band magnitudes [frames x 4], per-frame RMS dB,
    per-frame total positive spectral flux inputs = magnitude matrix)."""
    if samples.size < _TRANSIENT_WIN:
        return np.zeros((0, 4)), np.array([]), np.zeros((0, 0))
    count = 1 + (samples.size - _TRANSIENT_WIN) // _TRANSIENT_HOP
    window = np.hanning(_TRANSIENT_WIN)
    freqs = np.fft.rfftfreq(_TRANSIENT_WIN, d=1.0 / SAMPLE_RATE)
    band_index = np.digitize(freqs, _BAND_EDGES_HZ) - 1  # 0..4; 4 == >8k (none at 16k sr)
    magnitudes = np.empty((count, len(freqs)))
    rms_db = np.empty(count)
    for i in range(count):
        frame = samples[i * _TRANSIENT_HOP : i * _TRANSIENT_HOP + _TRANSIENT_WIN]
        magnitudes[i] = np.abs(np.fft.rfft(frame * window))
        rms_db[i] = 20 * np.log10(max(float(np.sqrt(np.mean(frame**2))), 1e-9))
    band_mag = np.zeros((count, 4))
    for band in range(4):
        mask = band_index == band
        if mask.any():
            band_mag[:, band] = magnitudes[:, mask].sum(axis=1)
    return band_mag, rms_db, magnitudes


def detect_transients(path) -> list[dict]:
    """Broadband loud-transient events in a media file's audio.

    Returns a list of {start_ms, end_ms, confidence, score,
    jump_db, bands, detector}. Empty when the audio is missing or no
    frame clears every gate. Never raises on missing audio.
    """
    samples = decode_mono_16k(Path(path))
    if samples.size < _TRANSIENT_WIN * 4:
        return []
    band_mag, rms_db, _mags = _frame_spectra(samples)
    if band_mag.shape[0] < 10:
        return []
    hop_ms = 1000 * _TRANSIENT_HOP / SAMPLE_RATE  # 10 ms
    # Positive spectral flux per band and in total.
    diffs = np.diff(band_mag, axis=0)
    flux_band = np.maximum(diffs, 0.0)
    flux = flux_band.sum(axis=1)  # flux[i] is the change into frame i+1
    if flux.size < 5:
        return []
    median = float(np.median(flux))
    mad_sigma = 1.4826 * float(np.median(np.abs(flux - median)))
    flux_threshold = median + 10 * mad_sigma
    band_median = np.median(flux_band, axis=0)
    candidates: list[dict] = []
    for i in range(1, flux.size):
        value = float(flux[i])
        if value < flux_threshold or value <= 0:
            continue
        # Isolated local maximum within +-50 ms.
        lo, hi = max(0, i - 5), min(flux.size, i + 6)
        if value < flux[lo:hi].max() - 1e-9:
            continue
        frame = i + 1  # frame whose onset this flux describes
        # Level jump against the preceding ~200 ms (20 frames).
        before = rms_db[max(0, frame - 22) : max(1, frame - 2)]
        if before.size == 0:
            continue
        jump_db = float(rms_db[frame] - np.median(before))
        if jump_db < _MIN_JUMP_DB:
            continue
        # Broadband: flux must be present in at least _MIN_BANDS bands,
        # each above that band's own typical flux.
        active_bands = int(sum(1 for b in range(4) if flux_band[i, b] > max(band_median[b], 0.05 * value)))
        if active_bands < _MIN_BANDS:
            continue
        exceed = (value - median) / mad_sigma if mad_sigma > 1e-9 else 20.0
        candidates.append(
            {
                "frame": frame,
                "flux": value,
                "exceed_sigma": float(exceed),
                "jump_db": jump_db,
                "bands": active_bands,
            }
        )
    # Merge candidates closer than _MERGE_MS, keeping the strongest.
    candidates.sort(key=lambda c: -c["flux"])
    kept: list[dict] = []
    for cand in candidates:
        at_ms = cand["frame"] * hop_ms
        if any(abs(at_ms - other["start_ms"]) < _MERGE_MS for other in kept):
            continue
        # Event end: while the level stays within 20 dB of the onset
        # frame's level, capped at 1000 ms.
        peak_db = float(rms_db[cand["frame"]])
        end_frame = cand["frame"]
        limit = min(rms_db.size, cand["frame"] + int(1000 / hop_ms))
        while end_frame + 1 < limit and rms_db[end_frame + 1] > peak_db - 20.0:
            end_frame += 1
        confidence = min(0.9, 0.55 + 0.35 * min(1.0, cand["exceed_sigma"] / 20.0))
        kept.append(
            {
                "start_ms": int(round(at_ms)),
                "end_ms": int(round(max(at_ms + hop_ms, (end_frame + 1) * hop_ms))),
                "confidence": round(confidence, 3),
                "score": round(float(cand["flux"]), 3),
                "jump_db": round(cand["jump_db"], 2),
                "bands": cand["bands"],
                "detector": "spectral_flux_transient",
            }
        )
    kept.sort(key=lambda c: c["start_ms"])
    return kept


# ------------------------------------------------------------------
# Excitement proxy over speech segments
# ------------------------------------------------------------------

_EXCITE_MIN_SEGMENTS_PER_BASELINE = 3
_EXCITE_ENERGY_DB = 6.0
_EXCITE_SEMITONES = 2.0
_EXCITE_CONFIDENCE_CAP = 0.65

EXCITEMENT_METHOD = "speech_excitement_proxy"  # energy + F0 (pitch) proxy; see EXCITEMENT_NOTE
EXCITEMENT_NOTE = (
    "PROXY: segment energy + pitch rise against the same speaker's own baseline. "
    "This is not emotion recognition — a louder, higher segment can be excitement, "
    "anger, shouting over game noise, or a microphone change. Experimental; "
    "real-world accuracy is unproven."
)


def _bandpassed(samples: np.ndarray, lo_hz: float = 300.0, hi_hz: float = 3400.0) -> np.ndarray:
    if samples.size == 0:
        return samples
    spectrum = np.fft.rfft(samples)
    freqs = np.fft.rfftfreq(samples.size, d=1.0 / SAMPLE_RATE)
    spectrum[(freqs < lo_hz) | (freqs > hi_hz)] = 0.0
    return np.fft.irfft(spectrum, n=samples.size)


def score_speech_segments(samples: np.ndarray, segments: list[dict]) -> list[dict]:
    """Per-segment excitement scores against per-speaker baselines.

    ``segments`` items carry start_ms/end_ms and optionally
    ``speaker``. Returns one scored record per usable segment with
    the raw measurements and the deltas, whether or not it crosses
    the event threshold — callers (and tests) can see the ranking.
    """
    from splice.speakers import f0_statistics

    band = _bandpassed(samples)
    scored: list[dict] = []
    for seg in segments:
        start_ms, end_ms = int(seg["start_ms"]), int(seg["end_ms"])
        if end_ms - start_ms < 300:
            continue
        a = int(start_ms * SAMPLE_RATE / 1000)
        b = min(band.size, int(end_ms * SAMPLE_RATE / 1000))
        if b - a < int(0.3 * SAMPLE_RATE):
            continue
        band_slice = band[a:b]
        raw_slice = samples[a:b]
        rms = float(np.sqrt(np.mean(band_slice**2))) if band_slice.size else 0.0
        energy_db = 20 * np.log10(max(rms, 1e-9))
        f0_stats = f0_statistics(raw_slice)
        median_f0 = float(np.exp(f0_stats[0])) if f0_stats[0] > 0 else None
        scored.append(
            {
                "start_ms": start_ms,
                "end_ms": end_ms,
                "speaker": seg.get("speaker") or "ALL",
                "energy_db": round(energy_db, 2),
                "median_f0_hz": round(median_f0, 1) if median_f0 else None,
            }
        )
    groups: dict[str, list[dict]] = {}
    for item in scored:
        groups.setdefault(item["speaker"], []).append(item)
    global_db = float(np.median([s["energy_db"] for s in scored])) if scored else None
    global_f0 = float(np.median([s["median_f0_hz"] for s in scored if s["median_f0_hz"]])) if any(s["median_f0_hz"] for s in scored) else None
    for speaker, members in groups.items():
        if len(members) >= _EXCITE_MIN_SEGMENTS_PER_BASELINE:
            base_db = float(np.median([s["energy_db"] for s in members]))
            f0_values = [s["median_f0_hz"] for s in members if s["median_f0_hz"]]
            base_f0 = float(np.median(f0_values)) if f0_values else None
            baseline_source = "speaker"
        else:
            base_db, base_f0, baseline_source = global_db, global_f0, "global_fallback"
        for item in members:
            item["baseline_energy_db"] = round(base_db, 2) if base_db is not None else None
            item["baseline_f0_hz"] = round(base_f0, 1) if base_f0 else None
            item["baseline_source"] = baseline_source
            item["energy_excess_db"] = round(item["energy_db"] - base_db, 2) if base_db is not None else None
            if item["median_f0_hz"] and base_f0:
                item["pitch_rise_semitones"] = round(12 * float(np.log2(item["median_f0_hz"] / base_f0)), 2)
            else:
                item["pitch_rise_semitones"] = None
            excess = item["energy_excess_db"] or 0.0
            rise = item["pitch_rise_semitones"] or 0.0
            item["excitement_score"] = round(max(0.0, excess / _EXCITE_ENERGY_DB) + max(0.0, rise / _EXCITE_SEMITONES), 3)
            item["is_event"] = bool(
                item["energy_excess_db"] is not None
                and item["energy_excess_db"] >= _EXCITE_ENERGY_DB
                and item["pitch_rise_semitones"] is not None
                and item["pitch_rise_semitones"] >= _EXCITE_SEMITONES
            )
            if item["is_event"]:
                item["confidence"] = round(min(_EXCITE_CONFIDENCE_CAP, 0.4 + 0.02 * excess + 0.03 * rise), 3)
    return scored


def detect_excitement(path, segments: list[dict]) -> dict:
    """Excitement-proxy document for a media file + its VAD speech
    segments (with optional speaker labels). Always returns a
    document; ``status`` is ``experimental`` by design."""
    base = {
        "available": False,
        "status": "experimental",
        "method": EXCITEMENT_METHOD,
        "proxy": True,
        "note": EXCITEMENT_NOTE,
        "segments_scored": [],
        "events": [],
    }
    if not segments:
        base["reason"] = "no speech segments to score"
        return base
    samples = decode_mono_16k(Path(path))
    if samples.size == 0:
        base["reason"] = "no decodable audio"
        return base
    scored = score_speech_segments(samples, segments)
    base["segments_scored"] = scored
    if len(scored) < _EXCITE_MIN_SEGMENTS_PER_BASELINE:
        base["reason"] = f"only {len(scored)} usable speech segments; a per-speaker baseline needs at least {_EXCITE_MIN_SEGMENTS_PER_BASELINE}"
        return base
    base["available"] = True
    base["events"] = [
        {
            "start_ms": item["start_ms"],
            "end_ms": item["end_ms"],
            "speaker": item["speaker"],
            "confidence": item["confidence"],
            "excitement_score": item["excitement_score"],
            "energy_excess_db": item["energy_excess_db"],
            "pitch_rise_semitones": item["pitch_rise_semitones"],
            "detector": EXCITEMENT_METHOD,
            "proxy": True,
        }
        for item in scored
        if item.get("is_event")
    ]
    return base


# ------------------------------------------------------------------
# HUD text / OCR
# ------------------------------------------------------------------


def tesseract_available() -> bool:
    return shutil.which("tesseract") is not None


def _extract_sample_frames(path: Path, times_ms: list[int], dest: Path) -> list[tuple[int, Path]]:
    written = []
    for index, ms in enumerate(times_ms):
        out = dest / f"hud_{index:03d}.png"
        cmd = [
            "ffmpeg", "-y", "-nostdin", "-hide_banner", "-loglevel", "error",
            "-ss", f"{ms / 1000:.3f}", "-i", str(path),
            "-frames:v", "1", str(out),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0 and out.exists():
            written.append((ms, out))
    return written


def _parse_tsv(tsv: str, at_ms: int) -> dict | None:
    """One frame's tesseract TSV -> a hud_text event payload, or None
    when the frame carries no confident words."""
    lines = [line.split("\t") for line in tsv.splitlines() if line.strip()]
    if len(lines) < 2:
        return None
    header = lines[0]
    try:
        idx = {name: header.index(name) for name in ("level", "left", "top", "width", "height", "conf", "text")}
    except ValueError:
        return None
    words = []
    max_right, max_bottom = 1, 1
    for row in lines[1:]:
        if len(row) <= max(idx.values()):
            continue
        if row[idx["level"]] != "5":
            continue
        text = row[idx["text"]].strip()
        try:
            conf = float(row[idx["conf"]])
            left, top = int(row[idx["left"]]), int(row[idx["top"]])
            width, height = int(row[idx["width"]]), int(row[idx["height"]])
        except ValueError:
            continue
        if not text or conf < 0:
            continue
        words.append({"text": text, "x": left, "y": top, "width": width, "height": height, "conf": round(conf, 1)})
        max_right = max(max_right, left + width)
        max_bottom = max(max_bottom, top + height)
    if not words:
        return None
    for word in words:
        word["x_norm"] = round(word["x"] / max_right, 4)
        word["y_norm"] = round(word["y"] / max_bottom, 4)
    return {
        "start_ms": int(at_ms),
        "end_ms": int(at_ms),
        "text": " ".join(word["text"] for word in words),
        "words": words,
        "confidence": round(float(np.mean([w["conf"] for w in words])) / 100.0, 3),
        "detector": "tesseract_ocr",
    }


def detect_hud_text(path, duration_ms: int, interval_ms: int = 10000, max_samples: int = 12) -> dict:
    """Sparse full-frame OCR pass. Deferred (with the exact reason)
    when tesseract is not installed; never installs anything."""
    base = {"available": False, "method": "tesseract_ocr", "events": [], "frames_sampled": 0}
    if not tesseract_available():
        base.update(
            {
                "status": "deferred",
                "reason": "tesseract binary not found on PATH (checked via shutil.which('tesseract')); HUD OCR pass not run. No OCR stack was installed. Enable by installing tesseract on the host (Mac phase) and re-running analysis.",
            }
        )
        return base
    if duration_ms <= 0:
        base.update({"status": "unavailable", "reason": "no video duration to sample"})
        return base
    times = []
    at = interval_ms // 2
    while at < duration_ms and len(times) < max_samples:
        times.append(at)
        at += interval_ms
    if not times:
        times = [duration_ms // 2]
    events = []
    with tempfile.TemporaryDirectory(prefix="splice-hud-") as tmp:
        frames = _extract_sample_frames(Path(path), times, Path(tmp))
        base["frames_sampled"] = len(frames)
        for at_ms, frame_path in frames:
            proc = subprocess.run(["tesseract", str(frame_path), "stdout", "tsv"], capture_output=True, text=True, check=False)
            if proc.returncode != 0:
                continue
            event = _parse_tsv(proc.stdout, at_ms)
            if event:
                events.append(event)
    base.update({"available": True, "status": "measured", "events": events})
    return base
