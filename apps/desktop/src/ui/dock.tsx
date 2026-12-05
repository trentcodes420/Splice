import { useEffect, useMemo, useState } from "react";
import { ArrowRight, Hand, MousePointer2, MoveHorizontal, PenLine, Scissors, Type, UnfoldHorizontal } from "lucide-react";
import { api, fmtTime, type Clip, type FontFace, type Media, type Timeline, type Track } from "../api";
import { choosePaths } from "./import";

export type EditTool = "select" | "razor";

export function ToolWell({ tool, onTool }: { tool: EditTool; onTool: (tool: EditTool) => void }) {
  return (
    <div className="tool-well" role="toolbar" aria-label="Tools">
      <button type="button" className={tool === "select" ? "on" : ""} title="Selection" aria-label="Selection" onClick={() => onTool("select")}><MousePointer2 size={16} /></button>
      <button type="button" disabled title="Track select forward is not implemented" aria-label="Track select forward is not implemented"><ArrowRight size={16} /></button>
      <button type="button" disabled title="The ripple tool is not implemented. Ripple delete is in the timeline bar." aria-label="The ripple tool is not implemented"><UnfoldHorizontal size={16} /></button>
      <button type="button" className={tool === "razor" ? "on" : ""} title="Razor" aria-label="Razor" onClick={() => onTool("razor")}><Scissors size={16} /></button>
      <button type="button" disabled title="Slip is not implemented" aria-label="Slip is not implemented"><MoveHorizontal size={16} /></button>
      <button type="button" disabled title="Pen is not implemented" aria-label="Pen is not implemented"><PenLine size={16} /></button>
      <button type="button" disabled title="Hand is not implemented" aria-label="Hand is not implemented"><Hand size={16} /></button>
      <button type="button" disabled title="Type is not implemented" aria-label="Type is not implemented"><Type size={16} /></button>
    </div>
  );
}

export function MeterColumn() {
  return (
    <aside className="meters" aria-label="Audio meters">
      <div className="meter-scale"><span>0</span><span>−12</span><span>−24</span><span>−48</span></div>
      <div className="meter-pair" aria-hidden="true"><i /><i /></div>
      <p>Live meters are not implemented.</p>
    </aside>
  );
}

export function PanelNote({ title, body }: { title: string; body: string }) {
  return (
    <div className="panel-note">
      <h2>{title}</h2>
      <p>{body}</p>
    </div>
  );
}

export function ClipMixer({
  timeline,
  selected,
  onOperate,
}: {
  timeline: Timeline | null;
  selected: string[];
  onOperate: (body: Record<string, unknown>) => Promise<Timeline | void>;
}) {
  const rows = audioRows(timeline, selected);
  if (!timeline) return <PanelNote title="Audio clip mixer" body="A sequence has no audio clips yet." />;
  return (
    <div className="mixer">
      {rows.length === 0 && <p className="muted">Select an audio clip, or edit a sequence that has sound.</p>}
      <div className="mixer-strips">
        {rows.map(({ track, clip }) => (
          <label key={clip.id}>
            <span>{track.name}</span>
            <strong>{clip.gain_db ?? 0} dB</strong>
            <input
              aria-label={`${track.name} volume`}
              type="range"
              min={-24}
              max={12}
              step={0.5}
              value={clip.gain_db ?? 0}
              onChange={(event) => void onOperate({
                type: "SetAudioGain",
                params: { clip_id: clip.id, gain_db: Number(event.target.value) },
                reason: "Set gain",
              })}
            />
          </label>
        ))}
      </div>
      <p className="muted fine">Pan, fades, and automation read/write are not implemented. The fader writes the clip gain.</p>
    </div>
  );
}

export function MediaInfo({ media }: { media: Media | null }) {
  if (!media) return <PanelNote title="Info" body="Select a project item. Extra metadata columns are not implemented." />;
  const probe = media.probe;
  return (
    <div className="panel-note">
      <h2>{media.name}</h2>
      <p>{probe.width || "—"}×{probe.height || "—"} · {fmtTime(probe.duration_ms)} · {media.kind}</p>
      <p className="muted fine">Disk browsing and a metadata schema are not implemented. These fields come from the file probe.</p>
    </div>
  );
}

