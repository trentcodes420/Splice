from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

_LOCK = threading.Lock()
_MARKER = "SPLICE_SPEECH_JSON"
_TIMEOUT_S = 180


def transcribe(path: Path, quality: str, timeout: float = _TIMEOUT_S) -> dict:
    repo = "mlx-community/whisper-large-v3" if quality == "maximum" else "mlx-community/whisper-large-v3-turbo"
    if not whisper_installed():
        return _empty(False, None, "mlx-whisper is not installed")
    src = str(Path(__file__).resolve().parents[1])
    env = os.environ.copy()
    env["PYTHONPATH"] = src + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    command = [sys.executable, "-m", "splice.asr_child", str(path), quality]
    try:
        with _LOCK:
            completed = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=timeout,
                check=False,
                env=env,
            )
    except subprocess.TimeoutExpired as exc:
        return _empty(True, repo, f"speech child timed out after {int(timeout)}s", exit_code=None, stderr=_tail(exc.stderr))
    if completed.returncode != 0:
        return _empty(
            True,
            repo,
            _tail(completed.stderr) or f"speech child exited {completed.returncode}",
            exit_code=completed.returncode,
        )
    payload = _parse(completed.stdout)
    if payload is None:
        return _empty(True, repo, "speech child returned no JSON", exit_code=0, stderr=_tail(completed.stderr))
    payload["exit_code"] = 0
    return payload


def whisper_installed() -> bool:
    try:
        return importlib.util.find_spec("mlx_whisper") is not None
    except ValueError:
        return False


def _parse(stdout: str) -> dict | None:
    if _MARKER not in stdout:
        return None
    body = stdout.split(_MARKER, 1)[1].strip()
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return None
    if not isinstance(payload, dict):
        return None
    return payload


def _empty(installed: bool, method: str | None, error: str, exit_code: int | None = None, stderr: str = "") -> dict:
    text = error if not stderr else f"{error}\n{stderr}"
    return {
        "available": False,
        "installed": installed,
        "method": method,
        "words": [],
        "segments": [],
        "text": "",
        "error": text.strip(),
        "exit_code": exit_code,
        "skipped": False,
    }


def _tail(value, limit: int = 800) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    text = str(value).strip()
    return text[-limit:]
