"""On-screen text: help box prompts, subtitles and objectives, big centre titles, money.

OCR is slow next to everything else, so a region is only read again when its
pixels change. Big centre titles (WASTED, BUSTED, MISSION PASSED/FAILED) and
button prompts become events of their own.
"""

from __future__ import annotations

import os
import re
import time

import cv2
import numpy as np

from .. import ocr as ocrmod
from ..core import Agent, Frame

PROMPT = re.compile(r'\b(press|hold|tap|use)\b', re.I)
BUTTON = re.compile(r'\b(A|B|X|Y|LB|RB|LT|RT|L3|R3|LS|RS|D-?pad\s*\w*|Menu|View)\b')
TITLES = [('WASTED', 'death', 3), ('BUSTED', 'busted', 3), ('MISSION PASSED', 'mission_passed', 1), ('MISSION FAILED', 'mission_failed', 2)]
# GTA VI context prompts (bottom right): one action per line in capitals, then a round button
# glyph, e.g. "ENABLE AUTO DRIVE (B)". OCR turns the round glyph into @, ©, ® or a lone letter.
ACTION = re.compile(r'([A-Z][A-Z\d\'/ ]{2,}?)\s*(@|©|®|\(?\b[ABXY]\b\)?|LT|RT|LB|RB|L3|R3)\s*(?=$|[A-Z@©®|])')


def parse_actions(text: str) -> list[dict]:
    """'SPEED 2 RT| DISABLE AUTO DRIVE @' -> [{'action': 'DISABLE AUTO DRIVE', 'button': '?'}, ...]"""
    out = []
    for m in ACTION.finditer(text.replace('|', ' ')):
        act = ' '.join(m.group(1).split())
        if len(act.replace(' ', '')) < 3 or not act.isupper():
            continue
        b = m.group(2).strip('()')
        out.append({'action': act, 'button': b if b in ('A', 'B', 'X', 'Y', 'LT', 'RT', 'LB', 'RB', 'L3', 'R3') else '?'})
    return out


GLYPHS = str.maketrans({'¥': 'Y', '®': 'B', '©': 'X'})


def match_title(text: str) -> tuple[str, str, int] | None:
    """Fuzzy match against the big centre titles: OCR of huge outlined letters drops a few of them."""
    from difflib import SequenceMatcher
    got = ''.join(ch for ch in text.upper() if ch.isalpha())
    best = None
    for title, kind, pri in TITLES:
        r = SequenceMatcher(None, got, title.replace(' ', '')).ratio()
        if r >= 0.6 and (best is None or r > best[0]):
            best = (r, title, kind, pri)
    return best[1:] if best else None


def text_likely(bgr: np.ndarray) -> float:
    """0..1: how much this crop looks like rendered game text (outlined letter-sized strokes in a row)."""
    if bgr.size == 0:
        return 0.0
    return min(1.0, ocrmod.letters(ocrmod.text_mask(bgr)) / 8.0)


def plausible(text: str) -> bool:
    """OCR of scenery gives short junk like 'oo LL,'. Real lines are mostly letters, with a real word in them."""
    letters_ = sum(ch.isalpha() for ch in text)
    return letters_ >= 3 and letters_ / max(1, len(text.replace(' ', ''))) >= 0.6 and any(len(w) >= 3 and w.isalpha() for w in text.replace(':', ' ').replace('?', ' ').replace('.', ' ').replace(',', ' ').replace('!', ' ').split())


def similar(a: str, b: str) -> bool:
    from difflib import SequenceMatcher
    return bool(a) and bool(b) and SequenceMatcher(None, a.lower(), b.lower()).ratio() >= 0.7


def signature(bgr: np.ndarray) -> np.ndarray:
    g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    return cv2.resize(g, (32, 8), interpolation=cv2.INTER_AREA).astype(np.int16)


class TextAgent(Agent):
    name = 'text'
    hz = 4.0
    regions = ('help', 'subtitle', 'center', 'money')

    def __init__(self, profile, config=None):
        super().__init__(profile, config)
        self.ocr = ocrmod.make(self.config.get('ocr', 'auto'))
        self.sig: dict = {}
        self.state: dict = {r: {'present': False, 'text': ''} for r in self.regions}
        self.said: dict = {}      # last text announced per region, so OCR jitter on one line isn't news
        self.crops_dir = self.config.get('crops_dir')
        if self.crops_dir:
            os.makedirs(self.crops_dir, exist_ok=True)

    def _read(self, region: str, crop: np.ndarray, t: float) -> dict:
        likely = text_likely(crop)
        present = likely >= 0.5
        text = None
        if present:
            text = self.ocr.read(crop)
            if text is not None:
                text = ' '.join(text.translate(GLYPHS).split())
                if not plausible(text) and region != 'money':
                    text = ''
                    present = likely >= 0.9     # outlined letters but unreadable: still say something is there
        st = {'present': present, 'text': text or '', 'likely': round(likely, 2), 'since': t}
        if present and self.crops_dir:
            path = os.path.join(self.crops_dir, '%s-%d.png' % (region, int(time.time() * 1000)))
            cv2.imwrite(path, crop)
            st['crop'] = path
        return st

    def sense(self, frame: Frame) -> dict:
        for region in self.regions:
            if not self.profile.reads(region):
                continue
            crop = frame.crop(self.profile.region(region))
            sig = signature(crop)
            old = self.sig.get(region)
            if old is not None and np.abs(sig - old).mean() < 6:
                continue          # unchanged: keep the last reading
            self.sig[region] = sig
            prev = self.state[region]
            st = self._read(region, crop, frame.t)
            self.state[region] = st
            changed = st['present'] != prev['present'] or (st['text'] and not similar(st['text'], self.said.get(region, '')))
            if not changed or not st['present']:
                if prev['present'] and not st['present']:
                    self.emit('text_cleared', 0, region=region)
                    self.said.pop(region, None)
                continue
            text = st['text']
            if text:
                self.said[region] = text
            if region == 'center':
                m = match_title(text)
                if m:
                    self.emit(m[1], m[2], text=text, title=m[0])
                else:
                    self.emit('title', 1, text=text)
            elif region == 'help':
                buttons = BUTTON.findall(text) if PROMPT.search(text) else []
                actions = parse_actions(text)
                if actions:
                    self.emit('prompt', 2, text=text, actions=actions, buttons=[a['button'] for a in actions])
                else:
                    self.emit('prompt' if buttons or PROMPT.search(text) else 'help', 2 if buttons else 1, text=text, buttons=buttons)
            elif region == 'subtitle':
                self.emit('subtitle', 1, text=text)
            elif region == 'money':
                m = re.search(r'\$?\s*([\d,]+)', text)
                st['amount'] = int(m.group(1).replace(',', '')) if m and m.group(1).replace(',', '') else None
        out = {r: {k: v for k, v in s.items() if k != 'since'} for r, s in self.state.items()}
        out['ocr'] = self.ocr.name
        return out
