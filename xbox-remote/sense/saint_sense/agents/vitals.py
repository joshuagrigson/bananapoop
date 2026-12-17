"""Vitals: health and armour bars, damage, healing, the red hurt vignette."""

from __future__ import annotations

from collections import deque

import numpy as np

from ..core import Agent, Frame, Hold, color_mask


def read_bar(hsv: np.ndarray, spec: dict) -> tuple[bool, float | None, float]:
    """Read a horizontal fill bar. Returns (visible, fill 0..1 or None, confidence).

    The filled part and the empty part share a hue; the filled part is brighter.
    So: find the columns that carry the bar's hue at all, then split them by brightness.
    """
    if hsv.size == 0:
        return False, None, 0.0
    loose = dict(spec, sat_min=max(40, spec.get('sat_min', 70) - 40), val_min=25)
    m = color_mask(hsv, loose)
    col_cover = m.mean(axis=0)
    bar_cols = col_cover > 0.4
    if bar_cols.mean() < 0.6:
        return False, None, 0.0
    # the bar is one unbroken run of columns; anything else that happens to share its hue
    # (scenery peeking in at a loose box edge) is cut off
    best, cur, start, best_start = 0, 0, 0, 0
    for i, on in enumerate(bar_cols):
        if on:
            if cur == 0:
                start = i
            cur += 1
            if cur > best:
                best, best_start = cur, start
        else:
            cur = 0
    hsv = hsv[:, best_start:best_start + best]
    m = m[:, best_start:best_start + best]
    bar_cols = bar_cols[best_start:best_start + best]
    v = hsv[..., 2].astype(np.float32)
    vv = np.where(m, v, np.nan)
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', RuntimeWarning)
        col_v = np.nanmean(vv, axis=0)
    col_v = np.where(bar_cols, col_v, np.nan)
    good = col_v[~np.isnan(col_v)]
    lo, hi = float(np.percentile(good, 5)), float(good.max())
    if hi - lo < 25:
        # no bright/dim split: completely full (bright) or completely empty (dim)
        full = hi >= spec.get('val_min', 70) + 40
        return True, 1.0 if full else 0.0, 0.6
    filled = np.nan_to_num(col_v, nan=lo)
    lit = filled > (lo + hi) / 2
    idx = np.nonzero(lit)[0]
    if len(idx) == 0:
        return True, 0.0, 0.8
    # sub-pixel: each column counts by how bright it is between empty (lo) and full (hi),
    # so the half-lit edge column adds a half. Accurate to well under a pixel at 640 px wide.
    full_v = float(np.median(filled[lit]))
    empty_v = float(np.median(filled[~lit])) if (~lit).any() else lo
    frac = float(np.clip((filled - empty_v) / max(1.0, full_v - empty_v), 0, 1).mean())
    contiguous = lit[:idx[-1] + 1].mean()
    return True, frac, float(min(1.0, contiguous))


