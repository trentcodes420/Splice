import { useEffect, useMemo, useRef, useState } from "react";
import { Star } from "lucide-react";
import { api, type Clip, type FontFace as SpliceFontFace, type FontRegistryEntry } from "../api";
import { choosePaths } from "./import";

// Font browser for the Text inspector (typography spec sections 4-5).
//
// Data comes from two worker endpoints:
// - GET /fonts — every usable face (system catalog, user imports and
//   the bundled registry library), each face tagged with `source`.
// - GET /fonts/registry — metadata for every known family, including
//   detect-only and not-redistributable families that have no face.
// A family with faces is selectable. A registry-only family is shown
// as metadata with a badge and is NOT selectable: a detect-only
// family becomes selectable only when it also appears in /fonts,
// which means it is legally installed on this machine.
//
// Previews are lazy: a row registers with an IntersectionObserver and
// its font file is fetched (through the worker's /fonts/{id}/file
// endpoint) only when the row scrolls into view. Nothing bulk-loads
// the library. Favorites persist in localStorage, the same storage
// pattern the pane layout uses (ui/layout.tsx).

const FAVORITES_KEY = "splice.fontFavorites";

const WEIGHT_NAMES: Record<number, string> = {
  100: "Thin",
  200: "ExtraLight",
  300: "Light",
  400: "Regular",
  500: "Medium",
  600: "SemiBold",
  700: "Bold",
  800: "ExtraBold",
  900: "Black",
};

type FamilyRow = {
  key: string;
  family: string;
  faces: SpliceFontFace[];
  registry: FontRegistryEntry | null;
  source: "bundled" | "system" | "user" | "registry";
  categories: string[];
  weights: number[];
};

function loadFavorites(): string[] {
  try {
    const saved = localStorage.getItem(FAVORITES_KEY);
    const parsed = saved ? (JSON.parse(saved) as unknown) : [];
    return Array.isArray(parsed) ? parsed.filter((item): item is string => typeof item === "string") : [];
  } catch {
    return [];
  }
}

