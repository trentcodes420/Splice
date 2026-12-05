"""Phase 5 autonomy layer: watch-folder ingest, a deterministic
plain-language command interface, the self-review loop, and the
per-job export suite.

Scorchy's spec: he gives a command or drops footage in, Splice does
everything, asks nothing mid-job, and only reports DONE or BLOCKED.

Design rules that follow from that:

- The command parser is deterministic (keyword/pattern rules, no
  LLM). Anything it cannot map unambiguously raises
  :class:`CommandError` with a clarification message — it never
  guesses.
- The pipeline never loops forever: a render gets at most
  ``MAX_ATTEMPTS`` attempts (the original plus ONE self-review
  retry, and only when a concrete adjustment exists for the failed
  gate). A job that still fails ends BLOCKED with the reasons
  recorded; it never silently passes.
- The end choice is the user's, per job: ``render`` (files stay
  local — the default), ``premiere`` (also write Premiere XML +
  OTIO), or ``upload``. No upload route or credentials exist in
  this build, so ``upload`` is recorded as NOT EXECUTED with the
  reason — never faked.
- Intermediate steps are logged (audit log + the job payload), not
  surfaced. The only surfaced outcomes are the completion report's
  DONE / BLOCKED.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import threading
from pathlib import Path

import numpy as np

from splice import analyze as analysis_mod
from splice import media as media_mod
from splice import qc as qc_mod
from splice.timeline import timeline_duration_ms
from splice.util import new_id, utcnow

MAX_ATTEMPTS = 2
END_CHOICES = ("render", "premiere", "upload")
MEDIA_SUFFIXES = {suffix for suffix in media_mod.VIDEO_EXTENSIONS | media_mod.AUDIO_EXTENSIONS}

# Style words the parser knows, mapped to starter profile ids. An
# unknown "<x> style" is a clarification error, not a guess.
STYLE_WORDS = {
    "funny": "starter-funny",
    "cinematic": "starter-cinematic",
    "competitive": "starter-competitive",
    "open world": "starter-open-world",
    "open-world": "starter-open-world",
    "minimal": "starter-minimal",
    "longform": "starter-longform",
    "long-form": "starter-longform",
    "scorchy": "starter-scorchy",
    "scorchin": "starter-scorchin",
    "custom": "starter-custom",
    "shorts": "starter-shorts",
}

_EDIT_VERBS = ("edit", "cut", "make", "process", "render", "splice", "turn", "create")


class CommandError(ValueError):
    """The command could not be mapped unambiguously. The message
    is the clarification the user would be shown."""


class AutonomyBlocked(Exception):
    """Raised inside a job when the pipeline ends BLOCKED, so the
    job record carries the reasons. Carries the full report."""

    def __init__(self, report: dict):
        self.report = report
        super().__init__("; ".join(report.get("reasons") or ["blocked"]))


# ---------------------------------------------------------------------------
# Command parser
# ---------------------------------------------------------------------------


def parse_command(text: str) -> dict:
    """Map one plain-language instruction to a job spec.

    Returns ``{source, profile_id, outputs, end_choice, instruction,
    quality}``. Raises :class:`CommandError` for anything ambiguous
    or unrecognised.
    """
    if not text or not text.strip():
        raise CommandError("The command was empty. Say what to edit, e.g. \"edit the latest footage, funny style, shorts too, just render it\".")
    raw = text.strip()
    lowered = f" {raw.lower()} "
    if not any(re.search(rf"\b{verb}\b", lowered) for verb in _EDIT_VERBS):
        raise CommandError(f"I could not find an editing instruction in \"{raw}\". Start with a verb like \"edit\" or \"make\", e.g. \"edit the latest footage, funny style, just render it\".")

    end_choice = _parse_end_choice(lowered)
    outputs = _parse_outputs(lowered)
    profile_id = _parse_profile(lowered)
    source = _parse_source(raw, lowered)
    return {
        "source": source,
        "profile_id": profile_id,
        "outputs": outputs,
        "end_choice": end_choice,
        "instruction": raw,
        "quality": "fast",
    }


def _parse_end_choice(lowered: str) -> str:
    wants_upload = bool(re.search(r"\bupload\b|\bpublish\b", lowered))
    wants_premiere = "premiere" in lowered
    wants_render = bool(re.search(r"just render|render only|render it|keep (it|this) local|local only|on (the|my) macbook|no upload", lowered))
    chosen = [name for name, wanted in (("upload", wants_upload), ("premiere", wants_premiere), ("render", wants_render)) if wanted]
    if len(chosen) > 1:
        raise CommandError(f"The command asks for more than one end choice ({', '.join(chosen)}). Pick one: upload it, export it to Premiere, or just render it locally.")
    return chosen[0] if chosen else "render"


def _parse_outputs(lowered: str) -> dict:
    shorts_only = bool(re.search(r"shorts only|only shorts|just (the )?shorts|clips only|only clips", lowered))
    no_shorts = bool(re.search(r"no shorts|no clips|long only|long-form only|longform only", lowered))
    mentions_shorts = bool(re.search(r"\bshorts\b|\bclips\b|\bvertical\b", lowered))
    if shorts_only and no_shorts:
        raise CommandError("The command asks for shorts only and no shorts at the same time. Pick one output set.")
    if shorts_only:
        return {"long": False, "shorts": True}
    if no_shorts:
        return {"long": True, "shorts": False}
    if mentions_shorts:
        return {"long": True, "shorts": True}
    return {"long": True, "shorts": False}


def _parse_profile(lowered: str) -> str | None:
    style_match = re.search(r"([a-z][a-z\- ]*?)\s+style\b", lowered)
    if style_match:
        phrase = re.sub(r"^(the|a|an|in|with|use|using)\s+", "", style_match.group(1).strip())
        phrase = re.sub(r".*,\s*", "", phrase).strip()
        if phrase in STYLE_WORDS:
            return STYLE_WORDS[phrase]
        known = ", ".join(sorted(set(STYLE_WORDS)))
        raise CommandError(f"I do not know a \"{phrase}\" style. Known styles: {known}. Name one of those, or leave the style out to use the project's default.")
    for phrase in sorted(STYLE_WORDS, key=len, reverse=True):
        if re.search(rf"\b{re.escape(phrase)}\b", lowered):
            return STYLE_WORDS[phrase]
    return None


def _parse_source(raw: str, lowered: str) -> dict:
    quoted = re.search(r"[\"']([^\"']+\.[a-z0-9]{2,5})[\"']", lowered)
    if quoted:
        return {"kind": "file", "name": quoted.group(1)}
    token = re.search(r"([\w\-.]+\.(?:mp4|mov|mkv|webm|m4v|wav|mp3|m4a|flac))\b", lowered)
    if token:
        return {"kind": "file", "name": token.group(1)}
    # "the latest footage", "newest", "inbox" and the plain default
    # all resolve to the most recent watch-folder footage.
    return {"kind": "latest"}


# ---------------------------------------------------------------------------
# Watch folder
# ---------------------------------------------------------------------------


def default_watch_dir(data_dir: Path) -> Path:
    """The watch folder: ``Inbox`` inside the app data dir, next to
    ``projects/`` — the same layout the rest of the worker uses."""
    return Path(data_dir) / "Inbox"


class WatchFolder:
    """Polls a directory for new footage and ingests it unattended.

    A file is ingested only once it is *stable*: its size is
    unchanged across two polls (so a file still being copied is
    never imported half-written). A file whose fingerprint matches
    an existing media record — or one this watcher already
    processed — is skipped and logged, never re-imported.
    """

    def __init__(self, library, watch_dir: Path | None = None, profile_id: str | None = None):
        self.library = library
        self.watch_dir = Path(watch_dir) if watch_dir else default_watch_dir(library.data_dir)
        self.watch_dir.mkdir(parents=True, exist_ok=True)
        self.profile_id = profile_id
        self._sizes: dict[str, int] = {}
        self._state_path = Path(library.data_dir) / "watch_state.json"
        self._processed: set[str] = set()
        if self._state_path.is_file():
            try:
                state = json.loads(self._state_path.read_text(encoding="utf-8"))
                self._processed = set(state.get("processed_fingerprints") or [])
                self._sizes = {str(key): int(value) for key, value in (state.get("sizes") or {}).items()}
            except Exception:
                self._processed = set()
                self._sizes = {}

    def poll_once(self, progress=None, cancel=None) -> list[dict]:
        """One scan. Returns the actions taken (ingested / duplicate
        / waiting-for-stability), one dict per file seen."""
        progress = progress or (lambda amount, message: None)
        cancel = cancel if cancel is not None else threading.Event()
        actions: list[dict] = []
        for path in sorted(self.watch_dir.iterdir()):
            if not path.is_file() or path.name.startswith(".") or path.suffix.lower() not in MEDIA_SUFFIXES:
                continue
            size = path.stat().st_size
            if size <= 0:
                continue
            key = str(path)
            if self._sizes.get(key) != size:
                self._sizes[key] = size
                self._save_state()
                actions.append({"file": path.name, "status": "waiting", "detail": "size not yet stable across two polls"})
                continue
            actions.append(self.ingest_file(path, progress, cancel))
        return actions

    def ingest_file(self, path: Path, progress=None, cancel=None) -> dict:
        """Import one stable file into its own auto-created project
        and analyse it. Duplicates are skipped and logged."""
        progress = progress or (lambda amount, message: None)
        cancel = cancel if cancel is not None else threading.Event()
        path = Path(path)
        fingerprint = media_mod.fingerprint(path)
        existing = self.library.db.one("SELECT id, project_id FROM media WHERE fingerprint=?", (fingerprint,))
        if existing or fingerprint in self._processed:
            action = {
                "file": path.name,
                "status": "duplicate",
                "fingerprint": fingerprint,
                "media_id": (existing or {}).get("id"),
                "project_id": (existing or {}).get("project_id"),
                "detail": "same fingerprint as an existing media record; skipped, not re-imported",
            }
            self.library.audit("watch.duplicate", action)
            self._remember(fingerprint)
            return action
        project = self.library.create_project(f"Watch — {path.stem}")
        project_id = project["id"]
        if self.profile_id:
            self.library.update_project(project_id, {"settings": {"profile_id": self.profile_id}})
        imported = self.library.import_paths(project_id, [str(path)])
        media = imported[0]
        self.library.analyze(project_id, media["id"], "fast", progress, cancel)
        self._remember(fingerprint)
        action = {
            "file": path.name,
            "status": "ingested",
            "fingerprint": fingerprint,
            "media_id": media["id"],
            "project_id": project_id,
            "detail": "project created, footage imported and analysed with the default profile settings",
        }
        self.library.audit("watch.ingest", action)
        return action

    def _remember(self, fingerprint: str) -> None:
        self._processed.add(fingerprint)
        self._save_state()

    def _save_state(self) -> None:
        try:
            self._state_path.write_text(
                json.dumps({"processed_fingerprints": sorted(self._processed), "sizes": self._sizes}),
                encoding="utf-8",
            )
        except OSError:
            pass


# ---------------------------------------------------------------------------
# Self-review adjustments
# ---------------------------------------------------------------------------


def adjust_for_failures(timeline: dict, qc_result: dict) -> tuple[dict, list[str]]:
    """Apply the concrete adjustment for each failed QC gate to a
    copy of the timeline. Returns (adjusted_timeline, notes). An
    empty notes list means no adjustment exists for the failures —
    the caller must block rather than retry blindly.

    - black / freeze: remove the offending timeline ranges from the
      edit (split clips at the boundaries, drop the spans, close
      the gaps), unless that would empty the timeline.

    Loudness is deliberately NOT adjusted here: the render chain
    ends in single-pass loudnorm, which compensates for any input
    gain, so a timeline gain change is a proven no-op (Phase 5 e2e:
    a +3.3 dB pre-gain produced a bit-identical -19.3 LUFS). The
    loudness adjustment that exists is the two-pass correction in
    :func:`splice.qc.correct_loudness`, applied to the rendered
    file by the pipeline loop.
    """
    adjusted = json.loads(json.dumps(timeline))
    notes: list[str] = []
    gates = qc_result.get("gates") or {}
    ranges: list[tuple[int, int]] = []
    for name in ("black", "freeze"):
        gate = gates.get(name) or {}
        if gate.get("status") == "fail":
            ranges.extend((int(span["start_ms"]), int(span["end_ms"])) for span in gate.get("spans") or [])
    if ranges:
        duration = timeline_duration_ms(adjusted)
        removed = sum(end - start for start, end in ranges)
        if duration > 0 and removed < duration * 0.95:
            _remove_timeline_ranges(adjusted, ranges)
            notes.append(f"black/freeze: removed {len(ranges)} offending timeline range(s) ({removed} ms) and closed the gaps")
        # else: the offending ranges cover essentially the whole
        # timeline — no exclusion adjustment exists, so nothing is
        # added to notes and the caller blocks instead of retrying.
    return adjusted, notes


def _remove_timeline_ranges(timeline: dict, ranges: list[tuple[int, int]]) -> None:
    """Cut [start, end) timeline ranges out of every timed track,
    splitting clips at the boundaries and shifting later material
    earlier so the gaps close. Ranges are applied latest-first so
    earlier coordinates stay valid while editing."""
    merged: list[list[int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    for start, end in reversed(merged):
        span = end - start
        if span <= 0:
            continue
        for track in timeline.get("tracks") or []:
            kept = []
            for clip in track.get("clips") or []:
                if "timeline_in_ms" not in clip or "timeline_out_ms" not in clip:
                    kept.append(clip)
                    continue
                kept.extend(_cut_clip(clip, start, end))
            track["clips"] = kept
            for clip in track.get("clips") or []:
                if "timeline_in_ms" in clip and int(clip["timeline_in_ms"]) >= end:
                    clip["timeline_in_ms"] = int(clip["timeline_in_ms"]) - span
                    clip["timeline_out_ms"] = int(clip["timeline_out_ms"]) - span
        for caption in timeline.get("captions") or []:
            if int(caption.get("end_ms") or 0) <= start:
                continue
            if int(caption.get("start_ms") or 0) >= end:
                caption["start_ms"] = int(caption["start_ms"]) - span
                caption["end_ms"] = int(caption["end_ms"]) - span
            elif int(caption.get("start_ms") or 0) >= start and int(caption.get("end_ms") or 0) <= end:
                caption["end_ms"] = int(caption["start_ms"])  # fully inside: collapse; filtered by duration checks downstream
    timeline["revision"] = int(timeline.get("revision") or 0) + 1


def _cut_clip(clip: dict, start: int, end: int) -> list[dict]:
    clip_in, clip_out = int(clip["timeline_in_ms"]), int(clip["timeline_out_ms"])
    if clip_out <= start or clip_in >= end:
        return [clip]
    pieces = []
    if clip_in < start:
        left = json.loads(json.dumps(clip))
        left["timeline_out_ms"] = start
        if "source_out_ms" in clip:
            left["source_out_ms"] = int(clip["source_out_ms"]) - (clip_out - start)
        pieces.append(left)
    if clip_out > end:
        right = json.loads(json.dumps(clip))
        right["id"] = new_id()
        right["timeline_in_ms"] = end
        if "source_in_ms" in clip:
            right["source_in_ms"] = int(clip["source_in_ms"]) + (end - clip_in)
        pieces.append(right)
    return pieces


# ---------------------------------------------------------------------------
# Export suite: thumbnail + metadata drafts
# ---------------------------------------------------------------------------


def select_thumbnail(source_path: Path, analysis: dict, dest: Path) -> dict:
    """Pick the best frame of the source footage by a measured
    score — sharpness of the extracted frame plus a bonus for
    sitting inside a motion/transient event — and save it as PNG.

    Candidates are event midpoints (motion, transients, excitement)
    plus the footage midpoint as a fallback. Every candidate is
    scored from its own pixels; nothing is guessed.
    """
    source_path = Path(source_path)
    duration = int(analysis.get("duration_ms") or 0)
    candidates: list[tuple[int, float]] = []
    for span in analysis.get("motion") or []:
        candidates.append(((int(span["start_ms"]) + int(span["end_ms"])) // 2, 0.25))
    for span in analysis.get("transients") or []:
        candidates.append(((int(span["start_ms"]) + int(span["end_ms"])) // 2, 0.35))
    for event in (analysis.get("excitement") or {}).get("events") or []:
        candidates.append(((int(event["start_ms"]) + int(event["end_ms"])) // 2, 0.3))
    if duration > 0:
        candidates.append((duration // 2, 0.0))
    candidates = [(max(0, min(duration - 1, at)), bonus) for at, bonus in candidates if duration > 0]
    if not candidates:
        raise ValueError("no thumbnail candidates: the analysis has no duration")
    scored = []
    for at_ms, bonus in candidates[:12]:
        sharpness = _frame_sharpness(source_path, at_ms)
        if sharpness is None:
            continue
        scored.append({"at_ms": at_ms, "sharpness": round(float(sharpness), 2), "event_bonus": bonus, "score": round(float(sharpness) * (1.0 + bonus), 2)})
    if not scored:
        raise ValueError("no thumbnail frame could be extracted")
    best = max(scored, key=lambda item: item["score"])
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(
        ["ffmpeg", "-y", "-nostdin", "-hide_banner", "-v", "error", "-ss", f"{best['at_ms'] / 1000:.3f}", "-i", str(source_path), "-frames:v", "1", str(dest)],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not dest.is_file() or dest.stat().st_size == 0:
        raise RuntimeError(f"thumbnail extraction failed: {proc.stderr[-400:]}")
    return {"path": str(dest), "at_ms": best["at_ms"], "score": best["score"], "sharpness": best["sharpness"], "candidates": scored}


def _frame_sharpness(path: Path, at_ms: int) -> float | None:
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-hide_banner", "-v", "error", "-ss", f"{at_ms / 1000:.3f}", "-i", str(path), "-frames:v", "1", "-vf", "scale=320:-2,format=gray", "-f", "rawvideo", "-"],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        return None
    width = 320
    height = len(proc.stdout) // width
    if height < 3:
        return None
    frame = np.frombuffer(proc.stdout[: height * width], dtype=np.uint8).reshape(height, width).astype(np.float32)
    grad = np.abs(np.diff(frame, axis=1)).mean() + np.abs(np.diff(frame, axis=0)).mean()
    return float(grad)


def build_metadata_text(project: dict, profile: dict, analysis: dict, spec: dict) -> str:
    """Title / description / tags draft for one finished job.

    Built only from the project record, the profile, and measured
    analysis facts. When the game is unknown the titles stay generic
    and describe the footage's measured highlights; nothing about a
    game, a moment, or a result is invented. The whole file is
    labelled a draft.
    """
    game = (project.get("game_name") or "").strip()
    profile_name = profile.get("name") or profile.get("id") or "Splice"
    subject = game if game else "Gaming"
    highlights = _highlight_lines(analysis)
    duration_s = int(analysis.get("duration_ms") or 0) // 1000
    lines = [
        "DRAFT — generated by Splice from the project record and measured footage analysis. Review before use.",
        "",
        f"Title: {subject} highlights — {profile_name} edit",
        f"Alt title: {subject} gameplay, edited by Splice ({profile_name})",
        "",
        "Description:",
        f"Gameplay footage edited automatically by Splice with the {profile_name} profile.",
    ]
    if game:
        lines.append(f"Game: {game} (as labelled on the project; not verified from the footage).")
    else:
        lines.append("Game: not labelled on this project, so these drafts stay generic on purpose.")
    if duration_s:
        lines.append(f"Source footage: {duration_s} seconds.")
    if highlights:
        lines.append("Measured highlights in the source footage:")
        lines.extend(f"- {line}" for line in highlights)
    else:
        lines.append("Measured highlights: none were recorded for this footage.")
    lines += ["", "Tags:"]
    tags = ["gaming", "gameplay", "highlights"]
    if game:
        tags.append(game.lower())
    tags.append(str(profile_name).lower())
    if (spec.get("outputs") or {}).get("shorts"):
        tags.append("shorts")
    lines.append(", ".join(dict.fromkeys(tags)))
    return "\n".join(lines) + "\n"


def _highlight_lines(analysis: dict, limit: int = 5) -> list[str]:
    found: list[tuple[int, str]] = []
    for span in analysis.get("transients") or []:
        found.append((int(span["start_ms"]), "loud transient"))
    for span in analysis.get("motion") or []:
        found.append((int(span["start_ms"]), "high-motion span"))
    for event in (analysis.get("excitement") or {}).get("events") or []:
        found.append((int(event["start_ms"]), "excitement-proxy segment"))
    found.sort()
    lines = []
    for at_ms, kind in found[:limit]:
        lines.append(f"{at_ms // 60000}:{(at_ms // 1000) % 60:02d} — {kind}")
    return lines


# ---------------------------------------------------------------------------
# The autonomous pipeline
# ---------------------------------------------------------------------------


def resolve_source(library, spec: dict, watch_dir: Path | None = None) -> tuple[dict, dict]:
    """Resolve a command spec's source to (project, media) records,
    ingesting from the watch folder when needed."""
    watch_dir = Path(watch_dir) if watch_dir else default_watch_dir(library.data_dir)
    source = spec.get("source") or {"kind": "latest"}
    if source.get("kind") == "file":
        name = source["name"]
        candidate = Path(name)
        if not candidate.is_file():
            candidate = watch_dir / name
        if not candidate.is_file():
            matches = [path for path in watch_dir.iterdir() if path.is_file() and path.name.lower() == name.lower()] if watch_dir.is_dir() else []
            candidate = matches[0] if matches else candidate
        if not candidate.is_file():
            raise ValueError(f"source file not found in the watch folder: {name}")
        fingerprint = media_mod.fingerprint(candidate)
        row = library.db.one("SELECT * FROM media WHERE fingerprint=?", (fingerprint,))
        if row:
            media = library._media_row(row)
            return library.get_project(media["project_id"]), media
        watcher = WatchFolder(library, watch_dir)
        action = watcher.ingest_file(candidate)
        if action["status"] == "duplicate" and action.get("media_id"):
            media = library._media_row(library._require_media(action["media_id"]))
            return library.get_project(media["project_id"]), media
        media = library._media_row(library._require_media(action["media_id"]))
        return library.get_project(media["project_id"]), media
    row = library.db.one("SELECT * FROM media WHERE kind='footage' ORDER BY created_at DESC, rowid DESC LIMIT 1")
    if not row:
        raise ValueError("no footage has been ingested yet; drop a file in the watch folder first")
    media = library._media_row(row)
    return library.get_project(media["project_id"]), media


def run_autonomous_job(library, spec: dict, progress=None, cancel=None, render_fn=None, preset: str = "preview", watch_dir: Path | None = None) -> dict:
    """Run one autonomous job end to end and return its completion
    report — the only thing surfaced. ``outcome`` is DONE or
    BLOCKED; BLOCKED always carries ``reasons``.

    ``render_fn`` (tests) replaces the library render step:
    ``render_fn(library, project_id, attempt) -> {"path": ...}``.
    """
    progress = progress or (lambda amount, message: None)
    cancel = cancel if cancel is not None else threading.Event()
    log: list[str] = []

    def note(message: str) -> None:
        log.append(message)
        library.audit("autonomy.step", {"message": message})

    try:
        project, media = resolve_source(library, spec, watch_dir)
    except Exception as exc:
        return _blocked(spec, [str(exc)], log, attempts=[])
    project_id = project["id"]
    profile_id = spec.get("profile_id") or (project.get("settings") or {}).get("profile_id")
    if profile_id:
        library.update_project(project_id, {"settings": {"profile_id": profile_id}})
    profile = library._profile_body(profile_id) if profile_id else library._profile_body("starter-funny")
    note(f"project {project_id}, media {media['id']} ({media['name']}), profile {profile.get('id')}")

    progress(0.1, "Editing")
    try:
        edit_result = library.edit(project_id, spec.get("instruction") or "Edit the footage.", profile_id, spec.get("quality") or "fast", progress, cancel)
    except Exception as exc:
        return _blocked(spec, [f"edit failed: {exc}"], log, attempts=[], project_id=project_id)
    note(f"edit built a {edit_result['duration_ms']} ms timeline")

    attempts: list[dict] = []
    render_result: dict | None = None
    qc_result: dict | None = None
    pending_file: str | None = None  # a corrected render file to review instead of re-rendering
    for attempt in range(1, MAX_ATTEMPTS + 1):
        progress(0.3 + 0.2 * (attempt - 1), f"Rendering (attempt {attempt})")
        try:
            if pending_file is not None:
                render_result = {"path": pending_file, "source": "loudness-corrected file"}
                pending_file = None
            elif render_fn is not None:
                render_result = render_fn(library, project_id, attempt)
            else:
                render_result = library.render(project_id, preset, progress, cancel)
        except Exception as exc:
            attempts.append({"attempt": attempt, "error": str(exc)})
            return _finish_blocked(library, _blocked(spec, [f"render failed on attempt {attempt}: {exc}"], log, attempts=attempts, project_id=project_id))
        timeline = library.timeline(project_id) or {}
        target_lufs = float((timeline.get("audio") or {}).get("target_lufs") or -16.0)
        progress(0.55, "Reviewing the render")
        qc_result = qc_mod.run_qc(Path(render_result["path"]), expected_duration_ms=timeline_duration_ms(timeline) or None, target_lufs=target_lufs)
        review = _review_render(render_result["path"])
        attempts.append({"attempt": attempt, "render_path": render_result["path"], "render_source": render_result.get("source", "render"), "qc": _qc_summary(qc_result), "review": review})
        note(f"attempt {attempt}: qc passed={qc_result['passed']}")
        if qc_result["passed"]:
            break
        if attempt >= MAX_ATTEMPTS:
            return _finish_blocked(library, _blocked(spec, _failure_reasons(qc_result), log, attempts=attempts, project_id=project_id))
        adjusted, notes = adjust_for_failures(timeline, qc_result)
        adjustments = list(notes)
        if notes:
            library._replace_timeline(project_id, adjusted, snapshot=True)
        else:
            # No timeline adjustment: the one file-level adjustment
            # is the two-pass loudness correction of this render.
            loudness_gate = (qc_result.get("gates") or {}).get("loudness") or {}
            if loudness_gate.get("status") == "fail":
                try:
                    correction = qc_mod.correct_loudness(Path(render_result["path"]), target_lufs)
                    pending_file = correction["path"]
                    adjustments.append(f"loudness: two-pass loudnorm correction of the render toward {target_lufs} LUFS (loudnorm measured input {correction['measured'].get('input_i')} LUFS)")
                except Exception as exc:
                    note(f"loudness correction could not be applied: {exc}")
        if not adjustments:
            return _finish_blocked(library, _blocked(spec, _failure_reasons(qc_result) + ["no adjustment exists for these failures"], log, attempts=attempts, project_id=project_id))
        attempts[-1]["adjustments"] = adjustments
        note(f"self-review adjustments: {adjustments}")

    progress(0.75, "Building the export suite")
    try:
        suite = _export_suite(library, project, media, profile, spec, render_result, progress, cancel, preset)
    except Exception as exc:
        return _finish_blocked(library, _blocked(spec, [f"export suite failed: {exc}"], log, attempts=attempts, project_id=project_id))

    report = {
        "outcome": "DONE",
        "spec": spec,
        "project_id": project_id,
        "media_id": media["id"],
        "attempts": attempts,
        "max_attempts": MAX_ATTEMPTS,
        "qc": _qc_summary(qc_result),
        "exports": suite["exports"],
        "end_choice": suite["end_choice"],
        "log": log,
        "created_at": utcnow(),
    }
    report_path = Path(suite["suite_dir"]) / "report.json"
    report_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
    report["report_path"] = str(report_path)
    library.audit("autonomy.done", {"project_id": project_id, "report": str(report_path)})
    progress(1, "Done")
    return report


def _review_render(path: str) -> dict:
    """Self-review evidence: re-analyse the render itself and record
    what the analysis sees in it. Data for the report — the QC gates
    are what pass or fail a job."""
    try:
        probe = media_mod.probe_file(Path(path))
        document = analysis_mod.analyze_media(Path(path), probe, "fast")
        return {
            "duration_ms": document["duration_ms"],
            "cuts": len(document.get("cuts_ms") or []),
            "motion_events": len(document.get("motion") or []),
            "silences": len(document.get("silences") or []),
            "loudness_lufs": document.get("loudness_lufs"),
        }
    except Exception as exc:
        return {"error": str(exc)}


def _export_suite(library, project: dict, media: dict, profile: dict, spec: dict, render_result: dict, progress, cancel, preset: str) -> dict:
    project_id = project["id"]
    suite_dir = library.project_dir(project_id) / "exports" / f"suite-{new_id()[:8]}"
    suite_dir.mkdir(parents=True, exist_ok=True)
    exports: list[dict] = []
    long_dest = suite_dir / f"long-{Path(render_result['path']).name}"
    shutil.copyfile(render_result["path"], long_dest)
    exports.append({"kind": "long", "path": str(long_dest)})

    if (spec.get("outputs") or {}).get("shorts"):
        discovered = library.discover_clips(project_id, 3, spec.get("instruction") or "", "starter-shorts", "fast", "youtube-shorts", False, False, progress, cancel)
        clip_ids = [clip["id"] for clip in discovered["clips"]]
        if clip_ids:
            rendered = library.render_clips(project_id, clip_ids, preset, progress, cancel)
            clips_dir = suite_dir / "clips"
            clips_dir.mkdir(exist_ok=True)
            for item in rendered["renders"]:
                dest = clips_dir / f"clip-{item['clip_id'][:8]}-{Path(item['path']).name}"
                shutil.copyfile(item["path"], dest)
                exports.append({"kind": "clip", "clip_id": item["clip_id"], "path": str(dest)})

    analysis = library.analysis_for(media["id"]) or {}
    thumb = select_thumbnail(Path(media["path"]), analysis, suite_dir / "thumbnail.png")
    exports.append({"kind": "thumbnail", **thumb})
    metadata_text = build_metadata_text(project, profile, analysis, spec)
    metadata_path = suite_dir / "metadata.txt"
    metadata_path.write_text(metadata_text, encoding="utf-8")
    exports.append({"kind": "metadata", "path": str(metadata_path)})

    end_choice = spec.get("end_choice") or "render"
    end_record: dict = {"choice": end_choice, "status": "local_files"}
    if end_choice == "premiere":
        for fmt in ("premiere-xml", "otio-json"):
            result = library.export_timeline(project_id, fmt)
            dest = suite_dir / Path(result["path"]).name
            shutil.copyfile(result["path"], dest)
            exports.append({"kind": f"premiere-export-{fmt}", "path": str(dest)})
        end_record = {"choice": "premiere", "status": "premiere_files_written"}
    elif end_choice == "upload":
        end_record = {"choice": "upload", "status": "not_executed", "reason": "upload not configured in this build"}
    return {"suite_dir": str(suite_dir), "exports": exports, "end_choice": end_record}


def _qc_summary(qc_result: dict | None) -> dict:
    if not qc_result:
        return {}
    return {
        "passed": qc_result["passed"],
        "gates": {name: {"status": gate.get("status"), "detail": gate.get("detail")} for name, gate in (qc_result.get("gates") or {}).items()},
    }


def _failure_reasons(qc_result: dict | None) -> list[str]:
    reasons = []
    for name, gate in ((qc_result or {}).get("gates") or {}).items():
        if gate.get("status") == "fail":
            reasons.append(f"qc gate {name}: {gate.get('detail')}")
    return reasons or ["qc failed without a recorded gate failure"]


def _finish_blocked(library, report: dict) -> dict:
    """Write a BLOCKED report to a file as well as returning it, so
    both surfaced outcomes (DONE and BLOCKED) leave a report file
    next to the project's exports."""
    project_id = report.get("project_id")
    if project_id:
        try:
            path = library.project_dir(project_id) / "exports" / f"blocked-report-{new_id()[:8]}.json"
            path.write_text(json.dumps(report, indent=2), encoding="utf-8")
            report["report_path"] = str(path)
            library.audit("autonomy.blocked", {"project_id": project_id, "report": str(path), "reasons": report.get("reasons")})
        except Exception:
            pass
    return report


