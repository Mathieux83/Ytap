# Ytap

Ytap is a YouTube terminal audio player: it searches the YouTube catalogue, resolves a **Track** to an audio stream, and plays it silently in the terminal through a **Driver**.

## Language

**Track**:
One playable YouTube video, identified by its video ID and shown by its title. A **Track** is immutable: once found in the catalogue, its identity never changes.
_Avoid_: Song, video, item

**Driver**:
The adapter that controls one external player (mpv or VLC) on Ytap's behalf, silently — no window, no player-owned output. Every **Driver** exposes the same control surface (pause, seek, volume, mute, quit), so **Playback** drives any of them identically.
_Avoid_: Player, backend

**Playback**:
The act of playing a **Track** in the terminal: starting a **Driver**, rendering progress, forwarding keys, and falling back to another **Driver** when the first cannot be controlled. **Playback** is silent by definition — the terminal is the only interface the user sees.
_Avoid_: Streaming, playing mode
