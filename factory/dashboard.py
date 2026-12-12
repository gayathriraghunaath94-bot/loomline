"""The control screen: a local web page to watch the factory and answer its questions.

Serves control-screen/index.html, the live state at /state.json, screenshots from the
app repo at /shots/..., and takes answers at POST /answer. Only listens on 127.0.0.1.
"""
from __future__ import annotations

import json
import mimetypes
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

from .desk import answer
from .util import ROOT


def latest_run_dir() -> Path | None:
    runs = sorted((ROOT / "runs").glob("*/state.json"))
    return runs[-1].parent if runs else None


def make_handler(run_dir_fn, workspace: Path):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def _send(self, code: int, body: bytes, ctype: str):
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):
            run_dir = run_dir_fn()
            if self.path in ("/", "/index.html"):
                return self._send(200, (ROOT / "control-screen" / "index.html").read_bytes(), "text/html; charset=utf-8")
            if self.path.startswith("/state.json"):
                if not run_dir:
                    return self._send(200, b'{"empty": true}', "application/json")
                return self._send(200, (run_dir / "state.json").read_bytes(), "application/json")
            if self.path.startswith("/shots/"):
                rel = Path(unquote(self.path[len("/shots/"):]))
                target = (workspace / "factory-logs" / rel).resolve()
                base = (workspace / "factory-logs").resolve()
                if base in target.parents and target.is_file():
                    return self._send(200, target.read_bytes(), mimetypes.guess_type(str(target))[0] or "image/png")
            self._send(404, b"not found", "text/plain")

        def do_POST(self):
            run_dir = run_dir_fn()
            if self.path == "/answer" and run_dir:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                qid, text = str(body.get("id", "")), str(body.get("answer", "")).strip()
                if qid.startswith("q") and qid[1:].isdigit() and text:
                    answer(run_dir, qid, text)
                    return self._send(200, b'{"ok": true}', "application/json")
            self._send(400, b'{"ok": false}', "application/json")

    return Handler


def serve(port: int, workspace: Path, run_dir: Path | None = None, background: bool = False):
    fn = (lambda: run_dir) if run_dir else latest_run_dir
    server = ThreadingHTTPServer(("127.0.0.1", port), make_handler(fn, workspace))
    if background:
        threading.Thread(target=server.serve_forever, daemon=True, name="dashboard").start()
    else:
        print(f"Control screen: http://127.0.0.1:{port}")
        server.serve_forever()
    return server
