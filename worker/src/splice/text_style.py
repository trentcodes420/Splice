"""Professional text controls for Splice captions (typography spec §9).

Stage 8 expands the caption style model beyond the Stage 1–7 keys
(font, size, colours, outline, shadow, box, alignment, transform,
motion/animations) with the §9 controls the ASS/libass renderer can
genuinely express. Every key here is an editable, validated style
key: :func:`validate_style` range-checks a style document and raises
``ValueError`` *before any FFmpeg run* for bad values, exactly like
the font and preset gates.

Honesty rules (the codebase pattern, applied to §9):

- A control ASS/libass cannot express is **not faked**. Setting one
  of the keys in :data:`UNSUPPORTED_CONTROLS` raises a clear error
  naming the reason and the closest alternative Splice does offer.
- A control that is rendered as a *named approximation* is listed in
  :data:`APPROXIMATIONS` and surfaces in :func:`style_warnings`, so
  the substitution is recorded on the render result instead of being
  silent (same pattern as font substitutions).

Layered effects: ASS has one outline, one shadow and no glow per
event, so multiple outlines, offset/blurred shadows and outer glow
are rendered as duplicate events behind the main event (the shadow
copies use ``\\pos`` anchors computed from alignment + margins).
Gradient fill is rendered as horizontal colour bands: duplicate
events, each ``\\clip``-ed to a slice of the text block and coloured
by interpolation — discrete bands, not a continuous gradient, and
labelled as such.
"""
from __future__ import annotations

import re

from . import text_animation

# ---------------------------------------------------------------------------
# Supported controls (validated style keys added in Stage 8)
# ---------------------------------------------------------------------------

#: key -> (min, max) for scalar numeric controls.
NUMERIC_RANGES: dict[str, tuple[float, float]] = {
    "scale_x": (10, 400),          # \fscx, percent
    "scale_y": (10, 400),          # \fscy, percent
    "tracking": (-20, 100),        # \fsp, pixels of letter spacing
    "baseline_shift": (-200, 200),  # whole-event \pos anchor shift, px
    "fill_opacity": (0, 100),      # \1a from opacity percent
    "rotation": (-360, 360),       # \frz, degrees
    "skew_x": (-2, 2),             # \fax
    "skew_y": (-2, 2),             # \fay
    "edge_blur": (0, 20),          # \blur
    "edge_be": (0, 20),            # \be
    "background_opacity": (0, 100),  # box BackColour alpha
    "background_padding": (0, 60),   # box padding (see APPROXIMATIONS)
    "background_radius": (0, 60),    # degraded: recorded, not rendered
    "gradient_bands": (2, 8),
    "shadow_angle": (0, 360),
    "shadow_distance": (0, 100),
    "shadow_blur": (0, 20),
    "shadow_opacity": (0, 100),
}

COLOR_KEYS = ("gradient_from", "gradient_to", "shadow_color")

TEXT_TRANSFORMS = ("none", "uppercase", "lowercase", "capitalize", "small_caps")

ANIMATED_PROPERTIES = ("scale", "scale_x", "scale_y", "rotation", "opacity", "fill_opacity")
_ANIMATED_RANGES = {
    "scale": (10, 400), "scale_x": (10, 400), "scale_y": (10, 400),
    "rotation": (-360, 360), "opacity": (0, 100), "fill_opacity": (0, 100),
}

MAX_OUTLINES = 4
MAX_SHADOW_LAYERS = 4

#: Every style key UpdateCaption may set for the Stage 8 model
#: (supported + structured + unsupported, so unsupported keys reach
#: validation and raise instead of being silently dropped).
STYLE_KEYS = (
    *NUMERIC_RANGES.keys(),
    *COLOR_KEYS,
    "gradient_fill", "outlines", "shadow_layers", "outer_glow",
    "animated_style",
)

# ---------------------------------------------------------------------------
# Unsupported controls: setting one raises, with the reason + alternative.
# ---------------------------------------------------------------------------

