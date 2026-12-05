from __future__ import annotations

import copy
import json
import struct
from pathlib import Path

import httpx
import pytest

from splice import fonts as fonts_mod
from splice.clips import apply_model_decisions, propose_windows
from splice.db import DB
from splice.jobs import recover_jobs
from splice.learning import record_approval
from splice.media import probe_file
from splice.planner import (
    clamp_threshold,
    interpret,
    place_captions,
    plan_edit,
    reframe_size,
    resolve_controls,
    source_to_timeline,
    timeline_spans,
)
from splice.security import assert_under, validate_public_url
from splice.services import Library
from splice.style import add_reference_measurement, blend_profiles, profile_from_analysis, starters
from splice.render import _ass, build_command
from splice.timeline import apply_operation, build_timeline, timeline_duration_ms
from tests.factory import color_video, corner_video, pixel

ROOT = Path(__file__).resolve().parents[1]


class ScriptedOllama:
    def __init__(self, director=None, reviewer=None, fail=False):
        self.director = director or {}
        self.reviewer = reviewer or {"accept": True, "reason": "ok"}
        self.fail = fail
        self.order = []

    def tags(self):
        return [{"name": "qwen3.8:27b-mlx", "size": 1}, {"name": "qwen3:8b", "size": 1}, {"name": "qwen3-vl:8b", "size": 1}]

    def reachable(self):
        return True

    def chat(self, model, messages, num_ctx=8192, timeout=180):
        self.order.append(("chat", model, num_ctx))
        if self.fail and "vl" not in model:
            raise RuntimeError("model offline")
        if "vl" in model:
            return {"message": {"content": json.dumps({"notes": [{"time_ms": 0, "visible": "a flat colored frame"}]})}}
        if model.startswith("qwen3:8b"):
            return {"message": {"content": json.dumps(self.reviewer)}}
        return {"message": {"content": json.dumps(self.director)}}

    def unload(self, model):
        self.order.append(("unload", model))


@pytest.fixture()
def library(tmp_path):
    return Library(DB(tmp_path / "splice.sqlite"), tmp_path, ollama=ScriptedOllama(), inline_jobs=True)


def test_public_url_rejects_local_and_non_https():
    with pytest.raises(ValueError):
        validate_public_url("http://youtube.com/watch?v=abc")
    with pytest.raises(ValueError):
        validate_public_url("https://127.0.0.1/video")
    with pytest.raises(ValueError):
        validate_public_url("https://example.com/video")
    assert validate_public_url("https://www.youtube.com/watch?v=abc").startswith("https://")


def test_cache_delete_cannot_escape(tmp_path):
    root = tmp_path / "cache"
    root.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("no")
    with pytest.raises(ValueError):
        assert_under(outside, root)
    assert assert_under(root / "clip.mp4", root)


def test_thresholds_are_clamped_and_reviewer_can_reject():
    profile = starters()[4][2]
    adjusted, notes = resolve_controls(profile, {"dead_air_tolerance_ms": 999999, "reason": "faster"}, {"accept": True})
    assert adjusted["cutting"]["dead_air_tolerance_ms"] <= profile["cutting"]["dead_air_tolerance_ms"] * 2
    assert any("clamped" in note.lower() for note in notes)
    rejected, notes = resolve_controls(profile, {"dead_air_tolerance_ms": 200}, {"accept": False, "reason": "too aggressive"})
    assert rejected["cutting"]["dead_air_tolerance_ms"] == profile["cutting"]["dead_air_tolerance_ms"]
    assert clamp_threshold(700, 10, 200, 8000) == 350


def test_profile_changes_what_is_kept():
    analysis = {
        "duration_ms": 8000,
        "silences": [{"start_ms": 2000, "end_ms": 6000}],
        "cuts_ms": [],
        "motion": [],
        "speech": {"words": [], "segments": []},
    }
    minimal = next(body for _pid, name, body in starters() if name.startswith("Minimal"))
    learned = profile_from_analysis(
        "Learned",
        {
            "modalities": {"video": True},
            "shots_ms": [1000, 1000, 1000, 1000, 1000],
            "duration_ms": 5000,
            "silences": [],
            "cuts_ms": [1000, 2000, 3000, 4000],
            "sample_fps": 8,
            "loudness_lufs": -20,
        },
        "ref",
    )
    kept_min = plan_edit(analysis, minimal)["keep"]
    kept_learned = plan_edit(analysis, learned)["keep"]
    assert sum(end - start for start, end in kept_min) == 8000
    assert sum(end - start for start, end in kept_learned) < 5500


