# Splice

Splice is a local gaming video editor. It runs on this Mac, keeps footage on disk, and does not call a paid inference API.

The desktop shell is Tauri 2, React, and TypeScript. The worker is Python 3.12. FFmpeg renders the timeline. Ollama runs the local models that are already installed.

## Run the desktop app

```bash
cd apps/desktop
npm run tauri dev
```

The Rust shell starts the worker on `127.0.0.1` with a per-launch token. The first compile downloads Rust crates.

## Run the worker and the web UI separately

```bash
cd worker
SPLICE_TOKEN=devtoken SPLICE_HOST=127.0.0.1 SPLICE_PORT=47321 \
  uv run python -m splice
```

```bash
cd apps/desktop
VITE_SPLICE_URL=http://127.0.0.1:47321 VITE_SPLICE_TOKEN=devtoken npm run dev
```

Open `http://localhost:1420`.

## Tests

```bash
cd worker
uv run pytest
```

The tests build short synthetic videos with FFmpeg. They do not load the 27B model. A live model call is recorded in [docs/MODEL_BENCHMARKS.md](docs/MODEL_BENCHMARKS.md) only after it has actually run.

## What this build does

- Import local video and audio, read `ffprobe` metadata, and leave the original file untouched.
- Measure cuts, silence, loudness, and motion.
- Build a non-destructive timeline and render it with FFmpeg: cuts, punch-in zooms, flash, shake, captions, loudness, and a generated whoosh.
- Learn a style profile from a local reference and apply that pacing to different footage.
- Find short-form clips from the same session, reframe them vertically, and remember approvals separately from the long-form edit.
- Keep starter profiles editable. One approved project cannot overwrite a profile. The same correction in two projects can version it.
- A pasted YouTube or Vimeo URL stores public oEmbed metadata only. It does not mark video or audio as analyzed.

## What this build does not do

Premiere Pro export, UXP, Silero, SAM 2, Demucs, and pyannote are not installed or verified here. `mlx-whisper` is installed. See [docs/IMPLEMENTATION_STATUS.md](docs/IMPLEMENTATION_STATUS.md).
