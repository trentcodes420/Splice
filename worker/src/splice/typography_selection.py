"""AI typography selection for Splice (typography spec section 6).

Deterministic first, model second. ``select_typography`` chooses a
typography profile (Stage 5 tables: game / genre / non-gaming
category), a caption preset (Stage 6 catalogue) and a platform
profile (section 14) from an editing context, using explicit,
inspectable scoring rules. **Every choice records its rationale** —
a list of {rule, detail, score} entries — so no pick is silent or
random: same context in, same selection out, and the record says why.

Rules honoured here (spec section 6):
- at most 2–3 primary font families per project by default: the
  project family set is [caption preset family, profile primary,
  profile secondary]; the profile's special-effects family joins the
  set only when the caption family already is the profile primary,
  otherwise it is recorded as reserved, not used;
- per-speaker caption variants when speaker_count > 1: same family
  and preset, distinct primary colours from a fixed palette;
- locked user settings are NEVER overridden: a lock on preset_id,
  font_family, color, highlight_color, outline_color, font_size,
  margin_v, margin_l, margin_r or animations fills only the unlocked
  slots, is applied last, and is recorded in ``locks_respected``;
  platform size/margin adjustment likewise skips locked keys;
- an optional model advisor (any callable, e.g. backed by the local
  Ollama client the planner uses) may *advise*: its answer is
  recorded in ``advisory`` and never changes the deterministic
  selection. Fast mode — no advisor — is fully functional.
"""
from __future__ import annotations

from . import caption_presets, platform_profiles, typography_profiles

MAX_FAMILIES = 3

# Tone -> genre/category vocabulary of the Stage 5 profile tables.
TONE_GENRES: dict[str, list[str]] = {
    "horror": ["horror", "psychological horror", "indie horror"],
    "comedy": ["multiplayer comedy", "funny moments"],
    "funny": ["multiplayer comedy", "funny moments"],
    "competitive": ["competitive montages", "tactical fps", "military fps"],
    "esports": ["competitive montages", "tactical fps"],
    "cinematic": ["cinematic gameplay"],
    "educational": ["gaming tutorials"],
    "news": ["gaming news"],
    "documentary": ["gaming documentaries"],
    "chill": ["lo-fi music"],
    "relaxed": ["lo-fi music"],
}

# Tone -> preferred caption preset category (Stage 6 catalogue names).
TONE_PRESET_CATEGORIES: dict[str, str] = {
    "horror": "horror",
    "comedy": "comedy",
    "funny": "comedy",
    "competitive": "esports",
    "esports": "esports",
    "cinematic": "cinematic",
    "educational": "education",
    "news": "news",
    "documentary": "documentary",
    "hype": "viral gaming",
    "energetic": "viral gaming",
}

VERTICAL_PLATFORMS = {"youtube-shorts", "tiktok", "instagram-reels", "instagram-stories"}

# Distinct speaker colours, cycled deterministically. Speaker 1 keeps
# the selected style's own colour; speakers 2+ take palette entries.
SPEAKER_PALETTE = ["#FFD500", "#7CFC00", "#00E5FF", "#FF8A00", "#FF6EC7", "#B388FF"]

LOCKABLE_STYLE_KEYS = (
    "font_family", "color", "highlight_color", "outline_color",
    "font_size", "margin_v", "margin_l", "margin_r", "animations",
)


def _norm(text) -> str:
    return " ".join(str(text or "").casefold().split())


def _entry(rule: str, detail: str, score: int = 0) -> dict:
    return {"rule": rule, "detail": detail, "score": score}


def _profile_score(profile: dict, context: dict) -> tuple[int, list[dict]]:
    """Score one profile against the context; rationale per matched rule."""
    score = 0
    why: list[dict] = []
    game = _norm(context.get("game"))
    genre = _norm(context.get("genre"))
    category = _norm(context.get("category"))
    tone = _norm(context.get("tone"))
    genres = [_norm(g) for g in profile.get("genres") or []]
    categories = [_norm(c) for c in profile.get("categories") or []]
    if game and profile.get("game") and _norm(profile["game"]) == game:
        score += 100
        why.append(_entry("game_exact", f"profile is the game profile for {profile['game']!r}", 100))
    if genre:
        if genre in genres:
            score += 60
            why.append(_entry("genre_match", f"profile genres include {genre!r}", 60))
        elif genre in categories:
            score += 50
            why.append(_entry("category_as_genre", f"profile categories include {genre!r}", 50))
    if category and category in categories:
        score += 50
        why.append(_entry("category_match", f"profile categories include {category!r}", 50))
    if tone:
        for wanted in TONE_GENRES.get(tone, []):
            if wanted in genres or wanted in categories:
                score += 40
                why.append(_entry("tone_match", f"tone {tone!r} maps to {wanted!r}, which this profile carries", 40))
                break
        if profile.get("game") and tone in genres:
            score += 10
            why.append(_entry("tone_genre_on_game", f"game profile also carries the {tone!r} genre tag", 10))
    return score, why


