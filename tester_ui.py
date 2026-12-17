"""Opens the tester's page. Run this from PyCharm ("Tester UI") and leave it running.

  python tester_ui.py [--port 8765] [--no-open]

The page is only reachable from this computer.
"""
import argparse
import json
import os
import re
import sys
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from agent.service import Busy, FormError, Service, has_claude

PAGE = Path(__file__).resolve().parent / "web" / "index.html"
FILE_TYPES = {".html": "text/html; charset=utf-8", ".png": "image/png", ".zip": "application/zip"}
MAX_BODY = 200_000


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = os.name != "nt"  # on Windows it would let two copies share the port

    def __init__(self, port, service):
        super().__init__(("127.0.0.1", port), Handler)
        self.service = service
        self.hosts = {f"127.0.0.1:{self.server_port}", f"localhost:{self.server_port}"}

    @property
    def url(self):
        return f"http://127.0.0.1:{self.server_port}/"


class Handler(BaseHTTPRequestHandler):
    def _send(self, status, body, kind="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                                                    "frame-ancestors 'none'")
        self.end_headers()
        self.wfile.write(body)

    def _allowed(self):
        """Keep other websites open in the same browser from using the agent."""
        origin = self.headers.get("Origin")
        if self.headers.get("Host") in self.server.hosts and (
                origin is None or origin.removeprefix("http://") in self.server.hosts):
            return True
        self._send(403, {"message": "Only this computer can use the agent."})
        return False

    def do_GET(self):
        if not self._allowed():
            return
        service, path = self.server.service, self.path.split("?")[0]
        if path == "/":
            return self._send(200, PAGE.read_bytes(), FILE_TYPES[".html"])
        if path == "/api/info":
            return self._send(200, {"claude": has_claude(), "running": service.running(), "recent": service.recent(),
                                    "suites": service.saved_tests()})
        if match := re.fullmatch(r"/api/runs/([\d-]+)", path):
            run = service.view(match[1])
            return self._send(200, run) if run else self._send(404, {"message": "That run no longer exists."})
        if match := re.fullmatch(r"/runs/([\d-]+)/([\w-]+(\.html|\.png|\.zip))", path):
            file = service.folder / match[1] / match[2]
            if file.is_file():
                return self._send(200, file.read_bytes(), FILE_TYPES[match[3]])
        self._send(404, {"message": "Not found."})

    def do_POST(self):
        if not self._allowed():
            return
        service = self.server.service
        try:
            length = int(self.headers.get("Content-Length", 0))
            if self.headers.get("Content-Type") != "application/json" or not 0 <= length <= MAX_BODY:
                raise ValueError
            data = json.loads(self.rfile.read(length))
            if not isinstance(data, dict):
                raise ValueError
        except ValueError:
            return self._send(400, {"message": "The request could not be read."})
        try:
            if self.path == "/api/runs":
                return self._send(201, {"id": service.start(data)})
            if match := re.fullmatch(r"/api/runs/([\d-]+)/stop", self.path):
                service.stop(match[1])
                return self._send(200, {})
            if match := re.fullmatch(r"/api/runs/([\d-]+)/save", self.path):
                return self._send(200, {"file": service.save(match[1], data.get("name"))})
        except FormError as e:
            return self._send(400, {"field": e.field, "message": str(e)})
        except Busy as e:
            return self._send(409, {"message": str(e)})
        self._send(404, {"message": "Not found."})

    def log_message(self, *args):
        pass


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--no-open", action="store_true", help="don't open the page in a browser")
    args = parser.parse_args()
    try:
        server = Server(args.port, Service())
    except OSError:
        sys.exit(f"Port {args.port} is in use. The tester UI may already be running at "
                 f"http://127.0.0.1:{args.port}/. Otherwise choose another port with --port.")
    print(f"Tester UI: {server.url}\nKeep this running while you test. Stop it here to close the UI.", flush=True)
    if not args.no_open:
        webbrowser.open(server.url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
