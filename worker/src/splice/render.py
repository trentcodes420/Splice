from __future__ import annotations

import os
import subprocess
from pathlib import Path

from splice.media import probe_file
from splice.util import ms_to_ffmpeg


def zoom_scale_at(effect: dict, segment_in: int, segment_out: int) -> float:
    target = float(effect.get("scale") or 1)
    span = max(1, int(effect["end_ms"]) - int(effect["start_ms"]))
    mid = (segment_in + segment_out) / 2
    progress = max(0.0, min(1.0, (mid - int(effect["start_ms"])) / span))
    if progress < 0.35:
        weight = _smooth(progress / 0.35)
    elif progress > 0.7:
        weight = _smooth((1 - progress) / 0.3)
    else:
        weight = 1.0
    return 1 + (target - 1) * weight


def crop_filter(scale: float, cx: float, cy: float, width: int, height: int) -> str:
    if scale <= 1.01:
        return f"scale={width}:{height}:flags=bicubic"
    crop_w = max(2, int(width / scale) // 2 * 2)
    crop_h = max(2, int(height / scale) // 2 * 2)
    x = int(cx * width - crop_w / 2)
    y = int(cy * height - crop_h / 2)
    x = max(0, min(width - crop_w, x))
    y = max(0, min(height - crop_h, y))
    return f"crop={crop_w}:{crop_h}:{x}:{y},scale={width}:{height}:flags=bicubic"


def ensure_whoosh(cache: Path) -> Path:
    path = cache / "whoosh.wav"
    if path.exists() and path.stat().st_size > 0:
        return path
    path.parent.mkdir(parents=True, exist_ok=True)
    cmd = [
        "ffmpeg",
        "-y",
        "-nostdin",
        "-hide_banner",
        "-f",
        "lavfi",
        "-i",
        "anoisesrc=color=pink:duration=0.25:sample_rate=48000",
        "-af",
        "highpass=f=900,afade=t=in:d=0.02,afade=t=out:st=0.08:d=0.17,volume=0.5",
        str(path),
    ]
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-800:] or "could not create the whoosh")
    return path


def render_timeline(timeline: dict, media_by_id: dict, dest: Path, cache: Path, preset: str = "preview", allow_hdr: bool = False) -> dict:
    for media in media_by_id.values():
        if media["probe"].get("hdr") and not allow_hdr:
            raise ValueError("This source is HDR. Splice will not convert it to SDR unless you explicitly allow HDR handling.")
    dest.parent.mkdir(parents=True, exist_ok=True)
    suffix = ".mov" if preset == "prores" else ".mp4"
    final = dest.with_suffix(suffix) if dest.suffix.lower() not in {".mp4", ".mov"} else dest
    tmp = final.with_name(f"{final.stem}.part{final.suffix}")
    whoosh = None
    sounds = _sound_clips(timeline)
    if any(clip.get("asset") == "whoosh" and not clip.get("asset_path") for clip in sounds):
        whoosh = ensure_whoosh(cache)
    cmd, graph, ass_path, warnings = build_command(timeline, media_by_id, tmp, whoosh, preset)
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        tmp.unlink(missing_ok=True)
        tail = proc.stderr[-2000:]
        raise RuntimeError(tail or "ffmpeg failed")
    try:
        info = probe_file(tmp)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    if not info.get("video_codec"):
        tmp.unlink(missing_ok=True)
        raise RuntimeError("export has no video stream")
    if info.get("duration_ms", 0) <= 0:
        tmp.unlink(missing_ok=True)
        raise RuntimeError("export duration is empty")
    os.replace(tmp, final)
    return {
        "path": str(final),
        "probe": info,
        "warnings": warnings,
        "filtergraph": graph,
        "captions_file": str(ass_path) if ass_path else None,
        "preset": preset,
    }


