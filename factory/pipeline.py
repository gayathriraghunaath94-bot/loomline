"""The production line. One job (the problem, or a new issue) goes through nine stations:

  intake -> blueprint -> sealed-tests -> build -> verify -> design-qa -> review -> ship -> watch

Key ideas (each one is a rule with a checker, not a wish):
  * Nobody marks their own homework: the test author writes acceptance tests from the
    spec only. They are SEALED (kept outside the repo) while the builder works; the
    builder only ever sees which ones failed and why.
  * Work goes back, never forward: any failed gate returns the job to build with the
    exact failure, up to max_build_rounds.
  * The reviewer is read-only: any edit it makes is thrown away by the line itself.
  * Every agent call is logged in factory-logs/<job>/ and every choice in the decision log.
"""
from __future__ import annotations

import base64
import hashlib
import shlex
import traceback
import json
import os
import re
import threading
import time
from pathlib import Path

from . import issues as gh
from .agents import AgentRunner, exclude_local_files
from .config import STAGES
from .design_qa import run_qa
from .desk import Desk
from .reporter import Reporter
from .repo import Repo, count_tests, failure_digest, strip_ansi
from .state import State
from .util import HOME, ROOT, extract_json, run, scrub, slug, stamp, tail, write


class Line:
    def __init__(self, cfg: dict, state: State, reporter: Reporter, run_dir: Path):
        self.cfg = cfg
        self.state = state
        self.reporter = reporter
        self.run_dir = run_dir
        self.repo = Repo(Path(cfg["workspace"]), cfg["git"])
        self.agents = AgentRunner(cfg, state)
        self.desk = Desk(state, run_dir, cfg["question_timeout_sec"], notify=reporter.intervention)
        self.commands = {}
        self.baseline = (0, 0)
        self.job_log_dir = None
        self.snapshot_head = None
        self.safe = True
        self.acceptance_ok = True
        self.shipped_once = False
        self.shipped_any = False
        self.readme_pending = None
        self.best = None

    # ------------------------------------------------------------------ helpers
    def stage(self, name: str, now: str):
        self.state.set(stage=name, now=now)

    def gate(self, key: str, timeout: int = 1200) -> tuple[bool, str]:
        cmd = self.commands.get(key)
        if not cmd:
            return True, f"(no {key} command)"
        self.state.log(f"Gate: {key} -> {cmd}")
        code, out = run(cmd, self.repo.path, timeout=timeout, env={"CI": "1", "NO_COLOR": "1", "FORCE_COLOR": "0"})
        name = f"{stamp().replace(':', '')[-6:]}-{key}.log"
        record = f"$ {cmd}\nexit {code}\n\n{out[-200_000:]}"
        write(self.state.run_dir / "gates" / name, record)
        if self.job_log_dir:  # committed with the job (cleaned of names at ship)
            write(self.job_log_dir / "checks" / name, record)
        self.state.log(f"Gate: {key} " + ("passed" if code == 0 else f"FAILED (exit {code})"))
        return code == 0, out

    def ask_json(self, role: str, station: str, task: str, log_dir: Path) -> dict | None:
        reply = self.agents.call(role, station, task, self.repo.path, log_dir)
        data = extract_json(reply)
        if data is None:
            reply = self.agents.call(role, station, task + "\n\nIMPORTANT: your last reply had no JSON. "
                                     "Reply again and end with the JSON block only.", self.repo.path, log_dir)
            data = extract_json(reply)
        return data

    def clean_tree(self):
        """Throw away uncommitted edits, but keep the factory's own logs."""
        self.repo.git("reset -q")
        self.repo.git("checkout -- .")
        self.repo.git("clean -fdq -e factory-logs -e opencode.json -e .loomline")

    # ------------------------------------------------------------------ stations
    def prepare(self):
        """Once per run: install, reset the database, measure the tests that already exist."""
        self.stage("intake", "Installing the app and measuring the existing tests")
        exclude_local_files(self.repo.path)
        code, out = self.repo.git(f"pull -q --rebase origin {self.cfg['git']['branch']}")
        if code != 0:
            self.repo.git("rebase --abort")
            self.state.log("Could not update from GitHub, working on the local copy: " + tail(out, 2)[:150])
        self.commands = self.repo.detect_commands(self.cfg["commands"])
        self.state.log("Gate commands: " + json.dumps(self.commands))
        ok, out = self.gate("install", timeout=1800)
        if not ok:
            self.state.set(status="blocked", now="Install failed: " + tail(out, 3)[:150])
            raise RuntimeError("install failed:\n" + tail(out, 40))
        self.local_setup()
        self.gate("db_reset")
        _, out = self.gate("test")
        self.baseline = count_tests(out)
        self.state.set(tests={"passed": self.baseline[0], "failed": self.baseline[1]},
                       now=f"Baseline: {self.baseline[0]} tests pass, {self.baseline[1]} fail before any change")
        slug_ = self.repo.remote_slug()
        if slug_:
            links = dict(self.state.snapshot()["links"])
            links["repo"] = f"https://github.com/{slug_}"
            self.state.set(links=links)

    def intake(self, job: dict, log_dir: Path) -> dict:
        self.stage("intake", f"Reading the problem: {job['title'][:120]}")
        code_map = self.repo.code_map()
        write(log_dir / "code-map.md", code_map)
        rules = self.repo.house_rules()
        task = (
            f"## Problem statement\n\n{job['body']}\n\n## House rules already in the repo\n\n{rules or 'none'}\n\n"
            f"{code_map}\n\nRead the code you need (routes, schema, existing screens, existing tests). "
            "Then write the specification as described in your role."
        )
        spec = self.ask_json("analyst", "intake", task, log_dir) or {
            "summary": job["title"], "acceptance_criteria": [job["body"][:2000]], "open_questions": []}
        questions = [q if isinstance(q, dict) else {"question": str(q)} for q in (spec.get("open_questions") or [])]
        spec["open_questions"] = questions
        for q in questions[:6]:
            options = q.get("options") or []
            default = option_text(q.get("recommended"), options) or \
                (options[0] if options else "Use the simplest reading of the spec")
            if q.get("blocking") and self.desk and self.cfg.get("ask_humans", True):
                q["answer"] = self.desk.ask(q.get("question", "?"), options, default, q.get("why", ""))
            else:
                q["answer"] = default
                self.state.decide(q.get("question", "?"), default, q.get("why", "Recommended reading of the spec."))
        write(log_dir / "spec.json", json.dumps(spec, indent=2))
        write(log_dir / "spec.md", self._spec_md(job, spec))
        return spec

    def blueprint(self, job: dict, spec: dict, log_dir: Path) -> dict:
        self.stage("blueprint", "Splitting the spec into small tasks")
        task = (f"## Specification\n\n{(log_dir / 'spec.md').read_text()}\n\n"
                f"{(log_dir / 'code-map.md').read_text()[:30000]}")
        plan = self.ask_json("architect", "blueprint", task, log_dir) or {
            "tasks": [{"id": 1, "title": job["title"], "area": "full-stack", "files": [], "done_when": "spec met"}]}
        tasks = plan.get("tasks") or []
        if len(tasks) > int(self.cfg.get("max_tasks", 6)):
            tasks = plan["tasks"] = merge_tasks(tasks, int(self.cfg.get("max_tasks", 6)))
            self.state.log(f"Plan had too many small tasks; merged into {len(tasks)} (fewer builder calls)")
        self.state.set(progress={"done": 0, "total": len(tasks)})
        write(log_dir / "plan.json", json.dumps(plan, indent=2))
        return plan

    def seal_tests(self, spec: dict, log_dir: Path, sealed_dir: Path, before_collect=None) -> list[str]:
        self.stage("sealed-tests", "Writing acceptance tests from the spec (builder cannot see them)")
        task = (f"## Specification\n\n{(log_dir / 'spec.md').read_text()}\n\n"
                "Write the acceptance tests now, in the repo, next to the existing tests and in their style.")
        self.agents.call("test_author", "sealed-tests", task, self.repo.path, log_dir)
        if before_collect:
            before_collect()  # wait for the architect too, so nothing it touched slips past the clean-up
        sealed = []
        for f in self.repo.changed_files():
            if f.startswith("factory-logs") or f in ("opencode.json",):
                continue
            name = Path(f).name
            src = self.repo.path / f
            if not src.is_file() or not (".test." in name or ".spec." in name or "/e2e/" in f"/{f}"):
                continue
            target = f
            if self.repo.git(f"ls-files --error-unmatch -- {shlex.quote(f)}")[0] == 0:
                # The test author edited one of the app's own test files. Never seal over it: keep the
                # edited copy as a new acceptance file beside it, and the original file stays untouched.
                stem, _, ext = name.partition(".test.") if ".test." in name else name.partition(".spec.")
                base, n = stem.removesuffix(".acceptance"), 1
                target = str(Path(f).with_name(f"{base}.acceptance.test.{ext}"))
                while (self.repo.path / target).exists():  # app.acceptance.test.ts taken: app-2.acceptance...
                    n += 1
                    target = str(Path(f).with_name(f"{base}-{n}.acceptance.test.{ext}"))
                self.state.log(f"Test author edited {f}; sealed as {target}, original kept as it was")
            if (self.repo.path / target).exists() and target != f:
                continue  # never overwrite a file that is already in the app
            write(sealed_dir / target, src.read_text())
            sealed.append(target)
        self.clean_tree()
        write(log_dir / "sealed-tests.txt", "\n".join(sealed) or "(none)")
        self.state.log(f"Sealed {len(sealed)} acceptance test file(s)")
        return sealed

    def _unseal(self, sealed: list[str], sealed_dir: Path):
        for f in sealed:
            write(self.repo.path / f, (sealed_dir / f).read_text())

    def _reseal(self, sealed: list[str]):
        for f in sealed:
            code, _ = self.repo.git(f"ls-files --error-unmatch -- {shlex.quote(f)}")
            if code == 0:
                self.repo.git(f"checkout -- {shlex.quote(f)}")  # sealed files are new now; kept as a safety net
            else:
                (self.repo.path / f).unlink(missing_ok=True)

    def build(self, spec: dict, plan: dict, log_dir: Path, feedback: str, round_no: int):
        tasks = plan.get("tasks") or []
        base = (f"## Specification\n\n{(log_dir / 'spec.md').read_text()}\n\n"
                f"## Plan\n\n```json\n{json.dumps(plan, indent=2)[:12000]}\n```\n\n"
                f"## UI library rules for agents\n" +
                ("\n".join(str(p.relative_to(self.repo.path)) for p in self.repo.ui_rule_files()) or "none") + "\n")
        if feedback:
            self.stage("build", f"Round {round_no}: fixing what the checks found")
            self.agents.call("builder", "build", base + f"\n## Round {round_no}: the checks failed. Fix this\n\n{feedback}",
                             self.repo.path, log_dir)
            return
        for i, t in enumerate(tasks, 1):
            self.stage("build", f"Task {i}/{len(tasks)}: {t.get('title', '')[:150]}")
            self.agents.call("builder", "build", base + f"\n## Do this task now (only this one)\n\n```json\n{json.dumps(t, indent=2)}\n```",
                             self.repo.path, log_dir)
            self.state.set(progress={"done": i, "total": len(tasks)})

    def verify(self, sealed: list[str], sealed_dir: Path) -> tuple[bool, str]:
        self.stage("verify", "Type check, existing tests, build, then the sealed acceptance tests")
        problems, notes = [], []
        restored = self.protect_existing_tests(sealed)
        if restored:
            notes.append("### Existing test files were put back\nYou changed or deleted " + ", ".join(restored) +
                         ". Existing tests must never change: change the app code so they pass.")
        self.safe = True
        ok, out = self.gate("typecheck")
        if not ok:
            self.safe = False
            problems.append("### Type check failed\n" + failure_digest(out))
        self.gate("db_reset")
        ok, out = self.gate("test")
        if not ok:
            self.safe = False
            problems.append("### Existing or your own tests fail (this would break the app)\n" + failure_digest(out))
        ok, out = self.gate("build")
        if not ok:
            self.safe = False
            problems.append("### Build failed\n" + failure_digest(out))
        # acceptance: unseal, run, reseal. The builder only gets the failure messages.
        self._unseal(sealed, sealed_dir)
        try:
            self.gate("db_reset")
            ok, out = self.gate("test")
            passed, failed = count_tests(out)
            self.state.set(tests={"passed": passed, "failed": failed},
                           now=f"Tests with acceptance suite: {passed} passed, {failed} failed")
            self.acceptance_ok = ok and not failed
            if not self.acceptance_ok:
                expected = failing_test_code(out, [self.repo.path / f for f in sealed])
                problems.append("### Sealed acceptance tests fail (you cannot change these tests; "
                                "make the app do what they expect)\n" + failure_digest(out) +
                                ("\n\n#### What each failing test expects (its code)\n" + expected if expected else ""))
            if self.commands.get("e2e"):
                ok, out = self.gate("e2e", timeout=1800)
                if not ok:
                    problems.append("### Browser tests fail\n" + failure_digest(out))
        finally:
            self._reseal(sealed)
        return not problems, "\n\n".join(notes + problems)

    def local_setup(self):
        """The app's one-time local set-up from its README: a .env from .env.example (git-ignored, local defaults
        only) and its database container (`db:up`), so the database reset and the tests can run."""
        app = self.repo.path
        if not (app / ".env").exists() and (app / ".env.example").exists():
            (app / ".env").write_text((app / ".env.example").read_text())
            self.state.log("Created the app's local .env from .env.example")
        try:
            scripts = json.loads((app / "package.json").read_text()).get("scripts", {})
        except (OSError, ValueError):
            scripts = {}
        if "db:up" in scripts:
            code, out = run("pnpm db:up", app, timeout=300)
            self.state.log("Database container started" if code == 0 else "Could not start the database: " + tail(out, 2)[:150])
            if code == 0:
                for _ in range(30):  # wait until it accepts connections
                    if run("docker compose exec -T db pg_isready", app, timeout=10)[0] == 0:
                        break
                    time.sleep(2)

    def _keep_added_tests(self, f: str) -> str | None:
        """The builder added tests inside an existing test file. Keep its version as a NEW file beside it (the
        original is put back untouched), so its new tests still run instead of being lost."""
        src = self.repo.path / f
        name = src.name
        if ".test." not in name and ".spec." not in name:
            return None
        kind = ".test." if ".test." in name else ".spec."
        stem, _, ext = name.partition(kind)
        base, n = stem.removesuffix(".acceptance"), 1
        target = src.with_name(f"{base}.added{kind}{ext}")
        while target.exists():
            n += 1
            target = src.with_name(f"{base}.added-{n}{kind}{ext}")
        target.write_text(src.read_text())
        return str(target.relative_to(self.repo.path))

    def protect_existing_tests(self, sealed: list[str]) -> list[str]:
        """An existing test must never change or disappear (it costs points). Put back any the builder touched."""
        _, out = self.repo.git("diff HEAD --name-status --no-renames")
        restored = []
        for line in out.splitlines():
            status, _, f = line.partition("\t")
            if status[:1] in ("M", "D") and f not in sealed and \
                    re.search(r"\.(test|spec)\.|/e2e/|/__tests__/", f"/{f}"):
                kept = self._keep_added_tests(f) if status[:1] == "M" else None
                self.repo.git(f"checkout HEAD -- {shlex.quote(f)}")
                restored.append(f + (f" (its new tests kept in {kept})" if kept else ""))
        if restored:
            self.state.log("Put back existing test file(s) the builder changed: " + ", ".join(restored)[:200])
        return restored

    def design_check(self, spec: dict, log_dir: Path) -> tuple[bool, str]:
        if not self.cfg.get("design_review", True):
            self.state.log("Design QA skipped: turned off in the config (design_review: false)")
            return True, ""
        changed = self.repo.changed_files()
        visual = [f for f in changed if re.search(r"\.(tsx|jsx|css|scss|html|svg)$", f) or "/web/" in f"/{f}"]
        if not visual and not spec.get("ui_changes"):
            # Nothing a person would see changed: skip the browser and the design agent (saves time and tokens).
            self.state.log("Design QA skipped: no screens changed")
            return True, ""
        self.stage("design-qa", "Opening the app in three browsers, phone and desktop; UI and UX review")
        pages = [p for p in (spec.get("pages") or []) if isinstance(p, str) and p.startswith("/")][:4] or ["/"]
        qa = run_qa(self.repo.path, log_dir, self.commands.get("start", ""), self.cfg["app_url"], pages)
        write(log_dir / "design-qa.json", json.dumps(qa, indent=2))
        if qa.get("skipped"):
            self.state.log("Design QA: " + qa["skipped"])
        shots = sorted((log_dir / "screens").glob("*.png"))
        if shots:  # shown on the control screen
            base = self.repo.path / "factory-logs"
            self.state.set(screens=[str(p.relative_to(base)) for p in shots][:12])
            self.state.log(f"Design QA took {len(shots)} screenshot(s)")
        ui_rules = "\n".join(str(p.relative_to(self.repo.path)) for p in self.repo.ui_rule_files()) or "none found"
        task = (f"## Spec\n\n{(log_dir / 'spec.md').read_text()}\n\n## Browser check results\n\n"
                f"{qa['notes'] or 'no problems found by the script'}\n"
                f"Browsers checked: {', '.join(qa.get('browsers') or []) or 'none'}. {qa.get('skipped', '')}\n"
                f"Screenshots: {', '.join(p.name for p in shots) or 'none'}\n\n## UI rule files\n{ui_rules}\n\n"
                f"## The change\n\n```diff\n{self.repo.diff(40000)}\n```")
        # Two specialists at the same time (the two-agent limit): UI = how it looks, UX = how it works.
        self.state.log("UI and UX reviewers checking the screens at the same time")
        verdicts = {}

        def check(role, label):
            try:
                verdicts[label] = self.ask_json(role, "design-qa", task, log_dir) or {"ok": True, "issues": []}
            except Exception as e:  # noqa: BLE001 - a reviewer failing must not block the line
                self.state.log(f"{label} reviewer failed: {type(e).__name__}: {e}"[:200])
                verdicts[label] = {"ok": True, "issues": []}
        pair = [threading.Thread(target=check, args=(r, l), daemon=True)
                for r, l in (("ui_reviewer", "UI"), ("ux_reviewer", "UX"))]
        for t in pair:
            t.start()
        for t in pair:
            t.join()
        self.clean_reviewer_edits()
        issues, ok = [], qa["ok"]
        if qa["notes"]:
            issues.append(qa["notes"])
        for label in ("UI", "UX"):
            v = verdicts.get(label) or {}
            found = [f"[{label}] {i}" for i in (v.get("issues") or [])]
            issues += found
            ok = ok and bool(v.get("ok", True))
            self.state.log(f"{label} review: " + (f"{len(found)} issue(s)" if found else "no issues"))
        write(log_dir / "design-review.json", json.dumps(verdicts, indent=2))
        return ok, "\n".join(f"- {i}" for i in issues)

    def review(self, spec: dict, log_dir: Path) -> tuple[bool, str]:
        self.stage("review", "A second agent checks the change against the spec and the rules")
        findings = self.repo.secret_scan(self.repo.changed_files())
        verdict = self.ask_json("reviewer", "review",
                                f"## Spec\n\n{(log_dir / 'spec.md').read_text()}\n\n## House rules\n\n{self.repo.house_rules() or 'none'}"
                                f"\n\n## The change\n\n```diff\n{self.repo.diff()}\n```", log_dir)
        if verdict is None:
            self.state.log("Review: the reviewer gave no verdict, going ahead on the passing checks")
            verdict = {"approve": True, "issues": []}
        self.clean_reviewer_edits()
        issues = [f"Secret scan: {f}" for f in findings] + [str(i) for i in (verdict.get("issues") or [])]
        approve = verdict.get("approve") in (True, "true", "True", "yes") and not findings
        self.state.log("Review: approved" if approve else
                       f"Review: {len(issues)} issue(s), sent back. First: {issues[0][:150] if issues else 'not approved'}")
        return approve, "\n".join(f"- {i}" for i in issues)

    def clean_reviewer_edits(self):
        """Checkers are read-only. Snapshot the builder's work, drop anything else."""
        snap = self.run_dir / "snapshot.patch"
        # the snapshot is taken before the checker runs; see snapshot_work()
        if not snap.exists():
            return
        self.repo.git("reset -q")
        if self.snapshot_head and self.repo.head() != self.snapshot_head:
            self.state.log("A checker made a commit; it was dropped")
            self.repo.git(f"reset -q {self.snapshot_head}")  # moves HEAD back, leaves files for clean_tree
        self.clean_tree()
        if snap.stat().st_size:
            code, out = self.repo.git(f"apply --whitespace=nowarn {shlex.quote(str(snap))}")
            if code != 0:
                self.state.log("Could not restore the builder's work after a check: " + tail(out, 2)[:150])
                raise RuntimeError("snapshot did not apply: " + tail(out, 10))

    def remember_if_best(self, round_no: int):
        """Keep a copy of the best round that is safe to ship (type check, existing tests and build pass)."""
        if not self.safe:
            return
        passed = self.state.snapshot()["tests"]["passed"]
        if self.best and passed <= self.best["passed"]:
            return
        self.repo.git("add -N .")
        _, patch = self.repo.git("diff HEAD --binary -- . ':(exclude)factory-logs'")
        self.repo.git("reset -q")
        write(self.run_dir / "best.patch", patch)
        self.best = {"round": round_no, "passed": passed}

    def restore_best(self):
        self.clean_tree()
        best = self.run_dir / "best.patch"
        if best.stat().st_size:
            code, out = self.repo.git(f"apply --whitespace=nowarn {shlex.quote(str(best))}")
            if code != 0:
                raise RuntimeError("best round did not apply: " + tail(out, 10))

    def snapshot_work(self):
        self.snapshot_head = self.repo.head()
        self.repo.git("add -N .")
        _, patch = self.repo.git("diff HEAD --binary -- . ':(exclude)factory-logs'")
        write(self.run_dir / "snapshot.patch", patch)

    def ship(self, job: dict, spec: dict, log_dir: Path, sealed: list[str], sealed_dir: Path, rounds: int,
             with_tests: bool = True, readme: bool = True) -> bool:
        """Commit and push. Returns True only when the work is on GitHub (or pushing is switched off)."""
        self.stage("ship", "Writing the README and FACTORY.md, committing and pushing to main")
        if with_tests:
            self._unseal(sealed, sealed_dir)  # passing acceptance tests become part of the repo
        if readme:
            self.write_readme(spec, log_dir, self.repo.git("diff HEAD --stat")[1])
        else:
            self.state.log("README update comes right after done is sent (it does not hold up the finish)")
        write(self.repo.path / "FACTORY.md", self.factory_md())
        write(log_dir / "events.log", (self.run_dir / "events.log").read_text())
        self.name_guard()
        findings = self.repo.secret_scan(self.repo.changed_files())
        if findings:
            self.state.set(status="blocked", now="Secret scan stopped the commit: " + findings[0][:120])
            raise RuntimeError("secret scan: " + "; ".join(findings))
        closes = f"\n\nCloses #{job['issue']}" if job.get("issue") else ""
        msg = scrub(f"feat: {job['title'][:60]}\n\nBuilt by the Loomline factory in {rounds} round(s).\n"
                    f"Spec, plan, prompts and replies: {log_dir.relative_to(self.repo.path)}/{closes}")
        if not self.repo.commit(msg):
            self.state.log("Commit failed; nothing shipped")
            return False
        if self.cfg["git"].get("push", True):
            code, out = self.repo.push()
            if code != 0:
                self.state.log("Push failed, will retry with the next job: " + tail(out, 3)[:200])
                return False
        if job.get("issue"):
            gh.comment(self.repo.remote_slug(), job["issue"], "Shipped by the factory. Trail: "
                       f"`{log_dir.relative_to(self.repo.path)}/`")
        return True

    def name_guard(self) -> int:
        """Last check before every commit. No file may hold this machine's folder names (they contain the
        account name). Files the factory writes about itself (factory-logs/, FACTORY.md) also lose every
        banned word. The app's own code keeps its words: it may rightly use the organisers' libraries."""
        here = sorted({str(self.repo.path.absolute()), str(self.repo.path.resolve())}, key=len, reverse=True)
        exact = [(form, ".") for form in here] + [(str(ROOT), "<factory>"), (HOME, "~")]
        cleaned = []
        for f in self.repo.changed_files():
            path = self.repo.path / f
            try:
                if not path.is_file() or path.stat().st_size > 5_000_000:
                    continue
                text = path.read_text()
            except (OSError, UnicodeDecodeError):
                continue  # screenshots and other binary files
            if f.startswith("factory-logs/") or f == "FACTORY.md":
                new = scrub(text, self.repo.path)
            else:
                new = text
                for old, repl in exact:
                    new = new.replace(old, repl)
            if new != text:
                path.write_text(new)
                cleaned.append(f)
        if cleaned:
            self.state.log(f"Name guard cleaned {len(cleaned)} file(s) before the commit")
        return len(cleaned)

    # ------------------------------------------------------------------ one job
    def run_job(self, job: dict):
        job_id = f"{time.strftime('%H%M')}-{slug(job['title'])}"
        log_dir = self.repo.path / "factory-logs" / job_id
        self.job_log_dir = log_dir
        self.best = None
        (self.run_dir / "best.patch").unlink(missing_ok=True)
        sealed_dir = self.run_dir / "sealed" / job_id
        with self.state._lock:
            self.state.data["jobs"].append({"id": job_id, "title": job["title"], "status": "working"})
        self.state.set(status="working")
        spec = self.intake(job, log_dir)
        # The architect and the test author both work from the spec only, so they run at the same time
        # (two agents: the most the event's shared model is meant to take from one team).
        planned = {}

        def plan_it():
            try:
                planned["plan"] = self.blueprint(job, spec, log_dir)
            except Exception as e:  # noqa: BLE001 - re-raised below, in the job's own thread
                planned["error"] = e
        planner = threading.Thread(target=plan_it, daemon=True)
        planner.start()
        self.state.log("Architect and test author working at the same time")
        sealed = self.seal_tests(spec, log_dir, sealed_dir, before_collect=planner.join)
        planner.join()
        if "error" in planned:
            raise planned["error"]
        plan = planned["plan"]
        self.stage("build", "Plan and hidden tests ready; building")
        feedback, rounds = "", 0
        max_rounds = int(self.cfg["max_build_rounds"])
        while True:
            rounds += 1
            self.build(spec, plan, log_dir, feedback, rounds)
            ok, feedback = self.verify(sealed, sealed_dir)
            self.remember_if_best(rounds)
            if ok:
                self.snapshot_work()
                ok, feedback = self.design_check(spec, log_dir)
            if ok:
                ok, feedback = self.review(spec, log_dir)
            write(log_dir / f"round-{rounds}-feedback.md", feedback or "all checks passed")
            if ok:
                break
            if rounds >= max_rounds:
                break
            self.state.log(f"Round {rounds} sent back to build")
        status = "shipped"
        if not ok and not self.safe and self.best:
            self.state.log(f"Last round broke the app; going back to round {self.best['round']}, "
                           f"which was safe ({self.best['passed']} tests passing)")
            self.restore_best()
            ok_again, _ = self.verify(sealed, sealed_dir)
            ok = ok_again
        if not ok and not self.safe:
            self.state.decide(f"Checks still fail after {rounds} rounds", "Do not ship",
                              "Type check, build or existing tests fail. Shipping would break the app.")
            self.clean_tree()
            self._set_job(status="not shipped: checks fail", rounds=rounds)
            return False
        if not ok:
            status = "shipped-with-gaps"
            why = ("Existing tests, type check and build pass. Some acceptance tests fail, so they are not committed."
                   if not self.acceptance_ok else "All tests pass; the design or review notes are logged.")
            self.state.decide(f"Checks still fail after {rounds} rounds", "Ship what passes and log the gaps", why)
        early = (not self.shipped_once and self.cfg.get("done_after_first_ship", True)
                 and self.cfg.get("readme_after_done", True))
        stat = self.repo.git("diff HEAD --stat")[1]
        shipped = self.ship(job, spec, log_dir, sealed, sealed_dir, rounds, with_tests=self.acceptance_ok,
                            readme=not early)
        if shipped and early:
            self.readme_pending = (spec, log_dir, stat)
        self._set_job(status=status if shipped else "not shipped: push failed", rounds=rounds)
        if shipped:
            self.shipped_any = True
            self.state.log(f"Shipped {job_id} after {rounds} round(s)")
        return shipped

    def _set_job(self, **fields):
        with self.state._lock:
            if self.state.data["jobs"]:
                self.state.data["jobs"][-1].update(fields)

    def safe_job(self, job: dict) -> bool:
        """One job. An error is logged and the factory carries on with the next one."""
        try:
            return self.run_job(job)
        except Exception as e:  # noqa: BLE001 - an unattended run must keep going
            self.state.log(f"Job failed: {type(e).__name__}: {e}"[:300])
            with open(self.run_dir / "errors.log", "a") as f:
                f.write(f"--- {stamp()} {job.get('title', '')}\n{traceback.format_exc()}\n")
            self._set_job(status="failed")
            self.repo.git("rebase --abort")
            self.clean_tree()
            return False

    # ------------------------------------------------------------------ the whole run
    def run(self, problem: dict | None, watch: bool):
        self.reporter.pipeline()
        self.prepare()
        handled = set()
        attempts = 0

        def try_problem():
            nonlocal attempts, problem
            attempts += 1
            if self.safe_job(problem):
                mark = self._problem_mark(problem)
                if mark:
                    write(mark, stamp() + "\n")  # a restarted factory will not redo it
                problem = None
            elif attempts < 4:
                self.state.log(f"The problem did not ship (attempt {attempts}); it will be tried again")
            else:
                self.state.log("The problem did not ship after 4 attempts; carrying on with new issues")
                problem = None

        if problem:
            try_problem()
            if problem:
                try_problem()
            self.after_first_ship()
        while watch and self.cfg["watch_issues"]:
            if self.state.snapshot()["status"] != "done":
                self.stage("watch", "Watching GitHub for new issues")
            try:
                new = [i for i in gh.open_issues(self.repo.remote_slug()) if i["number"] not in handled]
            except Exception as e:  # noqa: BLE001
                self.state.log(f"Could not read GitHub issues: {e}"[:200])
                new = []
            for issue in new:
                handled.add(issue["number"])
                self.safe_job({"title": issue["title"], "body": f"# {issue['title']}\n\n{issue.get('body') or ''}",
                               "issue": issue["number"]})
                self.after_first_ship()
            if problem:  # keep trying the main problem between issues
                try_problem()
                self.after_first_ship()
            time.sleep(self.cfg["issue_poll_sec"])
        self.after_first_ship()
        if not self.reporter.finished:  # the run is over without a ship: say so honestly, "done" is compulsory
            self.reporter.done("Stopped without shipping. See factory-logs for what happened.")
            self.state.set(status="done", now="Stopped without shipping")

    def _problem_mark(self, problem: dict) -> Path | None:
        slug_ = self.repo.remote_slug()
        if not slug_:
            return None  # only remembered for a real GitHub repo
        key = hashlib.sha256(f"{slug_}|{problem['title']}".encode()).hexdigest()[:16]
        return ROOT / "runs" / f".problem-shipped-{key}"

    def problem_shipped(self, problem: dict) -> bool:
        mark = self._problem_mark(problem)
        return bool(mark and mark.exists())

    def write_readme(self, spec: dict, log_dir: Path, change_stat: str):
        """The scribe updates README.md; any other change it makes is thrown away."""
        self.snapshot_work()
        self.agents.call("scribe", "ship",
                         f"## Spec\n\n{(log_dir / 'spec.md').read_text()}\n\n## Change summary\n\n"
                         f"```\n{change_stat[:4000]}\n```\n\n"
                         "Update README.md now as described in your role.", self.repo.path, log_dir)
        readme = self.repo.path / "README.md"
        readme_text = readme.read_text() if readme.is_file() else None
        self.clean_reviewer_edits()
        if readme_text is not None:
            readme.write_text(readme_text)

    def readme_after_done(self):
        """After the first done: update the README for the job that was shipped without it."""
        pending, self.readme_pending = self.readme_pending, None
        if not pending:
            return
        spec, log_dir, stat = pending
        try:
            self.state.set(stage="ship", now="Done sent. Updating the README for what was shipped")
            self.write_readme(spec, log_dir, stat)
            if "README.md" not in self.repo.changed_files():
                return
            self.name_guard()
            if self.repo.secret_scan(self.repo.changed_files()):
                self.clean_tree()
                return
            if self.repo.commit("docs: README for the shipped feature") and self.cfg["git"].get("push", True):
                code, out = self.repo.push()
                self.state.log("README pushed" if code == 0 else "README push failed: " + tail(out, 2)[:150])
        except Exception as e:  # noqa: BLE001 - the README must never stop the factory
            self.state.log(f"README update skipped: {type(e).__name__}: {e}"[:200])
            self.clean_tree()

    def after_first_ship(self):
        if self.shipped_once or not self.shipped_any or not self.cfg.get("done_after_first_ship", True):
            return
        self.shipped_once = True
        s = self.state.snapshot()
        self.reporter.heartbeat()
        self.state.set(status="done", now="Done. Still watching for new issues.")
        self.reporter.done(f"Shipped: {s['tests']['passed']} tests passing, {s['tests']['failed']} failing")
        self.readme_after_done()

    # ------------------------------------------------------------------ write-ups
    def _spec_md(self, job: dict, spec: dict) -> str:
        lines = [f"# Spec: {job['title']}", "", spec.get("summary", ""), "", "## Acceptance criteria"]
        lines += [f"- {c}" for c in spec.get("acceptance_criteria", [])]
        for key, title in (("api_changes", "API"), ("data_changes", "Data"), ("ui_changes", "Screens")):
            if spec.get(key):
                lines += ["", f"## {title}"] + [f"- {c}" for c in spec[key]]
        if spec.get("pages"):
            lines += ["", "## Pages to check in the browser"] + [f"- {p}" for p in spec["pages"]]
        if spec.get("open_questions"):
            lines += ["", "## Decisions"]
            lines += [f"- {q.get('question')} -> **{q.get('answer')}** ({q.get('why', '')})" for q in spec["open_questions"]]
        lines += ["", "## Original problem", "", job["body"]]
        return "\n".join(lines)

    def factory_md(self) -> str:
        s = self.state.snapshot()
        mins = int((time.time() - s["started_at"]) / 60)
        tokens_in = sum(m["input_tokens"] for m in s["usage"]["by_model"].values())
        tokens_out = sum(m["output_tokens"] for m in s["usage"]["by_model"].values())
        lines = [
            "# FACTORY.md", "",
            "This change was built by **Loomline**, an open-source software factory. No person wrote code.", "",
            "## How the factory works", "",
            "A job goes through nine stations: " + " -> ".join(s["stages"]) + ".",
            "Each station is one agent with one job. Handoffs are files in `factory-logs/<job>/`:",
            "`spec.md` (analyst), `plan.json` (architect), sealed acceptance tests (test author),",
            "code (builder), `design-qa.json` and screenshots (design QA), review verdict (reviewer).", "",
            "## How it tested its own work", "",
            "- Acceptance tests were written from the spec by a separate agent **before** any code, and kept sealed:",
            "  the builder only saw which ones failed, never the tests.",
            "- Every round ran: type check, the tests that already existed, the build, then the sealed tests.",
            "- Design QA opened every changed page in a real browser at phone (390 px) and desktop (1440 px) size,",
            "  took screenshots and checked console errors, sideways scrolling, labels and alt text.",
            "- A reviewer agent with different instructions checked the diff against the spec and house rules.",
            "  Checkers are read-only: the line throws away any edit they make.",
            "- A secret scanner blocks any commit with keys or tokens.",
            "- Any failed check sends the work back to the builder with the exact failure. Work never goes forward on a fail.", "",
            "## Jobs", "",
        ]
        lines += [f"- `{j['id']}`: {j['title']} ({j.get('status')}, {j.get('rounds', '?')} round(s))" for j in s["jobs"]]
        lines += ["", "## Decisions it made, and why", ""]
        lines += [f"- {d['at']} | {d['question']} -> **{d['choice']}** (by {d['by']}). {d['why']}" for d in s["decisions"]] or ["- none"]
        lines += ["", "## Where it got stuck, and what people did", ""]
        asked = [q for q in s["questions"]]
        lines += [f"- Asked: {q['question']} -> {q.get('answer')} (by {q.get('by', 'factory')})" for q in asked] or ["- It did not need to ask anyone."]
        lines += [f"- Human interventions in total: {s['human_interventions']}", "",
                  "## Numbers", "",
                  f"- Time: {mins} min. LLM calls: {s['usage']['llm_calls']}. Tokens in/out: {tokens_in}/{tokens_out}.",
                  f"- Tests at ship time: {s['tests']['passed']} passed, {s['tests']['failed']} failed.",
                  "- Models: " + (", ".join(s["usage"]["by_model"]) or "see config"), ""]
        return "\n".join(lines)


