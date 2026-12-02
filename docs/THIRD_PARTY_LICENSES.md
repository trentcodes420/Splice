# Third-party licenses

Splice does not relicense these projects. Read each distribution for its terms.

Python packages installed in `worker/.venv` for this build:

- fastapi 0.165.0
- uvicorn 0.55.0
- pydantic 2.14.4
- httpx 0.29.0
- numpy 2.5.5
- pytest 9.2.0

Their dependency trees are pinned in `worker/uv.lock`.

The desktop app uses React 19, Vite 8, TypeScript 6, and Tauri 2. Rust crate versions are in `apps/desktop/src-tauri/Cargo.lock`.

System tools used but not vendored: FFmpeg 8 and Ollama 0.40.17.

Model weights stay in Ollama's store. Their licenses are the ones published with `qwen3.8:27b-mlx`, `qwen3-vl:8b`, `qwen3:8b`, `qwen3:4b`, `qwen3:30b-a3b`, and, if the pull completed, `gemma4:31b-mlx`.
