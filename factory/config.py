"""Factory settings. Defaults live here; config/factory.json overrides them."""
from __future__ import annotations

import copy
import json
from pathlib import Path

from .util import ROOT

STAGES = ["intake", "blueprint", "sealed-tests", "build", "verify", "design-qa", "review", "ship", "watch"]

DEFAULTS = {
    "team": "loomline",
    # Where the factory works: a local clone of the problem repository.
    "workspace": "workspace/app",
    # How an agent is called. {model} and {prompt_file} are filled in for each call.
    # Swap the harness here (one line) if you move from OpenCode to another tool.
    # --auto lets OpenCode act without stopping to ask (nobody is there to click "allow").
    "agent_command": "opencode run --auto -m {model} \"$(cat {prompt_file})\"",
    "agent_timeout_sec": 1500,
    # Which model each role uses. Names are <provider>/<model> as the harness expects.
    "models": {
        "analyst": "free/qwen3-coder",
        "architect": "free/qwen3-coder",
        "test_author": "free/qwen3-coder",
        "builder": "free/qwen3-coder",
        "design_qa": "free/qwen3-coder",
        "reviewer": "free/qwen3-coder",
        "scribe": "free/qwen3-coder",
    },
    # Gate commands. Leave empty ("") to auto-detect from package.json scripts.
    "commands": {
        "install": "pnpm install",
        "db_reset": "",
        "typecheck": "",
        "test": "",
        "build": "",
        "e2e": "",
        "start": "",
    },
    "app_url": "http://localhost:5173",
    "max_build_rounds": 4,
    "question_timeout_sec": 600,
    "git": {
        "name": "loomline-bot",
        "email": "loomline-bot@users.noreply.github.com",
        "branch": "main",
        "push": True,
    },
    "watch_issues": True,
    "issue_poll_sec": 120,
    # Send "done" after the first problem ships. New issues are still built afterwards.
    "done_after_first_ship": True,
    "meter_port": 8899,
    "dashboard_port": 8800,
}


def _merge(base: dict, extra: dict) -> dict:
    out = copy.deepcopy(base)
    for k, v in extra.items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def load(path: Path | None = None) -> dict:
    path = path or ROOT / "config" / "factory.json"
    cfg = DEFAULTS
    if path.exists():
        cfg = _merge(DEFAULTS, json.loads(path.read_text()))
    cfg = copy.deepcopy(cfg)
    ws = Path(cfg["workspace"])
    cfg["workspace"] = str(ws if ws.is_absolute() else ROOT / ws)
    return cfg