def build_command(timeline: dict, media_by_id: dict, dest: Path, whoosh: Path | None, preset: str) -> tuple[list[str], str, Path | None, list[str]]:
    warnings: list[str] = []
    segments = _video_segments(timeline)
    if not segments:
        raise ValueError("timeline has no video")
    sequence = timeline["sequence"]
    out_w, out_h = int(sequence["width"]), int(sequence["height"])
    fps = _fps(timeline)
    cmd = ["ffmpeg", "-y", "-nostdin", "-hide_banner"]
    filters = []
    webcam_index = None
    webcam = sequence.get("webcam") or {}
    for index, segment in enumerate(segments):
        path = media_by_id[segment["media_id"]]["path"]
        cmd.extend(["-i", path])
    if sequence.get("layout") == "stack" and webcam.get("media_id"):
        cmd.extend(["-i", media_by_id[webcam["media_id"]]["path"]])
        webcam_index = len(segments)
    for index, segment in enumerate(segments):
        filters.append(_video_chain(segment, index, out_w, out_h, fps, sequence, webcam_index))
        if _segment_has_audio(segment, media_by_id):
            filters.append(_audio_chain(segment, index))
        else:
            warnings.append(f"segment {index} has no audio; silence was generated")
    missing_audio = [i for i, segment in enumerate(segments) if not _segment_has_audio(segment, media_by_id)]
    if sequence.get("note"):
        warnings.append(str(sequence["note"]))
    if missing_audio:
        cmd.extend(["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"])
        null_index = len(segments) + (1 if webcam_index is not None else 0)
        filters.append(f"[{null_index}:a]asplit={len(missing_audio)}" + "".join(f"[ns{i}]" for i in range(len(missing_audio))))
        for slot, segment_index in enumerate(missing_audio):
            duration = (segments[segment_index]["source_out"] - segments[segment_index]["source_in"]) / 1000
            filters.append(f"[ns{slot}]atrim=0:{duration:.3f},asetpts=PTS-STARTPTS,aformat=channel_layouts=stereo[a{segment_index}]")
    count = len(segments)
    concat_inputs = "".join(f"[v{i}][a{i}]" for i in range(count))
    filters.append(f"{concat_inputs}concat=n={count}:v=1:a=1[vcat][acat]")
    audio_out = "[acat]"
    extra_inputs = []
    sounds = _sound_clips(timeline)
    if sounds:
        for sound in sounds:
            if sound.get("asset") == "whoosh" and not sound.get("asset_path"):
                if whoosh is None:
                    raise RuntimeError("whoosh asset is missing")
                extra_inputs.append(whoosh)
            elif sound.get("asset_path"):
                extra_inputs.append(Path(sound["asset_path"]))
            elif sound.get("media_id"):
                extra_inputs.append(Path(media_by_id[sound["media_id"]]["path"]))
            else:
                warnings.append("a sound clip had no file and was skipped")
        if extra_inputs:
            base = len(segments) + (1 if webcam_index is not None else 0) + (1 if missing_audio else 0)
            for path in extra_inputs:
                cmd.extend(["-i", str(path)])
            labels = []
            for index, sound in enumerate(sounds[: len(extra_inputs)]):
                delay = int(sound["timeline_in_ms"])
                gain = _db_to_lin(float(sound.get("gain_db") or -8))
                duration = max(0.05, (int(sound["timeline_out_ms"]) - int(sound["timeline_in_ms"])) / 1000)
                label = f"[mix{index}]"
                filters.append(
                    f"[{base + index}:a]atrim=0:{duration:.3f},asetpts=PTS-STARTPTS,volume={gain:.4f},adelay={delay}|{delay}{label}"
                )
                labels.append(label)
            if len(labels) == 1:
                bus = labels[0]
            else:
                filters.append("".join(labels) + f"amix=inputs={len(labels)}:normalize=0:duration=longest[sfxbus]")
                bus = "[sfxbus]"
            filters.append(f"{bus}asplit=2[sfxkey][sfxmix]")
            filters.append("[acat][sfxkey]sidechaincompress=threshold=0.05:ratio=4:attack=15:release=200[ducked]")
            filters.append("[ducked][sfxmix]amix=inputs=2:normalize=0:duration=first[amixed]")
            audio_out = "[amixed]"
    noise_index = len(segments) + (1 if webcam_index is not None else 0) + (1 if missing_audio else 0) + len(extra_inputs)
    cmd.extend(["-f", "lavfi", "-t", "60", "-i", "anoisesrc=color=white:sample_rate=48000:amplitude=0.0004"])
    filters.append(f"[{noise_index}:a]aformat=channel_layouts=stereo,volume=0.15[floor]")
    filters.append(
        f"{audio_out}[floor]amix=inputs=2:duration=first:normalize=0,"
        "loudnorm=I=-16:TP=-1.5:LRA=11:linear=true,aresample=48000,aformat=channel_layouts=stereo[aout]"
    )
    ass_path = None
    caption_track = next(item for item in timeline["tracks"] if item["kind"] == "captions")
    if caption_track["clips"] and not caption_track.get("hidden"):
        ass_path = dest.with_suffix(".ass")
        ass_path.write_text(_ass(caption_track["clips"], out_w, out_h), encoding="utf-8")
        escaped = _escape_filter_path(str(ass_path))
        filters.append(f"[vcat]ass='{escaped}'[vout]")
        video_out = "[vout]"
    else:
        video_out = "[vcat]"
    graph = ";".join(part for part in filters if part)
    cmd.extend(["-filter_complex", graph, "-map", video_out, "-map", "[aout]"])
    cmd.extend(_encode_args(preset))
    cmd.append(str(dest))
    return cmd, graph, ass_path, warnings


