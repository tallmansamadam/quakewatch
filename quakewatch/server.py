"""Local dashboard: one HTML page, its data, and (live only) its settings."""
import ipaddress
import json
import logging
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import places

log = logging.getLogger("quakewatch")
PAGE = Path(__file__).with_name("dashboard.html")
JSON = "application/json"


def serve(state, host="127.0.0.1", port=8765, change=None, recent=None):
    """Start the dashboard in the background. state() returns a JSON-able dict.

    change(dict) applies settings and raises ValueError for bad ones. Only pages
    from this dashboard, opened on this computer, may call it.
    """

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            url = urllib.parse.urlsplit(self.path)
            if url.path == "/":
                self._send(200, "text/html; charset=utf-8", PAGE.read_bytes())
            elif url.path == "/api/state":
                self._json(state())
            elif url.path == "/api/places":
                query = urllib.parse.parse_qs(url.query)
                line = query.get("line", [""])[0]
                self._json(places.on_line(int(line)) if line.isascii() and line.isdigit()
                           else places.search(query.get("q", [""])[0][:80]))
            elif url.path == "/api/recent" and recent:
                self._json(recent())
            elif url.path == "/faults.json":
                self._send(200, JSON, places.packed("faults"), gzipped=True)
            else:
                self._send(404, "text/plain", b"not found")

        def do_POST(self):
            if self.path != "/api/settings" or not change:
                return self._send(404, "text/plain", b"not found")
            if not self._trusted():
                return self._send(403, "text/plain", b"not allowed")
            try:
                size = int(self.headers.get("Content-Length", 0))
                if not 0 < size <= 4096:
                    raise ValueError("bad size")
                body = json.loads(self.rfile.read(size))
                if not isinstance(body, dict):
                    raise ValueError("not an object")
                change(body)
            except (ValueError, AttributeError, TypeError) as e:
                return self._send(400, "text/plain; charset=utf-8", str(e).encode())
            self._json(state())

        def _trusted(self):
            """Another website must not be able to change what sets off the alarm."""
            address = self.headers.get("Host", "")
            name = urllib.parse.urlsplit("//" + address).hostname
            origin = self.headers.get("Origin")
            return (ipaddress.ip_address(self.client_address[0]).is_loopback
                    and name in ("127.0.0.1", "localhost", "::1")
                    and origin in (None, "http://" + address)
                    and self.headers.get_content_type() == JSON)

        def _json(self, value):
            self._send(200, JSON, json.dumps(value).encode())

        def _send(self, code, kind, body, gzipped=False):
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            if gzipped:
                self.send_header("Content-Encoding", "gzip")
            self.end_headers()
            try:
                self.wfile.write(body)
            except ConnectionError:
                pass

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server
