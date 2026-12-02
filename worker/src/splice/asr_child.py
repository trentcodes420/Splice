from __future__ import annotations

import json
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2:
        print("usage: python -m splice.asr_child PATH QUALITY", file=sys.stderr)
        return 2
    path, quality = args
    repo = "mlx-community/whisper-large-v3" if quality == "maximum" else "mlx-community/whisper-large-v3-turbo"
    try:
        import mlx_whisper
    except ImportError as exc:
        _emit({"available": False, "installed": False, "method": None, "words": [], "segments": [], "text": "", "error": str(exc), "skipped": False})
        return 0
    try:
        result = mlx_whisper.transcribe(str(Path(path)), path_or_hf_repo=repo, word_timestamps=True)
    except Exception as exc:
        _emit({"available": False, "installed": True, "method": repo, "words": [], "segments": [], "text": "", "error": str(exc), "skipped": False})
        return 0
    words = []
    segments = []
    for segment in result.get("segments") or []:
        start = _ms(segment.get("start"))
        end = _ms(segment.get("end"))
        if end > start:
            segments.append({"start_ms": start, "end_ms": end, "text": (segment.get("text") or "").strip()})
        for word in segment.get("words") or []:
            word_start = _ms(word.get("start"))
            word_end = _ms(word.get("end"))
            text = (word.get("word") or "").strip()
            if text and word_end > word_start:
                words.append({"start_ms": word_start, "end_ms": word_end, "text": text})
    _emit({
        "available": True,
        "installed": True,
        "method": repo,
        "words": words,
        "segments": segments,
        "text": (result.get("text") or "").strip(),
        "error": None,
        "skipped": False,
    })
    return 0


def _emit(payload: dict) -> None:
    sys.stdout.write("\nSPLICE_SPEECH_JSON\n")
    json.dump(payload, sys.stdout)
    sys.stdout.write("\n")
    sys.stdout.flush()


def _ms(value) -> int:
    if value is None:
        return 0
    return int(round(float(value) * 1000))


if __name__ == "__main__":
    raise SystemExit(main())
