import { useEffect, useMemo, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { Eye, EyeOff, Lock, LockOpen, Magnet, MousePointer2, Scissors, Volume2, VolumeX, ZoomIn, ZoomOut } from "lucide-react";
import { api, fmtTimecode, type Clip, type Media, type Timeline, type Track } from "../api";
import { slicePeaks, Waveform } from "./waveform";

const HEADER = 128;

function rulerTicks(scrollLeft: number, viewWidth: number, pps: number, span: number) {
  const start = Math.max(0, Math.floor((scrollLeft - HEADER) / pps) - 1);
  const end = Math.min(Math.ceil(span / 1000) + 1, Math.ceil((scrollLeft - HEADER + viewWidth) / pps) + 2);
  const ticks: number[] = [];
  for (let second = start; second <= end; second += 1) ticks.push(second);
  return ticks;
}

export function TimelineView({
  timeline,
  duration,
  media,
  peaks,
  durations,
  playheadMs,
  onPlayhead,
  selected,
  onSelect,
  onOperate,
  readOnly,
  playing,
}: {
  timeline: Timeline;
  duration: number;
  media: Media[];
  peaks: Record<string, number[]>;
  durations: Record<string, number>;
  playheadMs: number;
  onPlayhead: (ms: number) => void;
  selected: string[];
  onSelect: (ids: string[]) => void;
  onOperate?: (body: Record<string, unknown>) => Promise<Timeline | void>;
  readOnly?: boolean;
  playing?: boolean;
}) {
  const scroller = useRef<HTMLDivElement>(null);
  const [pps, setPps] = useState(90);
  const [snap, setSnap] = useState(true);
  const [tool, setTool] = useState<"select" | "razor">("select");
  const [trackHeight, setTrackHeight] = useState(52);
  const [markerNote, setMarkerNote] = useState("Marker");
  const [view, setView] = useState({ left: 0, width: 800 });
  const [preview, setPreview] = useState<{ id: string; inMs: number; outMs: number } | null>(null);
  const [posters, setPosters] = useState<Record<string, string>>({});
  const span = Math.max(duration, 1000);
  const width = (span / 1000) * pps;
  const fps = timeline.fps_den ? timeline.fps_num / timeline.fps_den : 30;

  useEffect(() => {
    const element = scroller.current;
    if (!element) return;
    const measure = () => setView({ left: element.scrollLeft, width: element.clientWidth });
    measure();
    const observer = new ResizeObserver(measure);
    observer.observe(element);
    return () => observer.disconnect();
  }, []);

  useEffect(() => {
    const element = scroller.current;
    if (!element || !playing) return;
    const x = HEADER + (playheadMs / 1000) * pps;
    if (x < element.scrollLeft + HEADER || x > element.scrollLeft + element.clientWidth - 24) {
      element.scrollLeft = Math.max(0, x - element.clientWidth * 0.35);
    }
  }, [playheadMs, playing, pps]);

  useEffect(() => {
    const ids = [...new Set(timeline.tracks.filter((track) => track.kind === "video").flatMap((track) => track.clips.map((clip) => clip.media_id).filter((id): id is string => Boolean(id))))];
    let stop = false;
    void (async () => {
      const next: Record<string, string> = {};
      for (const id of ids) next[id] = await api.posterUrl(id);
      if (!stop) setPosters(next);
    })();
    return () => {
      stop = true;
    };
  }, [timeline]);

  const names = useMemo(() => new Map(media.map((item) => [item.id, item.name])), [media]);
  const points = useMemo(() => {
    const values = [playheadMs, ...timeline.markers.map((marker) => marker.at_ms)];
    for (const track of timeline.tracks) {
      for (const clip of track.clips) values.push(clip.timeline_in_ms, clip.timeline_out_ms);
    }
    return values;
  }, [playheadMs, timeline]);

  function timeAt(clientX: number) {
    const element = scroller.current;
    if (!element) return 0;
    const rect = element.getBoundingClientRect();
    const x = clientX - rect.left + element.scrollLeft - HEADER;
    return Math.max(0, Math.min(span, (x / pps) * 1000));
  }

  function snapped(ms: number, ignore?: number) {
    if (!snap) return Math.round(ms);
    let best = ms;
    let bestPx = 11;
    for (const point of points) {
      if (ignore != null && Math.abs(point - ignore) < 0.5) continue;
      const distance = Math.abs(point - ms) / 1000 * pps;
      if (distance <= 10 && distance < bestPx) {
        best = point;
        bestPx = distance;
      }
    }
    return Math.round(best);
  }

  function visible(clip: Clip) {
    const laneScroll = Math.max(0, view.left - HEADER);
    const start = (laneScroll / pps) * 1000 - 400;
    const end = ((laneScroll + view.width) / pps) * 1000 + 400;
    return clip.timeline_out_ms >= start && clip.timeline_in_ms <= end;
  }

  async function splitAt(ms: number, clip?: Clip) {
    if (!onOperate) return;
    const target = clip || timeline.tracks.flatMap((track) => track.clips).find((item) => item.timeline_in_ms < ms && ms < item.timeline_out_ms);
    if (!target) return;
    await onOperate({ type: "SplitClip", start_ms: Math.round(ms), params: { clip_id: target.id }, reason: "Split" });
  }

  async function ripple(ids: string[]) {
    if (!onOperate) return;
    let current = timeline;
    const ordered = current.tracks.flatMap((track) => track.clips).filter((clip) => ids.includes(clip.id)).sort((a, b) => b.timeline_in_ms - a.timeline_in_ms);
    for (const original of ordered) {
      const clip = current.tracks.flatMap((track) => track.clips).find((item) => item.id === original.id);
      if (!clip) continue;
      const next = await onOperate({
        type: "RemoveRange",
        start_ms: clip.timeline_in_ms,
        end_ms: clip.timeline_out_ms,
        params: { domain: "timeline" },
        reason: "Ripple delete",
      });
      if (next) current = next;
    }
  }

  function beginTrim(event: ReactPointerEvent, clip: Clip, edge: "in" | "out") {
    if (!onOperate || readOnly) return;
    event.stopPropagation();
    event.preventDefault();
    const origin = edge === "in" ? clip.timeline_in_ms : clip.timeline_out_ms;
    const move = (ev: PointerEvent) => {
      const next = snapped(timeAt(ev.clientX), origin);
      const inMs = edge === "in" ? Math.min(next, clip.timeline_out_ms - 1) : clip.timeline_in_ms;
      const outMs = edge === "out" ? Math.max(next, clip.timeline_in_ms + 1) : clip.timeline_out_ms;
      setPreview({ id: clip.id, inMs, outMs });
    };
    const up = async (ev: PointerEvent) => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      const next = snapped(timeAt(ev.clientX), origin);
      const inMs = edge === "in" ? Math.min(next, clip.timeline_out_ms - 1) : clip.timeline_in_ms;
      const outMs = edge === "out" ? Math.max(next, clip.timeline_in_ms + 1) : clip.timeline_out_ms;
      setPreview(null);
      if (inMs === clip.timeline_in_ms && outMs === clip.timeline_out_ms) return;
      await onOperate({
        type: "TrimClip",
        start_ms: inMs,
        end_ms: outMs,
        params: { clip_id: clip.id, timeline_in_ms: inMs, timeline_out_ms: outMs },
        reason: "Trim",
      });
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  }

  async function flag(track: Track, key: "locked" | "hidden" | "mute" | "solo", value: boolean) {
    if (!onOperate) return;
    await onOperate({ type: "SetTrackState", params: { track_id: track.id, [key]: value }, reason: "Track state" });
  }

  return (
    <div className="timeline-view">
      {!readOnly && (
        <div className="toolbar">
          <button type="button" className={tool === "select" ? "icon on" : "icon"} title="Select" aria-label="Select" onClick={() => setTool("select")}><MousePointer2 size={15} /></button>
          <button type="button" className={tool === "razor" ? "icon on" : "icon"} title="Razor" aria-label="Razor" onClick={() => setTool("razor")}><Scissors size={15} /></button>
          <button type="button" disabled={!selected.length} onClick={() => void splitAt(playheadMs)}>Split</button>
          <button type="button" disabled={!selected.length} onClick={() => void ripple(selected)}>Ripple</button>
          <button type="button" className={snap ? "icon on" : "icon"} title={snap ? "Snapping on" : "Snapping off"} aria-label="Snapping" onClick={() => setSnap((value) => !value)}><Magnet size={15} /></button>
          <button type="button" className="icon" title="Zoom out" aria-label="Zoom out" onClick={() => setPps((value) => Math.max(24, value / 1.25))}><ZoomOut size={15} /></button>
          <button type="button" className="icon" title="Zoom in" aria-label="Zoom in" onClick={() => setPps((value) => Math.min(480, value * 1.25))}><ZoomIn size={15} /></button>
          <input aria-label="Marker comment" value={markerNote} onChange={(event) => setMarkerNote(event.target.value)} />
          <button type="button" onClick={() => void onOperate?.({ type: "CreateMarker", start_ms: Math.round(playheadMs), params: { comment: markerNote || "Marker" }, reason: "Marker" })}>Marker</button>
          <label className="muted">Height <input aria-label="Track height" type="range" min={36} max={96} value={trackHeight} onChange={(event) => setTrackHeight(Number(event.target.value))} /></label>
          <span className="timecode">{fmtTimecode(playheadMs, fps)}</span>
        </div>
      )}
      <div
        className="tl-scroll"
        ref={scroller}
        onScroll={(event) => setView({ left: event.currentTarget.scrollLeft, width: event.currentTarget.clientWidth })}
      >
        <div className="tl-inner" style={{ width: HEADER + width }}>
          <div className="ruler" onPointerDown={(event) => onPlayhead(snapped(timeAt(event.clientX)))}>
            <div className="track-head sticky" />
            {rulerTicks(view.left, view.width, pps, span).map((second) => (
              <span key={second} style={{ left: HEADER + second * pps }}>{fmtTimecode(second * 1000, fps)}</span>
            ))}
          </div>
          {timeline.tracks.map((track) => (
            <div className="track" key={track.id} style={{ height: trackHeight }}>
              <div className="track-head sticky">
                <strong>{track.name}</strong>
                <span className="row">
                  {track.kind !== "audio" && (
                    <button type="button" className={track.hidden ? "icon on" : "icon"} disabled={readOnly} title={track.hidden ? "Show track" : "Hide track"} aria-label={track.hidden ? "Show track" : "Hide track"} onClick={() => void flag(track, "hidden", !track.hidden)}>
                      {track.hidden ? <EyeOff size={13} /> : <Eye size={13} />}
                    </button>
                  )}
                  {track.kind === "audio" && (
                    <button type="button" className={track.mute ? "icon on" : "icon"} disabled={readOnly} title={track.mute ? "Unmute" : "Mute"} aria-label={track.mute ? "Unmute" : "Mute"} onClick={() => void flag(track, "mute", !track.mute)}>
                      {track.mute ? <VolumeX size={13} /> : <Volume2 size={13} />}
                    </button>
                  )}
                  {track.kind === "audio" && (
                    <button type="button" className={track.solo ? "icon on" : "icon"} disabled={readOnly} title="Solo" aria-label="Solo" onClick={() => void flag(track, "solo", !track.solo)}>S</button>
                  )}
                  <button type="button" className={track.locked ? "icon on" : "icon"} disabled={readOnly} title={track.locked ? "Unlock" : "Lock"} aria-label={track.locked ? "Unlock" : "Lock"} onClick={() => void flag(track, "locked", !track.locked)}>
                    {track.locked ? <Lock size={13} /> : <LockOpen size={13} />}
                  </button>
                </span>
              </div>
              <div
                className={`lane ${track.kind}`}
                onPointerDown={(event) => {
                  if (event.target === event.currentTarget) onPlayhead(snapped(timeAt(event.clientX)));
                }}
              >
                {track.clips.filter(visible).map((clip) => {
                  const shown = preview?.id === clip.id ? preview : { inMs: clip.timeline_in_ms, outMs: clip.timeline_out_ms };
                  const label = clip.text || (clip.media_id && names.get(clip.media_id)) || clip.role || track.name;
                  const wave = clip.media_id && peaks[clip.media_id] && track.kind === "audio"
                    ? slicePeaks(peaks[clip.media_id], durations[clip.media_id] || 1, clip.source_in_ms || 0, clip.source_out_ms || 0)
                    : [];
                  return (
                    <div
                      key={clip.id}
                      className={`clip ${tone(track, clip)} ${track.kind === "video" && clip.media_id && posters[clip.media_id] ? "has-thumb" : ""} ${selected.includes(clip.id) ? "on" : ""}`}
                      style={{ left: (shown.inMs / 1000) * pps, width: Math.max(8, ((shown.outMs - shown.inMs) / 1000) * pps) }}
                      title={label}
                      onPointerDown={(event) => {
                        if (readOnly || !onOperate) {
                          onSelect([clip.id]);
                          return;
                        }
                        const at = timeAt(event.clientX);
                        if (tool === "razor") {
                          void splitAt(at, clip);
                          return;
                        }
                        const rect = event.currentTarget.getBoundingClientRect();
                        if (event.clientX - rect.left < 7) beginTrim(event, clip, "in");
                        else if (rect.right - event.clientX < 7) beginTrim(event, clip, "out");
                        else if (event.metaKey || event.ctrlKey) onSelect(selected.includes(clip.id) ? selected.filter((id) => id !== clip.id) : [...selected, clip.id]);
                        else onSelect([clip.id]);
                        onPlayhead(snapped(at));
                      }}
                      onContextMenu={(event) => {
                        event.preventDefault();
                        onSelect([clip.id]);
                      }}
                    >
                      {track.kind === "video" && clip.media_id && posters[clip.media_id] && <img className="clip-thumb" alt="" src={posters[clip.media_id]} />}
                      <em>{label}</em>
                      {wave.length > 0 && <Waveform peaks={wave} />}
                    </div>
                  );
                })}
                {track.kind === "video" && timeline.markers.map((marker) => (
                  <div key={marker.id} className="marker" style={{ left: (marker.at_ms / 1000) * pps }} title={marker.comment} />
                ))}
              </div>
            </div>
          ))}
          <div className="playhead" style={{ left: HEADER + (playheadMs / 1000) * pps }} />
        </div>
      </div>
      {!readOnly && <p className="muted fine" style={{ padding: "4px 8px" }}>Moving a whole clip to a new time is not implemented. Drag an edge to trim. Live audio meters are not implemented.</p>}
    </div>
  );
}

export function EmptyTimeline() {
  const lanes = [
    { name: "Video", kind: "video" },
    { name: "Dialogue", kind: "audio" },
    { name: "Sound", kind: "audio" },
    { name: "Captions", kind: "captions" },
  ];
  return (
    <div className="timeline-view">
      <div className="toolbar"><span className="muted">No sequence yet</span></div>
      <div className="tl-scroll">
        <div className="tl-inner" style={{ minWidth: "100%" }}>
          <div className="ruler">
            <div className="track-head sticky" />
            <span style={{ left: 148 }}>00:00:00:00</span>
          </div>
          {lanes.map((lane) => (
            <div className="track" key={lane.name} style={{ height: 52 }}>
              <div className="track-head sticky"><strong>{lane.name}</strong></div>
              <div className={`lane ${lane.kind}`} />
            </div>
          ))}
        </div>
      </div>
      <p className="muted fine" style={{ padding: "4px 8px" }}>These lanes are empty. An edit builds the sequence from the imported footage.</p>
    </div>
  );
}

function tone(track: Track, clip: Clip) {
  const effect = clip.effects?.length ? "effects" : "";
  if (track.kind === "captions") return `captions ${effect}`;
  if (track.kind === "video") return `video ${effect}`;
  if (clip.role === "music") return "music";
  if (clip.role === "sfx") return "sfx";
  return "dialogue";
}
