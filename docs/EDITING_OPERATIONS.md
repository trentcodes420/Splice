# Editing operations

The planner records `RetainRange`, `RemoveRange`, `AddZoom`, `AddEffect`, `AddSoundEffect`, and `AddCaption`. Each record has an id, a range, a reason, evidence, an optional style rule, a confidence, and a model id. `deterministic` means the thresholds came from the profile. A director model id means the model proposed thresholds that were then clamped.

User operations that the applier actually runs:

- `RemoveRange` in timeline time ripples later clips. In source time it removes the overlapping piece.
- `AddZoom`, with scale from 1.01 to 2.5.
- `AddEffect` for `flash`, `shake`, `speed`, `color`, and `vignette`.
- `AddCaption`, `AddSoundEffect`, `AddMusic` (a local file is required).
- `SetAudioGain`, `RemoveEffect`, `SplitClip`, `TrimClip`, `ReframeSubject`, `CreateMarker`, `SetTransform`, `InsertClip`.

`AddTransition`, `AddAudioAutomation`, `AddOverlay`, and `MoveClip` return a clear "not implemented" error. They are not shown as working buttons.

The chat path handles, without a model:

- "Remove the effect at 3:42"
- "Make the captions less aggressive"
- "Keep the awkward silence"
- "Make it feel more cinematic" by selecting the cinematic starter
- "Make a shorter version" by tightening dead air for that run only

Other sentences rebuild the timeline from the selected profile. In Fast mode the reply says that no model was called.
