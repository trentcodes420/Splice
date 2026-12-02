# Model benchmarks

Creative quality is not scored here. The numbers below are one smoke call, not an editing evaluation.

## Smoke call, 1 December 2026

Model: `qwen3.8:27b-mlx`. `num_ctx` 2048. JSON mode. Prompt asked for `dead_air_tolerance_ms` of 800 and a short reason.

- Result: valid JSON with `dead_air_tolerance_ms` 800 and a reason string.
- `eval_count`: 175
- `eval_duration`: 5.429 seconds
- Throughput: 32.2 tokens per second
- Load duration: 5.714 seconds
- Wall clock: 11.42 seconds
- The model was then unloaded with `keep_alive: 0`.

`gemma4:31b-mlx` was present in `ollama list` at the same time. It was not loaded for this call, so this is not a reviewer benchmark.

No gaming-footage edit was graded by a person.
