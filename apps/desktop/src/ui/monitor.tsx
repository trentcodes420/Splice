import { useEffect, useRef, useState, type ReactNode } from "react";
import { ChevronLeft, ChevronRight, Grid2x2, Maximize2, Pause, Play, Scan, SkipBack, SkipForward, ZoomIn } from "lucide-react";
import { fmtTimecode } from "../api";

export type MonitorHandle = {
  toggle: () => void;
  step: (direction: number) => void;
};

export function Monitor({
  title,
  src,
  empty,
  fps,
  playheadMs,
  onPlayhead,
  follow,
  stale,
  aspect = 16 / 9,
  onReady,
  onPlaying,
  marks,
  onMarks,
  markAction,
  onMarkAction,
  tools,
}: {
  title: string;
  src: string;
  empty: ReactNode;
  fps: number;
  playheadMs?: number;
  onPlayhead?: (ms: number) => void;
  follow?: boolean;
  stale?: string | null;
  aspect?: number;
  onReady?: (handle: MonitorHandle | null) => void;
  onPlaying?: (playing: boolean) => void;
  marks?: { inMs: number | null; outMs: number | null };
  onMarks?: (marks: { inMs: number | null; outMs: number | null }) => void;
  markAction?: string;
  onMarkAction?: () => void;
  tools?: ReactNode;
}) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const [playing, setPlaying] = useState(false);
  const [zoom, setZoom] = useState(1);
  const [guides, setGuides] = useState(false);
  const [time, setTime] = useState(0);
  const [duration, setDuration] = useState(0);
  const [size, setSize] = useState("");

  useEffect(() => {
    const video = videoRef.current;
    if (!onReady || !video) return;
    const handle = {
      toggle: () => {
        if (video.paused) void video.play();
        else video.pause();
      },
      step: (direction: number) => {
        video.pause();
        const frame = 1 / Math.max(fps, 1);
        video.currentTime = Math.max(0, Math.min(video.duration || 0, video.currentTime + direction * frame));
      },
    };
    onReady(handle);
    return () => onReady(null);
  }, [fps, onReady, src]);

  useEffect(() => {
    const video = videoRef.current;
    if (!video || !follow || playheadMs == null || video.readyState < 1) return;
    const target = playheadMs / 1000;
    if (Number.isFinite(video.duration) && Math.abs(video.currentTime - target) > 0.045) {
      video.currentTime = Math.max(0, Math.min(video.duration, target));
    }
  }, [follow, playheadMs]);

  function step(direction: number) {
    const video = videoRef.current;
    if (!video) return;
    video.pause();
    const frame = 1 / Math.max(fps, 1);
    video.currentTime = Math.max(0, Math.min(video.duration || 0, video.currentTime + direction * frame));
  }

  const shown = follow && playheadMs != null ? playheadMs : time * 1000;
  const frameRate = fps > 0 ? fps : 30;

  function go(seconds: number) {
    const video = videoRef.current;
    if (!video) return;
    video.pause();
    video.currentTime = Math.max(0, Math.min(video.duration || 0, seconds));
  }

  return (
    <div className="monitor" data-aspect={aspect}>
      <div className="monitor-head">
        <span>{title}</span>
        <span className="row">
          {tools}
          <span className="muted">{size || "No picture"} · {frameRate.toFixed(frameRate % 1 ? 2 : 0)} fps</span>
        </span>
      </div>
      <div className="stage-picture">
        {src ? (
          <video
            ref={videoRef}
            src={src}
            style={{ transform: `scale(${zoom})` }}
            onPlay={() => { setPlaying(true); onPlaying?.(true); }}
            onPause={() => { setPlaying(false); onPlaying?.(false); }}
            onTimeUpdate={(event) => {
              const next = event.currentTarget.currentTime;
              setTime(next);
              if (follow && onPlayhead && playing) onPlayhead(next * 1000);
            }}
            onLoadedMetadata={(event) => {
              const video = event.currentTarget;
              setDuration(video.duration || 0);
              setSize(video.videoWidth ? `${video.videoWidth}×${video.videoHeight}` : "");
            }}
            onDoubleClick={(event) => void event.currentTarget.requestFullscreen()}
          />
        ) : (
          <div className="empty-picture">{empty}</div>
        )}
        {guides && src && (
          <div className="guides" title="Safe-area guides. These lines are not measured from the picture.">
            <span />
          </div>
        )}
      </div>
      {stale && <p className="note tight">{stale}</p>}
      <div className="transport">
        <button type="button" className="icon" title="Go to start" aria-label="Go to start" disabled={!src} onClick={() => go(0)}><SkipBack size={15} /></button>
        <button type="button" className="icon" title="Previous frame" aria-label="Previous frame" disabled={!src} onClick={() => step(-1)}><ChevronLeft size={16} /></button>
        <button type="button" className="icon" title={playing ? "Pause" : "Play"} aria-label={playing ? "Pause" : "Play"} disabled={!src} onClick={() => {
          const video = videoRef.current;
          if (!video) return;
          if (video.paused) void video.play();
          else video.pause();
        }}>{playing ? <Pause size={15} /> : <Play size={15} />}</button>
        <button type="button" className="icon" title="Next frame" aria-label="Next frame" disabled={!src} onClick={() => step(1)}><ChevronRight size={16} /></button>
        <button type="button" className="icon" title="Go to end" aria-label="Go to end" disabled={!src} onClick={() => go(duration)}><SkipForward size={15} /></button>
        <input
          className="scrub"
          type="range"
          min={0}
          max={Math.max(duration, 0.01)}
          step={1 / Math.max(frameRate, 1)}
          value={Math.min(shown / 1000, duration || 0)}
          disabled={!src}
          aria-label="Playhead"
          onChange={(event) => {
            const next = Number(event.target.value);
            const video = videoRef.current;
            if (video) video.currentTime = next;
            setTime(next);
            if (follow && onPlayhead) onPlayhead(next * 1000);
          }}
        />
        <span className="timecode">{fmtTimecode(shown, frameRate)}</span>
        <button type="button" className="icon" title="Fit" aria-label="Fit" onClick={() => setZoom(1)}><Scan size={15} /></button>
        <button type="button" className={zoom === 1 ? "icon" : "icon on"} title={zoom === 1 ? "100 percent" : "200 percent"} aria-label="Playback scale" onClick={() => setZoom((value) => value === 1 ? 2 : 1)}><ZoomIn size={15} /></button>
        <button type="button" className={guides ? "icon on" : "icon"} title="Safe-area guides" aria-label="Safe-area guides" onClick={() => setGuides((value) => !value)}><Grid2x2 size={15} /></button>
        <button type="button" className="icon" title="Fullscreen" aria-label="Fullscreen" disabled={!src} onClick={() => void videoRef.current?.requestFullscreen()}><Maximize2 size={15} /></button>
      </div>
      {onMarks && marks && (
        <div className="transport">
          <button type="button" disabled={!src} onClick={() => onMarks({ ...marks, inMs: shown })}>In</button>
          <button type="button" disabled={!src} onClick={() => onMarks({ ...marks, outMs: shown })}>Out</button>
          <span className="muted">{marks.inMs == null ? "In —" : fmtTimecode(marks.inMs, frameRate)} · {marks.outMs == null ? "Out —" : fmtTimecode(marks.outMs, frameRate)}</span>
          <button type="button" disabled={!onMarkAction || marks.inMs == null || marks.outMs == null || marks.outMs <= marks.inMs} onClick={onMarkAction}>{markAction}</button>
        </div>
      )}
    </div>
  );
}
