"""The reflex engine: senses in, pad out, as fast as events arrive.

Loop: wait for the next Saint Sense event (or 1/30 s, whichever is first), hand new
events to every reflex, collect every reflex's claims, give each pad channel to the
highest priority claim, send only what changed. An event is acted on the moment it
lands; there is no fixed polling delay in the way.

Senses come from the World in the same process (fastest) or from Saint Sense's HTTP
API (/sense/wait). Commands go to Saint Link, or nowhere while disarmed (dry run:
every decision is still made and logged, so it can be watched safely).
"""

from __future__ import annotations

import http.client
import json
import json as _json  # noqa: F811
import os
import threading
import time
from collections import deque
from urllib.parse import urlparse

from . import reflexes as rx
from .pad import AXES, DryRunPad, Pad

HERE = os.path.dirname(os.path.abspath(__file__))

DEFAULT_GOAL = {
    'follow_route': True,     # steer along the GPS route / compass waypoint
    'combat': 'defend',       # never | defend (fire only after being hit) | auto
    'evade': True,            # run from the police when wanted
    'auto_prompts': True,     # answer prompts on the allow list
    'allow_exit': False,      # may press "exit vehicle" prompts
    'allow_reconnect': True,  # ask Saint Link to reconnect after a long freeze
    'speed': 1.0,             # 0..1 throttle / walk scale
    'paused': False,          # true: hands off everything (only overrides still go through)
}


def load_controls(name_or_path: str = 'gta6') -> dict:
    path = name_or_path if os.path.exists(name_or_path) else os.path.join(HERE, 'controls', name_or_path + '.json')
    with open(path, encoding='utf-8') as f:
        return json.load(f)


# ---- senses -----------------------------------------------------------------------------

class WorldSenses:
    """Saint Sense's World in this same process: events reach the reflexes with no network hop."""

    def __init__(self, world):
        self.world = world
        self.seq = world.seq

    def poll(self, timeout: float):
        ev = self.world.wait(self.seq, 0, None, timeout)
        if ev:
            self.seq = ev[-1]['seq']
        return ev, self.world.summary()


class HttpSenses:
    """Saint Sense over HTTP: one long-poll per step returns the new events and the summary together."""

    def __init__(self, base: str = 'http://127.0.0.1:8792', timeout: float = 2.0):
        u = urlparse(base)
        self.host, self.port, self.timeout = u.hostname or '127.0.0.1', u.port or 80, timeout
        self.seq = -1
        self.conn: http.client.HTTPConnection | None = None

    def poll(self, timeout: float):
        path = '/sense/wait?since=%d&min=0&timeout=%.3f' % (self.seq, timeout)
        try:
            if self.conn is None:
                self.conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout + timeout)
            self.conn.request('GET', path)
            r = self.conn.getresponse()
            body = _json.loads(r.read())
        except Exception:
            if self.conn:
                self.conn.close()
            self.conn = None
            raise
        self.seq = body.get('last', self.seq)
        return body.get('events', []), body.get('state', {})


# ---- engine ------------------------------------------------------------------------------

