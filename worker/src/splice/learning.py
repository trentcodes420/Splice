from __future__ import annotations

import json

from splice.timeline import timeline_duration_ms
from splice.util import new_id, utcnow


def diff_timelines(ai_document: dict, current: dict) -> list[dict]:
    changes = []
    ai_zooms = _zoom_count(ai_document)
    current_zooms = _zoom_count(current)
    if current_zooms < ai_zooms:
        changes.append(
            {
                "key": "zoom_per_minute_scale",
                "value": 0.8,
                "detail": f"The approved timeline has {current_zooms} zooms; the AI timeline had {ai_zooms}.",
            }
        )
    ai_duration = timeline_duration_ms(ai_document)
    current_duration = timeline_duration_ms(current)
    if current_duration > ai_duration + 200:
        changes.append(
            {
                "key": "preserve_more_footage",
                "value": True,
                "detail": f"The approved timeline is {current_duration - ai_duration} ms longer than the AI timeline.",
            }
        )
    return changes


def record_approval(
    db,
    project_id: str,
    profile_id: str | None,
    ai_document: dict,
    current: dict,
    save_to_profile: bool,
    form: str = "long",
    profile_form: str | None = None,
) -> dict:
    form = form if form in {"short", "long"} else "long"
    profile_form = profile_form or form
    changes = diff_timelines(ai_document, current)
    stored = []
    profile_allowed = bool(save_to_profile and profile_id and profile_form == form)
    if save_to_profile and profile_id and profile_form != form:
        stored.append(
            {
                "scope": "project",
                "key": "form_mismatch",
                "detail": f"This {form} edit was not written onto a {profile_form} profile.",
                "profile_changed": False,
            }
        )
    for change in changes:
        pref_id = new_id()
        db.exec(
            """INSERT INTO preferences
               (id, scope, scope_id, key, value_json, confidence, source_project_id, detail, form, created_at)
               VALUES (?, 'project', ?, ?, ?, 0.9, ?, ?, ?, ?)""",
            (pref_id, project_id, change["key"], json.dumps(change["value"]), project_id, change["detail"], form, utcnow()),
        )
        stored.append({"id": pref_id, "scope": "project", "form": form, **change})
        if profile_allowed:
            saved = _save_profile_candidate(db, profile_id, project_id, change, form)
            stored.append(saved)
    if not changes:
        stored.append({"scope": "project", "form": form, "key": "approved_without_changes", "detail": "The approved timeline matches the AI timeline."})
    return {"changes": stored, "save_to_profile": profile_allowed, "profile_changed": any(item.get("profile_changed") for item in stored)}


def record_rejection(db, project_id: str, start_ms: int, end_ms: int, reason: str) -> dict:
    pref_id = new_id()
    detail = reason or "The clip was rejected."
    value = {"start_ms": int(start_ms), "end_ms": int(end_ms)}
    db.exec(
        """INSERT INTO preferences
           (id, scope, scope_id, key, value_json, confidence, source_project_id, detail, form, created_at)
           VALUES (?, 'project', ?, 'rejected_range', ?, 0.6, ?, ?, 'short', ?)""",
        (pref_id, project_id, json.dumps(value), project_id, detail, utcnow()),
    )
    return {"id": pref_id, "scope": "project", "form": "short", "key": "rejected_range", "value": value, "detail": detail}


def _save_profile_candidate(db, profile_id: str, project_id: str, change: dict, form: str) -> dict:
    pref_id = new_id()
    db.exec(
        """INSERT INTO preferences
           (id, scope, scope_id, key, value_json, confidence, source_project_id, detail, form, created_at)
           VALUES (?, 'profile', ?, ?, ?, 0.35, ?, ?, ?, ?)""",
        (pref_id, profile_id, change["key"], json.dumps(change["value"]), project_id, change["detail"], form, utcnow()),
    )
    rows = db.query(
        "SELECT DISTINCT source_project_id FROM preferences WHERE scope='profile' AND scope_id=? AND key=? AND form=?",
        (profile_id, change["key"], form),
    )
    projects = {row["source_project_id"] for row in rows if row["source_project_id"]}
    if len(projects) < 2 or change["key"] != "zoom_per_minute_scale":
        return {
            "id": pref_id,
            "scope": "profile",
            "key": change["key"],
            "profile_changed": False,
            "detail": "Stored on the profile as a candidate. One project cannot change an established style.",
        }
    profile = db.one("SELECT * FROM profiles WHERE id=?", (profile_id,))
    document = json.loads(profile["document_json"])
    current = float(document["camera"].get("zoom_per_minute") or 0)
    document["camera"]["zoom_per_minute"] = round(current * float(change["value"]), 3)
    document["confidence"]["notes"] = "Zoom rate was lowered after the same correction appeared in two projects."
    version = int(profile["current_version"]) + 1
    document["name"] = profile["name"]
    _write_version(db, profile_id, profile["name"], version, document, "consolidated repeated zoom corrections")
    db.exec(
        "UPDATE preferences SET confidence=0.8 WHERE scope='profile' AND scope_id=? AND key=?",
        (profile_id, change["key"]),
    )
    return {
        "id": pref_id,
        "scope": "profile",
        "key": change["key"],
        "profile_changed": True,
        "version": version,
        "detail": f"Zoom rate moved from {current} to {document['camera']['zoom_per_minute']} after two projects.",
    }


def relevant_preferences(db, project_id: str, profile_id: str | None, form: str = "long") -> list[dict]:
    form = form if form in {"short", "long"} else "long"
    rows = db.query(
        """SELECT * FROM preferences
           WHERE form=?
             AND ((scope='global')
              OR (scope='project' AND scope_id=?)
              OR (scope='profile' AND scope_id=?))
           ORDER BY created_at ASC""",
        (form, project_id, profile_id or ""),
    )
    for row in rows:
        row["value"] = json.loads(row["value_json"])
    return rows


def _write_version(db, profile_id: str, name: str, version: int, document: dict, reason: str) -> None:
    db.exec(
        "UPDATE profiles SET name=?, current_version=?, document_json=?, updated_at=? WHERE id=?",
        (name, version, json.dumps(document), utcnow(), profile_id),
    )
    db.exec(
        "INSERT INTO profile_versions (profile_id, version, document_json, reason, created_at) VALUES (?,?,?,?,?)",
        (profile_id, version, json.dumps(document), reason, utcnow()),
    )


def _zoom_count(document: dict) -> int:
    count = 0
    for item in document["tracks"]:
        if item["kind"] != "video":
            continue
        for clip in item["clips"]:
            count += sum(1 for effect in clip.get("effects") or [] if effect.get("type") == "zoom")
    return count
