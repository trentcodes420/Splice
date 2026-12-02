import { useEffect, useState } from "react";
import { fmtTime, type Clip, type Timeline, type Track } from "../api";

export function Inspector({
  timeline,
  selected,
  onOperate,
  section = "clip",
}: {
  timeline: Timeline | null;
  selected: string[];
  onOperate: (body: Record<string, unknown>) => Promise<Timeline | void>;
  section?: "clip" | "effects";
}) {
  const found = findClip(timeline, selected[0]);
  if (!timeline) return <p className="muted">Select a clip after an edit builds the sequence. Live audio meters are not implemented.</p>;
  if (!found) {
    return (
      <div className="inspector">
        <p className="secondary">{timeline.sequence.aspect} · {timeline.sequence.width}×{timeline.sequence.height} · revision {timeline.revision}</p>
        <p className="muted">Select a clip. {section === "effects" ? "Effects on that clip show here." : "Transform, timing, and captions show here."}</p>
        {timeline.markers.length > 0 && <p className="muted">{timeline.markers.length} markers. Marker text is stored when the marker is created.</p>}
      </div>
    );
  }
  return <ClipInspector timeline={timeline} track={found.track} clip={found.clip} onOperate={onOperate} section={section} />;
}

function ClipInspector({
  timeline,
  track,
  clip,
  onOperate,
  section,
}: {
  timeline: Timeline;
  track: Track;
  clip: Clip;
  onOperate: (body: Record<string, unknown>) => Promise<Timeline | void>;
  section: "clip" | "effects";
}) {
  const [cx, setCx] = useState(String(clip.transform?.cx ?? 0.5));
  const [cy, setCy] = useState(String(clip.transform?.cy ?? 0.5));
  const [scale, setScale] = useState(String(clip.transform?.scale ?? 1));
  const [speed, setSpeed] = useState(String(clip.effects?.find((effect) => effect.type === "speed")?.factor ?? 1));
  const [gain, setGain] = useState(String(clip.gain_db ?? 0));
  const [text, setText] = useState(clip.text || "");
  const [fontSize, setFontSize] = useState(String(clip.style?.font_size ?? 42));
  const [color, setColor] = useState(clip.style?.color || "#FFFFFF");
  const [outline, setOutline] = useState(String(clip.style?.outline ?? 2));
  const [fade, setFade] = useState(Boolean(clip.style?.fade));
  const [margin, setMargin] = useState(String(clip.style?.margin_v ?? 48));
  const [start, setStart] = useState(String(clip.timeline_in_ms));
  const [end, setEnd] = useState(String(clip.timeline_out_ms));

  useEffect(() => {
    setCx(String(clip.transform?.cx ?? 0.5));
    setCy(String(clip.transform?.cy ?? 0.5));
    setScale(String(clip.transform?.scale ?? 1));
    setSpeed(String(clip.effects?.find((effect) => effect.type === "speed")?.factor ?? 1));
    setGain(String(clip.gain_db ?? 0));
    setText(clip.text || "");
    setFontSize(String(clip.style?.font_size ?? 42));
    setColor(clip.style?.color || "#FFFFFF");
    setOutline(String(clip.style?.outline ?? 2));
    setFade(Boolean(clip.style?.fade));
    setMargin(String(clip.style?.margin_v ?? 48));
    setStart(String(clip.timeline_in_ms));
    setEnd(String(clip.timeline_out_ms));
  }, [clip]);

  return (
    <div className="inspector">
      <p className="muted">{track.name} · {fmtTime(clip.timeline_in_ms)}–{fmtTime(clip.timeline_out_ms)} · {timeline.sequence.width}×{timeline.sequence.height}</p>
      {section === "effects" && track.kind === "video" && (
        <div className="stack">
          {(clip.effects || []).map((effect) => (
            <div key={effect.id} className="effect-row">
              <span>{effect.type} · {fmtTime(effect.start_ms)}</span>
              <button type="button" onClick={() => void onOperate({ type: "RemoveEffect", params: { effect_id: effect.id }, reason: "Remove effect" })}>Remove</button>
            </div>
          ))}
          {(clip.effects || []).length === 0 && <p className="muted">No effects on this clip.</p>}
          <p className="muted fine">Transitions are not implemented. Flash, shake, speed, color, and vignette are stored on the clip when an edit adds them.</p>
        </div>
      )}
      {section === "effects" && track.kind !== "video" && <p className="muted">Effects are stored on video clips.</p>}
      {section === "clip" && track.kind === "video" && (
        <>
          <div className="fields">
            <label>Position X<input value={cx} onChange={(event) => setCx(event.target.value)} /></label>
            <label>Position Y<input value={cy} onChange={(event) => setCy(event.target.value)} /></label>
            <label>Scale<input value={scale} onChange={(event) => setScale(event.target.value)} /></label>
            <label>Speed<input value={speed} onChange={(event) => setSpeed(event.target.value)} /></label>
          </div>
          <div className="row tight">
            <button type="button" onClick={() => void onOperate({ type: "SetTransform", params: { clip_id: clip.id, cx: Number(cx), cy: Number(cy), scale: Number(scale) }, reason: "Set transform" })}>Apply transform</button>
            <button type="button" onClick={() => void applySpeed(clip, Number(speed), onOperate)}>Apply speed</button>
          </div>
          <p className="muted fine">Rotation and opacity are not implemented. Effects are on the Effects tab.</p>
        </>
      )}
      {section === "clip" && track.kind === "audio" && (
        <>
          <label>Volume dB<input value={gain} onChange={(event) => setGain(event.target.value)} /></label>
          <button type="button" onClick={() => void onOperate({ type: "SetAudioGain", params: { clip_id: clip.id, gain_db: Number(gain) }, reason: "Set gain" })}>Apply volume</button>
          <p className="muted fine">Pan, fades, equalization, and compression are not implemented. Live audio meters are not implemented.</p>
        </>
      )}
      {section === "clip" && track.kind === "captions" && (
        <>
          <label>Text<textarea value={text} onChange={(event) => setText(event.target.value)} /></label>
          <div className="fields">
            <label>Size<input value={fontSize} onChange={(event) => setFontSize(event.target.value)} /></label>
            <label>Color<input value={color} onChange={(event) => setColor(event.target.value)} /></label>
            <label>Outline<input value={outline} onChange={(event) => setOutline(event.target.value)} /></label>
            <label>Margin<input value={margin} onChange={(event) => setMargin(event.target.value)} /></label>
            <label>In<input value={start} onChange={(event) => setStart(event.target.value)} /></label>
            <label>Out<input value={end} onChange={(event) => setEnd(event.target.value)} /></label>
          </div>
          <label className="check"><input type="checkbox" checked={fade} onChange={(event) => setFade(event.target.checked)} /> Fade</label>
          <button type="button" onClick={() => void onOperate({
            type: "UpdateCaption",
            start_ms: Number(start),
            end_ms: Number(end),
            params: {
              clip_id: clip.id,
              text,
              font_size: Number(fontSize),
              color,
              outline: Number(outline),
              fade,
              margin_v: Number(margin),
              timeline_in_ms: Number(start),
              timeline_out_ms: Number(end),
            },
            reason: "Update caption",
          })}>Apply caption</button>
          <p className="muted fine">Shadow is not implemented. The caption appears in the next render.</p>
        </>
      )}
    </div>
  );
}

async function applySpeed(clip: Clip, factor: number, onOperate: (body: Record<string, unknown>) => Promise<Timeline | void>) {
  const existing = (clip.effects || []).filter((effect) => effect.type === "speed");
  for (const effect of existing) {
    await onOperate({ type: "RemoveEffect", params: { effect_id: effect.id }, reason: "Remove speed" });
  }
  if (!Number.isFinite(factor) || Math.abs(factor - 1) <= 0.01) return;
  const start = clip.source_in_ms ?? clip.timeline_in_ms;
  const end = clip.source_out_ms ?? clip.timeline_out_ms;
  if (end <= start) return;
  await onOperate({
    type: "AddEffect",
    start_ms: start,
    end_ms: end,
    params: { type: "speed", factor },
    reason: "Set speed",
  });
}

function findClip(timeline: Timeline | null, id?: string) {
  if (!timeline || !id) return null;
  for (const track of timeline.tracks) {
    const clip = track.clips.find((item) => item.id === id);
    if (clip) return { track, clip };
  }
  return null;
}
