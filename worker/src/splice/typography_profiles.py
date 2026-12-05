"""Typography profiles for Splice (master typography spec sections 7-8).

A typography profile is a primary / secondary / special-effects font
triple for a game, a gaming genre, or a non-gaming content category.
These are editorial styles, not claims about official game fonts.

Profiles are plain JSON documents in the same spirit as the style
profiles in ``style.py``: seeded starters plus user-created customs,
persisted as versioned documents in SQLite (see
``TypographyProfileStore``, which mirrors the ``profiles`` /
``profile_versions`` schema in its own tables so the style-profile
namespace is never polluted).

Every slot of every profile must resolve against the font registry
(``font_registry.py``). The resolution of a slot is recorded on the
profile itself:

- ``bundled``        — verified redistributable, license pinned, and
                       the font files are in the bundled library
                       (the same rule ``font_library.bundled_entries``
                       uses to expose bundled faces);
- ``detect_only``    — proprietary family: usable only when the user
                       has legally installed it locally;
- ``install_needed`` — the family is in the registry but is not
                       bundled (license not redistributable, license
                       not yet verified, or files not downloaded):
                       supported as a local user installation.

A slot naming a family that is not in the registry at all is a data
error: ``build_profile`` raises, and ``validate_profiles`` reports it.
"""
from __future__ import annotations

import json
import re

from .font_registry import FontRegistry
from .util import new_id, utcnow

DISCLAIMER = (
    "Editorial style only: these profiles are not claims about official game fonts, "
    "and no profile asserts that a title uses these families."
)

SLOTS = ("primary", "secondary", "special")

RESOLUTIONS = ("bundled", "detect_only", "install_needed")


def slugify(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.casefold()).strip("-")


def resolution_for(entry: dict | None) -> str | None:
    """Resolution status of one registry entry, or None if not in the registry."""
    if entry is None:
        return None
    if entry.get("detect_only") or entry.get("verification_status") == "detect_only":
        return "detect_only"
    if (
        entry.get("verification_status") == "verified_redistributable"
        and entry.get("redistribution_eligible")
        and not entry.get("detect_only")
        and entry.get("files")
    ):
        return "bundled"
    return "install_needed"


def _slot(registry: FontRegistry, family: str) -> dict:
    entry = registry.get(family)
    if entry is None:
        raise ValueError(f"typography profile references font family not in the registry: {family!r}")
    return {"family": entry["family"], "registry_id": entry["id"], "resolution": resolution_for(entry)}


def build_profile(
    registry: FontRegistry,
    *,
    profile_id: str,
    name: str,
    kind: str,
    primary: str,
    secondary: str,
    special: str,
    game: str | None = None,
    genres: list[str] | None = None,
    categories: list[str] | None = None,
    source: str = "custom",
    notes: str = "",
) -> dict:
    """Build one validated profile document. Raises on unknown families."""
    return {
        "id": profile_id,
        "name": name,
        "kind": kind,
        "game": game,
        "genres": list(genres or []),
        "categories": list(categories or []),
        "fonts": {
            "primary": _slot(registry, primary),
            "secondary": _slot(registry, secondary),
            "special": _slot(registry, special),
        },
        "source": source,
        "disclaimer": DISCLAIMER,
        "notes": notes,
    }


def validate_profiles(profiles: list[dict], registry: FontRegistry) -> list[str]:
    """Data-error check: every slot of every profile must resolve in the registry."""
    problems: list[str] = []
    seen_ids: dict[str, str] = {}
    for profile in profiles:
        label = profile.get("name") or profile.get("id") or "<unnamed>"
        pid = profile.get("id")
        if pid in seen_ids:
            problems.append(f"{label}: duplicate profile id {pid} also used by {seen_ids[pid]}")
        elif pid:
            seen_ids[pid] = label
        fonts = profile.get("fonts") or {}
        for slot in SLOTS:
            record = fonts.get(slot) or {}
            family = record.get("family")
            if not family:
                problems.append(f"{label}: slot {slot} has no family")
                continue
            entry = registry.get(family)
            if entry is None:
                problems.append(f"{label}: slot {slot} family {family!r} is not in the font registry")
                continue
            expected = resolution_for(entry)
            if record.get("resolution") != expected:
                problems.append(
                    f"{label}: slot {slot} family {family!r} records resolution "
                    f"{record.get('resolution')!r}, registry says {expected!r}"
                )
            if record.get("registry_id") != entry["id"]:
                problems.append(f"{label}: slot {slot} family {family!r} records the wrong registry id")
    return problems


