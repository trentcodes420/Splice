"""Platform optimization profiles for Splice typography (spec section 14).

Where ``platforms.py`` holds clip-export presets (aspect + duration
targets for Shorts/Reels/TikTok), this module holds the *typography*
platform data: for each destination, the aspect ratio, the caption
safe area (how much of the frame the platform's own UI overlays, so
captions must clear it), and how caption font sizes scale relative to
a 1080p reference.

Everything here is **data, editable** — the profiles are plain dicts,
``get_platform`` merges caller overrides over them, and
``validate_platform`` range-checks the result. Nothing is a constant
buried in render code: ``apply_platform_to_style`` computes the
concrete ASS values (margin_v, margin_l, margin_r, font_size) for a
given frame size and returns a record of exactly what it changed and
why, so the adjustment is inspectable, never silent.

Scaling rule (deterministic): a caption font size is authored against
a 1080p reference. The scale factor for a frame is
``min(width, height) / 1080`` — the frame's smaller dimension is what
constrains caption legibility in both landscape and portrait. The
bottom safe-area margin is a fraction of the frame *height* (ASS
MarginV is measured vertically in PlayRes pixels): a caption's
margin_v is raised to at least ``height * bottom_clearance`` when the
platform's UI occupies that zone. Margins/sizes the user has locked
are never touched (see typography_selection locks); the caller passes
the locked keys and the record notes what was skipped.
"""
from __future__ import annotations

import copy

REFERENCE_DIMENSION = 1080

# bottom_clearance / side_clearance are fractions of frame height /
# width that platform UI (app captions, action rails, progress bars,
# comment zones) can cover; captions must sit clear of them. These are
# editorial defaults in editable data, not platform-published specs.
PLATFORM_PROFILES: dict[str, dict] = {
    "youtube-longform": {
        "id": "youtube-longform", "name": "YouTube long-form",
        "aspect": "16:9", "aspect_w": 16, "aspect_h": 9,
        "bottom_clearance": 0.06, "side_clearance": 0.03,
        "notes": "Player chrome is transient; only the progress bar zone needs clearing.",
    },
    "youtube-shorts": {
        "id": "youtube-shorts", "name": "YouTube Shorts",
        "aspect": "9:16", "aspect_w": 9, "aspect_h": 16,
        "bottom_clearance": 0.18, "side_clearance": 0.10,
        "notes": "Title, channel and action rail occupy the bottom and right side.",
    },
    "tiktok": {
        "id": "tiktok", "name": "TikTok",
        "aspect": "9:16", "aspect_w": 9, "aspect_h": 16,
        "bottom_clearance": 0.20, "side_clearance": 0.11,
        "notes": "App caption text, music line and the right action rail cover the bottom fifth.",
    },
    "instagram-reels": {
        "id": "instagram-reels", "name": "Instagram Reels",
        "aspect": "9:16", "aspect_w": 9, "aspect_h": 16,
        "bottom_clearance": 0.22, "side_clearance": 0.11,
        "notes": "Reels overlays the caption, audio line and action rail low on the frame.",
    },
    "instagram-stories": {
        "id": "instagram-stories", "name": "Instagram Stories",
        "aspect": "9:16", "aspect_w": 9, "aspect_h": 16,
        "bottom_clearance": 0.16, "side_clearance": 0.08,
        "notes": "Reply field and viewer UI sit at the bottom; profile header at the top.",
    },
    "instagram-feed": {
        "id": "instagram-feed", "name": "Instagram feed",
        "aspect": "4:5", "aspect_w": 4, "aspect_h": 5,
        "bottom_clearance": 0.08, "side_clearance": 0.04,
        "notes": "Feed posts are not overlaid in-frame; only player controls appear on tap.",
    },
    "x": {
        "id": "x", "name": "X",
        "aspect": "16:9", "aspect_w": 16, "aspect_h": 9,
        "bottom_clearance": 0.08, "side_clearance": 0.03,
        "notes": "Inline player controls and the timestamp sit along the bottom.",
    },
    "facebook": {
        "id": "facebook", "name": "Facebook",
        "aspect": "16:9", "aspect_w": 16, "aspect_h": 9,
        "bottom_clearance": 0.10, "side_clearance": 0.04,
        "notes": "Feed player overlays controls and the caption bar at the bottom.",
    },
    "twitch": {
        "id": "twitch", "name": "Twitch",
        "aspect": "16:9", "aspect_w": 16, "aspect_h": 9,
        "bottom_clearance": 0.07, "side_clearance": 0.03,
        "notes": "VOD/clip player chrome is transient; keep clear of the bottom control zone.",
    },
    "kick": {
        "id": "kick", "name": "Kick",
        "aspect": "16:9", "aspect_w": 16, "aspect_h": 9,
        "bottom_clearance": 0.07, "side_clearance": 0.03,
        "notes": "Same player-chrome consideration as Twitch.",
    },
    "landscape": {
        "id": "landscape", "name": "Traditional landscape video",
        "aspect": "16:9", "aspect_w": 16, "aspect_h": 9,
        "bottom_clearance": 0.05, "side_clearance": 0.03,
        "notes": "No platform overlay; a small broadcast-style safe margin only.",
    },
    "cinematic": {
        "id": "cinematic", "name": "Cinematic widescreen",
        "aspect": "21:9", "aspect_w": 21, "aspect_h": 9,
        "bottom_clearance": 0.05, "side_clearance": 0.04,
        "notes": "Letterbox presentation; subtitles conventionally sit low and unobtrusive.",
    },
    "square": {
        "id": "square", "name": "Square video",
        "aspect": "1:1", "aspect_w": 1, "aspect_h": 1,
        "bottom_clearance": 0.08, "side_clearance": 0.04,
        "notes": "Feed square format; modest bottom clearance for player controls.",
    },
    "custom": {
        "id": "custom", "name": "Custom resolution",
        "aspect": "custom", "aspect_w": None, "aspect_h": None,
        "bottom_clearance": 0.08, "side_clearance": 0.04,
        "notes": "Caller supplies the aspect/frame; generic safe-area defaults apply.",
    },
}

