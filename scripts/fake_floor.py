"""A stand-in for the event's big screen, on this machine. Practise reporting without touching the real one.

    python3 scripts/fake_floor.py            # listens on http://127.0.0.1:8787
    FLOOR_URL=http://127.0.0.1:8787 FLOOR_TOKEN=ft_local python3 -m factory run ...

Every message is printed with the seconds since the one before, and saved to runs/fake-floor.jsonl.
The real screen marks a team STALLED after 180 s without a message; gaps over that are flagged.
"""
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
LOG = ROOT / "runs" / "fake-floor.jsonl"
last = [None]


class Floor(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        ok = self.path == "/v1/events" and (self.headers.get("Authorization") or "").startswith("Bearer ")
        try:
            event = json.loads(raw)
        except ValueError:
            event, ok = {}, False
        now = time.time()
        gap = None if last[0] is None else now - last[0]
        last[0] = now
        LOG.parent.mkdir(exist_ok=True)
        with open(LOG, "a") as f:
            f.write(json.dumps({"t": now, "gap": gap, "bytes": len(raw), **event}) + "\n")
        flag = "  <-- over 180 s: the real screen would show STALLED" if gap and gap > 180 else ""
        print(f"{time.strftime('%H:%M:%S')}  +{gap or 0:5.0f}s  {event.get('type', '?'):12} "
              f"{event.get('stage', ''):12} {event.get('status', ''):16} {str(event.get('now', ''))[:60]}{flag}",
              flush=True)
        body = json.dumps({"ok": ok}).encode()
        self.send_response(202 if ok else 400)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8787
    print(f"Fake floor on http://127.0.0.1:{port}  (log: runs/fake-floor.jsonl)", flush=True)
    ThreadingHTTPServer(("127.0.0.1", port), Floor).serve_forever()