UNSUPPORTED_CONTROLS: list[dict] = [
    {"key": "inner_shadow", "name": "Inner shadow",
     "reason": "ASS/libass shadows are cast outward from the glyph outline; there is no inward shadow pass.",
     "alternative": "Use shadow_layers for offset outer shadows, or outer_glow for a soft halo."},
    {"key": "inner_glow", "name": "Inner glow",
     "reason": "ASS/libass has no inward glow; glow can only be drawn behind the glyphs.",
     "alternative": "Use outer_glow (a labelled layered approximation) instead."},
    {"key": "text_on_path", "name": "Text on path",
     "reason": "ASS positions a whole event at one anchor with one rotation; it cannot lay glyphs along a curve.",
     "alternative": "Use rotation/skew for angled text, or bake path text in an external graphics tool."},
    {"key": "text_mask", "name": "Text masking",
     "reason": "ASS events cannot mask video or other layers by glyph shape (\\clip clips the text itself, not the layers beneath).",
     "alternative": "Use background box styling, or a masked overlay rendered outside the caption path."},
    {"key": "blend_mode", "name": "Blend modes",
     "reason": "ASS/libass composites caption events with normal alpha blending only; blend modes are a video-filter concept.",
     "alternative": "Adjust fill_opacity / colours; true blend modes need a separate overlay render pass."},
    {"key": "motion_blur", "name": "Motion blur",
     "reason": "libass rasterises each frame's glyphs sharply; it has no temporal blur pass for text.",
     "alternative": "edge_blur softens glyph edges statically; motion_trails (text_animation) fakes a trail with blur + shadow."},
    {"key": "outline_position", "name": "Outline position (inside/centre/outside)",
     "reason": "ASS outlines are always centred on the glyph edge; the position is not selectable.",
     "alternative": "Control outline thickness via outline / outlines; position is fixed by the format."},
    {"key": "justify", "name": "Full justification",
     "reason": "ASS alignment positions lines (left/centre/right per line); it does not stretch word spacing to justify a block.",
     "alternative": "Use alignment (1-9) and explicit line breaks."},
    {"key": "leading", "name": "Line leading / line spacing",
     "reason": "The ASS v4.00+ style record and override tags libass implements have no line-spacing field; line pitch follows the font.",
     "alternative": "Use scale_y to change glyph height, or split lines into separate caption events with their own margins."},
    {"key": "kerning", "name": "Manual kerning (pair adjustment)",
     "reason": "ASS \\fsp sets uniform tracking for the whole event; per-pair kerning values are not expressible (font kerning itself is applied by libass shaping).",
     "alternative": "Use tracking for uniform letter spacing."},
    {"key": "paragraph_spacing", "name": "Paragraph spacing",
     "reason": "A caption event is one block; ASS has no paragraph-spacing property (see leading).",
     "alternative": "Use separate caption events, or an explicit blank \\N line."},
    {"key": "per_character_style", "name": "Per-character styling (beyond animation)",
     "reason": "Static per-character colours/sizes would need one event per character with manual positioning, which ASS anchors cannot keep registered with the shaped line.",
     "alternative": "Per-character *animation* is supported via text_animation scopes (stagger/wave/scatter); word-level karaoke highlighting is supported via word timings."},
]

UNSUPPORTED_KEYS = {entry["key"] for entry in UNSUPPORTED_CONTROLS}

# ---------------------------------------------------------------------------
# Approximations: rendered, but named and recorded — never silent.
# ---------------------------------------------------------------------------

APPROXIMATIONS: list[dict] = [
    {"key": "outer_glow", "name": "Outer glow",
     "detail": "Rendered as a blurred, coloured outline copy layered behind the text. There is no radial glow falloff in ASS; the halo is the blurred outline layer."},
    {"key": "gradient_fill", "name": "Gradient fill",
     "detail": "Rendered as discrete horizontal colour bands (duplicate events, each \\clip-ed to a slice of the text block, colours interpolated). Not a continuous gradient."},
    {"key": "small_caps", "name": "Small caps",
     "detail": "Simulated: lowercase letters are drawn as uppercase glyphs at reduced scale (72%). The font's true small-cap OpenType feature (smcp) is not invoked by libass."},
    {"key": "background_padding", "name": "Background box padding",
     "detail": "libass derives BorderStyle-3 box padding from the outline thickness, so the padding value is used as the box outline thickness; padding and outline cannot be set independently for boxed captions."},
    {"key": "background_radius", "name": "Background corner radius",
     "detail": "ASS BorderStyle-3 boxes are rectangular; a corner radius cannot be rendered. The value is recorded on the style and the box renders square — a warning is recorded, the render does not fail."},
    {"key": "baseline_shift", "name": "Baseline shift",
     "detail": "Rendered as a whole-event \\pos anchor shift computed from alignment + margins. It moves the whole caption block, not individual glyph baselines."},
    {"key": "outlines", "name": "Multiple outlines",
     "detail": "Rendered as layered duplicate events, largest outline behind, smallest on the main event. Each layer is a full glyph copy, so very large stacks can soften at small sizes."},
    {"key": "shadow_layers", "name": "Multiple / blurred shadows",
     "detail": "Rendered as layered duplicate events offset by (dx, dy) with \\blur for softness. ASS's native \\shad shadow has no blur or colour of its own; the layers replace it visually."},
]

