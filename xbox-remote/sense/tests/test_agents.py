"""Each agent against synthetic GTA-style frames with known truth.

What this proves: the agents' logic reads HUD elements drawn where the profile
says they are. What it can't prove: that the profile's boxes and colours match
the real GTA VI HUD. That needs a real frame (see README, "First real run").
"""

import math

import cv2
import numpy as np
import pytest

from saint_sense import ocr as ocrmod
from saint_sense import synth
from saint_sense.agents.audio import AudioAgent, analyse
from saint_sense.agents.minimap import MinimapAgent
from saint_sense.agents.motion import MotionAgent
from saint_sense.agents.objects import annotate, decode_yolov8
from saint_sense.agents.scene import SceneAgent
from saint_sense.agents.stream import StreamAgent
from saint_sense.agents.text import TextAgent, text_likely
from saint_sense.agents.vitals import VitalsAgent, read_bar
from saint_sense.agents.wanted import WantedAgent
from saint_sense.core import Frame, Profile, SimClock

P = Profile.load('synthetic')
W = 960   # the agents' default working width


def fr(truth, t=0.0, seq=0, width=W):
    img = synth.render(truth, P)
    if width != img.shape[1]:
        img = cv2.resize(img, (width, width * 9 // 16), interpolation=cv2.INTER_AREA)
    return Frame(img=img, t=t, seq=seq)


def angdiff(a, b):
    return abs(((a - b + 180) % 360) - 180)


# ---- vitals --------------------------------------------------------------------

@pytest.mark.parametrize('width', [640, 960, 1280])
def test_health_and_armor_read_within_3_percent(width):
    errs = []
    for i, hp in enumerate(np.linspace(0.05, 1.0, 20)):
        ar = 1.0 - hp
        f = fr(synth.Truth(health=hp, armor=ar, pan=(i * 53, 0)), width=width)
        vis, h, _ = read_bar(f.crop(P.region('health'), hsv=True), P.colors['health'])
        avis, a, _ = read_bar(f.crop(P.region('armor'), hsv=True), P.colors['armor'])
        assert vis and avis
        errs += [abs(h - hp), abs(a - ar)]
    assert max(errs) <= 0.03, max(errs)


def test_empty_armor_and_hidden_bars():
    f = fr(synth.Truth(health=0.7, armor=0.0))
    assert read_bar(f.crop(P.region('armor'), hsv=True), P.colors['armor'])[1] <= 0.03
    f = fr(synth.Truth(health=None, armor=None))
    assert read_bar(f.crop(P.region('health'), hsv=True), P.colors['health'])[0] is False


def test_damage_heal_low_health_events():
    a = VitalsAgent(P)
    seq = [(0.0, 0.9)] * 1 + [(t / 10, 0.9) for t in range(1, 10)] + [(1 + t / 10, 0.6) for t in range(15)] \
        + [(2.5 + t / 10, 0.2) for t in range(15)] + [(4 + t / 10, 0.9) for t in range(15)]
    events = []
    for i, (t, hp) in enumerate(seq):
        a.run(fr(synth.Truth(health=hp, armor=0.3, health_low_color=hp < 0.25, pan=(i * 9, 0)), t=t, seq=i))
        events += [(t, e['type']) for e in a.drain()]
    types = [e for _, e in events]
    assert types.count('damage') == 2, events
    assert 'low_health' in types and 'healed' in types
    first = next(t for t, e in events if e == 'damage')
    assert 1.0 < first <= 1.0 + 1.0, 'damage must be reported within a second of the hit'


def test_one_frame_glitch_is_not_damage():
    a = VitalsAgent(P)
    for i in range(30):
        hp = 0.2 if i == 12 else 0.9          # a single bad frame
        a.run(fr(synth.Truth(health=hp, pan=(i * 7, 0)), t=i / 10, seq=i))
    assert not [e for e in a.drain() if e['type'] == 'damage']


def test_hurt_vignette():
    a = VitalsAgent(P)
    for i in range(8):
        a.run(fr(synth.Truth(pan=(i * 20, 0)), t=i / 10, seq=i))
    a.drain()
    a.run(fr(synth.Truth(vignette=0.7, pan=(200, 0)), t=0.9, seq=9))
    assert [e for e in a.drain() if e['type'] == 'hurt_flash']


# ---- wanted -----------------------------------------------------------------------

def test_wanted_levels_over_many_backgrounds():
    for n in range(6):
        for i in range(6):
            a = WantedAgent(P)
            out = a.run(fr(synth.Truth(wanted=n, pan=(i * 211, i * 37))))
            assert out['level'] == n, (n, i, out)


def test_wanted_flashing_means_searching():
    a = WantedAgent(P)
    out = None
    for i in range(12):
        out = a.run(fr(synth.Truth(wanted=3, wanted_flash_off=(i % 2 == 1), pan=(i * 10, 0)), t=i * 0.17, seq=i))
    assert out['level'] == 3 and out['searching'] is True


def test_wanted_events():
    a = WantedAgent(P)
    lv = [0] * 3 + [2] * 6 + [4] * 6 + [0] * 14
    types = []
    for i, n in enumerate(lv):
        a.run(fr(synth.Truth(wanted=n), t=i * 0.17, seq=i))
        types += [(e['type'], e.get('level')) for e in a.drain()]
    assert types == [('wanted_up', 2), ('wanted_up', 4), ('wanted_cleared', None)], types


# ---- minimap ----------------------------------------------------------------------

def test_route_bearing_within_12_degrees():
    a = MinimapAgent(P)
    worst = 0
    for b in range(-150, 151, 25):
        out = a.run(fr(synth.Truth(route=float(b), pan=(b * 3 % 900, 0))))
        assert out['visible'] and out.get('route'), b
        worst = max(worst, angdiff(out['route']['bearing'], b))
    assert worst <= 12, worst


def test_mission_route_colour():
    out = MinimapAgent(P).run(fr(synth.Truth(route=-70.0, route_kind='mission')))
    assert out['route']['kind'] == 'mission' and angdiff(out['route']['bearing'], -70) <= 12


def test_blips_bearing_and_kind():
    truth = [('enemy', -60, 0.6), ('enemy', 100, 0.5), ('objective', 170, 0.8), ('friendly', 30, 0.4)]
    out = MinimapAgent(P).run(fr(synth.Truth(route=None, blips=truth)))
    assert out['enemies'] == 2
    for kind, b, d in truth:
        m = [x for x in out['blips'] if x['kind'] == kind and angdiff(x['bearing'], b) <= 10]
        assert m, (kind, b, out['blips'])
        assert abs(m[0]['dist'] - d) < 0.15


def test_hud_hidden_and_route_events():
    a = MinimapAgent(P)
    a.run(fr(synth.Truth(route=20.0), t=0))
    a.run(fr(synth.Truth(route=None), t=0.2))
    a.run(fr(synth.Truth(hud=False), t=0.4))
    types = [e['type'] for e in a.drain()]
    assert types == ['route_found', 'route_lost', 'hud_hidden'], types


# ---- scene ------------------------------------------------------------------------

@pytest.mark.parametrize('mode,expect', [('gameplay', 'gameplay'), ('black', 'black'), ('cutscene', 'cutscene'), ('greyscale', 'greyscale'), ('flash', 'flash')])
def test_scene_modes(mode, expect):
    a = SceneAgent(P)
    out = None
    for i in range(5):
        out = a.run(fr(synth.Truth(mode=mode, center='WASTED' if mode == 'greyscale' else '', pan=(i * 30, 0)), t=i * 0.1, seq=i))
    assert out['mode'] == expect


def test_tunnel_flicker_is_not_loading():
    a = SceneAgent(P)
    for i in range(20):
        m = 'black' if i in (8, 9) else 'gameplay'       # 0.1 s of darkness
        a.run(fr(synth.Truth(mode=m, pan=(i * 30, 0)), t=i * 0.1, seq=i))
    assert not [e for e in a.drain() if e['type'] in ('loading',) or (e['type'] == 'mode' and e['mode'] == 'black')]


def test_loading_after_long_black():
    a = SceneAgent(P)
    for i in range(30):
        a.run(fr(synth.Truth(mode='black' if i >= 5 else 'gameplay'), t=i * 0.1, seq=i))
    assert 'loading' in [e['type'] for e in a.drain()]


# ---- motion -----------------------------------------------------------------------

def test_turning_direction():
    for direction, dx in (('right', 25), ('left', -25)):
        a = MotionAgent(P)
        out = None
        for i in range(4):
            # camera turning right = the world slides left = the window into it moves right
            out = a.run(fr(synth.Truth(pan=(400 + i * dx, 0)), t=i * 0.1, seq=i))
        assert out['turning'] == direction, (direction, out)


def test_looming_when_centre_expands():
    a = MotionAgent(P)
    for i in range(8):
        a.run(fr(synth.Truth(pan=(300, 0), zoom=1.0 + i * 0.06), t=i * 0.1, seq=i))
    assert [e for e in a.drain() if e['type'] == 'looming']
    b = MotionAgent(P)
    for i in range(8):
        b.run(fr(synth.Truth(pan=(300 + i * 10, 0)), t=i * 0.1, seq=i))
    assert not [e for e in b.drain() if e['type'] == 'looming']


# ---- text -------------------------------------------------------------------------

HAVE_TESS = ocrmod.make('tesseract').name == 'tesseract'


def test_text_presence_without_ocr_and_no_false_positives():
    for reg, truth in (('help', synth.Truth(help='Press Y to enter the vehicle')),
                       ('subtitle', synth.Truth(subtitle='Lucia: Get in the car, now!')),
                       ('center', synth.Truth(mode='greyscale', center='WASTED', hud=False))):
        assert text_likely(fr(truth).crop(P.region(reg))) >= 0.5, reg
    hits = 0
    for i in range(60):
        f = fr(synth.Truth(pan=(i * 37, i * 11)))
        hits += sum(text_likely(f.crop(P.region(r))) >= 0.5 for r in ('help', 'subtitle', 'center'))
    assert hits == 0


@pytest.mark.skipif(not HAVE_TESS, reason='tesseract not installed')
def test_ocr_reads_prompt_subtitle_and_titles():
    a = TextAgent(P, {'ocr': 'tesseract'})
    a.run(fr(synth.Truth(help='Press Y to enter the vehicle', subtitle='Lucia: Get in the car, now!'), t=0))
    ev = {e['type']: e for e in a.drain()}
    assert ev['prompt']['buttons'] == ['Y'] and 'enter the vehicle' in ev['prompt']['text']
    assert 'Get in the car' in ev['subtitle']['text']
    a.run(fr(synth.Truth(mode='greyscale', center='WASTED', hud=False), t=1))
    assert 'death' in [e['type'] for e in a.drain()]
    a.run(fr(synth.Truth(center='MISSION PASSED', center_color=(40, 200, 250), pan=(1320, 3)), t=2))
    assert 'mission_passed' in [e['type'] for e in a.drain()]


# ---- audio ------------------------------------------------------------------------

SR = 48000


def frames_from(wave, start_ms=0):
    """Slide a 2048-sample window every 50 ms, as the page's AnalyserNode does."""
    out, hop = [], SR // 20
    for i, s in enumerate(range(0, len(wave) - 2048, hop)):
        f = analyse(wave[s:s + 2048], SR)
        f.update(seq=i + 1, t=start_ms + i * 50)
        out.append(f)
    return out


def bed(secs, rng):
    """Background: engine hum + city noise, nothing alarming."""
    t = np.arange(int(secs * SR)) / SR
    return 0.05 * np.sin(2 * np.pi * 90 * t) + 0.01 * rng.standard_normal(len(t))


def test_gunfire_burst():
    rng = np.random.default_rng(1)
    w = bed(4, rng)
    for k in range(4):                    # four shots 150 ms apart
        s = int((1.5 + 0.15 * k) * SR)
        n = int(0.03 * SR)
        w[s:s + n] += 0.8 * rng.standard_normal(n) * np.exp(-np.arange(n) / (0.008 * SR))
    a = AudioAgent(P)
    a.feed(frames_from(w))
    assert 'gunfire' in [e['type'] for e in a.drain()]


def test_explosion():
    rng = np.random.default_rng(2)
    w = bed(4, rng)
    s, n = int(2 * SR), int(0.8 * SR)
    t = np.arange(n) / SR
    w[s:s + n] += 0.9 * (np.sin(2 * np.pi * 45 * t) + 0.6 * np.sin(2 * np.pi * 70 * t) + 0.3 * rng.standard_normal(n)) * np.exp(-t / 0.35)
    a = AudioAgent(P)
    a.feed(frames_from(w))
    assert 'explosion' in [e['type'] for e in a.drain()]


def test_siren():
    rng = np.random.default_rng(3)
    secs = 5
    t = np.arange(int(secs * SR)) / SR
    f = 950 + 400 * np.sin(2 * np.pi * 0.8 * t)         # wail: 550..1350 Hz, 0.8 Hz sweep
    phase = 2 * np.pi * np.cumsum(f) / SR
    w = bed(secs, rng) + 0.3 * np.sin(phase)
    a = AudioAgent(P)
    a.feed(frames_from(w))
    assert 'siren' in [e['type'] for e in a.drain()]


def test_quiet_city_has_no_audio_events():
    rng = np.random.default_rng(4)
    t = np.arange(6 * SR) / SR
    music = 0.08 * (np.sin(2 * np.pi * 220 * t) + np.sin(2 * np.pi * 277 * t) + np.sin(2 * np.pi * 330 * t)) * (0.6 + 0.4 * np.sin(2 * np.pi * 0.5 * t))
    a = AudioAgent(P)
    a.feed(frames_from(bed(6, rng) + music))
    assert a.drain() == []


# ---- stream -----------------------------------------------------------------------

def test_frozen_stream_and_black_screen_not_frozen():
    clk = SimClock()
    a = StreamAgent(P, {'clock': clk})
    still = fr(synth.Truth(pan=(100, 0)))
    for i in range(12):
        clk.t = i * 0.25
        a.run(Frame(img=still.img, t=clk.t, seq=i))
    assert 'stream_frozen' in [e['type'] for e in a.drain()]
    b = StreamAgent(P, {'clock': clk})
    black = fr(synth.Truth(mode='black'))
    for i in range(12):
        clk.t = i * 0.25
        b.run(Frame(img=black.img, t=clk.t, seq=i))
    assert 'stream_frozen' not in [e['type'] for e in b.drain()]


def test_decoder_count_wins_when_saint_link_is_there():
    class Fake:
        n = 0

        def stats(self):
            return {'state': 'streaming', 'inbound': {'framesDecoded': self.n, 'fps': 60}}
    src, clk = Fake(), SimClock()
    a = StreamAgent(P, {'source': src, 'clock': clk})
    for i in range(12):
        clk.t = i * 0.25
        src.n += 0 if i > 3 else 15         # decoder stops after i=3, while frames keep 'changing'
        a.run(fr(synth.Truth(pan=(i * 30, 0)), t=clk.t, seq=i))
    assert 'stream_frozen' in [e['type'] for e in a.drain()]


# ---- objects (decode only; no model shipped) ------------------------------------------

def test_yolo_decode_and_own_car():
    out = np.zeros((1, 84, 3), np.float32)
    out[0, :4, 0] = [320, 300, 60, 300]; out[0, 4 + 0, 0] = 0.9         # person, tall, centre
    out[0, :4, 1] = [320, 600, 500, 120]; out[0, 4 + 2, 1] = 0.8        # wide car across the bottom: our own
    out[0, :4, 2] = [100, 300, 80, 50]; out[0, 4 + 56, 2] = 0.9         # a chair: ignored
    d = annotate(decode_yolov8(out))
    kinds = {x['kind']: x for x in d}
    assert set(kinds) == {'person', 'car'}
    assert kinds['person']['near'] and abs(kinds['person']['bearing']) < 2
    assert kinds['car']['own_vehicle']


def test_near_empty_health_bar_is_a_misread_not_zero_health():
    from saint_sense.agents.vitals import VitalsAgent
    a = VitalsAgent(P)
    out = None
    for i in range(6):
        out = a.run(fr(synth.Truth(health=0.01), t=i * 0.1, seq=i))
    ev = a.drain()
    assert out['health'] is None or out['health'] > 0.02
    assert not [e for e in ev if e['type'] == 'low_health']
