"""Speaker segmentation by anonymous clustering (Phase 2).

This is NOT speaker identification and NOT pyannote-grade diarization.
Speech segments (from splice.vad) are embedded with segment-level
features — MFCC statistics (down-weighted: over short segments they are
dominated by phonetic content, measured during development), F0 (pitch)
statistics from autocorrelation (the strongest single segment-level
speaker cue here), and spectral-centroid statistics — and grouped with
agglomerative clustering under a fixed distance threshold.

Output labels are anonymous cluster labels (``SPEAKER_00``,
``SPEAKER_01``, ...). They say "these segments sound like the same
voice cluster", never who a person is.

Measured during development (fixtures/spoken-gate.wav, one synthetic
voice, vs the same sentence pitch/tempo-shifted x1.5 as a second
synthetic voice): same-voice segment distance 1.72, cross-voice
distance 1.93 under the feature scaling below, threshold 1.82. That is
a real but MODEST margin on a clean synthetic case; on real multi-speaker
recordings this method is **unproven** and its output is labelled
``experimental`` in the analysis document. The Mac-phase replacement is
a proper diarization model (pyannote-class); this module exists so the
pipeline, events, and caption speaker labels have a real, tested data
path today.
"""
from __future__ import annotations

import numpy as np

from splice.vad import SAMPLE_RATE, decode_mono_16k

_MIN_SEGMENT_MS = 400
_DISTANCE_THRESHOLD = 1.82
METHOD = "mfcc_f0_segment_clustering"


def mfcc_matrix(samples: np.ndarray, sr: int = SAMPLE_RATE, n_mfcc: int = 13, n_mels: int = 26) -> np.ndarray:
    x = samples.astype(np.float64)
    if x.size == 0:
        return np.zeros((0, n_mfcc))
    x = np.append(x[0], x[1:] - 0.97 * x[:-1])
    frame_len = int(0.025 * sr)
    hop = int(0.010 * sr)
    if len(x) < frame_len:
        x = np.pad(x, (0, frame_len - len(x)))
    frames = np.stack([x[i : i + frame_len] for i in range(0, len(x) - frame_len + 1, hop)]) * np.hamming(frame_len)
    spec = np.abs(np.fft.rfft(frames, n=512)) ** 2
    mel_lo, mel_hi = 0.0, 2595 * np.log10(1 + (sr / 2) / 700)
    points = 700 * (10 ** (np.linspace(mel_lo, mel_hi, n_mels + 2) / 2595) - 1)
    bins = np.floor((512 + 1) * points / sr).astype(int)
    fb = np.zeros((n_mels, spec.shape[1]))
    for m in range(1, n_mels + 1):
        left, centre, right = bins[m - 1], bins[m], bins[m + 1]
        for k in range(left, centre):
            fb[m - 1, k] = (k - left) / max(1, centre - left)
        for k in range(centre, right):
            fb[m - 1, k] = (right - k) / max(1, right - centre)
    log_mel = np.log(spec @ fb.T + 1e-10)
    n = n_mels
    dct = np.cos(np.pi * np.outer(np.arange(n), np.arange(n) + 0.5) / n) * np.sqrt(2.0 / n)
    dct[0] *= 1 / np.sqrt(2)
    return log_mel @ dct.T[:, :n_mfcc]


def f0_statistics(samples: np.ndarray, sr: int = SAMPLE_RATE) -> np.ndarray:
    """[log median F0, log IQR ratio] over voiced frames (autocorrelation)."""
    frame_len = int(0.04 * sr)
    hop = int(0.01 * sr)
    f0s = []
    for i in range(0, max(1, len(samples) - frame_len + 1), hop):
        frame = samples[i : i + frame_len]
        if float(np.sqrt(np.mean(frame**2))) < 0.02:
            continue
        frame = frame - frame.mean()
        ac = np.correlate(frame, frame, mode="full")[len(frame) - 1 :]
        lo, hi = int(sr / 400), int(sr / 60)
        if hi >= len(ac) or ac[0] <= 0:
            continue
        lag = lo + int(np.argmax(ac[lo:hi]))
        if ac[lag] > 0.3 * ac[0]:
            f0s.append(sr / lag)
    f0s = np.array(f0s)
    if len(f0s) < 3:
        return np.array([5.0, 0.2])
    return np.array([
        float(np.log(np.median(f0s))),
        float(np.log(np.percentile(f0s, 75) / max(np.percentile(f0s, 25), 1e-9))),
    ])


