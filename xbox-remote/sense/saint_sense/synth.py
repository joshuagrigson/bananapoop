"""Synthetic GTA-style frames with known ground truth.

The real console isn't reachable yet, so every agent is tested against these.
The HUD follows the default profile (profiles/gta6.json), which is itself a
guess at GTA VI's layout: passing here proves the agents' logic, not that the
boxes match the real game. That needs one real frame and `saint_sense overlay`.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field

import cv2
import numpy as np

from .core import Frame, Profile

W, H = 1280, 720


@dataclass
class Truth:
    """What the synthetic frame shows. Everything an agent should read back."""
    health: float | None = 0.8          # None = bar hidden
    armor: float | None = 0.5
    health_low_color: bool = False       # bar drawn red (low health)
    wanted: int = 0
    wanted_flash_off: bool = False       # stars drawn dim this frame (cops searching)
    heading: float = 0.0                 # player arrow on the minimap, deg clockwise from up
    route: float | None = None           # bearing the GPS route leaves the player at
    route_kind: str = 'gps'
    blips: list = field(default_factory=list)   # (kind, bearing_deg, dist 0..1)
    hud: bool = True
    help: str = ''
    subtitle: str = ''
    center: str = ''
    center_color: tuple = (40, 40, 220)          # BGR
    money: str = '$12,480'
    mode: str = 'gameplay'               # gameplay | black | cutscene | greyscale | flash
    vignette: float = 0.0                # red damage vignette strength 0..1
    pan: tuple = (0, 0)                  # world scroll offset in px (camera motion)
    zoom: float = 1.0                    # >1 = something filling the centre (approach)


_world_cache: dict = {}


def _world(seed: int = 7) -> np.ndarray:
    """A large textured 'city' to scroll the camera over."""
    if seed in _world_cache:
        return _world_cache[seed]
    rng = np.random.default_rng(seed)
    big = np.zeros((H * 2, W * 2, 3), np.uint8)
    # sky-to-street gradient
    g = np.linspace(170, 60, H * 2).astype(np.uint8)[:, None]
    big[..., 0] = g
    big[..., 1] = (g * 0.9).astype(np.uint8)
    big[..., 2] = (g * 0.7).astype(np.uint8)
    for _ in range(260):
        x, y = int(rng.integers(0, W * 2)), int(rng.integers(0, H * 2))
        w, h = int(rng.integers(20, 160)), int(rng.integers(20, 220))
        c = tuple(int(v) for v in rng.integers(30, 220, 3))
        cv2.rectangle(big, (x, y), (x + w, y + h), c, -1)
    noise = rng.integers(0, 18, big.shape, dtype=np.uint8)
    big = cv2.add(big, noise)
    _world_cache[seed] = big
    return big


def _star(img, cx, cy, r, color, filled=True, thick=2):
    pts = []
    for i in range(10):
        a = math.pi / 2 + i * math.pi / 5
        rr = r if i % 2 == 0 else r * 0.45
        pts.append((cx + rr * math.cos(a), cy - rr * math.sin(a)))
    pts = np.array(pts, np.int32)
    if filled:
        cv2.fillPoly(img, [pts], color, cv2.LINE_AA)
    else:
        cv2.polylines(img, [pts], True, color, thick, cv2.LINE_AA)


def _px(rect, w=W, h=H):
    x, y, rw, rh = rect
    return int(x * w), int(y * h), int(rw * w), int(rh * h)


def _text(img, s, org, scale, color, thick=2, center=False):
    font = cv2.FONT_HERSHEY_DUPLEX
    (tw, th), _ = cv2.getTextSize(s, font, scale, thick)
    x, y = org
    if center:
        x -= tw // 2
    cv2.putText(img, s, (x + 2, y + 2), font, scale, (0, 0, 0), thick + 2, cv2.LINE_AA)
    cv2.putText(img, s, (x, y), font, scale, color, thick, cv2.LINE_AA)


def render(t: Truth, profile: Profile | None = None) -> np.ndarray:
    p = profile or Profile.load('synthetic')
    R = p.regions
    if t.mode == 'black':
        return np.full((H, W, 3), 4, np.uint8)
    if t.mode == 'flash':
        return np.full((H, W, 3), 250, np.uint8)

    big = _world()
    ox = int(t.pan[0]) % W
    oy = int(t.pan[1]) % H
    img = big[oy:oy + H, ox:ox + W].copy()
    if t.zoom != 1.0:
        z = t.zoom
        cw, ch = int(W / z), int(H / z)
        x0, y0 = (W - cw) // 2, (H - ch) // 2
        img = cv2.resize(img[y0:y0 + ch, x0:x0 + cw], (W, H), interpolation=cv2.INTER_LINEAR)

    if t.vignette > 0:
        yy, xx = np.mgrid[0:H, 0:W]
        d = np.sqrt(((xx - W / 2) / (W / 2)) ** 2 + ((yy - H / 2) / (H / 2)) ** 2)
        a = (np.clip(d - 0.55, 0, 1) / 0.6 * t.vignette)[..., None]
        red = np.zeros_like(img)
        red[..., 2] = 200
        img = (img * (1 - a) + red * a).astype(np.uint8)

    if t.mode == 'cutscene':
        bar = int(H * 0.12)
        img[:bar] = 0
        img[-bar:] = 0

    if t.hud and t.mode == 'gameplay':
        _draw_hud(img, t, R)

    if t.subtitle:
        x, y, w, h = _px(R['subtitle'])
        _text(img, t.subtitle, (x + w // 2, y + int(h * 0.6)), 0.8, (235, 235, 235), 2, center=True)
    if t.center:
        x, y, w, h = _px(R['center'])
        _text(img, t.center, (x + w // 2, y + int(h * 0.65)), 2.6, t.center_color, 5, center=True)

    if t.mode == 'greyscale':
        g = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY)
        img = cv2.cvtColor(g, cv2.COLOR_GRAY2BGR)
        if t.center:  # the big title stays coloured, as GTA does
            x, y, w, h = _px(R['center'])
            _text(img, t.center, (x + w // 2, y + int(h * 0.65)), 2.6, t.center_color, 5, center=True)
    return img


def _draw_hud(img, t: Truth, R):
    # --- minimap --------------------------------------------------------------
    x, y, w, h = _px(R['minimap'])
    mm = img[y:y + h, x:x + w]
    base = np.full_like(mm, (58, 62, 60))
    # roads that rotate with the heading (map is heading-up)
    cx, cy = w // 2, int(h * 0.62)
    for k, ang in enumerate([0, 90, 35]):
        a = math.radians(ang - t.heading)
        dx, dy = math.sin(a), -math.cos(a)
        off = (k - 1) * 22
        p0 = (int(cx - dx * 300 + off * math.cos(a)), int(cy - dy * 300 + off * math.sin(a)))
        p1 = (int(cx + dx * 300 + off * math.cos(a)), int(cy + dy * 300 + off * math.sin(a)))
        cv2.line(base, p0, p1, (128, 128, 124), 6, cv2.LINE_AA)
    img[y:y + h, x:x + w] = cv2.addWeighted(mm, 0.15, base, 0.85, 0)
    mm = img[y:y + h, x:x + w]
    route_bgr = {'gps': (220, 60, 200), 'mission': (40, 200, 250)}[t.route_kind]
    if t.route is not None:
        a = math.radians(t.route)
        p1 = (int(cx + math.sin(a) * 26), int(cy - math.cos(a) * 26))
        p2 = (int(p1[0] + math.sin(a + 0.5) * 60), int(p1[1] - math.cos(a + 0.5) * 60))
        cv2.line(mm, (cx, cy), p1, route_bgr, 4, cv2.LINE_AA)
        cv2.line(mm, p1, p2, route_bgr, 4, cv2.LINE_AA)
    blip_bgr = {'enemy': (40, 40, 230), 'objective': (40, 210, 250), 'friendly': (230, 120, 40), 'contact': (60, 200, 60)}
    for kind, b, dist in t.blips:
        a = math.radians(b)
        r = dist * min(w, h) * 0.45
        bx, by = int(cx + math.sin(a) * r), int(cy - math.cos(a) * r)
        cv2.circle(mm, (bx, by), 5, blip_bgr[kind], -1, cv2.LINE_AA)
        cv2.circle(mm, (bx, by), 5, (20, 20, 20), 1, cv2.LINE_AA)
    # player arrow: always drawn pointing up on a heading-up map
    tri = np.array([(cx, cy - 11), (cx - 7, cy + 7), (cx, cy + 3), (cx + 7, cy + 7)], np.int32)
    cv2.fillPoly(mm, [tri], (245, 245, 245), cv2.LINE_AA)
    cv2.rectangle(img, (x - 1, y - 1), (x + w, y + h), (20, 20, 20), 2)

    # --- bars -----------------------------------------------------------------
    def bar(rect, frac, full, empty):
        bx, by, bw, bh = _px(rect)
        cv2.rectangle(img, (bx, by), (bx + bw, by + bh), empty, -1)
        if frac and frac > 0:
            cv2.rectangle(img, (bx, by), (bx + int(round(bw * frac)) - 1, by + bh), full, -1)
    if t.health is not None:
        full = (40, 40, 215) if t.health_low_color else (60, 190, 70)
        empty = (25, 25, 90) if t.health_low_color else (30, 80, 35)
        bar(R['health'], t.health, full, empty)
    if t.armor is not None:
        bar(R['armor'], t.armor, (215, 150, 50), (95, 65, 25))

    # --- wanted stars (right-aligned, 5 slots when wanted) ----------------------
    if t.wanted > 0:
        x, y, w, h = _px(R['wanted'])
        r = int(h * 0.42)
        for i in range(5):
            cx_ = x + w - r - 4 - i * int(r * 2.3)
            cy_ = y + h // 2
            lit = i < t.wanted
            if lit and not t.wanted_flash_off:
                _star(img, cx_, cy_, r, (250, 250, 250), True)
            else:
                _star(img, cx_, cy_, r, (90, 90, 90), False, 2)

    if t.money:
        x, y, w, h = _px(R['money'])
        _text(img, t.money, (x + w - 10 - 18 * len(t.money), y + int(h * 0.8)), 0.9, (90, 200, 110), 2)

    if t.help:
        x, y, w, h = _px(R['help'])
        ov = img.copy()
        cv2.rectangle(ov, (x, y), (x + w, y + h), (10, 10, 10), -1)
        img[:] = cv2.addWeighted(ov, 0.75, img, 0.25, 0)
        for i, line in enumerate(t.help.split('\n')):
            _text(img, line, (x + 12, y + 34 + i * 32), 0.75, (240, 240, 240), 2)


def frame(t: Truth, seq: int = 0, ts: float = 0.0, profile: Profile | None = None) -> Frame:
    return Frame(img=render(t, profile), t=ts, seq=seq, source='synth', meta={'truth': t})


# ---- a scripted half-minute of play, for demos and the end-to-end test ----------
# (start s, end s, overrides). Later rows win. Callables get the elapsed time.

SCENARIO = [
    (0, 30, {'pan': lambda s: (int(s * 60), int(10 * math.sin(s))), 'route': 30.0, 'health': 0.8, 'armor': 0.5}),
    (1, 4, {'help': 'Press Y to enter the vehicle'}),
    (4, 30, {'health': 0.55}),
    (4, 4.6, {'vignette': 0.7}),
    (4, 11, {'blips': [('enemy', -50, 0.55), ('enemy', 20, 0.7)]}),
    (6, 10, {'wanted': 2}),
    (10, 12, {'wanted': 3, 'health': 0.18, 'health_low_color': True}),
    (12, 15, {'mode': 'greyscale', 'center': 'WASTED', 'hud': False}),
    (15, 17, {'mode': 'black'}),
    (17, 22, {'mode': 'cutscene', 'subtitle': 'Jason: You good? That was close.'}),
    (22, 30, {'health': 1.0, 'armor': 0.0, 'wanted': 0, 'route': -60.0, 'health_low_color': False}),
    (22, 24, {'center': 'MISSION PASSED', 'center_color': (40, 200, 250)}),
    (26, 28, {'freeze': True}),
]


def truth_at(script, s: float) -> Truth:
    t = Truth()
    for start, end, over in script:
        if start <= s < end:
            for k, v in over.items():
                if k == 'freeze':
                    continue
                setattr(t, k, v(s) if callable(v) else v)
    return t


def frozen_at(script, s: float) -> bool:
    return any(start <= s < end and over.get('freeze') for start, end, over in script)
