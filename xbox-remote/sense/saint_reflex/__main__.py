"""Saint Reflex command line.

  python -m saint_reflex run [--sense http://127.0.0.1:8792] [--link http://127.0.0.1:8790] [--arm]
        reflexes as their own process, reading Saint Sense over HTTP (API on :8793)
  python -m saint_reflex sim [--seconds 40]
        the closed-loop simulator: watch every reflex fire on a scripted synthetic game
  python -m saint_reflex shadow [--sense http://127.0.0.1:8792] [--out DIR] [--minutes 10]
        dry run against the live game with no pad at all: logs decisions and saves annotated frames
  python -m saint_reflex watch [--port 8793]
        print each reflex decision as it happens

The fastest setup runs the reflexes inside Saint Sense instead (no HTTP hop):
  python -m saint_sense run --source saintlink --reflex [--arm]

Without --arm nothing is sent to the console: every decision is still made and shown.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request

from .engine import Engine, HttpSenses, load_controls
from .pad import SaintLinkPad
from .server import serve_in_background


def cmd_run(args):
    pad = SaintLinkPad(args.link) if args.link else None
    eng = Engine(HttpSenses(args.sense), controls=load_controls(args.controls), live_pad=pad, armed=args.arm)
    if args.goal:
        eng.set_goal(**json.loads(args.goal))
    eng.start()
    serve_in_background(eng, args.host, args.port)
    print('Saint Reflex on http://%s:%d  senses=%s  link=%s  %s' % (
        args.host, args.port, args.sense, args.link or '-', 'ARMED: sending to the console' if eng.armed else 'dry run (not sending; --arm to send)'), flush=True)
    watch_loop(eng.events_since, args.quiet)


def watch_loop(events_since, quiet=False):
    last = 0
    try:
        while True:
            time.sleep(0.25)
            for n in events_since(last):
                last = n['seq']
                if not quiet:
                    print(fmt(n), flush=True)
    except KeyboardInterrupt:
        pass


def fmt(n: dict) -> str:
    if n['kind'] == 'channel':
        return '%.2f  %-16s %-15s %s' % (n['t'], n['input'], n['by'] or '-', n.get('why') or '')
    return '%.2f  %s %s' % (n['t'], n['kind'], json.dumps({k: v for k, v in n.items() if k not in ('seq', 't', 'kind')}))


def cmd_watch(args):
    base = 'http://%s:%d' % (args.host, args.port)

    def since(seq):
        with urllib.request.urlopen('%s/reflex/log?since=%d' % (base, seq), timeout=3) as r:
            return json.loads(r.read())['log']
    watch_loop(since)


def cmd_shadow(args):
    """Dry run against a live Saint Sense, recording what the reflexes would do next to what was on screen.

    No pad exists in this mode, so nothing can reach the console. Writes OUT/decisions.jsonl (every change of
    which reflex owns which input, plus a state line every few seconds) and OUT/frames/*.jpg with the
    decisions written on the frame.
    """
    import os
    import cv2
    import numpy as np
    eng = Engine(HttpSenses(args.sense), controls=load_controls(args.controls), live_pad=None, armed=False)
    if args.goal:
        eng.set_goal(**json.loads(args.goal))
    eng.start()
    os.makedirs(os.path.join(args.out, 'frames'), exist_ok=True)
    log = open(os.path.join(args.out, 'decisions.jsonl'), 'a', encoding='utf-8')
    end = time.time() + args.minutes * 60
    last, last_snap, n = 0, 0.0, 0
    print('shadowing %s for %.0f min -> %s (dry run, no pad: nothing is sent)' % (args.sense, args.minutes, args.out), flush=True)
    try:
        while time.time() < end:
            time.sleep(0.2)
            changed = eng.events_since(last)
            for e in changed:
                last = e['seq']
                log.write(json.dumps(e) + '\n')
            now = time.time()
            if (changed and now - last_snap >= 1.0) or now - last_snap >= args.every:
                last_snap = now
                summ = eng.summary()
                st = eng.state
                log.write(json.dumps({'t': round(now, 3), 'kind': 'state', 'sense': {k: st.get(k) for k in (
                    'mode', 'hud', 'health', 'wanted', 'route', 'compass', 'enemies', 'text', 'threat', 'stream')},
                    'channels': summ['channels'], 'held': summ['held'], 'mem': summ['mem']}, default=str) + '\n')
                log.flush()
                try:
                    with urllib.request.urlopen(args.sense.rstrip('/') + '/sense/frame', timeout=3) as r:
                        img = cv2.imdecode(np.frombuffer(r.read(), np.uint8), cv2.IMREAD_COLOR)
                except Exception:  # noqa: BLE001
                    img = None
                if img is not None:
                    lines = ['%s -> %s: %s' % (k, v['by'], v['why']) for k, v in sorted(summ['channels'].items())] or ['(hands off: nothing held)']
                    lines.insert(0, 'mode=%s health=%s wanted=%s route=%s' % (st.get('mode'), st.get('health'), st.get('wanted'), (st.get('route') or {}).get('bearing')))
                    for i, line in enumerate(lines[:12]):
                        y = 24 + 22 * i
                        cv2.putText(img, line[:110], (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (0, 0, 0), 4, cv2.LINE_AA)
                        cv2.putText(img, line[:110], (10, y), cv2.FONT_HERSHEY_SIMPLEX, 0.55, (255, 255, 255), 1, cv2.LINE_AA)
                    n += 1
                    cv2.imwrite(os.path.join(args.out, 'frames', '%05d.jpg' % n), img, [cv2.IMWRITE_JPEG_QUALITY, 80])
    except KeyboardInterrupt:
        pass
    finally:
        eng.stop()
        summ = eng.summary()
        with open(os.path.join(args.out, 'summary.json'), 'w', encoding='utf-8') as f:
            json.dump(summ, f, indent=1, default=str)
        print(json.dumps({k: summ[k] for k in ('reflexes', 'reaction_ms', 'step_ms', 'prompts', 'last_error')}, indent=1, default=str))


def cmd_sim(args):
    from . import sim
    r = sim.run(seconds=args.seconds, verbose=not args.quiet)
    print(json.dumps(sim.report(r), indent=1))


def main(argv=None):
    ap = argparse.ArgumentParser(prog='saint_reflex', description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    r = sub.add_parser('run')
    r.add_argument('--sense', default='http://127.0.0.1:8792')
    r.add_argument('--link', default='http://127.0.0.1:8790', help="Saint Link URL; '' for none (dry run only)")
    r.add_argument('--arm', action='store_true', help='send to the console (default: dry run)')
    r.add_argument('--controls', default='gta6')
    r.add_argument('--goal', help='starting goal as JSON, e.g. \'{"vehicle": true, "combat": "never"}\'')
    r.add_argument('--host', default='127.0.0.1')
    r.add_argument('--port', type=int, default=8793)
    r.add_argument('--quiet', action='store_true')
    s = sub.add_parser('sim')
    s.add_argument('--seconds', type=float, default=40.0)
    s.add_argument('--quiet', action='store_true')
    sh = sub.add_parser('shadow', help='dry run against a live Saint Sense, recording decisions and annotated frames')
    sh.add_argument('--sense', default='http://127.0.0.1:8792')
    sh.add_argument('--out', default='reflex-shadow')
    sh.add_argument('--minutes', type=float, default=10)
    sh.add_argument('--every', type=float, default=5, help='seconds between state snapshots when nothing changes')
    sh.add_argument('--controls', default='gta6')
    sh.add_argument('--goal', default=None)
    w = sub.add_parser('watch')
    w.add_argument('--host', default='127.0.0.1')
    w.add_argument('--port', type=int, default=8793)
    args = ap.parse_args(argv)
    {'run': cmd_run, 'sim': cmd_sim, 'watch': cmd_watch, 'shadow': cmd_shadow}[args.cmd](args)


if __name__ == '__main__':
    sys.exit(main())
