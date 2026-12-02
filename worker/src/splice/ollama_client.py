from __future__ import annotations

import json

import httpx


class Ollama:
    def __init__(self, base: str = "http://127.0.0.1:11434"):
        self.base = base.rstrip("/")

    def tags(self) -> list[dict]:
        try:
            response = httpx.get(f"{self.base}/api/tags", timeout=3)
            response.raise_for_status()
            return response.json().get("models") or []
        except Exception:
            return []

    def reachable(self) -> bool:
        try:
            httpx.get(f"{self.base}/api/tags", timeout=2)
            return True
        except Exception:
            return False

    def chat(self, model: str, messages: list[dict], num_ctx: int = 8192, timeout: float = 180) -> dict:
        payload = {
            "model": model,
            "messages": messages,
            "stream": False,
            "format": "json",
            "options": {"num_ctx": num_ctx, "temperature": 0.2},
        }
        with httpx.Client(timeout=timeout) as client:
            response = client.post(f"{self.base}/api/chat", json=payload)
            response.raise_for_status()
            return response.json()

    def unload(self, model: str) -> None:
        try:
            httpx.post(
                f"{self.base}/api/generate",
                json={"model": model, "keep_alive": 0, "prompt": ""},
                timeout=30,
            )
        except Exception:
            return


def parse_json_content(data: dict) -> dict:
    content = ((data.get("message") or {}).get("content")) or ""
    return extract_json(content)


def extract_json(text: str) -> dict:
    cleaned = text.strip()
    if cleaned.startswith("```"):
        cleaned = cleaned.split("\n", 1)[-1]
        if cleaned.endswith("```"):
            cleaned = cleaned[: cleaned.rfind("```")]
    try:
        value = json.loads(cleaned)
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start < 0 or end <= start:
            raise ValueError("model output was not JSON")
        value = json.loads(cleaned[start : end + 1])
    if not isinstance(value, dict):
        raise ValueError("model output was not a JSON object")
    return value


DIRECTOR_SYSTEM = (
    "You adjust numeric editing thresholds for one gaming video. "
    "Return a JSON object with optional keys dead_air_tolerance_ms (integer milliseconds), "
    "zoom_per_minute (number), and reason (short string). "
    "Stay close to the given profile. Do not invent events, game mechanics, or timestamps. "
    "If the instruction says to keep silence, propose a higher dead-air tolerance."
)

REVIEWER_SYSTEM = (
    "You review one proposed threshold change. "
    'Return JSON {"accept": true or false, "reason": "..."}. '
    "Reject a change that ignores the user instruction or jumps far from the profile without a reason tied to the evidence summary."
)

VISION_SYSTEM = (
    "You are looking at still frames, not a video file. "
    "Describe only what is visible. Do not name a game unless its title is readable. "
    "Do not invent dialogue or events. "
    'Return JSON {"notes":[{"time_ms":0,"visible":"what is in the frame"}]}.'
)


def director_messages(profile: dict, analysis: dict, instruction: str) -> list[dict]:
    summary = {
        "instruction": instruction,
        "dead_air_tolerance_ms": profile["cutting"]["dead_air_tolerance_ms"],
        "zoom_per_minute": profile["camera"]["zoom_per_minute"],
        "duration_ms": analysis["duration_ms"],
        "silence_count": len(analysis.get("silences") or []),
        "cut_count": len(analysis.get("cuts_ms") or []),
        "motion_count": len(analysis.get("motion") or []),
        "modalities": analysis.get("modalities"),
        "vision_notes": (analysis.get("vision") or {}).get("notes") or [],
    }
    return [
        {"role": "system", "content": DIRECTOR_SYSTEM},
        {"role": "user", "content": json.dumps(summary)},
    ]


def reviewer_messages(profile: dict, proposal: dict, instruction: str) -> list[dict]:
    payload = {
        "instruction": instruction,
        "profile_dead_air_tolerance_ms": profile["cutting"]["dead_air_tolerance_ms"],
        "profile_zoom_per_minute": profile["camera"]["zoom_per_minute"],
        "proposal": proposal,
    }
    return [
        {"role": "system", "content": REVIEWER_SYSTEM},
        {"role": "user", "content": json.dumps(payload)},
    ]