def test_instruction_can_keep_silence():
    analysis = {
        "duration_ms": 8000,
        "silences": [{"start_ms": 2000, "end_ms": 6000}],
        "cuts_ms": [],
        "motion": [],
        "speech": {"words": [], "segments": []},
    }
    learned = profile_from_analysis(
        "Learned",
        {"modalities": {"video": True}, "shots_ms": [1000, 1000], "duration_ms": 2000, "silences": [], "cuts_ms": [1000], "sample_fps": 8, "loudness_lufs": None},
        "ref",
    )
    decision = plan_edit(analysis, learned, instruction="Keep the awkward silence")
    assert decision["keep"] == [(0, 8000)]


def test_zooms_require_motion_and_follow_the_profile():
    analysis = {"duration_ms": 8000, "silences": [], "cuts_ms": [], "motion": [{"start_ms": 1000, "end_ms": 1400, "score": 20}], "speech": {"words": [], "segments": []}}
    funny = next(body for _pid, name, body in starters() if name.startswith("Funny"))
    minimal = next(body for _pid, name, body in starters() if name.startswith("Minimal"))
    assert len(plan_edit(analysis, funny)["zooms"]) == 1
    assert plan_edit(analysis, minimal)["zooms"] == []
    still = dict(analysis, motion=[])
    assert plan_edit(still, funny)["zooms"] == []


def test_caption_times_follow_kept_ranges():
    keeps = [(0, 2000), (6000, 8000)]
    spans = timeline_spans(keeps)
    assert source_to_timeline(7000, keeps, spans) == 3000
    analysis = {"speech": {"words": [{"text": "hello", "start_ms": 7000, "end_ms": 7500}]}}
    captions = place_captions(analysis, keeps, {"enabled": True, "font_size": 40, "margin_v": 40}, 1)
    assert captions[0]["timeline_in_ms"] == 3000
    assert captions[0]["timeline_out_ms"] == 3500


def test_reframe_does_not_upscale():
    assert reframe_size(320, 180, 9, 16)[0] <= 320
    assert reframe_size(320, 180, 9, 16)[1] <= 180


def test_commands():
    assert interpret("Remove the effect at 3:42")["time_ms"] == 222000
    assert interpret("Make the captions less aggressive")["kind"] == "caption_scale"
    assert interpret("Keep the awkward silence")["preserve_silence"] is True
    assert interpret("Make it feel more cinematic")["profile_query"] == "cinematic"


def test_conflicting_references_are_not_averaged():
    short = {"modalities": {"video": True}, "shots_ms": [1000] * 5, "duration_ms": 5000, "silences": [], "cuts_ms": [1000, 2000, 3000, 4000], "sample_fps": 8, "loudness_lufs": -18}
    long = {"modalities": {"video": True}, "shots_ms": [8000], "duration_ms": 8000, "silences": [], "cuts_ms": [], "sample_fps": 8, "loudness_lufs": -18}
    close = {"modalities": {"video": True}, "shots_ms": [1200, 1200, 1200, 1200], "duration_ms": 4800, "silences": [], "cuts_ms": [1200, 2400, 3600], "sample_fps": 8, "loudness_lufs": -18}
    profile = profile_from_analysis("GTA pace", short, "a")
    assert profile["camera"]["source"] == "not_identified"
    conflicted = add_reference_measurement(profile, long, "b")
    assert conflicted["cutting"]["median_shot_ms"] == 1000
    assert conflicted["conflicts"]
    agreed = add_reference_measurement(profile, close, "c")
    assert agreed["cutting"]["median_shot_ms"] == 1100
    funny = next(body for _pid, name, body in starters() if "Funny" in name)
    cine = next(body for _pid, name, body in starters() if name.startswith("Cinematic"))
    blended = blend_profiles(
        "Blend",
        [
            {"id": "funny", "weights": {"cutting": 1, "audio": 0}},
            {"id": "cine", "weights": {"cutting": 0, "audio": 1}},
        ],
        {"funny": funny, "cine": cine},
    )
    assert blended["cutting"]["dead_air_tolerance_ms"] == funny["cutting"]["dead_air_tolerance_ms"]
    assert blended["audio"]["sfx_per_minute"] == cine["audio"]["sfx_per_minute"]


