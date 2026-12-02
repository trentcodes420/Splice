# Footage intelligence

The worker does not contain a game database. A project may store a game name as a label, including a name that does not exist. The planner does not invent missions, characters, or mechanics from that label.

Each stored event has a media id, a time range, a type, a fact, an optional interpretation, a confidence, and the detector that produced it.

Event types produced today:

- `scene_cut` from frame difference. Confidence 1 for the threshold crossing.
- `silence` from FFmpeg. Confidence 1 for the measured span.
- `motion` from frame difference below the cut threshold. The interpretation says this may be gameplay, camera movement, or an editorial zoom. Confidence 0.7.

Speech words and vision notes are added only when those runtimes return them. Vision notes are model output about still frames, not a claim that the model watched the file as video.

There is no separate classifier for jokes, jumpscares, or HUD text in this build. Those decisions are not fabricated to fill the event list.