def _video_segments(timeline: dict) -> list[dict]:
    segments = []
    for item in timeline["tracks"]:
        if item["kind"] != "video" or item.get("hidden"):
            continue
        for clip in item["clips"]:
            segments.extend(_split_clip(clip))
    segments.sort(key=lambda segment: segment["timeline_in"])
    return segments


def _split_clip(clip: dict) -> list[dict]:
    start, end = int(clip["source_in_ms"]), int(clip["source_out_ms"])
    points = {start, end}
    for effect in clip.get("effects") or []:
        effect_start = max(start, int(effect["start_ms"]))
        effect_end = min(end, int(effect["end_ms"]))
        if effect_end <= effect_start:
            continue
        points.add(effect_start)
        points.add(effect_end)
        if effect.get("type") == "zoom":
            span = int(effect["end_ms"]) - int(effect["start_ms"])
            for fraction in (0.2, 0.45, 0.75):
                mark = int(effect["start_ms"] + span * fraction)
                if start < mark < end:
                    points.add(mark)
    ordered = sorted(points)
    raw = []
    for left, right in zip(ordered, ordered[1:]):
        if right - left < 40:
            continue
        active = []
        for effect in clip.get("effects") or []:
            if int(effect["start_ms"]) <= left and int(effect["end_ms"]) >= right:
                active.append(effect)
        timeline_in = int(clip["timeline_in_ms"]) + (left - start)
        raw.append(
            {
                "media_id": clip["media_id"],
                "source_in": left,
                "source_out": right,
                "timeline_in": timeline_in,
                "effects": active,
                "transform": clip.get("transform"),
                "has_source_audio": True,
            }
        )
    return raw or [
        {
            "media_id": clip["media_id"],
            "source_in": start,
            "source_out": end,
            "timeline_in": int(clip["timeline_in_ms"]),
            "effects": [],
            "transform": clip.get("transform"),
            "has_source_audio": True,
        }
    ]


def _video_chain(segment: dict, index: int, width: int, height: int, fps: str, sequence: dict | None = None, webcam_index: int | None = None) -> str:
    sequence = sequence or {}
    cx, cy = _focal(sequence, int(segment.get("timeline_in") or 0))
    if sequence.get("layout") == "stack":
        return _stack_chain(segment, index, width, height, fps, sequence, cx, cy, webcam_index)
    chain = f"[{index}:v]trim=start={ms_to_ffmpeg(segment['source_in'])}:end={ms_to_ffmpeg(segment['source_out'])},setpts=PTS-STARTPTS"
    chain += "," + _cover_crop(width, height, cx, cy)
    zoom = next((effect for effect in segment["effects"] if effect.get("type") == "zoom"), None)
    transform = segment.get("transform") or {}
    scale = float(transform.get("scale") or 1)
    cx = float(transform.get("cx") or 0.5)
    cy = float(transform.get("cy") or 0.5)
    if zoom:
        scale = max(scale, zoom_scale_at(zoom, segment["source_in"], segment["source_out"]))
        cx = float(zoom.get("cx", cx))
        cy = float(zoom.get("cy", cy))
    if scale > 1.01:
        chain += "," + crop_filter(scale, cx, cy, width, height)
    shake = next((effect for effect in segment["effects"] if effect.get("type") == "shake"), None)
    if shake:
        pixels = max(2, int(shake.get("pixels") or 6))
        chain += f",crop=w=iw-{pixels * 2}:h=ih-{pixels * 2}:x='{pixels}+{max(1, pixels // 2)}*sin(20*t)':y='{pixels}+{max(1, pixels // 2)}*cos(17*t)',scale={width}:{height}"
    if any(effect.get("type") == "flash" for effect in segment["effects"]):
        chain += ",eq=brightness=0.18:saturation=0.8"
    color = next((effect for effect in segment["effects"] if effect.get("type") == "color"), None)
    if color:
        chain += f",eq=saturation={float(color.get('saturation', 1))}:brightness={float(color.get('brightness', 0))}"
    if any(effect.get("type") == "vignette" for effect in segment["effects"]):
        chain += ",vignette=PI/5"
    speed = _speed(segment)
    if speed and abs(speed - 1) > 0.01:
        chain += f",setpts=PTS/{speed}"
    chain += f",fps={fps},format=yuv420p,setsar=1[v{index}]"
    return chain


