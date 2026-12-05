"""Machine-readable font registry for the Splice typography system.

Stage 2 (registry + licensing). The registry is a JSON document — by
default the bundled seed at ``font_registry_seed.json`` next to this
module — with one entry per font *family*. A family that appears in
several spec categories keeps every category association on its single
entry (deduplication is by case-folded family name).

Licensing is deliberately conservative: an entry is only marked
``redistribution_eligible`` when its exact license has been verified
from an official source (``license_verified``). Proprietary families
are ``detect_only`` — Splice may use them when the user has legally
installed them locally, but their files must never be bundled or
redistributed, and validation rejects any detect-only entry that
claims redistribution eligibility.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

SEED_PATH = Path(__file__).with_name("font_registry_seed.json")

REQUIRED_FIELDS = (
    "family",
    "postscript_name",
    "id",
    "source_name",
    "source_url",
    "source_repo_url",
    "license_type",
    "license_file",
    "license_verified",
    "verification_status",
    "verification_source",
    "verification_date",
    "redistribution_eligible",
    "redistribution_note",
    "detect_only",
    "weights",
    "styles",
    "variable_axes",
    "languages",
    "unicode_coverage",
    "file_path",
    "file_hash",
    "files",
    "version",
    "categories",
    "recommended_uses",
    "readability_rating",
    "ai_tags",
    "metadata_complete",
)

LIST_FIELDS = ("weights", "styles", "variable_axes", "languages", "categories", "recommended_uses", "ai_tags", "files")

VERIFICATION_STATUSES = {
    "verified_redistributable",  # exact license read from an official source, redistribution permitted
    "verified_not_redistributable",  # exact license read from an official source, bundling/redistribution prohibited
    "catalog_verified_exact_license_unverified",  # in the official catalog, exact license not yet pinned
    "detect_only",  # proprietary: usable only when locally installed by the user
    "unverified",  # seeded from a list; nothing checked yet
}


def slugify(family: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", family.casefold()).strip("-")
    return f"font-{slug}"


def empty_entry(family: str) -> dict:
    entry = {field: None for field in REQUIRED_FIELDS}
    for field in LIST_FIELDS:
        entry[field] = []
    entry.update(
        {
            "family": family,
            "id": slugify(family),
            "license_verified": False,
            "verification_status": "unverified",
            "redistribution_eligible": False,
            "detect_only": False,
            "metadata_complete": False,
        }
    )
    return entry


def normalize_entry(raw: dict) -> dict:
    """Fill any missing registry fields with defaults; reject non-dicts."""
    if not isinstance(raw, dict) or not raw.get("family"):
        raise ValueError("a registry entry needs a family name")
    entry = empty_entry(str(raw["family"]))
    for field in REQUIRED_FIELDS:
        if field in raw and raw[field] is not None:
            entry[field] = raw[field]
    if not entry["id"]:
        entry["id"] = slugify(entry["family"])
    return entry


class FontRegistry:
    def __init__(self, entries: list[dict] | None = None, registry_version: int = 1):
        self.registry_version = registry_version
        self._entries: dict[str, dict] = {}
        for raw in entries or []:
            self.add_or_merge(raw)

    # -- loading / saving -------------------------------------------------
    @classmethod
    def load(cls, path: Path | None = None) -> "FontRegistry":
        target = Path(path) if path else SEED_PATH
        doc = json.loads(target.read_text(encoding="utf-8"))
        if isinstance(doc, dict):
            return cls(doc.get("entries") or [], registry_version=int(doc.get("registry_version") or 1))
        return cls(list(doc))

    @classmethod
    def load_default(cls) -> "FontRegistry":
        return cls.load(SEED_PATH)

    def to_document(self) -> dict:
        return {
            "registry_version": self.registry_version,
            "entries": [self._entries[key] for key in sorted(self._entries)],
        }

    def save(self, path: Path) -> None:
        Path(path).write_text(json.dumps(self.to_document(), indent=1, ensure_ascii=False) + "\n", encoding="utf-8")

    # -- mutation ---------------------------------------------------------
    def add_or_merge(self, raw: dict) -> dict:
        """Add an entry, or merge into the existing one for that family.

        Merging is the deduplication rule: categories, AI tags,
        recommended uses, languages and styles are unioned onto the one
        entry for the family; scalar fields keep the existing value
        unless it is empty and the incoming entry provides one.
        A detect-only entry can never become redistribution-eligible
        through a merge.
        """
        incoming = normalize_entry(raw)
        key = incoming["family"].casefold()
        existing = self._entries.get(key)
        if existing is None:
            self._entries[key] = incoming
            return incoming
        for field in ("categories", "ai_tags", "recommended_uses", "languages", "styles"):
            for value in incoming[field]:
                if value not in existing[field]:
                    existing[field].append(value)
        for field in ("weights", "variable_axes"):
            for value in incoming[field]:
                if value not in existing[field]:
                    existing[field].append(value)
        for field in REQUIRED_FIELDS:
            if field in ("categories", "ai_tags", "recommended_uses", "languages", "styles", "weights", "variable_axes"):
                continue
            if existing.get(field) in (None, "", False) and incoming.get(field) not in (None, ""):
                existing[field] = incoming[field]
        if existing["detect_only"]:
            existing["redistribution_eligible"] = False
        return existing

    # -- queries ----------------------------------------------------------
    def __len__(self) -> int:
        return len(self._entries)

    def families(self) -> list[str]:
        return [self._entries[key]["family"] for key in sorted(self._entries)]

    def get(self, family: str) -> dict | None:
        return self._entries.get(family.casefold())

    def by_category(self, category: str) -> list[dict]:
        return [entry for entry in self._entries.values() if category in entry["categories"]]

    def categories(self) -> list[str]:
        seen: list[str] = []
        for entry in self._entries.values():
            for category in entry["categories"]:
                if category not in seen:
                    seen.append(category)
        return sorted(seen)

    def detect_only(self) -> list[dict]:
        return [entry for entry in self._entries.values() if entry["detect_only"]]

    def redistributable(self) -> list[dict]:
        return [entry for entry in self._entries.values() if entry["redistribution_eligible"] and not entry["detect_only"]]

    def by_verification_status(self, status: str) -> list[dict]:
        return [entry for entry in self._entries.values() if entry["verification_status"] == status]

    # -- validation -------------------------------------------------------
    def validate(self) -> list[str]:
        problems: list[str] = []
        seen_ids: dict[str, str] = {}
        for key, entry in self._entries.items():
            family = entry.get("family") or key
            for field in REQUIRED_FIELDS:
                if field not in entry:
                    problems.append(f"{family}: missing field {field}")
            if entry.get("verification_status") not in VERIFICATION_STATUSES:
                problems.append(f"{family}: unknown verification_status {entry.get('verification_status')!r}")
            if entry.get("detect_only") and entry.get("redistribution_eligible"):
                problems.append(f"{family}: detect-only font must never be redistribution-eligible")
            if entry.get("redistribution_eligible") and not entry.get("license_verified"):
                problems.append(f"{family}: redistribution-eligible without a verified license")
            if entry.get("verification_status") == "verified_not_redistributable" and entry.get("redistribution_eligible"):
                problems.append(f"{family}: verified license prohibits redistribution but entry claims eligibility")
            if entry.get("verification_status") == "verified_not_redistributable" and not entry.get("license_verified"):
                problems.append(f"{family}: verified_not_redistributable status without a verified license")
            entry_id = entry.get("id")
            if entry_id in seen_ids:
                problems.append(f"{family}: duplicate id {entry_id} also used by {seen_ids[entry_id]}")
            elif entry_id:
                seen_ids[entry_id] = family
            if not entry.get("categories"):
                problems.append(f"{family}: no categories recorded")
        return problems
