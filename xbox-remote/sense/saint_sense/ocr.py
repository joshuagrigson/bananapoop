"""OCR backends, best first: Windows' own OCR (MARK-1), Tesseract, or none.

`none` still lets the text agent say *that* text appeared and where, and save
the crop for Saint to look at; it just can't say what it reads.
"""

from __future__ import annotations

import shutil

import cv2
import numpy as np


class NoOCR:
    name = 'none'

    def read(self, bgr: np.ndarray) -> str | None:
        return None


class TesseractOCR:
    name = 'tesseract'

    def __init__(self):
        import pytesseract  # noqa: F401
        if not shutil.which('tesseract'):
            raise RuntimeError('tesseract binary not on PATH')
        self.pt = pytesseract

    def read(self, bgr: np.ndarray) -> str | None:
        d = self.pt.image_to_data(prep(bgr), config='--psm 6', output_type=self.pt.Output.DICT)
        words = [w for w, c in zip(d['text'], d['conf']) if w.strip() and float(c) >= 50]
        return ' '.join(words)


class WindowsOCR:
    """Windows.Media.Ocr through the `winsdk` package. Fast (~20-40 ms a crop), no model download.

    UNVERIFIED: written for MARK-1 and not run there yet (this was built on Linux).
    """
    name = 'windows'

    def __init__(self):
        import asyncio
        from winsdk.windows.globalization import Language  # noqa: F401
        from winsdk.windows.graphics.imaging import BitmapAlphaMode, BitmapPixelFormat, SoftwareBitmap
        from winsdk.windows.media.ocr import OcrEngine
        from winsdk.windows.storage.streams import DataWriter
        self.asyncio = asyncio
        self.SoftwareBitmap, self.Fmt, self.Alpha, self.DataWriter = SoftwareBitmap, BitmapPixelFormat, BitmapAlphaMode, DataWriter
        self.engine = OcrEngine.try_create_from_user_profile_languages()
        if self.engine is None:
            raise RuntimeError('no Windows OCR language installed')
        self.loop = asyncio.new_event_loop()

    def read(self, bgr: np.ndarray) -> str | None:
        g = prep(bgr)
        bgra = cv2.cvtColor(g, cv2.COLOR_GRAY2BGRA)
        h, w = bgra.shape[:2]
        dw = self.DataWriter()
        dw.write_bytes(bgra.tobytes())
        bmp = self.SoftwareBitmap.create_copy_from_buffer(dw.detach_buffer(), self.Fmt.BGRA8, w, h, self.Alpha.PREMULTIPLIED)
        res = self.loop.run_until_complete(self.engine.recognize_async(bmp))
        return ' '.join(line.text for line in res.lines).strip()


# Colours GTA draws text in (OpenCV HSV: hue 0..180). Each is segmented on its own,
# so yellow letters don't merge into a bright wall behind them.
TEXT_COLORS = [
    {'name': 'white',  'hue': [0, 180], 'sat_max': 60, 'val_min': 185},
    {'name': 'yellow', 'hue': [18, 36], 'sat_min': 110, 'val_min': 170},
    {'name': 'red',    'hue': [0, 8], 'wrap_hue': [170, 180], 'sat_min': 120, 'val_min': 120},
    {'name': 'green',  'hue': [45, 85], 'sat_min': 90, 'val_min': 140},
]


def _cmask(hsv, spec):
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    m = (h >= spec['hue'][0]) & (h <= spec['hue'][1])
    if 'wrap_hue' in spec:
        m |= (h >= spec['wrap_hue'][0]) & (h <= spec['wrap_hue'][1])
    m &= (v >= spec.get('val_min', 0)) & (s >= spec.get('sat_min', 0)) & (s <= spec.get('sat_max', 255))
    return m


def text_mask(bgr: np.ndarray, colors=None) -> np.ndarray:
    """Pixels that look like game text: strokes of one text colour with a dark outline or shadow round them.

    GTA draws subtitles, prompts and titles light-on-dark-outline, so this keeps
    the letters and drops scenery (no outline) and letterbox bars (nothing bright).
    """
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    v = hsv[..., 2]
    H, W = v.shape
    ker = np.ones((3, 3), np.uint8)
    out = np.zeros((H, W), bool)
    for spec in colors or TEXT_COLORS:
        m = _cmask(hsv, spec).astype(np.uint8)
        if m.sum() < 8:
            continue
        n, lab, stats, _ = cv2.connectedComponentsWithStats(m, connectivity=8)
        cands, taken = [], []
        for i in range(1, n):
            x, y, w, hh, area = stats[i]
            if area < 4 or hh > 0.9 * H or w > 0.5 * W:
                continue
            if area / float(w * hh) > 0.92 and min(w, hh) > 6:   # solid blocks are scenery, not strokes
                continue
            x0, y0, x1, y1 = max(0, x - 3), max(0, y - 3), min(W, x + w + 3), min(H, y + hh + 3)
            comp = lab[y0:y1, x0:x1] == i
            ring = (cv2.dilate(comp.astype(np.uint8), ker, iterations=2) > 0) & ~comp
            vv = v[y0:y1, x0:x1]
            edge = max(100, float(vv[comp].mean()) - 90)
            dark = (vv[ring] <= edge).mean() if ring.any() else 0.0
            cands.append((i, y + hh / 2, hh, dark))
            if dark >= 0.35:                          # letters wear a dark outline or shadow
                taken.append(i)
        # Line completion: a letter over a bright patch loses its outline contrast, but it still sits
        # on the same line, at the same height, as its outlined neighbours. Needs 3+ solid letters.
        if len(taken) >= 3:
            good = [c for c in cands if c[0] in set(taken)]
            cy = np.median([c[1] for c in good]); ch = np.median([c[2] for c in good])
            taken += [c[0] for c in cands if c[0] not in set(taken) and abs(c[1] - cy) < 0.5 * ch and 0.3 * ch <= c[2] <= 1.4 * ch and c[3] >= 0.1]
        if taken:
            out |= np.isin(lab, taken)
    return out


def letters(mask: np.ndarray) -> int:
    """How many letter-sized blobs sit roughly on shared lines (a cheap 'is this text' test)."""
    n, _, stats, _ = cv2.connectedComponentsWithStats(mask.astype(np.uint8), connectivity=8)
    hs = np.array([stats[i][3] for i in range(1, n) if stats[i][4] >= 6 and stats[i][3] >= 4])
    if len(hs) < 3:
        return 0
    med = np.median(hs)
    return int(((hs > 0.5 * med) & (hs < 1.6 * med)).sum())


def prep(bgr: np.ndarray) -> np.ndarray:
    """Dark text on a white page, upscaled 2x and padded: what OCR engines read best."""
    m = text_mask(bgr)
    page = np.where(m, 0, 255).astype(np.uint8)
    page = cv2.resize(page, None, fx=2, fy=2, interpolation=cv2.INTER_NEAREST)
    return cv2.copyMakeBorder(page, 12, 12, 12, 12, cv2.BORDER_CONSTANT, value=255)


def make(kind: str = 'auto'):
    order = {'auto': ['windows', 'tesseract'], 'windows': ['windows'], 'tesseract': ['tesseract'], 'none': []}[kind]
    errors = []
    for k in order:
        try:
            return WindowsOCR() if k == 'windows' else TesseractOCR()
        except Exception as e:  # noqa: BLE001 - any import/setup failure means "try the next one"
            errors.append(k + ': ' + str(e).split('\n')[0][:80])
    o = NoOCR()
    o.errors = errors
    return o
