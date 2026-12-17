"""Minimap: is the HUD up, which way the GPS route goes, and what blips are around.

GTA's minimap turns with the camera (the player arrow always points up), so
every bearing here is relative to where the camera faces: 0 = straight ahead,
+90 = right, -90 = left. That is the number a steering decision needs.
"""

from __future__ import annotations

import cv2
import numpy as np

from ..core import Agent, Frame, bearing_deg, clock, color_mask


def circ_mean_deg(angles: np.ndarray, weights: np.ndarray | None = None) -> float:
    a = np.radians(angles)
    w = np.ones_like(a) if weights is None else weights
    return float(np.degrees(np.arctan2((np.sin(a) * w).sum(), (np.cos(a) * w).sum())))


class MinimapAgent(Agent):
    name = 'minimap'
    hz = 8.0

    def __init__(self, profile, config=None):
        super().__init__(profile, config)
        self.player_at = profile.data.get('minimap_player', [0.5, 0.62])
        self.had_route = False
        self.enemies = 0
        self.visible = None

    def _player(self, hsv: np.ndarray) -> tuple[float, float] | None:
        h, w = hsv.shape[:2]
        ex, ey = self.player_at[0] * w, self.player_at[1] * h
        r = int(max(6, 0.12 * min(w, h)))
        x0, y0 = int(max(0, ex - r)), int(max(0, ey - r))
        win = hsv[y0:int(ey + r), x0:int(ex + r)]
        # the arrow is small: about 5 white pixels on the real GTA VI minimap at 960 px wide
        m = (win[..., 2] >= 200) & (win[..., 1] <= 50)
        ys, xs = np.nonzero(m)
        if len(xs) < max(3, int(0.0003 * w * h)):
            return None
        return x0 + float(xs.mean()), y0 + float(ys.mean())

    def sense(self, frame: Frame) -> dict:
        hsv = frame.crop(self.profile.region('minimap'), hsv=True)
        h, w = hsv.shape[:2]
        size = min(w, h)
        p = self._player(hsv)
        visible = p is not None
        if visible != self.visible and self.visible is not None:
            self.emit('hud_shown' if visible else 'hud_hidden', 0)
        self.visible = visible
        if not visible:
            if self.had_route:
                self.had_route = False
            return {'visible': False}
        px, py = p
        yy, xx = np.mgrid[0:h, 0:w]
        dx, dy = xx - px, yy - py
        dist = np.sqrt(dx * dx + dy * dy) / size
        ang = np.degrees(np.arctan2(dx, -dy))

        out: dict = {'visible': True}
        # --- route ------------------------------------------------------------
        best = None
        for spec in self.profile.colors.get('route', []):
            m = color_mask(hsv, spec)
            near = m & (dist >= 0.05) & (dist <= 0.17)
            far = m & (dist > 0.17) & (dist <= 0.45)
            d0 = 0.0
            if near.sum() < 8:
                # route not under the player (on foot, off-road): head for its nearest part instead
                anyr = m & (dist >= 0.05) & (dist <= 1.2)
                if anyr.sum() < 8:
                    continue
                d0 = float(dist[anyr].min())
                near = anyr & (dist <= d0 + 0.08)
                far = anyr & (dist > d0 + 0.08) & (dist <= d0 + 0.4)
                if near.sum() < 4:
                    continue
            score = int(near.sum()) - int(d0 * 1000)
            if best is None or score > best[1]:
                b_near = circ_mean_deg(ang[near])
                b_far = circ_mean_deg(ang[far]) if far.sum() >= 8 else None
                best = (spec['name'], score, b_near, b_far, d0)
        if best:
            kind, _, b_near, b_far, d0 = best
            out['route'] = {'kind': kind, 'bearing': round(b_near, 1), 'clock': clock(b_near), 'off_route': round(d0, 2),
                            'ahead': None if b_far is None else round(b_far, 1),
                            'turn': None if b_far is None else round(((b_far - b_near + 180) % 360) - 180, 1)}
            if not self.had_route:
                self.emit('route_found', 0, kind=kind, bearing=round(b_near, 1))
        elif self.had_route:
            self.emit('route_lost', 1)
        self.had_route = bool(best)

        # --- blips --------------------------------------------------------------
        blips = []
        amin, amax = max(6, int(0.0012 * w * h)), int(0.03 * w * h)
        for spec in self.profile.colors.get('blips', []):
            m = color_mask(hsv, spec).astype(np.uint8)
            n, _, stats, cents = cv2.connectedComponentsWithStats(m, connectivity=8)
            for i in range(1, n):
                x, y, bw, bh, area = stats[i]
                if not (amin <= area <= amax):
                    continue
                if not (0.6 <= bw / max(bh, 1) <= 1.6) or area / float(bw * bh) < 0.5:
                    continue   # route lines are long and thin; blips are round
                cx, cy = cents[i]
                b = bearing_deg(cx - px, cy - py)
                d = float(np.hypot(cx - px, cy - py) / (size / 2))
                blips.append({'kind': spec['name'], 'bearing': round(b, 1), 'clock': clock(b), 'dist': round(d, 2)})
        blips.sort(key=lambda b: b['dist'])
        out['blips'] = blips
        enemies = [b for b in blips if b['kind'] == 'enemy']
        out['enemies'] = len(enemies)
        if len(enemies) > self.enemies:
            e = enemies[0]
            self.emit('enemies_near', 2, count=len(enemies), nearest_bearing=e['bearing'], nearest_clock=e['clock'], nearest_dist=e['dist'])
        self.enemies = len(enemies)
        return out
