# Production Spec — LLM Sentinel Gateway Launch Video

## Technical Target
- **Resolution**: 1920 × 1080 (16:9 landscape)
- **Frame Rate**: 30 FPS
- **Duration**: 68.0 s (2,040 frames)
- **Safe Areas**: All key copy and UI cards inside 80% title-safe (`x: 192..1728`, `y: 108..972`), full action within 90% action-safe (`x: 96..1824`, `y: 54..1026`).
- **Typography Floors**: Hero display `64–86px`, section headlines `38–46px`, card titles `24–30px`, technical metadata/code `20–24px` (readable even at 360px phone preview).

## Color Tokens (Exact SVG Match)
- `--bg-obsidian`: `#101010` (gradient `#0D0D0D` → `#101010` → `#161616`)
- `--graphite`: `#393939`
- `--wine`: `#9B0000`
- `--wine-bright`: `#C41616`
- `--wine-soft`: `#D5B2B2`
- `--ink-primary`: `#FFFFFF`
- `--ink-secondary`: `#E6E6E6`
- `--ink-muted`: `#BDBDBD`
- `--ink-subtle`: `#8C8C8C`

## Glass Surface Contract
- Corner radius: `16px`
- Fill: `linear-gradient(135deg, rgba(40,40,40,0.74), rgba(27,27,27,0.82) 50%, rgba(20,20,20,0.90))`
- Blur: `backdrop-filter: blur(16px)`
- Border: `1px solid rgba(255,255,255,0.12)` with subtle top-edge specular reflection
- Shadow: `0 20px 48px rgba(0,0,0,0.52)`
- Wine-accent Gateway card: `linear-gradient(135deg, rgba(61,20,20,0.84), rgba(37,16,16,0.90) 55%, rgba(27,16,16,0.94))`, border `rgba(184,20,20,0.72)`

## Explicitly Banned Visual Defaults
- No bright blue/cyan AI glow, rainbow gradients, neon grids, or sci-fi HUD rings.
- No rapid zooms, glitch distortions, particle explosions, or bouncing UI springs.
- No continuous idle floating/pulsing loops on landed titles or cards (landed titles remain dead still).
- No invented features, fabricated analytics graphs, fake latency benchmarks, or claimed security certifications.
- No logo redrawing or proportion modification — exact coordinate set from `hero-banner.svg` and `demo-video-placeholder.svg`.

## Motion Curve Vocabulary
- Arrivals: `expo.out` / `power4.out` (`0.45s – 0.85s`)
- Camera/stage glides: `power2.inOut` (`0.8s – 1.4s`)
- Typography blur-sharpen: `blur(6px) -> blur(0px)`, `opacity: 0 -> 1` (`0.22s – 0.35s`)
- Exits: `power3.in` (`0.35s – 0.50s`, ~45% shorter than entrances)
- Request pulse transit: smooth `power1.inOut` / linear-guided along exact SVG paths.

## Audio Cue Sheet (`assets/ambient-soundscape.wav`)
- Continuous low atmospheric obsidian bed (warm sub-bass 55Hz/82.5Hz + softly filtered dark air texture, −26 dBFS floor, smoothly fading in `0–1.5s` and settling out `65.5–68.0s`).
- Soft digital connection pulses (1 frame after visual node/pulse events):
  - `1.2s`, `2.4s`, `3.1s`: logo lattice & Nexus ignition
  - `9.2s`, `10.0s`, `10.8s`: separated provider cards appearing
  - `17.4s`: Gateway architecture arrival swell
  - `20.2s`, `22.0s`, `24.1s`, `26.2s`: request flow transit pulses (`Client → API → Gateway → Provider → Client`)
  - `30.3s`, `32.8s`, `35.3s`, `37.9s`, `40.5s`, `43.1s`, `45.7s`: crisp restrained mechanical ticks for the 7 capabilities
  - `49.2s`–`51.4s`: subtle soft key-tick cluster for terminal command; `52.5s`, `53.8s`, `55.0s`, `56.2s`: gateway stage transition pulses & `200 OK` lock
  - `60.3s`: calm closing swell; `63.2s`: final quiet nexus resonance; `65.5s–68.0s`: serene fade to silence.
- Master normalized to `-18 LUFS`, true peak `<= -2.0 dBTP`.
