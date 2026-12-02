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
    if video_ok and duration > 0:
        cuts, motion = visual_events(path, sample_fps)
    if audio_ok:
        silences = detect_silence(path)
        loudness = measure_loudness(path)
        waveform = waveform_peaks(path)
    shots = shot_durations(cuts, duration)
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
        "detectors": _detectors(video_ok, audio_ok),
        "cuts_ms": cuts,
        "shots_ms": shots,
        "silences": silences,
        "motion": motion,
        "loudness_lufs": loudness,
        "waveform": waveform,
        "speech": {"available": False, "method": None, "words": [], "segments": [], "skipped": True},
        "vision": {"available": False, "method": None, "notes": [], "skipped": True},
        "speech_activity": {
            "method": "ffmpeg_silencedetect" if audio_ok else None,
            "silero": False,
            "note": "Speech activity is the inverse of detected silence. Silero VAD is not installed.",
        },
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
    return rows


def visual_events(path: Path, sample_fps: int) -> tuple[list[int], list[dict]]:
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
        return [], []
    diffs: list[float] = []
    previous = None
    for index in range(count):
        start = index * frame_size
        frame = np.frombuffer(proc.stdout[start : start + frame_size], dtype=np.uint8).astype(np.int16)
        if previous is not None:
            diffs.append(float(np.abs(frame - previous).mean()))
        previous = frame
    if not diffs:
        return [], []
    median = float(np.median(np.array(diffs)))
    cut_threshold = max(28.0, median * 8)
    motion_threshold = max(4.0, median * 3)
    cuts: list[int] = []
    motion: list[dict] = []
    step = 1000 // int(sample_fps)
    for index, value in enumerate(diffs):
        at = (index + 1) * step
        if value >= cut_threshold:
            cuts.append(at)
        elif value >= motion_threshold:
            motion.append({"start_ms": max(0, at - step), "end_ms": at, "score": round(value, 3)})
    return _dedupe_cuts(cuts, step), _merge_motion(motion, step)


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
    match = re.search(r"I:\s*(-?\d+(?:\.\d+)?)\s*LUFS", proc.stderr)
    if not match:
        return None
    return float(match.group(1))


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


def _detectors(video_ok: bool, audio_ok: bool) -> list[str]:
    names = []
    if video_ok:
        names.append("frame_difference")
    if audio_ok:
        names.extend(["ffmpeg_silencedetect", "ffmpeg_ebur128", "pcm_peaks"])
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
