"""Generate a subtle, cinema-grade 68-second ambient sound design bed for LLM Sentinel Gateway.

Design intent (from production brief Section 6):
- Low atmospheric textures (warm obsidian sub-pad + filtered dark air)
- Soft digital connection sounds (restrained resonant pulses on logo & routing moments)
- Restrained transition effects (soft filtered air swells at scene transitions)
- Gentle mechanical/interface details (micro-ticks on capability & terminal steps)
- NO songs, NO prominent melodies, NO harsh chimes or dings.
"""

from __future__ import annotations

import math
import random
import struct
import subprocess
import wave
from pathlib import Path

SAMPLE_RATE = 48000
DURATION_SEC = 68.0
N_SAMPLES = int(SAMPLE_RATE * DURATION_SEC)


def clamp(v: float, lo: float, hi: float) -> float:
    return lo if v < lo else hi if v > hi else v


def smoothstep(e0: float, e1: float, x: float) -> float:
    t = clamp((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def add_filtered_noise_swell(
    left: list[float],
    right: list[float],
    center_sec: float,
    dur_sec: float,
    amp: float,
    cutoff_hz: float = 340.0,
    seed: int = 1,
) -> None:
    rng = random.Random(seed)
    start = max(0, int((center_sec - dur_sec * 0.5) * SAMPLE_RATE))
    end = min(N_SAMPLES, int((center_sec + dur_sec * 0.5) * SAMPLE_RATE))
    rc = 1.0 / (2.0 * math.pi * cutoff_hz)
    dt = 1.0 / SAMPLE_RATE
    alpha = dt / (rc + dt)
    yl = 0.0
    yr = 0.0
    span = max(1, end - start)
    for i in range(start, end):
        u = (i - start) / span
        env = math.sin(math.pi * u) ** 2
        yl += alpha * ((rng.random() * 2.0 - 1.0) - yl)
        yr += alpha * ((rng.random() * 2.0 - 1.0) - yr)
        left[i] += yl * env * amp
        right[i] += yr * env * amp


def add_soft_pulse(
    left: list[float],
    right: list[float],
    start_sec: float,
    freq_hz: float,
    dur_sec: float,
    amp: float,
    pan: float = 0.0,
) -> None:
    """Restrained damped low-mid sine+octave pulse (warm digital connection cue)."""
    start = max(0, int(start_sec * SAMPLE_RATE))
    end = min(N_SAMPLES, int((start_sec + dur_sec) * SAMPLE_RATE))
    g_l = math.sqrt(0.5 * (1.0 - pan))
    g_r = math.sqrt(0.5 * (1.0 + pan))
    for i in range(start, end):
        t = (i - start) / SAMPLE_RATE
        attack = smoothstep(0.0, 0.018, t)
        decay = math.exp(-t / (dur_sec * 0.28))
        # Subtle pitch settle for tactile physicality
        f_inst = freq_hz * (1.0 + 0.012 * math.exp(-t / 0.04))
        s = (
            0.78 * math.sin(2.0 * math.pi * f_inst * t)
            + 0.22 * math.sin(2.0 * math.pi * f_inst * 2.0 * t) * math.exp(-t / 0.08)
        )
        v = s * attack * decay * amp
        left[i] += v * g_l
        right[i] += v * g_r


def add_tactile_tick(
    left: list[float],
    right: list[float],
    start_sec: float,
    amp: float,
    freq_hz: float = 1150.0,
    pan: float = 0.0,
) -> None:
    """Ultra-short muted mechanical/interface detail click."""
    dur = 0.032
    start = max(0, int(start_sec * SAMPLE_RATE))
    end = min(N_SAMPLES, int((start_sec + dur) * SAMPLE_RATE))
    g_l = math.sqrt(0.5 * (1.0 - pan))
    g_r = math.sqrt(0.5 * (1.0 + pan))
    for i in range(start, end):
        t = (i - start) / SAMPLE_RATE
        env = smoothstep(0.0, 0.002, t) * math.exp(-t / 0.0065)
        s = math.sin(2.0 * math.pi * freq_hz * t) * 0.65 + math.sin(2.0 * math.pi * freq_hz * 0.42 * t) * 0.35
        v = s * env * amp
        left[i] += v * g_l
        right[i] += v * g_r


def main() -> None:
    out_dir = Path(__file__).resolve().parent.parent / "assets"
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_wav = out_dir / "ambient-soundscape-raw.wav"
    final_wav = out_dir / "ambient-soundscape.wav"

    left = [0.0] * N_SAMPLES
    right = [0.0] * N_SAMPLES

    # 1. Continuous Low Atmospheric Obsidian Texture (warm sub-drone + softly filtered air)
    rng = random.Random(202609)
    air_l = 0.0
    air_r = 0.0
    rc_air = 1.0 / (2.0 * math.pi * 240.0)
    dt = 1.0 / SAMPLE_RATE
    a_air = dt / (rc_air + dt)

    # Second subtle mid-air band (around 500 Hz) so texture remains audible on small/laptop speakers too
    mid_l = 0.0
    mid_r = 0.0
    rc_mid = 1.0 / (2.0 * math.pi * 520.0)
    a_mid = dt / (rc_mid + dt)

    for i in range(N_SAMPLES):
        t = i / SAMPLE_RATE
        master_env = smoothstep(0.0, 1.8, t) * (1.0 - smoothstep(64.8, 67.8, t))

        # Slow breathing modulation (very subtle, architectural)
        breathe = 0.84 + 0.16 * math.sin(2.0 * math.pi * 0.09 * t)
        # Warm low fifths (A1=55Hz, E2=82.41Hz, A2=110Hz, subtle E3=164.81Hz for phone/laptop speaker presence)
        sub = (
            0.34 * math.sin(2.0 * math.pi * 55.0 * t)
            + 0.24 * math.sin(2.0 * math.pi * 82.41 * t + 0.4)
            + 0.20 * math.sin(2.0 * math.pi * 110.0 * t + 0.2 * math.sin(0.25 * t))
            + 0.12 * math.sin(2.0 * math.pi * 164.81 * t + 0.7)
            + 0.06 * math.sin(2.0 * math.pi * 220.0 * t + 0.15 * math.cos(0.18 * t))
        )
        # Stereo micro-detune for atmospheric width
        sub_r = (
            0.34 * math.sin(2.0 * math.pi * 55.08 * t + 0.3)
            + 0.24 * math.sin(2.0 * math.pi * 82.34 * t + 0.9)
            + 0.20 * math.sin(2.0 * math.pi * 110.12 * t + 0.2 * math.cos(0.23 * t))
            + 0.12 * math.sin(2.0 * math.pi * 164.95 * t + 1.1)
            + 0.06 * math.sin(2.0 * math.pi * 219.82 * t + 0.4)
        )

        nl = rng.random() * 2.0 - 1.0
        nr = rng.random() * 2.0 - 1.0
        air_l += a_air * (nl - air_l)
        air_r += a_air * (nr - air_r)
        mid_l += a_mid * (nl - mid_l)
        mid_r += a_mid * (nr - mid_r)

        bed_gain = 0.22 * master_env * breathe
        left[i] = sub * bed_gain + (air_l * 0.11 + (mid_l - air_l) * 0.06) * master_env
        right[i] = sub_r * bed_gain + (air_r * 0.11 + (mid_r - air_r) * 0.06) * master_env

    # 2. Restrained Scene Transition Air Swells
    for idx, t_cut in enumerate([8.0, 17.0, 30.0, 48.0, 60.0]):
        add_filtered_noise_swell(left, right, t_cut, 1.35, 0.24, cutoff_hz=420.0, seed=100 + idx)

    # 3. Scene 1 — Identity Construction & Nexus Ignition (0..8s)
    add_soft_pulse(left, right, 0.85, 164.8, 0.75, 0.16, pan=-0.12)
    add_soft_pulse(left, right, 1.92, 220.0, 0.70, 0.18, pan=0.12)
    add_soft_pulse(left, right, 2.32, 110.0, 1.15, 0.26, pan=0.0)   # Nexus core activates
    add_tactile_tick(left, right, 3.88, 0.14, freq_hz=920.0, pan=0.15)  # Lockup reveals

    # 4. Scene 2 — Fragmented Provider Cards (8..17s)
    for k, (t_c, pan_v) in enumerate([(8.68, -0.35), (8.92, 0.0), (9.16, 0.35), (9.40, -0.22), (9.64, 0.24)]):
        add_tactile_tick(left, right, t_c, 0.14, freq_hz=860.0 + k * 70.0, pan=pan_v)
    add_soft_pulse(left, right, 10.68, 146.8, 0.65, 0.15, pan=0.0)

    # 5. Scene 3 — The Gateway & Request Flow Pulses (17..30s)
    add_soft_pulse(left, right, 17.68, 110.0, 1.05, 0.24, pan=0.0)  # Gateway arrives
    # Pass 1: Client -> API -> Gateway -> OpenAI/Anthropic
    add_tactile_tick(left, right, 19.84, 0.16, freq_hz=980.0, pan=-0.38)
    add_soft_pulse(left, right, 21.24, 164.8, 0.65, 0.22, pan=0.0)
    add_soft_pulse(left, right, 23.25, 220.0, 0.65, 0.20, pan=0.35)
    # Pass 2: Client -> API -> Gateway -> OpenRouter/Custom
    add_tactile_tick(left, right, 24.84, 0.15, freq_hz=940.0, pan=-0.38)
    add_soft_pulse(left, right, 25.98, 164.8, 0.60, 0.21, pan=0.0)
    add_soft_pulse(left, right, 27.68, 246.9, 0.62, 0.19, pan=0.40)

    # 6. Scene 4 — Core Capabilities 01..07 Mechanical Interface Ticks (30..48s)
    cap_times = [30.24, 32.68, 35.18, 37.68, 40.18, 42.68, 45.18]
    for k, tc in enumerate(cap_times):
        add_tactile_tick(left, right, tc, 0.18, freq_hz=920.0 + (k % 3) * 110.0, pan=-0.20)
        add_soft_pulse(left, right, tc + 0.04, 146.8 + (k % 2) * 18.0, 0.42, 0.14, pan=0.14)

    # 7. Scene 5 — Developer Terminal & Lifecycle Settlement (48..60s)
    for k, tl_t in enumerate([49.04, 49.40, 49.76, 50.12]):
        add_tactile_tick(left, right, tl_t, 0.15, freq_hz=1240.0 - k * 60.0, pan=-0.26)
    for k, st_t in enumerate([51.34, 51.94, 52.54, 53.24]):
        add_tactile_tick(left, right, st_t, 0.15, freq_hz=880.0 + k * 85.0, pan=0.28)
    # 200 OK & Settlement lock
    add_soft_pulse(left, right, 54.34, 164.8, 0.80, 0.22, pan=0.12)
    add_soft_pulse(left, right, 54.58, 220.0, 0.72, 0.18, pan=-0.16)

    # 8. Scene 6 — Closing Identity & Calm Settle (60..68s)
    add_soft_pulse(left, right, 60.42, 110.0, 1.85, 0.24, pan=0.0)
    add_soft_pulse(left, right, 61.98, 164.8, 1.45, 0.14, pan=0.0)

    # Write raw 16-bit PCM WAV
    with wave.open(str(raw_wav), "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SAMPLE_RATE)
        buf = bytearray()
        for i in range(N_SAMPLES):
            sl = int(clamp(left[i], -0.95, 0.95) * 32767)
            sr = int(clamp(right[i], -0.95, 0.95) * 32767)
            buf.extend(struct.pack("<hh", sl, sr))
        wf.writeframes(buf)

    # Normalize loudness to -18 LUFS (restrained ambient bed, true peak <= -2 dBTP) via FFmpeg
    subprocess.run(
        [
            "ffmpeg",
            "-y",
            "-i",
            str(raw_wav),
            "-af",
            "highpass=f=32,lowpass=f=6500,loudnorm=I=-18:TP=-2.0:LRA=9",
            "-ar",
            str(SAMPLE_RATE),
            "-ac",
            "2",
            str(final_wav),
        ],
        check=True,
    )
    raw_wav.unlink(missing_ok=True)
    print(f"Generated ambient soundscape: {final_wav}")


if __name__ == "__main__":
    main()
