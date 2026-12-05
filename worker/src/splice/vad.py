"""Voice activity detection (Phase 2 — understanding layer).

Primary detector: **Silero VAD**, the official ONNX model from
https://github.com/snakers4/silero-vad (file ``silero_vad.onnx`` in
``src/silero_vad/data/`` of that repo), run with onnxruntime. The model
is the v6-generation ONNX export: its input must include the 64-sample
context window prepended to each 512-sample chunk at 16 kHz, with the
recurrent state carried across chunks — without the context the model
returns near-zero probabilities on real speech (measured on
fixtures/spoken-gate.wav: max prob 0.037 without context, 1.0 with).

Model resolution order: ``SPLICE_SILERO_VAD_MODEL`` env var, then
``worker/models/silero_vad.onnx`` (two levels above this package), then
``worker/src/splice/models/silero_vad.onnx``. The model's SHA-256 is
recorded in every result so a swapped model is visible, not silent.

Fallback: if onnxruntime or the model file cannot be obtained, an
energy+spectral VAD (adaptive energy floor + spectral flatness, so a
constant pure tone is not speech) runs instead and the substitution is
recorded loudly in the result (``method`` and ``fallback_reason``) —
never silently. Speech *activity* from this module replaces raw FFmpeg
silence as the speech source in analysis; FFmpeg silence detection
still runs separately for dead-air purposes.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path

import numpy as np

SAMPLE_RATE = 16000
_CHUNK = 512  # samples per Silero step at 16 kHz (32 ms)
_CONTEXT = 64  # context samples the v6 ONNX model expects prepended
_THRESHOLD = 0.5
_MIN_SPEECH_MS = 250
_MIN_SILENCE_MS = 120
_PAD_MS = 30

MODEL_SOURCE = "https://github.com/snakers4/silero-vad (src/silero_vad/data/silero_vad.onnx)"
_model_cache: dict = {}


def model_path() -> Path | None:
    env = os.environ.get("SPLICE_SILERO_VAD_MODEL")
    candidates = []
    if env:
        candidates.append(Path(env))
    here = Path(__file__).resolve()
    candidates.append(here.parents[2] / "models" / "silero_vad.onnx")
    candidates.append(here.parent / "models" / "silero_vad.onnx")
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def vad_available() -> bool:
    if model_path() is None:
        return False
    try:
        import onnxruntime  # noqa: F401
    except Exception:
        return False
    return True


def _model_info(path: Path) -> dict:
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    return {"file": path.name, "sha256": digest, "source": MODEL_SOURCE, "runtime": "onnxruntime"}


def decode_mono_16k(path: Path) -> np.ndarray:
    cmd = ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "f32le", "-"]
    proc = subprocess.run(cmd, capture_output=True, check=False)
    if proc.returncode != 0 or len(proc.stdout) < 4:
        return np.array([], dtype=np.float64)
    usable = len(proc.stdout) - (len(proc.stdout) % 4)
    return np.frombuffer(proc.stdout[:usable], dtype=np.float32).astype(np.float64)


def _session(path: Path):
    key = str(path)
    if key not in _model_cache:
        import onnxruntime as ort

        _model_cache[key] = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    return _model_cache[key]


def silero_probabilities(samples: np.ndarray, path: Path) -> np.ndarray:
    """Per-chunk (32 ms) speech probabilities from the Silero ONNX model."""
    session = _session(path)
    state = np.zeros((2, 1, 128), dtype=np.float32)
    sr = np.array(SAMPLE_RATE, dtype=np.int64)
    context = np.zeros(_CONTEXT, dtype=np.float32)
    probs: list[float] = []
    audio = samples.astype(np.float32)
    for start in range(0, max(len(audio), 1), _CHUNK):
        chunk = audio[start : start + _CHUNK]
        if len(chunk) < _CHUNK:
            chunk = np.pad(chunk, (0, _CHUNK - len(chunk)))
        model_in = np.concatenate([context, chunk]).reshape(1, -1)
        out, state = session.run(None, {"input": model_in, "state": state, "sr": sr})
        probs.append(float(out[0][0]))
        context = chunk[-_CONTEXT:]
    return np.array(probs)


def probabilities_to_segments(probs: np.ndarray, chunk_ms: int = 32) -> list[dict]:
    """Threshold probabilities into speech segments (simplified official
    logic: 0.5 threshold, short silences bridged, short bursts dropped,
    small padding). Segment confidence is the mean probability inside."""
    if probs.size == 0:
        return []
    above = probs >= _THRESHOLD
    spans: list[list[int]] = []
    start = None
    gap = 0
    for i, flag in enumerate(above):
        if flag:
            if start is None:
                start = i
            gap = 0
        elif start is not None:
            gap += 1
            if gap * chunk_ms > _MIN_SILENCE_MS:
                spans.append([start, i - gap])
                start = None
                gap = 0
    if start is not None:
        spans.append([start, len(above) - 1])
    segments = []
    for first, last in spans:
        start_ms = max(0, first * chunk_ms - _PAD_MS)
        end_ms = (last + 1) * chunk_ms + _PAD_MS
        if end_ms - start_ms < _MIN_SPEECH_MS:
            continue
        confidence = float(np.mean(probs[first : last + 1]))
        segments.append({"start_ms": int(start_ms), "end_ms": int(end_ms), "confidence": round(confidence, 3)})
    return segments


def energy_spectral_vad(samples: np.ndarray) -> tuple[list[dict], dict]:
    """Fallback VAD: adaptive energy floor + spectral flatness.

    A frame counts as speech only when it is clearly above the clip's
    own energy floor AND its spectrum is not a near-pure tone
    (flatness ~0). This is a substitute, not an equivalent: it is
    recorded as such wherever its output is used.
    """
    if samples.size == 0:
        return [], {"frames": 0}
    frame = int(0.03 * SAMPLE_RATE)
    hop = frame
    count = max(1, (len(samples) - frame) // hop + 1)
    window = np.hanning(frame)
    freqs_mag = []
    energies = []
    flatness = []
    for i in range(count):
        chunk = samples[i * hop : i * hop + frame]
        if len(chunk) < frame:
            chunk = np.pad(chunk, (0, frame - len(chunk)))
        energies.append(float(np.sqrt(np.mean(chunk**2))))
        spectrum = np.abs(np.fft.rfft(chunk * window)) + 1e-12
        flatness.append(float(np.exp(np.mean(np.log(spectrum))) / np.mean(spectrum)))
        freqs_mag.append(spectrum)
    energies_a = np.array(energies)
    flatness_a = np.array(flatness)
    db = 20 * np.log10(np.maximum(energies_a, 1e-9))
    floor_db = float(np.percentile(db, 20))
    speech = (db > floor_db + 10.0) & (flatness_a > 0.10)
    chunk_ms = 30
    spans: list[list[int]] = []
    start = None
    gap = 0
    for i, flag in enumerate(speech):
        if flag:
            if start is None:
                start = i
            gap = 0
        elif start is not None:
            gap += 1
            if gap * chunk_ms > 150:
                spans.append([start, i - gap])
                start = None
                gap = 0
    if start is not None:
        spans.append([start, len(speech) - 1])
    segments = []
    for first, last in spans:
        start_ms, end_ms = first * chunk_ms, (last + 1) * chunk_ms
        if end_ms - start_ms < _MIN_SPEECH_MS:
            continue
        segments.append({"start_ms": int(start_ms), "end_ms": int(end_ms), "confidence": 0.5})
    return segments, {"frames": int(count), "floor_db": round(floor_db, 2)}


def detect_speech(path: Path) -> dict:
    """Run VAD over a media file's audio. Never raises: failures are
    recorded in the result so analysis can fall back honestly."""
    samples = decode_mono_16k(Path(path))
    if samples.size == 0:
        return {"available": False, "method": None, "segments": [], "error": "no decodable audio", "model": None, "fallback_reason": None}
    found = model_path()
    if found is not None:
        try:
            import onnxruntime  # noqa: F401

            probs = silero_probabilities(samples, found)
            segments = probabilities_to_segments(probs)
            return {
                "available": True,
                "method": "silero_vad_onnx",
                "detector": "silero_vad",
                "model": _model_info(found),
                "segments": segments,
                "probabilities": {
                    "chunk_ms": 32,
                    "count": int(probs.size),
                    "max": round(float(probs.max()), 3) if probs.size else None,
                    "mean": round(float(probs.mean()), 3) if probs.size else None,
                },
                "fallback_reason": None,
                "error": None,
            }
        except Exception as exc:  # fall through to the fallback, loudly
            reason = f"silero onnx path failed: {exc}"
    else:
        reason = "silero_vad.onnx model file not found (see splice.vad.model_path)"
    try:
        import onnxruntime  # noqa: F401
    except Exception as exc:
        reason = f"{reason}; onnxruntime unavailable: {exc}"
    segments, stats = energy_spectral_vad(samples)
    return {
        "available": True,
        "method": "energy_spectral_fallback",
        "detector": "energy_spectral_vad",
        "model": None,
        "segments": segments,
        "probabilities": None,
        "fallback_reason": reason,
        "fallback_stats": stats,
        "error": None,
        "warning": "SUBSTITUTION: Silero VAD did not run; energy+spectral fallback used instead. Results are weaker and must not be presented as Silero output.",
    }
