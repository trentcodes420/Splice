# Architecture

Splice is one desktop application. Studio, Clips, Styles, Memory, Vision, and Engine are workspaces over the same project database, media library, footage analysis, and model runner.

Splice has two processes.

The Tauri shell owns the window. On launch it picks a free loopback port, generates a token, and starts `uv run python -m splice`. The React UI gets the port and token from the `worker_session` command. In a plain browser session those values come from `VITE_SPLICE_URL` and `VITE_SPLICE_TOKEN`.

The worker is a FastAPI app bound to `127.0.0.1`. Every route requires the bearer token, or the same token as `access_token` on media and render file URLs, because a video element cannot set a header. SQLite in the data directory stores projects, media records, analyses, timelines, undo, jobs, profiles, and preferences. The default data directory is `~/Library/Application Support/Splice`.

Time in the timeline is integer milliseconds. The document is JSON. A project has one Studio timeline and any number of clip timelines. FFmpeg is a renderer, not the source of truth. The language model is not allowed to spawn a process. For a long-form edit it may only return JSON thresholds, which the planner clamps around the selected profile. For clips it may only accept, reject, or title windows that were already measured. Fast mode does not call a model.

Heavy Ollama models are requested one at a time. The worker asks Ollama to unload a model after a vision, director, or reviewer call. Context is 8192 tokens in Professional mode and 16384 in Maximum mode.

Original media paths are stored and read. Writes go under the project directory: cache, proxies, and exports. An export is written to a temporary file and renamed only after `ffprobe` sees a video stream and a positive duration.
