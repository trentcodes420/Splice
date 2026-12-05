from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from splice import caption_presets, font_library, text_animation, text_style
from splice.fonts import default_family, find_face, require_face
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


def render_timeline(timeline: dict, media_by_id: dict, dest: Path, cache: Path, preset: str = "preview", allow_hdr: bool = False, font_dirs: list[Path] | None = None, profile: dict | None = None) -> dict:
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
    cmd, graph, ass_path, warnings = build_command(timeline, media_by_id, tmp, whoosh, preset, font_dirs)
    substitutions = font_substitutions(timeline, font_dirs)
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
    # Phase 3B Track A: the render carries its own edit map. Editorial
    # joins in continuous footage are not recoverable from pixels, so
    # the timeline's true segment boundaries are written to a sidecar
    # next to the output, and the file itself gets metadata tags
    # naming it a Splice render and pointing at that sidecar. A
    # metadata failure never fails the render; it is recorded.
    embedded = _embed_splice_metadata(final)
    if not embedded:
        warnings = warnings + ["splice metadata tags could not be embedded; the edit-map sidecar is the authoritative record"]
    edit_map = None
    try:
        from splice import editmap

        edit_map = editmap.write_edit_map(final, timeline, preset=preset, profile=profile)
    except Exception as exc:  # a sidecar failure must not lose a finished render
        warnings = warnings + [f"edit-map sidecar could not be written: {exc}"]
    return {
        "path": str(final),
        "probe": info,
        "warnings": warnings,
        "font_substitutions": substitutions,
        "filtergraph": graph,
        "captions_file": str(ass_path) if ass_path else None,
        "preset": preset,
        "edit_map": edit_map,
        "embedded_metadata": embedded,
    }


def _embed_splice_metadata(final: Path) -> bool:
    """Stream-copy remux adding title/comment tags that name this a
    Splice render and point at its edit-map sidecar. Returns False
    (leaving the render untouched) when the remux fails."""
    from splice.editmap import sidecar_path

    sidecar = sidecar_path(final)
    tagged = final.with_name(f"{final.stem}.tagged{final.suffix}")
    cmd = [
        "ffmpeg", "-y", "-nostdin", "-hide_banner", "-v", "error",
        "-i", str(final), "-map", "0", "-c", "copy",
        "-metadata", "title=Splice render",
        "-metadata", f"comment=Splice render; edit map: {sidecar.name}",
    ]
    if final.suffix.lower() == ".mp4":
        cmd += ["-movflags", "+faststart"]
    cmd.append(str(tagged))
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0 or not tagged.exists() or tagged.stat().st_size <= 0:
        tagged.unlink(missing_ok=True)
        return False
    os.replace(tagged, final)
    return True


