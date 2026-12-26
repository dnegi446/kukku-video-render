#!/usr/bin/env python3
"""Makes assets/bgm/soft_lullaby.mp3: our own gentle music-box tune, so there is no copyright claim.

Run it again only to change the tune:  python3 tools/make_bgm.py
"""
import os
import subprocess
import sys

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from story import SR, save_wav  # noqa: E402

BEAT = 60 / 84
BARS = 24                                   # 3 beats each, about 51 s, loops cleanly
CHORDS = [[48, 55, 64], [45, 52, 60], [41, 48, 57], [43, 50, 59]]           # C Am F G
TUNES = [[[76, 79, 84], [76, None, 72], [77, 81, 84], [79, None, 74]],
         [[72, 76, 79], [81, None, 76], [77, 76, 72], [74, None, None]],
         [[84, 83, 79], [81, 79, 76], [77, None, 81], [79, 74, None]]]


def hz(note):
    return 440 * 2 ** ((note - 69) / 12)


def bell(note, seconds, level):
    t = np.arange(int(seconds * SR)) / SR
    f = hz(note)
    tone = np.sin(2 * np.pi * f * t) * np.exp(-2.2 * t)
    tone += 0.30 * np.sin(2 * np.pi * 2 * f * t) * np.exp(-3.5 * t)
    tone += 0.10 * np.sin(2 * np.pi * 4.01 * f * t) * np.exp(-7 * t)
    return level * tone * np.minimum(1, t / 0.006)


def pad(note, seconds, level):
    t = np.arange(int(seconds * SR)) / SR
    env = np.minimum(1, t / 0.7) * np.minimum(1, (seconds - t) / 0.9)
    f = hz(note)
    return level * env * (np.sin(2 * np.pi * f * t) + 0.5 * np.sin(2 * np.pi * f * 1.003 * t))


total = int(BARS * 3 * BEAT * SR)
mix = np.zeros(total)


def add(at, sound):
    np.add.at(mix, (int(at * SR) + np.arange(len(sound))) % total, sound)   # wrap: seamless loop


for bar in range(BARS):
    chord = CHORDS[bar % 4]
    t0 = bar * 3 * BEAT
    for note in chord:
        add(t0, pad(note, 3 * BEAT + 0.8, 0.05))
    for beat, note in enumerate([chord[0] + 12, chord[1] + 12, chord[2] + 12]):
        add(t0 + beat * BEAT, bell(note, 2.0, 0.10))
    for beat, note in enumerate(TUNES[bar // 4 % 3][bar % 4]):
        if note:
            add(t0 + beat * BEAT, bell(note, 2.6, 0.22))

wet = mix.copy()
for delay, gain in ((0.031, 0.30), (0.067, 0.22), (0.113, 0.16), (0.181, 0.10)):
    wet += gain * np.roll(mix, int(delay * SR))
wet *= 0.5 / np.abs(wet).max()
os.makedirs("assets/bgm", exist_ok=True)
save_wav("/tmp/bgm.wav", wet.astype(np.float32))
subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", "/tmp/bgm.wav", "-b:a", "128k",
                "assets/bgm/soft_lullaby.mp3"], check=True)
print("assets/bgm/soft_lullaby.mp3", round(total / SR, 2), "s")
