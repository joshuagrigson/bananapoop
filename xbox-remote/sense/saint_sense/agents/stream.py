"""Stream health: is the picture live, frozen or gone, and how is Saint Link's network doing."""

from __future__ import annotations

import time

import numpy as np

from ..core import Agent, Frame, Hold


class StreamAgent(Agent):
    name = 'stream'
    hz = 4.0

    def __init__(self, profile, config=None):
        super().__init__(profile, config)
        self.source = self.config.get('source')
        self.frozen_hold = Hold(profile.th('frozen_s', 1.5))
        self.frozen = False
        self.prev_sig = None
        self.prev_seq = -1
        self.link_state = None
        self.stale = False

    def sense(self, frame: Frame) -> dict:
        out: dict = {}
        now = self.config.get('clock', time.time)()
        age = now - frame.t
        stale = age > 2.0
        if stale and not self.stale:
            self.emit('no_frames', 3, age_s=round(age, 1))
        elif self.stale and not stale:
            self.emit('frames_back', 1)
        self.stale = stale

        sig = frame.small(64).astype(np.int16)
        decoded = None
        st = None
        if self.source is not None and hasattr(self.source, 'stats'):
            st = self.source.stats() or {}
            decoded = (st.get('inbound') or {}).get('framesDecoded')
        if frame.seq != self.prev_seq:
            if decoded is not None:
                # Saint Link's decoder count is the ground truth: no new decoded frames = stalled stream
                same = decoded == getattr(self, 'prev_decoded', None)
                self.prev_decoded = decoded
            else:
                # pixels only: identical frames, but not a plain black/flat screen (loading looks 'frozen' too)
                same = self.prev_sig is not None and sig.std() > 8 and np.abs(sig - self.prev_sig).mean() < 0.6
            frozen = self.frozen_hold.update(same, frame.t)
            if frozen and not self.frozen:
                self.emit('stream_frozen', 3)
            elif self.frozen and not frozen:
                self.emit('stream_resumed', 1)
            self.frozen = frozen
            self.prev_sig, self.prev_seq = sig, frame.seq
        out.update(frame_age_ms=int(age * 1000), frozen=self.frozen, size=[frame.w, frame.h], source=frame.source)

        if st is not None:
            inb = st.get('inbound') or {}
            route = st.get('route') or {}
            state = st.get('state')
            if state and state != self.link_state:
                if self.link_state is not None:
                    self.emit('link_state', 3 if state in ('reconnecting', 'failed', 'stopped') else 1, state=state, was=self.link_state)
                self.link_state = state
            out.update(link_state=state, fps=inb.get('fps'), packets_lost=inb.get('packetsLost'), jitter=inb.get('jitter'),
                       rtt_ms=route.get('rttMs'), route=route.get('remote'))
        return out
