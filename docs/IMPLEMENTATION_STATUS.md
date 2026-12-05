# Implementation status

This file describes the code that is in the tree, not the full directive.

## Working in this build

- Python 3.12 worker, SQLite, authenticated loopback API, and a Tauri 2 shell that compiles (`cargo check` passed).
- Media import for files FFmpeg can read, including MP4, MOV, MKV, and WebM when the container is valid. Probe data includes duration, size, codecs, frame rate, variable-frame-rate flag, color metadata, HDR flag, and rotation.
- Frame-difference cuts and motion, FFmpeg silence and loudness, PCM peaks.
- Timeline construction, user operations, undo, redo, and FFmpeg render for cuts, eased punch-in zooms, flash, shake, speed, color, vignette, ASS captions, loudness, and a generated whoosh.
- Ten starter profiles, measured profiles from local references, conflict handling when medians disagree by more than 1.75×, category blend, version history, and rollback. Profiles carry `form`: `long` or `short`.
- Splice Clips: ranked windows from measured shots and silence, one timeline per clip, 9:16 export that does not upscale unless asked, editable crop keyframes, a stacked layout, and approve/reject memory that cannot rewrite a long-form profile from one short.
- Approval diffs the AI timeline against the current one. A single project does not change the profile. The same zoom reduction in two projects versions the profile.
- Jobs can be cancelled, and a restart marks queued or running jobs interrupted so they can be retried.
- Fast, Professional, and Maximum modes. Fast skips models. The other modes call `qwen3.8:27b-mlx` when Ollama has it, then a reviewer. The reviewer is `gemma4:31b-mlx` when that tag is installed, otherwise `qwen3:8b`, and the response says which.

## Verified by tests

`cd worker && uv run pytest` on 1 December 2026: **22 passed**, 1 deprecation warning from FastAPI's TestClient.

The same day, `qwen3.8:27b-mlx` returned valid JSON in 11.42 seconds wall clock (32.2 tokens/second after a 5.7 second load). `gemma4:31b-mlx` is installed and was not loaded during that call. See [MODEL_BENCHMARKS.md](MODEL_BENCHMARKS.md).

The React UI at `http://localhost:1420` was driven against that worker. A project was created, `fixtures/session.mov` imported (8.00 s, 320×180, h264), a Fast edit built timeline revision 1 at 8.00 s, and a preview render played in the program monitor (`readyState` 4, 8 s, 320 px wide, no media error). The style library listed all ten starters. The model panel listed the six installed Ollama tags, named `gemma4:31b-mlx` as reviewer, and reported speech and Silero as not installed. The queue showed the edit and render as succeeded. The Tauri window itself was not launched; `cargo check` is the Rust verification.

The style-transfer test rendered two real files. The learned short-cut profile produced a shorter export than Minimal Editing. A zoom render changed a corner pixel. A URL fixture returned metadata with video and audio marked not analyzed.

## Clips, checked on 1 December 2026

`uv run pytest` in `worker/`: **29 passed**. The FastAPI TestClient warning was gone on that run. The new tests cover distinct windows, a short profile changing duration, a long profile being refused until allowed, a 9:16 render whose left crop keeps a corner pixel and whose center crop does not, a short approval that does not change Funny Moments, and dropping a description that invents an event.

A live review with `qwen3.8:27b-mlx`, `num_ctx` 2048, took 22.28 seconds wall clock and 32.7 tokens per second over 529 tokens. It accepted the measured 0–4000 ms window and rejected the single-shot window. The raw description said "gunfire", which was not in the evidence. That kind of sentence is no longer stored. The model was unloaded afterward.

The browser at `http://localhost:1420`, on the same 8-second fixture, found 2 clips in Fast mode, showed the 100×180 no-upscale note, and played a rendered preview (2.66 s, 100×180, no media error).

`mlx-whisper` 0.4.3 is installed. One call on `fixtures/session.mov`, which is a tone and not speech, used `mlx-community/whisper-large-v3-turbo` and returned a single ".". That is not a transcript. Captions are added only when the recognizer returns words.

## Workstation, checked on 1 December 2026

`uv run pytest` in `worker/`: **30 passed**. The added test mutes a track, refuses a split on a locked track, and writes a caption color and outline into the ASS file.

The Studio page at `http://localhost:1420` was driven on the existing Browser session. The media gutter resize changed the column from 268 px to 460 px. Split at the playhead moved timeline revision 1 to 2 and added a clip; undo restored revision 1. The program monitor stepped from 2.664 s to 2.624 s on a 100×180 render and showed that the picture was from a previous export. An assistant revise, "Make the captions smaller.", returned the worker text "Scaled 0 captions. The style profile was not changed." Import in the browser session reported that a file dialog path is unavailable and pointed at the advanced path field. The same layout was opened at 1100 px wide without a horizontal page overflow. `cargo check` passed with the File and Edit menu and the dialog plugin.

Opening the model list no longer imports MLX. Transcription does not import it in the API process either. See the stability gate below.

## Inference stability, checked on 1 December 2026

