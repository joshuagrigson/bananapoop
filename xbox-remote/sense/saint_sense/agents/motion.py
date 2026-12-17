"""Motion: camera pan, how fast the world is moving, screen shake, and something looming in front.

Dense optical flow on a 160 px wide copy, so it costs a few ms. Looming is the
flow's divergence in the centre of the screen: the picture expanding outward
there means we are closing on whatever fills the middle (a wall, a car, a person).
"""

from __future__ import annotations

from collections import deque

import cv2
import numpy as np

from ..core import Agent, Frame, Hold


class MotionAgent(Agent):
    name = 'motion'
    hz = 10.0

    def __init__(self, profile, config=None):
        super().__init__(profile, config)
        self.prev = None
        self.prev_t = 0.0
        self.pans: deque = deque()
        self.loom = Hold(0.2)
        self.looming = False
        self.loom_level = float(self.config.get('loom_threshold', 0.6))

    def sense(self, frame: Frame) -> dict:
        g = cv2.cvtColor(frame.small(160), cv2.COLOR_BGR2GRAY)
        if self.prev is None or self.prev.shape != g.shape:
            self.prev, self.prev_t = g, frame.t
            return {'ready': False}
        dt = max(1e-3, frame.t - self.prev_t)
        flow = cv2.calcOpticalFlowFarneback(self.prev, g, None, 0.5, 2, 9, 2, 5, 1.1, 0)
        self.prev, self.prev_t = g, frame.t
        h, w = g.shape
        core = flow[int(h * 0.15):int(h * 0.8), int(w * 0.15):int(w * 0.85)]
        pan = np.median(core.reshape(-1, 2), axis=0)            # px per frame at 160 wide
        mag = float(np.linalg.norm(core - pan, axis=2).mean())  # motion beyond the pan (parallax, things moving)
        # divergence of the flow in the central third
        c = flow[h // 3: 2 * h // 3, w // 3: 2 * w // 3]
        div = float((np.gradient(c[..., 0], axis=1) + np.gradient(c[..., 1], axis=0)).mean())
        div_per_s = div / dt
        t = frame.t
        self.pans.append((t, float(pan[0]), float(pan[1])))
        while self.pans and t - self.pans[0][0] > 0.6:
            self.pans.popleft()
        arr = np.array([(x, y) for _, x, y in self.pans])
        shake = float(np.abs(np.diff(arr, axis=0)).mean()) if len(arr) > 3 else 0.0
        loom = self.loom.update(div_per_s > self.loom_level, t)
        if loom and not self.looming:
            self.emit('looming', 2, divergence=round(div_per_s, 2))
        self.looming = loom
        scale = 1280 / 160 / dt
        return {'ready': True,
                'pan_px_s': [round(float(pan[0]) * scale), round(float(pan[1]) * scale)],
                'turning': 'left' if pan[0] > 1.0 else 'right' if pan[0] < -1.0 else 'none',
                'activity': round(mag / dt, 2),
                'divergence': round(div_per_s, 3),
                'looming': loom,
                'shake': round(shake, 2)}
