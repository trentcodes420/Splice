from __future__ import annotations

import re
import subprocess
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

import numpy as np

from splice.util import new_id


def choose_sample_fps(duration_ms: int, quality: str) -> int:
    if duration_ms <= 60_000:
        return 8 if quality != "fast" else 4
    if duration_ms <= 10 * 60 * 1000:
        return 2 if quality != "fast" else 1
    return 1


def analyze_media(path: Path, probe: dict, quality: str) -> dict:
    duration = int(probe.get("duration_ms") or 0)
    sample_fps = choose_sample_fps(duration, quality)
    video_ok = bool(probe.get("video_codec"))
    audio_ok = bool(probe.get("audio_codec"))
    cuts: list[int] = []
    motion: list[dict] = []
    waveform: list[float] = []
    silences: list[dict] = []
    loudness = None
    thresholds: dict | None = None
    if video_ok and duration > 0:
        cuts, motion, thresholds = visual_events(path, sample_fps)
    joins: list[dict] = []
    joins_rejected: dict | None = None
    vad_result: dict | None = None
    speakers_doc: dict | None = None
    transients: list[dict] = []
    excitement_doc: dict | None = None
    hud_doc: dict | None = None
    if audio_ok:
        silences = detect_silence(path)
        loudness = measure_loudness(path)
        waveform = waveform_peaks(path)
        # Phase 2: voice activity + anonymous speaker clustering. VAD
        # speech segments replace raw silence as the speech-activity
        # source when VAD runs; silence above stays for dead air.
        from splice import speakers as speakers_mod
        from splice import vad as vad_mod

        vad_result = vad_mod.detect_speech(path)
        if vad_result.get("segments"):
            speakers_doc = speakers_mod.cluster_speech_segments(path, vad_result["segments"])
        # Phase 4: general gaming detectors — broadband loud
        # transients and the speech excitement proxy. Both work from
        # the clip's own statistics; neither knows or assumes a game.
        from splice import gaming_events

        transients = gaming_events.detect_transients(path)
        labelled = (speakers_doc or {}).get("segments") or []
        label_by_span = {(int(s["start_ms"]), int(s["end_ms"])): s.get("speaker") for s in labelled}
        excitement_segments = [
            {**seg, "speaker": label_by_span.get((int(seg["start_ms"]), int(seg["end_ms"])))}
            for seg in (vad_result.get("segments") or [])
        ]
        excitement_doc = gaming_events.detect_excitement(path, excitement_segments)
    if video_ok and duration > 0:
        # Phase 4: sparse HUD-text OCR pass. Deferred with a recorded
        # reason when tesseract is not installed on the host.
        from splice import gaming_events

        hud_doc = gaming_events.detect_hud_text(path, duration)
        if duration > 0:
            detected = detect_audio_joins(path, cuts, silences)
            joins, joins_rejected = _admit_joins_for_pacing(detected, cuts, duration)
    # Phase 3B: segment boundaries for pacing. A Splice sidecar, when
    # present, is ground truth (confidence 1.0) and replaces detection
    # outright. Otherwise boundaries are frame-diff cuts plus audio
    # joins (each join carries its own, lower, confidence). A corrupt
    # sidecar falls back to detection and the fallback is recorded.
    from splice import editmap

    edit_map_doc, edit_map_status = editmap.load_edit_map(path)
    if edit_map_doc is not None:
        seg_cuts, shots = editmap.segment_boundaries(edit_map_doc)
        pacing_source = {"source": "sidecar", "confidence": 1.0}
        boundaries = list(seg_cuts)
    else:
        boundaries = sorted({*cuts, *(int(j["at_ms"]) for j in joins)})
        shots = shot_durations(boundaries, duration)
        seg_cuts = boundaries
        if joins:
            pacing_source = {
                "source": "audio_join_detection",
                "confidence": round(float(np.mean([j["confidence"] for j in joins])), 3),
                "also_includes": "frame_difference",
            }
        else:
            pacing_source = {"source": "frame_difference", "confidence": 1.0}
    color = None
    zoom_evidence = None
    if video_ok and duration > 0:
        color, zoom_evidence = reference_visuals(path, sample_fps, seg_cuts, duration, thresholds)
    captions_ref = caption_presence(path, probe) if video_ok and duration > 0 else None
    modalities = {
        "video": video_ok and duration > 0,
        "audio": audio_ok,
        "transcript": False,
        "metadata": True,
        "editing_project": False,
    }
    return {
        "duration_ms": duration,
        "sample_fps": sample_fps,
        "detectors": _detectors(video_ok, audio_ok, (vad_result or {}).get("detector")),
        "detector_thresholds": thresholds,
        "cuts_ms": cuts,
        "joins_ms": joins,
        "audio_joins_rejected": joins_rejected,
        "segment_boundaries_ms": boundaries,
        "pacing_source": pacing_source,
        "edit_map": {
            "status": edit_map_status["status"],
            "path": edit_map_status.get("path"),
            "reason": edit_map_status.get("reason"),
            "profile": (edit_map_doc or {}).get("profile"),
            "render_settings": (edit_map_doc or {}).get("render_settings"),
            "segments": (edit_map_doc or {}).get("segments"),
            "fallback": "detection" if edit_map_status["status"] == "corrupt" else None,
        },
        "shots_ms": shots,
        "silences": silences,
        "motion": motion,
        "loudness_lufs": loudness,
        "pacing_segments": pacing_segments(seg_cuts, duration, source=pacing_source["source"], confidence=pacing_source["confidence"]),
        "silence_pattern": silence_pattern(silences, duration),
        "motion_density": motion_density(motion, duration),
        "color": color,
        "zoom_evidence": zoom_evidence,
        "reference_captions": captions_ref,
        "waveform": waveform,
        "speech": {"available": False, "method": None, "words": [], "segments": [], "skipped": True},
        "vision": {"available": False, "method": None, "notes": [], "skipped": True},
        "vad": vad_result,
        "speakers": speakers_doc,
        "transients": transients,
        "excitement": excitement_doc,
        "hud_text": hud_doc,
        "speech_activity": _speech_activity(audio_ok, vad_result),
        "modalities": modalities,
        "hdr": bool(probe.get("hdr")),
    }


