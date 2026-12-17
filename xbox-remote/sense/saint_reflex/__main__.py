"""Saint Reflex command line.

  python -m saint_reflex run [--sense http://127.0.0.1:8792] [--link http://127.0.0.1:8790] [--arm]
        reflexes as their own process, reading Saint Sense over HTTP (API on :8793)
  python -m saint_reflex sim [--seconds 40]
        the closed-loop simulator: watch every reflex fire on a scripted synthetic game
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
    w = sub.add_parser('watch')
    w.add_argument('--host', default='127.0.0.1')
    w.add_argument('--port', type=int, default=8793)
    args = ap.parse_args(argv)
    {'run': cmd_run, 'sim': cmd_sim, 'watch': cmd_watch}[args.cmd](args)


if __name__ == '__main__':
    sys.exit(main())