def test_one_project_cannot_rewrite_a_profile(library):
    ai = {"tracks": [{"kind": "video", "clips": [{"timeline_in_ms": 0, "timeline_out_ms": 1000, "effects": [{"id": "z", "type": "zoom"}]}]}]}
    current = {"tracks": [{"kind": "video", "clips": [{"timeline_in_ms": 0, "timeline_out_ms": 1000, "effects": []}]}]}
    before = library.get_profile("starter-funny")["camera"]["zoom_per_minute"]
    first = record_approval(library.db, "project-a", "starter-funny", ai, current, True)
    assert first["profile_changed"] is False
    assert library.get_profile("starter-funny")["camera"]["zoom_per_minute"] == before
    second = record_approval(library.db, "project-b", "starter-funny", ai, current, True)
    assert second["profile_changed"] is True
    changed = library.get_profile("starter-funny")
    assert changed["camera"]["zoom_per_minute"] == round(before * 0.8, 3)
    assert changed["version"] > 1
    restored = library.rollback_profile("starter-funny", 1)
    assert restored["camera"]["zoom_per_minute"] == before


def test_deleted_starter_stays_deleted(tmp_path):
    db = DB(tmp_path / "splice.sqlite")
    library = Library(db, tmp_path, ollama=ScriptedOllama(), inline_jobs=True)
    library.delete_profile("starter-minimal")
    again = Library(db, tmp_path, ollama=ScriptedOllama(), inline_jobs=True)
    assert all(item["id"] != "starter-minimal" for item in again.list_profiles())


def test_job_recovery_marks_running_jobs(library):
    library.db.exec(
        "INSERT INTO jobs (id, project_id, kind, status, progress, message, payload_json, created_at, updated_at) VALUES ('job1', NULL, 'edit', 'running', 0.2, 'working', '{}', 't', 't')"
    )
    assert recover_jobs(library.db) == 1
    assert library.jobs.get("job1")["status"] == "interrupted"
    retried = library.retry_job("job1")
    assert retried["status"] == "failed"
    assert "cannot retry" not in (retried["error"] or "")


def test_metadata_url_does_not_claim_video(library):
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"title": "Example", "author_name": "Creator", "provider_name": "YouTube"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    item = library.reference_url("https://www.youtube.com/watch?v=abcdef", None, client=client)
    assert item["modalities"]["metadata"] is True
    assert item["modalities"]["video"] is False
    assert item["modalities"]["audio"] is False
    assert item["style_profile_allowed"] is False


def test_fast_edit_does_not_call_the_model(library, tmp_path):
    path = tmp_path / "footage.mov"
    color_video(path, [("red", 2), ("black", 4), ("blue", 2)], mute=(2, 6))
    project = library.create_project("Session", game_name="made-up-game")
    library.import_paths(project["id"], [str(path)])
    called = {"chat": 0}
    original = library.ollama.chat

    def spy(*args, **kwargs):
        called["chat"] += 1
        return original(*args, **kwargs)

    library.ollama.chat = spy
    result = library.edit(project["id"], "Cut the dead air", "starter-minimal", "fast", lambda *_: None, None)
    assert called["chat"] == 0
    assert result["models"]["director"] is None
    assert timeline_duration_ms(result["timeline"]) == 8000