def events_from_analysis(project_id: str | None, media_id: str, analysis: dict) -> list[dict]:
    rows = []
    for cut in analysis["cuts_ms"]:
        rows.append(_event(project_id, media_id, cut, cut, "scene_cut", f"Frame difference crossed the cut threshold at {cut} ms.", None, 1.0, {"detector": "frame_difference"}))
    for silence in analysis["silences"]:
        rows.append(
            _event(
                project_id,
                media_id,
                silence["start_ms"],
                silence["end_ms"],
                "silence",
                f"Audio stayed under the silence threshold for {silence['end_ms'] - silence['start_ms']} ms.",
                None,
                1.0,
                {"detector": "ffmpeg_silencedetect"},
            )
        )
    for join in analysis.get("joins_ms") or []:
        rows.append(
            _event(
                project_id,
                media_id,
                int(join["at_ms"]),
                int(join["at_ms"]),
                "join_audio",
                f"Audio discontinuity ({join.get('kind')}) detected at {int(join['at_ms'])} ms: the waveform/spectrum changes abruptly, as at an editorial join.",
                "An editorial join is one explanation; an abrupt in-game sound change is another. Confidence is recorded, not assumed.",
                float(join["confidence"]),
                {"detector": "audio_join_discontinuity", "kind": join.get("kind"), "score": join.get("score"), "features": join.get("features")},
            )
        )
    activity = analysis.get("speech_activity") or {}
    speaker_by_span = {
        (int(s["start_ms"]), int(s["end_ms"])): s.get("speaker")
        for s in (analysis.get("speakers") or {}).get("segments") or []
    }
    for segment in activity.get("segments") or []:
        speaker = speaker_by_span.get((int(segment["start_ms"]), int(segment["end_ms"])))
        rows.append(
            _event(
                project_id,
                media_id,
                segment["start_ms"],
                segment["end_ms"],
                "speech",
                f"Voice activity detected by {activity.get('detector') or activity.get('method')} from {segment['start_ms']} ms to {segment['end_ms']} ms.",
                f"Anonymous speaker cluster {speaker} (clustering, not identification)." if speaker else None,
                float(segment.get("confidence") or 0.5),
                {"detector": activity.get("detector") or activity.get("method"), "speaker": speaker},
            )
        )
    for motion in analysis["motion"]:
        rows.append(
            _event(
                project_id,
                media_id,
                motion["start_ms"],
                motion["end_ms"],
                "motion",
                f"Frame difference peaked at {motion['score']}.",
                "This may be gameplay motion, a camera move, or an editorial zoom. Those are not distinguished.",
                0.7,
                {"score": motion["score"], "detector": "frame_difference"},
            )
        )
    for transient in analysis.get("transients") or []:
        rows.append(
            _event(
                project_id,
                media_id,
                transient["start_ms"],
                transient["end_ms"],
                "loud_transient",
                f"Broadband loud transient: level jumped {transient['jump_db']} dB with spectral flux across {transient['bands']} frequency bands.",
                "Consistent with an explosion, shot, impact, or other abrupt in-game sound. The sound itself is not classified.",
                float(transient["confidence"]),
                {"detector": transient.get("detector") or "spectral_flux_transient", "score": transient.get("score"), "jump_db": transient.get("jump_db"), "bands": transient.get("bands")},
            )
        )
    excitement = analysis.get("excitement") or {}
    for event in excitement.get("events") or []:
        rows.append(
            _event(
                project_id,
                media_id,
                event["start_ms"],
                event["end_ms"],
                "excitement",
                f"Speech segment is {event['energy_excess_db']} dB louder and {event['pitch_rise_semitones']} semitones higher than the same speaker's baseline.",
                "PROXY only: energy + pitch rise against the speaker's own baseline. Not emotion recognition; experimental, real-world accuracy unproven.",
                float(event["confidence"]),
                {"detector": event.get("detector") or "speech_excitement_proxy", "proxy": True, "experimental": True, "speaker": event.get("speaker"), "excitement_score": event.get("excitement_score")},
            )
        )
    hud = analysis.get("hud_text") or {}
    for event in hud.get("events") or []:
        rows.append(
            _event(
                project_id,
                media_id,
                event["start_ms"],
                event["end_ms"],
                "hud_text",
                f"OCR read text on a sampled frame: {event['text']!r}.",
                None,
                float(event.get("confidence") or 0.5),
                {"detector": "tesseract_ocr", "words": event.get("words"), "frame_ms": event["start_ms"]},
            )
        )
    return rows


