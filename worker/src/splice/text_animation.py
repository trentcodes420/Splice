"""Text animation engine for Splice captions (typography spec section 11).

Named, parameterized animations rendered as ASS override tags for the
existing libass caption path in ``render.py``. Every animation carries
editable ``duration_ms`` / ``intensity`` / ``delay_ms`` / ``easing``
parameters and an ``entrance`` / ``continuous`` / ``exit`` phase, and
can be combined (entrance + exit at minimum).

Honesty rule: where libass/ASS cannot faithfully express an animation,
the entry's ``approximation`` field says so and the builder emits the
closest honest approximation instead of claiming the real effect.
Per-unit animations (typewriter, staggers, karaoke, wave, scatter)
transform the event text itself; see ``build_unit_text``.
"""
from __future__ import annotations

EASINGS = ("linear", "ease-in", "ease-out", "ease-in-out")
_ACCEL = {"linear": 1.0, "ease-in": 1.8, "ease-out": 0.45, "ease-in-out": 1.0}
PHASES = ("entrance", "continuous", "exit")
SCOPES = ("layer", "line", "word", "character")

# name -> (phases, scopes, unit_mode, approximation)
_DEFS: dict[str, tuple[tuple[str, ...], tuple[str, ...], str | None, str | None]] = {
    "fade": (("entrance", "exit"), ("layer", "line", "word", "character"), None, None),
    "slide": (("entrance", "exit"), ("layer", "line"), None,
              "Slides the whole text layer with \\move; per-unit slides are not expressible in one ASS event."),
    "scale": (("entrance", "exit"), ("layer",), None, None),
    "pop": (("entrance",), ("layer", "word"), None, None),
    "bounce": (("entrance",), ("layer",), None, None),
    "elastic_bounce": (("entrance",), ("layer",), None,
                       "Elasticity is approximated with decaying scale keyframes; ASS has no spring solver."),
    "overshoot": (("entrance",), ("layer",), None, None),
    "shake": (("entrance", "continuous"), ("layer",), None, None),
    "camera_shake": (("continuous",), ("layer",), None,
                     "True camera shake moves the video frame; this shakes the text layer only (rotation + scale jitter)."),
    "rotation": (("entrance", "exit"), ("layer",), None, None),
    "spin": (("entrance", "continuous"), ("layer",), None, None),
    "glitch": (("entrance", "continuous"), ("layer",), None,
               "Approximation: rapid rotation/skew steps plus outline-colour flicker; no frame tearing."),
    "rgb_split": (("entrance", "continuous"), ("layer",), None,
                  "Approximation: alternating red/blue outline colour with micro-jitter. A true RGB split needs three layered events, which a single caption event cannot do."),
    "flicker": (("entrance", "continuous"), ("layer",), None, None),
    "typewriter": (("entrance",), ("character",), "typewriter", None),
    "digital_typing": (("entrance",), ("character",), "typewriter",
                       "Uses the typewriter reveal with a block-cursor underscore appended; no per-glyph terminal phosphor effect."),
    "pixel_reveal": (("entrance",), ("layer",), None,
                     "Approximation: stepped blur+scale reveal. True pixelation needs a video filter pass, not ASS."),
    "blur_reveal": (("entrance", "exit"), ("layer",), None, None),
    "tracking_reveal": (("entrance", "exit"), ("layer", "line"), None, None),
    "character_stagger": (("entrance",), ("character",), "stagger_character", None),
    "word_stagger": (("entrance",), ("word",), "stagger_word", None),
    "line_stagger": (("entrance",), ("line",), "stagger_line", None),
    "karaoke": (("continuous",), ("word", "character"), "karaoke",
                "Uses the caption's word timings when present; otherwise splits the caption duration evenly across words."),
    "progressive_highlight": (("continuous",), ("word",), "progressive",
                              "Words are highlighted in equal time slices; without word timings the pacing is uniform, not speech-aware."),
    "wipe": (("entrance", "exit"), ("layer", "line"), None,
             "Implemented with an animated rectangular \\clip; shaped/mask wipes are approximated by the rectangle."),
    "mask_reveal": (("entrance",), ("layer",), None,
                    "Approximation: an animated centred \\clip rectangle; arbitrary alpha masks are not expressible in ASS."),
    "stretch": (("entrance", "exit"), ("layer",), None, None),
    "squash": (("entrance", "exit"), ("layer",), None, None),
    "stamp": (("entrance",), ("layer", "word"), None, None),
    "slam": (("entrance",), ("layer",), None, None),
    "impact": (("entrance",), ("layer",), None, None),
    "pulse": (("continuous",), ("layer",), None,
              "ASS \\t interpolates once per segment, so looping is approximated with chained scale segments."),
    "breathing": (("continuous",), ("layer",), None,
                  "Looping is approximated with chained scale segments (see pulse)."),
    "floating": (("continuous",), ("layer",), None,
                 "Approximation: chained rotation sway. ASS \\move supports a single straight path, so a looping vertical float cannot be expressed directly."),
    "wave": (("continuous",), ("character",), "wave",
             "Per-character vertical wave is approximated with staggered per-character scale/rotation pulses; ASS has no per-character position offsets."),
    "swing": (("continuous", "entrance"), ("layer",), None,
              "Looping is approximated with chained rotation segments."),
    "neon_flicker": (("entrance", "continuous"), ("layer",), None,
                     "Approximation: alpha and outline-colour flicker steps; no true glow falloff."),
    "vhs_distortion": (("entrance", "continuous"), ("layer",), None,
                       "Approximation: rotation jitter plus blur flicker; no scanline/tracking artefacts."),
    "chromatic_aberration": (("entrance", "continuous"), ("layer",), None,
                             "Approximation: subtle outline-colour cycling with micro scale offset; a true channel split needs layered events."),
    "cinematic_reveal": (("entrance",), ("layer", "line"), None, None),
    "motion_trails": (("entrance", "exit"), ("layer",), None,
                      "Approximation: blur plus an enlarged soft shadow as the 'trail'; no echoed glyph copies in one event."),
    "text_scattering": (("entrance",), ("character",), "scatter",
                        "Per-character convergence from deterministic pseudo-random rotation/scale offsets; ASS cannot offset characters in position, so scatter is rotational/scale only."),
}

