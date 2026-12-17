"""Saint Sense HTTP API (127.0.0.1:8792 by default). Stdlib only.

  GET /sense/state                         the compact summary Saint reads every decision
  GET /sense/full                          every agent's latest raw reading
  GET /sense/events?since=0&min=0          events after a sequence number (min = lowest priority)
  GET /sense/wait?since=N&min=2&types=a,b&timeout=30
                                           block until a matching event arrives (replaces alert_watch.py)
  GET /sense/agents                        each agent's rate, cost per run and freshness
  GET /sense/frame                         the newest frame the agents saw (JPEG)
  GET /sense/health                        ok + frames in + agent errors
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

import cv2


def make_server(world, runner, host: str = '127.0.0.1', port: int = 8792):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _json(self, obj, code=200):
            body = json.dumps(obj, default=str).encode()
            self.send_response(code)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            u = urlparse(self.path)
            q = {k: v[-1] for k, v in parse_qs(u.query).items()}
            since = int(q.get('since', 0) or 0)
            minp = int(q.get('min', 0) or 0)
            types = set(filter(None, q.get('types', '').split(','))) or None
            try:
                if u.path == '/sense/state':
                    return self._json(world.summary())
                if u.path == '/sense/full':
                    return self._json({a: r for a, r in world.readings.items()})
                if u.path == '/sense/events':
                    return self._json({'last': world.seq, 'events': world.since(since, minp, types)})
                if u.path == '/sense/wait':
                    if since < 0:
                        since = world.seq          # since=-1: only what happens from now on
                    ev = world.wait(since, minp, types, float(q.get('timeout', 30)))
                    return self._json({'last': world.seq, 'events': ev, 'timed_out': not ev, 'state': world.summary()})
                if u.path == '/sense/agents':
                    return self._json({'agents': world.agents(), 'errors': runner.errors if runner else {}})
                if u.path == '/sense/frame':
                    f = world.latest_frame
                    if f is None:
                        return self._json({'error': 'no frame yet'}, 503)
                    ok, buf = cv2.imencode('.jpg', f.img, [cv2.IMWRITE_JPEG_QUALITY, 85])
                    self.send_response(200)
                    self.send_header('Content-Type', 'image/jpeg')
                    self.send_header('Content-Length', str(len(buf)))
                    self.end_headers()
                    self.wfile.write(buf.tobytes())
                    return None
                if u.path in ('/sense/health', '/'):
                    return self._json({'ok': True, 'frames_in': runner.frames_in if runner else None,
                                       'errors': runner.errors if runner else {}, 'source': getattr(runner.source, 'name', None) if runner else None})
                return self._json({'error': 'unknown path', 'see': __doc__}, 404)
            except BrokenPipeError:
                return None

    srv = ThreadingHTTPServer((host, port), H)
    srv.daemon_threads = True
    return srv


def serve_in_background(world, runner, host='127.0.0.1', port=8792):
    srv = make_server(world, runner, host, port)
    th = threading.Thread(target=srv.serve_forever, name='http', daemon=True)
    th.start()
    return srv
