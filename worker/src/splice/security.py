from __future__ import annotations

import ipaddress
from pathlib import Path
from urllib.parse import urlparse

ALLOWED_REFERENCE_HOSTS = {
    "youtube.com",
    "www.youtube.com",
    "m.youtube.com",
    "youtu.be",
    "vimeo.com",
    "www.vimeo.com",
    "player.vimeo.com",
    "instagram.com",
    "www.instagram.com",
    "tiktok.com",
    "www.tiktok.com",
    "vm.tiktok.com",
}


def resolve_file(path: str) -> Path:
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise ValueError("invalid path")
    resolved = Path(path).expanduser().resolve()
    if not resolved.is_file():
        raise ValueError(f"file not found: {resolved}")
    return resolved


def resolve_import(path: str) -> Path:
    if not isinstance(path, str) or not path.strip() or "\x00" in path:
        raise ValueError("invalid path")
    resolved = Path(path).expanduser().resolve()
    if not resolved.exists():
        raise ValueError(f"path not found: {resolved}")
    return resolved


def assert_under(path: Path, root: Path) -> Path:
    resolved = path.resolve()
    base = root.resolve()
    if resolved != base and base not in resolved.parents:
        raise ValueError("path is outside the allowed directory")
    return resolved


def validate_public_url(url: str) -> str:
    if not isinstance(url, str) or not url.strip() or "\x00" in url:
        raise ValueError("invalid url")
    parsed = urlparse(url.strip())
    if parsed.scheme != "https":
        raise ValueError("only https URLs are accepted")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host or _is_ip(host):
        raise ValueError("ip addresses are not accepted")
    if host in {"localhost"} or host.endswith(".local") or host.endswith(".internal"):
        raise ValueError("local network hosts are not accepted")
    if host not in ALLOWED_REFERENCE_HOSTS:
        raise ValueError("this host is not a supported public video site")
    if parsed.username or parsed.password:
        raise ValueError("credentials in URLs are not accepted")
    return parsed.geturl()


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False
