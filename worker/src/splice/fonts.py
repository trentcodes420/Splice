from __future__ import annotations

import hashlib
import shutil
import struct
from pathlib import Path

SUFFIXES = {".ttf", ".otf", ".ttc"}


def font_dirs(home: Path | None = None, extra: list[Path] | None = None) -> list[Path]:
    root = home or Path.home()
    dirs = [
        Path("/System/Library/Fonts"),
        Path("/Library/Fonts"),
        root / "Library" / "Fonts",
    ]
    if extra:
        dirs.extend(extra)
    return [item for item in dirs if item.is_dir()]


def catalog(home: Path | None = None, extra: list[Path] | None = None) -> list[dict]:
    faces: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for directory in font_dirs(home, extra):
        for path in sorted(directory.rglob("*")):
            if path.suffix.lower() not in SUFFIXES or not path.is_file():
                continue
            for face in read_faces(path):
                key = (face["family"].casefold(), face["style"].casefold(), str(path))
                if key in seen:
                    continue
                seen.add(key)
                face["id"] = hashlib.sha256(f"{path}:{face['family']}:{face['style']}".encode()).hexdigest()[:16]
                face["path"] = str(path)
                faces.append(face)
    faces.sort(key=lambda item: (item["family"].casefold(), item["style"].casefold()))
    return faces


def find_face(family: str, home: Path | None = None, extra: list[Path] | None = None) -> dict | None:
    wanted = family.casefold()
    matches = [item for item in catalog(home, extra) if item["family"].casefold() == wanted]
    if not matches:
        return None
    for style in ("Regular", "Roman", "Book"):
        for item in matches:
            if item["style"].casefold() == style.casefold():
                return item
    return matches[0]


def require_face(family: str, home: Path | None = None, extra: list[Path] | None = None) -> dict:
    face = find_face(family, home, extra)
    if face is None or not Path(face["path"]).is_file():
        raise ValueError(f"font {family} is not installed")
    return face


def default_family(home: Path | None = None, extra: list[Path] | None = None) -> str:
    faces = catalog(home, extra)
    if not faces:
        raise ValueError("no font is installed")
    return faces[0]["family"]


def validate_font_file(path: Path) -> list[dict]:
    """Integrity-check one font file; return its faces or raise.

    A file is valid only when a real font parser can read it:
    fontTools (TTFont/TTCollection) when it succeeds, otherwise the
    built-in name-table parser must still yield at least one named
    face (that keeps minimal hand-built test fonts acceptable while
    rejecting truncated or garbage files). Corrupt files raise a
    clear ValueError and are never copied anywhere.
    """
    path = Path(path)
    if path.suffix.lower() not in SUFFIXES:
        raise ValueError(f"{path} is not a ttf, otf, or ttc font")
    if not path.is_file() or path.stat().st_size < 12:
        raise ValueError(f"font file is corrupt or unreadable: {path}")
    parsed = False
    try:
        from fontTools.ttLib import TTCollection, TTFont

        if path.suffix.lower() == ".ttc":
            collection = TTCollection(str(path), lazy=True)
            parsed = len(collection.fonts) > 0
            collection.close()
        else:
            font = TTFont(str(path), lazy=True, recalcBBoxes=False)
            parsed = font.reader is not None and len(font.reader.tables) > 0
            font.close()
    except Exception:
        parsed = False
    try:
        faces = read_faces(path)
    except Exception:
        faces = []
    if not parsed and not faces:
        raise ValueError(f"font file is corrupt or unreadable: {path}")
    if not faces:
        raise ValueError(f"font file has no readable family name: {path}")
    return faces


