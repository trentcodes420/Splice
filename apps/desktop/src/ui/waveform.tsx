import { useEffect, useRef } from "react";

export function Waveform({ peaks, className }: { peaks: number[]; className?: string }) {
  const ref = useRef<HTMLCanvasElement>(null);
  useEffect(() => {
    const canvas = ref.current;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const width = Math.max(1, Math.floor(rect.width * window.devicePixelRatio));
    const height = Math.max(1, Math.floor(rect.height * window.devicePixelRatio));
    canvas.width = width;
    canvas.height = height;
    const context = canvas.getContext("2d");
    if (!context) return;
    context.clearRect(0, 0, width, height);
    context.strokeStyle = "#c4b49a";
    context.lineWidth = Math.max(1, window.devicePixelRatio);
    context.beginPath();
    const mid = height / 2;
    const step = width / Math.max(peaks.length, 1);
    peaks.forEach((peak, index) => {
      const size = Math.max(1, Math.min(1, peak) * mid);
      const x = index * step;
      context.moveTo(x, mid - size);
      context.lineTo(x, mid + size);
    });
    context.stroke();
  }, [peaks]);
  return <canvas ref={ref} className={className || "wave"} />;
}

export function slicePeaks(peaks: number[], durationMs: number, startMs: number, endMs: number) {
  if (!peaks.length || durationMs <= 0) return [];
  const start = Math.max(0, Math.floor((startMs / durationMs) * peaks.length));
  const end = Math.min(peaks.length, Math.ceil((endMs / durationMs) * peaks.length));
  return peaks.slice(start, Math.max(start + 1, end));
}