APPROXIMATION_KEYS = {entry["key"] for entry in APPROXIMATIONS}

_HEX = re.compile(r"^#[0-9A-Fa-f]{6}$")


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _check_color(value, key: str) -> str:
    if not isinstance(value, str) or not _HEX.match(value.strip()):
        raise ValueError(f"text style {key} must be a #RRGGBB colour, got {value!r}")
    return value.strip()


def _check_range(value, key: str, lo: float, hi: float) -> float:
    if not _is_number(value):
        raise ValueError(f"text style {key} must be a number, got {value!r}")
    if not lo <= float(value) <= hi:
        raise ValueError(f"text style {key} must be between {lo:g} and {hi:g}, got {value}")
    return value


def validate_style(style: dict) -> dict:
    """Validate + normalize a caption style's Stage 8 controls.

    Returns a shallow-normalized copy (structured entries validated
    and sorted for layering). Raises ValueError before render for:
    unsupported controls, out-of-range numbers, bad colours, malformed
    outlines/shadow_layers/outer_glow/animated_style entries.
    Keys from earlier stages are passed through untouched.
    """
    style = dict(style or {})
    for entry in UNSUPPORTED_CONTROLS:
        key = entry["key"]
        if style.get(key) not in (None, False, "", 0):
            raise ValueError(
                f"text control {entry['name']} ({key}) is not supported by the ASS/libass renderer: "
                f"{entry['reason']} Closest alternative: {entry['alternative']}"
            )
    for key, (lo, hi) in NUMERIC_RANGES.items():
        if key in style and style[key] is not None:
            style[key] = _check_range(style[key], key, lo, hi)
    for key in COLOR_KEYS:
        if style.get(key) is not None:
            style[key] = _check_color(style[key], key)
    # The pre-Stage-8 colour keys are validated too: the renderer used
    # to silently substitute white for a malformed colour.
    for key in ("color", "highlight_color", "outline_color", "background_color"):
        if style.get(key) is not None:
            style[key] = _check_color(style[key], key)
    if "alignment" in style and style["alignment"] is not None:
        alignment = style["alignment"]
        if not isinstance(alignment, int) or isinstance(alignment, bool) or not 1 <= alignment <= 9:
            raise ValueError(f"text style alignment must be an integer 1-9, got {alignment!r}")
    transform = style.get("text_transform")
    if transform is not None and str(transform).strip().lower() not in TEXT_TRANSFORMS:
        raise ValueError(f"text style text_transform must be one of {TEXT_TRANSFORMS}, got {transform!r}")
    # Gradient: from/to travel together; gradient_fill opts in explicitly.
    has_from, has_to = style.get("gradient_from") is not None, style.get("gradient_to") is not None
    if has_from != has_to:
        raise ValueError("text style gradient needs both gradient_from and gradient_to")
    if style.get("gradient_fill") and not has_from:
        raise ValueError("text style gradient_fill needs gradient_from and gradient_to")
    if has_from:
        style["gradient_fill"] = True
    if style.get("outlines") is not None:
        style["outlines"] = _validate_outlines(style["outlines"])
    if style.get("shadow_layers") is not None:
        style["shadow_layers"] = _validate_shadow_layers(style["shadow_layers"])
    if style.get("outer_glow") is not None:
        style["outer_glow"] = _validate_glow(style["outer_glow"])
    if style.get("animated_style") is not None:
        style["animated_style"] = _validate_animated(style["animated_style"])
    return style


