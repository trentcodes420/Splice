from __future__ import annotations

import hashlib
import json
import subprocess
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path


VIDEO_EXTENSIONS = {".mp4", ".mov", ".mkv", ".webm", ".m4v"}
AUDIO_EXTENSIONS = {".wav", ".mp3", ".aac", ".m4a", ".flac", ".aiff", ".aif"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
SUBTITLE_EXTENSIONS = {".srt", ".vtt", ".ass"}


def extract_poster(source: Path, dest: Path) -> bool:
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["ffmpeg", "-y", "-ss", "0.4", "-i", str(source), "-frames:v", "1", "-vf", "scale=320:-2", str(dest)],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0 or not dest.is_file() or dest.stat().st_size == 0:
        dest.unlink(missing_ok=True)
        return False
    return True


def run_ffprobe(path: Path) -> dict:
    cmd = [
        "ffprobe",
        "-v",
        "error",
        "-print_format",
        "json",
        "-show_format",
        "-show_streams",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip() or "ffprobe failed")
    return json.loads(proc.stdout)


def probe_file(path: Path) -> dict:
    raw = run_ffprobe(path)
    fmt = raw.get("format") or {}
    streams = raw.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video" and s.get("codec_name") != "mjpeg"), None)
    if video is None:
        video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)
    duration_ms = _duration_ms(fmt, video, audio)
    fps_num, fps_den, avg_rate, r_rate = _frame_rate(video)
    info = {
        "duration_ms": duration_ms,
        "width": int(video["width"]) if video and video.get("width") else None,
        "height": int(video["height"]) if video and video.get("height") else None,
        "fps_num": fps_num,
        "fps_den": fps_den,
        "avg_frame_rate": avg_rate,
        "r_frame_rate": r_rate,
        "vfr": _is_vfr(avg_rate, r_rate),
        "video_codec": video.get("codec_name") if video else None,
        "audio_codec": audio.get("codec_name") if audio else None,
        "sample_rate": int(audio["sample_rate"]) if audio and audio.get("sample_rate") else None,
        "channels": int(audio["channels"]) if audio and audio.get("channels") else None,
        "channel_layout": audio.get("channel_layout") if audio else None,
        "pix_fmt": video.get("pix_fmt") if video else None,
        "color_space": video.get("color_space") if video else None,
        "color_transfer": video.get("color_transfer") if video else None,
        "color_primaries": video.get("color_primaries") if video else None,
        "hdr": bool(video and video.get("color_transfer") in {"smpte2084", "arib-std-b67"}),
        "rotation": _rotation(video) if video else 0,
        "time_base": (video or audio or {}).get("time_base"),
        "format_name": fmt.get("format_name"),
        "size_bytes": int(fmt.get("size") or path.stat().st_size),
        "bit_rate": int(fmt["bit_rate"]) if fmt.get("bit_rate") else None,
    }
    return info


def classify_media(path: Path, probe: dict) -> str:
    suffix = path.suffix.lower()
    if suffix in SUBTITLE_EXTENSIONS:
        return "subtitle"
    if probe.get("video_codec") and suffix not in AUDIO_EXTENSIONS:
        return "footage"
    if probe.get("audio_codec"):
        return "audio"
    if suffix in IMAGE_EXTENSIONS:
        return "image"
    if suffix in VIDEO_EXTENSIONS:
        return "footage"
    raise ValueError(f"unsupported file type: {suffix or path.name}")


def fingerprint(path: Path) -> str:
    digest = hashlib.sha256()
    size = path.stat().st_size
    digest.update(str(size).encode())
    with path.open("rb") as handle:
        digest.update(handle.read(1024 * 1024))
        if size > 1024 * 1024 + 65536:
            handle.seek(-65536, 2)
            digest.update(handle.read(65536))
    return digest.hexdigest()


def needs_proxy(duration_ms: int, height: int | None) -> bool:
    return int(duration_ms) >= 10 * 60 * 1000 or (height or 0) > 1080


def make_proxy(source: Path, dest: Path) -> dict:
    dest.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-nostdin",
        "-hide_banner",
        "-i",
        str(source),
        "-vf",
        "scale=-2:720",
        "-c:v",
        "libx264",
        "-preset",
        "veryfast",
        "-crf",
        "28",
        "-c:a",
        "aac",
        "-b:a",
        "128k",
        "-movflags",
        "+faststart",
        str(dest),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-1500:] or "proxy render failed")
    info = probe_file(dest)
    return {"path": str(dest), "mapping": "identity", "duration_ms": info["duration_ms"]}


def iter_media_files(path: Path) -> list[Path]:
    if path.is_file():
        return [path]
    files = []
    for child in sorted(path.iterdir()):
        if child.is_file() and child.suffix.lower() in VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | IMAGE_EXTENSIONS | SUBTITLE_EXTENSIONS:
            files.append(child)
    return files


def _duration_ms(fmt: dict, video: dict | None, audio: dict | None) -> int:
    for source in (fmt, video or {}, audio or {}):
        if source.get("duration"):
            return int((Decimal(str(source["duration"])) * 1000).to_integral_value(ROUND_HALF_UP))
    return 0


def _frame_rate(video: dict | None) -> tuple[int, int, str | None, str | None]:
    if not video:
        return 0, 1, None, None
    avg = video.get("avg_frame_rate")
    raw = video.get("r_frame_rate")
    chosen = avg if avg and avg != "0/0" else raw
    if not chosen or chosen == "0/0":
        return 25, 1, avg, raw
    num, den = chosen.split("/")
    num_i, den_i = int(num), int(den)
    if den_i <= 0 or num_i <= 0:
        return 25, 1, avg, raw
    return num_i, den_i, avg, raw


def _is_vfr(avg: str | None, raw: str | None) -> bool:
    if not avg or not raw or "0/0" in {avg, raw}:
        return False

    def as_float(rate: str) -> float:
        num, den = rate.split("/")
        den_i = int(den)
        return int(num) / den_i if den_i else 0.0

    return abs(as_float(avg) - as_float(raw)) > 0.5


def _rotation(video: dict) -> int:
    tags = video.get("tags") or {}
    if tags.get("rotate"):
        return int(float(tags["rotate"]))
    for side in video.get("side_data_list") or []:
        if "rotation" in side:
            return int(float(side["rotation"]))
    return 0