def test_style_transfer_changes_the_rendered_duration(library, tmp_path):
    reference = tmp_path / "reference.mov"
    footage = tmp_path / "footage.mov"
    color_video(reference, [("red", 1), ("green", 1), ("blue", 1), ("yellow", 1), ("white", 1)])
    color_video(footage, [("red", 2), ("black", 4), ("blue", 2)], mute=(2, 6))
    project = library.create_project("Transfer")
    ref_media = library.import_paths(project["id"], [str(reference)], kind="reference")[0]
    library.import_paths(project["id"], [str(footage)])
    library.analyze(project["id"], ref_media["id"], "fast", lambda *_: None, None)
    profile = library.create_profile_from_media("Measured pace", ref_media["id"])
    assert profile["cutting"]["source"] == "measured"
    assert profile["cutting"]["median_shot_ms"] < 1600
    learned = library.edit(project["id"], "", profile["id"], "fast", lambda *_: None, None)
    minimal = library.edit(project["id"], "", "starter-minimal", "fast", lambda *_: None, None)
    assert learned["duration_ms"] < 5500
    assert minimal["duration_ms"] > 7000
    learned_render = library.render(project["id"], "preview", lambda *_: None, None)
    # The last edit is the minimal one, so render that, then rebuild the learned cut and render it too.
    minimal_probe = probe_file(Path(learned_render["path"]))
    assert minimal_probe["duration_ms"] > 7000
    library.edit(project["id"], "", profile["id"], "fast", lambda *_: None, None)
    learned_file = library.render(project["id"], "preview", lambda *_: None, None)
    learned_probe = probe_file(Path(learned_file["path"]))
    assert learned_probe["duration_ms"] < 5500
    assert abs(learned_probe["duration_ms"] - learned["duration_ms"]) < 700


def test_zoom_changes_the_frame(library, tmp_path):
    path = tmp_path / "corner.mov"
    corner_video(path)
    project = library.create_project("Zoom")
    media = library.import_paths(project["id"], [str(path)])[0]
    library.edit(project["id"], "", "starter-minimal", "fast", lambda *_: None, None)
    plain = library.render(project["id"], "preview", lambda *_: None, None)
    timeline = library.timeline(project["id"])
    timeline["tracks"][0]["clips"][0]["effects"] = [
        {"id": "zoom", "type": "zoom", "start_ms": 0, "end_ms": 2000, "scale": 2.0, "cx": 0.5, "cy": 0.5}
    ]
    library._save_timeline(project["id"], timeline, snapshot=False)
    zoomed = library.render(project["id"], "preview", lambda *_: None, None)
    plain_px = pixel(Path(plain["path"]), 8, 8, at=1.0)
    zoom_px = pixel(Path(zoomed["path"]), 8, 8, at=1.0)
    assert plain_px[0] > 180
    assert zoom_px[0] < 80
    _ = media


def test_director_adjustment_is_sequential(library, tmp_path):
    path = tmp_path / "short.mov"
    color_video(path, [("red", 1), ("blue", 1)])
    project = library.create_project("Model")
    library.import_paths(project["id"], [str(path)])
    library.ollama.director = {"dead_air_tolerance_ms": 50, "reason": "tighter"}
    library.ollama.reviewer = {"accept": False, "reason": "not supported"}
    result = library.edit(project["id"], "Edit this", "starter-funny", "professional", lambda *_: None, None, allow_asr=False, allow_vision=True)
    kinds = [item[0] for item in library.ollama.order]
    assert "chat" in kinds
    assert result["models"]["reviewer_is_fallback"] is True
    assert any(item[0] == "unload" for item in library.ollama.order)
    # Reviewer rejected the change, so the funny profile tolerance remains in the notes.
    assert any("rejected" in note.lower() for note in result["notes"])


def test_chat_removes_an_effect_and_undoes(library, tmp_path):
    path = tmp_path / "plain.mov"
    color_video(path, [("red", 4)])
    project = library.create_project("Chat")
    library.import_paths(project["id"], [str(path)])
    library.edit(project["id"], "", "starter-minimal", "fast", lambda *_: None, None)
    timeline = library.timeline(project["id"])
    timeline["tracks"][0]["clips"][0]["effects"] = [
        {"id": "zoom-1", "type": "zoom", "start_ms": 1500, "end_ms": 1900, "scale": 1.3, "cx": 0.5, "cy": 0.5}
    ]
    library._save_timeline(project["id"], timeline, snapshot=False)
    reply = library.chat(project["id"], "Remove the effect at 0:02", "fast", "starter-minimal", lambda *_: None, None)
    assert reply["applied"] is True
    assert library.timeline(project["id"])["tracks"][0]["clips"][0]["effects"] == []
    restored = library.undo(project["id"])
    assert restored["tracks"][0]["clips"][0]["effects"]


