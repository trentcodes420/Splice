from __future__ import annotations

import subprocess
from pathlib import Path


def run(cmd: list[str]) -> None:
    proc = subprocess.run(cmd, capture_output=True, text=True, check=False)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr[-1500:] or "ffmpeg failed")


def color_video(path: Path, parts: list[tuple[str, float]], mute: tuple[float, float] | None = None) -> None:
    total = sum(duration for _, duration in parts)
    chains = []
    labels = []
    for index, (color, duration) in enumerate(parts):
        chains.append(f"color=c={color}:s=320x180:r=25:d={duration},format=yuv420p[v{index}]")
        labels.append(f"[v{index}]")
    video = "".join(labels) + f"concat=n={len(parts)}:v=1:a=0[v]"
    audio = f"sine=frequency=440:sample_rate=48000:duration={total}"
    if mute:
        audio += f",volume=0:enable='between(t\\,{mute[0]}\\,{mute[1]})'"
    audio += "[a]"
    graph = ";".join(chains + [video, audio])
    run(
        [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-hide_banner",
            "-filter_complex",
            graph,
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "pcm_s16le",
            str(path),
        ]
    )


def corner_video(path: Path) -> None:
    run(
        [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-hide_banner",
            "-filter_complex",
            "color=c=black:s=320x180:r=25:d=2,format=yuv420p,drawbox=x=0:y=0:w=36:h=36:color=white:t=fill[v];anullsrc=channel_layout=mono:sample_rate=48000,atrim=0:2[a]",
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "pcm_s16le",
            str(path),
        ]
    )


def moving_video(path: Path) -> None:
    run(
        [
            "ffmpeg",
            "-y",
            "-nostdin",
            "-hide_banner",
            "-filter_complex",
            "color=c=black:s=320x180:r=25:d=4,format=yuv420p[bg];color=c=white:s=28x28:r=25:d=4,format=yuv420p[box];[bg][box]overlay=x='20+t*60':y=70[v];sine=frequency=440:sample_rate=48000:duration=4[a]",
            "-map",
            "[v]",
            "-map",
            "[a]",
            "-c:v",
            "libx264",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "pcm_s16le",
            str(path),
        ]
    )


def pixel(path: Path, x: int, y: int, at: float = 0.4, width: int = 320) -> tuple[int, int, int]:
    proc = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-ss",
            str(at),
            "-i",
            str(path),
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "rgb24",
            "-",
        ],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        raise RuntimeError(proc.stderr.decode()[-400:])
    frame = proc.stdout
    index = (y * width + x) * 3
    return tuple(frame[index : index + 3])
