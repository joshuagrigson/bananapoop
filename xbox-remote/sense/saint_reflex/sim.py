"""Closed-loop simulator: a toy game that reacts to the pad, seen through the real Saint Sense agents.

The synthetic renderer draws the HUD from a game state; the agents read the frames
exactly as they read the console; the reflexes decide; the pad state they produce
moves the game (steering turns the car, the right stick turns the camera, braking
slows down). So this checks the whole loop: does Saint actually stay on the route,
turn to face a shooter, brake, let go during a cutscene.

Time is simulated (frames at `fps`), so results are the same on any machine. The
engine's own compute time per decision is measured on the real clock.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass, field

import cv2

from saint_sense import agents as agentmod
from saint_sense import synth
from saint_sense.core import Frame, Profile, SimClock
from saint_sense.runner import Runner
from saint_sense.world import World

from .engine import Engine, load_controls

# (start, end, what happens) in sim seconds. Expectations are checked in tests/test_reflex_sim.py.
SCRIPT = [
    (0.0, 10.0, 'drive a winding road following the GPS route'),
    (8.5, 9.1, 'something rushes at the windscreen (looming)'),
    (10.0, 14.0, 'wanted 2, police blip ahead'),
    (14.0, 15.0, 'Claude: out of the car (goal vehicle=false)'),
    (15.0, 20.0, 'on foot, two enemies off to the right'),
    (16.5, 17.0, 'shot: health 0.8 -> 0.6'),
    (20.0, 23.0, 'low health'),
    (23.0, 26.0, 'WASTED'),
    (26.0, 27.5, 'loading (black)'),
    (27.5, 29.5, 'cutscene'),
    (29.5, 40.0, 'back in play on foot, route 60 deg to the left'),
    (32.0, 34.5, 'stream freezes'),
]


@dataclass
class Game:
    t: float = 0.0
    vehicle: bool = True
    route: float = 40.0            # route bearing relative to where the camera/car points
    speed: float = 8.0             # m/s
    yaw: float = 0.0               # total camera turn, for the scrolling background
    travel: float = 0.0
    enemies: list = field(default_factory=list)   # [bearing, dist]
    health: float = 0.8
    log: list = field(default_factory=list)

    def curve(self) -> float:
        """How fast the road bends (deg/s at 20 m/s)."""
        return 30.0 * math.sin(self.t * 0.6)

    def advance(self, pad: dict, dt: float):
        lx = pad.get('LeftThumbXAxis', 0.0)
        ly = pad.get('LeftThumbYAxis', 0.0)
        rxs = pad.get('RightThumbXAxis', 0.0)
        if self.vehicle:
            thr, brk = pad.get('RightTrigger', 0.0), pad.get('LeftTrigger', 0.0)
            self.speed = max(0.0, min(30.0, self.speed + (thr * 12 - brk * 25 - 2) * dt))
            yaw_rate = lx * 70.0 * min(1.0, self.speed / 6.0)
            self.route += (-yaw_rate + self.curve() * self.speed / 20.0) * dt
            for e in self.enemies:
                e[0] -= yaw_rate * dt
            self.yaw += yaw_rate * dt
            self.travel += self.speed * dt
        else:
            cam = rxs * 160.0
            self.route -= cam * dt
            for e in self.enemies:
                e[0] -= cam * dt
            self.yaw += cam * dt
            self.travel += max(0.0, -ly) * 4.0 * dt
        self.route = ((self.route + 180) % 360) - 180
        for e in self.enemies:
            e[0] = ((e[0] + 180) % 360) - 180


def run(seconds: float = 40.0, fps: float = 15.0, ocr: str = 'none', reflexes: bool = True, verbose: bool = False) -> dict:
    prof = Profile.load('synthetic')
    clock = SimClock(1000.0)
    world = World(clock=clock)
    runner = Runner(None, agentmod.build(prof, ocr=ocr, clock=clock), world)
    engine = Engine(senses=None, controls=load_controls('gta6'), clock=clock)
    if not reflexes:
        engine.reflexes = [r for r in engine.reflexes if r.name in ('stream_guard', 'scene_guard')]
        engine.by_name = {r.name: r for r in engine.reflexes}
    engine.set_goal(vehicle=True)
    g = Game()
    seq = 0
    last_img = None
    trace = []
    dt = 1.0 / fps
    zoom = 1.0
    for i in range(int(seconds * fps)):
        s = i * dt
        g.t = s
        clock.t = 1000.0 + s
        # --- the script moves the world ------------------------------------------------
        if 10.0 <= s < 14.0 and not g.enemies:
            g.enemies = [[15.0, 0.45]]
        if 14.0 <= s < 14.0 + dt:
            g.enemies = []
            g.vehicle = False
            g.speed = 0.0
            engine.set_goal(vehicle=False)
        if 15.0 <= s < 15.0 + dt:
            g.enemies = [[70.0, 0.5], [95.0, 0.7]]
            g.route = 10.0
        if 16.5 <= s < 16.5 + dt:
            g.health = 0.6
        if 20.0 <= s < 20.0 + dt:
            g.health = 0.15
        if 23.0 <= s < 23.0 + dt:
            g.enemies = []
        if 29.5 <= s < 29.5 + dt:
            g.health, g.route = 1.0, -60.0
        zoom = (1.0 + max(0.0, min(1.0, (s - 8.5) / 0.6)) * 0.9) if 8.5 <= s < 9.1 else 1.0
        mode, center, hud = 'gameplay', '', True
        if 23.0 <= s < 26.0:
            mode, center, hud = 'greyscale', 'WASTED', False
        elif 26.0 <= s < 27.5:
            mode = 'black'
        elif 27.5 <= s < 29.5:
            mode = 'cutscene'
        truth = synth.Truth(
            health=g.health, armor=0.0 if s >= 15 else 0.5, health_low_color=g.health < 0.25,
            wanted=2 if 10.0 <= s < 14.0 else 0, route=g.route if hud else None,
            blips=[('enemy', round(b, 1), d) for b, d in g.enemies], hud=hud, mode=mode, center=center,
            vignette=0.6 if 16.5 <= s < 17.0 else 0.0, zoom=zoom,
            pan=(int(g.yaw * 4), int(-g.travel * 1.5)),
            help='Press Y to enter the vehicle' if 36.0 <= s < 38.0 else '')
        frozen = 32.0 <= s < 34.5 and last_img is not None
        img = last_img if frozen else cv2.resize(synth.render(truth, prof), (960, 540), interpolation=cv2.INTER_AREA)
        last_img = img
        runner.step(Frame(img=img, t=clock.t, seq=i))
        events = world.since(seq)
        if events:
            seq = events[-1]['seq']
        engine.step([dict(e) for e in events], world.summary())
        pad = dict(engine.pad.state)
        g.advance(pad, dt)
        trace.append({'s': round(s, 3), 'route': round(g.route, 1), 'speed': round(g.speed, 1),
                      'enemy': round(g.enemies[0][0], 1) if g.enemies else None, 'pad': pad,
                      'owners': {k: v['by'] for k, v in engine.owners.items()}})
        if verbose:
            for e in events:
                if e['priority'] >= 1:
                    print('%5.1fs  sense   %-14s' % (s, e['type']))
            for n in engine.events_since(getattr(run, '_logseq', 0)):
                if n['kind'] == 'channel':
                    print('%5.1fs  reflex  %-16s -> %-12s %s' % (s, n['input'], n['by'], n['why'] or ''))
            run._logseq = engine.log_seq
    return {'trace': trace, 'log': list(engine.log), 'summary': engine.summary(), 'game': g}


def first_owner(result: dict, by: str, after: float, inputs: set | None = None) -> float | None:
    """First sim time (>= after) that reflex `by` owned one of `inputs` (or any input)."""
    for row in result['trace']:
        if row['s'] < after:
            continue
        for k, v in row['owners'].items():
            if v == by and (inputs is None or k in inputs):
                return row['s']
    return None


def report(result: dict) -> dict:
    tr = result['trace']

    def mean_abs(key, a, b):
        xs = [abs(r[key]) for r in tr if a <= r['s'] < b and r[key] is not None]
        return round(sum(xs) / len(xs), 1) if xs else None

    def owned(by, a, b):
        return any(v == by for r in tr if a <= r['s'] < b for v in r['owners'].values())

    stimuli = [
        ('collision brake after looming', 8.5, 'collision_brake', None),
        ('wanted evade after wanted 2', 10.0, 'wanted_evade', None),
        ('aim at enemies on foot', 15.0, 'combat', None),
        ('flinch after being shot', 16.5, 'flinch', None),
        ('retreat on low health', 20.0, 'low_health', None),
        ('hands off at death', 23.0, 'scene_guard', {'*'}),
        ('hands off on frozen stream', 32.0, 'stream_guard', {'*'}),
    ]
    reaction = {}
    for name, t0, by, inputs in stimuli:
        t = first_owner(result, by, t0, inputs)
        reaction[name] = None if t is None else round(t - t0, 2)
    out = {
        'reaction_s': reaction,
        'route_error_deg': {'driving 2-8 s': mean_abs('route', 2, 8), 'on foot 35-40 s': mean_abs('route', 35, 40)},
        'enemy_bearing_deg': {'15.0 s': next((r['enemy'] for r in tr if r['s'] >= 15.0 and r['enemy'] is not None), None),
                              '16.4 s': next((r['enemy'] for r in tr if r['s'] >= 16.4 and r['enemy'] is not None), None)},
        'fired_at_enemy': any(r['pad'].get('RightTrigger') for r in tr if 15.0 <= r['s'] < 20.0),
        'input_while_dead_or_cutscene': any(r['pad'] for r in tr if 23.2 <= r['s'] < 29.5),
        'input_while_frozen': any(r['pad'] for r in tr if 32.6 <= r['s'] < 34.5),
        'swerved_from_police': owned('wanted_evade', 10, 14) and any(r['owners'].get('LeftThumbXAxis') == 'wanted_evade' for r in tr if 10.0 <= r['s'] < 14.0),
        'step_ms': result['summary']['step_ms'],
        'deaths_seen': result['summary']['mem'].get('deaths'),
    }
    return out


if __name__ == '__main__':  # pragma: no cover
    import json
    t0 = time.time()
    r = run(verbose=True)
    print(json.dumps(report(r), indent=1))
    print('wall %.1f s' % (time.time() - t0))
