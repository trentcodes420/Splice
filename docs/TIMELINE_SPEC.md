# Timeline

The current timeline for a project is one JSON document.

- `timebase` is 1/1000, so values are milliseconds.
- `revision` increments on each applied change.
- `fps_num` and `fps_den` come from the source and are not accumulated as floats.
- Tracks are video, dialogue, sound, and captions. Each has lock, hide, mute, and solo flags. The renderer honors hide, mute, and solo.
- A clip stores source in/out and timeline in/out as integers.
- Effects on a video clip use source time.
- Markers record removed source ranges.
- `sequence` holds the output frame. Reframe to 16:9, 9:16, 1:1, or 4:5 crops inside the source frame and does not upscale.

Undo and redo are stacks of full documents. The AI snapshot stays on the timeline row so approval can diff against the edit that the model path produced, even after the user changes the current document.

An empty keep list falls back to the full source so a render is never zero length by accident.
