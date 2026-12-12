"""Everything the factory knows about the app repository: git, map, gates, rules."""
from __future__ import annotations

import json
import os
import re
import shlex
from pathlib import Path

from .util import SECRET_ENV, run, tail

SKIP_DIRS = {"node_modules", ".git", "dist", "build", ".turbo", ".next", "coverage", "factory-logs", ".loomline"}

SECRET_PATTERNS = [
    (r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----", "private key"),
    (r"\bAKIA[0-9A-Z]{16}\b", "AWS access key"),
    (r"\bgh[pousr]_[A-Za-z0-9]{30,}\b", "GitHub token"),
    (r"\bsk-[A-Za-z0-9_\-]{20,}\b", "API key"),
    (r"\bft_[A-Za-z0-9]{12,}\b", "Factory Floor token"),
    (r"\bllm_[A-Za-z0-9]{20,}\b", "event model token"),
    (r"\bgithub_pat_[A-Za-z0-9_]{30,}\b", "GitHub token"),
    (r"_authToken\s*=\s*(?![<$\{])[^\s<>'\"`]{8,}", "npm registry token"),  # not placeholders like <YOUR_TOKEN> or ${NPM_TOKEN}
    (r"(?i)(password|secret|api[_-]?key)\s*[:=]\s*['\"][^'\"\s]{8,}['\"]", "hard-coded secret"),
]


class Repo:
    def __init__(self, path: Path, git_cfg: dict):
        self.path = path
        self.git_cfg = git_cfg

    # ---------- git ----------
    def git(self, args: str, timeout: int = 300) -> tuple[int, str]:
        ident = f'-c user.name="{self.git_cfg["name"]}" -c user.email="{self.git_cfg["email"]}"'
        return run(f"git {ident} {args}", self.path, timeout=timeout)

    def changed_files(self) -> list[str]:
        _, out = self.git("status --porcelain --untracked-files=all")
        files = []
        for line in out.splitlines():
            if len(line) > 3:
                files.append(line[3:].split(" -> ")[-1].strip('"'))
        return files

    def diff(self, limit: int = 60000) -> str:
        run("git add -N .", self.path)
        _, out = self.git("diff HEAD -- . ':(exclude)factory-logs'")
        return out[:limit]

    def commit(self, message: str) -> bool:
        self.git("add -A")
        msg_file = self.path / ".git" / "LOOMLINE_COMMIT_MSG"
        msg_file.write_text(message + "\n")
        code, _ = self.git(f"commit -q -F {shlex.quote(str(msg_file))}")
        return code == 0

    def push(self) -> tuple[int, str]:
        branch = self.git_cfg.get("branch", "main")
        code, out = self.git(f"pull --rebase -q origin {branch}")
        if code != 0:
            self.git("rebase --abort")  # never stay half-way through a rebase
            return code, "pull --rebase failed, push skipped:\n" + out
        return self.git(f"push -q origin HEAD:{branch}")

    def head(self) -> str:
        return self.git("rev-parse HEAD")[1].strip()

    def remote_slug(self) -> str:
        _, url = self.git("remote get-url origin")
        m = re.search(r"github\.com[:/]([^/]+/[^/\s]+?)(?:\.git)?\s*$", url.strip())
        return m.group(1) if m else ""

    # ---------- knowing the code ----------
    def file_tree(self, max_files: int = 400) -> list[str]:
        files = []
        for p in sorted(self.path.rglob("*")):
            rel = p.relative_to(self.path)
            if any(part in SKIP_DIRS for part in rel.parts) or not p.is_file():
                continue
            files.append(str(rel))
            if len(files) >= max_files:
                break
        return files

    def package_scripts(self) -> dict:
        found = {}
        for pkg in [self.path / "package.json", *self.path.glob("*/*/package.json")]:
            if "node_modules" in pkg.parts or not pkg.exists():
                continue
            try:
                data = json.loads(pkg.read_text())
            except ValueError:
                continue
            found[str(pkg.relative_to(self.path))] = data.get("scripts", {})
        return found

    def detect_commands(self, configured: dict) -> dict:
        root = self.package_scripts().get("package.json", {})
        cmds = dict(configured)
        guesses = {
            "typecheck": ["typecheck", "type-check", "check-types", "tsc"],
            "test": ["test"],
            "build": ["build"],
            "e2e": ["e2e", "test:e2e", "playwright"],
            "db_reset": ["db:reset", "db:seed", "seed", "db:setup"],
            "start": ["dev", "start"],
        }
        for key, names in guesses.items():
            if cmds.get(key):
                continue
            for n in names:
                if n in root:
                    cmds[key] = f"pnpm {n}" if key != "test" else "pnpm test"
                    break
        return cmds

    def ui_rule_files(self) -> list[Path]:
        """UI libraries can ship rules for agents (agents/llms.txt). Find them, whatever the package."""
        hits = []
        nm = self.path / "node_modules"
        if nm.exists():
            for pattern in ("*/agents/llms*.txt", "@*/*/agents/llms*.txt"):
                hits.extend(nm.glob(pattern))
        return sorted(set(hits))

    def house_rules(self) -> str:
        """Agent instruction files already in the repo (AGENTS.md, CONTRIBUTING.md, ...)."""
        texts = []
        for name in ("AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md", ".cursorrules", "docs/CONVENTIONS.md"):
            p = self.path / name
            if p.exists():
                texts.append(f"## {name}\n{p.read_text()[:6000]}")
        return "\n\n".join(texts)

    def code_map(self) -> str:
        tree = self.file_tree()
        scripts = self.package_scripts()
        readme = (self.path / "README.md").read_text()[:4000] if (self.path / "README.md").exists() else ""
        ui = [str(p.relative_to(self.path)) for p in self.ui_rule_files()]
        return (
            "# Code map\n\n## README (start)\n" + readme +
            "\n\n## package.json scripts\n```json\n" + json.dumps(scripts, indent=2)[:4000] + "\n```" +
            "\n\n## UI library rules for agents (read before writing any screen)\n" + ("\n".join(ui) or "none found") +
            "\n\n## Files\n" + "\n".join(tree)
        )

    # ---------- checks ----------
    def secret_scan(self, files: list[str]) -> list[str]:
        findings = []
        for f in files:
            p = self.path / f
            if not p.is_file() or p.stat().st_size > 500_000 or "factory-logs" in f:
                continue
            text = p.read_text(errors="replace")
            is_test = bool(re.search(r"\.(test|spec)\.|/e2e/|__tests__|fixtures?/", f"/{f}"))
            for pattern, label in SECRET_PATTERNS:
                if is_test and label == "hard-coded secret":
                    continue  # test passwords like "Passw0rd123" are normal in tests
                if re.search(pattern, text):
                    findings.append(f"{f}: possible {label}")
            for key in SECRET_ENV:
                value = os.environ.get(key, "")
                if len(value) >= 8 and value in text:
                    findings.append(f"{f}: holds the value of {key}")
        if any(Path(f).name in (".env", ".npmrc") for f in files):
            findings.append("a .env or .npmrc file is staged")
        return findings


ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def strip_ansi(text: str) -> str:
    return ANSI.sub("", text)


def count_tests(output: str) -> tuple[int, int]:
    """Sum Vitest / Playwright summaries: 'Tests  3 failed | 41 passed (44)' or '12 passed'. Lines may carry a
    pnpm prefix ('apps/api test:'). A test file that fails to load counts as a failure even with 0 tests."""
    passed = failed = files_failed = 0
    output = strip_ansi(output)  # test runners colour their summary when they think a terminal is watching
    for line in output.splitlines():
        if re.search(r"(^|[\s:|])Test Files\s", line):
            m = re.search(r"(\d+) failed", line)
            files_failed += int(m.group(1)) if m else 0
            continue
        if re.search(r"(^|[\s:|])Tests\s", line) or re.match(r"^(\S+ \S+:)?\s*\d+ (passed|failed)", line):
            p = re.search(r"(\d+) passed", line)
            f = re.search(r"(\d+) failed", line)
            passed += int(p.group(1)) if p else 0
            failed += int(f.group(1)) if f else 0
    return passed, max(failed, files_failed)


def failure_digest(output: str) -> str:
    """The useful part of a failing run: FAIL lines, errors and the tail."""
    output = strip_ansi(output)
    keep = [l for l in output.splitlines()
            if re.search(r"FAIL|Error|error TS|✗|×|AssertionError|Expected|Received|failed", l)]
    return "\n".join(keep[:80]) + "\n...\n" + tail(output, 40)
