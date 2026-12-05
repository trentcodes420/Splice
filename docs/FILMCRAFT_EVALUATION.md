# FilmCraft evaluation

Checked on 1 December 2026. This note records one pinned checkout and one headless edit. Splice's SQLite timeline remains the edit document. The throwaway FilmCraft project was not written back into a Splice project.

## Pin

The checkout is `/Users/trentotten/filmcraft`, detached at `0b4de505f1ab8fe4f0629d5affd7d01cf638af5d`. It is not inside the Splice tree and it does not track `main`. `cargo build -p filmcraft-cli` finished in 1 minute 48 seconds. The binary reports `filmcraft-cli 0.21.0`. The build also fetched `craft-libs` at `a4db799563c9ccd7217e1731ec34c58f6ba57248`.

Crates in that checkout: `audio-dsp`, `automation`, `bitstream`, `captions`, `cfb`, `codecs`, `color`, `dng`, `edit`, `engine`, `export`, `format`, `frame`, `geom`, `golden`, `gpu`, `interchange`, `isobmff`, `matroska`, `media`, `platform`, `project`, `render`, `scopes`, `speech`, `testkit`, `text`, `time`, `tts`, `tts-text`, `ui-egui`. The command list from this binary contains 750 ids.

## Licenses

`LICENSE-MIT` and `LICENSE-APACHE` are both present. The MIT copyright line names the ArtCraft Team and the FilmCraft contributors. `NOTICE` says the software is dual-licensed MIT or Apache-2.0, and that the ArtCraft name, wordmark, and logos under `docs/brand/` are trademarks. `docs/brand/LICENSE-brand.txt` limits those marks to copies of the FilmCraft repository and to FilmCraft itself. `ATTRIBUTION.md` lists third-party assets, including the OFL fonts Inter, Noto Serif, and JetBrains Mono.

This milestone does not copy crates into Splice. This file is the attribution record for the pinned commit. A later copy of FilmCraft code would keep the MIT notice and would leave the FilmCraft and ArtCraft names out of the Splice interface.

## Operation map

The command ids below were present in `filmcraft-cli commands` at this commit. Times in the FilmCraft document are integer ticks at 254,016,000,000 per second. Splice times stay integer milliseconds.

| Splice operation | FilmCraft command |
| --- | --- |
| Import a file | `file.import` |
| New sequence | `file.newSequence` |
| Place a clip | `timeline.place` |
| Split | `timeline.razor`, also `sequence.addEdit` |
| Ripple delete | `sequence.extract` |
| Lift | `sequence.lift` |
| Trim edges | `timeline.roll`, `timeline.slip`, `timeline.slide` |
| Move a clip | `timeline.move` |
| Gain | `clip.audioGain` |
| Effect | `effects.apply`, then `effects.setParam` |
| Transition | `sequence.applyVideoTransition`, `sequence.applyAudioTransition` |
| Caption | `captions.add` |
| Marker | `markers.add` |
| Track lock, mute, solo, enable | `timeline.setTrack` |
| Undo | `edit.undo`, `edit.redo` |
| Inspect | `sequence.inspect` |

`effects.add` is absent. The apply command is `effects.apply`. `file.exportFcp7Xml` and `file.exportFcpxml` are present. `file.exportOcio` is absent. `timeline.move` is present here and is still unimplemented in Splice. None of these commands were wired into the worker.

## Fixture

Media was `fixtures/session.mov` only: 8 seconds, 320×180, 25 fps, a synthetic tone and color field, not speech. No second file was used.

One `filmcraft-cli run` script, saved as a throwaway `.fcproj` under the app runtime directory, did this:

1. `file.newProject`
2. `file.import` of the fixture. Result: item `1`, no errors.
3. `file.newSequence` at 320×180 and 25 fps. Result: sequence `4`.
4. `timeline.place` of item `1` on `V1` and `A1` at time 0. Result: clips `6` and `7`.
5. `timeline.razor` at 4 seconds on `V1`. Result: `cuts: 1`.

Exit code 0. Wall time 0.02 seconds. `time -l` reported a maximum resident set size of 40,697,856 bytes and a peak memory footprint of 8,504,112 bytes.

`sequence.inspect` then showed Video 1 as two clips of `session.mov`. Clip 6 runs frames 0–100. Clip 8 starts at frame 100, with `sourceIn` 1,016,064,000,000 ticks, which is 4 seconds at this time base. The razor named `V1`, so Audio 1 stayed one 200-frame clip.

`render --seconds 0.5` wrote a 320×180 PNG in 64.0 ms, exit code 0. Wall time for that process was 0.08 seconds, maximum resident set size 51,871,744 bytes, peak memory footprint 16,843,688 bytes. `ffprobe` reads the PNG as `png`, 320×180. The frame is a solid red field, RGB 254,0,0. FFmpeg's frame of the same file at 0.5 seconds is RGB 252,0,0. A render at 4 seconds is black, and FFmpeg's frame of the source at 4 seconds is black as well.

## Decision

Stop the integration. The Splice timeline remains the edit document, and FFmpeg remains the renderer. The CLI completed the import, the cut, the inspect, and a frame that matches the fixture's color within two code values. That is a measured proof of the headless command surface. It is not a gain over the timeline and the FFmpeg render Splice already uses on this file. `timeline.move` stays a recorded upstream command for a later decision, and this run does not adopt FilmCraft's tick document.