# ---------------------------------------------------------------------------
# Section 7 game profiles — triples are verbatim from the master spec.
# (game, primary, secondary, special, genre tags)
# ---------------------------------------------------------------------------

GAME_PROFILES: list[tuple[str, str, str, str, list[str]]] = [
    ("GTA VI", "Anton", "Montserrat", "Permanent Marker", ["open-world adventure", "sandbox"]),
    ("GTA V", "Anton", "Barlow Condensed", "Knewave", ["open-world adventure", "sandbox"]),
    ("Call of Duty", "Black Ops One", "Rajdhani", "Teko", ["military fps"]),
    ("Warzone", "Barlow Condensed", "Anton", "Chakra Petch", ["battle royale", "military fps"]),
    ("Battlefield", "Barlow Condensed", "Rajdhani", "Quantico", ["military fps"]),
    ("Fortnite", "Lilita One", "Fredoka", "Bangers", ["battle royale"]),
    ("Minecraft", "Pixelify Sans", "Rubik", "Press Start 2P", ["sandbox", "survival"]),
    ("Roblox", "Luckiest Guy", "Fredoka", "Titan One", ["sandbox", "multiplayer comedy"]),
    ("VRChat", "Montserrat", "Poppins", "Bangers", ["virtual reality", "multiplayer comedy"]),
    ("Gorilla Tag", "Fredoka", "Lilita One", "Chewy", ["virtual reality", "multiplayer comedy"]),
    ("Rec Room", "Baloo 2", "Poppins", "Bangers", ["virtual reality", "multiplayer comedy"]),
    ("Valorant", "Rajdhani", "Teko", "Chakra Petch", ["tactical fps", "competitive montages"]),
    ("Counter-Strike 2", "Barlow Condensed", "Oswald", "Black Ops One", ["tactical fps", "competitive montages"]),
    ("Apex Legends", "Teko", "Rajdhani", "Russo One", ["battle royale"]),
    ("Rainbow Six Siege", "Oswald", "Barlow Condensed", "Quantico", ["tactical fps"]),
    ("Marvel Rivals", "Bangers", "Kanit", "Russo One", ["competitive montages", "multiplayer comedy"]),
    ("Overwatch", "Fugaz One", "Kanit", "Bangers", ["competitive montages"]),
    ("Rocket League", "Racing Sans One", "Exo 2", "Orbitron", ["sports", "racing"]),
    ("Cyberpunk 2077", "Orbitron", "Oxanium", "Rubik Glitch", ["rpg", "open-world adventure"]),
    ("Elden Ring", "Cinzel", "Cormorant Garamond", "Marcellus", ["rpg", "open-world adventure"]),
    ("Dark Souls", "Cinzel", "EB Garamond", "UnifrakturCook", ["rpg"]),
    ("Red Dead Redemption", "Rye", "Oswald", "Graduate", ["open-world adventure", "western"]),
    ("Resident Evil", "Oswald", "Barlow Condensed", "Rubik Dirt", ["horror", "survival"]),
    ("Phasmophobia", "Metal Mania", "Roboto", "Creepster", ["horror", "multiplayer comedy"]),
    ("Lethal Company", "VT323", "Barlow Condensed", "Rubik Glitch", ["horror", "multiplayer comedy"]),
    ("R.E.P.O.", "Lilita One", "Fredoka", "Bangers", ["horror", "multiplayer comedy"]),
    ("Silent Hill", "Cinzel", "Libre Baskerville", "Rubik Dirt", ["psychological horror", "horror"]),
    ("Five Nights at Freddy's", "VT323", "Anton", "Nosifer", ["horror"]),
    ("Dead by Daylight", "Oswald", "Roboto Condensed", "Metal Mania", ["horror"]),
    ("Outlast", "Special Elite", "Barlow Condensed", "Rubik Distressed", ["horror"]),
    ("The Last of Us", "Oswald", "Inter", "Rubik Dirt", ["survival", "cinematic gameplay"]),
    ("Pokémon", "Luckiest Guy", "Fredoka", "Bangers", ["rpg"]),
    ("Mario", "Lilita One", "Fredoka", "Bangers", ["arcade"]),
    ("Sonic", "Racing Sans One", "Kanit", "Bangers", ["arcade", "speedrunning"]),
    ("Zelda", "Cinzel", "Marcellus", "EB Garamond", ["open-world adventure", "rpg"]),
    ("Super Smash Bros.", "Anton", "Kanit", "Bangers", ["fighting games"]),
    ("Dragon Ball", "Bangers", "Kanit", "Permanent Marker", ["anime", "fighting games"]),
    ("Naruto", "Dela Gothic One", "Bangers", "Permanent Marker", ["anime", "fighting games"]),
    ("Genshin Impact", "Cinzel", "Cormorant Garamond", "Marcellus", ["anime", "rpg", "open-world adventure"]),
    ("Honkai Star Rail", "Exo 2", "Space Grotesk", "Oxanium", ["anime", "rpg"]),
    ("Zenless Zone Zero", "Anton", "Space Grotesk", "Rubik Glitch", ["anime"]),
    ("Rust", "Oswald", "Barlow Condensed", "Rubik Dirt", ["survival", "sandbox"]),
    ("ARK", "Cinzel", "Barlow Condensed", "Exo 2", ["survival", "sandbox"]),
    ("DayZ", "Oswald", "Roboto Condensed", "Special Elite", ["survival"]),
    ("Escape from Tarkov", "Black Ops One", "Rajdhani", "Rubik Dirt", ["tactical fps", "survival"]),
    ("Helldivers", "Black Ops One", "Barlow Condensed", "Rajdhani", ["military fps"]),
    ("Destiny", "Exo 2", "Space Grotesk", "Orbitron", ["mmorpg"]),
    ("Halo", "Oxanium", "Rajdhani", "Michroma", ["military fps"]),
    ("Doom", "Anton", "Teko", "Metal Mania", ["military fps", "horror"]),
    ("Forza", "Racing Sans One", "Barlow", "Fugaz One", ["racing", "sports"]),
    ("Gran Turismo", "Exo 2", "Barlow", "Racing Sans One", ["racing", "sports"]),
    ("Need for Speed", "Anton", "Barlow Condensed", "Road Rage", ["racing"]),
    ("EA Sports FC", "Barlow Condensed", "Montserrat", "Archivo Black", ["sports"]),
    ("NBA 2K", "Archivo Black", "Barlow", "Graduate", ["sports"]),
    ("Madden", "Anton", "Barlow Condensed", "Graduate", ["sports"]),
]

