"""The perception agents. Each one watches one thing, at its own rate."""

from .audio import AudioAgent
from .compass import CompassAgent
from .minimap import MinimapAgent
from .motion import MotionAgent
from .scene import SceneAgent
from .stream import StreamAgent
from .text import TextAgent
from .vitals import VitalsAgent
from .wanted import WantedAgent

CORE = [StreamAgent, SceneAgent, VitalsAgent, WantedAgent, MinimapAgent, CompassAgent, MotionAgent, TextAgent, AudioAgent]


def build(profile, source=None, ocr='auto', yolo=None, crops_dir=None, only=None, skip=(), clock=None):
    cfg = {'source': source}
    if clock is not None:
        cfg['clock'] = clock
    agents = []
    for cls in CORE:
        if (only and cls.name not in only) or cls.name in skip:
            continue
        c = dict(cfg)
        if cls is TextAgent:
            c.update(ocr=ocr, crops_dir=crops_dir)
        agents.append(cls(profile, c))
    if yolo and (not only or 'objects' in only):
        from .objects import ObjectsAgent
        agents.append(ObjectsAgent(profile, {'yolo': yolo}))
    return agents
