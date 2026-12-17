"""Saint Sense command line.

  python -m saint_sense run [--source saintlink] [--port 8792] [--reflex [--arm]]   live agents + HTTP API (+ reflexes)
  python -m saint_sense overlay FRAME.jpg [-o out.png]            draw the HUD boxes and what each agent reads (calibration)
  python -m saint_sense replay PATH [--fps 10]                     run the agents over images/video, print events as JSON lines
  python -m saint_sense demo [--seconds 30]                        the scripted synthetic half-minute, live, events printed
  python -m saint_sense bench                                       per-agent cost on 960 px frames
  python -m saint_sense render OUT.png '{"health": 0.5}'            a synthetic frame with known truth
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

import cv2

from . import agents as agentmod
from . import synth
from .core import Frame, Profile, SimClock
from .runner import Runner
from .server import serve_in_background
from .sources import FileSource, open_source
from .world import World


def _profile(args) -> Profile:
    """--profile if given; otherwise the synthetic test layout for synthetic frames, else the real GTA VI one."""
    if args.profile:
        return Profile.load(args.profile)
    synthetic = args.cmd in ('demo', 'render', 'bench') or str(getattr(args, 'source', '')).startswith('synth')
    return Profile.load('synthetic' if synthetic else 'gta6')


def _agents(args, source=None, clock=None):
    prof = _profile(args)
    only = set(args.only.split(',')) if getattr(args, 'only', None) else None
    return prof, agentmod.build(prof, source=source, ocr=args.ocr, yolo=getattr(args, 'yolo', None),
                                crops_dir=getattr(args, 'crops', None), only=only, clock=clock)


def cmd_run(args):
    src = open_source(args.source, width=args.width, fps=args.fps)
    prof, ags = _agents(args, source=src)
    world = World(alerts_dir=args.alerts)
    runner = Runner(src, ags, world).start()
    serve_in_background(world, runner, args.host, args.port)
    engine = _reflexes(args, world) if args.reflex else None
    ocr = next((a.ocr.name for a in ags if a.name == 'text'), 'off')
    print('Saint Sense on http://%s:%d  source=%s profile=%s agents=%s ocr=%s' % (
        args.host, args.port, args.source, prof.name, ','.join(a.name for a in ags), ocr), flush=True)
    last = 0
    try:
        while True:
            time.sleep(0.5)
            if args.quiet:
                continue
            for e in world.since(last, args.min):
                print(json.dumps({k: v for k, v in e.items() if k not in ('frame_t',)}), flush=True)
            last = world.seq
    except KeyboardInterrupt:
        if engine:
            engine.stop()
        runner.stop()


def _reflexes(args, world):
    """Saint Reflex in this same process: events reach the reflexes with no HTTP hop (API on --reflex-port)."""
    from saint_reflex.engine import Engine, WorldSenses, load_controls
    from saint_reflex.pad import SaintLinkPad
    from saint_reflex.server import serve_in_background as serve_reflex
    link = args.link
    if link is None:
        link = args.source.split(':', 1)[1] if args.source.startswith('saintlink:') else 'http://127.0.0.1:8790'
    engine = Engine(WorldSenses(world), controls=load_controls(args.controls), live_pad=SaintLinkPad(link) if link else None, armed=args.arm)
    if args.goal:
        engine.set_goal(**json.loads(args.goal))
    engine.start()
    serve_reflex(engine, args.host, args.reflex_port)
    print('Saint Reflex on http://%s:%d  link=%s  %s' % (args.host, args.reflex_port, link or '-',
          'ARMED: sending to the console' if engine.armed else 'dry run (not sending; --arm to send)'), flush=True)
    return engine


def cmd_replay(args):
    clock = SimClock()
    prof, ags = _agents(args, clock=clock)
    world = World(alerts_dir=args.alerts, clock=clock)
    runner = Runner(FileSource(args.path, fps=args.fps, width=args.width), ags, world)
    src = runner.source
    while True:
        f = src.read()
        if f is None:
            break
        clock.t = f.t
        runner.step(f)
    for e in world.since(0, args.min):
        print(json.dumps(e, default=str))
    print(json.dumps({'final_state': world.summary()}, default=str))


def cmd_demo(args):
    clock = SimClock()
    prof, ags = _agents(args, clock=clock)
    world = World(clock=clock)
    runner = Runner(None, ags, world)
    fps, n = args.fps, int(args.seconds * args.fps)
    last_img = None
    for i in range(n):
        s = i / fps
        truth = synth.truth_at(synth.SCENARIO, s)
        img = last_img if synth.frozen_at(synth.SCENARIO, s) and last_img is not None else synth.render(truth, prof)
        last_img = img
        clock.t = 1000.0 + s
        runner.step(Frame(img=cv2.resize(img, (args.width, args.width * 9 // 16), interpolation=cv2.INTER_AREA), t=clock.t, seq=i, source='synth'))
        for e in world.since(getattr(cmd_demo, 'last', 0), args.min):
            print('%5.1fs  %-8s %-16s %s' % (s, e['severity'], e['type'], {k: v for k, v in e.items() if k not in ('type', 'agent', 'priority', 'seq', 't', 'frame_t', 'severity')}))
        cmd_demo.last = world.seq
    print(json.dumps(world.summary(), indent=1, default=str))


def cmd_bench(args):
    prof, ags = _agents(args)
    truth = synth.Truth(health=0.6, armor=0.4, wanted=2, route=30, blips=[('enemy', -40, 0.5)], help='Press Y to enter the vehicle', subtitle='Lucia: Go, go, go!')
    imgs = [cv2.resize(synth.render(synth.Truth(**{**truth.__dict__, 'pan': (i * 12, 0)}), prof), (args.width, args.width * 9 // 16)) for i in range(20)]
    print('frame %dx%d, %s' % (imgs[0].shape[1], imgs[0].shape[0], ', '.join('%s %.0f Hz' % (a.name, a.hz) for a in ags)))
    total = 0.0
    for a in ags:
        ts = []
        for i, img in enumerate(imgs):
            f = Frame(img=img, t=i * 0.1, seq=i)
            t0 = time.perf_counter()
            a.run(f if a.needs_frame else None)
            a.drain()
            ts.append((time.perf_counter() - t0) * 1000)
        ts = sorted(ts[2:])
        med = ts[len(ts) // 2]
        total += med * a.hz
        print('  %-8s median %6.2f ms  p90 %6.2f ms  -> %4.1f%% of one core at %g Hz' % (a.name, med, ts[int(len(ts) * 0.9)], med * a.hz / 10, a.hz))
    print('  all agents together: about %.0f%% of one core' % (total / 10))


def cmd_overlay(args):
    prof = _profile(args)
    img = cv2.imread(args.frame)
    if img is None:
        sys.exit('cannot read ' + args.frame)
    clock = SimClock(0)
    ags = agentmod.build(prof, ocr=args.ocr, clock=clock, skip=('audio', 'stream', 'motion'))
    world = World(clock=clock)
    runner = Runner(None, ags, world)
    for i in range(4):     # a few identical frames so the debounced readings settle
        clock.t = i * 0.5
        runner.step(Frame(img=img, t=clock.t, seq=i), respect_hz=False)
    out = img.copy()
    H, W = out.shape[:2]
    colors = {'minimap': (0, 255, 255), 'health': (0, 255, 0), 'armor': (255, 160, 0), 'wanted': (255, 255, 255),
              'help': (255, 0, 255), 'subtitle': (0, 200, 255), 'center': (0, 0, 255), 'money': (0, 255, 120), 'weapon': (200, 200, 200)}
    for name, (x, y, w, h) in prof.regions.items():
        c = colors.get(name, (255, 255, 0))
        p0, p1 = (int(x * W), int(y * H)), (int((x + w) * W), int((y + h) * H))
        cv2.rectangle(out, p0, p1, c, 2)
        cv2.putText(out, name, (p0[0] + 3, max(12, p0[1] - 4)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, c, 1, cv2.LINE_AA)
    s = world.summary()
    lines = ['mode %s  hud %s  health %s  armor %s  wanted %s' % (s.get('mode'), s.get('hud'), s.get('health'), s.get('armor'), s.get('wanted')),
             'route %s  enemies %s' % (s.get('route'), s.get('enemies')),
             'text %s' % s.get('text')]
    for i, line in enumerate(lines):
        cv2.putText(out, line[:140], (10, H - 70 + i * 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 4, cv2.LINE_AA)
        cv2.putText(out, line[:140], (10, H - 70 + i * 22), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
    dst = args.out or os.path.splitext(args.frame)[0] + '.overlay.png'
    cv2.imwrite(dst, out)
    print(json.dumps(s, indent=1, default=str))
    print('overlay written to', dst)


def cmd_render(args):
    """Write a synthetic frame from a JSON truth, e.g. '{"health": 0.5, "wanted": 3}' (tests and demos)."""
    t = synth.Truth(**json.loads(args.truth))
    cv2.imwrite(args.out, synth.render(t, _profile(args)))
    print(args.out)


def main(argv=None):
    ap = argparse.ArgumentParser(prog='saint_sense', description='Realtime perception agents for Saint.')
    ap.add_argument('--profile', default=None, help='HUD profile name or path (default: gta6 for real video, synthetic for synth/demo/render)')
    ap.add_argument('--ocr', default='auto', choices=['auto', 'windows', 'tesseract', 'none'])
    ap.add_argument('--width', type=int, default=960, help='frame width the agents work at')
    sub = ap.add_subparsers(dest='cmd', required=True)

    r = sub.add_parser('run')
    r.add_argument('--source', default='saintlink', help="saintlink[:url] | screen[:l,t,w,h] | file:<path> | synth")
    r.add_argument('--host', default='127.0.0.1')
    r.add_argument('--port', type=int, default=8792)
    r.add_argument('--fps', type=float, default=15)
    r.add_argument('--alerts', default=None, help='folder for a JPEG snapshot of every act-now/critical event')
    r.add_argument('--crops', default=None, help='folder for crops of on-screen text (useful with --ocr none)')
    r.add_argument('--yolo', default=None, help='YOLOv8 .onnx model: adds the objects agent')
    r.add_argument('--only', default=None, help='comma list of agents to run')
    r.add_argument('--min', type=int, default=1, help='lowest event priority to print')
    r.add_argument('--quiet', action='store_true')
    r.add_argument('--reflex', action='store_true', help='also run Saint Reflex in this process (fastest reactions)')
    r.add_argument('--arm', action='store_true', help='with --reflex: send to the console (default: dry run)')
    r.add_argument('--link', default=None, help='with --reflex: Saint Link URL for input (default: the saintlink source URL, else :8790)')
    r.add_argument('--controls', default='gta6', help='with --reflex: button map in saint_reflex/controls')
    r.add_argument('--goal', default=None, help='with --reflex: starting goal as JSON')
    r.add_argument('--reflex-port', type=int, default=8793)
    r.set_defaults(fn=cmd_run)

    p = sub.add_parser('replay')
    p.add_argument('path')
    p.add_argument('--fps', type=float, default=10)
    p.add_argument('--alerts', default=None)
    p.add_argument('--only', default=None)
    p.add_argument('--min', type=int, default=0)
    p.set_defaults(fn=cmd_replay)

    d = sub.add_parser('demo')
    d.add_argument('--seconds', type=float, default=30)
    d.add_argument('--fps', type=float, default=10)
    d.add_argument('--only', default=None)
    d.add_argument('--min', type=int, default=1)
    d.set_defaults(fn=cmd_demo)

    b = sub.add_parser('bench')
    b.add_argument('--only', default=None)
    b.set_defaults(fn=cmd_bench)

    o = sub.add_parser('overlay')
    o.add_argument('frame')
    o.add_argument('-o', '--out', default=None)
    o.set_defaults(fn=cmd_overlay)

    rd = sub.add_parser('render')
    rd.add_argument('out')
    rd.add_argument('truth', nargs='?', default='{}')
    rd.set_defaults(fn=cmd_render)

    args = ap.parse_args(argv)
    args.fn(args)


if __name__ == '__main__':
    main()
