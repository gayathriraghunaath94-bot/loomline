"""Loomline command line.

    python3 -m factory preflight            check the machine, models, repo and big screen
    python3 -m factory clone <repo-url>     clone the problem repo into the workspace
    python3 -m factory run --problem FILE   start the line (then hands off)
    python3 -m factory answer q1 "text"     answer a question the factory asked
    python3 -m factory note "text"          record a human intervention (restart, approval)
    python3 -m factory dashboard            open the control screen on its own
    python3 -m factory report-test          send one pipeline + heartbeat to the big screen
    python3 -m factory rehearse             full dry run on a toy app, no models, no tokens
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import sys
import subprocess
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config as config_mod
from . import dashboard, meter
from .config import STAGES
from .desk import answer as write_answer
from .pipeline import Line, clone
from .reporter import Reporter
from .state import State
from .util import ROOT, load_env, run, write


def backup_model(cfg: dict) -> dict | None:
    """The team OpenRouter credit as a backup (or first choice, if backup_first is set in the config)."""
    if not (os.environ.get("OPENROUTER_BASE_URL") and os.environ.get("OPENROUTER_API_KEY")) or not cfg.get("backup_model"):
        return None
    return {"name": "OpenRouter", "base": os.environ["OPENROUTER_BASE_URL"], "key": os.environ["OPENROUTER_API_KEY"],
            "model": cfg["backup_model"], "first": bool(cfg.get("backup_first"))}


def _cfg(args) -> dict:
    if getattr(args, "_cfg", None):
        return args._cfg
    load_env(ROOT / ".env")
    path = Path(args.config) if getattr(args, "config", None) else None
    return config_mod.load(path)


def _reporter(state: State) -> Reporter:
    return Reporter(os.environ.get("FLOOR_URL", ""), os.environ.get("FLOOR_TOKEN", ""), state)


# ------------------------------------------------------------------ preflight
def cmd_preflight(args):
    cfg = _cfg(args)
    ws = Path(cfg["workspace"])
    results = []

    def check(name, ok, detail=""):
        results.append(ok)
        print(f"  {'PASS' if ok else 'FAIL'}  {name}" + (f"  ({detail})" if detail else ""))

    print("\nLoomline preflight\n")
    for tool, want in (("git", None), ("node", 22), ("pnpm", 10), ("docker", None), ("opencode", None)):
        path = shutil.which(tool)
        if not path:
            check(f"{tool} installed", False, "not found, see docs/SETUP-GUIDE.md")
            continue
        _, out = run(f"{tool} --version", ROOT, timeout=30)
        m = re.search(r"(\d+)\.", out)
        ok = want is None or (m and int(m.group(1)) >= want)
        check(f"{tool} {('>= ' + str(want)) if want else ''}".strip(), bool(ok), out.strip().splitlines()[0][:60] if out.strip() else "")
    code, _ = run("docker info", ROOT, timeout=30) if shutil.which("docker") else (1, "")
    check("Docker is running", code == 0, "open Docker Desktop" if code else "")

    for key in ("LLM_BASE_URL", "LLM_API_KEY", "FLOOR_URL", "FLOOR_TOKEN", "GITHUB_TOKEN"):
        val = os.environ.get(key, "")
        ok = bool(val) and "SERVER" not in val
        check(f".env has {key}", ok, "" if ok else f"run: python3 scripts/set_secret.py {key}")

    # model through the meter: proves the OpenAI-compatible switch works
    state = State(ROOT / "runs" / "preflight", STAGES)
    if os.environ.get("LLM_BASE_URL"):
        server = meter.start(os.environ["LLM_BASE_URL"], os.environ.get("LLM_API_KEY", ""), state, cfg["meter_port"],
                     backup_model(cfg))
        model = cfg["models"]["builder"].split("/", 1)[-1]
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{cfg['meter_port']}/v1/chat/completions",
                                         data=json.dumps({"model": model, "max_tokens": 5,
                                                          "messages": [{"role": "user", "content": "Reply with OK"}]}).encode(),
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=60) as r:
                reply = json.loads(r.read())
            answered = ", ".join(state.snapshot()["usage"]["by_model"]) or model
            check(f"model '{answered}' answers through the meter", True,
                  f"{state.snapshot()['usage']['llm_calls']} call metered")
        except urllib.error.HTTPError as e:
            check(f"model '{model}' answers through the meter", False,
                  meter.MODEL_ERRORS.get(e.code, f"HTTP {e.code}: {str(e)[:100]}"))
        except Exception as e:  # noqa: BLE001
            check(f"model '{model}' answers through the meter", False, str(e)[:120])
        if shutil.which("opencode") and (ws / ".git").exists():
            from .agents import write_harness_config
            write_harness_config(ws, cfg["models"]["builder"], cfg["meter_port"], cfg.get("context_window", 131072))
            code, out = run(f'opencode run --auto -m {cfg["models"]["builder"]} "Reply with the single word OK"', ws, timeout=240,
                            env={"LOOMLINE_METER_KEY": "metered"})
            check("OpenCode runs a prompt through the meter", code == 0 and "OK" in out.upper(),
                  out.strip().splitlines()[-1][:100] if out.strip() else f"exit {code}")
        server.shutdown()

    check("workspace cloned", (ws / ".git").exists(), str(ws.relative_to(ROOT)) if ws.is_relative_to(ROOT) else str(ws))
    if (ws / ".git").exists():
        code, out = run("git push --dry-run origin HEAD:main", ws, timeout=60)
        check("factory can push to main", code == 0, out.strip().splitlines()[-1][:100] if code and out.strip() else "")
        code, _ = run("npx --no-install playwright --version", ws, timeout=60)
        if code != 0:
            code, _ = run("npx --no-install playwright --version", ROOT / "tools", timeout=60)
        check("Playwright for screenshots (app or tools/)", code == 0,
              "run: npm install --prefix tools playwright && npx --prefix tools playwright install chromium firefox webkit"
              if code else "")
    print(f"\n{sum(results)}/{len(results)} checks passed.\n")
    return 0 if all(results) else 1


# ------------------------------------------------------------------ run
def _watch_notes(run_dir: Path, state: State, reporter: Reporter):
    notes = run_dir / "notes"
    notes.mkdir(exist_ok=True)
    seen = set()
    while True:
        for f in sorted(notes.glob("*.txt")):
            if f.name not in seen:
                seen.add(f.name)
                state.bump("human_interventions")
                state.log("Human intervention: " + f.read_text().strip()[:200])
                reporter.intervention(f.read_text().strip())
        time.sleep(3)


def cmd_run(args):
    cfg = _cfg(args)
    run_dir = ROOT / "runs" / time.strftime("%Y%m%d-%H%M%S")
    state = State(run_dir, STAGES)
    if getattr(args, "no_report", False) or cfg.get("report") is False:
        reporter = Reporter("", "", state)  # practice: nothing reaches the big screen, so no early "done"
        print("Big screen: off for this run (practice)")
    else:
        reporter = _reporter(state)
    if os.environ.get("LLM_BASE_URL"):
        meter.start(os.environ["LLM_BASE_URL"], os.environ.get("LLM_API_KEY", ""), state, cfg["meter_port"],
                     backup_model(cfg))
    dashboard.serve(cfg["dashboard_port"], Path(cfg["workspace"]), run_dir, background=True)
    print(f"Control screen: http://127.0.0.1:{cfg['dashboard_port']}")
    reporter.start_timer()
    threading.Thread(target=_watch_notes, args=(run_dir, state, reporter), daemon=True).start()
    if args.restart:
        state.bump("human_interventions")
        state.log("Factory restarted by a person")

    problem = None
    if args.problem:
        p = Path(args.problem)
        if not p.exists():
            p = Path(cfg["workspace"]) / args.problem
        body = p.read_text()
        title = next((l.lstrip("# ").strip() for l in body.splitlines() if l.strip()), "Problem")
        problem = {"title": title[:100], "body": body}
    if getattr(args, "auto_restart", False):
        state.log("Restarted automatically after a stop (no person involved)")
    line = Line(cfg, state, reporter, run_dir)
    if problem and line.problem_shipped(problem):
        state.log(f"'{problem['title']}' already shipped before the restart; watching for new issues")
        problem = None
    try:
        line.run(problem, watch=not args.no_watch)
    except KeyboardInterrupt:
        state.log("Stopped by a person (Ctrl+C)")
    except Exception as e:  # noqa: BLE001
        state.set(status="blocked", now=f"Stopped: {str(e)[:150]}")
        reporter.heartbeat()
        print(f"[loomline] blocked: {e}", file=sys.stderr)
        return 1
    finally:
        reporter.stop()
    return 0


def cmd_rehearse(args):
    """Dry run of the whole line on a toy repo with a scripted agent. Costs nothing."""
    code, out = run(f"{sys.executable} {ROOT / 'scripts' / 'make_rehearsal_app.py'}", ROOT)
    print(out.strip())
    if code:
        return code
    args.config = str(ROOT / "config" / "rehearsal.json")
    args.problem = str(ROOT / "workspace" / "rehearsal-app" / "PROBLEM.md")
    args.no_watch, args.restart = True, False
    args.no_report = True  # a rehearsal must never reach the real big screen
    return cmd_run(args)


def cmd_clone(args):
    cfg = _cfg(args)
    dest = Path(cfg["workspace"])
    if dest.exists():
        print(f"{dest} already exists. Delete it first if you want a fresh clone.")
        return 1
    code, out = clone(args.url, dest, os.environ.get("GITHUB_TOKEN", ""))
    print(out.strip() or ("Cloned." if code == 0 else "Clone failed."))
    return code


def cmd_answer(args):
    run_dir = dashboard.latest_run_dir()
    if not run_dir:
        print("No run found.")
        return 1
    write_answer(run_dir, args.qid, args.text)
    print(f"Answer for {args.qid} handed to the factory.")
    return 0


def cmd_note(args):
    run_dir = dashboard.latest_run_dir()
    if not run_dir:
        print("No run found.")
        return 1
    write(run_dir / "notes" / f"{int(time.time())}.txt", args.text)
    print("Noted as a human intervention.")
    return 0


def cmd_dashboard(args):
    cfg = _cfg(args)
    dashboard.serve(cfg["dashboard_port"], Path(cfg["workspace"]))


def cmd_report_test(args):
    _cfg(args)
    state = State(ROOT / "runs" / "report-test", STAGES)
    state.set(now="Loomline report test")
    r = _reporter(state)
    if not r.enabled:
        print("FLOOR_URL and FLOOR_TOKEN must be set in .env")
        return 1
    for name, fn in (("pipeline", r.pipeline), ("heartbeat", r.heartbeat)):
        code = fn()
        print(f"{name}: HTTP {code}  {r.last_reply or ''}"[:300])
    return 0


STANDBY_NOW = "Factory online, waiting for the problem statement"


def _ready(cfg: dict, problem: str | None) -> tuple[bool, str]:
    """Can the real run start? The app is cloned and the problem file is written (and not still changing)."""
    ws = Path(cfg["workspace"])
    if run("git rev-parse --verify -q HEAD", ws, timeout=30)[0] != 0 if (ws / ".git").exists() else True:
        return False, "the app is not cloned yet (python3 -m factory clone <repo URL>)"
    if problem:
        p = Path(problem).expanduser()
        if not p.is_file() or not p.read_text().strip():
            return False, f"the problem file {problem} is not written yet"
        if time.time() - p.stat().st_mtime < 10:
            return False, "the problem file was just saved; waiting 10 s in case it is still being edited"
    return True, ""


def standby(cfg: dict, until=None, no_report: bool = False) -> bool:
    """Keep the big-screen tile green (a heartbeat every 60 s) while nothing is running yet.
    Returns True when `until()` says go, False if a person pressed Ctrl-C."""
    state = State(ROOT / "runs" / "standby", STAGES)
    state.set(now=STANDBY_NOW)
    reporter = Reporter("", "", state) if no_report else _reporter(state)
    if reporter.finished:
        print("This team already sent done to the big screen; standby sends nothing (it would clear the finish time).")
    reporter.pipeline() if not reporter.finished else None
    print(f"Standby: telling the big screen every 60 s: {STANDBY_NOW}. Ctrl-C to stop.", flush=True)
    last_reason, beat = None, 0.0
    try:
        while True:
            if until:
                go, reason = until()
                if go:
                    return True
                if reason != last_reason:
                    print(f"[standby] waiting: {reason}", flush=True)
                    last_reason = reason
            if time.time() - beat >= 60:
                code = reporter.heartbeat()
                beat = time.time()
                if code not in (None, 200, 202):
                    print(f"[standby] big screen replied HTTP {code}: {reporter.last_reply}"[:300], flush=True)
            time.sleep(5)
    except KeyboardInterrupt:
        print("Standby stopped.")
        return False


def cmd_standby(args):
    standby(_cfg(args), no_report=args.no_report)
    return 0


def _same_repo(a: str, b: str) -> bool:
    norm = lambda u: re.sub(r"(\.git)?/*$", "", u.strip().lower().replace("git@github.com:", "https://github.com/"))
    return norm(a) == norm(b)


def prepare_repo(cfg: dict, url: str) -> bool:
    """Clone the app (unless that repo is already there) and run the preflight checks, in one go.
    An older app folder is moved aside, never deleted."""
    ws = Path(cfg["workspace"])
    if (ws / ".git").exists():
        code, current = run("git remote get-url origin", ws, timeout=30)
        if code == 0 and _same_repo(current, url):
            print(f"[loomline] {url} is already cloned; using it", flush=True)
        else:
            aside = ws.with_name(f"{ws.name}-old-{time.strftime('%H%M%S')}")
            ws.rename(aside)
            print(f"[loomline] a different app was in {ws.name}; moved it to {aside.name}", flush=True)
    elif ws.exists():
        aside = ws.with_name(f"{ws.name}-old-{time.strftime('%H%M%S')}")
        ws.rename(aside)
    if not (ws / ".git").exists():
        print(f"[loomline] cloning {url}", flush=True)
        code, out = clone(url, ws, os.environ.get("GITHUB_TOKEN", ""))
        if code != 0:
            print("[loomline] clone failed. Check the URL, and that the GitHub token can see this repo "
                  "(runbook, step 2).\n" + out.strip()[-400:], flush=True)
            return False
    print("[loomline] checking everything before the start", flush=True)
    if cmd_preflight(argparse.Namespace(config=None, _cfg=cfg)) != 0:
        print("[loomline] some checks failed (above). Starting anyway: the factory works round what it can, "
              "and each line says how to fix it.", flush=True)
    return True


def cmd_day(args):
    """Supervisor. Starts `run` and starts it again whenever it stops, so no person has to restart it (a
    restart by a person counts as an intervention). Ctrl-C here stops everything."""
    cfg = _cfg(args)
    if getattr(args, "repo", None) and not prepare_repo(cfg, args.repo):
        return 1
    if not _ready(cfg, args.problem)[0]:
        if not standby(cfg, until=lambda: _ready(cfg, args.problem), no_report=args.no_report):
            return 0
        print("[loomline] the app and the problem are ready: starting the factory", flush=True)
    restarts = 0
    while True:
        cmd = [sys.executable, "-m", "factory"] + (["--config", args.config] if args.config else []) + ["run"]
        if args.problem:
            cmd += ["--problem", str(Path(args.problem).expanduser().resolve())]
        if args.no_report:
            cmd.append("--no-report")
        if restarts:
            cmd.append("--auto-restart")
        started = time.time()
        try:
            code = subprocess.call(cmd, cwd=str(ROOT))
        except KeyboardInterrupt:
            print("Stopped by a person.")
            return 0
        if code == 0:
            return 0  # it finished normally (or a person stopped it): nothing to restart
        if time.time() - started > 600:
            restarts = 0  # it ran a good while: a fresh problem, not a crash loop
        restarts += 1
        if restarts > 20:
            print("The factory stopped 20 times in a row. Ask an organiser for help.")
            return 1
        wait = min(15 * restarts, 120)
        print(f"[loomline] the factory stopped (exit {code}); starting it again in {wait} s. Ctrl-C to stop.")
        try:
            time.sleep(wait)
        except KeyboardInterrupt:
            return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python3 -m factory", description="Loomline software factory")
    ap.add_argument("--config", help="config file (default config/factory.json)")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("preflight").set_defaults(fn=cmd_preflight)
    p = sub.add_parser("clone"); p.add_argument("url"); p.set_defaults(fn=cmd_clone)
    p = sub.add_parser("run")
    p.add_argument("--problem", help="problem statement file (path, or relative to the workspace)")
    p.add_argument("--no-watch", action="store_true", help="stop after the problem instead of watching issues")
    p.add_argument("--restart", action="store_true", help="say this run is a restart by a person (counted)")
    p.add_argument("--no-report", action="store_true", help="practice: send nothing to the big screen")
    p.add_argument("--auto-restart", action="store_true", help=argparse.SUPPRESS)
    p.set_defaults(fn=cmd_run)
    p = sub.add_parser("standby", help="before the reveal: keep the big-screen tile green, waiting for the problem")
    p.add_argument("--no-report", action="store_true", help="practice: send nothing to the big screen")
    p.set_defaults(fn=cmd_standby)
    p = sub.add_parser("day", help="the whole day with nobody at the keyboard: runs the factory, restarts it if it stops")
    p.add_argument("--repo", help="the app's GitHub URL: cloned and checked first (one command at the reveal)")
    p.add_argument("--problem", help="problem statement file")
    p.add_argument("--no-report", action="store_true", help="practice: send nothing to the big screen")
    p.set_defaults(fn=cmd_day)
    p = sub.add_parser("answer"); p.add_argument("qid"); p.add_argument("text"); p.set_defaults(fn=cmd_answer)
    p = sub.add_parser("note"); p.add_argument("text"); p.set_defaults(fn=cmd_note)
    sub.add_parser("dashboard").set_defaults(fn=cmd_dashboard)
    sub.add_parser("report-test").set_defaults(fn=cmd_report_test)
    sub.add_parser("rehearse").set_defaults(fn=cmd_rehearse)
    args = ap.parse_args(argv)
    return args.fn(args) or 0


if __name__ == "__main__":
    sys.exit(main())
