"""Bundled font library: the verified-redistributable faces from the
font registry, resolved to real files on disk.

Stage 4 (registry integration). The registry (``font_registry.py``) is
what Splice *knows*; this module is what Splice can actually *use* as
bundled faces. Only families whose exact license was verified from an
official source AND that permit redistribution
(``verification_status == "verified_redistributable"`` and
``redistribution_eligible``) ever become faces here. Detect-only
(proprietary) and verified-but-not-redistributable (e.g. Fontshare
ITF_FFL) families never produce a face from this module — they remain
registry metadata, usable only when the user has legally installed
them locally (in which case the system catalog in ``fonts.py`` finds
them, exactly as before).

Face dicts mirror the shape of ``fonts.catalog()`` faces
(family/style/id/path) and add ``source: "bundled"`` plus the registry
metadata a caller needs: weights, styles, variable axes, categories,
license type, verification/redistribution status and the file hash.
The internal family/style names are read from each font file's own
name table (via ``fonts.read_faces``), because those are the names the
renderer must hand to libass.
"""
from __future__ import annotations

import hashlib
import os
from pathlib import Path

from splice import fonts as fonts_mod
from splice.font_registry import FontRegistry

_WEIGHT_NAMES = {
    100: "Thin",
    200: "ExtraLight",
    300: "Light",
    400: "Regular",
    500: "Medium",
    600: "SemiBold",
    700: "Bold",
    800: "ExtraBold",
    900: "Black",
}

_cache: dict[str, list[dict]] = {}


def library_root(explicit: Path | None = None) -> Path | None:
    """Locate the ``font-library/`` directory shipped with the app.

    Order: explicit argument, ``SPLICE_FONT_LIBRARY`` env var, then a
    walk up from this module (the mirror layout is
    ``<root>/worker/src/splice/`` with ``<root>/font-library/``).
    Returns None when no library is present — the app then behaves
    exactly as it did before the bundled library existed.
    """
    if explicit is not None:
        root = Path(explicit)
        return root if root.is_dir() else None
    env = os.environ.get("SPLICE_FONT_LIBRARY")
    if env:
        root = Path(env).expanduser()
        return root if root.is_dir() else None
    here = Path(__file__).resolve()
    for parent in here.parents:
        candidate = parent / "font-library"
        if candidate.is_dir():
            return candidate
    return None


def bundled_entries(registry: FontRegistry | None = None) -> list[dict]:
    """Registry entries eligible to ship as bundled faces."""
    registry = registry or FontRegistry.load_default()
    return [
        entry
        for entry in registry.redistributable()
        if entry["verification_status"] == "verified_redistributable" and entry["files"]
    ]


def _style_name(record: dict, internal_style: str) -> str:
    if internal_style and internal_style != "Regular":
        return internal_style
    weights = record.get("weight") or []
    base = _WEIGHT_NAMES.get(int(weights[0])) if len(weights) == 1 else None
    style = base or internal_style or "Regular"
    if str(record.get("style") or "").casefold() == "italic" and "italic" not in style.casefold():
        style = f"{style} Italic"
    return style


def bundled_faces(registry: FontRegistry | None = None, root: Path | None = None) -> list[dict]:
    """One face dict per downloaded font file of every bundled family."""
    root = library_root(root)
    if root is None:
        return []
    registry = registry or FontRegistry.load_default()
    cache_key = f"{root}:{FontRegistry.__module__}:{len(registry)}"
    seed = Path(__file__).with_name("font_registry_seed.json")
    try:
        cache_key += f":{seed.stat().st_mtime_ns}"
    except OSError:
        pass
    if cache_key in _cache:
        return [dict(face) for face in _cache[cache_key]]
    faces: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for entry in bundled_entries(registry):
        for record in entry["files"]:
            path = root / str(record["path"]).removeprefix("font-library/")
            if not path.is_file():
                continue
            internal = fonts_mod.read_faces(path)
            if not internal:
                continue
            for face in internal:
                style = _style_name(record, face["style"])
                key = (face["family"].casefold(), style.casefold(), str(path))
                if key in seen:
                    continue
                seen.add(key)
                faces.append(
                    {
                        "family": face["family"],
                        "style": style,
                        "id": hashlib.sha256(f"{path}:{face['family']}:{style}".encode()).hexdigest()[:16],
                        "path": str(path),
                        "source": "bundled",
                        "registry_id": entry["id"],
                        "registry_family": entry["family"],
                        "postscript_name": record.get("postscript_name") or entry["postscript_name"],
                        "weights": record.get("weight") or entry["weights"],
                        "styles": entry["styles"],
                        "variable_axes": record.get("variable_axes") or entry["variable_axes"],
                        "categories": entry["categories"],
                        "license_type": entry["license_type"],
                        "license_file": entry["license_file"],
                        "verification_status": entry["verification_status"],
                        "redistribution_eligible": True,
                        "version": record.get("version") or entry["version"],
                        "file_hash": record.get("sha256") or entry["file_hash"],
                    }
                )
    faces.sort(key=lambda item: (item["family"].casefold(), item["style"].casefold()))
    _cache[cache_key] = faces
    return [dict(face) for face in faces]


def find_bundled_face(family: str, registry: FontRegistry | None = None, root: Path | None = None) -> dict | None:
    """Resolve a family name to a bundled face, or None.

    Matches the registry family name (and, failing that, the internal
    family name of a bundled file). Prefers a Regular face, mirroring
    ``fonts.find_face``. Detect-only and not-redistributable families
    are never returned: they are not in ``bundled_faces`` at all.
    """
    wanted = family.casefold()
    faces = bundled_faces(registry, root)
    matches = [
        face
        for face in faces
        if face["registry_family"].casefold() == wanted or face["family"].casefold() == wanted
    ]
    if not matches:
        return None
    for style in ("Regular", "Roman", "Book"):
        for face in matches:
            if face["style"].casefold() == style.casefold():
                return face
    return matches[0]


def registry_metadata(registry: FontRegistry | None = None, root: Path | None = None) -> list[dict]:
    """Metadata for every registry family, bundled or not.

    This is the registry-only view: families that must not ship as
    faces (detect-only, verified-not-redistributable, anything without
    downloaded files) appear here with ``available_as_face: False``
    and never in ``bundled_faces`` / ``Library.fonts()``.
    """
    registry = registry or FontRegistry.load_default()
    bundled_ids = {entry["id"] for entry in bundled_entries(registry)}
    rows: list[dict] = []
    for family in registry.families():
        entry = registry.get(family)
        is_bundled = entry["id"] in bundled_ids
        rows.append(
            {
                "family": entry["family"],
                "registry_id": entry["id"],
                "source": "bundled" if is_bundled else "registry",
                "available_as_face": is_bundled,
                "detect_only": entry["detect_only"],
                "verification_status": entry["verification_status"],
                "license_type": entry["license_type"],
                "license_file": entry["license_file"],
                "redistribution_eligible": entry["redistribution_eligible"],
                "weights": entry["weights"],
                "styles": entry["styles"],
                "variable_axes": entry["variable_axes"],
                "categories": entry["categories"],
                "languages": entry["languages"],
                "file_path": entry["file_path"] if is_bundled else None,
                "file_hash": entry["file_hash"] if is_bundled else None,
                "version": entry["version"],
            }
        )
    return rows