function humanize(category: string) {
  return category.replace(/_/g, " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function buildRows(faces: SpliceFontFace[], registry: FontRegistryEntry[]): FamilyRow[] {
  const rows = new Map<string, FamilyRow>();
  const ensure = (family: string): FamilyRow => {
    const key = family.toLowerCase();
    let row = rows.get(key);
    if (!row) {
      row = { key, family, faces: [], registry: null, source: "registry", categories: [], weights: [] };
      rows.set(key, row);
    }
    return row;
  };
  for (const entry of registry) {
    const row = ensure(entry.family);
    row.registry = entry;
    row.categories = entry.categories;
    row.weights = entry.weights;
  }
  for (const face of faces) {
    const row = ensure(face.registry_family || face.family);
    if (face.registry_family) row.family = face.registry_family;
    row.faces.push(face);
    const source = face.source === "bundled" || face.source === "user" ? face.source : "system";
    if (row.source === "registry" || source === "bundled") row.source = source;
    if (face.categories?.length) row.categories = face.categories;
    const faceWeights = face.weights == null ? [] : Array.isArray(face.weights) ? face.weights : [face.weights];
    if (faceWeights.length) row.weights = faceWeights;
  }
  return [...rows.values()].sort((a, b) => a.family.localeCompare(b.family));
}

function badgeFor(row: FamilyRow): string {
  if (row.faces.length) {
    if (row.source === "bundled") return "Bundled";
    if (row.source === "user") return "User";
    return "System";
  }
  if (row.registry?.detect_only) return "Detect only";
  return "Registry only";
}

export function FontBrowser({
  clip,
  fonts,
  onOperate,
  onImported,
}: {
  clip: Clip | null;
  fonts: SpliceFontFace[];
  onOperate: (body: Record<string, unknown>) => Promise<unknown>;
  onImported: (faces: SpliceFontFace[]) => void;
}) {
  const [registry, setRegistry] = useState<FontRegistryEntry[]>([]);
  const [registryError, setRegistryError] = useState("");
  const [query, setQuery] = useState("");
  const [category, setCategory] = useState("");
  const [favoritesOnly, setFavoritesOnly] = useState(false);
  const [favorites, setFavorites] = useState<string[]>(loadFavorites);
  const [weight, setWeight] = useState<number | null>(null);
  const [path, setPath] = useState("");
  const [notice, setNotice] = useState("");
  const [loadedTick, setLoadedTick] = useState(0);
  const loadedRef = useRef<Set<string>>(new Set());
  const loadingRef = useRef<Set<string>>(new Set());

  useEffect(() => {
    let stop = false;
    void api
      .fontRegistry()
      .then((rows) => {
        if (!stop) setRegistry(rows);
      })
      .catch((exc: Error) => {
        if (!stop) setRegistryError(exc.message);
      });
    return () => {
      stop = true;
    };
  }, []);

  useEffect(() => {
    try {
      localStorage.setItem(FAVORITES_KEY, JSON.stringify(favorites));
    } catch {
      // Storage can be unavailable in a plain browser session; the
      // favorites then live for this session only.
    }
  }, [favorites]);

  const rows = useMemo(() => buildRows(fonts, registry), [fonts, registry]);
  const categories = useMemo(
    () => [...new Set(rows.flatMap((row) => row.categories))].sort((a, b) => humanize(a).localeCompare(humanize(b))),
    [rows],
  );
  const favoriteSet = useMemo(() => new Set(favorites.map((name) => name.toLowerCase())), [favorites]);

  const matches = (row: FamilyRow) => {
    const needle = query.trim().toLowerCase();
    if (needle && !row.family.toLowerCase().includes(needle)) return false;
    if (category && !row.categories.includes(category)) return false;
    if (favoritesOnly && !favoriteSet.has(row.key)) return false;
    return true;
  };
  const selectable = rows.filter((row) => row.faces.length > 0 && matches(row));
  const metadataOnly = rows.filter((row) => row.faces.length === 0 && matches(row));

  const chosen = clip?.style?.font_family || "";
  const chosenRow = rows.find((row) => row.family === chosen) || null;
  const missing = Boolean(chosen) && !rows.some((row) => row.faces.length > 0 && row.family === chosen);
  const previewText = clip?.text?.trim() ? clip.text : "The quick brown fox jumps";

  // Fetch one family's preview faces on demand. Only the regular face
  // plus a face matching the requested weight are loaded, never the
  // whole family and never the whole library.
  const loadPreview = (row: FamilyRow, wantedWeight: number | null) => {
    const regular = row.faces.find((face) => /regular|roman|book/i.test(face.style)) || row.faces[0];
    const targets = new Map<string, SpliceFontFace>();
    if (regular) targets.set(regular.id, regular);
    if (wantedWeight != null) {
      const name = WEIGHT_NAMES[wantedWeight];
      const byStyle = row.faces.find((face) => name && face.style.toLowerCase().includes(name.toLowerCase()));
      if (byStyle) targets.set(byStyle.id, byStyle);
    }
    for (const face of targets.values()) {
      if (loadedRef.current.has(face.id) || loadingRef.current.has(face.id)) continue;
      loadingRef.current.add(face.id);
      void (async () => {
        try {
          const url = await api.fontFileUrl(face.id);
          const loaded = new FontFace(face.family, `url(${url})`, { style: "normal" });
          await loaded.load();
          document.fonts.add(loaded);
          loadedRef.current.add(face.id);
          setLoadedTick((tick) => tick + 1);
        } catch {
          // The family name still previews through any installed font.
        } finally {
          loadingRef.current.delete(face.id);
        }
      })();
    }
  };

  useEffect(() => {
    if (chosenRow) loadPreview(chosenRow, weight);
    // loadPreview is intentionally re-run when the chosen family or
    // the requested weight changes; it no-ops for loaded faces.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [chosen, weight, rows]);

  async function apply(row: FamilyRow) {
    if (!row.faces.length) return;
    if (!clip) {
      setNotice("Select a caption clip to use this font.");
      return;
    }
    setNotice("");
    await onOperate({
      type: "UpdateCaption",
      params: {
        clip_id: clip.id,
        font_family: row.family,
        // The caption style stores `bold`, not a numeric weight, so a
        // chosen weight of 600+ applies as bold in this build.
        ...(weight != null ? { bold: weight >= 600 } : {}),
      },
      reason: "Set caption font",
    });
  }

  function toggleFavorite(row: FamilyRow) {
    setFavorites((current) =>
      current.some((name) => name.toLowerCase() === row.key)
        ? current.filter((name) => name.toLowerCase() !== row.key)
        : [...current, row.family],
    );
  }

  async function importFolder() {
    const picked = await choosePaths(true);
    const paths = picked.length ? picked : path.trim() ? [path.trim()] : [];
    if (!paths.length) {
      setNotice("Choose a font folder, or type its path.");
      return;
    }
    onImported(await api.importFonts(paths));
    setNotice("The folder was added to the font catalog.");
    setPath("");
  }

  return (
    <div className="text-panel font-browser">
      {missing && <p className="missing-font">Missing font: {chosen}</p>}
      {chosenRow && (
        <div className="font-detail">
          <p
            className="font-preview"
            data-preview-tick={loadedTick}
            style={{ fontFamily: `"${chosenRow.family}"`, fontWeight: weight ?? undefined }}
          >
            {previewText}
          </p>
          <p className="muted fine">
            {chosenRow.family} · {badgeFor(chosenRow)}
            {chosenRow.registry?.license_type ? ` · ${chosenRow.registry.license_type}` : ""}
            {chosenRow.registry?.detect_only && !chosenRow.faces.length ? " · metadata only, not installed" : ""}
          </p>
          {chosenRow.weights.length > 0 && (
            <label>
              Weight
              <select
                value={weight == null ? "" : String(weight)}
                onChange={(event) => setWeight(event.target.value ? Number(event.target.value) : null)}
              >
                <option value="">As designed</option>
                {chosenRow.weights.map((value) => (
                  <option key={value} value={value}>
                    {value}
                    {WEIGHT_NAMES[value] ? ` · ${WEIGHT_NAMES[value]}` : ""}
                  </option>
                ))}
              </select>
            </label>
          )}
          {weight != null && <p className="muted fine">Weight applies as bold on/off in this build; the caption style stores bold, not a numeric weight.</p>}
        </div>
      )}
      <input aria-label="Find a font" placeholder="Find a font" value={query} onChange={(event) => setQuery(event.target.value)} />
      <div className="row tight">
        <select aria-label="Font category" value={category} onChange={(event) => setCategory(event.target.value)}>
          <option value="">All categories</option>
          {categories.map((item) => (
            <option key={item} value={item}>
              {humanize(item)}
            </option>
          ))}
        </select>
        <label className="check">
          <input type="checkbox" checked={favoritesOnly} onChange={(event) => setFavoritesOnly(event.target.checked)} /> Favorites
        </label>
      </div>
      <ul className="font-list">
        {selectable.map((row) => (
          <FontRow
            key={row.key}
            row={row}
            active={row.family === chosen}
            favorite={favoriteSet.has(row.key)}
            previewText={previewText}
            onVisible={loadPreview}
            onApply={apply}
            onFavorite={toggleFavorite}
          />
        ))}
      </ul>
      {selectable.length === 0 && <p className="muted fine">No installed or bundled fonts match.</p>}
      {metadataOnly.length > 0 && (
        <>
          <p className="muted fine">In the registry, not installed on this Mac — shown as metadata only.</p>
          <ul className="font-list registry-only">
            {metadataOnly.map((row) => (
              <li key={row.key} className="font-row">
                <button type="button" disabled title="Not installed — metadata only">
                  {row.family}
                </button>
                <span className="font-badge">{badgeFor(row)}</span>
              </li>
            ))}
          </ul>
        </>
      )}
      {registryError && <p className="muted fine">Font registry unavailable: {registryError}. Installed fonts still list above.</p>}
      <div className="font-import">
        <input aria-label="Font folder path" placeholder="Font folder path" value={path} onChange={(event) => setPath(event.target.value)} />
        <button type="button" onClick={() => void importFolder().catch((exc: Error) => setNotice(exc.message))}>Import</button>
      </div>
      {notice && <p className="muted fine">{notice}</p>}
    </div>
  );
}

function FontRow({
  row,
  active,
  favorite,
  previewText,
  onVisible,
  onApply,
  onFavorite,
}: {
  row: FamilyRow;
  active: boolean;
  favorite: boolean;
  previewText: string;
  onVisible: (row: FamilyRow, weight: number | null) => void;
  onApply: (row: FamilyRow) => Promise<void>;
  onFavorite: (row: FamilyRow) => void;
}) {
  const ref = useRef<HTMLLIElement>(null);
  const reported = useRef(false);

  useEffect(() => {
    const node = ref.current;
    if (!node || reported.current) return;
    if (!("IntersectionObserver" in window)) {
      reported.current = true;
      onVisible(row, null);
      return;
    }
    const observer = new IntersectionObserver(
      (entries) => {
        if (entries.some((entry) => entry.isIntersecting) && !reported.current) {
          reported.current = true;
          onVisible(row, null);
          observer.disconnect();
        }
      },
      { rootMargin: "120px" },
    );
    observer.observe(node);
    return () => observer.disconnect();
  }, [row, onVisible]);

  return (
    <li ref={ref} className="font-row">
      <button
        type="button"
        className={active ? "active font-choice" : "font-choice"}
        style={{ fontFamily: `"${row.family}"` }}
        onClick={() => void onApply(row)}
        title={previewText}
      >
        {row.family}
      </button>
      <span className="font-badge">{badgeFor(row)}</span>
      <button
        type="button"
        className={favorite ? "icon on font-fav" : "icon font-fav"}
        aria-label={favorite ? `Remove ${row.family} from favorites` : `Add ${row.family} to favorites`}
        title={favorite ? "Favorite" : "Add to favorites"}
        onClick={() => onFavorite(row)}
      >
        <Star size={13} fill={favorite ? "currentColor" : "none"} />
      </button>
    </li>
  );
}