def _blocked(spec: dict, reasons: list[str], log: list[str], attempts: list, project_id: str | None = None) -> dict:
    return {
        "outcome": "BLOCKED",
        "spec": spec,
        "project_id": project_id,
        "reasons": reasons,
        "attempts": attempts,
        "max_attempts": MAX_ATTEMPTS,
        "exports": [],
        "log": log,
        "created_at": utcnow(),
    }


def submit_autonomous_job(library, spec: dict, watch_dir: Path | None = None) -> str:
    """Queue one autonomous job on the existing jobs system. The
    job's result is the completion report; a BLOCKED report ends
    the job in the ``blocked`` state (see JobManager)."""

    def fn(progress, cancel):
        return run_autonomous_job(library, spec, progress, cancel, watch_dir=watch_dir)

    return library.jobs.submit("autonomous", spec.get("project_id"), spec, fn)


def run_command(library, text: str, watch_dir: Path | None = None) -> dict:
    """Parse one command and run it as an autonomous job. Returns
    the job record; its ``result`` is the DONE/BLOCKED report.
    Raises :class:`CommandError` before anything is queued when
    the command cannot be understood."""
    spec = parse_command(text)
    job_id = submit_autonomous_job(library, spec, watch_dir=watch_dir)
    return library.jobs.get(job_id)
