from __future__ import annotations

import uuid
from datetime import datetime, timezone


def new_id() -> str:
    return uuid.uuid4().hex


def utcnow() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def ms_to_ffmpeg(ms: int) -> str:
    sign = "-" if ms < 0 else ""
    ms = abs(int(ms))
    seconds, milli = divmod(ms, 1000)
    return f"{sign}{seconds}.{milli:03d}"