export function MarkerList({ timeline }: { timeline: Timeline | null }) {
  if (!timeline) return <PanelNote title="Markers" body="Markers appear here after a sequence exists." />;
  if (!timeline.markers.length) return <PanelNote title="Markers" body="No markers. Add one from the timeline bar." />;
  return (
    <ul className="marker-list">
      {timeline.markers.map((marker) => (
        <li key={marker.id}><span>{fmtTime(marker.at_ms)}</span> {marker.comment || "Marker"}</li>
      ))}
    </ul>
  );
}

// Superseded by FontBrowser (ui/font-browser.tsx), which adds the
// registry, categories, favorites and lazy previews. Kept exported
// for rollback; App.tsx no longer renders it.
export function TextPanel({
  clip,
  fonts,
  onOperate,
  onImported,
}: {
  clip: Clip | null;
  fonts: FontFace[];
  onOperate: (body: Record<string, unknown>) => Promise<Timeline | void>;
  onImported: (faces: FontFace[]) => void;
}) {
  const [query, setQuery] = useState("");
  const [path, setPath] = useState("");
  const [notice, setNotice] = useState("");
  const families = useMemo(() => {
    const names = new Map<string, FontFace>();
    for (const face of fonts) {
      const current = names.get(face.family);
      if (!current || /regular|roman|book/i.test(face.style)) names.set(face.family, face);
    }
    return [...names.values()].sort((a, b) => a.family.localeCompare(b.family));
  }, [fonts]);
  const shown = families.filter((face) => face.family.toLowerCase().includes(query.trim().toLowerCase()));
  const chosen = clip?.style?.font_family || "";
  const missing = Boolean(chosen) && !families.some((face) => face.family === chosen);
  const preview = families.find((face) => face.family === chosen);

  useEffect(() => {
    if (!preview) return;
    let cancel = false;
    void (async () => {
      try {
        const url = await api.fontFileUrl(preview.id);
        const loaded = new FontFace(preview.family, `url(${url})`);
        await loaded.load();
        if (!cancel) document.fonts.add(loaded);
      } catch {
        // The family name still previews through the installed font.
      }
    })();
    return () => {
      cancel = true;
    };
  }, [preview]);

  async function apply(family: string) {
    if (!clip) {
      setNotice("Select a caption clip to use this font.");
      return;
    }
    setNotice("");
    await onOperate({
      type: "UpdateCaption",
      params: { clip_id: clip.id, font_family: family },
      reason: "Set caption font",
    });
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
    <div className="text-panel">
      <p className="muted fine">Pop, bounce, and shake are not implemented. Karaoke highlighting uses the measured word times in the next render.</p>
      {missing && <p className="missing-font">Missing font: {chosen}</p>}
      {chosen && !missing && <p className="font-preview" style={{ fontFamily: `"${chosen}"` }}>{chosen}</p>}
      <input aria-label="Find a font" placeholder="Find a font" value={query} onChange={(event) => setQuery(event.target.value)} />
      <ul className="font-list">
        {shown.map((face) => (
          <li key={face.family}>
            <button type="button" className={face.family === chosen ? "active" : ""} style={{ fontFamily: `"${face.family}"` }} onClick={() => void apply(face.family)}>
              {face.family}
            </button>
          </li>
        ))}
      </ul>
      <div className="font-import">
        <input aria-label="Font folder path" placeholder="Font folder path" value={path} onChange={(event) => setPath(event.target.value)} />
        <button type="button" onClick={() => void importFolder().catch((exc: Error) => setNotice(exc.message))}>Import</button>
      </div>
      {notice && <p className="muted fine">{notice}</p>}
    </div>
  );
}

function audioRows(timeline: Timeline | null, selected: string[]) {
  if (!timeline) return [];
  const rows: { track: Track; clip: Clip }[] = [];
  for (const track of timeline.tracks) {
    if (track.kind !== "audio") continue;
    for (const clip of track.clips) {
      if (!selected.length || selected.includes(clip.id)) rows.push({ track, clip });
    }
  }
  return rows;
}