def file_hash(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def import_fonts(paths: list[str], data_dir: Path, home: Path | None = None) -> list[dict]:
    dest = data_dir / "fonts"
    dest.mkdir(parents=True, exist_ok=True)
    existing_faces = catalog(home, [dest])
    installed = {Path(item["path"]).resolve() for item in existing_faces}
    # Duplicate detection runs on two keys: the file hash (identical
    # bytes already present) and family+style (the same face under a
    # different file name). A duplicate is deduped — skipped, never
    # copied twice.
    known_hashes = {file_hash(path) for path in installed if path.is_file()}
    known_faces = {(item["family"].casefold(), item["style"].casefold()) for item in existing_faces}
    for raw in paths:
        path = Path(raw).expanduser()
        if not path.exists():
            raise ValueError(f"font path does not exist: {path}")
        files = [item for item in path.rglob("*") if item.is_file() and item.suffix.lower() in SUFFIXES] if path.is_dir() else [path]
        if not files or any(item.suffix.lower() not in SUFFIXES for item in files):
            raise ValueError(f"{path} is not a ttf, otf, or ttc font")
        # Validate everything before copying anything, so a corrupt
        # file in a batch cannot leave a half-imported folder behind.
        validated = [(file, validate_font_file(file)) for file in files]
        for file, faces in validated:
            resolved = file.resolve()
            if resolved in installed or _under_catalog(resolved, home):
                continue
            digest = file_hash(file)
            face_keys = {(face["family"].casefold(), face["style"].casefold()) for face in faces}
            if digest in known_hashes or face_keys <= known_faces:
                continue
            target = dest / file.name
            if target.exists() and file_hash(target) != digest:
                target = dest / f"{file.stem}-{digest[:8]}{file.suffix}"
            if target.resolve() != resolved:
                shutil.copyfile(file, target)
            installed.add(target.resolve())
            known_hashes.add(digest)
            known_faces.update(face_keys)
    return catalog(home, [dest])


def read_faces(path: Path) -> list[dict]:
    try:
        with path.open("rb") as handle:
            return _faces(handle)
    except (OSError, ValueError):
        return []


def _under_catalog(path: Path, home: Path | None) -> bool:
    for directory in font_dirs(home):
        try:
            path.relative_to(directory)
            return True
        except ValueError:
            continue
    return False


def _faces(handle) -> list[dict]:
    signature = handle.read(4)
    handle.seek(0)
    if signature == b"ttcf":
        handle.seek(4)
        _u16(handle)
        _u16(handle)
        count = _u32(handle)
        offsets = [_u32(handle) for _ in range(count)]
        faces = []
        for offset in offsets:
            faces.extend(_sfnt_faces(handle, offset))
        return faces
    return _sfnt_faces(handle, 0)


def _sfnt_faces(handle, offset: int) -> list[dict]:
    handle.seek(offset)
    _u32(handle)
    count = _u16(handle)
    handle.read(6)
    name = None
    for _ in range(count):
        tag = handle.read(4)
        handle.read(4)
        table_offset = _u32(handle)
        length = _u32(handle)
        if tag == b"name":
            name = (table_offset, length)
    if name is None:
        return []
    family, style = _name_pair(handle, name[0], name[1])
    if not family:
        return []
    return [{"family": family, "style": style or "Regular"}]


def _name_pair(handle, offset: int, length: int) -> tuple[str, str]:
    handle.seek(offset)
    data = handle.read(length)
    if len(data) < 6:
        return "", ""
    count = struct.unpack_from(">H", data, 2)[0]
    string_offset = struct.unpack_from(">H", data, 4)[0]
    records = []
    cursor = 6
    for _ in range(count):
        if cursor + 12 > len(data):
            break
        platform, _encoding, language, name_id, size, rel = struct.unpack_from(">HHHHHH", data, cursor)
        cursor += 12
        start = string_offset + rel
        raw = data[start : start + size]
        records.append((platform, language, name_id, raw))
    family = _pick(records, (16, 1))
    style = _pick(records, (17, 2))
    return family, style


def _pick(records: list[tuple[int, int, int, bytes]], name_ids: tuple[int, ...]) -> str:
    ranked: list[tuple[int, str]] = []
    for platform, language, name_id, raw in records:
        if name_id not in name_ids:
            continue
        text = _decode(platform, raw).strip().replace("\x00", "")
        if not text:
            continue
        score = name_ids.index(name_id) * 10
        if language in {0x409, 0}:
            score -= 5
        if platform == 3:
            score -= 1
        ranked.append((score, text))
    if not ranked:
        return ""
    ranked.sort(key=lambda item: item[0])
    return ranked[0][1]


def _decode(platform: int, raw: bytes) -> str:
    if platform in {0, 3} or (len(raw) >= 4 and raw[0] == 0):
        return raw.decode("utf-16-be" if platform != 0 else "utf-8", errors="ignore")
    return raw.decode("mac_roman", errors="ignore")


def _u16(handle) -> int:
    return struct.unpack(">H", handle.read(2))[0]


def _u32(handle) -> int:
    return struct.unpack(">I", handle.read(4))[0]