def _validate_outlines(value) -> list[dict]:
    if not isinstance(value, list) or not value:
        raise ValueError("text style outlines must be a non-empty list of {width, color}")
    if len(value) > MAX_OUTLINES:
        raise ValueError(f"text style outlines supports at most {MAX_OUTLINES} layers")
    out = []
    for entry in value:
        if not isinstance(entry, dict):
            raise ValueError("text style outlines entries must be objects with width and color")
        width = _check_range(entry.get("width"), "outlines.width", 0, 30)
        colour = _check_color(entry.get("color"), "outlines.color")
        item = {"width": width, "color": colour}
        if entry.get("opacity") is not None:
            item["opacity"] = _check_range(entry["opacity"], "outlines.opacity", 0, 100)
        out.append(item)
    # Layering order: largest outline furthest back.
    out.sort(key=lambda item: -float(item["width"]))
    return out


def _validate_shadow_layers(value) -> list[dict]:
    if not isinstance(value, list) or not value:
        raise ValueError("text style shadow_layers must be a non-empty list")
    if len(value) > MAX_SHADOW_LAYERS:
        raise ValueError(f"text style shadow_layers supports at most {MAX_SHADOW_LAYERS} layers")
    out = []
    for entry in value:
        if not isinstance(entry, dict):
            raise ValueError("text style shadow_layers entries must be objects")
        item = {
            "dx": _check_range(entry.get("dx") or 0, "shadow_layers.dx", -100, 100),
            "dy": _check_range(entry.get("dy") or 0, "shadow_layers.dy", -100, 100),
            "color": _check_color(entry.get("color") or "#000000", "shadow_layers.color"),
        }
        if entry.get("opacity") is not None:
            item["opacity"] = _check_range(entry["opacity"], "shadow_layers.opacity", 0, 100)
        if entry.get("blur") is not None:
            item["blur"] = _check_range(entry["blur"], "shadow_layers.blur", 0, 20)
        out.append(item)
    return out


def _validate_glow(value) -> dict:
    if not isinstance(value, dict):
        raise ValueError("text style outer_glow must be an object {color, size, blur, opacity}")
    glow = {"color": _check_color(value.get("color") or "#FFFFFF", "outer_glow.color")}
    glow["size"] = _check_range(value.get("size") if value.get("size") is not None else 6, "outer_glow.size", 0, 30)
    if value.get("blur") is not None:
        glow["blur"] = _check_range(value["blur"], "outer_glow.blur", 0, 30)
    if value.get("opacity") is not None:
        glow["opacity"] = _check_range(value["opacity"], "outer_glow.opacity", 0, 100)
    return glow


def _validate_animated(value) -> list[dict]:
    if not isinstance(value, list) or not value:
        raise ValueError("text style animated_style must be a non-empty list")
    out = []
    for entry in value:
        if not isinstance(entry, dict):
            raise ValueError("text style animated_style entries must be objects")
        prop = str(entry.get("property") or "").strip().lower()
        if prop not in ANIMATED_PROPERTIES:
            raise ValueError(
                f"animated_style property {prop!r} cannot be animated via ASS \\t transforms; "
                f"supported: {', '.join(ANIMATED_PROPERTIES)}"
            )
        lo, hi = _ANIMATED_RANGES[prop]
        start = _check_range(entry.get("start_ms") or 0, "animated_style.start_ms", 0, 86_400_000)
        end = entry.get("end_ms")
        if end is None or not _is_number(end) or float(end) <= float(start):
            raise ValueError("animated_style end_ms must be after start_ms")
        easing = str(entry.get("easing") or "ease-out").strip().lower()
        if easing not in text_animation.EASINGS:
            raise ValueError(f"animated_style easing {easing!r} is not one of {text_animation.EASINGS}")
        out.append({
            "property": prop,
            "from": _check_range(entry.get("from"), f"animated_style[{prop}].from", lo, hi),
            "to": _check_range(entry.get("to"), f"animated_style[{prop}].to", lo, hi),
            "start_ms": int(start), "end_ms": int(end), "easing": easing,
        })
    return out


# ---------------------------------------------------------------------------
# Resolved layer specs (used by render._ass)
# ---------------------------------------------------------------------------