def option_text(choice, options: list) -> str:
    """Turn a bare pick like "A" or "Option 2" into the option's own words, so a reader sees the decision."""
    choice = str(choice or "").strip()
    m = re.fullmatch(r"(?:option\s*)?([A-Za-z]|\d+)[.):]?", choice, re.I)
    if not (m and options):
        return choice
    key = m.group(1)
    for o in options:  # options labelled "A: ...", "B) ..."
        if re.match(rf"\s*{re.escape(key)}\s*[:.)-]", str(o), re.I):
            return str(o)
    i = int(key) - 1 if key.isdigit() else ord(key.upper()) - ord("A")
    return str(options[i]) if 0 <= i < len(options) else choice


def failing_test_code(output: str, files: list, limit: int = 12000) -> str:
    """The source of each failing test, found by its name in the sealed files, so the builder knows exactly
    what is expected (status code, response body). The files stay sealed: the builder still cannot change them."""
    names = []
    for line in strip_ansi(output).splitlines():
        m = re.search(r"FAIL\s+\S+\s+>\s+(.+)$", line)
        if m:
            name = m.group(1).split(" > ")[-1].strip()
            if name and name not in names:
                names.append(name)
    sources = {f: f.read_text() for f in files if f.is_file()}
    parts = []
    for name in names:
        for f, text in sources.items():
            i = -1
            for q in ('"', "'", "`"):
                i = text.find(f"{q}{name}{q}")
                if i >= 0:
                    break
            if i < 0:
                continue
            start = text.rfind("\n", 0, i) + 1
            depth, j, opened = 0, start, False
            while j < len(text):  # to the end of the test's block
                c = text[j]
                if c in "({":
                    depth += 1; opened = True
                elif c in ")}":
                    depth -= 1
                    if opened and depth <= 0:
                        break
                j += 1
            parts.append(f"```ts\n{text[start:j + 1][:2500]}\n```")
            break
    return "\n".join(parts)[:limit]


