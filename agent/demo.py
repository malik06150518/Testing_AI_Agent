"""Serves demo_app/ on this computer. DEMO_BUG=login or DEMO_BUG=total plants a bug in it."""
import os
import threading
from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent / "demo_app"


class _Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, bug="", **kwargs):
        self.bug = bug
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def do_GET(self):
        if self.path.split("?")[0] != "/login.html":
            return super().do_GET()
        page = (ROOT / "login.html").read_text(encoding="utf-8").replace("__BUG__", self.bug).encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        self.wfile.write(page)

    def log_message(self, *args):
        pass


@contextmanager
def demo_server(bug=None, port=0):
    bug = os.environ.get("DEMO_BUG", "") if bug is None else bug
    if bug not in ("", "login", "total"):
        raise ValueError(f"unknown DEMO_BUG {bug!r}; use login or total")
    server = ThreadingHTTPServer(("127.0.0.1", port), partial(_Handler, bug=bug))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        yield f"http://127.0.0.1:{server.server_port}/login.html"
    finally:
        server.shutdown()
        server.server_close()