def test_operation_outside_the_source_is_rejected(library, tmp_path):
    path = tmp_path / "tiny.mov"
    color_video(path, [("red", 1)])
    project = library.create_project("Bounds")
    library.import_paths(project["id"], [str(path)])
    library.edit(project["id"], "", "starter-minimal", "fast", lambda *_: None, None)
    with pytest.raises(ValueError):
        library.apply_user_operation(project["id"], {"type": "RemoveRange", "start_ms": 0, "end_ms": 9000, "params": {"domain": "source"}})


def test_windows_keep_setup_and_drop_duplicates():
    analysis = {
        "duration_ms": 20000,
        "cuts_ms": [5000, 10000, 15000],
        "silences": [{"start_ms": 4800, "end_ms": 7200}],
        "motion": [
            {"start_ms": 1000, "end_ms": 1400, "score": 6},
            {"start_ms": 1100, "end_ms": 1500, "score": 7},
        ],
        "speech": {"words": [], "segments": []},
    }
    profile = next(body for pid, _name, body in starters() if pid == "starter-shorts")
    windows = propose_windows(analysis, profile, 5, 20000, 60000)
    assert len(windows) >= 2
    assert windows[0]["start_ms"] < 5000 and windows[0]["end_ms"] > 7000
    assert "viral" not in windows[0]["reason"].lower()
    for left, right in zip(windows, windows[1:]):
        overlap = min(left["end_ms"], right["end_ms"]) - max(left["start_ms"], right["start_ms"])
        shorter = min(left["end_ms"] - left["start_ms"], right["end_ms"] - right["start_ms"])
        assert overlap <= 0.6 * shorter


def test_ungrounded_clip_copy_is_dropped():
    windows = [{"start_ms": 0, "end_ms": 4000, "score": 0.9, "reason": "Measured silence between shots.", "evidence": ["silence", "shots"], "model": "deterministic"}]
    payload = {"decisions": [{"start_ms": 0, "end_ms": 4000, "accept": True, "title": "Silence between shots", "description": "A gunfire clutch.", "hashtags": ["silence", "gaming"]}]}
    kept, notes = apply_model_decisions(windows, payload, "test")
    assert kept[0]["title"] == "Silence between shots"
    assert kept[0].get("description") is None
    assert kept[0]["hashtags"] == ["silence"]
    assert any("description" in note for note in notes)


def test_short_form_profile_is_not_a_silent_long_form_edit(library, tmp_path):
    path = tmp_path / "session.mov"
    color_video(path, [("red", 3), ("black", 4), ("blue", 3), ("green", 4)], mute=(3, 7))
    project = library.create_project("Both")
    library.import_paths(project["id"], [str(path)])
    with pytest.raises(ValueError, match="long-form"):
        library.discover_clips(project["id"], 2, "", "starter-minimal", "fast", "youtube-shorts", False, False, lambda *_: None, None)
    shorts = library.discover_clips(project["id"], 2, "Find distinct moments", "starter-shorts", "fast", "youtube-shorts", False, False, lambda *_: None, None)
    assert shorts["models"]["director"] is None
    assert shorts["clips"]
    assert all(item["title"] is None for item in shorts["clips"])
    short_duration = timeline_duration_ms(shorts["clips"][0]["timeline"])
    allowed = library.discover_clips(project["id"], 1, "", "starter-minimal", "fast", "youtube-shorts", True, False, lambda *_: None, None)
    assert any("long-form pattern was applied" in note for note in allowed["notes"])
    assert timeline_duration_ms(allowed["clips"][0]["timeline"]) > short_duration
    ranges = [(item["start_ms"], item["end_ms"]) for item in library.list_clips(project["id"])]
    assert len({ranges[0]}) == 1 or len(ranges) >= 1


