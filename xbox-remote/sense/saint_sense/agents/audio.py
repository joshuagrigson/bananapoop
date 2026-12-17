"""Hearing: loudness, gunfire, explosions and sirens from the game audio.

Saint Link's page samples the stream audio every 50 ms (RMS, peak and a
32-band log spectrum, 60 Hz..12 kHz); this agent pulls that log and listens
for patterns. Sound often arrives before the picture shows anything: shots
from off screen, a siren around the corner.
"""

from __future__ import annotations

from collections import deque

import numpy as np

from ..core import Agent

N_BANDS = 32


def band_centers(n: int = N_BANDS) -> np.ndarray:
    return 60 * np.power(12000 / 60, (np.arange(n) + 0.5) / n)


CENTERS = band_centers()
LOW = CENTERS < 250
HIGH = CENTERS > 2500
SIREN = (CENTERS >= 450) & (CENTERS <= 1900)


def analyse(chunk: np.ndarray, sample_rate: int = 48000, n_bands: int = N_BANDS) -> dict:
    """The Python twin of Senses.sample() in src/saint/senses.ts (for tests and recorded audio)."""
    n = len(chunk)
    rms = float(np.sqrt(np.mean(chunk ** 2)))
    peak = float(np.max(np.abs(chunk)))
    spec = np.abs(np.fft.rfft(chunk * np.blackman(n))) / n
    db = 20 * np.log10(spec + 1e-12)
    bins = len(spec) - 1
    nyq = sample_rate / 2
    edges = [min(bins - 1, max(1, round(60 * (12000 / 60) ** (i / n_bands) / nyq * bins))) for i in range(n_bands + 1)]
    bands = []
    for b in range(n_bands):
        lo, hi = edges[b], max(edges[b + 1], edges[b] + 1)
        e = np.mean(np.power(10, db[lo:hi] / 10))
        bands.append(round(float(10 * np.log10(e + 1e-12)), 1))
    return {'rms': rms, 'peak': peak, 'bands': bands}


class AudioAgent(Agent):
    name = 'audio'
    hz = 5.0
    needs_frame = False

    def __init__(self, profile, config=None):
        super().__init__(profile, config)
        self.source = self.config.get('source')
        self.since = 0
        self.frames: deque = deque(maxlen=80)        # 4 s at 50 ms
        self.onsets: deque = deque()
        self.siren_on = False
        self.last_boom = -9.0
        self.live = False

    def feed(self, frames: list[dict]):
        """Process audio frames (dicts with t (ms), rms, peak, bands). Separate from sense() so tests can drive it."""
        for f in frames:
            t = f['t'] / 1000.0
            db = 20 * np.log10(max(f['rms'], 1e-6))
            bands = np.array(f['bands'], dtype=np.float32)
            if len(self.frames) >= 5:
                prev_db = np.median([x[1] for x in list(self.frames)[-5:]])
                prev_b = np.median(np.array([x[2] for x in list(self.frames)[-5:]]), axis=0)
                rise = db - prev_db
                hi_rise = float((bands[HIGH] - prev_b[HIGH]).mean())
                lo_rise = float((bands[LOW] - prev_b[LOW]).mean())
                if rise >= 10 and lo_rise >= 14 and db > -30 and t - self.last_boom > 1.0:
                    self.last_boom = t
                    self.emit('explosion', 3, db=round(db, 1))
                elif rise >= 9 and hi_rise >= 9:
                    self.onsets.append(t)
            self.frames.append((t, db, bands))
            while self.onsets and t - self.onsets[0] > 1.5:
                self.onsets.popleft()
            if len(self.onsets) >= 2 and (not hasattr(self, '_gun_t') or t - self._gun_t > 2.0):
                self._gun_t = t
                self.emit('gunfire', 3, shots=len(self.onsets))
        self._siren()

    def _siren(self):
        """A siren is one loud tone sweeping up and down inside 450-1900 Hz."""
        if len(self.frames) < 30:
            return
        recent = list(self.frames)[-40:]
        idx = np.nonzero(SIREN)[0]
        peaks, prominent = [], 0
        for _, _, b in recent:
            sb = b[idx]
            k = int(np.argmax(sb))
            peaks.append(idx[k])
            others = np.delete(b, idx[k])
            if sb[k] - np.median(others) >= 15:
                prominent += 1
        peaks = np.array(peaks, dtype=np.float32)
        d = np.sign(np.diff(peaks))
        d = d[d != 0]
        turns = int((np.diff(d) != 0).sum()) if len(d) > 1 else 0
        span = float(peaks.max() - peaks.min())
        siren = prominent >= 0.75 * len(recent) and span >= 2 and turns >= 2
        if siren and not self.siren_on:
            self.emit('siren', 2)
        elif self.siren_on and not siren:
            self.emit('siren_gone', 0)
        self.siren_on = siren

    def sense(self, frame=None) -> dict:
        if self.source is not None and hasattr(self.source, 'audio'):
            got = self.source.audio(self.since)
            if got:
                self.live = bool(got.get('live'))
                fr = got.get('frames') or []
                if fr:
                    self.since = fr[-1]['seq']
                    self.feed(fr)
        if not self.frames:
            return {'live': self.live, 'db': None}
        last = list(self.frames)[-10:]
        return {'live': self.live,
                'db': round(float(np.mean([x[1] for x in last])), 1),
                'gunfire_recent': len(self.onsets) >= 2,
                'siren': self.siren_on}
