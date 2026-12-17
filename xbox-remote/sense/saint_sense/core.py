"""Shared pieces: frames, HUD profiles, colour masks and the agent base class."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))


GAME_ASPECT = 16 / 9


def trim_bars(img: np.ndarray, aspect: float = GAME_ASPECT) -> np.ndarray:
    """Cut black pillarbox or letterbox bars so the HUD boxes (fractions of a 16:9 picture) land right.

    Saint Link's grabs on MARK-1 came back 1264x676 with 31 px black bars left and right
    (2026-12-17), which shifted every box sideways. Bars are cut only when the frame is not
    already 16:9 and what is left is close to 16:9, so a cutscene's own letterbox inside a
    16:9 frame is left alone.
    """
    h, w = img.shape[:2]
    if h < 16 or w < 16 or abs(w / h - aspect) / aspect < 0.01:
        return img
    g = img.max(axis=2) if img.ndim == 3 else img
    if w / h > aspect:
        dark = g.max(axis=0) <= 15
        n = len(dark)
    else:
        dark = g.max(axis=1) <= 15
        n = len(dark)
    a = int(np.argmin(dark)) if not dark.all() else n
    b = n - int(np.argmin(dark[::-1])) if not dark.all() else 0
    if b - a < n * 0.8 or (a == 0 and b == n):
        return img
    out = img[:, a:b] if w / h > aspect else img[a:b]
    oh, ow = out.shape[:2]
    if abs(ow / oh - aspect) / aspect > 0.04:
        return img
    return out


@dataclass
class Frame:
    """One video frame. `img` is BGR uint8. `t` is capture time in seconds (time.time() scale)."""
    img: np.ndarray
    t: float
    seq: int
    source: str = ''
    meta: dict = field(default_factory=dict)

    _hsv: np.ndarray | None = None
    _small: dict = field(default_factory=dict)

    def __post_init__(self):
        self.img = trim_bars(self.img)

    @property
    def h(self) -> int:
        return self.img.shape[0]

    @property
    def w(self) -> int:
        return self.img.shape[1]

    def hsv(self) -> np.ndarray:
        if self._hsv is None:
            self._hsv = cv2.cvtColor(self.img, cv2.COLOR_BGR2HSV)
        return self._hsv

    def small(self, w: int = 160) -> np.ndarray:
        """Downscaled BGR copy, cached per width (shared by agents on the same frame)."""
        if w not in self._small:
            h = max(1, round(self.h * w / self.w))
            self._small[w] = cv2.resize(self.img, (w, h), interpolation=cv2.INTER_AREA)
        return self._small[w]

    def box(self, rect) -> tuple[int, int, int, int]:
        x, y, w, h = rect
        x0, y0 = int(round(x * self.w)), int(round(y * self.h))
        x1, y1 = int(round((x + w) * self.w)), int(round((y + h) * self.h))
        return max(0, x0), max(0, y0), min(self.w, max(x1, x0 + 1)), min(self.h, max(y1, y0 + 1))

    def crop(self, rect, hsv: bool = False) -> np.ndarray:
        x0, y0, x1, y1 = self.box(rect)
        src = self.hsv() if hsv else self.img
        return src[y0:y1, x0:x1]


class Profile:
    """HUD layout + colours for one game. Regions are [x, y, w, h] fractions of the frame."""

    def __init__(self, data: dict, path: str = ''):
        self.data = data
        self.path = path
        self.name = data.get('name', 'unnamed')
        self.regions: dict[str, list[float]] = data.get('regions', {})
        self.colors: dict[str, Any] = data.get('colors', {})
        self.thresholds: dict[str, float] = data.get('thresholds', {})
        # regions drawn by `overlay` for calibration but not read: their position is not known yet
        self.off: set[str] = set(data.get('off', []))

    def reads(self, name: str) -> bool:
        return name in self.regions and name not in self.off

    @classmethod
    def load(cls, path_or_name: str | None = None) -> 'Profile':
        path = path_or_name or 'gta6'
        if not os.path.exists(path):
            path = os.path.join(HERE, 'profiles', path + ('' if path.endswith('.json') else '.json'))
        with open(path, encoding='utf-8') as f:
            return cls(json.load(f), path)

    def region(self, name: str) -> list[float]:
        return self.regions[name]

    def th(self, name: str, default: float) -> float:
        return float(self.thresholds.get(name, default))


def color_mask(hsv: np.ndarray, spec: dict) -> np.ndarray:
    """Boolean mask of pixels matching a colour spec {hue:[lo,hi], sat_min, val_min, wrap_hue?}. OpenCV hue is 0..180."""
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    lo, hi = spec['hue']
    m = (h >= lo) & (h <= hi)
    if 'wrap_hue' in spec:
        wlo, whi = spec['wrap_hue']
        m |= (h >= wlo) & (h <= whi)
    m &= s >= spec.get('sat_min', 0)
    m &= v >= spec.get('val_min', 0)
    if 'sat_max' in spec:
        m &= s <= spec['sat_max']
    return m


class Agent:
    """A perception agent: looks at frames (or another feed) at its own rate and reports what it sees.

    Subclasses set `name` and `hz` and implement sense(frame) -> dict.
    Events go through self.emit(); the runner collects them after each call.
    Time inside agents comes from frame.t, so replays and tests are deterministic.
    """

    name = 'agent'
    hz = 5.0
    needs_frame = True

    def __init__(self, profile: Profile, config: dict | None = None):
        self.profile = profile
        self.config = config or {}
        self._events: list[dict] = []
        self.timing_ms = 0.0

    def emit(self, type_: str, priority: int = 1, **data):
        """priority: 0 info, 1 notable, 2 act now, 3 critical."""
        self._events.append({'type': type_, 'agent': self.name, 'priority': priority, **data})

    def drain(self) -> list[dict]:
        ev, self._events = self._events, []
        return ev

    def run(self, frame: Frame | None) -> dict:
        t0 = time.perf_counter()
        out = self.sense(frame)
        self.timing_ms = (time.perf_counter() - t0) * 1000
        return out

    def sense(self, frame: Frame | None) -> dict:  # pragma: no cover - abstract
        raise NotImplementedError


class Hold:
    """True only once a condition has held for `secs` (debounce against one-frame glitches)."""

    def __init__(self, secs: float):
        self.secs = secs
        self.since: float | None = None

    def update(self, cond: bool, t: float) -> bool:
        if not cond:
            self.since = None
            return False
        if self.since is None:
            self.since = t
        return t - self.since >= self.secs


def bearing_deg(dx: float, dy: float) -> float:
    """Angle of (dx, dy) in image coordinates, 0 = straight up, positive = clockwise (right). Range -180..180."""
    return float(np.degrees(np.arctan2(dx, -dy)))


def clock(deg: float) -> int:
    """Bearing to a clock face (12 = ahead, 3 = right). Easier for a player to read than degrees."""
    return int(round((deg % 360) / 30)) % 12 or 12


class SimClock:
    """A clock that follows the frames' own timestamps, for replays and tests."""

    def __init__(self, t: float = 0.0):
        self.t = t

    def __call__(self) -> float:
        return self.t