_KIND_ORDER = {"game": 0, "genre": 1, "category": 2, "custom": 3}


def _choose_profile(profiles: list[dict], context: dict, rationale: list[dict]) -> dict:
    scored = []
    for profile in profiles:
        score, why = _profile_score(profile, context)
        if score > 0:
            scored.append((score, profile, why))
    if not scored:
        fallback = typography_profiles.find_by_genre(profiles, "Gaming reviews")
        chosen = fallback[0] if fallback else profiles[0]
        rationale.append(
            _entry(
                "fallback_default",
                "no game/genre/category/tone rule matched any profile; using the neutral "
                f"{chosen['name']!r} profile (clean creator typography) rather than guessing",
                0,
            )
        )
        return chosen
    scored.sort(key=lambda item: (-item[0], _KIND_ORDER.get(item[1].get("kind"), 9), item[1]["id"]))
    score, chosen, why = scored[0]
    rationale.extend(why)
    rationale.append(_entry("profile_selected", f"{chosen['name']!r} won with score {score}", score))
    return chosen


def _preset_candidates(category: str) -> list[dict]:
    return [p for p in caption_presets.list_presets() if p["category"] == category]


def _choose_preset(profile: dict, context: dict, platform_id: str, rationale: list[dict]) -> dict:
    tone = _norm(context.get("tone"))
    genre = _norm(context.get("genre"))
    speaker_count = int(context.get("speaker_count") or 1)
    category = None
    rule = ""
    if tone in TONE_PRESET_CATEGORIES:
        category = TONE_PRESET_CATEGORIES[tone]
        rule = f"tone {tone!r} prefers the {category!r} preset category"
    elif platform_id in VERTICAL_PLATFORMS:
        category = "viral gaming"
        rule = f"vertical platform {platform_id!r} with no tone prefers the 'viral gaming' preset category"
    elif genre in ("tactical fps", "military fps"):
        category = "fps tactical"
        rule = f"genre {genre!r} prefers the 'fps tactical' preset category"
    elif speaker_count > 1:
        category = "speaker"
        rule = "multiple speakers with no tone prefer the 'speaker' preset category"
    else:
        category = "clean subtitles"
        rule = "long-form default: the 'clean subtitles' preset category"
    candidates = _preset_candidates(category)
    if not candidates:
        category = "clean subtitles"
        candidates = _preset_candidates(category)
        rule += f"; that category is empty, falling back to 'clean subtitles'"
    primary = profile["fonts"]["primary"]["family"]
    font_match = [p for p in candidates if p["style"].get("font_family") == primary]
    if font_match:
        chosen = font_match[0]
        rationale.append(_entry("preset_category", rule, 50))
        rationale.append(
            _entry("preset_font_match", f"preset {chosen['id']!r} uses {primary!r}, the profile's primary family", 20)
        )
    else:
        chosen = candidates[0]
        rationale.append(_entry("preset_category", rule, 50))
        rationale.append(
            _entry("preset_first_in_category", f"no {category!r} preset uses the profile primary {primary!r}; took the catalogue's first, {chosen['id']!r}", 0)
        )
    rationale.append(_entry("preset_selected", f"caption preset {chosen['id']!r} ({chosen['name']})", 70 if font_match else 50))
    return chosen


def _apply_locks(style: dict, locks: dict, rationale: list[dict]) -> list[str]:
    respected: list[str] = []
    for key in LOCKABLE_STYLE_KEYS:
        if key in locks and locks[key] is not None:
            style[key] = locks[key]
            respected.append(key)
            rationale.append(_entry("lock_respected", f"user locked {key!r}; selection did not override it"))
    if "preset_id" in locks and locks["preset_id"] is not None:
        respected.append("preset_id")
    return respected


