"""Auto QC gates for finished renders (Phase 5).

Every gate is a measurement, not an opinion: each returns a status
(``pass`` / ``fail`` / ``skip``), the numbers it measured, and a
human-readable detail. A failed gate is DATA — the self-review loop
in :mod:`splice.autonomy` decides what to do with it; nothing here
raises on a bad render. A gate only ``skip``\\ s when the measurement
cannot apply (e.g. loudness on a silent file); a skip never counts
as a pass or a fail.

Gates:
- ``probe`` — ffprobe sanity: a video stream exists, duration is
  positive and (when an expected duration is given) within
  tolerance of the timeline's duration.
- ``black`` — ffmpeg ``blackdetect``: no black span at or above the
  minimum duration.
- ``freeze`` — ffmpeg ``freezedetect``: no frozen span at or above
  the minimum duration.
- ``loudness`` — integrated loudness (the same ebur128 measurement
  analysis uses) within tolerance of the target, when a target and
  an audio stream are present.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

from splice import analyze as analysis_mod
from splice import media as media_mod

BLACK_MIN_S = 0.5
BLACK_PIX_TH = 0.10
FREEZE_MIN_S = 2.0
FREEZE_NOISE_DB = "-60dB"
DURATION_TOLERANCE_MS = 1500
DURATION_TOLERANCE_RATIO = 0.05
LOUDNESS_TOLERANCE_LUFS = 3.0


def run_qc(
    path: Path,
    expected_duration_ms: int | None = None,
    target_lufs: float | None = None,
    loudness_tolerance: float = LOUDNESS_TOLERANCE_LUFS,
    black_min_s: float = BLACK_MIN_S,
    freeze_min_s: float = FREEZE_MIN_S,
) -> dict:
    """Run every gate against one rendered file.

    Returns ``{"passed": bool, "gates": {name: gate, ...}}`` where a
    gate is ``{"status": ..., "passed": bool|None, ...measurements}``.
    Overall ``passed`` is True only when no gate failed.
    """
    path = Path(path)
    gates: dict[str, dict] = {}
    probe: dict | None = None
    try:
        probe = media_mod.probe_file(path)
    except Exception as exc:
        gates["probe"] = _gate("fail", f"ffprobe could not read the file: {exc}")
        gates["black"] = _gate("skip", "no readable file to scan")
        gates["freeze"] = _gate("skip", "no readable file to scan")
        gates["loudness"] = _gate("skip", "no readable file to scan")
        return {"passed": False, "gates": gates, "path": str(path)}
    gates["probe"] = _probe_gate(probe, expected_duration_ms)
    if probe.get("video_codec"):
        gates["black"] = _black_gate(path, black_min_s)
        gates["freeze"] = _freeze_gate(path, freeze_min_s, int(probe.get("duration_ms") or 0))
    else:
        gates["black"] = _gate("skip", "no video stream to scan")
        gates["freeze"] = _gate("skip", "no video stream to scan")
    if target_lufs is not None and probe.get("audio_codec"):
        gates["loudness"] = _loudness_gate(path, float(target_lufs), loudness_tolerance)
    elif target_lufs is None:
        gates["loudness"] = _gate("skip", "no loudness target was given")
    else:
        gates["loudness"] = _gate("skip", "no audio stream to measure")
    passed = all(gate["status"] != "fail" for gate in gates.values())
    return {"passed": passed, "gates": gates, "path": str(path), "probe": probe}


def correct_loudness(path: Path, target_lufs: float, dest: Path | None = None) -> dict:
    """Two-pass loudnorm correction of a rendered file.

    The renderer's single-pass ``loudnorm ... linear=true`` can
    land well under target (measured on a real Phase 5 run: the
    render sat at -19.3 LUFS against a -16 target, and a +3.3 dB
    timeline pre-gain changed nothing because loudnorm compensates
    for input gain). The adjustment that actually exists is the
    standard two-pass form: measure with loudnorm's own analysis,
    then re-apply with the measured parameters. Video is stream-
    copied; only the audio is re-encoded.

    Returns the corrected file's path plus loudnorm's measured
    input values. Raises RuntimeError if either pass fails.
    """
    import json as _json

    path = Path(path)
    dest = Path(dest) if dest else path.with_name(f"{path.stem}-loudness-corrected{path.suffix}")
    analysis = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path), "-af", f"loudnorm=I={target_lufs:g}:TP=-1.5:LRA=11:print_format=json", "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    match = re.search(r"\{[^{}]*\"input_i\"[^{}]*\}", analysis.stderr or "", re.DOTALL)
    if not match:
        raise RuntimeError("loudnorm analysis pass produced no measurements")
    measured = _json.loads(match.group(0))
    base = (
        f"loudnorm=I={target_lufs:g}:TP=-1.5:LRA=11"
        f":measured_I={measured['input_i']}:measured_TP={measured['input_tp']}"
        f":measured_LRA={measured['input_lra']}:measured_thresh={measured['input_thresh']}"
        f":offset={measured['target_offset']}"
    )
    for linear in ("true", "false"):
        proc = subprocess.run(
            ["ffmpeg", "-y", "-nostdin", "-hide_banner", "-i", str(path), "-c:v", "copy", "-af", f"{base}:linear={linear},aresample=48000", "-c:a", "aac", "-b:a", "192k", str(dest)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0 and dest.is_file() and dest.stat().st_size > 0:
            return {"path": str(dest), "target_lufs": target_lufs, "measured": measured, "linear": linear == "true"}
    raise RuntimeError(f"loudnorm correction pass failed: {(proc.stderr or '')[-400:]}")


def _gate(status: str, detail: str, **measurements) -> dict:
    gate = {"status": status, "passed": True if status == "pass" else (False if status == "fail" else None), "detail": detail}
    gate.update(measurements)
    return gate


def _probe_gate(probe: dict, expected_duration_ms: int | None) -> dict:
    duration = int(probe.get("duration_ms") or 0)
    if not probe.get("video_codec"):
        return _gate("fail", "output has no video stream", duration_ms=duration)
    if duration <= 0:
        return _gate("fail", "output duration is empty", duration_ms=duration)
    if expected_duration_ms:
        tolerance = max(DURATION_TOLERANCE_MS, int(expected_duration_ms * DURATION_TOLERANCE_RATIO))
        drift = abs(duration - int(expected_duration_ms))
        if drift > tolerance:
            return _gate(
                "fail",
                f"output duration {duration} ms differs from the timeline's {int(expected_duration_ms)} ms by {drift} ms (tolerance {tolerance} ms)",
                duration_ms=duration,
                expected_duration_ms=int(expected_duration_ms),
                drift_ms=drift,
            )
        return _gate("pass", "video stream present; duration matches the timeline", duration_ms=duration, expected_duration_ms=int(expected_duration_ms), drift_ms=drift)
    return _gate("pass", "video stream present; duration positive", duration_ms=duration)


def _ffmpeg_stderr(path: Path, vf: str) -> str:
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-i", str(path), "-vf", vf, "-an", "-f", "null", "-"],
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stderr or ""


def _black_gate(path: Path, min_s: float) -> dict:
    stderr = _ffmpeg_stderr(path, f"blackdetect=d={min_s}:pix_th={BLACK_PIX_TH}")
    spans = []
    for match in re.finditer(r"black_start:([\d.]+)\s+black_end:([\d.]+)\s+black_duration:([\d.]+)", stderr):
        start, end, duration = (float(match.group(i)) for i in (1, 2, 3))
        spans.append({"start_ms": int(start * 1000), "end_ms": int(end * 1000), "duration_ms": int(duration * 1000)})
    if spans:
        return _gate("fail", f"{len(spans)} black span(s) of at least {min_s}s detected", spans=spans, min_duration_s=min_s)
    return _gate("pass", f"no black span of at least {min_s}s", spans=[], min_duration_s=min_s)


def _freeze_gate(path: Path, min_s: float, duration_ms: int = 0) -> dict:
    stderr = _ffmpeg_stderr(path, f"freezedetect=n={FREEZE_NOISE_DB}:d={min_s}")
    starts = [float(value) for value in re.findall(r"freeze_start:\s*([\d.]+)", stderr)]
    durations = [float(value) for value in re.findall(r"freeze_duration:\s*([\d.]+)", stderr)]
    ends = [float(value) for value in re.findall(r"freeze_end:\s*([\d.]+)", stderr)]
    spans = []
    for index, start in enumerate(starts):
        duration = durations[index] if index < len(durations) else None
        end = ends[index] if index < len(ends) else (start + duration if duration is not None else None)
        if duration is None and end is not None:
            duration = end - start
        if duration is None:
            # A freeze that runs to the end of the file: this ffmpeg
            # build logs freeze_start but never emits freeze_end /
            # freeze_duration for it. Close the span at the file's
            # probed duration instead of dropping it.
            if duration_ms <= 0:
                continue
            end = duration_ms / 1000.0
            duration = end - start
        spans.append({"start_ms": int(start * 1000), "end_ms": int((end if end is not None else start + duration) * 1000), "duration_ms": int(duration * 1000)})
    spans = [span for span in spans if span["duration_ms"] >= int(min_s * 1000)]
    if spans:
        return _gate("fail", f"{len(spans)} frozen span(s) of at least {min_s}s detected", spans=spans, min_duration_s=min_s)
    return _gate("pass", f"no frozen span of at least {min_s}s", spans=[], min_duration_s=min_s)


def _loudness_gate(path: Path, target: float, tolerance: float) -> dict:
    measured = analysis_mod.measure_loudness(path)
    if measured is None:
        return _gate("skip", "loudness could not be measured", target_lufs=target)
    delta = round(float(measured) - target, 2)
    if abs(delta) > tolerance:
        return _gate(
            "fail",
            f"integrated loudness {measured} LUFS is {delta:+} LUFS from the target {target} (tolerance ±{tolerance})",
            measured_lufs=float(measured),
            target_lufs=target,
            delta_lufs=delta,
            tolerance_lufs=tolerance,
        )
    return _gate("pass", f"integrated loudness {measured} LUFS is within ±{tolerance} of the target {target}", measured_lufs=float(measured), target_lufs=target, delta_lufs=delta, tolerance_lufs=tolerance)