def build_command(timeline: dict, media_by_id: dict, dest: Path, whoosh: Path | None, preset: str, font_dirs: list[Path] | None = None) -> tuple[list[str], str, Path | None, list[str]]:
    warnings: list[str] = []
    segments = _video_segments(timeline)
    if not segments:
        raise ValueError("timeline has no video")
    sequence = timeline["sequence"]
    out_w, out_h = int(sequence["width"]), int(sequence["height"])
    fps = _fps(timeline)
    cmd = ["ffmpeg", "-y", "-nostdin", "-hide_banner"]
    filters = []
    webcam = sequence.get("webcam") or {}
    # Input allocation: ONE ffmpeg input per distinct source media, no matter
    # how many segments use it. The old graph repeated the same file as a
    # separate -i per segment, so ffmpeg re-decoded the source from the start
    # for every segment (see RENDER_PERF.md). Now each input is decoded once
    # and split into per-segment branches below.
    input_args: list[list[str]] = []

    def add_input(args: list[str]) -> int:
        input_args.append(args)
        return len(input_args) - 1

    media_input: dict[str, int] = {}
    for segment in segments:
        media_id = segment["media_id"]
        if media_id not in media_input:
            media_input[media_id] = add_input(["-i", media_by_id[media_id]["path"]])
    webcam_index = None
    if sequence.get("layout") == "stack" and webcam.get("media_id"):
        webcam_index = add_input(["-i", media_by_id[webcam["media_id"]]["path"]])
    # Per-segment source labels: a split branch when the media feeds several
    # segments, the bare input label when it feeds exactly one.
    video_src: list[str] = []
    audio_src: list[str] = []
    segments_by_media: dict[str, list[int]] = {}
    for index, segment in enumerate(segments):
        segments_by_media.setdefault(segment["media_id"], []).append(index)
    split_labels: dict[int, tuple[str, str]] = {}
    for media_id, indices in segments_by_media.items():
        source = media_input[media_id]
        if len(indices) == 1:
            split_labels[indices[0]] = (f"{source}:v", f"{source}:a")
            continue
        filters.append(f"[{source}:v]split={len(indices)}" + "".join(f"[vs{i}]" for i in indices))
        if any(_segment_has_audio(segments[i], media_by_id) for i in indices):
            filters.append(f"[{source}:a]asplit={len(indices)}" + "".join(f"[as{i}]" for i in indices))
        for i in indices:
            split_labels[i] = (f"vs{i}", f"as{i}")
    for index, segment in enumerate(segments):
        video_src.append(split_labels[index][0])
        audio_src.append(split_labels[index][1])
    webcam_label = f"{webcam_index}:v" if webcam_index is not None else None
    for index, segment in enumerate(segments):
        filters.append(_video_chain(segment, video_src[index], out_w, out_h, fps, sequence, webcam_label, index=index))
        if _segment_has_audio(segment, media_by_id):
            filters.append(_audio_chain(segment, audio_src[index], index=index))
        else:
            warnings.append(f"segment {index} has no audio; silence was generated")
    missing_audio = [i for i, segment in enumerate(segments) if not _segment_has_audio(segment, media_by_id)]
    if sequence.get("note"):
        warnings.append(str(sequence["note"]))
    if missing_audio:
        null_index = add_input(["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"])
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
            extra_indices = [add_input(["-i", str(path)]) for path in extra_inputs]
            labels = []
            for index, sound in enumerate(sounds[: len(extra_inputs)]):
                delay = int(sound["timeline_in_ms"])
                gain = _db_to_lin(float(sound.get("gain_db") or -8))
                duration = max(0.05, (int(sound["timeline_out_ms"]) - int(sound["timeline_in_ms"])) / 1000)
                label = f"[mix{index}]"
                filters.append(
                    f"[{extra_indices[index]}:a]atrim=0:{duration:.3f},asetpts=PTS-STARTPTS,volume={gain:.4f},adelay={delay}|{delay}{label}"
                )
                labels.append(label)
            if len(labels) == 1:
                bus = labels[0]
            else:
                filters.append("".join(labels) + f"amix=inputs={len(labels)}:normalize=0:duration=longest[sfxbus]")
                bus = "[sfxbus]"
            # Pad the SFX bus to the full timeline duration before it feeds
            # sidechaincompress. The bus otherwise ends at the last SFX
            # (adelay+atrim streams are short), and sidechaincompress stalls
            # forever waiting for sidechain frames that will never arrive —
            # the render freezes just after the last SFX ends (see
            # RENDER_PERF.md). apad+atrim keeps both branches full-length.
            total_s = 0.0
            for segment in segments:
                seg_dur = (segment["source_out"] - segment["source_in"]) / 1000
                seg_speed = _speed(segment)
                if seg_speed and abs(seg_speed - 1) > 0.01:
                    seg_dur = seg_dur / seg_speed
                total_s = max(total_s, segment["timeline_in"] / 1000 + seg_dur)
            filters.append(f"{bus}apad,atrim=0:{total_s:.3f},asetpts=PTS-STARTPTS[sfxpad]")
            filters.append("[sfxpad]asplit=2[sfxkey][sfxmix]")
            filters.append("[acat][sfxkey]sidechaincompress=threshold=0.05:ratio=4:attack=15:release=200[ducked]")
            filters.append("[ducked][sfxmix]amix=inputs=2:normalize=0:duration=first[amixed]")
            audio_out = "[amixed]"
    noise_index = add_input(["-f", "lavfi", "-t", "60", "-i", "anoisesrc=color=white:sample_rate=48000:amplitude=0.0004"])
    filters.append(f"[{noise_index}:a]aformat=channel_layouts=stereo,volume=0.15[floor]")
    target_lufs = float((timeline.get("audio") or {}).get("target_lufs") or -16.0)
    filters.append(
        f"{audio_out}[floor]amix=inputs=2:duration=first:normalize=0,"
        f"loudnorm=I={target_lufs:g}:TP=-1.5:LRA=11:linear=true,aresample=48000,aformat=channel_layouts=stereo[aout]"
    )
    ass_path = None
    caption_track = next(item for item in timeline["tracks"] if item["kind"] == "captions")
    if caption_track["clips"] and not caption_track.get("hidden"):
        substitution_report: list[dict] = []
        prepared = _prepare_captions(caption_track["clips"], font_dirs, substitution_report)
        for caption in prepared:
            warnings.extend(text_style.style_warnings(caption.get("style") or {}))
        for entry in substitution_report:
            warnings.append(
                f"font substitution: caption requested {entry['requested_family'] or 'no font'}; "
                f"rendered with {entry['used_family']} ({entry['reason']})"
            )
        ass_path = dest.with_suffix(".ass")
        font_dir = _stage_fonts(prepared, dest)
        ass_path.write_text(_ass(prepared, out_w, out_h), encoding="utf-8")
        escaped = _escape_filter_path(str(ass_path))
        fonts = _escape_filter_path(str(font_dir))
        filters.append(f"[vcat]ass='{escaped}':fontsdir='{fonts}'[vout]")
        video_out = "[vout]"
    else:
        video_out = "[vcat]"
    graph = ";".join(part for part in filters if part)
    for args in input_args:
        cmd.extend(args)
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


