# MLX crash investigation

Two worker processes exited 134 while answering `GET /models`. The log was:

```
Critical nanobind error: refusing to add duplicate key "cpu" to enumeration "mlx.core.DeviceType"
```

The same log warned that `_gc_func`, `ScopedUpdate`, `Device`, and `DeviceType` were already registered. That request imported `mlx_whisper` inside the API process. A second import, or an import that aborted, took down the process that holds the timeline.

## What changed

`_whisper_installed()` in `worker/src/splice/services.py` uses `importlib.util.find_spec("mlx_whisper")`. Opening the model list no longer imports MLX.

`worker/src/splice/asr.py` does not import MLX either. A transcript starts one child:

```
python -m splice.asr_child PATH QUALITY
```

The argument list is the interpreter, the module, the media path, and the quality. There is no shell. One child runs at a time. The child prints `SPLICE_SPEECH_JSON` and one JSON object. Exit 134, a timeout, or a missing JSON object becomes `available: false` plus the stderr tail. The parent process stays up. A unit test feeds the parent return code 134 and checks that the caller is still alive.

## Spoken gate, 1 December 2026

Source: macOS `say` of "The red key opens the gate.", then FFmpeg to `fixtures/spoken-gate.wav` (1.63 s, 16 kHz, mono). Repo: `mlx-community/whisper-large-v3-turbo`. Parent PID: 14133 for every row.

| Run | Exit | Seconds | Transcript | Parent unchanged |
| --- | --- | --- | --- | --- |
| 1 | 0 | 2.31 | the red key opens the gate | yes |
| 2 | 0 | 1.70 | the red key opens the gate | yes |
| 3 | 0 | 1.67 | the red key opens the gate | yes |
| 4 | 0 | 1.65 | the red key opens the gate | yes |
| 5 | 0 | 1.66 | the red key opens the gate | yes |
| 6 | 0 | 1.69 | the red key opens the gate | yes |
| 7 | 0 | 1.67 | the red key opens the gate | yes |
| 8 | 0 | 1.66 | the red key opens the gate | yes |
| 9 | 0 | 1.66 | the red key opens the gate | yes |
| 10 | 0 | 1.66 | the red key opens the gate | yes |
| 11 | 0 | 1.72 | the red key opens the gate | yes |
| 12 | 0 | 1.70 | the red key opens the gate | yes |
| 13 | 0 | 1.65 | the red key opens the gate | yes |
| 14 | 0 | 1.64 | the red key opens the gate | yes |
| 15 | 0 | 1.68 | the red key opens the gate | yes |
| 16 | 0 | 1.70 | the red key opens the gate | yes |
| 17 | 0 | 1.66 | the red key opens the gate | yes |
| 18 | 0 | 1.70 | the red key opens the gate | yes |
| 19 | 0 | 1.66 | the red key opens the gate | yes |
| 20 | 0 | 1.66 | the red key opens the gate | yes |

Every word on every run had an end time after its start. The first run's words, in milliseconds: the 0–100, red 100–260, key 260–480, opens 480–840, the 840–1040, gate 1040–1300.

No child exited 134. The crash is not open for the editor process on this path. Importing MLX inside the long-lived worker is still the path that died, and that import is no longer used for the model list or for transcription.

After the twenty children, one call to `qwen3.8:27b-mlx` (`num_ctx` 2048, JSON) returned `{"ok": true}` in 7.02 seconds wall clock, 51 tokens, 31.1 tokens per second. The model was unloaded. `GET /api/ps` listed no models. Gemma was not loaded during the call.