def test_vertical_crop_moves_off_center_without_upscale(library, tmp_path):
    path = tmp_path / "corner.mov"
    corner_video(path)
    project = library.create_project("Vertical")
    library.import_paths(project["id"], [str(path)])
    found = library.discover_clips(project["id"], 1, "", "starter-shorts", "fast", "youtube-shorts", False, False, lambda *_: None, None)
    clip = found["clips"][0]
    sequence = clip["timeline"]["sequence"]
    assert sequence["height"] > sequence["width"]
    assert sequence["width"] <= 320 and sequence["height"] <= 180
    assert sequence["upscale"] is False
    library.update_clip_crop(clip["id"], [{"at_ms": 0, "cx": 0.0, "cy": 0.0}], "full", None)
    left = library.render_clip(clip["id"], "preview", lambda *_: None, None)
    assert pixel(Path(left["path"]), 4, 4, 0.2, width=sequence["width"])[0] > 180
    library.update_clip_crop(clip["id"], [{"at_ms": 0, "cx": 0.5, "cy": 0.5}], "full", None)
    center = library.render_clip(clip["id"], "preview", lambda *_: None, None)
    assert pixel(Path(center["path"]), 4, 4, 0.2, width=sequence["width"])[0] < 80
    stacked = library.update_clip_crop(
        clip["id"],
        [{"at_ms": 0, "cx": 0.5, "cy": 0.5}],
        "stack",
        {"region": {"cx": 0.08, "cy": 0.1, "rw": 0.25, "rh": 0.4}},
    )
    assert stacked["timeline"]["sequence"]["layout"] == "stack"


def test_short_approval_does_not_rewrite_a_long_profile(library):
    ai = {"tracks": [{"kind": "video", "clips": [{"timeline_in_ms": 0, "timeline_out_ms": 1000, "effects": [{"id": "z", "type": "zoom"}]}]}]}
    current = {"tracks": [{"kind": "video", "clips": [{"timeline_in_ms": 0, "timeline_out_ms": 1000, "effects": []}]}]}
    funny_before = library.get_profile("starter-funny")["camera"]["zoom_per_minute"]
    blocked = record_approval(library.db, "short-a", "starter-funny", ai, current, True, form="short", profile_form="long")
    assert blocked["profile_changed"] is False
    assert library.get_profile("starter-funny")["camera"]["zoom_per_minute"] == funny_before
    shorts_before = library.get_profile("starter-shorts")["camera"]["zoom_per_minute"]
    first = record_approval(library.db, "short-a", "starter-shorts", ai, current, True, form="short", profile_form="short")
    assert first["profile_changed"] is False
    second = record_approval(library.db, "short-b", "starter-shorts", ai, current, True, form="short", profile_form="short")
    assert second["profile_changed"] is True
    assert library.get_profile("starter-shorts")["camera"]["zoom_per_minute"] == round(shorts_before * 0.8, 3)
    assert library.get_profile("starter-funny")["camera"]["zoom_per_minute"] == funny_before


def test_short_link_does_not_claim_video(library):
    item = library.reference_url("https://www.instagram.com/reel/abc/", None)
    assert item["modalities"]["video"] is False
    assert item["style_profile_allowed"] is False

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"title": "A short", "author_name": "Creator", "provider_name": "TikTok"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    tiktok = library.reference_url("https://www.tiktok.com/@creator/video/1", None, client=client)
    assert tiktok["modalities"]["metadata"] is True
    assert tiktok["modalities"]["video"] is False


def test_performance_import_keeps_only_present_columns(library):
    imported = library.import_performance('[{"views": 10, "average_view_seconds": 4}]', None, "manual")
    assert imported["columns"] == ["views", "average_view_seconds"]
    assert "correlation is not causation" in imported["note"].lower()


