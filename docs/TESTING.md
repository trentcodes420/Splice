# Testing

From `worker`:

```bash
uv run pytest
```

The suite uses FFmpeg to build short color videos with a known silence gap, a white corner, and hard color cuts. It checks:

- URL rejection and oEmbed modalities with a fake HTTP transport.
- Threshold clamping and reviewer rejection.
- Dead-air removal that changes with the profile, including an instruction to keep silence.
- Zooms only when motion exists and the profile rate is above zero.
- Caption times mapped through kept ranges.
- Reframe math that does not upscale.
- Reference conflicts, blends, and the two-project learning rule.
- Starter profiles staying deleted.
- Job interruption and retry.
- Fast mode making no model call.
- A rendered duration difference between a measured short-cut profile and Minimal Editing.
- A rendered zoom that removes the white corner from the sampled pixel.
- Chat removal of an effect, then undo.
- A source range outside the file being rejected.
- The HTTP API rejecting a missing token.

`SPLICE_LIVE_MODELS` is not required for these tests. They do not prove creative quality.