_ALIASES = {
    "youtube": "youtube-longform",
    "yt": "youtube-longform",
    "shorts": "youtube-shorts",
    "reels": "instagram-reels",
    "stories": "instagram-stories",
    "instagram": "instagram-feed",
    "ig": "instagram-feed",
    "twitter": "x",
    "widescreen": "cinematic",
    "ultrawide": "cinematic",
    "vertical": "tiktok",
}


def _norm(text: str) -> str:
    return "-".join(str(text).casefold().replace("_", "-").split())


def list_platforms() -> list[dict]:
    return [copy.deepcopy(profile) for profile in PLATFORM_PROFILES.values()]


def get_platform(platform_id: str, overrides: dict | None = None) -> dict:
    """One platform profile with caller overrides merged over the data.

    Raises ValueError for an unknown platform. Overrides are how a
    user edits safe-area values without touching code.
    """
    key = _norm(platform_id)
    key = _ALIASES.get(key, key)
    profile = PLATFORM_PROFILES.get(key)
    if profile is None:
        raise ValueError(f"platform profile {platform_id!r} is not implemented")
    merged = copy.deepcopy(profile)
    if overrides:
        for field, value in overrides.items():
            if field not in merged:
                raise ValueError(f"platform profile has no field {field!r} to override")
            merged[field] = value
    validate_platform(merged)
    return merged


def validate_platform(profile: dict) -> dict:
    for field in ("bottom_clearance", "side_clearance"):
        value = profile.get(field)
        if value is None or not 0 <= float(value) <= 0.5:
            raise ValueError(f"platform {profile.get('id')}: {field} must be a fraction in [0, 0.5]")
    return profile


def scale_factor(width: int, height: int) -> float:
    """Font-size scale relative to the 1080p reference (smaller dimension)."""
    if width <= 0 or height <= 0:
        raise ValueError("frame size must be positive")
    return min(int(width), int(height)) / REFERENCE_DIMENSION


def frame_for_aspect(aspect: str, base: int = REFERENCE_DIMENSION) -> tuple[int, int]:
    """A representative frame (w, h) for an aspect string at reference size.

    The smaller dimension is ``base`` (1080), so scale_factor of the
    returned frame is exactly 1.0. Raises ValueError on a bad aspect.
    """
    text = str(aspect).strip()
    if text.casefold() == "custom":
        raise ValueError("a custom aspect needs an explicit frame size")
    try:
        aw, ah = (int(part) for part in text.split(":"))
    except ValueError:
        raise ValueError(f"aspect {aspect!r} is not in W:H form") from None
    if aw <= 0 or ah <= 0:
        raise ValueError(f"aspect {aspect!r} must be positive")
    if aw >= ah:
        return int(round(base * aw / ah)), base
    return base, int(round(base * ah / aw))


def apply_platform_to_style(
    style: dict,
    platform: dict,
    width: int,
    height: int,
    locked_keys: set[str] | frozenset[str] = frozenset(),
) -> tuple[dict, dict]:
    """Adjust a caption style's size/margins for a platform + frame.

    Returns (new_style, record). Deterministic rules:
    - font_size is scaled by ``scale_factor(width, height)`` (rounded,
      minimum 12) unless "font_size" is locked;
    - margin_v is raised to at least ``height * bottom_clearance``
      (never lowered) unless "margin_v" is locked;
    - margin_l / margin_r are set to ``width * side_clearance``
      (minimum 8) unless locked (recorded under the key that was
      skipped: "margin_l"/"margin_r" locks, or "margin_v" lock does
      not cover them).
    The record names before/after values and anything skipped for a
    lock, so the adjustment is never silent.
    """
    validate_platform(platform)
    out = dict(style or {})
    factor = scale_factor(width, height)
    record: dict = {
        "platform_id": platform["id"],
        "platform_name": platform["name"],
        "aspect": platform["aspect"],
        "frame": {"width": int(width), "height": int(height)},
        "scale_factor": round(factor, 4),
        "skipped_due_to_lock": [],
    }
    if out.get("font_size") is not None:
        before = int(out["font_size"])
        if "font_size" in locked_keys:
            record["skipped_due_to_lock"].append("font_size")
            record["font_size"] = {"before": before, "after": before, "locked": True}
        else:
            after = max(12, int(round(before * factor)))
            out["font_size"] = after
            record["font_size"] = {"before": before, "after": after}
    min_margin_v = int(round(int(height) * float(platform["bottom_clearance"])))
    before_v = int(out.get("margin_v") or 0)
    if "margin_v" in locked_keys:
        record["skipped_due_to_lock"].append("margin_v")
        record["margin_v"] = {"before": before_v, "after": before_v, "platform_minimum": min_margin_v, "locked": True}
    else:
        after_v = max(before_v, min_margin_v)
        out["margin_v"] = after_v
        record["margin_v"] = {"before": before_v, "after": after_v, "platform_minimum": min_margin_v}
    side = max(8, int(round(int(width) * float(platform["side_clearance"]))))
    for key in ("margin_l", "margin_r"):
        before = out.get(key)
        if key in locked_keys:
            record["skipped_due_to_lock"].append(key)
            record[key] = {"before": before, "after": before, "locked": True}
        else:
            out[key] = side
            record[key] = {"before": before, "after": side}
    out["platform"] = platform["id"]
    return out, record
