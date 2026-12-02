# Reference analysis

## Local file

Import marks modalities from the container: video if there is a video stream, audio if there is an audio stream, metadata always, transcript false until speech recognition returns words, editing project false.

Analysis then measures:

- Hard cuts and shot lengths from downscaled frame differences. The sample rate is stored. Short files use 4 or 8 fps. Files over 10 minutes use 1 or 2 fps. Files over 10 minutes in Fast mode use 1 fps.
- Silence spans from `silencedetect`.
- Integrated loudness from `ebur128`, when the line can be parsed.
- A peak waveform from decoded PCM.

Those numbers are facts. The profile text says when a zoom rate was not inferred.

## URL

Only `https` links on YouTube, Vimeo, Instagram, and TikTok hosts are accepted. Local hosts, IP addresses, and other sites are rejected. The worker requests the public oEmbed endpoint and does not follow redirects. The stored modalities set video, audio, transcript, and editing project to false. `style_profile_allowed` is false. Creating a profile from that record fails until a local file has been analyzed.

Reference audio is not copied into the edit.
