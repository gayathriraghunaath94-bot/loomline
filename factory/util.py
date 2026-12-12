"""Small helpers shared by every station. Standard library only."""
from __future__ import annotations

import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME = str(Path.home())
SECRET_ENV = ("GITHUB_TOKEN", "FLOOR_TOKEN", "LLM_API_KEY", "OPENROUTER_API_KEY")
_USER_DIR = re.compile(r"/(?:Users|home)/[^/\s'\"`]+")
_banned = {"mtime": None, "words": []}


def banned_words() -> list[str]:
    """Words that must never be published. Read from the git-ignored .banned-words file."""
    path = ROOT / ".banned-words"
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return []
    if _banned["mtime"] != mtime:
        words = [w.strip() for w in path.read_text().splitlines()]
        _banned.update(mtime=mtime, words=[w for w in words if w and not w.startswith("#")])
    return _banned["words"]


def scrub_paths(text: str, workspace: Path | str | None = None) -> str:
    """Replace this machine's folder names (they hold the account name) with neutral ones."""
    if workspace:
        ws = Path(workspace)
        for form in sorted({str(ws.absolute()), str(ws.resolve())}, key=len, reverse=True):
            text = text.replace(form, ".")  # macOS can show one folder under two names (/var, /private/var)
    text = text.replace(str(ROOT), "<factory>").replace(HOME, "~")
    return _USER_DIR.sub("~", text)


def scrub(text: str, workspace: Path | str | None = None) -> str:
    """scrub_paths, then remove every banned word (any case). For text the factory writes about itself."""
    text = scrub_paths(text, workspace)
    for key in SECRET_ENV:
        value = os.environ.get(key, "")
        if len(value) >= 8:
            text = text.replace(value, "[secret removed]")
    for word in banned_words():
        text = re.sub(re.escape(word), "[name removed]", text, flags=re.IGNORECASE)
    return text


def load_env(path: Path) -> None:
    """Read KEY=VALUE lines from a .env file into os.environ (existing values win)."""
    if not path.exists():
        return
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip().strip('"').strip("'")
        os.environ.setdefault(key.strip(), value)


def stamp() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S")


def slug(text: str, limit: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:limit] or "job"


def run(cmd: str, cwd: Path, timeout: int = 900, env: dict | None = None, stop_if=None) -> tuple[int, str]:
    """Run a shell command. Returns (exit code, combined output). Never raises.
    stop_if: optional check, asked every few seconds; when it returns a reason, the command is stopped (125)."""
    merged = {k: v for k, v in os.environ.items() if k not in SECRET_ENV}  # agents and checks never see our tokens
    merged["PWD"] = str(cwd)  # some tools (OpenCode) read the folder from PWD, not from the process
    if env:
        merged.update(env)
    try:
        p = subprocess.Popen(
            cmd, cwd=str(cwd), shell=True, env=merged, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace",
            start_new_session=True,  # its own process group, so a timeout can stop everything it started
        )
    except Exception as e:  # noqa: BLE001
        return 1, f"[loomline] could not run command: {e}"
    try:
        deadline = time.time() + timeout
        while True:
            try:
                out, _ = p.communicate(timeout=min(5, max(0.1, deadline - time.time())) if stop_if else timeout)
                return p.returncode, out
            except subprocess.TimeoutExpired:
                if time.time() >= deadline:
                    raise
                reason = stop_if() if stop_if else None
                if reason:
                    try:
                        os.killpg(p.pid, signal.SIGKILL)
                    except OSError:
                        pass
                    out, _ = p.communicate()
                    return 125, (out or "") + f"\n[loomline] stopped: {reason}"
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)  # also kills dev servers and watchers it left running
        except OSError:
            pass
        out, _ = p.communicate()
        return 124, (out or "") + f"\n[loomline] timed out after {timeout}s"


def tail(text: str, lines: int = 80) -> str:
    parts = text.splitlines()
    return "\n".join(parts[-lines:])


def extract_json(text: str):
    """The agent's answer: the last whole JSON object in its reply (fenced or bare). None if absent.
    Nested objects inside it are never mistaken for the answer."""
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    for block in reversed(fenced):
        try:
            value = json.loads(block)
            if isinstance(value, dict):
                return value
        except ValueError:
            continue
    decoder, found, i = json.JSONDecoder(), None, 0
    while True:
        i = text.find("{", i)
        if i < 0:
            return found
        try:
            value, end = decoder.raw_decode(text, i)
        except ValueError:
            i += 1
            continue
        if isinstance(value, dict):
            found = value
        i = end  # skip past the whole object, so its inner objects are not read on their own


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path
