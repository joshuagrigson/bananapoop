"""The controller side: turns a desired pad state into the fewest Saint Link calls.

The engine says what the whole pad should look like right now (sticks, triggers,
held buttons). The pad sends only what changed, in one request, on a kept-alive
connection, from its own thread, so a slow call never holds up the next decision.
If calls back up, newer wishes overwrite older ones (latest wins, nothing queues).
"""

from __future__ import annotations

import http.client
import json
import threading
import time
from urllib.parse import urlparse

AXES = ('LeftThumbXAxis', 'LeftThumbYAxis', 'RightThumbXAxis', 'RightThumbYAxis')
STEP = 0.05          # analogue values are rounded to this, so jitter doesn't flood the link


def quantize(name: str, v: float) -> float:
    lo = -1.0 if name in AXES else 0.0
    v = max(lo, min(1.0, float(v)))
    return round(round(v / STEP) * STEP, 2)


def diff(current: dict, desired: dict) -> dict:
    """Inputs to send so the pad goes from `current` to `desired` (anything missing in desired goes to 0)."""
    out = {}
    for k in set(current) | set(desired):
        want = quantize(k, desired.get(k, 0.0))
        if current.get(k, 0.0) != want:
            out[k] = want
    return out


class Pad:
    """Base: keeps the pad state and a log of what was sent. Sends nothing."""

    def __init__(self, clock=time.time):
        self.clock = clock
        self.state: dict[str, float] = {}
        self.sent: list[dict] = []            # recent sends, for /reflex/state and tests
        self.calls = 0
        self.errors = 0
        self.last_error = ''

    def apply(self, desired: dict, why: dict | None = None) -> dict:
        changes = diff(self.state, desired)
        if not changes:
            return {}
        for k, v in changes.items():
            if v == 0:
                self.state.pop(k, None)
            else:
                self.state[k] = v
        rec = {'t': round(self.clock(), 3), 'set': changes, 'why': why or {}}
        self.sent.append(rec)
        del self.sent[:-200]
        self._send(changes)
        return changes

    def release_all(self, why: str = 'release'):
        return self.apply({}, {'*': why})

    def reconnect(self) -> bool:
        return False

    def _send(self, changes: dict):
        pass

    def close(self):
        pass


class DryRunPad(Pad):
    """Disarmed: everything is decided and logged exactly as if armed, but nothing reaches the console."""
    kind = 'dry-run'


class SaintLinkPad(Pad):
    """Sends to Saint Link's control API (POST /saint/input, or /saint/set per input on older builds)."""
    kind = 'saint-link'

    def __init__(self, base: str = 'http://127.0.0.1:8790', timeout: float = 1.0, clock=time.time):
        super().__init__(clock)
        u = urlparse(base)
        self.host, self.port = u.hostname or '127.0.0.1', u.port or 80
        self.timeout = timeout
        self.batch = True
        self._mail: dict = {}
        self._cv = threading.Condition()
        self._conn: http.client.HTTPConnection | None = None
        self.ms_last = 0.0
        self._stop = False
        self._t = threading.Thread(target=self._worker, name='pad', daemon=True)
        self._t.start()

    def _send(self, changes: dict):
        with self._cv:
            self._mail.update(changes)          # latest wins
            self._cv.notify()

    def _post(self, path: str, body: dict):
        for attempt in (0, 1):
            try:
                if self._conn is None:
                    self._conn = http.client.HTTPConnection(self.host, self.port, timeout=self.timeout)
                data = json.dumps(body).encode()
                self._conn.request('POST', path, data, {'Content-Type': 'application/json', 'Connection': 'keep-alive'})
                r = self._conn.getresponse()
                payload = r.read()
                return r.status, payload
            except (OSError, http.client.HTTPException):
                if self._conn:
                    self._conn.close()
                self._conn = None
                if attempt:
                    raise
        return 0, b''

    def _deliver(self, changes: dict):
        t0 = time.perf_counter()
        if self.batch:
            status, payload = self._post('/saint/input', {'set': changes})
            if status == 404:
                self.batch = False          # Saint Link built before /saint/input: one call per input
            elif status >= 400:
                raise RuntimeError('/saint/input %d %s' % (status, payload[:200].decode(errors='replace')))
        if not self.batch:
            for k, v in changes.items():
                status, payload = self._post('/saint/set', {'name': k, 'value': v})
                if status >= 400:
                    raise RuntimeError('/saint/set %d %s' % (status, payload[:200].decode(errors='replace')))
        self.calls += 1
        self.ms_last = (time.perf_counter() - t0) * 1000

    def _worker(self):
        while True:
            with self._cv:
                while not self._mail and not self._stop:
                    self._cv.wait()
                if self._stop:
                    return
                changes, self._mail = self._mail, {}
            try:
                self._deliver(changes)
            except Exception as e:  # noqa: BLE001 - the link being down must not kill the reflexes
                self.errors += 1
                self.last_error = str(e)[:200]
                # Forget what we think is held: on the next tick the engine re-sends the full wish.
                with self._cv:
                    self.state = {}
                time.sleep(0.05)

    def reconnect(self) -> bool:
        try:
            status, _ = self._post('/saint/connect', {})
            return status < 400
        except Exception as e:  # noqa: BLE001
            self.last_error = str(e)[:200]
            return False

    def close(self):
        try:
            if self.state:
                self._deliver({k: 0 for k in self.state})
        except Exception:  # noqa: BLE001
            pass
        with self._cv:
            self._stop = True
            self._cv.notify()