# ---------------------------------------------------------------------------
# Section 7 generic genre profiles — composed from the spec's category
# fonts (every family below is a bundled registry family).
# (genre, primary, secondary, special)
# ---------------------------------------------------------------------------

GENRE_PROFILES: list[tuple[str, str, str, str]] = [
    ("Indie horror", "Metal Mania", "Special Elite", "Creepster"),
    ("Psychological horror", "Cormorant", "Libre Caslon Text", "Rubik Distressed"),
    ("Multiplayer comedy", "Fredoka", "Rubik", "Bangers"),
    ("Survival", "Oswald", "Barlow Condensed", "Rubik Dirt"),
    ("Open-world adventure", "Cinzel", "EB Garamond", "Marcellus"),
    ("Military FPS", "Black Ops One", "Rajdhani", "Quantico"),
    ("Tactical FPS", "Oswald", "Barlow Semi Condensed", "Chakra Petch"),
    ("Battle royale", "Teko", "Rajdhani", "Russo One"),
    ("RPG", "Cinzel", "Cormorant Garamond", "EB Garamond"),
    ("MMORPG", "Cinzel Decorative", "Cormorant", "Marcellus"),
    ("JRPG", "Dela Gothic One", "M PLUS Rounded 1c", "Bangers"),
    ("Anime", "Dela Gothic One", "Zen Kaku Gothic New", "Rampart One"),
    ("Racing", "Orbitron", "Exo 2", "Road Rage"),
    ("Sports", "Barlow Condensed", "Montserrat", "Archivo Black"),
    ("Simulation", "Inter", "IBM Plex Sans", "Space Grotesk"),
    ("Strategy", "Cinzel", "IBM Plex Sans Condensed", "Quantico"),
    ("Sandbox", "Fredoka", "Rubik", "Pixelify Sans"),
    ("Retro gaming", "Press Start 2P", "VT323", "Bungee"),
    ("Arcade", "Bungee", "Pixelify Sans", "Honk"),
    ("Virtual reality", "Space Grotesk", "Poppins", "Bangers"),
    ("Fighting games", "Anton", "Kanit", "Bangers"),
    ("Speedrunning", "Orbitron", "JetBrains Mono", "VT323"),
    ("Gaming documentaries", "Oswald", "Libre Caslon Text", "Special Elite"),
    ("Gaming news", "Archivo Black", "Inter", "Bebas Neue"),
    ("Gaming reviews", "Montserrat", "Inter", "Space Grotesk"),
    ("Gaming tutorials", "Poppins", "Inter", "Fredoka"),
    ("Competitive montages", "Black Ops One", "Teko", "Chakra Petch"),
    ("Funny moments", "Lilita One", "Fredoka", "Bangers"),
    ("Challenge videos", "Luckiest Guy", "Fredoka", "Titan One"),
    ("Cinematic gameplay", "Cinzel", "Marcellus", "Cormorant Garamond"),
]

