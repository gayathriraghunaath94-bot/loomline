"""Reports to the event's big screen (Factory Floor).

Rules from the reporting guide, all handled here:
  * pipeline message with our stage names at the start
  * heartbeat every 60 s on its own timer, outside the agent loop
  * an extra message straight away when the stage or status changes
  * done at the end (compulsory)
  * 5 s timeout, never raise, stay under 30 messages a minute
"""
from __future__ import annotations

import json
import threading
import time
import urllib.request
from collections import deque

from .state import State

USER_AGENT = "loomline-factory/1.0"


class Reporter:
    def __init__(self, url: str, token: str, state: State, interval: int = 60):
        self.url = url.rstrip("/") + "/v1/events" if url and not url.rstrip("/").endswith("/v1/events") else url
        self.token = token
        self.state = state
        self.interval = interval
        self.sent = deque()
        self.last_reply = None
        self.finished = False  # once "done" is sent, never another status (a "working" would undo the finish time)
        self._lock = threading.Lock()
        self._stop = threading.Event()
        state.on_change(lambda kind: self.heartbeat(kind))

    @property
    def enabled(self) -> bool:
        return bool(self.url and self.token)

    def send(self, event: dict) -> int | None:
        """POST one event. Returns the HTTP status, or None if it did not go out."""
        if not self.enabled:
            return None
        with self._lock:  # the timer thread and the main loop both send
            now = time.time()
            while self.sent and now - self.sent[0] > 60:
                self.sent.popleft()
            if len(self.sent) >= 25 and event.get("type") not in ("done", "pipeline"):
                return None  # keep head-room under the 30/min limit
            self.sent.append(now)
        try:
            body = json.dumps(event).encode()
            if len(body) > 32_000:
                event.pop("now", None)
                body = json.dumps(event).encode()
            req = urllib.request.Request(self.url, data=body, method="POST", headers={
                "Authorization": f"Bearer {self.token}",
                "Content-Type": "application/json",
                "User-Agent": USER_AGENT,  # the floor sits behind Cloudflare, which blocks Python's default (1010)
            })
            with urllib.request.urlopen(req, timeout=5) as r:
                self.last_reply = r.read(2000).decode("utf-8", "replace")
                return r.status
        except urllib.error.HTTPError as e:
            self.last_reply = e.read(2000).decode("utf-8", "replace")
            return e.code
        except Exception:  # noqa: BLE001 - a missed report must never stop the factory
            return None

    def _usage(self, s: dict) -> dict:
        return {
            "llm_calls": s["usage"]["llm_calls"],
            "by_model": [dict(model=m, **v) for m, v in s["usage"]["by_model"].items()],
        }

    def pipeline(self):
        s = self.state.snapshot()
        return self.send({"type": "pipeline", "stages": s["stages"], "stage": s["stage"]})

    def heartbeat(self, kind: str = "heartbeat"):
        if self.finished:
            return None
        s = self.state.snapshot()
        event = {
            "type": "stage_change" if kind == "stage_change" else "heartbeat",
            "stage": s["stage"],
            "status": s["status"] if s["status"] != "done" else "working",
            "now": s["now"][:200],
            "progress": s["progress"],
            "tests": s["tests"],
            "agents_active": s["agents_active"],
            "human_interventions": s["human_interventions"],
            "usage": self._usage(s),
        }
        if s["links"]:
            event["links"] = dict(list(s["links"].items())[:5])
        if s["status"] == "done":
            return None  # never undo a finish time with a "working" heartbeat
        return self.send(event)

    def done(self, message: str):
        self.finished = True  # set first, so the timer thread cannot slip a "working" in after it
        s = self.state.snapshot()
        event = {"type": "done", "status": "done", "message": message[:200], "usage": self._usage(s),
                 "tests": s["tests"], "human_interventions": s["human_interventions"]}
        if s["links"]:
            event["links"] = dict(list(s["links"].items())[:5])
        return self.send(event)

    def intervention(self, message: str):
        s = self.state.snapshot()
        return self.send({"type": "human_intervention", "message": message[:200],
                          "human_interventions": s["human_interventions"]})

    def start_timer(self):
        def loop():
            while not self._stop.wait(self.interval):
                try:
                    self.heartbeat()
                except Exception:  # noqa: BLE001
                    pass
        threading.Thread(target=loop, daemon=True, name="heartbeat").start()

    def stop(self):
        self._stop.set()
