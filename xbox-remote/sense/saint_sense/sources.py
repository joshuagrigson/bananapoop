"""Where frames come from: Saint Link, the screen (stock Xbox app), files, or the synthetic generator."""

from __future__ import annotations

import glob
import json
import os
import threading
import time
import urllib.error
import urllib.request

import cv2
import numpy as np

from .core import Frame


class Source:
    name = 'source'

    def read(self) -> Frame | None:
        """Next frame, or None when there is none right now (or the source has ended)."""
        raise NotImplementedError

    def close(self):
        pass

    ended = False


class SaintLinkSource(Source):
    """Pulls frames, link stats and the audio log from Saint Link's local API (default 127.0.0.1:8790)."""
    name = 'saintlink'

    def __init__(self, base: str = 'http://127.0.0.1:8790', width: int = 960, quality: float = 0.8, timeout: float = 2.0):
        self.base = base.rstrip('/')
        self.width, self.quality, self.timeout = width, quality, timeout
        self.seq = 0
        self.grab_ok = True
        self._stats = (0.0, None)
        self._lock = threading.Lock()
        self.last_error = ''

    def _get(self, path: str, timeout: float | None = None):
        with urllib.request.urlopen(self.base + path, timeout=timeout or self.timeout) as r:
            return r.read(), r.headers

    def read(self) -> Frame | None:
        try:
            if self.grab_ok:
                try:
                    body, hdr = self._get('/saint/grab?w=%d&q=%.2f' % (self.width, self.quality))
                except urllib.error.HTTPError as e:
                    if e.code == 404:           # an older Saint Link without /saint/grab
                        self.grab_ok = False
                        return self.read()
                    raise
                t = float(hdr.get('X-Frame-Time', 0)) / 1000.0 or time.time()
            else:
                body, hdr = self._get('/saint/frame')
                t = time.time()
        except Exception as e:  # noqa: BLE001
            self.last_error = str(e)
            return None
        img = cv2.imdecode(np.frombuffer(body, np.uint8), cv2.IMREAD_COLOR)
        if img is None:
            return None
        if img.shape[1] > self.width:
            img = cv2.resize(img, (self.width, round(img.shape[0] * self.width / img.shape[1])), interpolation=cv2.INTER_AREA)
        self.seq += 1
        return Frame(img=img, t=t, seq=self.seq, source=self.name)

    def stats(self) -> dict | None:
        with self._lock:
            ts, cached = self._stats
            if time.time() - ts < 0.5:
                return cached
            try:
                cached = json.loads(self._get('/saint/stats')[0])
            except Exception as e:  # noqa: BLE001
                cached = {'state': 'unreachable', 'error': str(e)[:120]}
            self._stats = (time.time(), cached)
            return cached

    def audio(self, since: int) -> dict | None:
        try:
            return json.loads(self._get('/saint/audio?since=%d' % since)[0])
        except Exception:  # noqa: BLE001
            return None


class ScreenSource(Source):
    """Screen capture with `mss`: works with the stock Xbox app (gametime.py path) as well as Saint Link's window.

    region = (left, top, width, height) in screen pixels; default is the primary monitor.
    """
    name = 'screen'

    def __init__(self, region: tuple | None = None, width: int = 960, fps: float = 20):
        import mss
        self.sct = mss.mss()
        mon = self.sct.monitors[1]
        self.region = {'left': region[0], 'top': region[1], 'width': region[2], 'height': region[3]} if region else mon
        self.width, self.period = width, 1.0 / fps
        self.seq, self.next_t = 0, 0.0

    def read(self) -> Frame | None:
        now = time.time()
        if now < self.next_t:
            time.sleep(self.next_t - now)
        self.next_t = time.time() + self.period
        img = np.asarray(self.sct.grab(self.region))[..., :3]
        if img.shape[1] > self.width:
            img = cv2.resize(img, (self.width, round(img.shape[0] * self.width / img.shape[1])), interpolation=cv2.INTER_AREA)
        self.seq += 1
        return Frame(img=np.ascontiguousarray(img), t=time.time(), seq=self.seq, source=self.name)