class Engine:
    def __init__(self, senses, controls: dict | None = None, live_pad: Pad | None = None, reflex_set=None,
                 clock=time.time, armed: bool = False, tick_hz: float = 30.0, stale_after_s: float = 0.6):
        self.senses = senses
        self.controls = controls or load_controls()
        self.live_pad = live_pad
        self.dry_pad = DryRunPad(clock)
        self.reflexes = reflex_set or rx.default_set()
        self.by_name = {r.name: r for r in self.reflexes}
        self.clock = clock
        self.armed = bool(armed and live_pad is not None)
        self.tick = 1.0 / tick_hz
        self.stale_after_s = stale_after_s
        self.goal = dict(DEFAULT_GOAL)
        self.mem: dict = {'vehicle': False, 'dead': False, 'deaths': 0, '_events': []}
        self.state: dict = {}
        self.last_good = clock()
        self.owners: dict[str, dict] = {}
        self.log: deque = deque(maxlen=500)
        self.log_seq = 0
        self.latency: dict[str, deque] = {}
        self.steps = 0
        self.step_ms = deque(maxlen=200)
        self.lock = threading.RLock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_error = ''

    @property
    def pad(self) -> Pad:
        return self.live_pad if self.armed and self.live_pad else self.dry_pad

    # ---- control from Claude / the API -------------------------------------------------

    def set_goal(self, **kw) -> dict:
        with self.lock:
            for k, v in kw.items():
                if k == 'vehicle':
                    self.mem['vehicle'] = bool(v)
                elif k in DEFAULT_GOAL or k == 'compass_half_deg':
                    self.goal[k] = v
                else:
                    raise KeyError('unknown goal %r; use %s or vehicle' % (k, ', '.join(DEFAULT_GOAL)))
            self._note('goal', {'set': kw})
            return dict(self.goal)

    def arm(self, on: bool) -> bool:
        with self.lock:
            if on and self.live_pad is None:
                raise RuntimeError('no Saint Link pad: start with --link to be able to arm')
            if self.armed and not on and self.live_pad:
                self.live_pad.release_all('disarmed')
            self.armed = bool(on)
            self.dry_pad.state = {}
            self._note('armed' if on else 'disarmed', {})
            return self.armed

    def override(self, hold: dict | None = None, press: str | None = None, secs: float = 0.5, release: bool = False):
        """Claude's direct hand on the pad, through the same arbitration (so it never fights the reflexes)."""
        o = self.by_name['override']
        ctx = self._ctx()
        with self.lock:
            if release:
                o.cancel()
            if press:
                o.tap(ctx, press, 'claude: press %s' % press, 0.1)
            for ch, v in (hold or {}).items():
                o.hold(ctx, ch, tuple(v) if isinstance(v, (list, tuple)) else float(v), float(secs), 'claude: hold %s' % ch)
            self._apply(ctx, [])

    # ---- the loop ----------------------------------------------------------------------

    def start(self):
        self._thread = threading.Thread(target=self._loop, name='reflex', daemon=True)
        self._thread.start()
        return self

    def stop(self):
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=2)
        try:
            self.pad.release_all('stopped')
        finally:
            if self.live_pad:
                self.live_pad.close()

    def _loop(self):
        while not self._stop.is_set():
            try:
                events, state = self.senses.poll(self.tick)
            except Exception as e:  # noqa: BLE001 - senses down: keep looping, the stream guard lets go of the pad
                events, state = [], None
                self.last_error = 'senses: %s' % e
                self._stop.wait(0.1)
            self.step(events, state)

    def _ctx(self) -> Ctx:
        return rx.Ctx(now=self.clock(), s=self.state, goal=self.goal, mem=self.mem, controls=self.controls, armed=self.armed)

    def step(self, events: list, state: dict | None):
        """One decision: new events in, pad state out. Also called directly by the simulator and tests."""
        t0 = time.perf_counter()
        with self.lock:
            now = self.clock()
            if state is not None:
                self.state = state
                self.last_good = now
            self.mem['senses_stale'] = now - self.last_good > self.stale_after_s
            ctx = self._ctx()
            for e in events:
                e['_rt'] = now
            self.mem['_events'] = (self.mem['_events'] + list(events))[-60:]
            for e in events:
                for r in self.reflexes:
                    try:
                        r.on_event(e, ctx)
                    except Exception as ex:  # noqa: BLE001 - one bad reflex never stops the rest
                        self.last_error = '%s.on_event: %s' % (r.name, ex)
            changes = self._apply(ctx, events)
            for req, why in ctx.requests:
                if req == 'reconnect':
                    ok = self.armed and self.live_pad is not None and self.live_pad.reconnect()
                    self._note('reconnect', {'why': why, 'sent': ok})
            self.steps += 1
        self.step_ms.append((time.perf_counter() - t0) * 1000)
        return changes

    def _apply(self, ctx, events) -> dict:
        claims: list[rx.Claim] = []
        for r in self.reflexes:
            try:
                claims += r.decide(ctx)
            except Exception as ex:  # noqa: BLE001
                self.last_error = '%s.decide: %s' % (r.name, ex)
        if self.goal.get('paused'):
            claims.append(rx.Claim('*', None, rx.OVERRIDE - 1, 'engine', 'paused'))
        desired, owners = self.arbitrate(claims, ctx)
        changes = self.pad.apply(desired, {k: o['by'] for k, o in owners.items()})
        self._track_owners(owners, ctx.now)
        if changes and events:
            sent = self.clock()
            for e in events:
                if e.get('priority', 0) >= 1 and e.get('frame_t'):
                    self.latency.setdefault(e['type'], deque(maxlen=50)).append(round((sent - e['frame_t']) * 1000, 1))
        return changes

    def resolve(self, channel: str, ctx) -> list[str]:
        if channel == 'move':
            return ['LeftThumbXAxis', 'LeftThumbYAxis']
        if channel == 'look':
            return ['RightThumbXAxis', 'RightThumbYAxis']
        table = self.controls.get('driving' if ctx.driving else 'on_foot', {})
        name = table.get(channel) or self.controls.get('on_foot', {}).get(channel) or self.controls.get('driving', {}).get(channel)
        if name:
            return [name]
        return [channel]          # already a pad input name

    def arbitrate(self, claims: list, ctx) -> tuple[dict, dict]:
        """Each pad input goes to the highest priority claim on it. A '*' claim blanks everything below it."""
        claims = sorted(claims, key=lambda c: -c.prio)
        floor = max([c.prio for c in claims if c.channel == '*'] or [-1])
        never = set(self.controls.get('never', []))
        desired, owners = {}, {}
        blank = next((c for c in claims if c.channel == '*'), None)
        for c in claims:
            if c.channel == '*' or c.prio < floor:
                continue
            names = self.resolve(c.channel, ctx)
            if any(n in owners for n in names):
                continue
            if c.by != 'override' and any(n in never for n in names):
                continue
            vals = c.value if isinstance(c.value, (tuple, list)) else (c.value,)
            for n, v in zip(names, vals):
                desired[n] = float(v)
                owners[n] = {'by': c.by, 'why': c.why, 'prio': c.prio}
        if blank is not None:
            owners['*'] = {'by': blank.by, 'why': blank.why, 'prio': blank.prio}
        return desired, owners

    def _track_owners(self, owners: dict, now: float):
        for k in set(owners) | set(self.owners):
            a, b = self.owners.get(k), owners.get(k)
            if (a or {}).get('by') != (b or {}).get('by') or (a or {}).get('why') != (b or {}).get('why'):
                self._note('channel', {'input': k, 'by': (b or {}).get('by'), 'why': (b or {}).get('why')}, now)
        self.owners = owners

    def _note(self, kind: str, data: dict, now: float | None = None):
        self.log_seq += 1
        self.log.append({'seq': self.log_seq, 't': round(now if now is not None else self.clock(), 3), 'kind': kind, **data})

    # ---- reading -------------------------------------------------------------------------

    def summary(self) -> dict:
        with self.lock:
            lat = {k: {'n': len(v), 'median_ms': sorted(v)[len(v) // 2], 'max_ms': max(v)} for k, v in self.latency.items() if v}
            sm = sorted(self.step_ms)
            pad = self.pad
            return {
                'armed': self.armed, 'pad': getattr(pad, 'kind', 'pad'), 'goal': dict(self.goal),
                'mem': {k: v for k, v in self.mem.items() if not k.startswith('_')},
                'channels': dict(self.owners),
                'held': dict(pad.state),
                'reflexes': {r.name: {'prio': r.prio, 'fired': r.fired, 'active': any(o['by'] == r.name for o in self.owners.values())} for r in self.reflexes},
                'reaction_ms': lat,
                'step_ms': {'median': round(sm[len(sm) // 2], 2), 'p95': round(sm[int(len(sm) * 0.95)], 2)} if sm else {},
                'steps': self.steps, 'pad_calls': pad.calls, 'pad_errors': pad.errors, 'pad_error': pad.last_error,
                'last_error': self.last_error,
                'prompts': self.by_name['prompt'].log[-5:] if 'prompt' in self.by_name else [],
            }

    def events_since(self, seq: int = 0) -> list[dict]:
        with self.lock:
            return [e for e in self.log if e['seq'] > seq]


Ctx = rx.Ctx
__all__ = ['Engine', 'WorldSenses', 'HttpSenses', 'load_controls', 'DEFAULT_GOAL', 'AXES']
