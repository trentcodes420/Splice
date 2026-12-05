"""Caption interchange for Splice (typography spec section 12, subset).

SRT and WebVTT import/export for project captions, plus ASS export of
the generated caption file.

The project's caption model is the caption-track clip: ``{id, text,
timeline_in_ms, timeline_out_ms, style, words, speaker?}`` where
``words`` carries per-word timings (``{text, start_ms, end_ms}``,
absolute timeline milliseconds, the same convention render.py's
karaoke path uses).

Honesty limits, recorded in every export record:
- SRT and VTT cues are **segment-level only** — neither format has
  per-word timing. Exporting word-timed captions writes one cue per
  caption segment; the word timings stay in the project and are NOT
  written into the SRT/VTT file. Importing SRT/VTT therefore yields
  captions with segment timings and an empty ``words`` list, marked
  ``timing_source: "segment"``.
- SRT has no speaker channel: a caption's ``speaker`` is dropped on
  SRT export (and noted). VTT carries it as a ``<v Speaker>`` voice
  tag and import reads it back.
- ASS export is the renderer's own generated file (render._ass via
  _prepare_captions), exposed as an artifact; it is a render output,
  not a round-trip format.
"""
from __future__ import annotations

import re
from pathlib import Path

from .util import new_id

FORMATS = ("srt", "vtt", "ass")

_SEGMENT_NOTE = "segment-level cues only: SRT/VTT have no per-word timing, so word timings are not carried"


def _sorted(captions: list[dict]) -> list[dict]:
    return sorted(captions or [], key=lambda c: (int(c["timeline_in_ms"]), int(c["timeline_out_ms"])))


# ---------------------------------------------------------------------------
# Timestamps
# ---------------------------------------------------------------------------


def _ts_srt(ms: int) -> str:
    ms = max(0, int(ms))
    hours, rem = divmod(ms, 3_600_000)
    minutes, rem = divmod(rem, 60_000)
    seconds, milli = divmod(rem, 1000)
    return f"{hours:02d}:{minutes:02d}:{seconds:02d},{milli:03d}"


def _ts_vtt(ms: int) -> str:
    return _ts_srt(ms).replace(",", ".")


_TS_RE = re.compile(r"(?:(\d+):)?(\d{1,2}):(\d{2})[.,](\d{1,3})")


def _parse_ts(text: str) -> int:
    match = _TS_RE.fullmatch(text.strip())
    if not match:
        raise ValueError(f"bad caption timestamp {text!r}")
    hours = int(match.group(1) or 0)
    minutes = int(match.group(2))
    seconds = int(match.group(3))
    milli = int(match.group(4).ljust(3, "0"))
    return ((hours * 60 + minutes) * 60 + seconds) * 1000 + milli


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


def captions_to_srt(captions: list[dict]) -> str:
    blocks = []
    for index, caption in enumerate(_sorted(captions), start=1):
        blocks.append(
            f"{index}\n{_ts_srt(caption['timeline_in_ms'])} --> {_ts_srt(caption['timeline_out_ms'])}\n"
            f"{str(caption.get('text') or '')}"
        )
    return "\n\n".join(blocks) + ("\n" if blocks else "")


_VOICE_RE = re.compile(r"^<v\s+([^>]+)>(.*)$", re.DOTALL)


def captions_to_vtt(captions: list[dict]) -> str:
    blocks = ["WEBVTT"]
    for caption in _sorted(captions):
        text = str(caption.get("text") or "")
        speaker = caption.get("speaker")
        if speaker:
            text = f"<v {speaker}>{text}"
        blocks.append(f"{_ts_vtt(caption['timeline_in_ms'])} --> {_ts_vtt(caption['timeline_out_ms'])}\n{text}")
    return "\n\n".join(blocks) + "\n"


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------