# ---------------------------------------------------------------------------
# Section 8 non-gaming profiles — one profile per named category, plus a
# second variation where a category has an obvious distinct sub-style.
# Composed from bundled registry families.
# (category, variation name, primary, secondary, special)
# ---------------------------------------------------------------------------

NON_GAMING_PROFILES: list[tuple[str, str, str, str, str]] = [
    ("Cinematic filmmaking", "Classic", "Cinzel", "Cormorant Garamond", "Marcellus"),
    ("Cinematic filmmaking", "Neo-Noir", "Oswald", "Inter", "Special Elite"),
    ("Movie trailers", "Blockbuster", "Anton", "Montserrat", "Cinzel Decorative"),
    ("Movie trailers", "Epic Fantasy", "Cinzel Decorative", "Marcellus", "Anton"),
    ("Documentaries", "Classic", "Oswald", "Libre Caslon Text", "Special Elite"),
    ("Documentaries", "Nature", "Marcellus", "Cormorant", "EB Garamond"),
    ("Video essays", "Video Essays", "Archivo Black", "Inter", "JetBrains Mono"),
    ("Educational content", "Educational", "Poppins", "Inter", "Fredoka"),
    ("Podcasts", "Studio", "Montserrat", "Inter", "Space Grotesk"),
    ("Podcasts", "Comedy", "Fredoka", "Rubik", "Bangers"),
    ("Interviews", "Interviews", "Inter", "Montserrat", "Libre Caslon Text"),
    ("Commentary", "Commentary", "Rubik", "Inter", "Bebas Neue"),
    ("Reaction videos", "Reaction", "Lilita One", "Fredoka", "Bangers"),
    ("Technology reviews", "Tech Reviews", "Space Grotesk", "Inter", "JetBrains Mono"),
    ("Unboxing", "Unboxing", "Poppins", "Montserrat", "Fredoka"),
    ("Product advertisements", "Product Ads", "Montserrat", "Inter", "Playfair Display"),
    ("Luxury advertising", "Luxury Ads", "Playfair Display", "Italiana", "Cinzel"),
    ("Automotive advertisements", "Automotive Ads", "Exo 2", "Barlow Condensed", "Road Rage"),
    ("Real estate", "Real Estate", "Montserrat", "Cormorant Garamond", "Italiana"),
    ("Corporate videos", "Corporate", "Inter", "Public Sans", "Montserrat"),
    ("News broadcasts", "News", "Archivo Black", "Roboto", "Bebas Neue"),
    ("News broadcasts", "Breaking", "Anton", "Barlow Condensed", "Archivo Black"),
    ("Sports highlights", "Sports Highlights", "Anton", "Barlow Condensed", "Bebas Neue"),
    ("Fitness", "Fitness", "Anton", "Saira Condensed", "Archivo Black"),
    ("Travel", "Travel", "Poppins", "Montserrat", "Permanent Marker"),
    ("Lifestyle", "Lifestyle", "Poppins", "Nunito", "Fredoka"),
    ("Vlogs", "Creator", "Fredoka", "Poppins", "Permanent Marker"),
    ("Vlogs", "Clean", "Montserrat", "Inter", "Poppins"),
    ("Fashion", "Fashion", "Italiana", "Playfair Display", "Montserrat"),
    ("Beauty", "Beauty", "Playfair Display", "Italiana", "Poppins"),
    ("Food", "Food", "Fredoka", "Nunito", "Chewy"),
    ("Cooking", "Cooking", "Baloo 2", "Nunito Sans", "Fredoka"),
    ("Music videos", "Music Videos", "Anton", "Space Grotesk", "Bungee"),
    ("Music videos", "Alt / Electronic", "Syne", "Space Grotesk", "Rubik Glitch"),
    ("Lyric videos", "Lyric Videos", "Oswald", "Montserrat", "Bebas Neue"),
    ("Lyric videos", "Ballad", "Cormorant Garamond", "EB Garamond", "Cinzel"),
    ("Lo-fi music", "Lo-Fi", "VT323", "IBM Plex Mono", "Special Elite"),
    ("Hip-hop", "Hip-Hop", "Archivo Black", "Anton", "Rubik Spray Paint"),
    ("Rock", "Rock", "Anton", "Oswald", "Metal Mania"),
    ("Metal", "Metal", "Metal Mania", "Oswald", "UnifrakturCook"),
    ("Pop", "Pop", "Poppins", "Montserrat", "Bubblegum Sans"),
    ("Electronic music", "Electronic", "Orbitron", "Space Grotesk", "Rubik Glitch"),
    ("Anime edits", "Anime Edits", "Dela Gothic One", "Zen Kaku Gothic New", "Bangers"),
    ("AMVs", "AMV", "Rampart One", "Dela Gothic One", "RocknRoll One"),
    ("Social media advertisements", "Social Ads", "Anton", "Montserrat", "Fredoka"),
    ("Short-form comedy", "Short-Form Comedy", "Lilita One", "Fredoka", "Chewy"),
    ("Motivational content", "Motivational", "Anton", "Montserrat", "Bebas Neue"),
    ("Storytelling", "Storytelling", "Cormorant Garamond", "Libre Caslon Text", "Cinzel"),
    ("Weddings", "Weddings", "Playfair Display", "Italiana", "Cormorant Garamond"),
    ("Events", "Events", "Montserrat", "Poppins", "Anton"),
    ("Commercial productions", "Commercial", "Montserrat", "Inter", "Archivo Black"),
    ("Motion graphics", "Motion Graphics", "Space Grotesk", "Syne", "Orbitron"),
    ("Trailers", "Trailers", "Black Ops One", "Anton", "Cinzel Decorative"),
    ("Music visualizers", "Visualizers", "Orbitron", "Audiowide", "Rubik Glitch Pop"),
]


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def game_profiles(registry: FontRegistry | None = None) -> list[dict]:
    registry = registry or FontRegistry.load_default()
    return [
        build_profile(
            registry,
            profile_id=f"typo-game-{slugify(game)}",
            name=f"{game} — Typography",
            kind="game",
            game=game,
            primary=primary,
            secondary=secondary,
            special=special,
            genres=genres,
            categories=["gaming", *genres],
            source="spec_section_7",
        )
        for game, primary, secondary, special, genres in GAME_PROFILES
    ]


