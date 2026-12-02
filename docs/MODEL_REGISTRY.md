# Model registry

Roles are chosen from the local Ollama tags. Nothing in this list is a paid API.

| Role | Tag | When it runs |
| --- | --- | --- |
| Director | `qwen3.8:27b-mlx` | Professional and Maximum, if the tag is installed. Text and still-image capable according to the Ollama library page. This build sends it text. |
| Vision | `qwen3-vl:8b` | Professional and Maximum. Still frames only. |
| Reviewer | `gemma4:31b-mlx` | Professional and Maximum, after the director is unloaded. |
| Reviewer fallback | `qwen3:8b` | Used only when the Gemma tag is absent. The edit notes say so. |
| Light | `qwen3:4b` | Listed. Not on the edit path. |
| Speech | `mlx-community/whisper-large-v3-turbo`, or `whisper-large-v3` in Maximum | `mlx-whisper` 0.4.3 runs in a one-shot child. On 1 December 2026, twenty children transcribed `fixtures/spoken-gate.wav` as "the red key opens the gate" with word timestamps. All twenty exited 0. The earlier tone fixture still returned a period, which is not speech. |
| Speech activity | FFmpeg `silencedetect` | Always, when the file has audio. This is not Silero. |

Refused because the weights do not fit in a 48 GB unified-memory machine next to the OS and the editor: `qwen3.8:27b-mlx-bf16`, `qwen3.8:27b-bf16`, `gemma4:31b-mlx-bf16`.

`qwen3-vl:32b` and `qwen3.6:35b` were not downloaded.

Context is 8192 or 16384, not the advertised 256K window.

`gemma4:31b-mlx` is installed. `GET /api/tags` on 1 December 2026 listed it next to `qwen3.8:27b-mlx`, `qwen3-vl:8b`, `qwen3:8b`, `qwen3:4b`, and `qwen3:30b-a3b`.