def _cue_blocks(text: str, *, vtt: bool) -> list[tuple[int, int, str, str | None]]:
    lines = [line.rstrip("\r") for line in str(text).replace("\r\n", "\n").split("\n")]
    cues: list[tuple[int, int, str, str | None]] = []
    index = 0
    if vtt:
        # Skip the WEBVTT header block (and any NOTE blocks below).
        while index < len(lines) and lines[index].strip():
            index += 1
    while index < len(lines):
        # Skip blanks and NOTE blocks.
        while index < len(lines) and (not lines[index].strip() or lines[index].strip().startswith("NOTE")):
            index += 1
        if index >= len(lines):
            break
        block: list[str] = []
        while index < len(lines) and lines[index].strip():
            block.append(lines[index])
            index += 1
        timing_at = next((i for i, line in enumerate(block) if "-->" in line), None)
        if timing_at is None:
            continue  # not a cue block (e.g. a stray identifier or style block)
        start_text, _, rest = block[timing_at].partition("-->")
        end_text = rest.strip().split()[0] if rest.strip() else ""
        start_ms = _parse_ts(start_text)
        end_ms = _parse_ts(end_text)
        if end_ms <= start_ms:
            raise ValueError(f"caption cue ends at or before it starts: {block[timing_at]!r}")
        text_lines = block[timing_at + 1 :]
        speaker = None
        if vtt and text_lines:
            voice = _VOICE_RE.match(text_lines[0])
            if voice:
                speaker = voice.group(1).strip()
                text_lines[0] = voice.group(2)
        cues.append((start_ms, end_ms, "\n".join(text_lines), speaker))
    return cues


def _imported(start_ms: int, end_ms: int, text: str, speaker: str | None) -> dict:
    caption = {
        "id": new_id(),
        "text": text,
        "timeline_in_ms": start_ms,
        "timeline_out_ms": end_ms,
        "style": {},
        "words": [],
        "timing_source": "segment",
    }
    if speaker:
        caption["speaker"] = speaker
    return caption


def captions_from_srt(text: str) -> list[dict]:
    return [_imported(start, end, cue_text, None) for start, end, cue_text, _ in _cue_blocks(text, vtt=False)]


def captions_from_vtt(text: str) -> list[dict]:
    return [_imported(start, end, cue_text, speaker) for start, end, cue_text, speaker in _cue_blocks(text, vtt=True)]


# ---------------------------------------------------------------------------
# File-level export (artifacts + records)
# ---------------------------------------------------------------------------


def export_captions(captions: list[dict], fmt: str, dest: Path) -> dict:
    """Write captions as SRT or VTT; returns a record with the limits."""
    fmt = str(fmt).casefold()
    if fmt not in ("srt", "vtt"):
        raise ValueError(f"caption interchange format {fmt!r} is not srt/vtt (use export_ass for ASS)")
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    body = captions_to_srt(captions) if fmt == "srt" else captions_to_vtt(captions)
    dest.write_text(body, encoding="utf-8")
    dropped: list[str] = []
    if any(c.get("words") for c in captions or []):
        dropped.append("per-word timings (kept in the project, not written to the file)")
    if fmt == "srt" and any(c.get("speaker") for c in captions or []):
        dropped.append("speaker labels (SRT has no speaker channel; VTT keeps them as <v> tags)")
    return {
        "path": str(dest),
        "format": fmt,
        "cues": len(captions or []),
        "bytes": dest.stat().st_size,
        "note": _SEGMENT_NOTE,
        "not_carried": dropped,
    }


def captions_to_ass(captions: list[dict], width: int, height: int, font_dirs=None) -> str:
    """The renderer's generated ASS for these captions, as a string.

    Goes through render._prepare_captions, so preset resolution and
    the fail-before-render font gate apply exactly as in a render.
    """
    from . import render

    prepared = render._prepare_captions(list(captions or []), font_dirs)
    return render._ass(prepared, int(width), int(height))


def export_ass(captions: list[dict], dest: Path, width: int, height: int, font_dirs=None) -> dict:
    """Write the generated ASS caption file as an export artifact."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(captions_to_ass(captions, width, height, font_dirs), encoding="utf-8")
    return {
        "path": str(dest),
        "format": "ass",
        "cues": len(captions or []),
        "bytes": dest.stat().st_size,
        "note": "the renderer's generated ASS (styles + karaoke/animation overrides baked in); a render output, not a round-trip format",
    }