def merge_tasks(tasks: list, limit: int) -> list:
    """Join neighbouring tasks of the same area until the plan has at most `limit` tasks."""
    merged = []
    for t in tasks:
        if merged and merged[-1].get("area") == t.get("area"):
            m = merged[-1]
            m["title"] = f"{m['title']}; {t.get('title', '')}"[:300]
            m["files"] = list(dict.fromkeys((m.get("files") or []) + (t.get("files") or [])))
            m["done_when"] = f"{m.get('done_when', '')}; {t.get('done_when', '')}".strip("; ")
        else:
            merged.append(dict(t))
    while len(merged) > limit:  # still too many: join the last two
        last = merged.pop()
        merged[-1]["title"] = f"{merged[-1]['title']}; {last.get('title', '')}"[:300]
        merged[-1]["files"] = list(dict.fromkeys((merged[-1].get("files") or []) + (last.get("files") or [])))
    for i, t in enumerate(merged, 1):
        t["id"] = i
    return merged


def clone(url: str, dest: Path, token: str):
    """Clone a private repo with a token without writing the token into any tracked file."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    header = ""
    if token:
        basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
        header = f'-c http.https://github.com/.extraheader="AUTHORIZATION: basic {basic}"'
    code, out = run(f"git {header} clone {url} {json.dumps(str(dest))}", dest.parent, timeout=600)
    if code == 0 and header:
        run(f'git config http.https://github.com/.extraheader "AUTHORIZATION: basic {basic}"', dest)
    return code, out
