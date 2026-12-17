"""Optional: people and vehicles in view, from a YOLO model in ONNX format.

Off unless a model file is given (`--yolo path/to/yolov8n.onnx`, about 12 MB,
exported with `yolo export model=yolov8n.pt format=onnx`). Runs on CPU through
onnxruntime. Everything else in Saint Sense works without it.
"""

from __future__ import annotations

import cv2
import numpy as np

from ..core import Agent, Frame

COCO = {0: 'person', 1: 'bicycle', 2: 'car', 3: 'motorcycle', 5: 'bus', 7: 'truck', 16: 'dog'}
HFOV = 70.0  # rough horizontal field of view of GTA's third-person camera, degrees


def decode_yolov8(out: np.ndarray, conf: float = 0.35, iou: float = 0.5, size: int = 640) -> list[dict]:
    """YOLOv8 raw output (1, 4+classes, N) -> boxes as fractions of the input square."""
    p = out[0].T                      # (N, 4+C)
    scores = p[:, 4:]
    cls = scores.argmax(1)
    sc = scores[np.arange(len(p)), cls]
    keep = (sc >= conf) & np.isin(cls, list(COCO))
    p, cls, sc = p[keep], cls[keep], sc[keep]
    if len(p) == 0:
        return []
    xywh = p[:, :4]
    boxes = np.stack([xywh[:, 0] - xywh[:, 2] / 2, xywh[:, 1] - xywh[:, 3] / 2, xywh[:, 2], xywh[:, 3]], 1)
    idx = cv2.dnn.NMSBoxes(boxes.tolist(), sc.tolist(), conf, iou)
    res = []
    for i in np.array(idx).reshape(-1):
        x, y, w, h = boxes[i] / size
        res.append({'kind': COCO[int(cls[i])], 'score': round(float(sc[i]), 2), 'box': [round(float(v), 3) for v in (x, y, w, h)]})
    return res


def annotate(dets: list[dict]) -> list[dict]:
    for d in dets:
        x, y, w, h = d['box']
        cx = x + w / 2
        d['bearing'] = round((cx - 0.5) * HFOV, 1)
        d['near'] = h > 0.35
        # Saint's own car from the chase camera: a wide box straddling the bottom centre
        d['own_vehicle'] = d['kind'] in ('car', 'truck', 'bus', 'motorcycle') and x < 0.5 < x + w and y + h > 0.85 and w > 0.3
    return dets


class ObjectsAgent(Agent):
    name = 'objects'
    hz = 4.0

    def __init__(self, profile, config=None):
        super().__init__(profile, config)
        import onnxruntime as ort
        self.sess = ort.InferenceSession(self.config['yolo'], providers=['CPUExecutionProvider'])
        self.inp = self.sess.get_inputs()[0].name
        self.close_people = 0

    def sense(self, frame: Frame) -> dict:
        img = cv2.resize(frame.img, (640, 640))  # stretch, not letterbox: boxes come back as frame fractions
        blob = img[..., ::-1].transpose(2, 0, 1)[None].astype(np.float32) / 255.0
        dets = annotate(decode_yolov8(self.sess.run(None, {self.inp: blob})[0]))
        people = [d for d in dets if d['kind'] == 'person']
        vehicles = [d for d in dets if d['kind'] != 'person' and not d['own_vehicle']]
        close = [d for d in people if d['near']]
        if len(close) > self.close_people:
            self.emit('person_close', 2, count=len(close), bearing=close[0]['bearing'])
        self.close_people = len(close)
        return {'people': len(people), 'vehicles': len(vehicles), 'detections': dets[:12]}
