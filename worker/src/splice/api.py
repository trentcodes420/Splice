from __future__ import annotations

import mimetypes
from pathlib import Path

from fastapi import Depends, FastAPI, Header, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field

from splice.db import DB
from splice.services import Library


class ProjectIn(BaseModel):
    name: str
    game_name: str | None = None


class ProjectPatch(BaseModel):
    name: str | None = None
    game_name: str | None = None
    settings: dict | None = None


class ImportIn(BaseModel):
    paths: list[str]
    kind: str | None = None


class FontImportIn(BaseModel):
    paths: list[str]


class RelinkIn(BaseModel):
    path: str


class QualityIn(BaseModel):
    quality: str = "fast"
    media_id: str | None = None


class EditIn(BaseModel):
    instruction: str = ""
    profile_id: str | None = None
    quality: str = "fast"
    dead_air_factor: float = 1


class ChatIn(BaseModel):
    message: str
    quality: str = "fast"
    profile_id: str | None = None
    clip_id: str | None = None


class DiscoverIn(BaseModel):
    count: int = 3
    instruction: str = ""
    profile_id: str | None = None
    quality: str = "fast"
    platform_id: str = "youtube-shorts"
    allow_long: bool = False
    allow_upscale: bool = False


class ClipCropIn(BaseModel):
    keyframes: list[dict] = Field(default_factory=list)
    layout: str = "full"
    webcam: dict | None = None


class ClipRejectIn(BaseModel):
    reason: str = ""


class ClipRenderIn(BaseModel):
    preset: str = "preview"
    clip_ids: list[str] = Field(default_factory=list)


class PerformanceIn(BaseModel):
    text: str
    project_id: str | None = None
    source: str = "manual"


class OperationIn(BaseModel):
    type: str
    start_ms: int = 0
    end_ms: int = 0
    params: dict = Field(default_factory=dict)
    reason: str | None = None


class RenderIn(BaseModel):
    preset: str = "preview"
    allow_hdr: bool = False


class ExportIn(BaseModel):
    format: str = "premiere-xml"


class ApproveIn(BaseModel):
    save_to_profile: bool = False


class ProfileFromMedia(BaseModel):
    name: str
    media_id: str


class ProfilePatch(BaseModel):
    patch: dict


class BlendIn(BaseModel):
    name: str
    items: list[dict]


class ReferenceUrlIn(BaseModel):
    url: str
    project_id: str | None = None


class ReferenceLocalIn(BaseModel):
    project_id: str
    path: str


class ReferenceAddIn(BaseModel):
    media_id: str
    weight: float = 1


class RollbackIn(BaseModel):
    version: int