def genre_profiles(registry: FontRegistry | None = None) -> list[dict]:
    registry = registry or FontRegistry.load_default()
    return [
        build_profile(
            registry,
            profile_id=f"typo-genre-{slugify(genre)}",
            name=f"{genre} — Typography",
            kind="genre",
            primary=primary,
            secondary=secondary,
            special=special,
            genres=[genre.casefold()],
            categories=["gaming", genre.casefold()],
            source="composed_genre",
            notes="Generic genre profile composed from the spec's category fonts (spec section 7).",
        )
        for genre, primary, secondary, special in GENRE_PROFILES
    ]


def non_gaming_profiles(registry: FontRegistry | None = None) -> list[dict]:
    registry = registry or FontRegistry.load_default()
    profiles = []
    for category, variation, primary, secondary, special in NON_GAMING_PROFILES:
        suffix = "" if variation.casefold() == category.casefold() else f"-{slugify(variation)}"
        display = category if variation.casefold() == category.casefold() else f"{category} — {variation}"
        profiles.append(
            build_profile(
                registry,
                profile_id=f"typo-category-{slugify(category)}{suffix}",
                name=f"{display} Typography",
                kind="category",
                primary=primary,
                secondary=secondary,
                special=special,
                genres=[],
                categories=[category.casefold()],
                source="composed_non_gaming",
                notes="Non-gaming profile composed from bundled registry families (spec section 8).",
            )
        )
    return profiles