def select_typography(
    context: dict,
    *,
    profiles: list[dict] | None = None,
    advisor=None,
) -> dict:
    """Select profile + preset + platform-adjusted caption style.

    ``context`` keys (all optional): game, genre, category, tone,
    platform (id or name), platform_overrides (dict), aspect_ratio,
    width, height (frame the style will render at; derived from the
    platform aspect at the 1080p reference when omitted),
    speaker_count, locks (dict of locked style keys / preset_id).

    ``advisor`` is an optional callable taking (context, candidate
    profile dicts) and returning {"profile_id": ..., "reason": ...};
    its answer is recorded as advisory only.
    """
    context = dict(context or {})
    profiles = profiles if profiles is not None else typography_profiles.seed_profiles()
    locks = dict(context.get("locks") or {})
    rationale: list[dict] = []

    platform = platform_profiles.get_platform(
        str(context.get("platform") or "youtube-longform"), context.get("platform_overrides")
    )
    rationale.append(_entry("platform", f"platform {platform['id']!r} ({platform['aspect']}) safe areas applied as data"))

    profile = _choose_profile(profiles, context, rationale)

    if locks.get("preset_id"):
        preset = caption_presets.get_preset(str(locks["preset_id"]))
        rationale.append(_entry("lock_respected", f"user locked preset_id {preset['id']!r}; category rules were not consulted"))
        locks_respected = ["preset_id"]
    else:
        preset = _choose_preset(profile, context, platform["id"], rationale)
        locks_respected = []

    # Caption style: the preset's style, with the family-cap rule.
    style = dict(preset["style"])
    style["preset_id"] = preset["id"]
    if preset.get("animations"):
        style["animations"] = [dict(a) for a in preset["animations"]]
    preset_family = style.get("font_family")
    profile_families = [profile["fonts"][slot]["family"] for slot in ("primary", "secondary", "special")]
    families: list[str] = []
    for family in [preset_family, profile_families[0], profile_families[1]]:
        if family and family not in families:
            families.append(family)
    if preset_family == profile_families[0] and profile_families[2] not in families:
        families.append(profile_families[2])
        rationale.append(_entry("family_cap", "preset family is the profile primary, so the special-effects family fits the 3-family cap"))
    elif profile_families[2] not in families:
        rationale.append(
            _entry(
                "family_cap",
                f"project families capped at {MAX_FAMILIES}: caption {preset_family!r} + profile primary/secondary; "
                f"special-effects family {profile_families[2]!r} is reserved for overlays, not a default family",
            )
        )
    families = families[:MAX_FAMILIES]

    # Platform adjustment at the render frame (skips locked keys).
    if context.get("width") and context.get("height"):
        width, height = int(context["width"]), int(context["height"])
    elif str(context.get("aspect_ratio") or platform["aspect"]).casefold() != "custom":
        width, height = platform_profiles.frame_for_aspect(str(context.get("aspect_ratio") or platform["aspect"]))
    else:
        width, height = 1920, 1080
    locked_keys = {key for key in locks if key in LOCKABLE_STYLE_KEYS}
    style, platform_record = platform_profiles.apply_platform_to_style(style, platform, width, height, locked_keys)
    if platform_record["skipped_due_to_lock"]:
        rationale.append(
            _entry("lock_respected", f"platform adjustment skipped locked keys: {', '.join(platform_record['skipped_due_to_lock'])}")
        )

    # Locks last: a locked value is the final word on its slot.
    locks_respected += _apply_locks(style, locks, rationale)
    if locks.get("font_family"):
        families = [locks["font_family"]] + [f for f in families if f != locks["font_family"]]
        families = families[:MAX_FAMILIES]
        rationale.append(_entry("family_cap", f"locked family {locks['font_family']!r} heads the project family set (cap {MAX_FAMILIES})"))

    # Per-speaker variants: same family/preset, distinct colours.
    speaker_styles: dict[str, dict] = {}
    speaker_count = int(context.get("speaker_count") or 1)
    if speaker_count > 1:
        for index in range(speaker_count):
            variant = dict(style)
            if index > 0:
                variant["color"] = SPEAKER_PALETTE[(index - 1) % len(SPEAKER_PALETTE)]
            variant["speaker"] = index + 1
            speaker_styles[f"speaker_{index + 1}"] = variant
        rationale.append(
            _entry(
                "speaker_variants",
                f"{speaker_count} speakers: same family and preset, distinct caption colours "
                f"(speaker 1 keeps the selected colour; speakers 2+ cycle the palette)",
            )
        )

    advisory = None
    if advisor is not None:
        try:
            advice = advisor(context, profiles)
        except Exception as exc:  # advisory must never break selection
            advice = {"error": str(exc)}
        if isinstance(advice, dict):
            advisory = {
                "profile_id": advice.get("profile_id"),
                "reason": advice.get("reason") or advice.get("error") or "",
                "agrees_with_deterministic": advice.get("profile_id") == profile["id"],
                "applied": False,
            }
            rationale.append(
                _entry(
                    "model_advisory",
                    f"advisor suggested {advice.get('profile_id')!r} ({advisory['reason']}); "
                    "recorded only — the deterministic selection stands",
                )
            )

    return {
        "profile": profile,
        "preset": preset,
        "caption_style": style,
        "speaker_styles": speaker_styles,
        "families": families,
        "platform": platform,
        "platform_adjustment": platform_record,
        "rationale": rationale,
        "locks_respected": sorted(set(locks_respected)),
        "advisory": advisory,
    }