def shadow_layer_specs(style: dict) -> list[dict]:
    """Resolved shadow layers: explicit list, else the scalar
    angle/distance form, else []. The legacy integer ``shadow``
    (native \\shad) is separate and handled by the style record."""
    if style.get("shadow_layers"):
        return [dict(layer) for layer in style["shadow_layers"]]
    if style.get("shadow_distance") is not None or style.get("shadow_angle") is not None:
        import math

        distance = float(style.get("shadow_distance") or 0)
        angle = math.radians(float(style.get("shadow_angle") if style.get("shadow_angle") is not None else 45))
        layer = {
            "dx": round(distance * math.cos(angle)),
            "dy": round(distance * math.sin(angle)),
            "color": style.get("shadow_color") or "#000000",
        }
        if style.get("shadow_opacity") is not None:
            layer["opacity"] = style["shadow_opacity"]
        if style.get("shadow_blur") is not None:
            layer["blur"] = style["shadow_blur"]
        return [layer]
    return []


def outline_layer_specs(style: dict) -> list[dict]:
    """Outline layers for a style: the validated outlines list
    (largest first), or a single legacy ``outline`` entry, or []."""
    if style.get("outlines"):
        return [dict(entry) for entry in style["outlines"]]
    if style.get("outline"):
        return [{"width": style["outline"], "color": style.get("outline_color") or "#000000"}]
    return []


def gradient_bands(style: dict, lines: int = 1) -> list[dict] | None:
    """Discrete colour bands for the gradient approximation.

    Returns [{top_fraction, bottom_fraction, color}] over the text
    block, or None when no gradient is set. Colours interpolate
    linearly from gradient_from (top) to gradient_to (bottom).
    """
    if not style.get("gradient_fill"):
        return None
    count = int(style.get("gradient_bands") or 4)
    start = _rgb(style["gradient_from"])
    end = _rgb(style["gradient_to"])
    bands = []
    for index in range(count):
        mid = (index + 0.5) / count
        colour = tuple(round(a + (b - a) * mid) for a, b in zip(start, end))
        bands.append({
            "top_fraction": index / count,
            "bottom_fraction": (index + 1) / count,
            "color": "#%02X%02X%02X" % colour,
        })
    return bands


def _rgb(colour: str) -> tuple[int, int, int]:
    text = colour.strip().lstrip("#")
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


# ---------------------------------------------------------------------------
# ASS helpers
# ---------------------------------------------------------------------------

def fmt(value) -> str:
    """ASS numeric formatting: integers without a trailing .0."""
    number = float(value)
    if number == int(number):
        return str(int(number))
    return f"{number:.2f}".rstrip("0").rstrip(".")


def alpha_hex(opacity_percent) -> str:
    """ASS alpha (00=opaque .. FF=transparent) for an opacity percent."""
    alpha = round(255 * (1 - float(opacity_percent) / 100))
    return f"{max(0, min(255, alpha)):02X}"


def colour_tag(colour: str, opacity=None, slot: int = 1) -> str:
    """\\1c / \\3c / \\4c tag with optional alpha, colour in BGR order."""
    text = colour.strip().lstrip("#")
    red, green, blue = text[0:2], text[2:4], text[4:6]
    alpha = alpha_hex(opacity) if opacity is not None else "00"
    return rf"\{slot}c&H{alpha}{blue}{green}{red}&"


def anchor_point(style: dict, width: int, height: int) -> tuple[float, float]:
    """The (x, y) libass anchor for a caption event, from its
    alignment (numpad grid) and margins. Used for \\pos on layered
    copies and baseline shifts. Documented approximation: libass
    derives the same point from alignment + MarginL/R/V."""
    alignment = int(style.get("alignment") or 2)
    column = (alignment - 1) % 3  # 0 left, 1 centre, 2 right
    row = (alignment - 1) // 3    # 0 bottom, 1 middle, 2 top
    margin_l = int(style.get("margin_l") or 40)
    margin_r = int(style.get("margin_r") or 40)
    margin_v = int(style.get("margin_v") or 48)
    x = (margin_l, width / 2, width - margin_r)[column]
    y = (height - margin_v, height / 2, margin_v)[row]
    shift = float(style.get("baseline_shift") or 0)
    return x, y - shift


