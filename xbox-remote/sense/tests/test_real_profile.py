"""The real GTA VI profile (gta6.json).

The pink track-bar reader is tested on drawn bars. The full check against a real captured
frame runs only when SAINT_REAL_FRAME points at one (game frames are not committed: the repo
is public). On MARK-1:  set SAINT_REAL_FRAME=...\\alerts\\154527.jpg  then  python -m pytest tests
"""
import os

import cv2
import numpy as np
import pytest

from saint_sense import agents as agentmod
from saint_sense.agents.vitals import read_track_bar
from saint_sense.core import Frame, Profile, SimClock
from saint_sense.runner import Runner
from saint_sense.world import World

G = Profile.load('gta6')
PINK = (180, 150, 240)   # BGR, the bar's colour in the real frame


def pink_bar(fill, w=960, h=540, divider=True):
    img = np.full((h, w, 3), 12, np.uint8)
    x, y, bw, bh = G.region('health')
    x0, x1 = int(x * w), int((x + bw) * w)
    y0, y1 = int((y + 0.003) * h), int((y + bh - 0.003) * h)
    xf = x0 + int(round(fill * (x1 - x0)))
    if xf > x0:
        img[y0:y1, x0:xf] = PINK
    if divider:
        mid = (x0 + x1) // 2
        img[y0:y1, mid:mid + 1] = 60
    return img


@pytest.mark.parametrize('fill', [1.0, 0.75, 0.5, 0.3, 0.1])
def test_track_bar_fill(fill):
    img = pink_bar(fill)
    hsv = cv2.cvtColor(Frame(img=img, t=0, seq=0).crop(G.region('health')), cv2.COLOR_BGR2HSV)
    vis, val, _ = read_track_bar(hsv, G.colors['health'])
    assert vis and abs(val - fill) <= 0.04, (fill, val)


def test_track_bar_hidden():
    img = pink_bar(0.0)
    hsv = cv2.cvtColor(Frame(img=img, t=0, seq=0).crop(G.region('health')), cv2.COLOR_BGR2HSV)
    assert read_track_bar(hsv, G.colors['health'])[0] is False


@pytest.mark.skipif(not os.environ.get('SAINT_REAL_FRAME'), reason='set SAINT_REAL_FRAME to a real GTA VI frame')
def test_real_frame():
    img = cv2.imread(os.environ['SAINT_REAL_FRAME'])
    clock = SimClock(0)
    ags = agentmod.build(G, ocr='none', clock=clock, skip=('audio', 'stream', 'motion'))
    world = World(clock=clock)
    runner = Runner(None, ags, world)
    for i in range(4):
        clock.t = i * 0.5
        runner.step(Frame(img=img, t=clock.t, seq=i), respect_hz=False)
    s = world.summary()
    # 154527.jpg: on foot at night, GPS route up and to the right. The bar is lit to x 0.103 of a
    # track that ends at 0.116 (the track length was measured on a damaged bar in Saint's live session)
    assert s['mode'] == 'gameplay' and s['hud'] is True
    assert s['health'] is not None and 0.78 <= s['health'] <= 0.92
    assert s['route'] and s['route']['kind'] == 'gps' and s['route']['clock'] in (1, 2, 3)
    # waypoint a little left of dead ahead on the compass strip, mission blip far left
    assert -0.2 < s['compass']['waypoint']['offset'] < 0
    assert s['compass']['mission']['offset'] < -0.5


def test_compass_offsets():
    from saint_sense.agents.compass import CompassAgent
    img = np.full((540, 960, 3), 15, np.uint8)
    x, y, w, h = G.region('compass')
    cx, cy = int((x + w / 2) * 960), int((y + h / 2) * 540)
    half = int(w / 2 * 960)
    cv2.circle(img, (cx - half // 2, cy), 5, (200, 230, 40), -1)    # teal waypoint, halfway left
    cv2.circle(img, (cx + half // 4, cy), 5, (180, 150, 240), -1)   # pink mission, quarter right
    a = CompassAgent(G)
    out = a.sense(Frame(img=img, t=0, seq=0))
    assert abs(out['waypoint']['offset'] + 0.5) < 0.05
    assert abs(out['mission']['offset'] - 0.25) < 0.05
    assert {e['type'] for e in a.drain()} == {'waypoint_seen', 'mission_seen'}


def test_trim_pillarbox_bars():
    from saint_sense.core import trim_bars
    game = np.full((676, 1202, 3), 90, np.uint8)
    framed = np.zeros((676, 1264, 3), np.uint8)
    framed[:, 31:31 + 1202] = game
    out = Frame(img=framed, t=0, seq=0).img
    assert out.shape == (676, 1202, 3)
    # a 16:9 frame with a cutscene letterbox is left alone
    lb = np.zeros((540, 960, 3), np.uint8)
    lb[60:480] = 90
    assert trim_bars(lb).shape == (540, 960, 3)
    # bars that are not black are not cut
    grey = np.full((676, 1264, 3), 90, np.uint8)
    assert trim_bars(grey).shape == (676, 1264, 3)


def test_unmeasured_readers_are_off():
    # live frames: the guessed wanted box read sky as stars, the help box read scenery as text,
    # and the red low-health fallback read dark scenery as an empty bar
    from saint_sense.agents.wanted import WantedAgent
    sky = np.full((540, 960, 3), 215, np.uint8)
    assert WantedAgent(G).sense(Frame(img=sky, t=0, seq=0)) == {}
    assert 'health_low' not in G.colors
    assert 'wanted' in G.off and 'help' not in G.off   # help moved to the real bottom-right prompt box


def test_gta6_action_prompts():
    # OCR of real bottom-right prompts from Saint's live session (the round B glyph reads as @)
    from saint_sense.agents.text import parse_actions
    assert parse_actions('ENABLE AUTO DRIVE @') == [{'action': 'ENABLE AUTO DRIVE', 'button': '?'}]
    acts = parse_actions('SPEED 2 RT| DISABLE AUTO DRIVE @')
    assert [a['action'] for a in acts] == ['SPEED 2', 'DISABLE AUTO DRIVE'] and acts[0]['button'] == 'RT'
    assert parse_actions('Press Y to enter the vehicle') == []
    assert parse_actions("Local: Somebody's filming this, right?") == []