def create_app(data_dir: Path, token: str, inline_jobs: bool = False) -> FastAPI:
    library = Library(DB(data_dir / "splice.sqlite"), data_dir, inline_jobs=inline_jobs)
    app = FastAPI(title="Splice")
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["http://localhost:1420", "http://127.0.0.1:1420", "tauri://localhost", "http://tauri.localhost"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    def authorize(
        authorization: str | None = Header(default=None),
        access_token: str | None = Query(default=None),
    ) -> Library:
        supplied = access_token
        if authorization and authorization.startswith("Bearer "):
            supplied = authorization.removeprefix("Bearer ").strip()
        if supplied != token:
            raise HTTPException(status_code=401, detail="unauthorized")
        return library

    @app.exception_handler(ValueError)
    async def bad_request(_request, exc: ValueError):
        from fastapi.responses import JSONResponse

        return JSONResponse(status_code=400, content={"error": str(exc)})

    @app.get("/health")
    def health(_: Library = Depends(authorize)):
        return library.health()

    @app.get("/models")
    def models(_: Library = Depends(authorize)):
        return library.models()

    @app.get("/fonts")
    def fonts(_: Library = Depends(authorize)):
        return library.fonts()

    @app.post("/fonts")
    def import_fonts(body: FontImportIn, lib: Library = Depends(authorize)):
        return lib.import_fonts(body.paths)

    @app.get("/fonts/registry")
    def font_registry(_: Library = Depends(authorize)):
        return library.font_registry()

    @app.get("/fonts/{font_id}/file")
    def font_file(font_id: str, lib: Library = Depends(authorize)):
        path = lib.font_file(font_id)
        return FileResponse(path, media_type=_mime(path), filename=path.name)

    @app.post("/projects")
    def create_project(body: ProjectIn, lib: Library = Depends(authorize)):
        return lib.create_project(body.name, body.game_name)

    @app.get("/projects")
    def list_projects(lib: Library = Depends(authorize)):
        return lib.list_projects()

    @app.get("/projects/{project_id}")
    def get_project(project_id: str, lib: Library = Depends(authorize)):
        return lib.get_project(project_id)

    @app.patch("/projects/{project_id}")
    def patch_project(project_id: str, body: ProjectPatch, lib: Library = Depends(authorize)):
        return lib.update_project(project_id, body.model_dump(exclude_none=True))

    @app.post("/projects/{project_id}/import")
    def import_media(project_id: str, body: ImportIn, lib: Library = Depends(authorize)):
        return lib.import_paths(project_id, body.paths, body.kind)

    @app.get("/projects/{project_id}/media")
    def list_media(project_id: str, lib: Library = Depends(authorize)):
        return lib.list_media(project_id)

    @app.post("/media/{media_id}/relink")
    def relink(media_id: str, body: RelinkIn, lib: Library = Depends(authorize)):
        return lib.relink(media_id, body.path)

    @app.post("/projects/{project_id}/analyze")
    def analyze(project_id: str, body: QualityIn, lib: Library = Depends(authorize)):
        media_id = body.media_id or lib._primary_footage(project_id)["id"]

        def fn(progress, cancel):
            return lib.analyze(project_id, media_id, body.quality, progress, cancel)

        return lib.jobs.get(lib.jobs.submit("analyze", project_id, {"project_id": project_id, "media_id": media_id, "quality": body.quality}, fn))

    @app.get("/media/{media_id}/analysis")
    def analysis(media_id: str, lib: Library = Depends(authorize)):
        document = lib.analysis_for(media_id)
        if not document:
            raise HTTPException(status_code=404, detail="not analyzed")
        document["events"] = lib.events_for(media_id)
        return document

    @app.post("/projects/{project_id}/edit")
    def edit(project_id: str, body: EditIn, lib: Library = Depends(authorize)):
        payload = {"project_id": project_id, **body.model_dump()}

        def fn(progress, cancel):
            return lib.edit(project_id, body.instruction, body.profile_id, body.quality, progress, cancel, dead_air_factor=body.dead_air_factor)

        return lib.jobs.get(lib.jobs.submit("edit", project_id, payload, fn))

    @app.post("/projects/{project_id}/chat")
    def chat(project_id: str, body: ChatIn, lib: Library = Depends(authorize)):
        payload = {"project_id": project_id, **body.model_dump()}

        def fn(progress, cancel):
            return lib.chat(project_id, body.message, body.quality, body.profile_id, progress, cancel, clip_id=body.clip_id)

        return lib.jobs.get(lib.jobs.submit("chat", project_id, payload, fn))

    @app.get("/projects/{project_id}/timeline")
    def timeline(project_id: str, lib: Library = Depends(authorize)):
        return lib.timeline(project_id)

    @app.post("/projects/{project_id}/operations")
    def operate(project_id: str, body: OperationIn, lib: Library = Depends(authorize)):
        return lib.apply_user_operation(project_id, body.model_dump())

    @app.post("/projects/{project_id}/undo")
    def undo(project_id: str, lib: Library = Depends(authorize)):
        return lib.undo(project_id)

    @app.post("/projects/{project_id}/redo")
    def redo(project_id: str, lib: Library = Depends(authorize)):
        return lib.redo(project_id)

    @app.post("/projects/{project_id}/render")
    def render(project_id: str, body: RenderIn, lib: Library = Depends(authorize)):
        payload = {"project_id": project_id, "preset": body.preset, "allow_hdr": body.allow_hdr}

        def fn(progress, cancel):
            return lib.render(project_id, body.preset, progress, cancel, allow_hdr=body.allow_hdr)

        return lib.jobs.get(lib.jobs.submit("render", project_id, payload, fn))

    @app.get("/projects/{project_id}/renders")
    def renders(project_id: str, lib: Library = Depends(authorize)):
        return lib.list_renders(project_id)

    @app.post("/projects/{project_id}/export")
    def export(project_id: str, body: ExportIn, lib: Library = Depends(authorize)):
        return lib.export_timeline(project_id, body.format)

    @app.post("/projects/{project_id}/approve")
    def approve(project_id: str, body: ApproveIn, lib: Library = Depends(authorize)):
        return lib.approve(project_id, body.save_to_profile)

    @app.get("/platforms")
    def platforms(lib: Library = Depends(authorize)):
        return lib.platforms()

    @app.post("/projects/{project_id}/clips")
    def discover(project_id: str, body: DiscoverIn, lib: Library = Depends(authorize)):
        payload = {"project_id": project_id, **body.model_dump()}

        def fn(progress, cancel):
            return lib.discover_clips(
                project_id,
                body.count,
                body.instruction,
                body.profile_id,
                body.quality,
                body.platform_id,
                body.allow_long,
                body.allow_upscale,
                progress,
                cancel,
            )

        return lib.jobs.get(lib.jobs.submit("discover", project_id, payload, fn))

    @app.get("/projects/{project_id}/clips")
    def clips(project_id: str, lib: Library = Depends(authorize)):
        return lib.list_clips(project_id)

    @app.post("/clips/{clip_id}/approve")
    def approve_clip(clip_id: str, body: ApproveIn, lib: Library = Depends(authorize)):
        return lib.approve_clip(clip_id, body.save_to_profile)

    @app.post("/clips/{clip_id}/reject")
    def reject_clip(clip_id: str, body: ClipRejectIn, lib: Library = Depends(authorize)):
        return lib.reject_clip(clip_id, body.reason)

    @app.post("/clips/{clip_id}/regenerate")
    def regenerate_clip(clip_id: str, lib: Library = Depends(authorize)):
        return lib.regenerate_clip(clip_id)

    @app.post("/clips/{clip_id}/crop")
    def crop_clip(clip_id: str, body: ClipCropIn, lib: Library = Depends(authorize)):
        return lib.update_clip_crop(clip_id, body.keyframes, body.layout, body.webcam)

    @app.post("/clips/{clip_id}/render")
    def render_clip(clip_id: str, body: RenderIn, lib: Library = Depends(authorize)):
        def fn(progress, cancel):
            return lib.render_clip(clip_id, body.preset, progress, cancel, allow_hdr=body.allow_hdr)

        clip = lib._require_clip(clip_id)
        return lib.jobs.get(lib.jobs.submit("render", clip["project_id"], {"project_id": clip["project_id"], "preset": body.preset, "clip_id": clip_id}, fn))

    @app.post("/projects/{project_id}/clips/render")
    def render_many(project_id: str, body: ClipRenderIn, lib: Library = Depends(authorize)):
        payload = {"project_id": project_id, "clip_ids": body.clip_ids, "preset": body.preset}

        def fn(progress, cancel):
            return lib.render_clips(project_id, body.clip_ids, body.preset, progress, cancel)

        return lib.jobs.get(lib.jobs.submit("render_clips", project_id, payload, fn))

    @app.post("/clips/{clip_id}/undo")
    def undo_clip(clip_id: str, lib: Library = Depends(authorize)):
        clip = lib._require_clip(clip_id)
        return lib.undo(clip["project_id"], clip["timeline_id"])

    @app.post("/performance")
    def performance(body: PerformanceIn, lib: Library = Depends(authorize)):
        return lib.import_performance(body.text, body.project_id, body.source)

    @app.get("/projects/{project_id}/events")
    def events(project_id: str, lib: Library = Depends(authorize)):
        return lib.list_events(project_id)

    @app.get("/preferences")
    def preferences(project_id: str | None = None, profile_id: str | None = None, lib: Library = Depends(authorize)):
        return lib.list_preferences(project_id, profile_id)

    @app.delete("/preferences/{pref_id}")
    def delete_preference(pref_id: str, lib: Library = Depends(authorize)):
        lib.delete_preference(pref_id)
        return {"deleted": pref_id}

    @app.get("/profiles")
    def profiles(lib: Library = Depends(authorize)):
        return lib.list_profiles()

    @app.post("/profiles/from-media")
    def profile_from_media(body: ProfileFromMedia, lib: Library = Depends(authorize)):
        return lib.create_profile_from_media(body.name, body.media_id)

    @app.post("/profiles/blend")
    def blend(body: BlendIn, lib: Library = Depends(authorize)):
        return lib.blend(body.name, body.items)

    @app.post("/profiles/import")
    def import_profile(body: dict, lib: Library = Depends(authorize)):
        return lib.import_profile(body)

    @app.get("/profiles/{profile_id}")
    def profile(profile_id: str, lib: Library = Depends(authorize)):
        return lib.get_profile(profile_id)

    @app.patch("/profiles/{profile_id}")
    def patch_profile(profile_id: str, body: ProfilePatch, lib: Library = Depends(authorize)):
        return lib.update_profile(profile_id, body.patch)

    @app.post("/profiles/{profile_id}/duplicate")
    def duplicate(profile_id: str, lib: Library = Depends(authorize)):
        return lib.duplicate_profile(profile_id)

    @app.delete("/profiles/{profile_id}")
    def delete_profile(profile_id: str, lib: Library = Depends(authorize)):
        lib.delete_profile(profile_id)
        return {"deleted": profile_id}

    @app.get("/profiles/{profile_id}/versions")
    def versions(profile_id: str, lib: Library = Depends(authorize)):
        return lib.profile_versions(profile_id)

    @app.post("/profiles/{profile_id}/rollback")
    def rollback(profile_id: str, body: RollbackIn, lib: Library = Depends(authorize)):
        return lib.rollback_profile(profile_id, body.version)

    @app.post("/profiles/{profile_id}/references")
    def add_reference(profile_id: str, body: ReferenceAddIn, lib: Library = Depends(authorize)):
        return lib.add_reference_to_profile(profile_id, body.media_id, body.weight)

    @app.post("/references/url")
    def reference_url(body: ReferenceUrlIn, lib: Library = Depends(authorize)):
        return lib.reference_url(body.url, body.project_id)

    @app.post("/references/local")
    def reference_local(body: ReferenceLocalIn, lib: Library = Depends(authorize)):
        return lib.reference_local(body.project_id, body.path)

    @app.post("/projects/{project_id}/cache/clean")
    def clean_cache(project_id: str, lib: Library = Depends(authorize)):
        return {"removed": lib.clean_cache(project_id)}

    @app.get("/jobs")
    def jobs(project_id: str | None = None, lib: Library = Depends(authorize)):
        return lib.jobs.list(project_id)

    @app.get("/jobs/{job_id}")
    def job(job_id: str, lib: Library = Depends(authorize)):
        try:
            return lib.jobs.get(job_id)
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    @app.post("/jobs/{job_id}/cancel")
    def cancel(job_id: str, lib: Library = Depends(authorize)):
        return lib.jobs.cancel(job_id)

    @app.post("/jobs/{job_id}/retry")
    def retry(job_id: str, lib: Library = Depends(authorize)):
        return lib.retry_job(job_id)

    @app.get("/media/{media_id}/file")
    def media_file(media_id: str, lib: Library = Depends(authorize)):
        path = lib.media_path(media_id)
        return FileResponse(path, media_type=_mime(path), filename=path.name)

    @app.get("/media/{media_id}/poster")
    def media_poster(media_id: str, lib: Library = Depends(authorize)):
        path = lib.ensure_poster(media_id)
        if path is None:
            raise HTTPException(status_code=404, detail="no poster")
        return FileResponse(path, media_type="image/jpeg", filename=path.name)

    @app.get("/renders/{render_id}/file")
    def render_file(render_id: str, lib: Library = Depends(authorize)):
        path = lib.render_path(render_id)
        return FileResponse(path, media_type=_mime(path), filename=path.name)

    return app


def _mime(path: Path) -> str:
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"
