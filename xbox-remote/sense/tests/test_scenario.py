"""The scripted half-minute (synth.SCENARIO) through every agent together, then the live server.

Checks what Saint would get: the right events, in order, fast enough to act on,
and nothing invented in between.
"""

import json
import threading
import time
import urllib.request

import cv2
import pytest

from saint_sense import agents as agentmod
from saint_sense import ocr as ocrmod
from saint_sense import synth
from saint_sense.core import Frame, Profile, SimClock
from saint_sense.runner import Runner
from saint_sense.server import serve_in_background
from saint_sense.sources import SynthSource
from saint_sense.world import World

P = Profile.load('synthetic')
FPS = 10


def run_scenario(ocr):
    clock = SimClock()
    world = World(clock=clock)
    runner = Runner(None, agentmod.build(P, ocr=ocr, clock=clock), world)
    last = None
    for i in range(int(30 * FPS)):
        s = i / FPS
        img = last if synth.frozen_at(synth.SCENARIO, s) and last is not None else synth.render(synth.truth_at(synth.SCENARIO, s), P)
        last = img
        clock.t = 1000.0 + s
        runner.step(Frame(img=cv2.resize(img, (960, 540), interpolation=cv2.INTER_AREA), t=clock.t, seq=i))
    ev = [dict(e, s=round(e['frame_t'] - 1000.0, 2)) for e in world.since(0)]
    return ev, world


def first(ev, type_, after=0.0, **match):
    for e in ev:
        if e['type'] == type_ and e['s'] >= after and all(e.get(k) == v for k, v in match.items()):
            return e['s']
    return None


@pytest.fixture(scope='module', params=['none'] + (['tesseract'] if ocrmod.make('tesseract').name == 'tesseract' else []))
def scenario(request):
    return request.param, *run_scenario(request.param)


def test_events_arrive_in_time(scenario):
    ocr, ev, world = scenario
    latency = {
        'hurt_flash': (4.0, first(ev, 'hurt_flash', 3.5), 0.2),
        'enemies_near': (4.0, first(ev, 'enemies_near'), 0.3),
        'damage': (4.0, first(ev, 'damage', 3.5), 1.0),
        'wanted 2': (6.0, first(ev, 'wanted_up', level=2), 0.5),
        'wanted 3': (10.0, first(ev, 'wanted_up', level=3), 0.5),
        'low_health': (10.0, first(ev, 'low_health'), 0.5),
        'second damage': (10.0, first(ev, 'damage', 9.5), 1.0),
        'death': (12.0, first(ev, 'death'), 0.6),
        'loading': (15.0, first(ev, 'loading'), 2.0),
        'cutscene': (17.0, first(ev, 'mode', mode='cutscene'), 0.6),
        'back to play': (22.0, first(ev, 'mode', 21.0, mode='gameplay'), 0.6),
        'stream frozen': (26.0, first(ev, 'stream_frozen', 20.0), 2.0),
    }
    if ocr == 'tesseract':
        latency['prompt'] = (1.0, first(ev, 'prompt'), 0.6)
        latency['mission passed'] = (22.0, first(ev, 'mission_passed'), 0.6)
        latency['subtitle'] = (17.0, first(ev, 'subtitle'), 0.8)
    late = {k: (t0, got) for k, (t0, got, budget) in latency.items() if got is None or not (t0 <= got <= t0 + budget)}
    assert not late, late


def test_nothing_invented(scenario):
    ocr, ev, world = scenario
    dmg = [e['s'] for e in ev if e['type'] == 'damage']
    assert all(4.0 <= s <= 5.2 or 10.0 <= s <= 11.2 for s in dmg), dmg
    assert len([e for e in ev if e['type'] == 'death']) == 1
    assert not [e for e in ev if e['type'] == 'stream_frozen' and not 26 <= e['s'] <= 28.5]
    assert not [e for e in ev if e['type'] in ('gunfire', 'explosion', 'siren', 'looming', 'busted', 'mission_failed')]
    if ocr == 'tesseract':
        subs = [e for e in ev if e['type'] == 'subtitle']
        assert len(subs) == 1, subs             # one line, announced once despite OCR jitter


def test_final_state(scenario):
    ocr, ev, world = scenario
    s = world.summary()
    assert s['mode'] == 'gameplay' and s['hud'] is True
    assert abs(s['health'] - 1.0) < 0.05 and s['armor'] < 0.05
    assert s['wanted'] == 0
    assert s['route']['kind'] == 'gps' and abs(s['route']['bearing'] + 60) < 12
    assert set(s['ages_ms']) >= {'scene', 'vitals', 'wanted', 'minimap', 'motion', 'text', 'stream'}


def test_live_server_wait_and_state():
    """Real threads and real time: the synthetic source at 15 fps, the HTTP API, a blocking wait."""
    src = SynthSource(fps=15, loop=False)
    world = World()
    runner = Runner(src, agentmod.build(P, source=src, ocr='none'), world).start()
    srv = serve_in_background(world, runner, port=0)
    port = srv.server_address[1]
    base = 'http://127.0.0.1:%d' % port
    try:
        t0 = time.time()
        with urllib.request.urlopen(base + '/sense/wait?since=0&types=wanted_up&timeout=12', timeout=15) as r:
            got = json.loads(r.read())
        waited = time.time() - t0
        assert got['events'] and got['events'][0]['type'] == 'wanted_up'
        assert 5.5 <= waited <= 7.5, waited          # wanted appears at 6 s in the script
        with urllib.request.urlopen(base + '/sense/state', timeout=5) as r:
            st = json.loads(r.read())
        assert st['wanted'] == 2 and st['mode'] == 'gameplay' and 'threat' in st
        assert any('wanted' in x for x in st['threat']['reasons'])
        with urllib.request.urlopen(base + '/sense/agents', timeout=5) as r:
            ag = json.loads(r.read())
        assert not ag['errors'] and all(a['age_ms'] < 1500 for a in ag['agents'].values()), ag
        with urllib.request.urlopen(base + '/sense/frame', timeout=5) as r:
            assert r.headers['Content-Type'] == 'image/jpeg' and len(r.read()) > 10000
    finally:
        srv.shutdown()
        runner.stop()
