"""Compass: the GTA VI top-centre heading strip.

The strip has a centre marker and shows the waypoint (teal) and mission (pink) blips at their
direction. A blip on the marker is dead ahead. `offset` runs -1 (far left edge of the strip)
to +1 (far right edge), which is enough to steer by: turn until the offset is near 0.
`bearing_est` converts that to degrees with `compass_deg_per_strip` from the profile.
That scale is UNVERIFIED: it was guessed from letter spacing on one frame.
"""

from __future__ import annotations

import cv2
import numpy as np

from ..core import Agent, Frame, color_mask, clock


class CompassAgent(Agent):
    name = 'compass'
    hz = 8.0

    def __init__(self, profile, config=None):
        super().__init__(profile, config)
        self.span = float(profile.data.get('compass_deg_per_strip', 300.0))
        self.seen: dict[str, bool] = {}

    def _find(self, hsv: np.ndarray, spec: dict) -> float | None:
        m = color_mask(hsv, spec).astype(np.uint8)
        m = cv2.dilate(m, np.ones((3, 3), np.uint8))       # an icon can split into pieces
        n, _, stats, cents = cv2.connectedComponentsWithStats(m, connectivity=8)
        h, w = hsv.shape[:2]
        best = None
        for i in range(1, n):
            area = stats[i][4]
            if area < max(8, int(0.0015 * w * h)) or stats[i][2] > 0.15 * w:
                continue
            if best is None or area > best[0]:
                best = (area, cents[i][0])
        return None if best is None else best[1]

    def sense(self, frame: Frame) -> dict:
        if 'compass' not in self.profile.regions:
            return {}
        hsv = frame.crop(self.profile.region('compass'), hsv=True)
        h, w = hsv.shape[:2]
        out: dict = {}
        for name, spec in (self.profile.colors.get('compass') or {}).items():
            cx = self._find(hsv, spec)
            was = self.seen.get(name, False)
            if cx is None:
                if was:
                    self.emit(name + '_lost', 0)
                self.seen[name] = False
                continue
            off = float(np.clip((cx - w / 2) / (w / 2), -1, 1))
            b = off * self.span / 2
            out[name] = {'offset': round(off, 3), 'bearing_est': round(b, 1), 'clock': clock(b),
                         'ahead': abs(off) < 0.04}
            if not was:
                self.emit(name + '_seen', 0, offset=round(off, 3))
            self.seen[name] = True
        return out
