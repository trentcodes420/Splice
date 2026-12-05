from __future__ import annotations

import base64
import json
import shutil
from pathlib import Path
from urllib.parse import quote, urlparse

import httpx

from splice import analyze as analysis_mod
from splice import fonts as fonts_mod
from splice import asr, learning, media as media_mod
from splice.learning import record_approval, record_rejection
from splice.db import DB
from splice.jobs import Cancelled, JobManager, recover_jobs
from splice.ollama_client import (
    Ollama,
    director_messages,
    parse_json_content,
    reviewer_messages,
    VISION_SYSTEM,
)
from splice.clips import apply_model_decisions, offset_decision, propose_windows, review_messages, slice_analysis
from splice.platforms import fit_frame, list_presets
from splice.planner import interpret, models_for, plan_edit, resolve_controls
from splice.security import assert_under, resolve_file, resolve_import, validate_public_url
from splice.style import add_reference_measurement, blend_profiles, deep_merge, empty_body, normalize_profile_document, profile_from_analysis, starters
from splice.timeline import (
    apply_operation,
    build_timeline,
    find_effect_near,
    scale_captions,
    timeline_duration_ms,
)
from splice import export as export_mod
from splice import font_library
from splice import render as render_mod
from splice.util import new_id, utcnow

OEMBED = {
    "youtube.com": "https://www.youtube.com/oembed?format=json&url=",
    "www.youtube.com": "https://www.youtube.com/oembed?format=json&url=",
    "m.youtube.com": "https://www.youtube.com/oembed?format=json&url=",
    "youtu.be": "https://www.youtube.com/oembed?format=json&url=",
    "vimeo.com": "https://vimeo.com/api/oembed.json?url=",
    "www.vimeo.com": "https://vimeo.com/api/oembed.json?url=",
    "player.vimeo.com": "https://vimeo.com/api/oembed.json?url=",
    "tiktok.com": "https://www.tiktok.com/oembed?url=",
    "www.tiktok.com": "https://www.tiktok.com/oembed?url=",
    "vm.tiktok.com": "https://www.tiktok.com/oembed?url=",
}

QUALITY = {"fast", "professional", "maximum"}


