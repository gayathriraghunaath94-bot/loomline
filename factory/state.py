"""The factory's single source of truth: what it is doing, saved for the control screen."""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

from .util import scrub, stamp


class State:
    def __init__(self, run_dir: Path, stages: list[str]):
        self.run_dir = run_dir
        run_dir.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._listeners = []
        self.data = {
            "stages": stages,
            "stage": stages[0],
            "status": "working",
            "now": "Starting up",
            "progress": {"done": 0, "total": 0},
            "tests": {"passed": 0, "failed": 0},
            "agents_active": 0,
            "human_interventions": 0,
            "links": {},
            "usage": {"llm_calls": 0, "by_model": {}},
            "questions": [],
            "decisions": [],
            "jobs": [],
            "feed": [],
            "started_at": time.time(),
        }
        self._save()

    def on_change(self, fn):
        """fn(kind) is called after a stage or status change."""
        self._listeners.append(fn)

    def snapshot(self) -> dict:
        with self._lock:
            return json.loads(json.dumps(self.data))

    def set(self, **fields):
        notify = None
        with self._lock:
            if "stage" in fields and fields["stage"] != self.data["stage"]:
                notify = "stage_change"
            if "status" in fields and fields["status"] != self.data["status"]:
                notify = notify or "status_change"
            if isinstance(fields.get("now"), str):
                fields["now"] = scrub(fields["now"])  # "now" is shown on the public big screen
            self.data.update(fields)
            if "now" in fields:
                self._feed(fields["now"])
            self._save()
        if notify:
            for fn in self._listeners:
                try:
                    fn(notify)
                except Exception:  # noqa: BLE001 - a reporting problem must never stop the factory
                    pass

    def bump(self, key: str, by: int = 1):
        with self._lock:
            self.data[key] = self.data.get(key, 0) + by
            self._save()

    def add_usage(self, model: str, inp: int, out: int, cached: int = 0):
        with self._lock:
            u = self.data["usage"]
            u["llm_calls"] += 1
            m = u["by_model"].setdefault(model, {"input_tokens": 0, "output_tokens": 0, "cache_read_tokens": 0})
            m["input_tokens"] += inp
            m["output_tokens"] += out
            m["cache_read_tokens"] += cached
            self._save()

    def decide(self, question: str, choice: str, why: str, by: str = "factory"):
        with self._lock:
            self.data["decisions"].append({"at": stamp(), "question": scrub(question), "choice": scrub(choice),
                                           "why": scrub(why), "by": by})
            self._feed(f"Decision: {choice}")
            self._save()

    def log(self, line: str):
        with self._lock:
            self._feed(line)
            self._save()

    def _feed(self, line: str):
        line = scrub(line)
        self.data["feed"].append({"at": stamp(), "text": line[:300]})
        self.data["feed"] = self.data["feed"][-200:]
        with open(self.run_dir / "events.log", "a") as f:
            f.write(f"{stamp()}  {line}\n")

    def _save(self):
        tmp = self.run_dir / "state.json.tmp"
        tmp.write_text(json.dumps(self.data, indent=2))
        tmp.replace(self.run_dir / "state.json")