def segment_features(samples: np.ndarray, sr: int = SAMPLE_RATE) -> np.ndarray:
    """One embedding per speech segment. Scaling is part of the method:
    MFCC stats x0.15 (content-dominated over short spans), log-F0 median
    x6 (strongest speaker cue), F0 spread x1, log spectral centroid x2."""
    coeffs = mfcc_matrix(samples, sr)[:, 1:]  # drop c0 (energy)
    if coeffs.size:
        mfcc_stats = np.concatenate([coeffs.mean(axis=0), coeffs.std(axis=0)])
    else:
        mfcc_stats = np.zeros(24)
    frame_len, hop = 512, 256
    freqs = np.fft.rfftfreq(frame_len, 1 / sr)
    centroids = []
    for i in range(0, max(1, len(samples) - frame_len + 1), hop):
        spectrum = np.abs(np.fft.rfft(samples[i : i + frame_len] * np.hamming(frame_len)))
        if spectrum.sum() > 1e-6:
            centroids.append(float((spectrum * freqs).sum() / spectrum.sum()))
    centroid_log = float(np.log(np.mean(centroids))) if centroids else 0.0
    f0 = f0_statistics(samples, sr)
    return np.concatenate([mfcc_stats * 0.15, f0 * np.array([6.0, 1.0]), [centroid_log * 2.0]])


def cluster_speech_segments(path, speech_segments: list[dict]) -> dict:
    """Cluster VAD speech segments into anonymous speaker clusters.

    Returns a document fragment: per-segment speaker labels plus the
    cluster list. Segments shorter than _MIN_SEGMENT_MS keep a label
    from their nearest usable neighbour in time, or None when there is
    no usable segment at all.
    """
    base = {
        "available": False,
        "method": METHOD,
        "status": "experimental",
        "anonymous": True,
        "note": "Labels are anonymous voice clusters from segment-level MFCC/F0 clustering, not identified people. Real-world diarization accuracy is unproven; pyannote-class diarization is deferred to the Mac phase.",
        "clusters": [],
        "segments": [],
    }
    usable = [s for s in speech_segments if int(s["end_ms"]) - int(s["start_ms"]) >= _MIN_SEGMENT_MS]
    if not speech_segments:
        base["reason"] = "no speech segments to cluster"
        return base
    if not usable:
        base["reason"] = f"no speech segment at least {_MIN_SEGMENT_MS} ms long"
        return base
    from pathlib import Path

    samples = decode_mono_16k(Path(path))
    if samples.size == 0:
        base["reason"] = "no decodable audio"
        return base

    def slice_ms(start_ms: int, end_ms: int) -> np.ndarray:
        a = int(start_ms * SAMPLE_RATE / 1000)
        b = int(end_ms * SAMPLE_RATE / 1000)
        return samples[a:b]

    features = np.stack([segment_features(slice_ms(int(s["start_ms"]), int(s["end_ms"]))) for s in usable])
    if len(usable) == 1:
        labels = [0]
        distances = []
    else:
        from sklearn.cluster import AgglomerativeClustering

        clustering = AgglomerativeClustering(n_clusters=None, distance_threshold=_DISTANCE_THRESHOLD, linkage="average", metric="euclidean")
        labels = [int(x) for x in clustering.fit_predict(features)]
        distances = []
        for i in range(len(usable)):
            for j in range(i + 1, len(usable)):
                distances.append(
                    {
                        "pair": [i, j],
                        "distance": round(float(np.linalg.norm(features[i] - features[j])), 3),
                        "same_cluster": bool(labels[i] == labels[j]),
                    }
                )
    # Renumber clusters in first-appearance order -> SPEAKER_00, ...
    order: dict[int, str] = {}
    for label in labels:
        if label not in order:
            order[label] = f"SPEAKER_{len(order):02d}"
    label_by_id = {id(seg): order[label] for seg, label in zip(usable, labels)}
    labelled = []
    for seg in speech_segments:
        speaker = label_by_id.get(id(seg))
        if speaker is None:
            # Short segment: inherit the nearest usable segment's label.
            mid = (int(seg["start_ms"]) + int(seg["end_ms"])) / 2
            nearest = min(usable, key=lambda s: abs((int(s["start_ms"]) + int(s["end_ms"])) / 2 - mid))
            speaker = label_by_id[id(nearest)]
        labelled.append({"start_ms": int(seg["start_ms"]), "end_ms": int(seg["end_ms"]), "speaker": speaker, "confidence": seg.get("confidence")})
    clusters = []
    for label, name in sorted(order.items(), key=lambda kv: kv[1]):
        members = [s for s in labelled if s["speaker"] == name]
        clusters.append(
            {
                "label": name,
                "segment_count": len(members),
                "total_ms": int(sum(s["end_ms"] - s["start_ms"] for s in members)),
            }
        )
    base.update(
        {
            "available": True,
            "clusters": clusters,
            "segments": labelled,
            "speaker_count": len(clusters),
            "pairwise_distances": distances,
            "distance_threshold": _DISTANCE_THRESHOLD,
        }
    )
    return base