def style_overrides(style: dict, duration_ms: int) -> str:
    """Static + animated override tags for the Stage 8 scalar
    controls (everything except the layered effects, which need
    their own events, and the style-record fields)."""
    parts: list[str] = []
    if style.get("scale_x") is not None:
        parts.append(rf"\fscx{fmt(style['scale_x'])}")
    if style.get("scale_y") is not None:
        parts.append(rf"\fscy{fmt(style['scale_y'])}")
    if style.get("tracking") is not None:
        parts.append(rf"\fsp{fmt(style['tracking'])}")
    if style.get("rotation") is not None:
        parts.append(rf"\frz{fmt(-float(style['rotation']))}")
    if style.get("skew_x") is not None:
        parts.append(rf"\fax{fmt(style['skew_x'])}")
    if style.get("skew_y") is not None:
        parts.append(rf"\fay{fmt(style['skew_y'])}")
    if style.get("edge_blur") is not None:
        parts.append(rf"\blur{fmt(style['edge_blur'])}")
    if style.get("edge_be") is not None:
        parts.append(rf"\be{fmt(style['edge_be'])}")
    if style.get("fill_opacity") is not None and float(style["fill_opacity"]) < 100:
        parts.append(rf"\1a&H{alpha_hex(style['fill_opacity'])}&")
    parts.append(animated_overrides(style, duration_ms))
    return "".join(parts)


def animated_overrides(style: dict, duration_ms: int) -> str:
    """\\t transforms for animated_style entries (scale / rotation /
    opacity at minimum). Windows clamp to the caption duration."""
    parts: list[str] = []
    for entry in style.get("animated_style") or []:
        start = max(0, int(entry["start_ms"]))
        end = min(int(entry["end_ms"]), max(start + 1, int(duration_ms)))
        if end <= start:
            continue
        accel = text_animation._ACCEL.get(entry["easing"], 1.0)
        prop = entry["property"]
        if prop in ("scale", "scale_x", "scale_y"):
            tags = ""
            if prop in ("scale", "scale_x"):
                tags += rf"\fscx{fmt(entry['to'])}"
                parts.append(rf"\fscx{fmt(entry['from'])}")
            if prop in ("scale", "scale_y"):
                tags += rf"\fscy{fmt(entry['to'])}"
                parts.append(rf"\fscy{fmt(entry['from'])}")
        elif prop == "rotation":
            tags = rf"\frz{fmt(-float(entry['to']))}"
            parts.append(rf"\frz{fmt(-float(entry['from']))}")
        else:  # opacity / fill_opacity
            tags = rf"\1a&H{alpha_hex(entry['to'])}&"
            parts.append(rf"\1a&H{alpha_hex(entry['from'])}&")
        if accel == 1.0:
            parts.append(rf"\t({start},{end},{tags})")
        else:
            parts.append(rf"\t({start},{end},{accel},{tags})")
    return "".join(parts)


def style_warnings(style: dict) -> list[str]:
    """Recorded approximations/degradations a style will render
    with — surfaced on the render result, never silent."""
    warnings: list[str] = []
    if style.get("outer_glow"):
        warnings.append("text style approximation: outer_glow is rendered as a blurred coloured outline layer behind the text (no radial glow falloff in ASS)")
    if style.get("gradient_fill") or (style.get("gradient_from") and style.get("gradient_to")):
        warnings.append("text style approximation: gradient_fill is rendered as discrete horizontal colour bands, not a continuous gradient")
    if str(style.get("text_transform") or "").strip().lower() == "small_caps":
        warnings.append("text style approximation: small_caps is simulated with uppercase glyphs at reduced scale; the font's smcp feature is not invoked")
    if style.get("background_radius"):
        warnings.append("text style degraded: background_radius cannot be rendered (ASS boxes are rectangular); the box renders square")
    if style.get("background") and style.get("background_padding") is not None:
        warnings.append("text style approximation: background_padding is applied as the box outline thickness, which is how libass derives BorderStyle-3 box padding")
    if style.get("outlines") and len(style["outlines"]) > 1:
        warnings.append("text style approximation: multiple outlines are rendered as layered duplicate events, largest behind")
    if shadow_layer_specs(style):
        warnings.append("text style approximation: shadow layers are rendered as offset duplicate events (ASS's native shadow has no blur or colour)")
    if style.get("baseline_shift"):
        warnings.append("text style approximation: baseline_shift moves the whole caption block via its \\pos anchor, not individual glyph baselines")
    return warnings