def _video_chain(segment: dict, source_label: str, width: int, height: int, fps: str, sequence: dict | None = None, webcam_label: str | None = None, index: int = 0) -> str:
    sequence = sequence or {}
    cx, cy = _focal(sequence, int(segment.get("timeline_in") or 0))
    if sequence.get("layout") == "stack":
        return _stack_chain(segment, source_label, width, height, fps, sequence, cx, cy, webcam_label, index)
    chain = f"[{source_label}]trim=start={ms_to_ffmpeg(segment['source_in'])}:end={ms_to_ffmpeg(segment['source_out'])},setpts=PTS-STARTPTS"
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
        chain += f",eq=saturation={float(color.get('saturation', 1))}:brightness={float(color.get('brightness', 0))}:contrast={float(color.get('contrast', 1))}"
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


def _stack_chain(segment: dict, source_label: str, width: int, height: int, fps: str, sequence: dict, cx: float, cy: float, webcam_label: str | None, index: int = 0) -> str:
    top_h = max(2, (height // 2) // 2 * 2)
    bot_h = max(2, height - top_h)
    trim = f"trim=start={ms_to_ffmpeg(segment['source_in'])}:end={ms_to_ffmpeg(segment['source_out'])},setpts=PTS-STARTPTS"
    webcam = sequence.get("webcam") or {}
    region = webcam.get("region") or {"cx": 0.5, "cy": 0.8, "rw": 0.45, "rh": 0.35}
    if webcam_label is not None:
        lines = [
            f"[{source_label}]{trim}[g{index}]",
            f"[g{index}]{_cover_crop(width, top_h, cx, cy)}[top{index}]",
            f"[{webcam_label}]{trim},{_cover_crop(width, bot_h, 0.5, 0.5)}[bot{index}]",
        ]
    else:
        lines = [f"[{source_label}]{trim},split[g{index}][s{index}]", f"[g{index}]{_cover_crop(width, top_h, cx, cy)}[top{index}]"]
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


def _audio_chain(segment: dict, source_label: str, index: int = 0) -> str:
    # `source_label` may be passed positionally as the old integer input
    # index by legacy callers; normalise that form to a label.
    if isinstance(source_label, int):
        index = source_label
        source_label = f"{index}:a"
    duration = (segment["source_out"] - segment["source_in"]) / 1000
    speed = _speed(segment)
    if speed and abs(speed - 1) > 0.01:
        duration = duration / speed
    fade = min(0.03, max(0.005, duration / 5))
    chain = (
        f"[{source_label}]atrim=start={ms_to_ffmpeg(segment['source_in'])}:end={ms_to_ffmpeg(segment['source_out'])},"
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


def _unnamed_face(font_dirs: list[Path] | None) -> dict:
    for family in ("Helvetica", "Arial"):
        face = find_face(family, extra=font_dirs)
        if face is not None and Path(face["path"]).is_file():
            return face
    return require_face(default_family(extra=font_dirs), extra=font_dirs)


def _resolve_caption_face(named: str, font_dirs: list[Path] | None) -> dict:
    """Resolve a named caption font: installed catalog first, then the
    bundled registry library. A family that is nowhere available still
    raises via require_face — the fail-before-render gate is unchanged.
    Detect-only / not-redistributable registry families are never
    resolved from the bundle; they resolve only when locally installed.
    """
    try:
        face = require_face(named, extra=font_dirs)
        return {**face, "source": face.get("source") or "system"}
    except ValueError:
        bundled = font_library.find_bundled_face(named)
        if bundled is not None and Path(bundled["path"]).is_file():
            return bundled
        raise


def _prepare_captions(clips: list[dict], font_dirs: list[Path] | None, report: list[dict] | None = None) -> list[dict]:
    prepared = []
    for clip in clips:
        # A named caption preset resolves here, before any FFmpeg run:
        # an unknown preset_id raises exactly like an unknown font.
        # Stage 8 text controls validate at the same gate: unsupported
        # or out-of-range controls raise before FFmpeg, not after.
        style = text_style.validate_style(caption_presets.apply_preset(clip.get("style") or {}))
        clip = {**clip, "style": style}
        named = style.get("font_family")
        if named:
            face = _resolve_caption_face(str(named), font_dirs)
        else:
            face = _unnamed_face(font_dirs)
            if report is not None:
                # The unnamed-caption default used to be silent: the
                # caption asked for no font and quietly got whatever
                # face happened to be first. Report it instead.
                report.append(
                    {
                        "caption_id": clip.get("id"),
                        "requested_family": None,
                        "used_family": face["family"],
                        "used_source": face.get("source") or "system",
                        "reason": "caption named no font_family; the default face was substituted",
                    }
                )
        prepared.append({**clip, "_font": face})
    return prepared


def font_substitutions(timeline: dict, font_dirs: list[Path] | None = None) -> list[dict]:
    """Font substitutions a render of this timeline will perform.

    Recorded on the render result (render_timeline's
    ``font_substitutions``) and, as warning strings, in the renders
    table's warnings — never silent. Named-but-missing fonts are not
    substitutions: they fail before render, as before.
    """
    caption_track = next((item for item in timeline.get("tracks") or [] if item.get("kind") == "captions"), None)
    if not caption_track or not caption_track.get("clips") or caption_track.get("hidden"):
        return []
    report: list[dict] = []
    try:
        _prepare_captions(caption_track["clips"], font_dirs, report)
    except ValueError:
        return []
    return report


def _stage_fonts(captions: list[dict], dest: Path) -> Path:
    folder = dest.with_name(f"{dest.stem}.fonts")
    folder.mkdir(parents=True, exist_ok=True)
    for caption in captions:
        source = Path(caption["_font"]["path"])
        target = folder / source.name
        if not target.exists() or target.stat().st_size != source.stat().st_size:
            shutil.copyfile(source, target)
    return folder


def _ass(captions: list[dict], width: int, height: int) -> str:
    styles = []
    events = []
    for index, caption in enumerate(captions):
        # Idempotent: captions arriving via _prepare_captions are
        # already merged; a direct caller naming a preset gets the
        # same merge (and the same unknown-preset failure) here.
        # Stage 8 controls validate at this gate too.
        style = text_style.validate_style(caption_presets.apply_preset(caption.get("style") or {}))
        family = str((caption.get("_font") or {}).get("family") or style.get("font_family") or "Missing Font").replace(",", " ")
        size = int(style.get("font_size") or 42)
        outline_specs = text_style.outline_layer_specs(style)
        main_outline = outline_specs[-1] if outline_specs else {"width": 0, "color": "#000000"}
        outline = max(0, int(main_outline["width"]))
        if style.get("background") and style.get("background_padding") is not None:
            # libass derives BorderStyle-3 box padding from the outline
            # thickness (see text_style.APPROXIMATIONS).
            outline = max(0, int(style["background_padding"]))
        shadow = max(0, int(style.get("shadow") or 0))
        primary = _ass_colour(str(style["color"])) if style.get("color") else "&H00FFFFFF"
        secondary = _ass_colour(str(style["highlight_color"])) if style.get("highlight_color") else "&H00000000"
        outline_colour = _ass_colour(str(main_outline["color"])) if outline_specs else "&H00000000"
        back_alpha = text_style.alpha_hex(style["background_opacity"]) if style.get("background_opacity") is not None else "80"
        back_colour = _ass_colour(str(style["background_color"]), back_alpha) if style.get("background_color") else f"&H{back_alpha}000000"
        border_style = 3 if style.get("background") else 1
        bold = -1 if style.get("bold") else 0
        alignment = int(style.get("alignment") or 2)
        scale_x = int(style.get("scale_x") or 100)
        scale_y = int(style.get("scale_y") or 100)
        spacing = text_style.fmt(style["tracking"]) if style.get("tracking") is not None else "0"
        angle = text_style.fmt(-float(style["rotation"])) if style.get("rotation") is not None else "0"
        margin_l = int(style.get("margin_l") or 40)
        margin_r = int(style.get("margin_r") or 40)
        style_margin_v = int(style.get("margin_v") or 48)
        styles.append(
            f"Style: C{index},{family},{size},{primary},{secondary},{outline_colour},{back_colour},{bold},0,0,0,{scale_x},{scale_y},{spacing},{angle},{border_style},{outline},{shadow},{alignment},{margin_l},{margin_r},{style_margin_v},1"
        )
        shadow_layers = text_style.shadow_layer_specs(style)
        glow = style.get("outer_glow")
        layered = bool(shadow_layers or glow or len(outline_specs) > 1)
        if layered:
            # Back-layer style: same face, no box, no native outline/shadow;
            # per-layer colours come from override tags on each copy.
            styles.append(
                f"Style: C{index}B,{family},{size},{primary},{secondary},&H00000000,&HFF000000,{bold},0,0,0,{scale_x},{scale_y},{spacing},{angle},1,0,0,{alignment},{margin_l},{margin_r},{style_margin_v},1"
            )
        overrides = []
        if style.get("color"):
            overrides.append(f"\\c{_ass_bgr(str(style['color']))}")
        if outline_specs:
            overrides.append(text_style.colour_tag(str(main_outline["color"]), main_outline.get("opacity"), slot=3))
            overrides.append(f"\\bord{max(0, int(main_outline['width']))}")
        elif style.get("outline") is not None:
            overrides.append(f"\\bord{max(0, int(style['outline']))}")
        overrides.append(text_style.style_overrides(style, int(caption["timeline_out_ms"]) - int(caption["timeline_in_ms"])))
        if style.get("fade"):
            overrides.append("\\fad(120,120)")
        duration_ms = int(caption["timeline_out_ms"]) - int(caption["timeline_in_ms"])
        if style.get("motion"):
            overrides.append(_motion_overrides(str(style["motion"]), duration_ms))
        unit_mode = None
        unit_animation = None
        if style.get("animations"):
            built = text_animation.build_animation(
                list(style["animations"]), duration_ms, width, height,
                margin_v=int(style.get("margin_v") or 48),
            )
            overrides.append(built["overrides"])
            unit_mode = built["unit_mode"]
            unit_animation = built["unit_animation"]
        margin_v = int(style.get("margin_v") or 0)
        start, end = _ass_time(caption["timeline_in_ms"]), _ass_time(caption["timeline_out_ms"])
        small_caps = str(style.get("text_transform") or "").strip().lower() == "small_caps"
        if small_caps and unit_mode:
            # Unit animations rebuild the text themselves; small caps
            # fall back to uppercase there (recorded approximation is
            # about the simulation generally — see text_style).
            render_caption = _transformed_caption(caption, {**style, "text_transform": "uppercase"})
        else:
            render_caption = _transformed_caption(caption, style)
        if unit_mode:
            text = text_animation.build_unit_text(
                str(render_caption.get("text") or ""), render_caption.get("words") or [],
                unit_mode, unit_animation or "", duration_ms,
            )
        else:
            text = _caption_text(render_caption, style)
        anchor_x, anchor_y = text_style.anchor_point(style, width, height)

        def dialogue(layer: int, style_name: str, prefix: str, body: str) -> str:
            return f"Dialogue: {layer},{start},{end},{style_name},,0,0,{margin_v},,{{{prefix}}}{body}" if prefix else \
                f"Dialogue: {layer},{start},{end},{style_name},,0,0,{margin_v},,{body}"

        # --- Back layers (largest / furthest first) -------------------
        for layer_index, spec in enumerate(shadow_layers):
            dx, dy = int(spec.get("dx") or 0), int(spec.get("dy") or 0)
            tags = (
                rf"\an{alignment}\pos({text_style.fmt(anchor_x + dx)},{text_style.fmt(anchor_y + dy)})"
                + text_style.colour_tag(str(spec["color"]), spec.get("opacity", 70))
                + r"\bord0\shad0"
            )
            if spec.get("blur"):
                tags += rf"\blur{text_style.fmt(spec['blur'])}"
            events.append(dialogue(0, f"C{index}B", tags, text))
        if glow:
            tags = (
                rf"\an{alignment}\pos({text_style.fmt(anchor_x)},{text_style.fmt(anchor_y)})"
                + text_style.colour_tag(str(glow["color"]), glow.get("opacity", 80))
                + text_style.colour_tag(str(glow["color"]), glow.get("opacity", 80), slot=3)
                + rf"\bord{text_style.fmt(glow['size'])}"
            )
            if glow.get("blur"):
                tags += rf"\blur{text_style.fmt(glow['blur'])}"
            events.append(dialogue(1, f"C{index}B", tags, text))
        for spec in outline_specs[:-1]:
            tags = (
                rf"\an{alignment}\pos({text_style.fmt(anchor_x)},{text_style.fmt(anchor_y)})"
                + text_style.colour_tag(str(spec["color"]), spec.get("opacity"), slot=3)
                + rf"\bord{max(0, int(spec['width']))}\shad0"
            )
            events.append(dialogue(2, f"C{index}B", tags, text))
        # --- Main event (or gradient bands replacing it) --------------
        main_prefix = "".join(overrides)
        if style.get("baseline_shift"):
            main_prefix = rf"\an{alignment}\pos({text_style.fmt(anchor_x)},{text_style.fmt(anchor_y)})" + main_prefix
        bands = text_style.gradient_bands(style)
        if bands:
            line_count = max(1, str(render_caption.get("text") or "").count("\n") + 1)
            block = size * 1.25 * line_count * (scale_y / 100)
            row = (alignment - 1) // 3
            top = anchor_y - (block if row == 0 else block / 2 if row == 1 else 0)
            for band in bands:
                y0 = top + band["top_fraction"] * block
                y1 = top + band["bottom_fraction"] * block
                tags = (
                    rf"\an{alignment}\pos({text_style.fmt(anchor_x)},{text_style.fmt(anchor_y)})"
                    + rf"\clip(0,{text_style.fmt(y0)},{width},{text_style.fmt(y1)})"
                    + main_prefix
                    + text_style.colour_tag(band["color"])
                )
                events.append(dialogue(10, f"C{index}", tags, text))
        else:
            events.append(dialogue(10, f"C{index}", main_prefix, text))
    header = f"""[Script Info]
ScriptType: v4.00+
PlayResX: {width}
PlayResY: {height}
WrapStyle: 0

[V4+ Styles]
Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding
{chr(10).join(styles)}

[Events]
Format: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text
"""
    return header + "\n".join(events) + "\n"


CAPTION_MOTIONS = {"pop", "bounce", "shake"}


def _motion_overrides(motion: str, duration_ms: int) -> str:
    """ASS override tags for a caption motion style.

    pop:    scale up from 60% to full size over the first 180 ms.
    bounce: overshoot to 115%, settle through 92%, land at 100% by 300 ms.
    shake:  chained \\frz rotation steps alternating +/-2 degrees, ending at 0,
            over at most the first 560 ms of the caption.
    Raises ValueError for an unknown motion, before any FFmpeg run.
    """
    name = motion.strip().lower()
    if name == "pop":
        return r"\fscx60\fscy60\t(0,180,\fscx100\fscy100)"
    if name == "bounce":
        return r"\fscx115\fscy115\t(0,150,\fscx92\fscy92)\t(150,300,\fscx100\fscy100)"
    if name == "shake":
        step = 70
        total = max(step, min(560, int(duration_ms)))
        parts = []
        angle = 2
        at = 0
        while at < total:
            end = min(at + step, total)
            target = 0 if end >= total else angle
            parts.append(f"\\t({at},{end},\\frz{target})")
            angle = -angle
            at = end
        return "".join(parts)
    raise ValueError(f"caption motion {motion} is not implemented")


def _small_caps_markup(text: str, style: dict) -> str:
    """Simulated small caps: lowercase letters become uppercase
    glyphs at 72% of the style's scale; other characters unchanged.
    The font's true smcp feature is not invoked (approximation,
    recorded in text_style.APPROXIMATIONS)."""
    base_x = int(style.get("scale_x") or 100)
    base_y = int(style.get("scale_y") or 100)
    small_x, small_y = max(1, round(base_x * 0.72)), max(1, round(base_y * 0.72))
    parts: list[str] = []
    for char in text:
        if char.islower():
            parts.append(f"{{\\fscx{small_x}\\fscy{small_y}}}{_ass_escape(char.upper())}{{\\fscx{base_x}\\fscy{base_y}}}")
        else:
            parts.append(_ass_escape(char))
    return "".join(parts)


def _caption_text(caption: dict, style: dict | None = None) -> str:
    style = style or {}
    small_caps = str(style.get("text_transform") or "").strip().lower() == "small_caps"
    words = caption.get("words") or []
    if not words:
        text = str(caption.get("text") or "")
        return _small_caps_markup(text, style) if small_caps else _ass_escape(text)
    parts: list[str] = []
    cursor = int(caption["timeline_in_ms"])
    for index, word in enumerate(words):
        start = int(word["start_ms"])
        end = int(word["end_ms"])
        if start > cursor:
            parts.append(f"{{\\kf{_centiseconds(start - cursor)}}}")
        if index:
            parts.append(" ")
        word_text = str(word.get("text") or "")
        rendered = _small_caps_markup(word_text, style) if small_caps else _ass_escape(word_text)
        parts.append(f"{{\\kf{_centiseconds(max(1, end - start))}}}{rendered}")
        cursor = max(cursor, end)
    return "".join(parts)


def _centiseconds(ms: int) -> int:
    return max(1, int(round(ms / 10)))


def _ass_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", "\\N")


def _ass_colour(color: str, alpha: str = "00") -> str:
    return f"&H{alpha}{_ass_bgr(color)[2:-1]}&"


def _transformed_caption(caption: dict, style: dict) -> dict:
    transform = str(style.get("text_transform") or "none").strip().lower()
    if transform not in {"uppercase", "lowercase", "capitalize"}:
        # small_caps is handled at text-build time (per-character
        # scale markup), not by rewriting the caption text.
        return caption
    fn = {"uppercase": str.upper, "lowercase": str.lower, "capitalize": str.title}[transform]
    out = {**caption, "text": fn(str(caption.get("text") or ""))}
    if caption.get("words"):
        out["words"] = [{**word, "text": fn(str(word.get("text") or ""))} for word in caption["words"]]
    return out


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