def visual_thresholds(diffs: list[float]) -> dict:
    """Thresholds for the frame-difference detectors, from the clip's own
    diff distribution. General statistical rules; the only absolute
    numbers are the floors the original code used for this 0-255 metric.

    The previous rules (cut = median*8, motion = median*3) wash out on
    constant-motion footage: the median is already high, so the cut bar
    lands above the largest diff the clip ever produces and no event can
    ever fire (see DETECTOR_DIAGNOSIS.md).

    Cut: a diff must be extreme absolutely (>= 28) and against the
    robust spread (median + 6 * 1.4826 * MAD). A separate isolation
    check in visual_events then requires a one-sample spike, which
    flashes (multi-sample) are not. (A tail-relative term such as
    2 * p90 was tried and rejected: on edited content with frequent
    cuts, p90 is itself a cut value, so the bar doubled it and killed
    every cut - it broke reference-profile measurement.)
    Motion: the mid-hinge of the distribution (q25 + 0.5 * IQR), capped
    at p90 so the bar can never sit above the observed data, with the
    4.0 floor applied after the cap so a static clip (p90 ~ 0) does not
    manufacture motion from noise.
    """
    values = np.array(diffs, dtype=np.float64)
    median = float(np.median(values))
    mad = float(np.median(np.abs(values - median)))
    robust_sigma = 1.4826 * mad
    q25, q75, p90 = (float(np.percentile(values, p)) for p in (25, 75, 90))
    cut_threshold = max(28.0, median + 6 * robust_sigma)
    motion_threshold = max(4.0, min(q25 + 0.5 * (q75 - q25), p90))
    return {
        "cut": round(cut_threshold, 3),
        "motion": round(motion_threshold, 3),
        "median_diff": round(median, 3),
        "robust_sigma": round(robust_sigma, 3),
        "p90_diff": round(p90, 3),
    }


def visual_events(path: Path, sample_fps: int) -> tuple[list[int], list[dict], dict | None]:
    width, height = 32, 18
    cmd = [
        "ffmpeg",
        "-v",
        "error",
        "-nostdin",
        "-i",
        str(path),
        "-vf",
        f"fps={int(sample_fps)},scale={width}:{height}",
        "-f",
        "rawvideo",
        "-pix_fmt",
        "rgb24",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.decode("utf-8", "replace")[-800:] or "frame sample failed")
    frame_size = width * height * 3
    count = len(proc.stdout) // frame_size
    if count < 2:
        return [], [], None
    diffs: list[float] = []
    previous = None
    for index in range(count):
        start = index * frame_size
        frame = np.frombuffer(proc.stdout[start : start + frame_size], dtype=np.uint8).astype(np.int16)
        if previous is not None:
            diffs.append(float(np.abs(frame - previous).mean()))
        previous = frame
    if not diffs:
        return [], [], None
    thresholds = visual_thresholds(diffs)
    cut_threshold = thresholds["cut"]
    motion_threshold = thresholds["motion"]
    cuts: list[int] = []
    motion: list[dict] = []
    step = 1000 // int(sample_fps)
    for index, value in enumerate(diffs):
        at = (index + 1) * step
        if value >= cut_threshold and _is_isolated_spike(diffs, index):
            cuts.append(at)
        elif value >= motion_threshold:
            motion.append({"start_ms": max(0, at - step), "end_ms": at, "score": round(value, 3)})
    return _dedupe_cuts(cuts, step), _merge_motion(motion, step), thresholds


def _is_isolated_spike(diffs: list[float], index: int) -> bool:
    """True when one diff towers over its immediate neighbours. A hard
    cut or transition is a one-sample discontinuity at the sample rate;
    a flash or a fast pan keeps the neighbouring diffs elevated too."""
    neighbours = []
    if index > 0:
        neighbours.append(diffs[index - 1])
    if index + 1 < len(diffs):
        neighbours.append(diffs[index + 1])
    if not neighbours:
        return True
    value = diffs[index]
    # Well above the typical neighbour level, and clearly above even
    # the larger neighbour - a flash pair (~equal consecutive spikes)
    # fails the second test on both of its samples.
    return value >= 1.75 * float(np.median(np.array(neighbours))) and value >= 1.25 * max(neighbours)