def _cover_crop(width: int, height: int, cx: float, cy: float) -> str:
    cx = max(0.0, min(1.0, float(cx)))
    cy = max(0.0, min(1.0, float(cy)))
    return (
        f"scale={width}:{height}:force_original_aspect_ratio=increase,"
        f"crop={width}:{height}:(iw-{width})*{cx:.4f}:(ih-{height})*{cy:.4f}"
    )


def _stack_chain(segment: dict, index: int, width: int, height: int, fps: str, sequence: dict, cx: float, cy: float, webcam_index: int | None) -> str:
    top_h = max(2, (height // 2) // 2 * 2)
    bot_h = max(2, height - top_h)
    trim = f"trim=start={ms_to_ffmpeg(segment['source_in'])}:end={ms_to_ffmpeg(segment['source_out'])},setpts=PTS-STARTPTS"
    webcam = sequence.get("webcam") or {}
    region = webcam.get("region") or {"cx": 0.5, "cy": 0.8, "rw": 0.45, "rh": 0.35}
    if webcam_index is not None:
        lines = [
            f"[{index}:v]{trim}[g{index}]",
            f"[g{index}]{_cover_crop(width, top_h, cx, cy)}[top{index}]",
            f"[{webcam_index}:v]{trim},{_cover_crop(width, bot_h, 0.5, 0.5)}[bot{index}]",
        ]
    else:
        lines = [f"[{index}:v]{trim},split[g{index}][s{index}]", f"[g{index}]{_cover_crop(width, top_h, cx, cy)}[top{index}]"]
        rw = max(0.05, min(1.0, float(region.get("rw") or 0.45)))
        rh = max(0.05, min(1.0, float(region.get("rh") or 0.35)))
        rcx = max(0.0, min(1.0, float(region.get("cx") or 0.5)))
        rcy = max(0.0, min(1.0, float(region.get("cy") or 0.8)))
        lines.append(
            f"[s{index}]crop=w=iw*{rw:.4f}:h=ih*{rh:.4f}:x=max(0\\,iw*{rcx:.4f}-iw*{rw:.4f}/2):y=max(0\\,ih*{rcy:.4f}-ih*{rh:.4f}/2),"
            f"scale={width}:{bot_h}:force_original_aspect_ratio=increase,crop={width}:{bot_h}[bot{index}]"
        )
    lines.append(f"[top{index}][bot{index}]vstack,fps={fps},format=yuv420p,setsar=1[v{index}]")
    return ";".join(lines)


def _focal(sequence: dict, at_ms: int) -> tuple[float, float]:
    keys = sequence.get("keyframes") or [{"at_ms": 0, "cx": 0.5, "cy": 0.5}]
    keys = sorted(keys, key=lambda item: int(item.get("at_ms") or 0))
    if at_ms <= int(keys[0].get("at_ms") or 0):
        return _axis(keys[0], "cx"), _axis(keys[0], "cy")
    for left, right in zip(keys, keys[1:]):
        a, b = int(left.get("at_ms") or 0), int(right.get("at_ms") or 0)
        if a <= at_ms <= b and b > a:
            weight = (at_ms - a) / (b - a)
            cx = _axis(left, "cx") + (_axis(right, "cx") - _axis(left, "cx")) * weight
            cy = _axis(left, "cy") + (_axis(right, "cy") - _axis(left, "cy")) * weight
            return cx, cy
    last = keys[-1]
    return _axis(last, "cx"), _axis(last, "cy")


def _axis(item: dict, name: str) -> float:
    value = item.get(name)
    if value is None:
        return 0.5
    return float(value)


def _audio_chain(segment: dict, index: int) -> str:
    duration = (segment["source_out"] - segment["source_in"]) / 1000
    speed = _speed(segment)
    if speed and abs(speed - 1) > 0.01:
        duration = duration / speed
    fade = min(0.03, max(0.005, duration / 5))
    chain = (
        f"[{index}:a]atrim=start={ms_to_ffmpeg(segment['source_in'])}:end={ms_to_ffmpeg(segment['source_out'])},"
        f"asetpts=PTS-STARTPTS,aformat=channel_layouts=stereo,aresample=48000"
    )
    if speed and 0.5 <= speed <= 2.0:
        chain += f",atempo={speed:.4f}"
    chain += f",afade=t=in:st=0:d={fade:.3f},afade=t=out:st={max(0, duration - fade):.3f}:d={fade:.3f}[a{index}]"
    return chain


def _speed(segment: dict) -> float | None:
    effect = next((item for item in segment["effects"] if item.get("type") == "speed"), None)
    if not effect:
        return None
    return float(effect.get("factor") or 1)


def _segment_has_audio(segment: dict, media_by_id: dict) -> bool:
    return bool(media_by_id[segment["media_id"]]["probe"].get("audio_codec"))


def _sound_clips(timeline: dict) -> list[dict]:
    clips = []
    solos = [item for item in timeline["tracks"] if item["kind"] == "audio" and item.get("solo")]
    for item in timeline["tracks"]:
        if item["kind"] != "audio" or item.get("mute"):
            continue
        if solos and item not in solos:
            continue
        for clip in item["clips"]:
            if clip.get("role") in {"sfx", "music"}:
                clips.append(clip)
    return clips


def _encode_args(preset: str) -> list[str]:
    if preset == "prores":
        return ["-c:v", "prores_ks", "-profile:v", "3", "-c:a", "pcm_s16le"]
    if preset == "hevc":
        return ["-c:v", "libx265", "-preset", "medium", "-crf", "22", "-tag:v", "hvc1", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
    if preset == "final":
        return ["-c:v", "libx264", "-preset", "slow", "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k", "-movflags", "+faststart"]


def _fps(timeline: dict) -> str:
    num = int(timeline.get("fps_num") or 25)
    den = int(timeline.get("fps_den") or 1)
    if den <= 0 or num <= 0:
        return "25"
    return f"{num}/{den}"


def _ass(captions: list[dict], width: int, height: int) -> str:
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, OutlineColour, BackColour, Bold, Italic, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
Style: Default,Arial,{captions[0].get("style", {}).get("font_size", 42) if captions else 42},&H00FFFFFF,&H00000000,&H64000000,1,0,1,2,0,2,40,40,48,1

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    lines = [header]
    for caption in captions:
        text = str(caption.get("text") or "").replace("\n", "\\N").replace("{", "(").replace("}", ")")
        style = caption.get("style") or {}
        overrides = []
        if style.get("color"):
            overrides.append(f"\\c{_ass_bgr(str(style['color']))}")
        if style.get("outline") is not None:
            overrides.append(f"\\bord{max(0, int(style['outline']))}")
        if style.get("fade"):
            overrides.append("\\fad(120,120)")
        prefix = "{" + "".join(overrides) + "}" if overrides else ""
        margin_v = int(style.get("margin_v") or 0)
        lines.append(
            f"Dialogue: 0,{_ass_time(caption['timeline_in_ms'])},{_ass_time(caption['timeline_out_ms'])},Default,,0,0,{margin_v},,{prefix}{text}"
        )
    return "\n".join(lines) + "\n"


def _ass_bgr(color: str) -> str:
    text = color.strip().lstrip("#")
    if len(text) != 6:
        text = "FFFFFF"
    red, green, blue = text[0:2], text[2:4], text[4:6]
    return f"&H{blue}{green}{red}&"


def _ass_time(ms: int) -> str:
    ms = max(0, int(ms))
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, milli = divmod(rem, 1000)
    return f"{hours}:{minutes:02d}:{seconds:02d}.{milli // 10:02d}"


def _escape_filter_path(path: str) -> str:
    return path.replace("\\", "\\\\").replace(":", "\\:").replace("'", r"\'")


def _db_to_lin(db: float) -> float:
    return 10 ** (db / 20)


def _smooth(value: float) -> float:
    value = max(0.0, min(1.0, value))
    return value * value * (3 - 2 * value)