ANIMATIONS: dict[str, dict] = {
    name: {
        "name": name,
        "phases": list(phases),
        "scopes": list(scopes),
        "unit_mode": unit_mode,
        "approximation": approximation,
    }
    for name, (phases, scopes, unit_mode, approximation) in _DEFS.items()
}

DEFAULTS = {"duration_ms": 400, "intensity": 1.0, "delay_ms": 0, "easing": "ease-out", "phase": "entrance"}


def validate_animation(entry: dict) -> dict:
    """Validate and normalize one animation spec; raises ValueError."""
    if not isinstance(entry, dict) or not entry.get("name"):
        raise ValueError("animation entry needs a name")
    name = str(entry["name"]).strip().lower()
    if name not in ANIMATIONS:
        raise ValueError(f"text animation {entry['name']} is not implemented")
    out = {"name": name}
    phase = str(entry.get("phase") or DEFAULTS["phase"]).strip().lower()
    if phase not in PHASES:
        raise ValueError(f"text animation {name}: phase {phase!r} is not one of {PHASES}")
    if phase not in ANIMATIONS[name]["phases"]:
        raise ValueError(f"text animation {name} does not support the {phase} phase")
    out["phase"] = phase
    duration = int(entry["duration_ms"] if entry.get("duration_ms") is not None else DEFAULTS["duration_ms"])
    if duration <= 0:
        raise ValueError(f"text animation {name}: duration_ms must be positive")
    out["duration_ms"] = duration
    intensity = float(entry.get("intensity") if entry.get("intensity") is not None else DEFAULTS["intensity"])
    if not 0 < intensity <= 3:
        raise ValueError(f"text animation {name}: intensity must be in (0, 3]")
    out["intensity"] = intensity
    delay = int(entry.get("delay_ms") or 0)
    if delay < 0:
        raise ValueError(f"text animation {name}: delay_ms must not be negative")
    out["delay_ms"] = delay
    easing = str(entry.get("easing") or DEFAULTS["easing"]).strip().lower()
    if easing not in EASINGS:
        raise ValueError(f"text animation {name}: easing {easing!r} is not one of {EASINGS}")
    out["easing"] = easing
    return out


def validate_animations(entries: list[dict]) -> list[dict]:
    return [validate_animation(entry) for entry in entries or []]


def _window(anim: dict, duration_ms: int) -> tuple[int, int]:
    dur = anim["duration_ms"]
    if anim["phase"] == "exit":
        return max(0, duration_ms - dur), duration_ms
    start = anim["delay_ms"]
    if anim["phase"] == "continuous":
        return start, max(start + 1, duration_ms)
    return start, min(duration_ms, start + dur)


def _t(t0: int, t1: int, tags: str, easing: str = "ease-out") -> str:
    accel = _ACCEL.get(easing, 1.0)
    if accel == 1.0:
        return rf"\t({t0},{t1},{tags})"
    return rf"\t({t0},{t1},{accel},{tags})"


