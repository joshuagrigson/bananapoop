"""The shared world model: every agent's latest reading, one event log, and a short summary Saint can act on."""

from __future__ import annotations

import os
import threading
import time
from collections import deque

import cv2

PRIORITY_NAMES = {0: 'info', 1: 'notable', 2: 'act', 3: 'critical'}


class World:
    def __init__(self, alerts_dir: str | None = None, snapshot_min_priority: int = 2, clock=time.time):
        self.lock = threading.Lock()
        self.cond = threading.Condition(self.lock)
        self.readings: dict[str, dict] = {}
        self.events: deque = deque(maxlen=2000)
        self.seq = 0
        self.alerts_dir = alerts_dir
        self.snap_min = snapshot_min_priority
        self.clock = clock
        self.latest_frame = None
        self._dead_t = -99.0
        self._mode_t = -99.0
        if alerts_dir:
            os.makedirs(alerts_dir, exist_ok=True)

    # ---- writing -------------------------------------------------------------

    def set_frame(self, frame):
        self.latest_frame = frame

    def update(self, agent: str, data: dict, frame_t: float | None, events: list[dict], timing_ms: float = 0.0, hz: float = 0.0):
        with self.cond:
            self.readings[agent] = {'data': data, 'frame_t': frame_t, 'at': self.clock(), 'ms': round(timing_ms, 2), 'hz': hz}
            for e in events:
                self._add(e, frame_t)
            for e in self._fuse(frame_t):
                self._add(e, frame_t)
            if events:
                self.cond.notify_all()

    def _add(self, e: dict, frame_t: float | None):
        if e['type'] == 'damage' and e.get('reason') == 'bar_appeared':
            # The bar also comes back after a cutscene, death or loading screen: only a hit if play never stopped.
            if self.data('scene').get('mode') != 'gameplay' or (self.clock() - self._mode_t) < 4:
                e = dict(e, type='health_bar_shown', priority=0)
        if e['type'] == 'mode':
            self._mode_t = self.clock()
        self.seq += 1
        e = dict(e, seq=self.seq, t=round(self.clock(), 3), frame_t=frame_t, severity=PRIORITY_NAMES.get(e.get('priority', 1), 'notable'))
        if self.alerts_dir and e['priority'] >= self.snap_min and self.latest_frame is not None:
            path = os.path.join(self.alerts_dir, '%06d-%s.jpg' % (e['seq'], e['type']))
            cv2.imwrite(path, self.latest_frame.img, [cv2.IMWRITE_JPEG_QUALITY, 85])
            e['snapshot'] = path
        self.events.append(e)

    def _fuse(self, frame_t) -> list[dict]:
        """Conclusions no single agent can draw alone."""
        out = []
        scene = self.data('scene')
        text = self.data('text')
        now = frame_t or self.clock()
        # A greyscale screen with a big title in the middle is GTA's death (or arrest) screen,
        # even when there's no OCR to read the word itself.
        if scene.get('mode') == 'greyscale' and (text.get('center') or {}).get('present') and now - self._dead_t > 10:
            recent = [e for e in list(self.events)[-30:] if e['type'] in ('death', 'busted') and now - (e.get('frame_t') or 0) < 10]
            if not recent:
                out.append({'type': 'death', 'agent': 'world', 'priority': 3, 'reason': 'greyscale + centre title'})
            self._dead_t = now
        return out

    # ---- reading -------------------------------------------------------------

    def data(self, agent: str) -> dict:
        r = self.readings.get(agent)
        return r['data'] if r else {}

    def since(self, seq: int = 0, min_priority: int = 0, types: set | None = None) -> list[dict]:
        with self.lock:
            return [e for e in self.events if e['seq'] > seq and e['priority'] >= min_priority and (not types or e['type'] in types)]

    def wait(self, seq: int, min_priority: int = 0, types: set | None = None, timeout: float = 30.0) -> list[dict]:
        """Block until a matching event newer than `seq` arrives (the old alert_watch, as a call)."""
        end = time.time() + timeout
        with self.cond:
            while True:
                got = [e for e in self.events if e['seq'] > seq and e['priority'] >= min_priority and (not types or e['type'] in types)]
                left = end - time.time()
                if got or left <= 0:
                    return got
                self.cond.wait(left)

    def threat(self) -> dict:
        """0..1 'how much should Saint worry right now', with the reasons."""
        now = self.clock()
        reasons, score = [], 0.0
        recent = [e for e in list(self.events)[-60:] if now - e['t'] < 4]
        types = {e['type'] for e in recent}
        v, w, m, mo, au = self.data('vitals'), self.data('wanted'), self.data('minimap'), self.data('motion'), self.data('audio')
        if 'damage' in types or 'hurt_flash' in types:
            score += 0.35; reasons.append('taking damage')
        if v.get('low'):
            score += 0.25; reasons.append('low health')
        if w.get('level'):
            score += 0.08 * w['level']; reasons.append('wanted %d' % w['level'])
        if m.get('enemies'):
            score += min(0.3, 0.1 * m['enemies']); reasons.append('%d enemy blips' % m['enemies'])
        if 'gunfire' in types or au.get('gunfire_recent'):
            score += 0.25; reasons.append('gunfire')
        if 'explosion' in types:
            score += 0.3; reasons.append('explosion')
        if mo.get('looming'):
            score += 0.2; reasons.append('closing on something ahead')
        if 'person_close' in types:
            score += 0.15; reasons.append('person close')
        return {'level': round(min(1.0, score), 2), 'reasons': reasons}

    def summary(self) -> dict:
        """The compact state Saint reads every decision. Missing agents simply leave their fields out."""
        with self.lock:
            sc, v, w, m, tx, mo, au, st, ob = (self.data(a) for a in ('scene', 'vitals', 'wanted', 'minimap', 'text', 'motion', 'audio', 'stream', 'objects'))
            now = self.clock()
            s: dict = {'t': round(now, 3)}
            if sc:
                s.update(mode=sc.get('mode'), loading=sc.get('loading'))
            if m:
                s['hud'] = m.get('visible')
            if v:
                s.update(health=v.get('health'), armor=v.get('armor'), low_health=v.get('low', False), hurt=v.get('hurt_vignette', 0) > 28)
                if m and not m.get('visible'):
                    # HUD hidden: the health box holds scenery, so the bar reading means nothing.
                    s.update(health=None, low_health=False)
            if w:
                s.update(wanted=w.get('level'), police_searching=w.get('searching'))
            if m.get('visible'):
                s.update(route=m.get('route'), enemies=m.get('enemies'), blips=(m.get('blips') or [])[:6])
            cp = self.data('compass')
            if cp:
                s['compass'] = cp
            if tx:
                s['text'] = {k: (tx[k].get('text') or ('[text]' if tx[k].get('present') else '')) for k in ('help', 'subtitle', 'center', 'money') if k in tx}
            if mo.get('ready'):
                s['motion'] = {k: mo.get(k) for k in ('turning', 'activity', 'looming', 'shake')}
            if au:
                s['audio'] = au
            if ob:
                s['objects'] = {'people': ob.get('people'), 'vehicles': ob.get('vehicles')}
            if st:
                s['stream'] = {k: st.get(k) for k in ('frozen', 'frame_age_ms', 'link_state', 'fps', 'rtt_ms') if st.get(k) is not None}
            s['ages_ms'] = {a: int((now - r['at']) * 1000) for a, r in self.readings.items()}
            recent = list(self.events)[-8:]
        s['threat'] = self.threat()
        s['recent'] = [{'seq': e['seq'], 'type': e['type'], 'severity': e['severity'], 'ago_s': round(now - e['t'], 1)} for e in recent]
        return s

    def agents(self) -> dict:
        now = self.clock()
        with self.lock:
            return {a: {'hz': r['hz'], 'ms': r['ms'], 'age_ms': int((now - r['at']) * 1000)} for a, r in self.readings.items()}
