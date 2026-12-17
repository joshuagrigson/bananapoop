"""Wanted level: counts lit stars, notices flashing (police searching, not seeing you)."""

from __future__ import annotations

from collections import deque

import cv2
import numpy as np

from ..core import Agent, Frame


def count_stars(bgr: np.ndarray) -> tuple[int, list]:
    """Count bright, star-shaped blobs in the wanted strip. Returns (count, blob boxes)."""
    if bgr.size == 0:
        return 0, []
    h = bgr.shape[0]
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    m = ((hsv[..., 2] >= 200) & (hsv[..., 1] <= 70)).astype(np.uint8)
    n, _, stats, cents = cv2.connectedComponentsWithStats(m, connectivity=8)
    stars = []
    for i in range(1, n):
        x, y, w, hh, area = stats[i]
        if not (0.35 * h <= hh <= 1.05 * h):
            continue
        if not (0.7 <= w / max(hh, 1) <= 1.4):
            continue
        fill = area / float(w * hh)
        if not (0.3 <= fill <= 0.7):      # a star fills ~45-55% of its box; a solid square or a line does not
            continue
        stars.append((int(x), int(y), int(w), int(hh)))
    if len(stars) > 1:
        # stars sit on one row with similar sizes; drop outliers
        ys = np.array([s[1] + s[3] / 2 for s in stars])
        med = np.median(ys)
        stars = [s for s, yy in zip(stars, ys) if abs(yy - med) < 0.25 * h]
    return min(len(stars), 5), stars


class WantedAgent(Agent):
    name = 'wanted'
    hz = 6.0

    def __init__(self, profile, config=None):
        super().__init__(profile, config)
        self.hist: deque = deque()
        self.level = 0

    def sense(self, frame: Frame) -> dict:
        if not self.profile.reads('wanted'):
            return {}
        n, boxes = count_stars(frame.crop(self.profile.region('wanted')))
        t = frame.t
        self.hist.append((t, n))
        while self.hist and t - self.hist[0][0] > 1.6:
            self.hist.popleft()
        counts = [c for _, c in self.hist]
        level = max(counts)
        flashing = level > 0 and min(counts) < level and len(counts) >= 3
        if level != self.level:
            if level > self.level:
                self.emit('wanted_up', 3 if level >= 3 else 2, level=level, was=self.level)
            elif level == 0:
                self.emit('wanted_cleared', 1, was=self.level)
            else:
                self.emit('wanted_down', 1, level=level, was=self.level)
            self.level = level
        return {'level': level, 'lit_now': n, 'searching': flashing}
