"""Scene: what kind of screen this is (gameplay, black/loading, cutscene, death-style greyscale, flash) and hard cuts."""

from __future__ import annotations

import cv2
import numpy as np

from ..core import Agent, Frame, Hold


def classify(small_bgr: np.ndarray) -> dict:
    hsv = cv2.cvtColor(small_bgr, cv2.COLOR_BGR2HSV)
    v = hsv[..., 2].astype(np.float32)
    s = hsv[..., 1].astype(np.float32)
    h = v.shape[0]
    luma = float(v.mean())
    band = max(1, int(h * 0.09))
    top, bot, mid = v[:band].mean(), v[-band:].mean(), v[int(h * 0.2):int(h * 0.8)].mean()
    letterbox = top < 10 and bot < 10 and mid > 35
    lit = v > 40
    sat = float(s[lit].mean()) if lit.any() else 0.0
    if luma < 14:
        mode = 'black'
    elif luma > 235 and v.std() < 20:
        mode = 'flash'
    elif letterbox:
        mode = 'cutscene'
    elif sat < 18 and lit.mean() > 0.3:
        mode = 'greyscale'
    else:
        mode = 'gameplay'
    return {'mode': mode, 'luma': round(luma, 1), 'sat': round(sat, 1), 'letterbox': bool(letterbox)}


class SceneAgent(Agent):
    name = 'scene'
    hz = 10.0

    def __init__(self, profile, config=None):
        super().__init__(profile, config)
        self.mode = None
        self.candidate = None
        self.cand_hold = Hold(0.25)
        self.loading = Hold(profile.th('loading_black_s', 1.5))
        self.was_loading = False
        self.prev_hist = None

    def sense(self, frame: Frame) -> dict:
        small = frame.small(160)
        c = classify(small)
        # a mode change must hold 0.25 s so one dark frame in a tunnel isn't "loading"
        if c['mode'] != self.mode:
            if c['mode'] != self.candidate:
                self.candidate = c['mode']
                self.cand_hold = Hold(0.25)
            if self.cand_hold.update(True, frame.t) or self.mode is None:
                prev, self.mode = self.mode, c['mode']
                pri = {'greyscale': 3, 'black': 1, 'cutscene': 1, 'gameplay': 1, 'flash': 2}.get(self.mode, 1)
                self.emit('mode', pri, mode=self.mode, was=prev)
        else:
            self.candidate = None
        loading = self.loading.update(self.mode == 'black', frame.t)
        if loading and not self.was_loading:
            self.emit('loading', 1)
        elif self.was_loading and not loading:
            self.emit('loaded', 1, mode=self.mode)
        self.was_loading = loading

        hist = cv2.calcHist([cv2.cvtColor(small, cv2.COLOR_BGR2HSV)], [0, 1], None, [16, 8], [0, 180, 0, 256])
        cv2.normalize(hist, hist)
        cut = False
        if self.prev_hist is not None:
            cut = cv2.compareHist(self.prev_hist, hist, cv2.HISTCMP_BHATTACHARYYA) > 0.5
        self.prev_hist = hist
        return {**c, 'mode': self.mode, 'raw_mode': c['mode'], 'loading': loading, 'cut': bool(cut)}