def seed_profiles(registry: FontRegistry | None = None) -> list[dict]:
    registry = registry or FontRegistry.load_default()
    return game_profiles(registry) + genre_profiles(registry) + non_gaming_profiles(registry)


def create_custom_profile(
    registry: FontRegistry,
    *,
    name: str,
    primary: str,
    secondary: str,
    special: str,
    game: str | None = None,
    genres: list[str] | None = None,
    categories: list[str] | None = None,
    notes: str = "",
) -> dict:
    """A user-defined triple, validated exactly like a seeded profile."""
    if not name or not name.strip():
        raise ValueError("a custom typography profile needs a name")
    return build_profile(
        registry,
        profile_id=f"typo-custom-{slugify(name)}-{new_id()[:8]}",
        name=name,
        kind="custom",
        game=game,
        primary=primary,
        secondary=secondary,
        special=special,
        genres=genres,
        categories=categories,
        source="custom",
        notes=notes,
    )


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def _norm(text: str) -> str:
    return " ".join(str(text).casefold().split())


def find_by_game(profiles: list[dict], game: str) -> dict | None:
    wanted = _norm(game)
    for profile in profiles:
        if profile.get("game") and _norm(profile["game"]) == wanted:
            return profile
    return None


def find_by_genre(profiles: list[dict], genre: str) -> list[dict]:
    wanted = _norm(genre)
    return [p for p in profiles if any(_norm(g) == wanted for g in p.get("genres") or [])]


def find_by_category(profiles: list[dict], category: str) -> list[dict]:
    wanted = _norm(category)
    return [p for p in profiles if any(_norm(c) == wanted for c in p.get("categories") or [])]


def search_profiles(profiles: list[dict], query: str) -> list[dict]:
    wanted = _norm(query)
    if not wanted:
        return list(profiles)
    hits = []
    for profile in profiles:
        haystack = " ".join(
            [
                profile.get("name") or "",
                profile.get("game") or "",
                " ".join(profile.get("genres") or []),
                " ".join(profile.get("categories") or []),
                " ".join((profile.get("fonts") or {}).get(slot, {}).get("family") or "" for slot in SLOTS),
            ]
        )
        if wanted in _norm(haystack):
            hits.append(profile)
    return hits


def resolution_counts(profiles: list[dict]) -> dict[str, int]:
    counts = {status: 0 for status in RESOLUTIONS}
    counts["total_slots"] = 0
    for profile in profiles:
        for slot in SLOTS:
            counts["total_slots"] += 1
            counts[profile["fonts"][slot]["resolution"]] += 1
    return counts


# ---------------------------------------------------------------------------
# Persistence — versioned JSON documents in SQLite, mirroring the style
# profiles' profiles/profile_versions schema in dedicated tables.
# ---------------------------------------------------------------------------

