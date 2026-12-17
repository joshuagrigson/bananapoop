"""Runs the agents: one thread pulls frames, each agent runs on its own thread at its own rate on the newest frame."""

from __future__ import annotations

import threading
import time
import traceback

from .core import Agent, Frame
from .world import World


class Runner:
    def __init__(self, source, agents: list[Agent], world: World, max_fps: float | None = None):
        self.source, self.agents, self.world = source, agents, world
        self.max_fps = max_fps or max([a.hz for a in agents if a.needs_frame] or [10])
        self.latest: Frame | None = None
        self.stop_ev = threading.Event()
        self.threads: list[threading.Thread] = []
        self.frames_in = 0
        self.errors: dict[str, str] = {}

    # ---- threaded, live ------------------------------------------------------

    def start(self):
        self.threads = [threading.Thread(target=self._frames, name='frames', daemon=True)]
        self.threads += [threading.Thread(target=self._agent, args=(a,), name=a.name, daemon=True) for a in self.agents]
        for t in self.threads:
            t.start()
        return self

    def stop(self):
        self.stop_ev.set()
        for t in self.threads:
            t.join(timeout=3)
        self.source.close()

    def _frames(self):
        period = 1.0 / self.max_fps
        while not self.stop_ev.is_set():
            t0 = time.time()
            f = self.source.read()
            if f is not None:
                self.latest = f
                self.frames_in += 1
                self.world.set_frame(f)
            elif self.source.ended:
                break
            else:
                time.sleep(0.2)          # source unavailable (Saint Link down, no video yet): back off a little
            left = period - (time.time() - t0)
            if left > 0:
                time.sleep(left)

    def _agent(self, a: Agent):
        period = 1.0 / a.hz
        last_seq = -1
        while not self.stop_ev.is_set():
            t0 = time.time()
            f = self.latest
            if not a.needs_frame or (f is not None and (f.seq != last_seq or a.name == 'stream')):
                try:
                    out = a.run(f if a.needs_frame else None)
                    self.world.update(a.name, out, f.t if f else None, a.drain(), a.timing_ms, a.hz)
                    self.errors.pop(a.name, None)
                except Exception as e:  # noqa: BLE001 - one broken agent must not take the others down
                    if self.errors.get(a.name) != str(e):
                        traceback.print_exc()
                    self.errors[a.name] = str(e)
                if f is not None:
                    last_seq = f.seq
            left = period - (time.time() - t0)
            self.stop_ev.wait(max(0.0, left))

    # ---- synchronous, for replays and tests ---------------------------------

    def step(self, frame: Frame, respect_hz: bool = True):
        """Feed one frame through every agent whose turn it is (by the frame's own clock)."""
        self.world.set_frame(frame)
        if not hasattr(self, '_due'):
            self._due = {a.name: 0.0 for a in self.agents}
        for a in self.agents:
            if not a.needs_frame:
                continue
            if respect_hz and frame.t < self._due[a.name]:
                continue
            self._due[a.name] = frame.t + 1.0 / a.hz - 1e-6
            out = a.run(frame)
            self.world.update(a.name, out, frame.t, a.drain(), a.timing_ms, a.hz)
