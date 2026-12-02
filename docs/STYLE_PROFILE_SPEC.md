# Style profile

A profile is a JSON document stored in SQLite with a version history. Editing, blending, adding a reference, or a repeated correction writes a new version. Opening the app does not change one.

`form` is `long` or `short`. Gaming Shorts is the short starter. The other starters are long. A profile measured from a local file of 90 seconds or less is short. Clip discovery refuses a long profile unless the owner explicitly allows it, and the note says the long-form pattern was applied. Short-form preferences are not read during a long-form edit, and a short approval is not written onto a long profile.

Fields that affect the planner:

- `cutting.dead_air_tolerance_ms`. Silence longer than this, after the context pad, can be removed.
- `camera.zoom_per_minute`, `zoom_scale`, `zoom_duration_ms`. Zooms are placed only on measured motion or word onsets. A rate of 0 adds none. A profile measured from a reference keeps this at 0 and sets `camera.source` to `not_identified`, because a frame difference cannot separate an editorial zoom from gameplay motion.
- `effects.flash_on_cuts` and `effects.shake_on_motion`.
- `captions.enabled`. Captions are added only when word timestamps exist.
- `audio.sfx_per_minute`. Whooshes are generated in the cache. They are not copied from the reference.
- `restraint.preserve_pauses_between_speech` and `max_preserved_pause_ms`.
- `storytelling.keep_context_ms`. Padding left on either side of a removed silence.

A measured profile sets `dead_air_tolerance_ms` to half the median shot length, clamped between 300 and 8000 ms. If the reference itself is more than 20% silence, the tolerance is raised to at least 2000 ms. That rule is stored on the profile.

A second reference whose median shot length differs by more than 1.75× is stored as a conflict and does not replace the existing number. Closer medians are combined by weight.

Blending copies each category from the profile with the highest weight for that category. It does not concatenate prompts.

Starter ids are `starter-scorchy`, `starter-scorchin`, `starter-open-world`, `starter-cinematic`, `starter-funny`, `starter-competitive`, `starter-longform`, `starter-minimal`, `starter-shorts`, and `starter-custom`. They are seeded once. Deleting one stays deleted.

Approval stores project-scoped preferences immediately. A profile-scoped zoom correction is applied only after two different projects save it, and that writes a new profile version. Rollback copies an older version forward as a new version so the history remains.