_STORE_SCHEMA = """
CREATE TABLE IF NOT EXISTS typography_profiles (
  id TEXT PRIMARY KEY,
  name TEXT NOT NULL,
  current_version INTEGER NOT NULL,
  document_json TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS typography_profile_versions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profile_id TEXT NOT NULL,
  version INTEGER NOT NULL,
  document_json TEXT NOT NULL,
  reason TEXT,
  created_at TEXT NOT NULL
);
"""


class TypographyProfileStore:
    """Save/load typography profiles the way style profiles are saved:
    a current document row plus an append-only version history."""

    def __init__(self, db):
        self.db = db
        for statement in _STORE_SCHEMA.split(";"):
            if statement.strip():
                self.db.exec(statement)

    # -- seeding ------------------------------------------------------
    def seed_defaults(self, registry: FontRegistry | None = None) -> int:
        if self.db.one("SELECT value FROM meta WHERE key='typography_profiles_seeded'"):
            return 0
        seeded = 0
        for profile in seed_profiles(registry):
            self._write(profile["id"], profile["name"], 1, profile, "seeded typography profile", insert=True)
            seeded += 1
        self.db.exec("INSERT INTO meta (key, value) VALUES ('typography_profiles_seeded', '1')")
        return seeded

    # -- CRUD ---------------------------------------------------------
    def save_custom(self, profile: dict, reason: str = "custom typography profile") -> dict:
        self._write(profile["id"], profile["name"], 1, profile, reason, insert=True)
        return self.get(profile["id"])

    def update(self, profile_id: str, profile: dict, reason: str = "edited") -> dict:
        row = self._require(profile_id)
        version = int(row["current_version"]) + 1
        self._write(profile_id, profile.get("name") or row["name"], version, profile, reason)
        return self.get(profile_id)

    def get(self, profile_id: str) -> dict:
        row = self._require(profile_id)
        document = json.loads(row["document_json"])
        document["id"] = row["id"]
        document["name"] = row["name"]
        document["version"] = row["current_version"]
        return document

    def list_all(self) -> list[dict]:
        return [self.get(row["id"]) for row in self.db.query("SELECT id FROM typography_profiles ORDER BY name")]

    def versions(self, profile_id: str) -> list[dict]:
        self._require(profile_id)
        rows = self.db.query(
            "SELECT version, document_json, reason, created_at FROM typography_profile_versions WHERE profile_id=? ORDER BY version",
            (profile_id,),
        )
        return [
            {"version": row["version"], "document": json.loads(row["document_json"]), "reason": row["reason"], "created_at": row["created_at"]}
            for row in rows
        ]

    # -- selection over stored profiles --------------------------------
    def find_by_game(self, game: str) -> dict | None:
        return find_by_game(self.list_all(), game)

    def find_by_genre(self, genre: str) -> list[dict]:
        return find_by_genre(self.list_all(), genre)

    def find_by_category(self, category: str) -> list[dict]:
        return find_by_category(self.list_all(), category)

    # -- internals ------------------------------------------------------
    def _require(self, profile_id: str) -> dict:
        row = self.db.one("SELECT * FROM typography_profiles WHERE id=?", (profile_id,))
        if not row:
            raise ValueError("typography profile not found")
        return row

    def _write(self, profile_id: str, name: str, version: int, document: dict, reason: str, insert: bool = False) -> None:
        payload = json.dumps(document)
        now = utcnow()
        if insert:
            self.db.exec(
                "INSERT INTO typography_profiles (id, name, current_version, document_json, updated_at) VALUES (?,?,?,?,?)",
                (profile_id, name, version, payload, now),
            )
        else:
            self.db.exec(
                "UPDATE typography_profiles SET name=?, current_version=?, document_json=?, updated_at=? WHERE id=?",
                (name, version, payload, now, profile_id),
            )
        self.db.exec(
            "INSERT INTO typography_profile_versions (profile_id, version, document_json, reason, created_at) VALUES (?,?,?,?,?)",
            (profile_id, version, payload, reason, now),
        )
