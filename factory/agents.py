"""Runs one agent (one role) through the coding harness and keeps the trail.

Every call writes two files into factory-logs/<job>/ inside the app repo:
  NN-<station>-<role>.prompt.md   what the agent was asked
  NN-<station>-<role>.reply.md    what it answered
"""
from __future__ import annotations

import json
import os
import shlex
import threading
import time
from pathlib import Path

from .state import State
from . import meter
from .util import ROOT, run, scrub, scrub_paths, write

ROLE_DIR = ROOT / "agents"


_config_lock = threading.Lock()


def write_harness_config(workspace: Path, model: str, meter_port: int, context: int = 131072,
                         output: int = 16384) -> None:
    """Point OpenCode at the meter. The file sits in the app folder but is git-excluded,
    so it never reaches a commit. Format checked against OpenCode 1.19 (`opencode models`)."""
    provider, _, model_id = model.partition("/")
    cfg = {
        "$schema": "https://opencode.ai/config.json",
        "model": model,
        "provider": {
            provider: {
                "npm": "@ai-sdk/openai-compatible",
                "name": "Event model via the Loomline meter",
                "options": {
                    "baseURL": f"http://127.0.0.1:{meter_port}/v1",
                    "apiKey": "{env:LOOMLINE_METER_KEY}",
                },
                "models": {model_id: {"name": model_id, "limit": {"context": context, "output": output}}},
            }
        },
    }
    text = json.dumps(cfg, indent=2)
    target = workspace / "opencode.json"
    with _config_lock:
        if not target.is_file() or target.read_text() != text:
            # Written whole and swapped in, so an agent starting at the same moment never reads half a file.
            tmp = workspace / f".opencode.json.{threading.get_ident()}.tmp"
            write(tmp, text)
            os.replace(tmp, target)
        exclude_local_files(workspace)


def exclude_local_files(workspace: Path) -> None:
    """Keep the factory's private files out of every commit (local git setting, never pushed)."""
    exclude = workspace / ".git" / "info" / "exclude"
    if exclude.parent.exists():
        lines = exclude.read_text().splitlines() if exclude.exists() else []
        for entry in ("opencode.json", ".opencode.json.*.tmp", ".loomline/"):
            if entry not in lines:
                lines.append(entry)
        exclude.write_text("\n".join(lines) + "\n")


class AgentRunner:
    def __init__(self, cfg: dict, state: State):
        self.cfg = cfg
        self.state = state
        self.counter = 0
        self._count_lock = threading.Lock()

    def role_prompt(self, role: str) -> str:
        shared = (ROLE_DIR / "_shared.md").read_text()
        return shared + "\n\n" + (ROLE_DIR / f"{role}.md").read_text()

    def call(self, role: str, station: str, task: str, cwd: Path, log_dir: Path) -> str:
        """Ask one agent to do one thing. Returns its reply text ('' on failure)."""
        with self._count_lock:
            self.counter += 1
            number = self.counter
        model = self.cfg["models"].get(role, self.cfg["models"]["builder"])
        name = f"{number:02d}-{station}-{role}"
        prompt = self.role_prompt(role) + "\n\n---\n\n# Your task now\n\n" + task
        prompt_file = write(log_dir / f"{name}.prompt.md", scrub_paths(prompt, self.cfg["workspace"]))
        if "opencode" in self.cfg["agent_command"]:
            write_harness_config(Path(self.cfg["workspace"]), model, self.cfg["meter_port"],
                                 self.cfg.get("context_window", 131072))
        cmd = self.cfg["agent_command"].format(model=model, prompt_file=shlex.quote(str(prompt_file)), role=role, root=shlex.quote(str(ROOT)))
        self.state.bump("agents_active")
        started, idle_limit = time.time(), int(self.cfg.get("agent_idle_sec", 360))

        def hung():
            # Nothing moving to or from the model for this long: the agent is stuck, not thinking.
            idle = meter.idle_seconds(started)
            return f"no model activity for {int(idle)} s (agent hung)" if idle > idle_limit else None
        try:
            code, out = run(cmd, cwd, timeout=self.cfg["agent_timeout_sec"],
                            env={"LOOMLINE_METER_KEY": "metered", "LOOMLINE_ROLE": role},
                            stop_if=hung if idle_limit > 0 else None)
            if code == 125:
                self.state.log(f"{role} agent stopped: no model activity for {idle_limit // 60} min; carrying on")
        finally:
            self.state.bump("agents_active", -1)
        write(log_dir / f"{name}.reply.md", scrub(f"exit code: {code}\nmodel: {model}\n\n{out}", self.cfg["workspace"]))
        if code != 0:
            self.state.log(f"{role} agent exited with code {code}")
        return out