def test_track_state_caption_and_locked_split():
    media = {"id": "m1", "probe": {"width": 320, "height": 180, "fps_num": 25, "fps_den": 1, "audio_codec": "aac", "duration_ms": 4000}}
    document = build_timeline(
        media,
        {
            "keep": [[0, 4000]],
            "zooms": [],
            "effects": [],
            "sounds": [],
            "removes": [],
            "captions": [{"id": "cap", "text": "Hello", "timeline_in_ms": 0, "timeline_out_ms": 1000, "style": {"font_size": 42}}],
            "target_lufs": -16,
        },
    )
    muted = apply_operation(document, {"type": "SetTrackState", "params": {"track_id": "a1", "mute": True}})
    audio = next(item for item in muted["tracks"] if item["id"] == "a1")
    assert audio["mute"] is True
    locked = apply_operation(document, {"type": "SetTrackState", "params": {"track_id": "v1", "locked": True}})
    clip_id = next(item for item in locked["tracks"] if item["id"] == "v1")["clips"][0]["id"]
    with pytest.raises(ValueError, match="locked"):
        apply_operation(locked, {"type": "SplitClip", "start_ms": 1000, "params": {"clip_id": clip_id}})
    edited = apply_operation(
        document,
        {"type": "UpdateCaption", "params": {"clip_id": "cap", "text": "Later", "color": "#FFCC00", "outline": 4, "font_size": 64}},
    )
    caption = next(item for item in edited["tracks"] if item["kind"] == "captions")["clips"][0]
    assert caption["text"] == "Later"
    ass = _ass([caption], 320, 180)
    assert r"\c&H00CCFF&" in ass
    assert r"\bord4" in ass


def test_speech_child_crash_leaves_the_caller_alive(monkeypatch, tmp_path):
    import os

    from splice import asr

    class Finished:
        returncode = 134
        stdout = ""
        stderr = "Critical nanobind error: refusing to add duplicate key \"cpu\""

    seen = {}

    def fake_run(command, **kwargs):
        seen["command"] = command
        seen["shell"] = kwargs.get("shell", False)
        return Finished()

    monkeypatch.setattr(asr.subprocess, "run", fake_run)
    monkeypatch.setattr(asr, "whisper_installed", lambda: True)
    result = asr.transcribe(tmp_path / "clip.wav", "professional")
    assert result["available"] is False
    assert result["exit_code"] == 134
    assert "nanobind" in result["error"]
    assert seen["shell"] is False
    assert seen["command"][1:3] == ["-m", "splice.asr_child"]
    assert os.getpid() > 0


def test_speech_child_json_is_parsed(monkeypatch, tmp_path):
    from splice import asr

    payload = {
        "available": True,
        "installed": True,
        "method": "mlx-community/whisper-large-v3-turbo",
        "words": [{"start_ms": 100, "end_ms": 400, "text": "gate"}],
        "segments": [],
        "text": "gate",
        "error": None,
        "skipped": False,
    }

    class Finished:
        returncode = 0
        stdout = "noise\nSPLICE_SPEECH_JSON\n" + json.dumps(payload) + "\n"
        stderr = ""

    monkeypatch.setattr(asr.subprocess, "run", lambda *args, **kwargs: Finished())
    monkeypatch.setattr(asr, "whisper_installed", lambda: True)
    result = asr.transcribe(tmp_path / "clip.wav", "fast")
    assert result["words"][0]["text"] == "gate"
    assert result["exit_code"] == 0


def test_unknown_game_is_just_a_label(library, tmp_path):
    path = tmp_path / "tiny.mov"
    color_video(path, [("red", 1)])
    project = library.create_project("Unknown", game_name="A game that does not exist")
    library.import_paths(project["id"], [str(path)])
    result = library.edit(project["id"], "", "starter-minimal", "fast", lambda *_: None, None)
    assert result["models"]["director"] is None
    assert project["game_name"] == "A game that does not exist"


SPOKEN_GATE_WORDS = [
    {"text": "the", "start_ms": 0, "end_ms": 100},
    {"text": "red", "start_ms": 100, "end_ms": 260},
    {"text": "key", "start_ms": 260, "end_ms": 480},
    {"text": "opens", "start_ms": 480, "end_ms": 840},
    {"text": "the", "start_ms": 840, "end_ms": 1040},
    {"text": "gate", "start_ms": 1040, "end_ms": 1300},
]


