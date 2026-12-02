from __future__ import annotations

from splice.planner import reframe_size


PRESETS = {
    "youtube-shorts": {
        "id": "youtube-shorts",
        "label": "YouTube Shorts",
        "aspect_w": 9,
        "aspect_h": 16,
        "targets": [(1080, 1920), (1440, 2560), (2160, 3840)],
        "target_ms": 20000,
        "max_ms": 60000,
        "fps": None,
    },
    "reels": {
        "id": "reels",
        "label": "Instagram Reels",
        "aspect_w": 9,
        "aspect_h": 16,
        "targets": [(1080, 1920), (1440, 2560), (2160, 3840)],
        "target_ms": 20000,
        "max_ms": 90000,
        "fps": None,
    },
    "tiktok": {
        "id": "tiktok",
        "label": "TikTok",
        "aspect_w": 9,
        "aspect_h": 16,
        "targets": [(1080, 1920), (1440, 2560), (2160, 3840)],
        "target_ms": 20000,
        "max_ms": 60000,
        "fps": None,
    },
    "custom": {
        "id": "custom",
        "label": "Custom",
        "aspect_w": 9,
        "aspect_h": 16,
        "targets": [(1080, 1920), (1440, 2560), (2160, 3840)],
        "target_ms": 20000,
        "max_ms": 180000,
        "fps": None,
    },
}


def list_presets() -> list[dict]:
    return [dict(item) for item in PRESETS.values()]


def get_preset(platform_id: str) -> dict:
    if platform_id not in PRESETS:
        raise ValueError("unknown platform preset")
    return dict(PRESETS[platform_id])


def fit_frame(
    src_w: int,
    src_h: int,
    fps_num: int,
    fps_den: int,
    platform_id: str,
    allow_upscale: bool = False,
    custom_width: int | None = None,
    custom_height: int | None = None,
    custom_fps: str | None = None,
) -> dict:
    preset = get_preset(platform_id)
    native_w, native_h = reframe_size(src_w, src_h, int(preset["aspect_w"]), int(preset["aspect_h"]))
    offered = [(w, h) for w, h in preset["targets"] if native_w >= w and native_h >= h]
    width, height = native_w, native_h
    upscale = False
    note = None
    if offered:
        width, height = offered[-1]
    elif preset["targets"]:
        ladder = ", ".join(f"{w}×{h}" for w, h in preset["targets"])
        note = f"Source is smaller than {ladder}, so the export is {native_w}×{native_h}. Upscale was not applied."
    if platform_id == "custom" and custom_width and custom_height:
        width, height = _even(custom_width), _even(custom_height)
        if (width > native_w or height > native_h) and not allow_upscale:
            width, height = native_w, native_h
            note = f"The custom size is larger than the source. The export stays {native_w}×{native_h} until upscale is turned on."
    if allow_upscale and not offered and preset["targets"] and platform_id != "custom":
        width, height = preset["targets"][0]
        if width > native_w or height > native_h:
            upscale = True
            note = f"This export upscales to {width}×{height} because you turned upscale on."
    if allow_upscale and platform_id == "custom" and custom_width and custom_height:
        width, height = _even(custom_width), _even(custom_height)
        if width > native_w or height > native_h:
            upscale = True
            note = f"This export upscales to {width}×{height} because you turned upscale on."
    fps_text = custom_fps or preset.get("fps")
    if fps_text:
        num, den = _parse_fps(str(fps_text), fps_num, fps_den)
    else:
        num, den = max(1, int(fps_num or 25)), max(1, int(fps_den or 1))
    return {
        "platform_id": platform_id,
        "label": preset["label"],
        "aspect": f"{preset['aspect_w']}:{preset['aspect_h']}",
        "width": width,
        "height": height,
        "fps_num": num,
        "fps_den": den,
        "target_ms": int(preset["target_ms"]),
        "max_ms": int(preset["max_ms"]),
        "upscale": upscale,
        "note": note,
        "offered": [{"width": w, "height": h} for w, h in offered],
    }


def _even(value: int) -> int:
    value = int(value)
    value -= value % 2
    return max(2, value)


def _parse_fps(text: str, fallback_num: int, fallback_den: int) -> tuple[int, int]:
    if "/" in text:
        num, den = text.split("/", 1)
        return max(1, int(float(num))), max(1, int(float(den)))
    value = float(text)
    if value <= 0:
        return fallback_num, fallback_den
    return int(round(value)), 1
