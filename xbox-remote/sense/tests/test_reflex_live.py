"""Real-time end to end: frames -> Saint Sense agents (threads) -> reflex engine -> HTTP -> a stand-in Saint Link.

Measures the wall-clock time from the first frame that shows a hit to the moment the
"take cover" input arrives at Saint Link, and from the first death-screen frame to the
pad being let go. Both with the engine inside Saint Sense (WorldSenses) and outside it
over HTTP (/sense/wait). The console itself is not in this loop.
"""

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import cv2
import pytest

from saint_reflex.engine import Engine, HttpSenses, WorldSenses, load_controls
from saint_reflex.pad import SaintLinkPad
from saint_sense import agents as agentmod
from saint_sense import synth
from saint_sense.core import Frame, Profile
from saint_sense.runner import Runner
from saint_sense.server import serve_in_background
from saint_sense.sources import Source
from saint_sense.world import World

P = Profile.load('synthetic')
HIT_AT, DEAD_AT, END = 1.5, 3.0, 4.6


class FakeLink:
    """Records every /saint/input with the time it arrived."""

    def __init__(self):
        self.got = []
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *a):
                pass

            def do_POST(self):  # noqa: N802
                body = json.loads(self.rfile.read(int(self.headers['Content-Length'])) or b'{}')
                outer.got.append((time.time(), self.path, body))
                out = b'{"ok":true}'
                self.send_response(200)
                self.send_header('Content-Type', 'application/json')
                self.send_header('Content-Length', str(len(out)))
                self.end_headers()
                self.wfile.write(out)

        self.srv = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()


class Scripted(Source):
    """Live synthetic game at ~20 fps: on foot walking a route, hit at HIT_AT, dead at DEAD_AT."""
    name = 'scripted'

    def __init__(self):
        self.t0 = time.time()
        self.seq = 0
        self.first = {}
        self.cache = {}

    def read(self):
        time.sleep(0.05)
        el = time.time() - self.t0
        if el > END:
            self.ended = True
            return None
        hit, dead = el >= HIT_AT, el >= DEAD_AT
        key = (hit, dead, int(el * 20) % 8)
        if key not in self.cache:
            t = synth.Truth(health=0.55 if hit else 0.8, vignette=0.8 if hit and not dead else 0.0, route=0.0,
                            blips=[('enemy', 80.0, 0.5)], pan=((key[2]) * 25, 0),
                            mode='greyscale' if dead else 'gameplay', center='WASTED' if dead else '', hud=not dead)
            self.cache[key] = cv2.resize(synth.render(t, P), (960, 540), interpolation=cv2.INTER_AREA)
        now = time.time()
        if hit:
            self.first.setdefault('hit', now)
        if dead:
            self.first.setdefault('dead', now)
        self.seq += 1
        return Frame(img=self.cache[key], t=now, seq=self.seq, source=self.name)


def run_live(http: bool):
    link = FakeLink()
    world = World()
    src = Scripted()
    runner = Runner(src, agentmod.build(P, ocr='none'), world).start()
    srv = None
    if http:
        srv = serve_in_background(world, runner, '127.0.0.1', 0)
        senses = HttpSenses('http://127.0.0.1:%d' % srv.server_address[1])
    else:
        senses = WorldSenses(world)
    eng = Engine(senses, controls=load_controls('gta6'), live_pad=SaintLinkPad('http://127.0.0.1:%d' % link.port), armed=True)
    eng.set_goal(combat='never')
    eng.start()
    time.sleep(END + 0.6)
    eng.stop()
    runner.stop()
    if srv:
        srv.shutdown()
    cover = next((t for t, p, b in link.got if t >= src.first['hit'] and b.get('set', {}).get('RightShoulder') == 1.0), None)
    held, let_go = {}, None
    for t, p, b in link.got:
        for k, v in b.get('set', {}).items():
            if v:
                held[k] = v
            else:
                held.pop(k, None)
        if t >= src.first['dead'] and not held and let_go is None:
            let_go = t
    return {
        'hit_to_cover_ms': None if cover is None else round((cover - src.first['hit']) * 1000),
        'death_to_hands_off_ms': None if let_go is None else round((let_go - src.first['dead']) * 1000),
        'calls': len(link.got), 'engine': eng.summary(),
    }


@pytest.mark.parametrize('http', [False, True], ids=['in-process', 'over-http'])
def test_live_reaction_times(http):
    r = run_live(http)
    print('\n%s: hit -> cover %s ms, death -> hands off %s ms, %d link calls, decision %s ms' % (
        'http' if http else 'in-process', r['hit_to_cover_ms'], r['death_to_hands_off_ms'], r['calls'], r['engine']['step_ms']))
    assert r['hit_to_cover_ms'] is not None and r['hit_to_cover_ms'] < 400
    # the scene agent waits 0.25 s before calling a mode change (a dark frame in a tunnel is not a death)
    assert r['death_to_hands_off_ms'] is not None and r['death_to_hands_off_ms'] < 700
    assert r['engine']['pad_errors'] == 0
    assert r['calls'] > 3