`uv run pytest` in `worker/`: **32 passed**. Two of those tests feed the speech parent a child exit of 134 and a JSON payload. The parent stays in the test process and returns `available: false` with the stderr tail when the exit is 134.

`fixtures/spoken-gate.wav` is 1.63 seconds of the macOS `say` sentence "The red key opens the gate.", converted with FFmpeg to 16 kHz mono. Twenty sequential children of `worker/.venv` transcribed it with `mlx-community/whisper-large-v3-turbo`. Every child exited 0. The parent PID stayed 14133. Every transcript was `the red key opens the gate`, and every word had `end_ms` greater than `start_ms`. The first run's words were the 0–100, red 100–260, key 260–480, opens 480–840, the 840–1040, gate 1040–1300, in milliseconds. Wall time was 2.31 seconds for the first child and 1.64–1.72 seconds for the rest. The table is in [CRASH_INVESTIGATION.md](CRASH_INVESTIGATION.md).

After those twenty children, one Ollama JSON call to `qwen3.8:27b-mlx` with `num_ctx` 2048 returned `{"ok": true}` in 7.02 seconds wall clock, 51 tokens, 31.1 tokens per second. The model was then unloaded. `GET /api/ps` was empty. Gemma was not loaded.

No child died on this run, so the speech crash is not open for the editor process. An import of MLX inside the long-lived worker is still the path that exited 134 on the earlier model-list requests. That import is no longer on the request path.

## Studio shell, checked on 1 December 2026

The desktop UI was rebuilt around the same worker. At 1440×900 the media column is 260 px, the program monitor is 848 px wide, the assistant column is 320 px and full height, and the timeline is 366 px under the media and program columns. There is no horizontal page overflow at 1440, 1920, or 2560. Playback of the existing 100×180 export moved the program timecode to 00:00:02:17 and the picture changed with the file. The monitor still says that picture is from a previous export. Publish lists the clip duration presets and says uploading is not implemented. Storage shows the worker's data directory and free space, and says cleanup is not implemented. `tauri dev` started the native process and its worker answered `/health`, `/profiles`, `/projects`, and `/models`. The native window was not photographed; screen recording permission was off.

The pinned FilmCraft CLI at `0b4de505` imported, placed, razored, and rendered `fixtures/session.mov` in a throwaway project; the 0.5 s frame is red (254, 0, 0) beside FFmpeg's (252, 0, 0). That run does not replace the worker: Splice's timeline stays the edit document.

## Captions and fonts, checked on 1 December 2026

`uv run pytest` in `worker/`: **34 passed**. The new test uses the spoken-gate word timings already recorded for `fixtures/spoken-gate.wav` (the 0–100, red 100–260, key 260–480, opens 480–840, the 840–1040, gate 1040–1300). It does not run Whisper again. Those words become one caption, the caption stores the six timings, and the ASS file names Helvetica and writes `\kf` durations 10, 16, 22, 36, 20, and 26 centiseconds. The render command points `fontsdir` at a copy of `Helvetica.ttc`. A caption whose family is `Not A Real Font` raises `font Not A Real Font is not installed` before FFmpeg runs. `fixtures/session.mov` is still a picture fixture, not a transcript.

`GET /fonts` reads the name table of `.ttf`, `.otf`, and `.ttc` files under `/System/Library/Fonts`, `/Library/Fonts`, and `~/Library/Fonts`. On this Mac that catalog has 808 faces, including Helvetica Regular from `/System/Library/Fonts/Helvetica.ttc`. A font file outside those directories is copied into the application data directory. A file already in one of them is referenced. The Text tab lists those families and writes `font_family` through `UpdateCaption`. `npx tsc --noEmit` in `apps/desktop` passed. The desktop window was not opened for this slice, so the tab was not clicked.

The quality control starts at Maximum. Loading the model list does not move it to Fast. A saved project quality is left as stored.

## Not implemented or not verified

- Premiere XML, OpenTimelineIO, and UXP. Premiere Pro 2026 is installed on this Mac. No export was opened in it.
- Moving a whole clip to a new time. Edge trim, split, ripple delete, markers, and track hide, mute, solo, and lock are wired to the timeline document.
- Silero, pyannote, YAMNet, CLAP, SAM 2, MediaPipe, and Demucs are not installed. Speech activity remains FFmpeg silence detection.
- Reference-style transfer is not implemented. A measured profile can still be blended by category.
- Pop, bounce, and shake caption motion are not implemented. Karaoke highlighting is the caption animation that the renderer writes.
- Live audio meters are not implemented.
- Vision uses still frames through `qwen3-vl:8b` when a Professional or Maximum edit runs and the model is up. Native video input was not verified.
- A proxy file is created only for media longer than 10 minutes or taller than 1080p. The test suite did not render one.
- Creative quality on real gaming footage was not measured. Synthetic color bars only prove the mechanics.

## Restart point

Worker tests are the fastest check. The desktop app is `apps/desktop` (`npm run tauri dev`). Model roles are listed by `GET /models`.
