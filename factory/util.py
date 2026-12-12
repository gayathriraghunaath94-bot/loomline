"""Small helpers shared by every station. Standard library only."""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HOME = str(Path.home())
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


def run(cmd: str, cwd: Path, timeout: int = 900, env: dict | None = None) -> tuple[int, str]:
    """Run a shell command. Returns (exit code, combined output). Never raises."""
    merged = dict(os.environ)
    merged["PWD"] = str(cwd)  # some tools (OpenCode) read the folder from PWD, not from the process
    if env:
        merged.update(env)
    try:
        p = subprocess.run(
            cmd, cwd=str(cwd), shell=True, env=merged, stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            timeout=timeout, text=True, errors="replace",
        )
        return p.returncode, p.stdout
    except subprocess.TimeoutExpired as e:
        out = e.stdout if isinstance(e.stdout, str) else (e.stdout or b"").decode("utf-8", "replace")
        return 124, (out or "") + f"\n[loomline] timed out after {timeout}s"
    except Exception as e:  # noqa: BLE001
        return 1, f"[loomline] could not run command: {e}"


def tail(text: str, lines: int = 80) -> str:
    parts = text.splitlines()
    return "\n".join(parts[-lines:])


def extract_json(text: str):
    """Find the last JSON object in an agent's reply (fenced or bare). Returns None if absent."""
    fenced = re.findall(r"```(?:json)?\s*(\{.*?\})\s*```", text, flags=re.S)
    for block in reversed(fenced):
        try:
            return json.loads(block)
        except ValueError:
            continue
    # bare object: scan from each '{' backwards from the end
    for start in [m.start() for m in re.finditer(r"\{", text)][::-1]:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start:i + 1])
                    except ValueError:
                        break
    return None


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path
