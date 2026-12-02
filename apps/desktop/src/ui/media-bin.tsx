import { useEffect, useMemo, useState, type MouseEvent } from "react";
import { FolderOpen, LayoutGrid, List, Search } from "lucide-react";
import { api, fmtTime, fpsOf, type Media } from "../api";
import { inTauri } from "./import";
import { Waveform } from "./waveform";

type KindFilter = "all" | "video" | "audio" | "reference";

export function MediaBin({
  items,
  selected,
  peaks,
  onSelect,
  onImport,
  onAnalyze,
  onRelink,
  onDropPaths,
}: {
  items: Media[];
  selected: string[];
  peaks: Record<string, number[]>;
  onSelect: (ids: string[]) => void;
  onImport: (paths: string[], kind?: string) => void;
  onAnalyze: (media: Media) => void;
  onRelink: (media: Media, path: string) => void;
  onDropPaths: (paths: string[]) => void;
}) {
  const [kind, setKind] = useState<KindFilter>("all");
  const [query, setQuery] = useState("");
  const [sort, setSort] = useState<"name" | "duration" | "kind">("name");
  const [grid, setGrid] = useState(false);
  const [advanced, setAdvanced] = useState(false);
  const [paths, setPaths] = useState("");
  const [posters, setPosters] = useState<Record<string, string>>({});
  const [menu, setMenu] = useState<{ x: number; y: number; media: Media } | null>(null);

  useEffect(() => {
    let stop = false;
    void (async () => {
      const next: Record<string, string> = {};
      for (const item of items) {
        if (!item.probe.video_codec) continue;
        next[item.id] = await api.posterUrl(item.id);
      }
      if (!stop) setPosters(next);
    })();
    return () => {
      stop = true;
    };
  }, [items]);

  const shown = useMemo(() => {
    const text = query.trim().toLowerCase();
    const filtered = items.filter((item) => {
      if (text && !item.name.toLowerCase().includes(text) && !item.kind.includes(text)) return false;
      if (kind === "reference") return item.kind === "reference";
      if (kind === "video") return Boolean(item.probe.video_codec) && item.kind !== "reference";
      if (kind === "audio") return Boolean(item.probe.audio_codec) && !item.probe.video_codec;
      return true;
    });
    return filtered.sort((a, b) => {
      if (kind === "all" && (a.kind === "reference") !== (b.kind === "reference")) return a.kind === "reference" ? 1 : -1;
      if (sort === "duration") return (b.probe.duration_ms || 0) - (a.probe.duration_ms || 0);
      if (sort === "kind") return a.kind.localeCompare(b.kind) || a.name.localeCompare(b.name);
      return a.name.localeCompare(b.name);
    });
  }, [items, kind, query, sort]);

  function choose(item: Media, event: MouseEvent) {
    if (event.metaKey || event.ctrlKey) {
      onSelect(selected.includes(item.id) ? selected.filter((id) => id !== item.id) : [...selected, item.id]);
      return;
    }
    if (event.shiftKey && selected.length) {
      const ids = shown.map((media) => media.id);
      const from = ids.indexOf(selected[selected.length - 1]);
      const to = ids.indexOf(item.id);
      if (from >= 0 && to >= 0) {
        const [start, end] = from < to ? [from, to] : [to, from];
        onSelect(ids.slice(start, end + 1));
        return;
      }
    }
    onSelect([item.id]);
  }

  return (
    <div className="bin" onClick={() => setMenu(null)}>
      <div className="row tight">
        <Search size={14} />
        <input aria-label="Search media" value={query} placeholder="Search" onChange={(event) => setQuery(event.target.value)} />
        <button type="button" className="icon" title={grid ? "List" : "Grid"} aria-label={grid ? "List" : "Grid"} onClick={() => setGrid((value) => !value)}>
          {grid ? <List size={15} /> : <LayoutGrid size={15} />}
        </button>
      </div>
      <div className="filters">
        {(["all", "video", "audio", "reference"] as KindFilter[]).map((item) => (
          <button key={item} type="button" className={kind === item ? "on" : ""} onClick={() => setKind(item)}>{item[0].toUpperCase() + item.slice(1)}</button>
        ))}
      </div>
      <div className="row tight">
        <button type="button" onClick={() => void onImport([], undefined)}>Import</button>
        <button type="button" className="icon" title="Import folder" aria-label="Import folder" onClick={() => void onImport([], "folder")}><FolderOpen size={15} /></button>
        <select aria-label="Sort" value={sort} onChange={(event) => setSort(event.target.value as "name" | "duration" | "kind")}>
          <option value="name">Name</option>
          <option value="duration">Duration</option>
          <option value="kind">Kind</option>
        </select>
        <button type="button" className="ghost" onClick={() => setAdvanced((value) => !value)}>Advanced</button>
      </div>
      {advanced && (
        <div className="note tight">
          <p className="muted">{inTauri() ? "Paste absolute paths when a dialog is not enough." : "This browser session cannot read a file dialog path. Paste one absolute path per line."}</p>
          <textarea value={paths} onChange={(event) => setPaths(event.target.value)} />
          <div className="row tight">
            <button type="button" onClick={() => { onImport(paths.split("\n").map((line) => line.trim()).filter(Boolean)); setPaths(""); }}>Import paths</button>
            <button type="button" onClick={() => onImport(paths.split("\n").map((line) => line.trim()).filter(Boolean), "reference")}>As reference</button>
          </div>
        </div>
      )}
      <div
        className={grid ? "bin-grid bin-scroll" : "bin-list bin-scroll"}
        onDragOver={(event) => event.preventDefault()}
        onDrop={(event) => {
          event.preventDefault();
          const dropped = [...event.dataTransfer.files];
          const fromPaths = dropped.map((file) => ("path" in file ? String((file as File & { path?: string }).path || "") : "")).filter(Boolean);
          if (fromPaths.length) onDropPaths(fromPaths);
          else if (dropped.length) onDropPaths([]);
        }}
      >
        {shown.map((item, index) => (
          <span key={item.id} style={{ display: "contents" }}>
          {kind === "all" && (index === 0 || (shown[index - 1].kind === "reference") !== (item.kind === "reference")) && (
            <p className="group-label">{item.kind === "reference" ? "Reference" : "Session"}</p>
          )}
          <button
            type="button"
            className={selected.includes(item.id) ? "bin-item on" : "bin-item"}
            onClick={(event) => choose(item, event)}
            onDoubleClick={() => onSelect([item.id])}
            onContextMenu={(event) => {
              event.preventDefault();
              onSelect(selected.includes(item.id) ? selected : [item.id]);
              setMenu({ x: event.clientX, y: event.clientY, media: item });
            }}
          >
            {posters[item.id] && <img src={posters[item.id]} alt="" onError={(event) => { event.currentTarget.style.display = "none"; }} />}
            <strong>{item.name}</strong>
            <span className="muted">{item.kind}{item.kind === "reference" ? " · reference" : ""} · {fmtTime(item.probe.duration_ms)}</span>
            <span className="muted">{item.probe.width && item.probe.height ? `${item.probe.width}×${item.probe.height}` : "No picture"} · {fpsOf(item.probe).toFixed(2)} fps</span>
            {peaks[item.id]?.length ? <Waveform peaks={peaks[item.id]} /> : null}
            {item.probe.hdr && <span className="error">HDR. Export will not convert this unless you allow it.</span>}
          </button>
          </span>
        ))}
        {shown.length === 0 && <p className="muted">No media in this view.</p>}
      </div>
      {menu && (
        <div className="menu" style={{ left: menu.x, top: menu.y }} onClick={(event) => event.stopPropagation()}>
          <button type="button" onClick={() => { onAnalyze(menu.media); setMenu(null); }}>Analyze</button>
          <button type="button" onClick={() => { onSelect([menu.media.id]); setMenu(null); }}>Use as source</button>
          <button type="button" onClick={() => {
            const path = window.prompt("Absolute path to the replacement file", menu.media.path);
            if (path) onRelink(menu.media, path);
            setMenu(null);
          }}>Relink</button>
        </div>
      )}
    </div>
  );
}