def detect_silence(path: Path) -> list[dict]:
    cmd = [
        "ffmpeg",
        "-hide_banner",
        "-nostdin",
        "-i",
        str(path),
        "-af",
        "silencedetect=noise=-35dB:d=0.30",
        "-f",
        "null",
        "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    spans = []
    pending: list[str] = []
    for line in proc.stderr.splitlines():
        if "silence_start:" in line:
            pending.append(line.split("silence_start:", 1)[1].strip().split()[0])
        elif "silence_end:" in line and pending:
            end_token = line.split("silence_end:", 1)[1].split("|", 1)[0].strip()
            start_ms = _seconds_to_ms(pending.pop(0))
            end_ms = _seconds_to_ms(end_token)
            if end_ms > start_ms:
                spans.append({"start_ms": start_ms, "end_ms": end_ms})
    return spans


def measure_loudness(path: Path) -> float | None:
    cmd = ["ffmpeg", "-hide_banner", "-nostdin", "-i", str(path), "-af", "ebur128", "-f", "null", "-"]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    # ebur128 prints a per-frame "I:" value (starting at its -70 floor)
    # and then a summary block whose "I:" is the integrated loudness.
    # The summary is last, so take the final match, not the first -
    # the first match is the filter's initial value, not a measurement.
    matches = re.findall(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", proc.stderr)
    if not matches:
        return None
    return float(matches[-1])


_JOIN_RATE = 8000
_JOIN_WIN = 256  # 32 ms analysis window
_JOIN_HOP = 80  # 10 ms hop


def _audio_hop_features(path: Path) -> tuple[np.ndarray, np.ndarray]:
    """Per-hop (RMS, spectral centroid Hz) of the mono audio.

    Decoded once at 8 kHz; a 150 s clip is ~15k hops, cheap in numpy.
    Returns empty arrays when there is no decodable audio.
    """
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-ac", "1", "-ar", str(_JOIN_RATE), "-f", "f32le", "-"]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0 or len(proc.stdout) < 4 * _JOIN_WIN:
        return np.array([]), np.array([])
    usable = len(proc.stdout) - (len(proc.stdout) % 4)
    samples = np.nan_to_num(np.frombuffer(proc.stdout[:usable], dtype=np.float32).astype(np.float64))
    count = 1 + (samples.size - _JOIN_WIN) // _JOIN_HOP
    if count <= 0:
        return np.array([]), np.array([])
    window = np.hanning(_JOIN_WIN)
    rms = np.empty(count)
    centroid = np.empty(count)
    freqs = np.fft.rfftfreq(_JOIN_WIN, d=1.0 / _JOIN_RATE)
    for i in range(count):
        frame = samples[i * _JOIN_HOP : i * _JOIN_HOP + _JOIN_WIN]
        rms[i] = float(np.sqrt(np.mean(frame**2)))
        spectrum = np.abs(np.fft.rfft(frame * window))
        total = float(spectrum.sum())
        centroid[i] = float((spectrum * freqs).sum() / total) if total > 1e-9 else 0.0
    return rms, centroid


def _join_score(before_rms: float, after_rms: float, before_cent: float, after_cent: float) -> tuple[float, dict]:
    """Abruptness of an audio transition, in interpretable units."""
    eps = 1e-4
    rms_db = abs(20 * np.log10(max(after_rms, eps) / max(before_rms, eps)))
    cent_oct = abs(np.log2(max(after_cent, 20.0) / max(before_cent, 20.0))) if before_cent > 0 and after_cent > 0 else 0.0
    score = cent_oct + rms_db / 12.0
    return float(score), {"rms_jump_db": round(float(rms_db), 2), "centroid_jump_octaves": round(float(cent_oct), 3)}


def detect_audio_joins(path: Path, cuts_ms: list[int] | None = None, silences: list[dict] | None = None) -> list[dict]:
    """Detect editorial joins from audio discontinuities (Phase 3B).

    Two candidate families, both comparing a ~150 ms median of
    RMS/spectral centroid before vs after (skipping a 20 ms guard zone
    where render crossfades live):

    - ``discontinuity``: a point where both the spectrum and the level
      jump abruptly and the jump is a local maximum — a hard audio cut.
    - ``silence_boundary``: a short quiet gap (40–800 ms) flanked by
      content whose character changes across the gap — the signature
      of a silence removal: the removed span is gone, but the join
      leaves a brief residual gap between two different sounds.

    Absolute floors (not distribution-relative) are used, for the same
    reason as the visual detectors: on busy game audio a relative bar
    washes out. Floors: >= 0.5 octave centroid jump AND >= 3 dB level
    jump, or >= 0.9 octave alone (a full octave measures ~0.999 after
    windowing/encoding, so the floor sits just under it). Detection is
    not admission: `_admit_joins_for_pacing` decides whether these
    candidates may feed pacing measurement, and on dense game audio
    it rejects them as texture — see its docstring. Direct
    discontinuities with a quiet side (median RMS < 0.01) are skipped:
    a content<->silence edge is not a join — short gaps are judged by
    the silence-boundary pass across the gap, and long pauses are
    ordinary unedited footage. Candidates within 250 ms of a known
    frame-difference cut are dropped — that boundary is already
    recorded at higher confidence. Confidence scales with the jump,
    capped at 0.85: an abrupt in-game sound change can look identical,
    so this detector never claims sidecar-level certainty.
    """
    rms, centroid = _audio_hop_features(path)
    if rms.size < 40:
        return []
    hop_ms = 1000 * _JOIN_HOP / _JOIN_RATE  # 10 ms
    med_rms = np.array([np.median(rms[max(0, i - 15) : max(1, i - 2)]) if i >= 3 else rms[i] for i in range(rms.size)])
    med_cent = np.array([np.median(centroid[max(0, i - 15) : max(1, i - 2)]) if i >= 3 else centroid[i] for i in range(rms.size)])
    aft_rms = np.array([np.median(rms[i + 2 : i + 16]) if i + 3 < rms.size else rms[i] for i in range(rms.size)])
    aft_cent = np.array([np.median(centroid[i + 2 : i + 16]) if i + 3 < rms.size else centroid[i] for i in range(rms.size)])

    def qualifies(score: float, feats: dict) -> bool:
        return (feats["centroid_jump_octaves"] >= 0.5 and feats["rms_jump_db"] >= 3.0) or feats["centroid_jump_octaves"] >= 0.9

    candidates: list[dict] = []
    scores = np.zeros(rms.size)
    feats_by_i: dict[int, dict] = {}
    for i in range(3, rms.size - 3):
        score, feats = _join_score(med_rms[i], aft_rms[i], med_cent[i], aft_cent[i])
        scores[i] = score
        feats_by_i[i] = feats
    for i in range(3, rms.size - 3):
        if med_rms[i] < 0.01 or aft_rms[i] < 0.01:
            continue  # content<->silence edge, not a direct join
        if not qualifies(scores[i], feats_by_i[i]):
            continue
        lo, hi = max(0, i - 25), min(rms.size, i + 26)
        if scores[i] < scores[lo:hi].max() - 1e-9:
            continue  # not the local maximum of its jump
        candidates.append({"at_ms": int(round(i * hop_ms)), "kind": "discontinuity", "score": float(scores[i]), "features": feats_by_i[i]})
    # Silence-boundary candidates: short quiet gaps flanked by content.
    quiet = rms < 0.01
    i = 0
    while i < rms.size:
        if not quiet[i]:
            i += 1
            continue
        j = i
        while j < rms.size and quiet[j]:
            j += 1
        gap_ms = (j - i) * hop_ms
        if 40 <= gap_ms <= 800 and i >= 30 and j + 30 <= rms.size:
            b_rms, b_cent = float(np.median(rms[i - 30 : i - 3])), float(np.median(centroid[i - 30 : i - 3]))
            a_rms, a_cent = float(np.median(rms[j + 3 : j + 30])), float(np.median(centroid[j + 3 : j + 30]))
            if b_rms > 0.03 and a_rms > 0.03:
                score, feats = _join_score(b_rms, a_rms, b_cent, a_cent)
                feats = {**feats, "gap_ms": int(round(gap_ms))}
                if qualifies(score, feats):
                    candidates.append({"at_ms": int(round(j * hop_ms)), "kind": "silence_boundary", "score": float(score), "features": feats})
        i = max(j, i + 1)
    # Merge near-duplicates (keep the stronger), drop joins already
    # explained by a visual cut, and assign confidence.
    candidates.sort(key=lambda c: -c["score"])
    kept: list[dict] = []
    for cand in candidates:
        if any(abs(cand["at_ms"] - other["at_ms"]) < 250 for other in kept):
            continue
        if any(abs(cand["at_ms"] - int(cut)) < 250 for cut in (cuts_ms or [])):
            continue
        confidence = min(0.85, 0.5 + 0.2 * cand["score"])
        if cand["kind"] == "silence_boundary":
            confidence = min(0.85, confidence + 0.05)
        kept.append({**cand, "score": round(cand["score"], 3), "confidence": round(float(confidence), 3)})
    kept.sort(key=lambda c: c["at_ms"])
    return kept


def _admit_joins_for_pacing(detected: list[dict], cuts: list[int], duration_ms: int) -> tuple[list[dict], dict | None]:
    """Credibility gate: which detected audio joins may feed pacing.

    Measured on real game audio (DETECTOR evidence in
    PHASE3B_PACING_FIX.md): hop-level audio discontinuities fire on
    unedited gameplay texture at ~1/second — gunfire, stingers and
    silence edges produce jumps as large as true editorial joins, and
    at every admission floor tried, precision on an unedited clip was
    far too low to measure pacing from. A detector firing that fast
    is measuring texture, not edits. So joins are admitted to pacing
    only when the pacing they imply is credible as editorial pacing:
    the median shot implied by cuts+joins must be at least 1500 ms.
    Below that, the joins are rejected *for pacing* (the rejection,
    with the implied median, is recorded in the analysis) and pacing
    falls back to frame-difference boundaries. On sparse, clean
    material — the synthetic silence-removal fixture, a rendered
    edit without a sidecar — the implied median is seconds long and
    the joins are admitted with their recorded confidences.
    """
    if not detected:
        return [], None
    boundaries = sorted({*cuts, *(int(j["at_ms"]) for j in detected)})
    implied = shot_durations(boundaries, duration_ms)
    implied_median = int(np.median(implied)) if implied else None
    if implied_median is not None and implied_median < 1500:
        return [], {
            "count": len(detected),
            "implied_median_shot_ms": implied_median,
            "reason": "detected audio joins imply a median shot under 1500 ms; at that density the detector is measuring audio texture, not editorial joins, so pacing falls back to frame-difference boundaries",
        }
    return detected, None


def waveform_peaks(path: Path, buckets: int = 240) -> list[float]:
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-ac", "1", "-ar", "4000", "-f", "f32le", "-"]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0 or len(proc.stdout) < 4:
        return []
    usable = len(proc.stdout) - (len(proc.stdout) % 4)
    samples = np.frombuffer(proc.stdout[:usable], dtype=np.float32)
    samples = np.nan_to_num(samples)
    if samples.size == 0:
        return []
    step = max(1, int(samples.size // buckets))
    peaks = []
    for index in range(0, samples.size, step):
        chunk = samples[index : index + step]
        peaks.append(round(float(np.max(np.abs(chunk))), 4))
        if len(peaks) >= buckets:
            break
    return peaks


def shot_durations(cuts: list[int], duration_ms: int) -> list[int]:
    if duration_ms <= 0:
        return []
    points = [0]
    for cut in cuts:
        if 40 < cut < duration_ms - 40 and cut - points[-1] > 40:
            points.append(int(cut))
    if duration_ms - points[-1] > 40:
        points.append(duration_ms)
    elif points[-1] != duration_ms:
        points[-1] = duration_ms
    return [points[i + 1] - points[i] for i in range(len(points) - 1) if points[i + 1] > points[i]]


def extract_frames(path: Path, times_ms: list[int], dest: Path) -> list[Path]:
    dest.mkdir(parents=True, exist_ok=True)
    written = []
    for index, ms in enumerate(times_ms):
        out = dest / f"frame_{index:02d}.jpg"
        cmd = [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-hide_banner",
            "-ss",
            f"{ms / 1000:.3f}",
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-vf",
            "scale=640:-2",
            str(out),
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
        if proc.returncode == 0 and out.exists():
            written.append(out)
    return written


def pacing_segments(cuts: list[int], duration_ms: int, source: str | None = None, confidence: float | None = None) -> list[dict]:
    """Shot pacing in three equal time segments (opening/middle/end).

    A shot belongs to the segment containing its midpoint. Cut rate is
    the number of cut points inside the segment per minute of segment.
    ``source``/``confidence`` record where the boundaries came from
    (sidecar truth, frame difference, or audio joins) so a learned
    profile never presents detected pacing as ground truth.
    """
    if duration_ms <= 0:
        return []
    points = [0] + [int(c) for c in cuts if 0 < int(c) < duration_ms] + [duration_ms]
    intervals = [(points[i], points[i + 1]) for i in range(len(points) - 1) if points[i + 1] > points[i]]
    segments = []
    names = ["opening", "middle", "ending"]
    for index, name in enumerate(names):
        seg_start = duration_ms * index // 3
        seg_end = duration_ms * (index + 1) // 3
        seg_shots = [end - start for start, end in intervals if seg_start <= (start + end) / 2 < seg_end or (index == 2 and (start + end) / 2 == seg_end)]
        seg_cuts = [c for c in points[1:-1] if seg_start <= c < seg_end]
        minutes = max(1e-9, (seg_end - seg_start) / 60000)
        segments.append(
            {
                "name": name,
                "start_fraction": round(index / 3, 4),
                "end_fraction": round((index + 1) / 3, 4),
                "shot_count": len(seg_shots),
                "median_shot_ms": int(np.median(seg_shots)) if seg_shots else None,
                "mean_shot_ms": int(round(sum(seg_shots) / len(seg_shots))) if seg_shots else None,
                "cut_rate_per_minute": round(len(seg_cuts) / minutes, 3),
                "source": source,
                "confidence": confidence,
            }
        )
    return segments


def silence_pattern(silences: list[dict], duration_ms: int) -> dict:
    total = sum(int(s["end_ms"]) - int(s["start_ms"]) for s in silences)
    lengths = [int(s["end_ms"]) - int(s["start_ms"]) for s in silences]
    ratio = (total / duration_ms) if duration_ms else 0.0
    mean = int(round(sum(lengths) / len(lengths))) if lengths else None
    if not lengths:
        pattern = "none_detected"
    elif ratio > 0.2 and mean and mean >= 1500:
        pattern = "sparse_long_pauses"
    elif mean and mean < 800:
        pattern = "frequent_short_gaps"
    else:
        pattern = "mixed"
    return {
        "silence_ratio": round(ratio, 4),
        "silence_count": len(lengths),
        "mean_pause_ms": mean,
        "median_pause_ms": int(np.median(lengths)) if lengths else None,
        "longest_pause_ms": max(lengths) if lengths else None,
        "pattern": pattern,
        "source": "measured",
    }


def motion_density(motion: list[dict], duration_ms: int) -> dict:
    covered = sum(int(m["end_ms"]) - int(m["start_ms"]) for m in motion)
    minutes = duration_ms / 60000 if duration_ms else 0
    return {
        "events": len(motion),
        "events_per_minute": round(len(motion) / minutes, 3) if minutes else None,
        "coverage_ratio": round(covered / duration_ms, 4) if duration_ms else None,
        "mean_score": round(float(np.mean([m["score"] for m in motion])), 3) if motion else None,
        "source": "measured",
    }


def reference_visuals(path: Path, sample_fps: int, cuts: list[int], duration_ms: int, thresholds: dict | None):
    """Colour signature + zoom evidence from one extra decode pass.

    Colour: per-frame HSV-style saturation, luma brightness and luma
    contrast, averaged — direct pixel measurements (confidence high).
    Zoom: a scale-change estimate. Within a shot, the spatial spread
    of edge energy grows under a zoom-in and shrinks under a zoom-out.
    A shot only qualifies as evidence when it is *static-ish* (its
    median frame difference stays near the motion floor, so the spread
    change is not just gameplay action), long enough to fit a trend,
    and the spread trend is smooth and mostly monotonic. Anything else
    is recorded as not identified — a frame difference alone cannot
    separate an editorial zoom from gameplay motion, and this function
    does not pretend otherwise.
    """
    width, height = 64, 36
    cmd = [
        "ffmpeg", "-v", "error", "-nostdin", "-i", str(path),
        "-vf", f"fps={int(sample_fps)},scale={width}:{height}",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "-",
    ]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0:
        return None, {"status": "not_identified", "reason": "frame decode for zoom evidence failed", "candidates": []}
    frame_size = width * height * 3
    count = len(proc.stdout) // frame_size
    if count < 2:
        return None, {"status": "not_identified", "reason": "too few frames sampled", "candidates": []}
    frames = np.frombuffer(proc.stdout[: count * frame_size], dtype=np.uint8).reshape(count, height, width, 3).astype(np.float64)
    # Colour signature
    maxc = frames.max(axis=3)
    minc = frames.min(axis=3)
    saturation = np.where(maxc > 0, (maxc - minc) / np.maximum(maxc, 1e-9), 0.0)
    luma = (0.2126 * frames[..., 0] + 0.7152 * frames[..., 1] + 0.0722 * frames[..., 2]) / 255.0
    color = {
        "saturation_mean": round(float(saturation.mean()), 4),
        "brightness_mean": round(float(luma.mean()), 4),
        "contrast_std": round(float(luma.std()), 4),
        "frames_sampled": int(count),
        "source": "measured",
        "confidence": 0.9,
    }
    # Zoom evidence via edge-spread trend per shot
    gray = luma * 255.0
    spreads: list[float | None] = []
    xs = np.arange(width, dtype=np.float64)
    ys = np.arange(height, dtype=np.float64)
    for frame in gray:
        gx = np.abs(np.diff(frame, axis=1))
        gy = np.abs(np.diff(frame, axis=0))
        weight = np.zeros_like(frame)
        weight[:, :-1] += gx
        weight[:-1, :] += gy
        total = float(weight.sum())
        if total <= 0:
            spreads.append(None)
            continue
        col = weight.sum(axis=0)
        row = weight.sum(axis=1)
        cx = float((col * xs).sum() / total)
        cy = float((row * ys).sum() / total)
        var = float((col * (xs - cx) ** 2).sum() / total + (row * (ys - cy) ** 2).sum() / total)
        spreads.append(float(np.sqrt(max(var, 0.0))))
    diffs = [float(np.abs(gray[i] - gray[i - 1]).mean()) for i in range(1, count)]
    step_ms = 1000 // int(sample_fps)
    motion_floor = float((thresholds or {}).get("motion") or 4.0)
    points = [0] + [int(c) for c in cuts if 0 < int(c) < duration_ms] + [duration_ms]
    candidates = []
    checked = 0
    for start, end in zip(points, points[1:]):
        if end - start < 4000:
            continue
        first = max(0, start // step_ms)
        last = min(count, int(np.ceil(end / step_ms)))
        series = [(i * step_ms, spreads[i]) for i in range(first, last) if spreads[i] is not None]
        if len(series) < 4:
            continue
        checked += 1
        shot_diffs = [diffs[i - 1] for i in range(first + 1, last) if 0 <= i - 1 < len(diffs)]
        if not shot_diffs or float(np.median(shot_diffs)) > 1.5 * motion_floor:
            continue  # not static-ish: action, not a measurable zoom
        times = np.array([t / 1000.0 for t, _ in series])
        values = np.array([v for _, v in series])
        if values.mean() <= 0:
            continue
        slope, intercept = np.polyfit(times - times.mean(), values, 1)
        predicted = slope * (times - times.mean()) + values.mean()
        ss_res = float(((values - predicted) ** 2).sum())
        ss_tot = float(((values - values.mean()) ** 2).sum())
        r2 = 1 - ss_res / ss_tot if ss_tot > 0 else 0.0
        relative_change = slope * (times[-1] - times[0]) / values.mean()
        steps = np.diff(values)
        steps = steps[np.abs(steps) > 1e-9]
        direction_consistency = float((np.sign(steps) == np.sign(slope)).mean()) if steps.size else 0.0
        if abs(relative_change) < 0.10 or r2 < 0.5 or direction_consistency < 0.7:
            continue
        candidates.append(
            {
                "start_ms": int(start),
                "end_ms": int(end),
                "direction": "in" if slope > 0 else "out",
                "scale_rate_per_second": round(float(relative_change / max(1e-9, (times[-1] - times[0]))), 4),
                "relative_spread_change": round(float(relative_change), 4),
                "r_squared": round(r2, 3),
                "confidence": 0.5,
                "method": "edge_spread_trend_on_static_shot",
            }
        )
    if not candidates:
        return color, {
            "status": "not_identified",
            "reason": "no static-ish shot at least 4 s long showed a smooth, mostly monotonic edge-spread trend; gameplay motion and editorial zoom cannot be separated on the remaining shots",
            "candidates": [],
            "shots_checked": checked,
            "zoom_per_minute": None,
        }
    minutes = duration_ms / 60000 if duration_ms else 0
    return color, {
        "status": "measured",
        "candidates": candidates,
        "shots_checked": checked,
        "zoom_per_minute": round(len(candidates) / minutes, 3) if minutes else None,
        "mean_abs_scale_rate_per_second": round(float(np.mean([abs(c["scale_rate_per_second"]) for c in candidates])), 4),
        "confidence": 0.5,
        "method": "edge_spread_trend_on_static_shot",
    }


def caption_presence(path: Path, probe: dict) -> dict:
    """Burned-in caption presence only, reusing the Stage 9 reference
    typography block detection. Density is deliberately NOT estimated
    from pixels; it stays not_measured here."""
    try:
        from splice.reference_typography import estimate_reference_typography

        estimate = estimate_reference_typography(Path(path))
    except Exception as exc:  # never let caption detection fail an analysis
        return {"present": None, "status": "unavailable", "reason": f"caption block detection failed: {exc}", "density_per_minute": None, "source": "reference_typography_block_detection"}
    block_detected = bool(estimate.get("caption_detected"))
    temporal = estimate.get("temporal_persistence") or {}
    # Phase 3B HUD discrimination — TRIED AND NOT KEPT as a verdict.
    # Temporal persistence (block glyph-mask IoU between distant
    # frames) was measured on both ground truths and failed both
    # ways: the FPS clip's HUD block scores 0.24 (gameplay moving
    # behind/around the HUD changes the mask, so it looks like
    # changing text), while a captioned render holding one caption
    # scores 0.71 (a long-held caption looks static). So presence
    # still follows block detection, the persistence measurement is
    # recorded as evidence, and confidence stays LOW whenever a block
    # is claimed on any footage: block detection alone has already
    # produced a HUD false positive on gaming footage, and no
    # measured signal here separates the two honestly yet.
    if block_detected and temporal.get("static"):
        confidence = 0.45
        classification = "block_detected_static_mask_hud_or_long_held_caption_unresolved"
    elif block_detected and temporal.get("static") is False:
        confidence = 0.5
        classification = "block_detected_changing_mask_captions_or_hud_over_moving_gameplay_unresolved"
    elif block_detected:
        confidence = 0.5
        classification = "block_detected_persistence_unmeasured"
    else:
        confidence = 0.6
        classification = "no_block_detected"
    return {
        "present": block_detected,
        "status": "measured",
        "confidence": confidence,
        "block_detected": block_detected,
        "classification": classification,
        "temporal_persistence": temporal or None,
        "density_per_minute": None,
        "density_status": "not_measured_presence_only",
        "source": "reference_typography_block_detection+temporal_persistence",
    }


def _speech_activity(audio_ok: bool, vad_result: dict | None) -> dict:
    if not audio_ok:
        return {"method": None, "silero": False, "segments": [], "note": "No audio stream."}
    if vad_result and vad_result.get("available"):
        silero = vad_result.get("method") == "silero_vad_onnx"
        return {
            "method": vad_result["method"],
            "silero": silero,
            "detector": vad_result.get("detector"),
            "model": vad_result.get("model"),
            "segments": vad_result.get("segments") or [],
            "fallback_reason": vad_result.get("fallback_reason"),
            "note": (
                "Speech segments from Silero VAD (official ONNX model); FFmpeg silence is kept separately for dead-air measurement."
                if silero
                else "SUBSTITUTION: Silero VAD did not run; speech segments are from the energy+spectral fallback VAD. FFmpeg silence is kept separately for dead-air measurement."
            ),
        }
    return {
        "method": "ffmpeg_silencedetect",
        "silero": False,
        "segments": [],
        "note": "VAD unavailable; speech activity falls back to the inverse of detected silence.",
        "vad_error": (vad_result or {}).get("error"),
    }


def _detectors(video_ok: bool, audio_ok: bool, vad_detector: str | None = None) -> list[str]:
    names = []
    if video_ok:
        names.append("frame_difference")
    if audio_ok:
        names.extend(["ffmpeg_silencedetect", "ffmpeg_ebur128", "pcm_peaks", "audio_join_discontinuity", "spectral_flux_transient", "speech_excitement_proxy"])
        if vad_detector:
            names.append(vad_detector)
    names.append("splice_edit_map_sidecar")
    return names


def _event(project_id, media_id, start, end, event_type, fact, interpretation, confidence, evidence) -> dict:
    return {
        "id": new_id(),
        "project_id": project_id,
        "media_id": media_id,
        "start_ms": int(start),
        "end_ms": int(end),
        "event_type": event_type,
        "fact": fact,
        "interpretation": interpretation,
        "confidence": confidence,
        "evidence": evidence,
    }


def _dedupe_cuts(cuts: list[int], step: int) -> list[int]:
    kept: list[int] = []
    for cut in cuts:
        if not kept or cut - kept[-1] > step:
            kept.append(cut)
    return kept


def _merge_motion(events: list[dict], gap: int) -> list[dict]:
    if not events:
        return []
    merged = [dict(events[0])]
    for event in events[1:]:
        if event["start_ms"] <= merged[-1]["end_ms"] + gap:
            merged[-1]["end_ms"] = max(merged[-1]["end_ms"], event["end_ms"])
            merged[-1]["score"] = max(merged[-1]["score"], event["score"])
        else:
            merged.append(dict(event))
    return merged


def _seconds_to_ms(token: str) -> int:
    return int((Decimal(token) * 1000).to_integral_value(ROUND_HALF_UP))