def speaker_style_key(label: str, clusters: list[dict]) -> str | None:
    """Map an anonymous cluster label (SPEAKER_00, ...) to the Stage 7
    typography-selection speaker-style key (speaker_1, ...) by cluster
    order, so per-speaker caption styling can consume these labels.
    Returns None for a label that is not among the clusters."""
    labels = [c.get("label") for c in clusters or []]
    if label not in labels:
        return None
    return f"speaker_{labels.index(label) + 1}"


def speaker_for_span(start_ms: int, end_ms: int, labelled_segments: list[dict]) -> str | None:
    """The speaker label with the greatest time overlap with a span,
    or None when nothing overlaps."""
    best, best_overlap = None, 0
    for seg in labelled_segments or []:
        overlap = min(end_ms, int(seg["end_ms"])) - max(start_ms, int(seg["start_ms"]))
        if overlap > best_overlap:
            best_overlap = overlap
            best = seg.get("speaker")
    return best


def attach_speakers_to_words(words: list[dict], labelled_segments: list[dict]) -> list[dict]:
    """Copy of ASR words with a ``speaker`` field added by time overlap.
    Words with no overlapping speech segment get no speaker field —
    absence is honest, a guessed label would be fabrication."""
    out = []
    for word in words or []:
        item = dict(word)
        speaker = speaker_for_span(int(word["start_ms"]), int(word["end_ms"]), labelled_segments)
        if speaker:
            item["speaker"] = speaker
        out.append(item)
    return out


def attach_speakers_to_captions(captions: list[dict], labelled_segments: list[dict]) -> list[dict]:
    """Copy of caption dicts (timeline or source spans with start/end in
    ``timeline_in_ms``/``timeline_out_ms`` or ``start_ms``/``end_ms``)
    with ``speaker`` set from the greatest-overlap speech segment."""
    out = []
    for caption in captions or []:
        item = dict(caption)
        start = item.get("start_ms", item.get("timeline_in_ms"))
        end = item.get("end_ms", item.get("timeline_out_ms"))
        if start is not None and end is not None:
            speaker = speaker_for_span(int(start), int(end), labelled_segments)
            if speaker:
                item["speaker"] = speaker
        out.append(item)
    return out