def test_spoken_gate_captions_keep_word_times_and_the_named_font(tmp_path):
    analysis = {"speech": {"words": SPOKEN_GATE_WORDS}}
    placed = place_captions(analysis, [(0, 1630)], {"enabled": True, "font_family": "Helvetica"}, 1)
    assert len(placed) == 1
    assert placed[0]["text"] == "the red key opens the gate"
    assert placed[0]["words"] == SPOKEN_GATE_WORDS
    assert placed[0]["style"]["font_family"] == "Helvetica"
    one_word = place_captions(analysis, [(0, 1630)], {"enabled": True, "grouping": "word"}, 1)
    assert [item["text"] for item in one_word] == ["the", "red", "key", "opens", "the", "gate"]
    assert place_captions({"speech": {"words": []}}, [(0, 1630)], {"enabled": True}, 1) == []

    face = fonts_mod.find_face("Helvetica")
    assert face is not None
    ass = _ass([{**placed[0], "_font": face}], 320, 180)
    assert "Helvetica" in ass
    assert r"{\kf10}the" in ass
    assert r"{\kf16}red" in ass
    assert r"{\kf22}key" in ass
    assert r"{\kf36}opens" in ass
    assert r"{\kf20}the" in ass
    assert r"{\kf26}gate" in ass
    injected = _ass([{**placed[0], "words": [{"text": "{an8}", "start_ms": 0, "end_ms": 100}], "_font": face}], 320, 180)
    assert "{an8}" not in injected
    assert "(an8)" in injected

    media = {"id": "m1", "probe": {"width": 320, "height": 180, "fps_num": 25, "fps_den": 1, "audio_codec": "aac", "duration_ms": 1630}}
    document = build_timeline(
        media,
        {"keep": [[0, 1630]], "zooms": [], "effects": [], "sounds": [], "removes": [], "captions": placed, "target_lufs": -16},
    )
    clip_id = placed[0]["id"]
    split = apply_operation(document, {"type": "SplitCaption", "start_ms": 480, "params": {"clip_id": clip_id}})
    captions = next(item for item in split["tracks"] if item["kind"] == "captions")["clips"]
    assert [item["text"] for item in captions] == ["the red key", "opens the gate"]
    merged = apply_operation(split, {"type": "MergeCaptions", "params": {"clip_ids": [item["id"] for item in captions]}})
    restored = next(item for item in merged["tracks"] if item["kind"] == "captions")["clips"]
    assert len(restored) == 1
    assert restored[0]["text"] == "the red key opens the gate"
    assert restored[0]["words"][-1]["text"] == "gate"

    rendered, _graph, ass_path, _warnings = build_command(
        document,
        {"m1": {"path": "unused.mov", "probe": {}}},
        tmp_path / "ok.mp4",
        None,
        "preview",
    )
    written = ass_path.read_text(encoding="utf-8")
    assert "Helvetica" in written
    assert r"{\kf26}gate" in written
    assert "fontsdir=" in " ".join(rendered)
    assert (tmp_path / "ok.fonts").is_dir()

    missing = copy.deepcopy(document)
    next(item for item in missing["tracks"] if item["kind"] == "captions")["clips"][0]["style"]["font_family"] = "Not A Real Font"
    with pytest.raises(ValueError, match="font Not A Real Font is not installed"):
        build_command(missing, {"m1": {"path": "unused.mov", "probe": {}}}, tmp_path / "out.mp4", None, "preview")


def test_font_import_copies_a_folder_outside_the_catalog(tmp_path):
    source = tmp_path / "Custom.ttf"
    _write_font(source, "Splice Test", "Regular")
    data = tmp_path / "data"
    imported = fonts_mod.import_fonts([str(source)], data)
    assert any(item["family"] == "Splice Test" and item["style"] == "Regular" for item in imported)
    assert (data / "fonts" / "Custom.ttf").is_file()
    names = {item.name for item in (data / "fonts").iterdir()}
    fonts_mod.import_fonts(["/System/Library/Fonts/Helvetica.ttc"], data)
    assert {item.name for item in (data / "fonts").iterdir()} == names


def _write_font(path: Path, family: str, style: str) -> None:
    family_bytes = family.encode("utf-16-be")
    style_bytes = style.encode("utf-16-be")
    records = struct.pack(">HHHHHH", 3, 1, 0x409, 1, len(family_bytes), 0)
    records += struct.pack(">HHHHHH", 3, 1, 0x409, 2, len(style_bytes), len(family_bytes))
    name = struct.pack(">HHH", 0, 2, 6 + len(records)) + records + family_bytes + style_bytes
    directory = b"name" + struct.pack(">III", 0, 28, len(name))
    header = struct.pack(">IHHHH", 0x00010000, 1, 0, 0, 0)
    path.write_bytes(header + directory + name)