class FileSource(Source):
    """An image, a folder of images (sorted by name), or a video file. Timestamps are synthetic at `fps`."""
    name = 'file'

    def __init__(self, path: str, fps: float = 10, realtime: bool = False, loop: bool = False, width: int = 960):
        self.fps, self.realtime, self.loop, self.width = fps, realtime, loop, width
        self.cap = None
        self.files: list[str] = []
        if os.path.isdir(path):
            self.files = sorted(f for f in glob.glob(os.path.join(path, '*')) if f.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.bmp')))
        elif path.lower().endswith(('.png', '.jpg', '.jpeg', '.webp', '.bmp')):
            self.files = [path]
        else:
            self.cap = cv2.VideoCapture(path)
            vf = self.cap.get(cv2.CAP_PROP_FPS)
            if vf and vf > 0:
                self.fps = vf
        self.i = 0
        self.t0 = time.time()

    def read(self) -> Frame | None:
        if self.cap is not None:
            ok, img = self.cap.read()
            if not ok:
                if self.loop:
                    self.cap.set(cv2.CAP_PROP_POS_FRAMES, 0)
                    ok, img = self.cap.read()
                if not ok:
                    self.ended = True
                    return None
        else:
            if self.i >= len(self.files):
                if not self.loop or not self.files:
                    self.ended = True
                    return None
                self.i = 0
            img = cv2.imread(self.files[self.i % len(self.files)])
        t = self.t0 + self.i / self.fps
        if self.realtime:
            d = t - time.time()
            if d > 0:
                time.sleep(d)
        self.i += 1
        if img.shape[1] > self.width:
            img = cv2.resize(img, (self.width, round(img.shape[0] * self.width / img.shape[1])), interpolation=cv2.INTER_AREA)
        return Frame(img=img, t=t if not self.realtime else time.time(), seq=self.i, source=self.name)


class SynthSource(Source):
    """Plays a scripted GTA-style scenario (see synth.SCENARIO) in real time. For demos and the end-to-end test."""
    name = 'synth'

    def __init__(self, fps: float = 15, script=None, loop: bool = True, width: int = 960):
        from . import synth
        self.synth = synth
        self.script = script or synth.SCENARIO
        self.fps, self.loop, self.width = fps, loop, width
        self.t0 = time.time()
        self.seq = 0
        self.length = max(end for _, end, _ in self.script)

    def read(self) -> Frame | None:
        time.sleep(1.0 / self.fps)
        el = time.time() - self.t0
        if el >= self.length:
            if not self.loop:
                self.ended = True
                return None
            self.t0 = time.time()
            el = 0.0
        truth = self.synth.truth_at(self.script, el)
        if self.synth.frozen_at(self.script, el) and getattr(self, '_last', None) is not None:
            img = self._last          # the picture stops while time goes on: a stalled stream
        else:
            img = self.synth.render(truth)
        self._last = img
        if img.shape[1] > self.width:
            img = cv2.resize(img, (self.width, round(img.shape[0] * self.width / img.shape[1])), interpolation=cv2.INTER_AREA)
        self.seq += 1
        return Frame(img=img, t=time.time(), seq=self.seq, source=self.name, meta={'truth': truth, 'elapsed': el})


def open_source(spec: str, width: int = 960, fps: float = 15) -> Source:
    """'saintlink[:http://host:port]', 'screen[:l,t,w,h]', 'file:<path>', 'synth'."""
    kind, _, arg = spec.partition(':')
    if kind == 'saintlink':
        return SaintLinkSource(arg or 'http://127.0.0.1:8790', width=width)
    if kind == 'screen':
        return ScreenSource(tuple(int(v) for v in arg.split(',')) if arg else None, width=width, fps=fps)
    if kind == 'file':
        return FileSource(arg, fps=fps, realtime=True, width=width)
    if kind == 'synth':
        return SynthSource(fps=fps, width=width)
    raise ValueError('unknown source ' + spec)