class Library:
    def __init__(self, db: DB, data_dir: Path, ollama: Ollama | None = None, inline_jobs: bool = False):
        self.db = db
        self.data_dir = data_dir
        self.ollama = ollama or Ollama()
        self.jobs = JobManager(db, inline=inline_jobs)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        (self.data_dir / "projects").mkdir(exist_ok=True)
        seed_starters(db)
        ensure_profile_forms(db)
        recover_jobs(db)

    def health(self) -> dict:
        ffmpeg = shutil.which("ffmpeg")
        ffprobe = shutil.which("ffprobe")
        usage = shutil.disk_usage(self.data_dir)
        return {
            "ok": bool(ffmpeg and ffprobe),
            "ffmpeg": ffmpeg,
            "ffprobe": ffprobe,
            "data_dir": str(self.data_dir),
            "disk_free_bytes": usage.free,
            "ollama": self.ollama.reachable(),
            "python": _python_version(),
        }

    def fonts(self) -> list[dict]:
        """All usable faces: the installed system catalog, user-imported
        fonts, and the bundled registry library, in one listing.

        Every face carries ``source`` — "system" (installed on this
        machine), "user" (imported into the app data dir) or "bundled"
        (shipped with Splice from the verified font registry, with the
        registry metadata attached: weights, styles, variable axes,
        categories, license and redistribution status, file path).
        Registry families that must not ship as faces — detect-only
        (proprietary) and verified-but-not-redistributable — never
        appear here as bundled faces; see font_registry() for their
        metadata. A bundled family that is also installed locally
        keeps both faces: they are different files.
        """
        faces: list[dict] = []
        user_dir = (self.data_dir / "fonts").resolve()
        for face in fonts_mod.catalog(extra=[self.data_dir / "fonts"]):
            source = "system"
            try:
                Path(face["path"]).resolve().relative_to(user_dir)
                source = "user"
            except (ValueError, OSError):
                pass
            faces.append({**face, "source": face.get("source") or source})
        seen = {(face["family"].casefold(), face["style"].casefold(), face["path"]) for face in faces}
        for face in font_library.bundled_faces():
            key = (face["family"].casefold(), face["style"].casefold(), face["path"])
            if key not in seen:
                seen.add(key)
                faces.append(face)
        faces.sort(key=lambda item: (item["family"].casefold(), item["style"].casefold()))
        return faces

    def font_registry(self) -> list[dict]:
        """Registry metadata for every known family, bundled or not.

        Detect-only and verified-not-redistributable families appear
        here (metadata only, ``available_as_face`` False) and nowhere
        as faces.
        """
        return font_library.registry_metadata()

    def import_fonts(self, paths: list[str]) -> list[dict]:
        return fonts_mod.import_fonts(paths, self.data_dir)

    def font_file(self, font_id: str) -> Path:
        for face in self.fonts():
            if face["id"] == font_id:
                path = Path(face["path"])
                if path.is_file():
                    return path
        raise ValueError("font not found")

    def models(self) -> dict:
        tags = self.ollama.tags()
        names = [item.get("name") for item in tags]
        return {
            "reachable": self.ollama.reachable(),
            "installed": [
                {"name": item.get("name"), "size": item.get("size"), "modified_at": item.get("modified_at"), "digest": item.get("digest")}
                for item in tags
            ],
            "roles": {
                "director": "qwen3.8:27b-mlx" if "qwen3.8:27b-mlx" in names else None,
                "vision": "qwen3-vl:8b" if "qwen3-vl:8b" in names else None,
                "reviewer": "gemma4:31b-mlx" if "gemma4:31b-mlx" in names else ("qwen3:8b" if "qwen3:8b" in names else None),
                "reviewer_is_fallback": "gemma4:31b-mlx" not in names and "qwen3:8b" in names,
                "light": "qwen3:4b" if "qwen3:4b" in names else None,
            },
            "refused": ["qwen3.8:27b-mlx-bf16", "qwen3.8:27b-bf16", "gemma4:31b-mlx-bf16"],
            "speech": {"installed": _whisper_installed(), "silero": _silero_available(), "activity": "silero_vad_onnx" if _silero_available() else "ffmpeg_silencedetect"},
        }

    def create_project(self, name: str, game_name: str | None = None) -> dict:
        if not name.strip():
            raise ValueError("project name is required")
        project_id = new_id()
        now = utcnow()
        settings = {"quality": "professional", "caption_scale": 1.0, "profile_id": "starter-funny", "preserve_silence": False}
        self.db.exec(
            "INSERT INTO projects (id, name, game_name, settings_json, created_at, updated_at) VALUES (?,?,?,?,?,?)",
            (project_id, name.strip(), game_name, json.dumps(settings), now, now),
        )
        self.project_dir(project_id)
        self.audit("project.create", {"id": project_id, "name": name})
        return self.get_project(project_id)

    def list_projects(self) -> list[dict]:
        projects = [self._project_row(row) for row in self.db.query("SELECT * FROM projects ORDER BY updated_at DESC")]
        for project in projects:
            media_rows = self.db.query("SELECT path FROM media WHERE project_id=?", (project["id"],))
            total_bytes = 0
            sized = 0
            for media in media_rows:
                try:
                    total_bytes += Path(media["path"]).stat().st_size
                    sized += 1
                except OSError:
                    continue
            clip_row = self.db.one("SELECT COUNT(*) AS n FROM clips WHERE project_id=?", (project["id"],))
            project["media_count"] = len(media_rows)
            project["clips_count"] = int(clip_row["n"]) if clip_row else 0
            # Honest proxy for the home screen's size column: the total
            # bytes of the project's media files that still exist on disk.
            # None when the project has media records but none can be
            # sized (e.g. every original was moved or deleted).
            project["media_bytes"] = total_bytes if sized else (0 if not media_rows else None)
        return projects

    def get_project(self, project_id: str) -> dict:
        row = self.db.one("SELECT * FROM projects WHERE id=?", (project_id,))
        if not row:
            raise ValueError("project not found")
        project = self._project_row(row)
        project["media"] = self.list_media(project_id)
        project["timeline"] = self.timeline(project_id)
        project["clips"] = self.list_clips(project_id)
        project["renders"] = self.list_renders(project_id)
        return project

    def update_project(self, project_id: str, patch: dict) -> dict:
        row = self._require_project(project_id)
        settings = json.loads(row["settings_json"])
        if "settings" in patch and isinstance(patch["settings"], dict):
            settings.update(patch["settings"])
        name = patch.get("name") or row["name"]
        game_name = patch["game_name"] if "game_name" in patch else row["game_name"]
        self.db.exec(
            "UPDATE projects SET name=?, game_name=?, settings_json=?, updated_at=? WHERE id=?",
            (name, game_name, json.dumps(settings), utcnow(), project_id),
        )
        return self.get_project(project_id)

    def import_paths(self, project_id: str, paths: list[str], kind: str | None = None) -> list[dict]:
        self._require_project(project_id)
        imported = []
        for raw in paths:
            source = resolve_import(raw)
            files = media_mod.iter_media_files(source)
            if not files:
                raise ValueError(f"no supported media in {source}")
            for file in files:
                imported.append(self._import_file(project_id, file, kind))
        self.audit("media.import", {"project_id": project_id, "count": len(imported)})
        return imported

    def list_media(self, project_id: str) -> list[dict]:
        rows = self.db.query("SELECT * FROM media WHERE project_id=? ORDER BY created_at", (project_id,))
        return [self._media_row(row) for row in rows]

    def relink(self, media_id: str, path: str) -> dict:
        row = self._require_media(media_id)
        file = resolve_file(path)
        probe = media_mod.probe_file(file)
        digest = media_mod.fingerprint(file)
        self.db.exec(
            "UPDATE media SET path=?, probe_json=?, fingerprint=?, proxy_path=NULL, proxy_mapping=NULL WHERE id=?",
            (str(file), json.dumps(probe), digest, media_id),
        )
        self.db.exec("DELETE FROM analyses WHERE media_id=?", (media_id,))
        self.db.exec("DELETE FROM events WHERE media_id=?", (media_id,))
        self.audit("media.relink", {"media_id": media_id, "path": str(file)})
        return self._media_row(self._require_media(media_id))

    def analyze(self, project_id: str, media_id: str, quality: str, progress, cancel, allow_asr: bool = True, allow_vision: bool = True) -> dict:
        self._check_quality(quality)
        row = self._require_media(media_id)
        if row["project_id"] != project_id:
            raise ValueError("media is not in this project")
        progress(0.1, "Reading the file")
        _raise_if_cancelled(cancel)
        cached = self.db.one(
            "SELECT document_json FROM analyses WHERE media_id=? AND quality=? AND fingerprint=?",
            (media_id, quality, row["fingerprint"]),
        )
        if cached:
            progress(1, "Using the saved analysis")
            return json.loads(cached["document_json"])
        path = Path(row["path"])
        probe = json.loads(row["probe_json"])
        progress(0.25, "Measuring cuts, silence, and loudness")
        document = analysis_mod.analyze_media(path, probe, quality)
        if quality != "fast" and allow_asr:
            progress(0.45, "Transcribing speech" if _whisper_installed() else "Checking the transcription runtime")
            _raise_if_cancelled(cancel)
            speech = asr.transcribe(path, quality)
            labelled = ((document.get("speakers") or {}).get("segments")) or []
            if labelled and speech.get("words"):
                # Phase 2: attach anonymous speaker-cluster labels to
                # ASR words/segments by time overlap. When ASR is
                # unavailable there are no words, so captions simply
                # carry no speaker — recorded, not fabricated.
                from splice import speakers as speakers_mod

                speech = dict(speech)
                speech["words"] = speakers_mod.attach_speakers_to_words(speech.get("words") or [], labelled)
                speech["segments"] = speakers_mod.attach_speakers_to_captions(speech.get("segments") or [], labelled)
                speech["speakers_attached"] = True
            document["speech"] = speech
            document["modalities"]["transcript"] = bool(speech.get("words"))
        routing = models_for(quality, self.ollama.tags() if quality != "fast" else [])
        if allow_vision and routing["vision"]:
            progress(0.6, f"Describing still frames with {routing['vision']}")
            _raise_if_cancelled(cancel)
            document["vision"] = self._describe(path, document, routing["vision"], routing["num_ctx"])
            self.ollama.unload(routing["vision"])
        progress(0.85, "Saving events")
        self.db.exec("DELETE FROM events WHERE media_id=?", (media_id,))
        for event in analysis_mod.events_from_analysis(project_id, media_id, document):
            self.db.exec(
                """INSERT INTO events
                   (id, project_id, media_id, start_ms, end_ms, event_type, fact, interpretation, confidence, evidence_json)
                   VALUES (?,?,?,?,?,?,?,?,?,?)""",
                (
                    event["id"],
                    project_id,
                    media_id,
                    event["start_ms"],
                    event["end_ms"],
                    event["event_type"],
                    event["fact"],
                    event["interpretation"],
                    event["confidence"],
                    json.dumps(event["evidence"]),
                ),
            )
        self.db.exec(
            "INSERT INTO analyses (id, media_id, quality, fingerprint, document_json, created_at) VALUES (?,?,?,?,?,?)",
            (new_id(), media_id, quality, row["fingerprint"], json.dumps(document), utcnow()),
        )
        progress(1, "Analysis saved")
        return document

    def analysis_for(self, media_id: str) -> dict | None:
        row = self.db.one("SELECT document_json, quality, created_at FROM analyses WHERE media_id=? ORDER BY created_at DESC LIMIT 1", (media_id,))
        if not row:
            return None
        document = json.loads(row["document_json"])
        document["quality"] = row["quality"]
        document["created_at"] = row["created_at"]
        return document

    def events_for(self, media_id: str) -> list[dict]:
        rows = self.db.query("SELECT * FROM events WHERE media_id=? ORDER BY start_ms", (media_id,))
        for row in rows:
            row["evidence"] = json.loads(row["evidence_json"])
        return rows

    def edit(self, project_id: str, instruction: str, profile_id: str | None, quality: str, progress, cancel, dead_air_factor: float = 1, allow_asr: bool = True, allow_vision: bool = True) -> dict:
        self._check_quality(quality)
        progress(0.05, "Loading the project")
        media = self._primary_footage(project_id)
        profile = self._profile_body(profile_id or self._settings(project_id).get("profile_id") or "starter-funny")
        settings = self._settings(project_id)
        if settings.get("preserve_silence") and "silence" not in instruction.lower():
            instruction = f"{instruction}\nKeep the silence."
        progress(0.15, "Analyzing the footage")
        document = self.analyze(project_id, media["id"], quality, progress, cancel, allow_asr=allow_asr, allow_vision=allow_vision)
        notes: list[str] = []
        routing = models_for(quality, self.ollama.tags() if quality != "fast" else [])
        controls = None
        model_name = "deterministic"
        models_used = {"director": None, "reviewer": None, "reviewer_is_fallback": False, "vision": (document.get("vision") or {}).get("method"), "speech": (document.get("speech") or {}).get("method"), "planner": "deterministic"}
        if routing["director"]:
            progress(0.7, f"Asking {routing['director']} for threshold adjustments")
            _raise_if_cancelled(cancel)
            try:
                proposal = parse_json_content(self.ollama.chat(routing["director"], director_messages(profile, document, instruction), num_ctx=routing["num_ctx"]))
                self.ollama.unload(routing["director"])
                review = None
                if routing["reviewer"]:
                    progress(0.8, f"Reviewing with {routing['reviewer']}")
                    review = parse_json_content(self.ollama.chat(routing["reviewer"], reviewer_messages(profile, proposal, instruction), num_ctx=min(routing["num_ctx"], 8192)))
                    self.ollama.unload(routing["reviewer"])
                    models_used["reviewer"] = routing["reviewer"]
                    models_used["reviewer_is_fallback"] = routing["reviewer_fallback"]
                    if routing["reviewer_fallback"]:
                        notes.append("The reviewer is qwen3:8b because gemma4:31b-mlx is not installed. It runs only after the director is unloaded.")
                controls, control_notes = resolve_controls(profile, proposal, review)
                notes.extend(control_notes)
                model_name = routing["director"]
                models_used["director"] = routing["director"]
                models_used["planner"] = "director-thresholds"
            except Exception as exc:
                notes.append(f"Director model failed: {exc}. Profile thresholds were used.")
                self.ollama.unload(routing["director"])
        else:
            notes.append("Fast mode uses the measured profile and detectors only. No language model was called.")
        prefs = learning.relevant_preferences(self.db, project_id, profile["id"], profile.get("form") or "long")
        decision = plan_edit(
            document,
            profile,
            instruction=instruction,
            preferences=prefs,
            controls=controls,
            model=model_name,
            dead_air_factor=dead_air_factor,
            caption_scale=float(settings.get("caption_scale") or 1),
        )
        decision["notes"] = notes + decision["notes"]
        progress(0.9, "Building the timeline")
        timeline = build_timeline(media, decision)
        self._replace_timeline(project_id, timeline, snapshot=True)
        self.audit("edit", {"project_id": project_id, "model": model_name, "quality": quality})
        progress(1, "Edit ready")
        return {
            "timeline": timeline,
            "operations": decision["operations"],
            "notes": decision["notes"],
            "models": models_used,
            "duration_ms": timeline_duration_ms(timeline),
            "profile_id": profile["id"],
        }

    def chat(self, project_id: str, message: str, quality: str, profile_id: str | None, progress, cancel, allow_asr: bool = True, allow_vision: bool = True, clip_id: str | None = None) -> dict:
        if clip_id and interpret(message)["kind"] not in {"remove_effect", "caption_scale", "reframe"}:
            regenerated = self.regenerate_clip(clip_id, message)
            regenerated["applied"] = True
            regenerated["message"] = "Rebuilt this clip from the same source range."
            return regenerated
        intent = interpret(message)
        if intent["kind"] == "remove_effect":
            timeline, timeline_id = self._target_timeline(project_id, clip_id)
            found = find_effect_near(timeline, intent["time_ms"])
            if not found:
                return {"applied": False, "message": f"No effect within 600 ms of {intent['time_ms']} ms.", "timeline": timeline}
            self._push_undo(project_id, timeline, timeline_id)
            updated = apply_operation(timeline, {"type": "RemoveEffect", "params": {"effect_id": found["id"]}, "reason": message, "model": "user"})
            self._save_timeline(project_id, updated, snapshot=False, timeline_id=timeline_id)
            return {"applied": True, "message": "Removed the effect.", "timeline": updated}
        if intent["kind"] == "caption_scale":
            timeline, timeline_id = self._target_timeline(project_id, clip_id)
            self._push_undo(project_id, timeline, timeline_id)
            changed = scale_captions(timeline, intent["scale"])
            timeline["revision"] = int(timeline["revision"]) + 1
            self._save_timeline(project_id, timeline, snapshot=False, timeline_id=timeline_id)
            if not clip_id:
                settings = self._settings(project_id)
                settings["caption_scale"] = intent["scale"]
                self._write_settings(project_id, settings)
            return {"applied": changed > 0, "message": f"Scaled {changed} captions. The style profile was not changed.", "timeline": timeline}
        if intent["kind"] == "reframe":
            timeline, timeline_id = self._target_timeline(project_id, clip_id)
            self._push_undo(project_id, timeline, timeline_id)
            updated = apply_operation(timeline, {"type": "ReframeSubject", "params": {"aspect": intent["aspect"]}, "reason": message, "model": "user"})
            self._save_timeline(project_id, updated, snapshot=False, timeline_id=timeline_id)
            return {"applied": True, "message": f"Reframed to {intent['aspect']} without upscaling.", "timeline": updated}
        chosen = profile_id
        if intent.get("profile_query"):
            match = self.find_profile(intent["profile_query"])
            if not match:
                return {"applied": False, "message": f"No profile matches {intent['profile_query']}.", "timeline": self.timeline(project_id)}
            chosen = match["id"]
        if intent.get("preserve_silence"):
            settings = self._settings(project_id)
            settings["preserve_silence"] = True
            self._write_settings(project_id, settings)
        result = self.edit(
            project_id,
            intent.get("instruction") or message,
            chosen,
            quality,
            progress,
            cancel,
            dead_air_factor=float(intent.get("dead_air_factor") or 1),
            allow_asr=allow_asr,
            allow_vision=allow_vision,
        )
        result["applied"] = True
        result["message"] = "Rebuilt the timeline from the instruction and the selected profile."
        return result

    def apply_user_operation(self, project_id: str, raw: dict) -> dict:
        timeline = self._require_timeline(project_id)
        media = self._primary_footage(project_id)
        self._push_undo(project_id, timeline)
        updated = apply_operation(timeline, raw, duration_ms=media["probe"]["duration_ms"])
        self._save_timeline(project_id, updated, snapshot=False)
        return updated

    def undo(self, project_id: str, timeline_id: str | None = None) -> dict:
        if timeline_id:
            row = self.db.one("SELECT id, document_json FROM undo_stack WHERE timeline_id=? ORDER BY id DESC LIMIT 1", (timeline_id,))
        else:
            row = self.db.one("SELECT id, document_json FROM undo_stack WHERE project_id=? AND timeline_id IS NULL ORDER BY id DESC LIMIT 1", (project_id,))
        if not row:
            raise ValueError("nothing to undo")
        current = self._timeline_document(timeline_id) if timeline_id else self._require_timeline(project_id)
        self.db.exec(
            "INSERT INTO redo_stack (project_id, timeline_id, document_json, created_at) VALUES (?,?,?,?)",
            (project_id, timeline_id, json.dumps(current), utcnow()),
        )
        self.db.exec("DELETE FROM undo_stack WHERE id=?", (row["id"],))
        document = json.loads(row["document_json"])
        self._save_timeline(project_id, document, snapshot=False, timeline_id=timeline_id)
        return document

    def redo(self, project_id: str, timeline_id: str | None = None) -> dict:
        if timeline_id:
            row = self.db.one("SELECT id, document_json FROM redo_stack WHERE timeline_id=? ORDER BY id DESC LIMIT 1", (timeline_id,))
        else:
            row = self.db.one("SELECT id, document_json FROM redo_stack WHERE project_id=? AND timeline_id IS NULL ORDER BY id DESC LIMIT 1", (project_id,))
        if not row:
            raise ValueError("nothing to redo")
        current = self._timeline_document(timeline_id) if timeline_id else self._require_timeline(project_id)
        self.db.exec(
            "INSERT INTO undo_stack (project_id, timeline_id, document_json, created_at) VALUES (?,?,?,?)",
            (project_id, timeline_id, json.dumps(current), utcnow()),
        )
        self.db.exec("DELETE FROM redo_stack WHERE id=?", (row["id"],))
        document = json.loads(row["document_json"])
        self._save_timeline(project_id, document, snapshot=False, timeline_id=timeline_id)
        return document

    def timeline(self, project_id: str) -> dict | None:
        row = self.db.one("SELECT document_json FROM timelines WHERE project_id=? AND role='studio'", (project_id,))
        return json.loads(row["document_json"]) if row else None

    def export_timeline(self, project_id: str, fmt: str) -> dict:
        if fmt not in export_mod.FORMATS:
            raise ValueError(f"unknown export format {fmt}")
        timeline = self._require_timeline(project_id)
        lookup = {}
        for row in self.db.query("SELECT * FROM media WHERE project_id=?", (project_id,)):
            item = self._media_row(row)
            lookup[item["id"]] = item
        exports = self.project_dir(project_id) / "exports"
        suffix = "xml" if fmt == "premiere-xml" else "otio.json"
        dest = exports / f"export-{new_id()[:8]}.{suffix}"
        result = export_mod.export_timeline(timeline, lookup, dest, fmt)
        self.audit("export", {"project_id": project_id, "format": fmt, "path": result["path"]})
        return result

    # -- Phase 5 autonomy layer ------------------------------------
    def run_command(self, text: str, watch_dir=None) -> dict:
        """One plain-language command in, one autonomous job out.
        Returns the job record; its result is the DONE / BLOCKED
        completion report. Raises autonomy.CommandError (a
        ValueError) with a clarification before anything is queued
        when the command cannot be understood."""
        from splice import autonomy

        return autonomy.run_command(self, text, watch_dir=watch_dir)

    def poll_watch_folder(self, watch_dir=None, profile_id: str | None = None) -> list[dict]:
        """One watch-folder scan: newly stable files are ingested
        into auto-created projects and analysed; duplicates are
        skipped and logged. Stability state lives on the watcher,
        so repeated scans should go through one instance — this
        convenience method builds a fresh watcher per call and is
        meant for tests and manual triggers."""
        from splice import autonomy

        watcher = autonomy.WatchFolder(self, watch_dir, profile_id=profile_id)
        return watcher.poll_once()

    def render(self, project_id: str, preset: str, progress, cancel, allow_hdr: bool = False) -> dict:
        if preset not in {"preview", "final", "hevc", "prores"}:
            raise ValueError("unknown render preset")
        timeline = self._require_timeline(project_id)
        progress(0.1, "Preparing the render")
        _raise_if_cancelled(cancel)
        lookup = {}
        for row in self.db.query("SELECT * FROM media WHERE project_id=?", (project_id,)):
            item = self._media_row(row)
            lookup[item["id"]] = item
        exports = self.project_dir(project_id) / "exports"
        dest = exports / f"{preset}-{new_id()[:8]}.mp4"
        progress(0.3, "Encoding")
        result = render_mod.render_timeline(timeline, lookup, dest, self.project_dir(project_id) / "cache", preset=preset, allow_hdr=allow_hdr, font_dirs=[self.data_dir / "fonts"], profile=self._render_profile_ref(project_id))
        render_id = new_id()
        self.db.exec(
            "INSERT INTO renders (id, project_id, path, preset, label, probe_json, warnings_json, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (render_id, project_id, result["path"], preset, f"{preset}@{timeline.get('revision')}", json.dumps(result["probe"]), json.dumps(result["warnings"]), utcnow()),
        )
        self.audit("render", {"project_id": project_id, "preset": preset, "path": result["path"]})
        progress(1, "Export validated")
        result["id"] = render_id
        return result

    def list_renders(self, project_id: str) -> list[dict]:
        rows = self.db.query("SELECT * FROM renders WHERE project_id=? ORDER BY created_at DESC", (project_id,))
        for row in rows:
            row["probe"] = json.loads(row["probe_json"]) if row.get("probe_json") else None
            row["warnings"] = json.loads(row["warnings_json"]) if row.get("warnings_json") else []
        return rows

    def approve(self, project_id: str, save_to_profile: bool) -> dict:
        row = self.db.one("SELECT document_json, ai_snapshot_json FROM timelines WHERE project_id=? AND role='studio'", (project_id,))
        if not row or not row["ai_snapshot_json"]:
            raise ValueError("there is no AI edit to compare")
        profile_id = self._settings(project_id).get("profile_id")
        profile = self._profile_body(profile_id) if profile_id else {"form": "long"}
        result = record_approval(
            self.db,
            project_id,
            profile_id,
            json.loads(row["ai_snapshot_json"]),
            json.loads(row["document_json"]),
            save_to_profile,
            form=profile.get("form") or "long",
            profile_form=profile.get("form") or "long",
        )
        self.audit("project.approve", {"project_id": project_id, "save_to_profile": save_to_profile, "profile_changed": result["profile_changed"]})
        return result

    def list_preferences(self, project_id: str | None, profile_id: str | None) -> list[dict]:
        rows = self.db.query(
            """SELECT * FROM preferences
               WHERE (scope='global')
                  OR (scope='project' AND scope_id=?)
                  OR (scope='profile' AND scope_id=?)
               ORDER BY created_at ASC""",
            (project_id or "", profile_id or ""),
        )
        for row in rows:
            row["value"] = json.loads(row["value_json"])
        return rows

    def delete_preference(self, pref_id: str) -> None:
        if not self.db.one("SELECT id FROM preferences WHERE id=?", (pref_id,)):
            raise ValueError("preference not found")
        self.db.exec("DELETE FROM preferences WHERE id=?", (pref_id,))

    def list_profiles(self) -> list[dict]:
        return [self._profile_public(row) for row in self.db.query("SELECT * FROM profiles ORDER BY name")]

    def get_profile(self, profile_id: str) -> dict:
        return self._profile_public(self._require_profile(profile_id))

    def create_profile_from_media(self, name: str, media_id: str) -> dict:
        analysis = self.analysis_for(media_id)
        if not analysis:
            raise ValueError("analyze the reference before creating a profile")
        body = profile_from_analysis(name, analysis, media_id)
        return self._insert_profile(name, body, "measured from a local reference")

    def update_profile(self, profile_id: str, patch: dict) -> dict:
        row = self._require_profile(profile_id)
        document = json.loads(row["document_json"])
        patch = dict(patch)
        patch.pop("version", None)
        merged = deep_merge(document, patch)
        name = patch.get("name") or row["name"]
        merged["name"] = name
        version = int(row["current_version"]) + 1
        self._write_profile(profile_id, name, version, merged, "edited")
        return self.get_profile(profile_id)

    def duplicate_profile(self, profile_id: str) -> dict:
        row = self._require_profile(profile_id)
        document = json.loads(row["document_json"])
        name = f"Copy of {row['name']}"
        document["name"] = name
        return self._insert_profile(name, document, f"duplicated from {profile_id}")

    def delete_profile(self, profile_id: str) -> None:
        self._require_profile(profile_id)
        self.db.exec("DELETE FROM profile_versions WHERE profile_id=?", (profile_id,))
        self.db.exec("DELETE FROM profiles WHERE id=?", (profile_id,))

    def rollback_profile(self, profile_id: str, version: int) -> dict:
        row = self.db.one("SELECT document_json FROM profile_versions WHERE profile_id=? AND version=?", (profile_id, version))
        if not row:
            raise ValueError("version not found")
        current = self._require_profile(profile_id)
        document = json.loads(row["document_json"])
        new_version = int(current["current_version"]) + 1
        name = document.get("name") or current["name"]
        self._write_profile(profile_id, name, new_version, document, f"rollback to version {version}")
        return self.get_profile(profile_id)

    def profile_versions(self, profile_id: str) -> list[dict]:
        self._require_profile(profile_id)
        rows = self.db.query("SELECT version, reason, created_at FROM profile_versions WHERE profile_id=? ORDER BY version", (profile_id,))
        return rows

    def add_reference_to_profile(self, profile_id: str, media_id: str, weight: float = 1) -> dict:
        row = self._require_profile(profile_id)
        analysis = self.analysis_for(media_id)
        if not analysis:
            raise ValueError("analyze the reference first")
        document = json.loads(row["document_json"])
        updated = add_reference_measurement(document, analysis, media_id, weight)
        version = int(row["current_version"]) + 1
        self._write_profile(profile_id, row["name"], version, updated, f"added reference {media_id}")
        return self.get_profile(profile_id)

    def blend(self, name: str, items: list[dict]) -> dict:
        lookup = {}
        for item in items:
            lookup[item["id"]] = json.loads(self._require_profile(item["id"])["document_json"])
        body = blend_profiles(name, items, lookup)
        return self._insert_profile(name, body, "blended by category weight")

    def import_profile(self, document: dict) -> dict:
        if not isinstance(document, dict):
            raise ValueError("profile file must be a JSON object")
        name = document.get("name") or "Imported profile"
        body = deep_merge(empty_body(), document.get("body") or document)
        body["name"] = name
        return self._insert_profile(name, body, "imported")

    def reference_url(self, url: str, project_id: str | None, client: httpx.Client | None = None) -> dict:
        safe = validate_public_url(url)
        host = urlparse(safe).hostname or ""
        endpoint = OEMBED.get(host)
        http = client or httpx.Client(timeout=10, follow_redirects=False)
        close = client is None
        metadata = None
        error = None
        if endpoint is None:
            error = "No public oEmbed endpoint is used for this host. Import a local file to analyze the video."
        else:
            try:
                response = http.get(endpoint + quote(safe, safe=""))
                response.raise_for_status()
                payload = response.json()
                metadata = {
                    "title": payload.get("title"),
                    "author": payload.get("author_name"),
                    "thumbnail": payload.get("thumbnail_url"),
                    "provider": payload.get("provider_name"),
                }
            except Exception as exc:
                error = str(exc)
        if close:
            http.close()
        modalities = {"metadata": metadata is not None, "video": False, "audio": False, "transcript": False, "editing_project": False}
        note = "Only public metadata was requested. Import a local file before Splice will treat this as an analyzed reference."
        item_id = new_id()
        self.db.exec(
            """INSERT INTO reference_items
               (id, project_id, origin, locator, media_id, modalities_json, metadata_json, style_profile_allowed, note, created_at)
               VALUES (?, ?, 'url', ?, NULL, ?, ?, 0, ?, ?)""",
            (item_id, project_id, safe, json.dumps(modalities), json.dumps({"metadata": metadata, "error": error}), note, utcnow()),
        )
        return {"id": item_id, "url": safe, "metadata": metadata, "error": error, "modalities": modalities, "style_profile_allowed": False, "note": note}

    def reference_local(self, project_id: str, path: str) -> dict:
        imported = self.import_paths(project_id, [path], kind="reference")
        media = imported[0]
        modalities = {"metadata": True, "video": bool(media["probe"].get("video_codec")), "audio": bool(media["probe"].get("audio_codec")), "transcript": False, "editing_project": False}
        note = "The file is imported. Analyze it before generating a style profile."
        item_id = new_id()
        self.db.exec(
            """INSERT INTO reference_items
               (id, project_id, origin, locator, media_id, modalities_json, metadata_json, style_profile_allowed, note, created_at)
               VALUES (?, ?, 'file', ?, ?, ?, ?, 0, ?, ?)""",
            (item_id, project_id, media["path"], media["id"], json.dumps(modalities), json.dumps({}), note, utcnow()),
        )
        return {"id": item_id, "media": media, "modalities": modalities, "style_profile_allowed": False, "note": note}

    def clean_cache(self, project_id: str) -> int:
        cache = self.project_dir(project_id) / "cache"
        assert_under(cache, self.project_dir(project_id))
        removed = 0
        if not cache.exists():
            return 0
        for path in cache.rglob("*"):
            if path.is_file():
                assert_under(path, cache)
                path.unlink()
                removed += 1
        return removed

    def media_path(self, media_id: str) -> Path:
        row = self._require_media(media_id)
        return Path(row["path"])

    def ensure_poster(self, media_id: str) -> Path | None:
        row = self._require_media(media_id)
        dest = self.project_dir(row["project_id"]) / "posters" / f"{media_id}.jpg"
        if dest.is_file() and dest.stat().st_size > 0:
            return dest
        probe = json.loads(row["probe_json"])
        if not probe.get("video_codec"):
            return None
        if media_mod.extract_poster(Path(row["path"]), dest):
            return dest
        return None

    def render_path(self, render_id: str) -> Path:
        row = self.db.one("SELECT path FROM renders WHERE id=?", (render_id,))
        if not row:
            raise ValueError("render not found")
        return Path(row["path"])

    def retry_job(self, job_id: str) -> dict:
        job = self.jobs.get(job_id)
        if job["status"] not in {"interrupted", "failed", "cancelled"}:
            raise ValueError("job cannot be retried")
        payload = job["payload"] or {}
        kind = job["kind"]

        def fn(progress, cancel):
            if kind == "analyze":
                return self.analyze(payload["project_id"], payload["media_id"], payload["quality"], progress, cancel)
            if kind == "edit":
                return self.edit(payload["project_id"], payload.get("instruction") or "", payload.get("profile_id"), payload["quality"], progress, cancel, dead_air_factor=float(payload.get("dead_air_factor") or 1))
            if kind == "render" and payload.get("clip_id"):
                return self.render_clip(payload["clip_id"], payload["preset"], progress, cancel, allow_hdr=bool(payload.get("allow_hdr")))
            if kind == "render":
                return self.render(payload["project_id"], payload["preset"], progress, cancel, allow_hdr=bool(payload.get("allow_hdr")))
            if kind == "chat":
                return self.chat(payload["project_id"], payload["message"], payload["quality"], payload.get("profile_id"), progress, cancel, clip_id=payload.get("clip_id"))
            if kind == "discover":
                return self.discover_clips(
                    payload["project_id"],
                    int(payload.get("count") or 3),
                    payload.get("instruction") or "",
                    payload.get("profile_id"),
                    payload["quality"],
                    payload.get("platform_id") or "youtube-shorts",
                    bool(payload.get("allow_long")),
                    bool(payload.get("allow_upscale")),
                    progress,
                    cancel,
                )
            if kind == "render_clips":
                return self.render_clips(payload["project_id"], payload.get("clip_ids") or [], payload.get("preset") or "preview", progress, cancel)
            raise ValueError(f"cannot retry {kind}")

        new_id_value = self.jobs.submit(kind, job["project_id"], payload, fn)
        return self.jobs.get(new_id_value)

    def find_profile(self, query: str) -> dict | None:
        query = query.lower()
        best = None
        best_score = 0
        for row in self.db.query("SELECT * FROM profiles"):
            name = row["name"].lower()
            score = 0
            if query in name:
                score = len(query)
            for word in name.split():
                if len(word) > 4 and word in query:
                    score = max(score, len(word))
            if score > best_score:
                best = self._profile_public(row)
                best_score = score
        return best

    def project_dir(self, project_id: str) -> Path:
        path = self.data_dir / "projects" / project_id
        path.mkdir(parents=True, exist_ok=True)
        (path / "cache").mkdir(exist_ok=True)
        (path / "exports").mkdir(exist_ok=True)
        return path

    def audit(self, event: str, detail: dict) -> None:
        try:
            line = json.dumps({"t": utcnow(), "event": event, "detail": detail})
            with (self.data_dir / "audit.log").open("a", encoding="utf-8") as handle:
                handle.write(line + "\n")
        except OSError:
            return

    def _describe(self, path: Path, document: dict, model: str, num_ctx: int) -> dict:
        times = list(document.get("cuts_ms") or [])[:4]
        if not times:
            step = max(1, int(document["duration_ms"] // 4)) if document["duration_ms"] else 0
            times = [step * index for index in range(min(4, 3))] or [0]
        frames = analysis_mod.extract_frames(path, times, self.data_dir / "frames" / new_id())
        if not frames:
            return {"available": False, "method": model, "notes": [], "error": "no frames could be extracted"}
        images = [base64.b64encode(frame.read_bytes()).decode("ascii") for frame in frames]
        try:
            data = self.ollama.chat(
                model,
                [{"role": "system", "content": VISION_SYSTEM}, {"role": "user", "content": f"Frame times in milliseconds: {times}", "images": images}],
                num_ctx=min(num_ctx, 8192),
            )
            parsed = parse_json_content(data)
            notes = parsed.get("notes") if isinstance(parsed.get("notes"), list) else []
            return {"available": True, "method": model, "input": "still-frames", "notes": notes, "error": None}
        except Exception as exc:
            return {"available": False, "method": model, "input": "still-frames", "notes": [], "error": str(exc)}

    def _import_file(self, project_id: str, path: Path, kind: str | None) -> dict:
        file = resolve_file(str(path))
        probe = media_mod.probe_file(file)
        detected = kind or media_mod.classify_media(file, probe)
        media_id = new_id()
        proxy_path = None
        proxy_mapping = None
        if detected in {"footage", "reference"} and media_mod.needs_proxy(probe["duration_ms"], probe.get("height")):
            dest = self.project_dir(project_id) / "proxies" / f"{media_id}.mp4"
            proxy = media_mod.make_proxy(file, dest)
            proxy_path = proxy["path"]
            proxy_mapping = proxy["mapping"]
        self.db.exec(
            """INSERT INTO media
               (id, project_id, path, kind, name, probe_json, fingerprint, proxy_path, proxy_mapping, created_at)
               VALUES (?,?,?,?,?,?,?,?,?,?)""",
            (media_id, project_id, str(file), detected, file.name, json.dumps(probe), media_mod.fingerprint(file), proxy_path, proxy_mapping, utcnow()),
        )
        return self._media_row(self._require_media(media_id))

    def platforms(self) -> list[dict]:
        return list_presets()

    def discover_clips(
        self,
        project_id: str,
        count: int,
        instruction: str,
        profile_id: str | None,
        quality: str,
        platform_id: str,
        allow_long: bool,
        allow_upscale: bool,
        progress,
        cancel,
        allow_asr: bool = True,
        allow_vision: bool = True,
    ) -> dict:
        self._check_quality(quality)
        count = max(1, min(30, int(count)))
        media = self._primary_footage(project_id)
        profile = self._profile_body(profile_id or self._settings(project_id).get("profile_id") or "starter-shorts")
        form = profile.get("form") or "long"
        notes = []
        if form != "short" and not allow_long:
            raise ValueError("This profile is long-form. Splice will not apply it to short-form clips unless you explicitly allow it.")
        if form != "short" and allow_long:
            notes.append("The long-form pattern was applied because you allowed it. It is not the default for clips.")
        progress(0.15, "Using the saved footage analysis" if self.analysis_for(media["id"]) else "Measuring the recording")
        document = self.analyze(project_id, media["id"], quality, progress, cancel, allow_asr=allow_asr, allow_vision=allow_vision)
        frame = fit_frame(
            int(media["probe"].get("width") or 0),
            int(media["probe"].get("height") or 0),
            int(media["probe"].get("fps_num") or 25),
            int(media["probe"].get("fps_den") or 1),
            platform_id,
            allow_upscale=allow_upscale,
        )
        rejected = []
        for pref in learning.relevant_preferences(self.db, project_id, profile["id"], "short"):
            if pref.get("key") == "rejected_range" and isinstance(pref.get("value"), dict):
                rejected.append(pref["value"])
        windows = propose_windows(document, profile, count, frame["target_ms"], frame["max_ms"], rejected)
        if len(windows) < count:
            notes.append(f"{len(windows)} distinct windows were measured. Fewer than {count} were available without repeating the same moment.")
        routing = models_for(quality, self.ollama.tags() if quality != "fast" else [])
        models_used = {"director": None, "reviewer": None, "reviewer_is_fallback": routing["reviewer_fallback"]}
        if quality == "fast":
            notes.append("Fast mode ranks measured windows only. Titles were left empty. No language model was called.")
        elif routing["director"] and windows:
            progress(0.75, f"Asking {routing['director']} to accept or reject the measured windows")
            _raise_if_cancelled(cancel)
            try:
                proposal = parse_json_content(self.ollama.chat(routing["director"], review_messages(windows, instruction), num_ctx=routing["num_ctx"]))
                self.ollama.unload(routing["director"])
                windows, model_notes = apply_model_decisions(windows, proposal, routing["director"])
                notes.extend(model_notes)
                models_used["director"] = routing["director"]
                if routing["reviewer"]:
                    progress(0.85, f"Reviewing windows with {routing['reviewer']}")
                    review = parse_json_content(self.ollama.chat(routing["reviewer"], review_messages(windows, instruction), num_ctx=min(routing["num_ctx"], 8192)))
                    self.ollama.unload(routing["reviewer"])
                    windows, review_notes = apply_model_decisions(windows, review, routing["reviewer"])
                    notes.extend(review_notes)
                    models_used["reviewer"] = routing["reviewer"]
            except Exception as exc:
                notes.append(f"The model pass failed: {exc}. Measured windows were kept.")
                self.ollama.unload(routing["director"])
        if quality == "fast":
            for window in windows:
                window["title"] = None
                window["description"] = None
                window["hashtags"] = []
        self._clear_candidate_clips(project_id)
        created = []
        for window in windows:
            created.append(self._store_clip(project_id, media, document, profile, window, frame, instruction))
        progress(1, f"{len(created)} clips ready")
        self.audit("clips.discover", {"project_id": project_id, "count": len(created), "quality": quality})
        return {"clips": created, "notes": notes, "models": models_used, "frame": frame}

    def list_clips(self, project_id: str) -> list[dict]:
        rows = self.db.query("SELECT * FROM clips WHERE project_id=? ORDER BY rank, created_at", (project_id,))
        return [self._clip_public(row) for row in rows]

    def approve_clip(self, clip_id: str, save_to_profile: bool) -> dict:
        clip = self._require_clip(clip_id)
        row = self.db.one("SELECT document_json, ai_snapshot_json FROM timelines WHERE id=?", (clip["timeline_id"],))
        if not row or not row["ai_snapshot_json"]:
            raise ValueError("there is no AI edit to compare")
        profile_id = self._settings(clip["project_id"]).get("clip_profile_id") or self._settings(clip["project_id"]).get("profile_id")
        profile = self._profile_body(profile_id) if profile_id else {"form": "long", "id": None}
        result = record_approval(
            self.db,
            clip["project_id"],
            profile.get("id"),
            json.loads(row["ai_snapshot_json"]),
            json.loads(row["document_json"]),
            save_to_profile,
            form="short",
            profile_form=profile.get("form") or "long",
        )
        self.db.exec("UPDATE clips SET status='approved', updated_at=? WHERE id=?", (utcnow(), clip_id))
        self.audit("clips.approve", {"clip_id": clip_id, "profile_changed": result["profile_changed"]})
        return result

    def reject_clip(self, clip_id: str, reason: str) -> dict:
        clip = self._require_clip(clip_id)
        result = record_rejection(self.db, clip["project_id"], int(clip["start_ms"]), int(clip["end_ms"]), reason or "Rejected.")
        self.db.exec("UPDATE clips SET status='rejected', updated_at=? WHERE id=?", (utcnow(), clip_id))
        self.audit("clips.reject", {"clip_id": clip_id})
        return result

    def regenerate_clip(self, clip_id: str, instruction: str = "") -> dict:
        clip = self._require_clip(clip_id)
        media = self._media_row(self._require_media(clip["media_id"]))
        analysis = self.analysis_for(media["id"])
        if not analysis:
            raise ValueError("analyze the recording before regenerating a clip")
        profile_id = self._settings(clip["project_id"]).get("clip_profile_id") or "starter-shorts"
        profile = self._profile_body(profile_id)
        evidence = json.loads(clip["evidence_json"])
        frame = evidence.get("frame") or fit_frame(
            int(media["probe"].get("width") or 0),
            int(media["probe"].get("height") or 0),
            int(media["probe"].get("fps_num") or 25),
            int(media["probe"].get("fps_den") or 1),
            clip["platform_id"],
        )
        window = {
            "start_ms": int(clip["start_ms"]),
            "end_ms": int(clip["end_ms"]),
            "reason": evidence.get("reason") or "Regenerated from the same measured range.",
            "evidence": evidence.get("evidence") or [],
            "confidence": evidence.get("confidence") or 0.5,
            "model": "deterministic",
            "score": evidence.get("score") or 0,
            "title": None,
            "description": None,
            "hashtags": [],
        }
        timeline = self._clip_timeline(media, analysis, profile, window, frame, instruction)
        self._save_timeline(clip["project_id"], timeline, snapshot=True, role="clip", timeline_id=clip["timeline_id"])
        self.db.exec("UPDATE clips SET status='candidate', updated_at=? WHERE id=?", (utcnow(), clip_id))
        return self._clip_public(self._require_clip(clip_id))

    def update_clip_crop(self, clip_id: str, keyframes: list[dict], layout: str, webcam: dict | None) -> dict:
        if layout not in {"full", "stack"}:
            raise ValueError("layout must be full or stack")
        clip = self._require_clip(clip_id)
        if layout == "stack" and not webcam:
            raise ValueError("A stacked layout needs a marked rectangle or a webcam file.")
        cleaned = []
        for item in keyframes or [{"at_ms": 0, "cx": 0.5, "cy": 0.5}]:
            cleaned.append(
                {
                    "at_ms": int(item.get("at_ms") or 0),
                    "cx": max(0.0, min(1.0, float(item.get("cx", 0.5)))),
                    "cy": max(0.0, min(1.0, float(item.get("cy", 0.5)))),
                }
            )
        if webcam and webcam.get("media_id"):
            media = self._require_media(webcam["media_id"])
            if media["project_id"] != clip["project_id"]:
                raise ValueError("webcam file is not in this project")
        document = self._timeline_document(clip["timeline_id"])
        self._push_undo(clip["project_id"], document, clip["timeline_id"])
        document["sequence"]["layout"] = layout
        document["sequence"]["keyframes"] = cleaned
        document["sequence"]["webcam"] = webcam
        document["sequence"]["crop_mode"] = "keyframes"
        if webcam and webcam.get("suggested"):
            document["sequence"]["focal_source"] = "model-interpretation"
        self._save_timeline(clip["project_id"], document, snapshot=False, role="clip", timeline_id=clip["timeline_id"])
        return self._clip_public(self._require_clip(clip_id))

    def render_clip(self, clip_id: str, preset: str, progress, cancel, allow_hdr: bool = False) -> dict:
        clip = self._require_clip(clip_id)
        timeline = self._timeline_document(clip["timeline_id"])
        progress(0.2, "Encoding the clip")
        _raise_if_cancelled(cancel)
        result = self._render_document(clip["project_id"], timeline, preset, allow_hdr, label=f"clip {clip['rank']}")
        self.db.exec("UPDATE clips SET render_id=?, updated_at=? WHERE id=?", (result["id"], utcnow(), clip_id))
        result["clip_id"] = clip_id
        return result

    def render_clips(self, project_id: str, clip_ids: list[str], preset: str, progress, cancel) -> dict:
        if not clip_ids:
            clip_ids = [row["id"] for row in self.db.query("SELECT id FROM clips WHERE project_id=? AND status!='rejected' ORDER BY rank", (project_id,))]
        results = []
        for index, clip_id in enumerate(clip_ids):
            progress(index / max(1, len(clip_ids)), f"Rendering clip {index + 1} of {len(clip_ids)}")
            results.append(self.render_clip(clip_id, preset, progress, cancel))
        progress(1, "Batch render finished")
        return {"renders": results}

    def import_performance(self, text: str, project_id: str | None, source: str) -> dict:
        columns, rows = _parse_performance(text)
        if not rows:
            raise ValueError("the file has no rows")
        note = "These are the columns present in the imported file. Correlation is not causation. Splice did not fetch an account and will not publish."
        item_id = new_id()
        self.db.exec(
            """INSERT INTO performance_notes
               (id, project_id, source, columns_json, rows_json, note, created_at)
               VALUES (?,?,?,?,?,?,?)""",
            (item_id, project_id, source or "manual", json.dumps(columns), json.dumps(rows), note, utcnow()),
        )
        return {"id": item_id, "columns": columns, "rows": rows, "note": note, "count": len(rows)}

    def list_events(self, project_id: str) -> list[dict]:
        self._require_project(project_id)
        rows = self.db.query("SELECT * FROM events WHERE project_id=? ORDER BY start_ms", (project_id,))
        for row in rows:
            row["evidence"] = json.loads(row["evidence_json"])
        return rows

    def _store_clip(self, project_id: str, media: dict, analysis: dict, profile: dict, window: dict, frame: dict, instruction: str) -> dict:
        timeline = self._clip_timeline(media, analysis, profile, window, frame, instruction)
        timeline_id = self._save_timeline(project_id, timeline, snapshot=True, role="clip", timeline_id=new_id())
        clip_id = new_id()
        evidence = {
            "reason": window["reason"],
            "evidence": window["evidence"],
            "confidence": window["confidence"],
            "score": window["score"],
            "model": window["model"],
            "frame": frame,
            "notes": timeline and [],
        }
        metadata = {
            "description": window.get("description"),
            "hashtags": window.get("hashtags") or [],
            "hooks": [],
        }
        now = utcnow()
        self.db.exec(
            """INSERT INTO clips
               (id, project_id, timeline_id, media_id, start_ms, end_ms, rank, status, platform_id, evidence_json, title, metadata_json, render_id, created_at, updated_at)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?,NULL,?,?)""",
            (
                clip_id,
                project_id,
                timeline_id,
                media["id"],
                int(window["start_ms"]),
                int(window["end_ms"]),
                int(window.get("rank") or 1),
                "candidate",
                frame["platform_id"],
                json.dumps(evidence),
                window.get("title"),
                json.dumps(metadata),
                now,
                now,
            ),
        )
        return self._clip_public(self._require_clip(clip_id))

    def _clip_timeline(self, media: dict, analysis: dict, profile: dict, window: dict, frame: dict, instruction: str) -> dict:
        prefs = learning.relevant_preferences(self.db, media["project_id"], profile.get("id"), "short")
        sliced = slice_analysis(analysis, int(window["start_ms"]), int(window["end_ms"]))
        decision = plan_edit(sliced, profile, instruction=instruction, preferences=prefs, model=window.get("model") or "deterministic")
        decision = offset_decision(decision, int(window["start_ms"]))
        timeline = build_timeline(media, decision)
        timeline["sequence"] = {
            "aspect": frame["aspect"],
            "width": frame["width"],
            "height": frame["height"],
            "crop_mode": "keyframes",
            "layout": "full",
            "keyframes": [{"at_ms": 0, "cx": 0.5, "cy": 0.5}],
            "webcam": None,
            "platform_id": frame["platform_id"],
            "upscale": bool(frame.get("upscale")),
            "note": frame.get("note"),
        }
        timeline["fps_num"] = int(frame["fps_num"])
        timeline["fps_den"] = int(frame["fps_den"])
        return timeline

    def _clear_candidate_clips(self, project_id: str) -> None:
        rows = self.db.query("SELECT id, timeline_id FROM clips WHERE project_id=? AND status='candidate'", (project_id,))
        for row in rows:
            self.db.exec("DELETE FROM timelines WHERE id=?", (row["timeline_id"],))
            self.db.exec("DELETE FROM clips WHERE id=?", (row["id"],))

    def _render_document(self, project_id: str, timeline: dict, preset: str, allow_hdr: bool, label: str) -> dict:
        if preset not in {"preview", "final", "hevc", "prores"}:
            raise ValueError("unknown render preset")
        lookup = {}
        for row in self.db.query("SELECT * FROM media WHERE project_id=?", (project_id,)):
            item = self._media_row(row)
            lookup[item["id"]] = item
        exports = self.project_dir(project_id) / "exports"
        dest = exports / f"{preset}-{new_id()[:8]}.mp4"
        result = render_mod.render_timeline(timeline, lookup, dest, self.project_dir(project_id) / "cache", preset=preset, allow_hdr=allow_hdr, font_dirs=[self.data_dir / "fonts"], profile=self._render_profile_ref(project_id))
        render_id = new_id()
        self.db.exec(
            "INSERT INTO renders (id, project_id, path, preset, label, probe_json, warnings_json, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (render_id, project_id, result["path"], preset, label, json.dumps(result["probe"]), json.dumps(result["warnings"]), utcnow()),
        )
        result["id"] = render_id
        return result

    def _target_timeline(self, project_id: str, clip_id: str | None) -> tuple[dict, str | None]:
        if not clip_id:
            return self._require_timeline(project_id), None
        clip = self._require_clip(clip_id)
        if clip["project_id"] != project_id:
            raise ValueError("clip is not in this project")
        return self._timeline_document(clip["timeline_id"]), clip["timeline_id"]

    def _timeline_document(self, timeline_id: str) -> dict:
        row = self.db.one("SELECT document_json FROM timelines WHERE id=?", (timeline_id,))
        if not row:
            raise ValueError("timeline not found")
        return json.loads(row["document_json"])

    def _clip_public(self, row: dict) -> dict:
        evidence = json.loads(row["evidence_json"])
        metadata = json.loads(row["metadata_json"]) if row.get("metadata_json") else {}
        timeline = None
        stored = self.db.one("SELECT document_json FROM timelines WHERE id=?", (row["timeline_id"],))
        if stored:
            timeline = json.loads(stored["document_json"])
        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "timeline_id": row["timeline_id"],
            "media_id": row["media_id"],
            "start_ms": row["start_ms"],
            "end_ms": row["end_ms"],
            "rank": row["rank"],
            "status": row["status"],
            "platform_id": row["platform_id"],
            "title": row["title"],
            "evidence": evidence,
            "metadata": metadata,
            "render_id": row["render_id"],
            "timeline": timeline,
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _require_clip(self, clip_id: str) -> dict:
        row = self.db.one("SELECT * FROM clips WHERE id=?", (clip_id,))
        if not row:
            raise ValueError("clip not found")
        return row

    def _replace_timeline(self, project_id: str, document: dict, snapshot: bool) -> None:
        existing = self.timeline(project_id)
        if existing:
            self._push_undo(project_id, existing)
        self._save_timeline(project_id, document, snapshot=snapshot)

    def _save_timeline(self, project_id: str, document: dict, snapshot: bool, role: str = "studio", timeline_id: str | None = None) -> str:
        if timeline_id:
            current = self.db.one("SELECT id, ai_snapshot_json FROM timelines WHERE id=?", (timeline_id,))
        else:
            current = self.db.one("SELECT id, ai_snapshot_json FROM timelines WHERE project_id=? AND role='studio'", (project_id,))
            timeline_id = current["id"] if current else new_id()
        snapshot_json = json.dumps(document) if snapshot or not current else current["ai_snapshot_json"]
        payload = json.dumps(document)
        if current:
            self.db.exec(
                "UPDATE timelines SET document_json=?, ai_snapshot_json=?, updated_at=? WHERE id=?",
                (payload, snapshot_json, utcnow(), current["id"]),
            )
            return current["id"]
        self.db.exec(
            "INSERT INTO timelines (id, project_id, role, document_json, ai_snapshot_json, updated_at) VALUES (?,?,?,?,?,?)",
            (timeline_id, project_id, role, payload, snapshot_json, utcnow()),
        )
        return timeline_id

    def _push_undo(self, project_id: str, document: dict, timeline_id: str | None = None) -> None:
        self.db.exec(
            "INSERT INTO undo_stack (project_id, timeline_id, document_json, created_at) VALUES (?,?,?,?)",
            (project_id, timeline_id, json.dumps(document), utcnow()),
        )
        if timeline_id:
            self.db.exec("DELETE FROM redo_stack WHERE timeline_id=?", (timeline_id,))
        else:
            self.db.exec("DELETE FROM redo_stack WHERE project_id=? AND timeline_id IS NULL", (project_id,))

    def _insert_profile(self, name: str, body: dict, reason: str) -> dict:
        profile_id = new_id()
        body["name"] = name
        self._write_profile(profile_id, name, 1, body, reason, insert=True)
        return self.get_profile(profile_id)

    def _write_profile(self, profile_id: str, name: str, version: int, document: dict, reason: str, insert: bool = False) -> None:
        payload = json.dumps(document)
        now = utcnow()
        if insert:
            self.db.exec(
                "INSERT INTO profiles (id, name, current_version, document_json, updated_at) VALUES (?,?,?,?,?)",
                (profile_id, name, version, payload, now),
            )
        else:
            self.db.exec(
                "UPDATE profiles SET name=?, current_version=?, document_json=?, updated_at=? WHERE id=?",
                (name, version, payload, now, profile_id),
            )
        self.db.exec(
            "INSERT INTO profile_versions (profile_id, version, document_json, reason, created_at) VALUES (?,?,?,?,?)",
            (profile_id, version, payload, reason, now),
        )

    def _render_profile_ref(self, project_id: str) -> dict | None:
        """The profile a render should credit in its edit map: the
        project's configured profile, as {id, name}. None when the
        project has none configured or it cannot be loaded — the
        sidecar then honestly records no profile."""
        profile_id = self._settings(project_id).get("profile_id")
        if not profile_id:
            return None
        try:
            body = self._profile_body(profile_id)
        except Exception:
            return {"id": profile_id, "name": None}
        return {"id": body.get("id") or profile_id, "name": body.get("name")}

    def _profile_body(self, profile_id: str) -> dict:
        row = self._require_profile(profile_id)
        document = json.loads(row["document_json"])
        document["id"] = row["id"]
        document["name"] = row["name"]
        document["version"] = row["current_version"]
        return document

    def _primary_footage(self, project_id: str) -> dict:
        rows = self.db.query("SELECT * FROM media WHERE project_id=? ORDER BY created_at", (project_id,))
        videos = [row for row in rows if json.loads(row["probe_json"]).get("video_codec")]
        preferred = [row for row in videos if row["kind"] == "footage"] or videos
        if not preferred:
            raise ValueError("import a video before editing")
        return self._media_row(preferred[0])

    def _require_timeline(self, project_id: str) -> dict:
        document = self.timeline(project_id)
        if not document:
            raise ValueError("there is no timeline yet")
        return document

    def _require_project(self, project_id: str) -> dict:
        row = self.db.one("SELECT * FROM projects WHERE id=?", (project_id,))
        if not row:
            raise ValueError("project not found")
        return row

    def _require_media(self, media_id: str) -> dict:
        row = self.db.one("SELECT * FROM media WHERE id=?", (media_id,))
        if not row:
            raise ValueError("media not found")
        return row

    def _require_profile(self, profile_id: str) -> dict:
        row = self.db.one("SELECT * FROM profiles WHERE id=?", (profile_id,))
        if not row:
            raise ValueError("profile not found")
        return row

    def _settings(self, project_id: str) -> dict:
        return json.loads(self._require_project(project_id)["settings_json"])

    def _write_settings(self, project_id: str, settings: dict) -> None:
        self.db.exec("UPDATE projects SET settings_json=?, updated_at=? WHERE id=?", (json.dumps(settings), utcnow(), project_id))

    def _project_row(self, row: dict) -> dict:
        return {
            "id": row["id"],
            "name": row["name"],
            "game_name": row["game_name"],
            "settings": json.loads(row["settings_json"]),
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    def _media_row(self, row: dict) -> dict:
        return {
            "id": row["id"],
            "project_id": row["project_id"],
            "path": row["path"],
            "kind": row["kind"],
            "name": row["name"],
            "probe": json.loads(row["probe_json"]),
            "fingerprint": row["fingerprint"],
            "proxy_path": row["proxy_path"],
            "proxy_mapping": row["proxy_mapping"],
            "created_at": row["created_at"],
        }

    def _profile_public(self, row: dict) -> dict:
        document = normalize_profile_document(json.loads(row["document_json"]))
        document["id"] = row["id"]
        document["name"] = row["name"]
        document["version"] = row["current_version"]
        document["updated_at"] = row["updated_at"]
        return document

    def _check_quality(self, quality: str) -> None:
        if quality not in QUALITY:
            raise ValueError("quality must be fast, professional, or maximum")


def ensure_profile_forms(db: DB) -> None:
    for row in db.query("SELECT id, document_json FROM profiles"):
        document = json.loads(row["document_json"])
        if document.get("form") in {"short", "long"}:
            continue
        document["form"] = "short" if row["id"] == "starter-shorts" else "long"
        db.exec("UPDATE profiles SET document_json=? WHERE id=?", (json.dumps(document), row["id"]))


def _parse_performance(text: str) -> tuple[list[str], list[dict]]:
    import csv
    from io import StringIO

    stripped = text.strip()
    if not stripped:
        return [], []
    if stripped[0] in "[{":
        data = json.loads(stripped)
        if isinstance(data, dict):
            data = data.get("rows") or [data]
        columns: list[str] = []
        rows = []
        for item in data:
            if not isinstance(item, dict):
                continue
            for key in item:
                if key not in columns:
                    columns.append(str(key))
            rows.append({str(key): value for key, value in item.items()})
        return columns, rows
    reader = csv.DictReader(StringIO(stripped))
    rows = [{key: value for key, value in row.items() if key} for row in reader]
    return [name for name in (reader.fieldnames or []) if name], rows


def seed_starters(db: DB) -> None:
    if db.one("SELECT value FROM meta WHERE key='starters_seeded'"):
        return
    for profile_id, name, body in starters():
        now = utcnow()
        payload = json.dumps(body)
        db.exec(
            "INSERT INTO profiles (id, name, current_version, document_json, updated_at) VALUES (?,?,?,?,?)",
            (profile_id, name, 1, payload, now),
        )
        db.exec(
            "INSERT INTO profile_versions (profile_id, version, document_json, reason, created_at) VALUES (?,?,?,?,?)",
            (profile_id, 1, payload, "starter", now),
        )
    db.exec("INSERT INTO meta (key, value) VALUES ('starters_seeded', '1')")


def _raise_if_cancelled(cancel) -> None:
    if cancel is not None and cancel.is_set():
        raise Cancelled()


def _silero_available() -> bool:
    try:
        from splice import vad as vad_mod

        return vad_mod.vad_available()
    except Exception:
        return False


def _whisper_installed() -> bool:
    import importlib.util

    try:
        return importlib.util.find_spec("mlx_whisper") is not None
    except ValueError:
        return False


def _python_version() -> str:
    import sys

    return sys.version.split()[0]
