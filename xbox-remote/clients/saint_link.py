"""Tiny client for Saint Link's control API (stdlib only).

    from saint_link import SaintLink
    link = SaintLink()                  # http://127.0.0.1:8790
    link.ensure_streaming()             # connects (and wakes the console) if needed
    link.press("A")
    link.stick("left", 0, -1); link.release()
    open("frame.jpg", "wb").write(link.frame())

Exit-code style helper for gametime.py:  python saint_link.py check
  0 streaming, 1 not streaming, 3 Saint Link not running
"""
import json
import sys
import time
import urllib.request
import urllib.error


class SaintLinkError(RuntimeError):
    pass


class SaintLink:
    def __init__(self, base="http://127.0.0.1:8790", timeout=10):
        self.base = base.rstrip("/")
        self.timeout = timeout

    def _req(self, method, path, body=None, raw=False, timeout=None):
        data = json.dumps(body).encode() if body is not None else (b"{}" if method == "POST" else None)
        req = urllib.request.Request(self.base + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout or self.timeout) as r:
                payload = r.read()
        except urllib.error.HTTPError as e:
            detail = e.read().decode(errors="replace")
            raise SaintLinkError(f"{method} {path} -> {e.code}: {detail[:300]}")
        except urllib.error.URLError as e:
            raise SaintLinkError(f"Saint Link not reachable at {self.base}: {e.reason}")
        return payload if raw else json.loads(payload or b"null")

    def status(self):
        return self._req("GET", "/saint/status")

    def stats(self):
        return self._req("GET", "/saint/stats")

    def connect(self, timeout=240):
        return self._req("POST", "/saint/connect", timeout=timeout)

    def disconnect(self):
        return self._req("POST", "/saint/disconnect")

    def press(self, button, ms=80):
        return self._req("POST", "/saint/press", {"button": button, "ms": ms})

    def set(self, name, value):
        return self._req("POST", "/saint/set", {"name": name, "value": value})

    def stick(self, side, x, y):
        return self._req("POST", "/saint/stick", {"side": side, "x": x, "y": y})

    def release(self):
        return self._req("POST", "/saint/release")

    def frame(self):
        return self._req("GET", "/saint/frame", raw=True)

    def ensure_streaming(self, timeout=240):
        """Return the status once streaming; raise with the reason otherwise."""
        s = self.status()
        if s.get("state") == "streaming":
            return s
        if s.get("state") not in ("finding", "waking", "provisioning", "connecting", "reconnecting"):
            self.connect(timeout=timeout)
        until = time.time() + timeout
        while time.time() < until:
            s = self.status()
            if s.get("state") == "streaming":
                return s
            if s.get("state") in ("failed", "stopped"):
                break
            time.sleep(1)
        raise SaintLinkError(f"not streaming: {s.get('state')} {s.get('lastError') or s.get('detail')}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "check"
    link = SaintLink()
    try:
        if cmd == "check":
            s = link.status()
            print(json.dumps({k: s.get(k) for k in ("state", "detail", "lastError", "console", "streamingSeconds")}))
            sys.exit(0 if s.get("state") == "streaming" else 1)
        elif cmd == "go":
            print(json.dumps(link.ensure_streaming()["console"]))
        elif cmd == "stats":
            print(json.dumps(link.stats(), indent=2))
        else:
            print(__doc__)
    except SaintLinkError as e:
        print(str(e))
        sys.exit(3)