def read_track_bar(hsv: np.ndarray, spec: dict) -> tuple[bool, float | None, float]:
    """Read a bar whose box is exactly its full-length track (the GTA VI pink health bar).

    Only the lit part has the bar colour; the empty part may be dark or missing, so the fill
    is simply the share of track columns that are lit. Thin dividers between segments are
    bridged. The bar counts as visible only when its left end is lit (it fills from the left).
    """
    if hsv.size == 0:
        return False, None, 0.0
    m = color_mask(hsv, spec)
    cover = m.mean(axis=0)
    lit = cover > 0.4
    n = len(lit)
    head = lit[:max(2, n // 10)]
    if head.mean() < 0.5:
        return False, None, 0.0
    idx = np.nonzero(lit)[0]
    last = int(idx[-1])
    run = lit[:last + 1]
    # partial credit for the half-lit edge column just past the last lit one
    edge = float(np.clip(cover[last + 1] / 0.8, 0, 1)) if last + 1 < n else 0.0
    frac = min(1.0, (last + 1 + edge) / n)
    return True, frac, float(run.mean())


class VitalsAgent(Agent):
    name = 'vitals'
    hz = 10.0

    def __init__(self, profile, config=None):
        super().__init__(profile, config)
        self.hist: deque = deque(maxlen=5)
        self.red_hist: deque = deque(maxlen=30)
        self.baseline: float | None = None
        self.drop = profile.th('damage_drop', 0.06)
        self.hold_s = profile.th('damage_hold_s', 0.6)
        self.low = profile.th('low_health', 0.25)
        self.empty = profile.th('health_empty', 0.03)
        self.dmg_hold = Hold(self.hold_s)
        self.heal_hold = Hold(self.hold_s)
        self.hidden_since: float | None = None
        self.was_low = False
        self.hurt_on = False
        self.last = {'health': None, 'armor': None}

    def _health(self, frame: Frame):
        hsv = frame.crop(self.profile.region('health'), hsv=True)
        c = self.profile.colors
        reader = read_track_bar if c['health'].get('track') else read_bar
        vis, val, conf = reader(hsv, c['health'])
        low_color = False
        if not vis and 'health_low' in c:
            vis, val, conf = read_bar(hsv, c['health_low'])
            low_color = vis
        return vis, val, conf, low_color

    def _redness(self, frame: Frame) -> float:
        s = frame.small(160).astype(np.int16)
        red = s[..., 2] - np.maximum(s[..., 0], s[..., 1])
        h, w = red.shape
        b = max(2, int(min(h, w) * 0.12))
        ring = np.concatenate([red[:b].ravel(), red[-b:].ravel(), red[:, :b].ravel(), red[:, -b:].ravel()])
        center = red[h // 3: 2 * h // 3, w // 3: 2 * w // 3]
        return float(ring.mean() - center.mean())

    def sense(self, frame: Frame) -> dict:
        t = frame.t
        vis, hp, conf, low_color = self._health(frame)
        if 'armor' in self.profile.regions and 'armor' in self.profile.colors:
            avis, ap, aconf = read_bar(frame.crop(self.profile.region('armor'), hsv=True), self.profile.colors['armor'])
        else:
            avis, ap, aconf = False, None, 0.0   # no armour bar located on this HUD yet

        if vis and hp is not None and hp < self.empty:
            # An all-but-empty bar while still playing is a misread (dark scenery in the box), not 0 health:
            # real 0 health is the death screen, which the scene agent reports. Seen live on MARK-1 2026-12-17.
            vis, hp = False, None
        out = {'health_visible': vis, 'armor_visible': avis, 'health_low_color': low_color}
        if vis and hp is not None:
            # bar re-appearing after hiding for 3 s+ usually means a hit (the bar hides while health is steady)
            if self.hidden_since is not None and t - self.hidden_since >= 3.0:
                self.emit('damage', 2, reason='bar_appeared', health=round(hp, 3))
            self.hidden_since = None
            self.hist.append(hp)
            smooth = float(np.median(self.hist))
            if self.baseline is None:
                self.baseline = smooth
            if self.dmg_hold.update(self.baseline - smooth >= self.drop, t):
                self.emit('damage', 2, amount=round(self.baseline - smooth, 3), health=round(smooth, 3))
                self.baseline = smooth
            if self.heal_hold.update(smooth - self.baseline >= self.drop, t):
                self.emit('healed', 0, amount=round(smooth - self.baseline, 3), health=round(smooth, 3))
                self.baseline = smooth
            low = smooth <= self.low or low_color
            if low and not self.was_low:
                self.emit('low_health', 3, health=round(min(smooth, hp), 3))
            self.was_low = low
            out.update(health=round(smooth, 3), health_raw=round(hp, 3), health_conf=round(conf, 2), low=low)
            self.last['health'] = round(smooth, 3)
        else:
            if self.hidden_since is None:
                self.hidden_since = t
            self.hist.clear()
            out.update(health=self.last['health'], health_stale=True)
        if avis and ap is not None:
            out['armor'] = round(ap, 3)
            self.last['armor'] = out['armor']
        else:
            out['armor'] = self.last['armor']

        redness = self._redness(frame)
        base = float(np.median(self.red_hist)) if len(self.red_hist) >= 5 else 0.0
        hurt = redness > 45 and redness - base > 30     # a red rim that wasn't there a moment ago
        if not hurt:
            self.red_hist.append(redness)
        if hurt and not self.hurt_on:
            self.emit('hurt_flash', 2, redness=round(redness, 1))
        self.hurt_on = hurt
        out['hurt_vignette'] = round(redness, 1)
        return out