def _chain(anim: dict, t0: int, t1: int, stops: list[float], tag_fn) -> str:
    """Chained \\t segments through fractional stops of a value range."""
    if t1 <= t0:
        t1 = t0 + 1
    parts = []
    span = t1 - t0
    for i in range(len(stops) - 1):
        a = t0 + int(span * i / (len(stops) - 1))
        b = t0 + int(span * (i + 1) / (len(stops) - 1))
        parts.append(_t(a, max(a + 1, b), tag_fn(stops[i + 1]), anim["easing"]))
    return tag_fn(stops[0]) + "".join(parts)


def _steps(anim: dict, t0: int, t1: int, count: int, tag_fn) -> str:
    if t1 <= t0:
        t1 = t0 + 1
    parts = []
    for i in range(count):
        a = t0 + int((t1 - t0) * i / count)
        b = t0 + int((t1 - t0) * (i + 1) / count)
        parts.append(_t(a, max(a + 1, b), tag_fn(i), "linear"))
    return "".join(parts)


def _scale(value: float) -> str:
    return rf"\fscx{value:.0f}\fscy{value:.0f}"


def _layer_overrides(anim: dict, t0: int, t1: int, duration_ms: int, width: int, height: int, margin_v: int) -> str:
    name = anim["name"]
    inten = anim["intensity"]
    easing = anim["easing"]
    if name == "fade":
        if anim["phase"] == "exit":
            return rf"\1a&H00&" + _t(t0, t1, r"\1a&HFF&", easing)
        return rf"\1a&HFF&" + _t(t0, t1, r"\1a&H00&", easing)
    if name == "slide":
        end_y = height - margin_v
        off = int(60 * inten)
        if anim["phase"] == "exit":
            return rf"\move({width // 2},{end_y},{width // 2},{end_y + off},{t0},{t1})"
        return rf"\move({width // 2},{end_y + off},{width // 2},{end_y},{t0},{t1})"
    if name == "scale":
        start = 50 if anim["phase"] == "entrance" else 100
        end = 100 if anim["phase"] == "entrance" else 50
        return _scale(start) + _t(t0, t1, _scale(end), easing)
    if name == "pop":
        return r"\fscx60\fscy60" + _t(t0, t1, r"\fscx100\fscy100", easing)
    if name == "bounce":
        over = 100 + 15 * inten
        under = 100 - 8 * inten
        mid = t0 + (t1 - t0) // 2
        return _scale(over) + _t(t0, mid, _scale(under), easing) + _t(mid, t1, _scale(100), easing)
    if name == "elastic_bounce":
        stops = [100 + 30 * inten, 100 - 15 * inten, 100 + 10 * inten, 100 - 5 * inten, 100 + 2 * inten, 100.0]
        return _chain(anim, t0, t1, stops, _scale)
    if name == "overshoot":
        return _scale(100 + 20 * inten) + _t(t0, t1, _scale(100), easing)
    if name in ("shake", "camera_shake"):
        amp = (2 if name == "shake" else 3) * inten
        extra = (lambda v: rf"\frz{v:.0f}\fscx{100 + abs(v):.0f}") if name == "camera_shake" else (lambda v: rf"\frz{v:.0f}")
        stops = [amp, -amp, amp * 0.7, -amp * 0.7, amp * 0.4, 0.0]
        return _chain(anim, t0, t1, stops, extra)
    if name == "rotation":
        start = 30 * inten if anim["phase"] == "entrance" else 0
        end = 0 if anim["phase"] == "entrance" else -30 * inten
        return rf"\frz{start:.0f}" + _t(t0, t1, rf"\frz{end:.0f}", easing)
    if name == "spin":
        turns = 360 * max(1, round(inten))
        return r"\frz0" + _t(t0, t1, rf"\frz{turns:.0f}", "linear")
    if name == "glitch":
        cols = [r"\3c&H0000FF&", r"\3c&HFF0000&", r"\3c&H00FF00&"]
        return _steps(anim, t0, t1, 6, lambda i: rf"\frz{(-1) ** i * 3 * inten:.0f}\frx{(-1) ** i * 8:.0f}" + cols[i % 3])
    if name in ("rgb_split", "chromatic_aberration"):
        cols = [r"\3c&H0000FF&", r"\3c&HFF0000&"] if name == "rgb_split" else [r"\3c&H0000CC&", r"\3c&HCC0000&"]
        amp = 1.5 * inten if name == "rgb_split" else 0.8 * inten
        return _steps(anim, t0, t1, 4, lambda i: rf"\frz{(-1) ** i * amp:.1f}" + cols[i % 2])
    if name in ("flicker", "neon_flicker"):
        prefix = r"\3c&H00FFFF&" if name == "neon_flicker" else ""
        return prefix + _steps(anim, t0, t1, 7, lambda i: rf"\1a&H{0 if i % 2 == 0 else int(160 * min(1.0, inten)) :02X}&")
    if name == "pixel_reveal":
        stops = [55.0, 70.0, 85.0, 100.0]
        return rf"\blur{8 * inten:.0f}" + _chain(anim, t0, t1, stops, lambda v: _scale(v) + rf"\blur{max(0, 8 * inten * (100 - v) / 45):.0f}")
    if name == "blur_reveal":
        start = 10 * inten if anim["phase"] == "entrance" else 0
        end = 0 if anim["phase"] == "entrance" else 10 * inten
        return rf"\blur{start:.0f}" + _t(t0, t1, rf"\blur{end:.0f}", easing)
    if name == "tracking_reveal":
        start = 18 * inten if anim["phase"] == "entrance" else 0
        end = 0 if anim["phase"] == "entrance" else 18 * inten
        return rf"\fsp{start:.0f}" + _t(t0, t1, rf"\fsp{end:.0f}", easing)
    if name == "wipe":
        if anim["phase"] == "exit":
            return rf"\clip(0,0,{width},{height})" + _t(t0, t1, rf"\clip(0,0,0,{height})", easing)
        return rf"\clip(0,0,0,{height})" + _t(t0, t1, rf"\clip(0,0,{width},{height})", easing)
    if name == "mask_reveal":
        mid = height // 2
        return rf"\clip(0,{mid},{width},{mid})" + _t(t0, t1, rf"\clip(0,0,{width},{height})", easing)
    if name == "stretch":
        return r"\fscx40\fscy120" + _t(t0, t1, r"\fscx100\fscy100", easing) if anim["phase"] == "entrance" else r"\fscx100\fscy100" + _t(t0, t1, r"\fscx40\fscy120", easing)
    if name == "squash":
        return r"\fscx130\fscy60" + _t(t0, t1, r"\fscx100\fscy100", easing) if anim["phase"] == "entrance" else r"\fscx100\fscy100" + _t(t0, t1, r"\fscx130\fscy60", easing)
    if name == "stamp":
        return _scale(100 + 200 * inten) + _t(t0, t1, _scale(100), "ease-in")
    if name == "slam":
        mid = t0 + max(1, (t1 - t0) * 3 // 4)
        return _scale(100 + 100 * inten) + _t(t0, mid, _scale(100), "ease-in") + _steps(anim, mid, t1, 3, lambda i: rf"\frz{(-1) ** i * 1.5:.1f}")
    if name == "impact":
        stops = [100 + 30 * inten, 95.0, 100.0]
        return _chain(anim, t0, t1, stops, _scale)
    if name in ("pulse", "breathing"):
        peak = 100 + (8 if name == "pulse" else 4) * inten
        cycles = max(1, (t1 - t0) // (600 if name == "pulse" else 1200))
        stops = [100.0]
        for _ in range(cycles):
            stops += [float(peak), 100.0]
        return _chain(anim, t0, t1, stops, _scale)
    if name == "floating":
        stops = [2.0 * inten, -2.0 * inten, 2.0 * inten, -2.0 * inten, 0.0]
        return _chain(anim, t0, t1, stops, lambda v: rf"\frz{v:.1f}")
    if name == "swing":
        stops = [6.0 * inten, -6.0 * inten, 4.0 * inten, -4.0 * inten, 0.0]
        return _chain(anim, t0, t1, stops, lambda v: rf"\frz{v:.1f}")
    if name == "vhs_distortion":
        return _steps(anim, t0, t1, 6, lambda i: rf"\frz{(-1) ** i * 1.2 * inten:.1f}\blur{1 if i % 3 == 0 else 0}")
    if name == "cinematic_reveal":
        return rf"\1a&HFF&\blur{6 * inten:.0f}\fsp{12 * inten:.0f}" + _t(t0, t1, r"\1a&H00&\blur0\fsp0", "ease-in-out")
    if name == "motion_trails":
        return rf"\blur{2 * inten:.0f}\shad{int(6 * inten)}" + _t(t0, t1, r"\blur0\shad0", easing)
    raise ValueError(f"text animation {name} has no layer overrides")


def build_animation(animations: list[dict], duration_ms: int, width: int, height: int, margin_v: int = 48) -> dict:
    """Validate animations and build the ASS override prefix + unit mode.

    Returns {"overrides": str, "unit_mode": str|None, "unit_animation":
    str|None}. At most one unit-mode animation is honoured (the first);
    later unit animations are ignored for text transformation but that
    is recorded in "ignored_unit_animations".
    """
    validated = validate_animations(animations)
    overrides: list[str] = []
    unit_mode = None
    unit_animation = None
    ignored: list[str] = []
    for anim in validated:
        mode = ANIMATIONS[anim["name"]]["unit_mode"]
        if mode:
            if unit_mode is None:
                unit_mode, unit_animation = mode, anim["name"]
            else:
                ignored.append(anim["name"])
            if anim["name"] == "digital_typing":
                overrides.append(r"\blur1")
            continue
        t0, t1 = _window(anim, duration_ms)
        overrides.append(_layer_overrides(anim, t0, t1, duration_ms, width, height, margin_v))
    return {
        "overrides": "".join(overrides),
        "unit_mode": unit_mode,
        "unit_animation": unit_animation,
        "ignored_unit_animations": ignored,
        "animations": validated,
    }


def _escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("{", "(").replace("}", ")").replace("\n", "\\N")


def _cs(ms: int) -> int:
    return max(1, int(round(ms / 10)))


def build_unit_text(text: str, words: list[dict] | None, unit_mode: str, unit_animation: str, duration_ms: int) -> str:
    """Build per-unit ASS text for typewriter / stagger / karaoke modes."""
    plain = str(text or "")
    if unit_mode == "typewriter":
        chars = [c for c in plain]
        if not chars:
            return ""
        per = max(10, duration_ms // max(1, len(chars)))
        parts = []
        for char in chars:
            if char == " ":
                parts.append(f"{{\\k{_cs(per)}}}")
            else:
                parts.append(f"{{\\k{_cs(per)}}}{_escape(char)}")
        if unit_animation == "digital_typing":
            parts.append("{\\alpha&H80&}_")
        return "".join(parts)
    if unit_mode in ("karaoke", "progressive"):
        timed = words or []
        if timed:
            parts = []
            cursor = 0
            for index, word in enumerate(timed):
                start, end = int(word["start_ms"]), int(word["end_ms"])
                if start > cursor:
                    parts.append(f"{{\\kf{_cs(start - cursor)}}}")
                if index:
                    parts.append(" ")
                parts.append(f"{{\\kf{_cs(max(1, end - start))}}}{_escape(str(word.get('text') or ''))}")
                cursor = max(cursor, end)
            return "".join(parts)
        units = plain.split(" ")
        if not units or not plain:
            return _escape(plain)
        per = max(10, duration_ms // len(units))
        return " ".join(f"{{\\kf{_cs(per)}}}{_escape(unit)}" for unit in units)
    if unit_mode.startswith("stagger"):
        if unit_mode == "stagger_character":
            units = list(plain)
            joiner = ""
        elif unit_mode == "stagger_line":
            units = plain.split("\n")
            joiner = "\\N"
        else:
            units = plain.split(" ")
            joiner = " "
        if not units:
            return _escape(plain)
        step = max(20, min(160, duration_ms // max(2, len(units) * 2)))
        parts = []
        for i, unit in enumerate(units):
            if i and joiner:
                parts.append(joiner)
            delay = i * step
            parts.append(f"{{\\1a&HFF&\\fscx70\\fscy70\\t({delay},{delay + 220},\\1a&H00&\\fscx100\\fscy100)}}{_escape(unit)}")
        return "".join(parts)
    if unit_mode == "wave":
        parts = []
        for i, char in enumerate(plain):
            if char == " ":
                parts.append(" ")
                continue
            delay = (i % 8) * 90
            parts.append(
                f"{{\\t({delay},{delay + 300},\\fscy115\\frz3)\\t({delay + 300},{delay + 600},\\fscy100\\frz0)}}{_escape(char)}"
            )
        return "".join(parts)
    if unit_mode == "scatter":
        parts = []
        for i, char in enumerate(plain):
            if char == " ":
                parts.append(" ")
                continue
            angle = ((i * 137) % 61) - 30
            scale = 60 + ((i * 89) % 80)
            delay = (i % 5) * 60
            parts.append(
                f"{{\\frz{angle}\\fscx{scale}\\fscy{scale}\\1a&HAA&\\t({delay},{delay + 350},\\frz0\\fscx100\\fscy100\\1a&H00&)}}{_escape(char)}"
            )
        return "".join(parts)
    return _escape(plain)
