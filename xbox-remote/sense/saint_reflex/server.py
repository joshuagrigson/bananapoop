"""Saint Reflex HTTP API (127.0.0.1:8793 by default). Stdlib only. This is how Claude, the slow brain, steers the fast one.

  GET  /reflex/state                     armed?, goal, who owns each pad input and why, reaction times
  GET  /reflex/log?since=N               decisions: which reflex took which input, goal changes, reconnects
  POST /reflex/goal   {"follow_route": true, "combat": "defend", "vehicle": true, "speed": 0.8, ...}
  POST /reflex/arm    {"on": true}       send to the console (off = dry run: decide and log, send nothing)
  POST /reflex/pause  {"on": true}       hands off everything except /reflex/do
  POST /reflex/do     {"press": "A"} | {"hold": {"move": [0, -1], "throttle": 1}, "secs": 1.5} | {"release": true}
  GET  /reflex/health
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse


def make_server(engine, host: str = '127.0.0.1', port: int = 8793):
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

        def _body(self) -> dict:
            n = int(self.headers.get('Content-Length') or 0)
            return json.loads(self.rfile.read(n) or b'{}') if n else {}

        def do_GET(self):  # noqa: N802
            u = urlparse(self.path)
            q = {k: v[-1] for k, v in parse_qs(u.query).items()}
            if u.path == '/reflex/state':
                return self._json(engine.summary())
            if u.path == '/reflex/log':
                return self._json({'last': engine.log_seq, 'log': engine.events_since(int(q.get('since', 0) or 0))})
            if u.path in ('/reflex/health', '/'):
                return self._json({'ok': True, 'armed': engine.armed, 'steps': engine.steps, 'error': engine.last_error})
            return self._json({'error': 'not found'}, 404)

        def do_POST(self):  # noqa: N802
            u = urlparse(self.path)
            try:
                b = self._body()
                if u.path == '/reflex/goal':
                    return self._json({'goal': engine.set_goal(**b), 'vehicle': engine.mem.get('vehicle')})
                if u.path == '/reflex/arm':
                    return self._json({'armed': engine.arm(bool(b.get('on', True)))})
                if u.path == '/reflex/pause':
                    return self._json({'goal': engine.set_goal(paused=bool(b.get('on', True)))})
                if u.path == '/reflex/do':
                    engine.override(hold=b.get('hold'), press=b.get('press'), secs=float(b.get('secs', 0.5)), release=bool(b.get('release')))
                    return self._json({'held': engine.pad.state})
                return self._json({'error': 'not found'}, 404)
            except (KeyError, ValueError, RuntimeError, TypeError) as e:
                return self._json({'error': str(e)}, 400)

    return ThreadingHTTPServer((host, port), H)


def serve_in_background(engine, host: str = '127.0.0.1', port: int = 8793):
    srv = make_server(engine, host, port)
    threading.Thread(target=srv.serve_forever, name='reflex-http', daemon=True).start()
    return srv
