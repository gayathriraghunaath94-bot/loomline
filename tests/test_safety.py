"""The rules that cost points if broken: never 'working' after 'done', never ship code that breaks the app,
never change an existing test, checkers cannot change what ships, secrets stay out of agents' reach.

Run:  python3 -m unittest tests.test_safety -v
"""
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from factory.config import DEFAULTS, STAGES  # noqa: E402
from factory.pipeline import Line  # noqa: E402
from factory.repo import Repo, count_tests  # noqa: E402
from factory.reporter import Reporter  # noqa: E402
from factory.state import State  # noqa: E402
from factory.util import extract_json, run  # noqa: E402


class Floor(BaseHTTPRequestHandler):
    got = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        Floor.got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
        self.send_response(202)
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")


def git_repo() -> Path:
    work = Path(tempfile.mkdtemp())
    for args in (["init", "-q"], ["config", "user.name", "t"], ["config", "user.email", "t@example.com"]):
        subprocess.run(["git", *args], cwd=work, check=True)
    (work / "src").mkdir()
    (work / "src" / "app.ts").write_text("export const a = 1;\n")
    (work / "src" / "app.test.ts").write_text("it('a', () => {});\n")
    (work / "src" / "b.spec.ts").write_text("it('b', () => {});\n")
    subprocess.run(["git", "add", "."], cwd=work, check=True)
    subprocess.run(["git", "commit", "-qm", "start"], cwd=work, check=True)
    return work


def make_line(work: Path) -> Line:
    cfg = json.loads(json.dumps(DEFAULTS))
    cfg.update(workspace=str(work), max_build_rounds=2)
    run_dir = Path(tempfile.mkdtemp())
    state = State(run_dir, STAGES)
    return Line(cfg, state, Reporter("", "", state), run_dir)


class ReporterAfterDone(unittest.TestCase):
    def test_nothing_working_after_done(self):
        Floor.got.clear()
        server = ThreadingHTTPServer(("127.0.0.1", 0), Floor)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            state = State(Path(tempfile.mkdtemp()), STAGES)
            r = Reporter(f"http://127.0.0.1:{server.server_address[1]}", "ft_test", state)
            r.heartbeat()
            r.done("Shipped")
            state.set(status="working", stage="build")  # a new GitHub issue starts after done
            r.heartbeat()
            kinds = [e["type"] for e in Floor.got]
            self.assertEqual(kinds, ["heartbeat", "done"])
        finally:
            server.shutdown()

    def test_a_restarted_factory_remembers_done(self):
        state = State(Path(tempfile.mkdtemp()), STAGES)
        first = Reporter("https://screen.invalid", "ft_restart_test", state)  # unreachable: send() just fails
        first.done("Shipped")
        try:
            again = Reporter("https://screen.invalid", "ft_restart_test", state)
            self.assertTrue(again.finished)
            self.assertIsNone(again.heartbeat())
        finally:
            first._done_mark.unlink()


class ShipOnlySafeWork(unittest.TestCase):
    def stub(self, safe: bool, acceptance_ok: bool):
        line = make_line(git_repo())
        calls = {"ship": [], "clean": 0}
        line.intake = lambda job, log_dir: {}
        line.blueprint = lambda job, spec, log_dir: {"tasks": []}
        line.seal_tests = lambda spec, log_dir, sealed_dir, before_collect=None: []
        line.build = lambda *a: None

        def verify(sealed, sealed_dir):
            line.safe, line.acceptance_ok = safe, acceptance_ok
            return False, "checks fail"
        line.verify = verify
        line.clean_tree = lambda: calls.__setitem__("clean", calls["clean"] + 1)
        line.ship = lambda *a, **k: calls["ship"].append(k) or True
        return line, calls

    def test_breaking_work_is_never_shipped(self):
        line, calls = self.stub(safe=False, acceptance_ok=False)
        self.assertFalse(line.run_job({"title": "x", "body": "x"}))
        self.assertEqual(calls["ship"], [])
        self.assertGreaterEqual(calls["clean"], 1)

    def test_failing_acceptance_tests_are_not_committed(self):
        line, calls = self.stub(safe=True, acceptance_ok=False)
        self.assertTrue(line.run_job({"title": "x", "body": "x"}))
        self.assertEqual(calls["ship"], [{"with_tests": False, "readme": False}])  # README after done

    def test_a_crashing_job_does_not_stop_the_factory(self):
        line, _ = self.stub(safe=True, acceptance_ok=True)
        line.intake = lambda job, log_dir: (_ for _ in ()).throw(ValueError("bad reply"))
        self.assertFalse(line.safe_job({"title": "x", "body": "x"}))
        self.assertIn("Job failed: ValueError", (line.run_dir / "events.log").read_text())


class ExistingTestsAndCheckers(unittest.TestCase):
    def test_existing_tests_are_put_back(self):
        work = git_repo()
        line = make_line(work)
        (work / "src" / "app.test.ts").write_text("it.skip('a', () => {});\n")
        (work / "src" / "b.spec.ts").unlink()
        (work / "src" / "new.test.ts").write_text("it('new', () => {});\n")
        restored = line.protect_existing_tests([])
        self.assertEqual(sorted(restored), ["src/app.test.ts (its new tests kept in src/app.added.test.ts)", "src/b.spec.ts"])
        self.assertEqual((work / "src" / "app.added.test.ts").read_text(), "it.skip('a', () => {});\n")
        self.assertEqual((work / "src" / "app.test.ts").read_text(), "it('a', () => {});\n")
        self.assertTrue((work / "src" / "b.spec.ts").exists())
        self.assertTrue((work / "src" / "new.test.ts").exists())  # the builder's own new tests stay

    def test_a_checker_commit_is_dropped_and_work_kept(self):
        work = git_repo()
        line = make_line(work)
        start = line.repo.head()
        (work / "src" / "app.ts").write_text("export const a = 2;\n")  # the builder's work
        (work / "factory-logs").mkdir()
        (work / "factory-logs" / "note.md").write_text("log")
        line.snapshot_work()
        (work / "src" / "app.ts").write_text("export const a = 3;\n")  # a checker edits and commits
        subprocess.run(["git", "commit", "-qam", "sneaky"], cwd=work, check=True)
        line.clean_reviewer_edits()
        self.assertEqual(line.repo.head(), start)
        self.assertEqual((work / "src" / "app.ts").read_text(), "export const a = 2;\n")
        self.assertTrue((work / "factory-logs" / "note.md").exists())


class Helpers(unittest.TestCase):
    def test_extract_json_keeps_the_outer_object(self):
        self.assertEqual(extract_json('{"tasks":[{"id":1},{"id":2}]}'), {"tasks": [{"id": 1}, {"id": 2}]})
        self.assertEqual(extract_json('see { this } then {"approve": false}'), {"approve": False})

    def test_count_tests_edge_cases(self):
        self.assertEqual(count_tests(" Test Files  1 failed | 1 passed (2)\n      Tests  3 passed (3)\n"), (3, 1))
        self.assertEqual(count_tests("apps/api test:       Tests  3 passed (3)\n"), (3, 0))

    def test_secrets_are_hidden_from_commands(self):
        os.environ["GITHUB_TOKEN"] = "github_pat_should_not_leak_1234567890"
        try:
            code, out = run("echo [$GITHUB_TOKEN]", Path("."))
            self.assertEqual(out.strip(), "[]")
        finally:
            del os.environ["GITHUB_TOKEN"]

    def test_timeout_stops_everything_it_started(self):
        code, _ = run("sleep 30 & sleep 30", Path("."), timeout=1)
        self.assertEqual(code, 124)

    def test_secret_scan(self):
        work = git_repo()
        (work / "src" / "login.test.ts").write_text('const password = "Passw0rd123";\n')
        (work / "src" / "cfg.ts").write_text('const k = "llm_abcdefabcdefabcdefabcdef1234";\n')
        found = Repo(work, {}).secret_scan(["src/login.test.ts", "src/cfg.ts"])
        self.assertEqual(len(found), 1)
        self.assertIn("cfg.ts", found[0])


class NobodyAtTheKeyboard(unittest.TestCase):
    def test_supervisor_restarts_a_stopped_factory(self):
        import factory.__main__ as cli
        calls, codes = [], [1, -9, 0]
        old_call, old_sleep, old_ready = cli.subprocess.call, cli.time.sleep, cli._ready
        cli.subprocess.call = lambda cmd, cwd=None: calls.append(cmd) or codes.pop(0)
        cli.time.sleep = lambda s: None
        cli._ready = lambda cfg, problem: (True, "")
        try:
            args = cli.argparse.Namespace(config=None, problem="problem.md", no_report=True)
            self.assertEqual(cli.cmd_day(args), 0)
        finally:
            cli.subprocess.call, cli.time.sleep, cli._ready = old_call, old_sleep, old_ready
        self.assertEqual(len(calls), 3)  # crashed, killed, then finished normally: no more restarts
        self.assertNotIn("--auto-restart", calls[0])
        self.assertIn("--auto-restart", calls[1])
        self.assertIn("--no-report", calls[2])

    def test_unclear_points_are_decided_without_asking(self):
        line = make_line(git_repo())
        line.cfg["ask_humans"] = False
        asked = []
        line.desk.ask = lambda *a, **k: asked.append(a) or "x"
        line.agents.call = lambda *a, **k: (
            '{"summary": "s", "acceptance_criteria": ["a"], "open_questions": '
            '[{"question": "Trim names?", "options": ["yes", "no"], "recommended": "yes", "blocking": true}, '
            '"Plain string question?"]}')
        log_dir = Path(tempfile.mkdtemp())
        spec = line.intake({"title": "t", "body": "b"}, log_dir)
        self.assertEqual(asked, [])
        self.assertEqual(spec["open_questions"][0]["answer"], "yes")
        decided = [d["question"] for d in line.state.snapshot()["decisions"]]
        self.assertEqual(decided, ["Trim names?", "Plain string question?"])
        self.assertEqual(line.state.snapshot()["human_interventions"], 0)


class WaitingForTheReveal(unittest.TestCase):
    def test_day_starts_only_when_app_and_problem_are_ready(self):
        import factory.__main__ as cli
        empty = Path(tempfile.mkdtemp())
        self.assertFalse(cli._ready({"workspace": str(empty / "app")}, "x.md")[0])  # not cloned
        work = git_repo()
        cfg = {"workspace": str(work)}
        missing = str(empty / "problem.md")
        self.assertFalse(cli._ready(cfg, missing)[0])  # no problem file yet
        (empty / "problem.md").write_text("# Title\nbody")
        self.assertFalse(cli._ready(cfg, missing)[0])  # just saved: maybe still being edited
        old = cli.time.time() - 60
        os.utime(empty / "problem.md", (old, old))
        self.assertTrue(cli._ready(cfg, missing)[0])
        self.assertTrue(cli._ready(cfg, None)[0])  # problem comes as a GitHub issue


class CommandsReachTheRightCode(unittest.TestCase):
    def test_each_command_runs_its_own_function(self):
        import factory.__main__ as cli
        names = ["cmd_run", "cmd_day", "cmd_standby", "cmd_preflight", "cmd_report_test", "cmd_rehearse"]
        saved = {n: getattr(cli, n) for n in names}
        seen = []
        for n in names:
            setattr(cli, n, (lambda name: lambda args: seen.append((name, args)) or 0)(n))
        try:
            cli.main(["run", "--problem", "p.md", "--restart", "--auto-restart", "--no-report"])
            cli.main(["day", "--problem", "p.md", "--no-report"])
            cli.main(["standby"])
            cli.main(["preflight"])
            cli.main(["report-test"])
        finally:
            for n, f in saved.items():
                setattr(cli, n, f)
        self.assertEqual([s[0] for s in seen], ["cmd_run", "cmd_day", "cmd_standby", "cmd_preflight", "cmd_report_test"])
        run_args = seen[0][1]
        self.assertTrue(run_args.restart and run_args.auto_restart and run_args.no_report)
        self.assertEqual(seen[1][1].problem, "p.md")


class Faster(unittest.TestCase):
    def test_architect_and_test_author_work_at_the_same_time(self):
        import time as _t
        line = make_line(git_repo())
        spans = {}
        line.intake = lambda job, log_dir: {}

        def blueprint(job, spec, log_dir):
            spans["architect"] = (_t.time(), _t.sleep(0.4) or _t.time())
            return {"tasks": []}

        def seal_tests(spec, log_dir, sealed_dir, before_collect=None):
            start = _t.time(); _t.sleep(0.4)
            before_collect()  # the architect must be finished before the tests are collected
            spans["tests"] = (start, _t.time())
            self.assertIn("architect", spans)
            return []
        line.blueprint, line.seal_tests = blueprint, seal_tests
        line.build = lambda *a: None
        class Stop(Exception):
            pass

        def verify(*a):
            raise Stop("stop after planning")
        line.verify = verify
        with self.assertRaises(Stop):
            line.run_job({"title": "x", "body": "x"})
        a, t = spans["architect"], spans["tests"]
        self.assertLess(max(a[0], t[0]), min(a[1], t[1]))  # the two overlapped

    def test_an_architect_error_reaches_the_job(self):
        line = make_line(git_repo())
        line.intake = lambda job, log_dir: {}
        line.blueprint = lambda *a: (_ for _ in ()).throw(ValueError("bad plan"))
        line.seal_tests = lambda spec, log_dir, sealed_dir, before_collect=None: before_collect() or []
        self.assertFalse(line.safe_job({"title": "x", "body": "x"}))
        self.assertIn("ValueError: bad plan", (line.run_dir / "events.log").read_text())

    def test_readme_waits_until_done_is_sent(self):
        work = git_repo()
        line = make_line(work)
        line.cfg["git"]["push"] = False
        order = []
        line.reporter.done = lambda msg: order.append("done")

        def scribe(role, station, task, cwd, log_dir):
            order.append(role)
            (work / "README.md").write_text("# App\n\nNew feature.\n")
            (work / "src" / "app.ts").write_text("scribe must not change code")
            return "ok"
        line.agents.call = scribe
        log_dir = work / "factory-logs" / "job"
        write_spec = log_dir / "spec.md"
        write_spec.parent.mkdir(parents=True); write_spec.write_text("spec")
        line.shipped_any = True
        line.readme_pending = ({}, log_dir, "1 file changed")
        line.after_first_ship()
        self.assertEqual(order, ["done", "scribe"])
        self.assertEqual(line.repo.git("log -1 --format=%s")[1].strip(), "docs: README for the shipped feature")
        self.assertEqual((work / "src" / "app.ts").read_text(), "export const a = 1;\n")

    def test_day_repo_clones_or_reuses(self):
        import factory.__main__ as cli
        self.assertTrue(cli._same_repo("https://github.com/A/b.git", "https://github.com/a/B/"))
        self.assertTrue(cli._same_repo("git@github.com:a/b.git", "https://github.com/a/b"))
        self.assertFalse(cli._same_repo("https://github.com/a/b", "https://github.com/a/c"))
        origin = git_repo()
        root = Path(tempfile.mkdtemp())
        ws = root / "app"
        (ws / "stale").mkdir(parents=True)  # an old practice folder
        old_pf = cli.cmd_preflight
        cli.cmd_preflight = lambda args: 0
        try:
            self.assertTrue(cli.prepare_repo({"workspace": str(ws)}, str(origin)))
            self.assertTrue((ws / "src" / "app.ts").exists())
            self.assertEqual(len(list(root.glob("app-old-*"))), 1)  # moved aside, not deleted
            self.assertTrue(cli.prepare_repo({"workspace": str(ws)}, str(origin)))  # same repo: reused
            self.assertEqual(len(list(root.glob("app-old-*"))), 1)
        finally:
            cli.cmd_preflight = old_pf


class SmallPlans(unittest.TestCase):
    def test_too_many_tasks_are_merged_by_area(self):
        from factory.pipeline import merge_tasks
        ts = [{"id": i, "area": a, "title": f"t{i}", "files": [f"f{i}"]}
              for i, a in enumerate(["api"] * 7 + ["web"] * 3, 1)]
        out = merge_tasks(ts, 6)
        self.assertEqual([t["area"] for t in out], ["api", "web"])
        self.assertEqual(out[0]["files"], [f"f{i}" for i in range(1, 8)])
        many = [{"id": i, "area": a, "title": "t"} for i, a in enumerate("abababab", 1)]
        self.assertEqual(len(merge_tasks(many, 6)), 6)


class BuilderSeesWhatFails(unittest.TestCase):
    def test_failing_test_code_is_found_by_name(self):
        from factory.pipeline import failing_test_code
        f = Path(tempfile.mkdtemp()) / "notes.acceptance.test.ts"
        f.write_text('describe("notes", () => {\n  it("archives a note", async () => {\n'
                     '    expect(res.statusCode).toBe(200);\n    expect(res.json().archived).toBe(true);\n  });\n'
                     '  it("lists notes", () => { expect(1).toBe(1); });\n});\n')
        out = ("apps/api test:  FAIL  src/notes.acceptance.test.ts > notes > archives a note\n"
               "apps/api test: SyntaxError: Unexpected end of JSON input\n")
        code = failing_test_code(out, [f])
        self.assertIn("expect(res.json().archived).toBe(true)", code)
        self.assertNotIn("lists notes", code)

    def test_a_round_that_breaks_the_app_falls_back_to_the_best_safe_round(self):
        work = git_repo()
        line = make_line(work)
        line.intake = lambda job, log_dir: {}
        line.blueprint = lambda job, spec, log_dir: {"tasks": []}
        line.seal_tests = lambda spec, log_dir, sealed_dir, before_collect=None: (before_collect and before_collect()) or []
        rounds = {"n": 0}

        def build(spec, plan, log_dir, feedback, round_no):
            rounds["n"] = round_no
            (work / "src" / "app.ts").write_text("good\n" if round_no == 1 else "broken\n")
        line.build = build

        def verify(sealed, sealed_dir):
            good = (work / "src" / "app.ts").read_text() == "good\n"
            line.safe, line.acceptance_ok = good, False
            line.state.set(tests={"passed": 5 if good else 1, "failed": 1})
            return False, "acceptance fails"
        line.verify = verify
        shipped = []
        line.ship = lambda *a, **k: shipped.append((work / "src" / "app.ts").read_text()) or True
        self.assertTrue(line.run_job({"title": "x", "body": "x"}))
        self.assertEqual(rounds["n"], 2)
        self.assertEqual(shipped, ["good\n"])  # round 1's safe work shipped, not round 2's broken work
        self.assertIn("going back to round 1", (line.run_dir / "events.log").read_text())


class ReadableDecisions(unittest.TestCase):
    def test_a_bare_letter_becomes_the_option_text(self):
        from factory.pipeline import option_text
        opts = ["A: 400 Bad Request", "B: 422 Unprocessable Entity"]
        self.assertEqual(option_text("A", opts), "A: 400 Bad Request")
        self.assertEqual(option_text("Option B", opts), "B: 422 Unprocessable Entity")
        self.assertEqual(option_text("2", ["keep", "drop"]), "drop")
        self.assertEqual(option_text("Keep it pinned", opts), "Keep it pinned")


class ModelErrorsInPlainWords(unittest.TestCase):
    def test_wrong_token_is_explained(self):
        from factory import meter

        class Upstream(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(401); self.send_header("Content-Length", "2"); self.end_headers()
                self.wfile.write(b"{}")
        up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=up.serve_forever, daemon=True).start()
        state = State(Path(tempfile.mkdtemp()), STAGES)
        m = meter.start(f"http://127.0.0.1:{up.server_address[1]}/v1", "llm_wrong", state, 0)
        try:
            import urllib.request, urllib.error
            req = urllib.request.Request(f"http://127.0.0.1:{m.server_address[1]}/v1/chat/completions",
                                         data=b'{"model":"m","messages":[]}', headers={"Content-Type": "application/json"})
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req, timeout=10)
            self.assertEqual(ctx.exception.code, 401)
            self.assertIn("starting with llm_", (state.run_dir / "events.log").read_text())
        finally:
            m.shutdown(); up.shutdown()


class UiAndUxReviewers(unittest.TestCase):
    def test_can_be_turned_off(self):
        work = git_repo()
        line = make_line(work)
        line.cfg["design_review"] = False
        (work / "src" / "page.tsx").write_text("export const P = () => null;\n")
        def ask_json(*a, **k):
            raise AssertionError("no reviewer should run")
        line.ask_json = ask_json
        self.assertEqual(line.design_check({"ui_changes": ["new page"]}, work), (True, ""))

    def test_both_review_the_screens_at_the_same_time(self):
        import time as _t
        import factory.pipeline as pl
        work = git_repo()
        line = make_line(work)
        log_dir = work / "factory-logs" / "job"
        log_dir.mkdir(parents=True)
        (log_dir / "spec.md").write_text("spec")
        (work / "src" / "page.tsx").write_text("export const P = () => null;\n")
        line.snapshot_work()
        old = pl.run_qa
        pl.run_qa = lambda *a, **k: {"ok": True, "report": [], "notes": "", "browsers": ["chromium", "firefox", "webkit"]}
        spans = {}

        def ask_json(role, station, task, log_dir):
            start = _t.time(); _t.sleep(0.3)
            spans[role] = (start, _t.time())
            self.assertIn("chromium, firefox, webkit", task)
            return {"ok": role != "ux_reviewer",
                    "issues": ["src/page.tsx: delete has no confirmation"] if role == "ux_reviewer" else []}
        line.ask_json = ask_json
        try:
            ok, feedback = line.design_check({"ui_changes": ["new page"]}, log_dir)
        finally:
            pl.run_qa = old
        self.assertFalse(ok)
        self.assertIn("[UX] src/page.tsx: delete has no confirmation", feedback)
        a, b = spans["ui_reviewer"], spans["ux_reviewer"]
        self.assertLess(max(a[0], b[0]), min(a[1], b[1]))  # they overlapped
        self.assertTrue((log_dir / "design-review.json").exists())


class HungAgents(unittest.TestCase):
    def test_a_hung_command_is_stopped_early(self):
        import time as _t
        start = _t.time()
        code, out = run("sleep 60", Path("."), timeout=120, stop_if=lambda: "hung" if _t.time() - start > 1 else None)
        self.assertEqual(code, 125)
        self.assertIn("stopped: hung", out)
        self.assertLess(_t.time() - start, 15)

    def test_model_activity_resets_the_idle_clock(self):
        import time as _t
        from factory import meter
        meter.touch()
        self.assertLess(meter.idle_seconds(), 1)
        self.assertLess(meter.idle_seconds(since=_t.time() + 5), 0)  # a new agent's own start counts too

    def test_a_working_command_is_not_stopped(self):
        code, out = run("echo done", Path("."), timeout=30, stop_if=lambda: None)
        self.assertEqual((code, out.strip()), (0, "done"))


class CutOffReplies(unittest.TestCase):
    def test_a_reply_cut_off_mid_stream_still_ends(self):
        import socket, urllib.request
        from factory import meter

        class Upstream(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *a):
                pass

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                part = b'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
                self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part))
                self.wfile.flush()
                self.connection.shutdown(socket.SHUT_RDWR)  # the server dies mid-reply
        up = ThreadingHTTPServer(("127.0.0.1", 0), Upstream)
        threading.Thread(target=up.serve_forever, daemon=True).start()
        state = State(Path(tempfile.mkdtemp()), STAGES)
        m = meter.start(f"http://127.0.0.1:{up.server_address[1]}/v1", "llm_x", state, 0)
        try:
            req = urllib.request.Request(f"http://127.0.0.1:{m.server_address[1]}/v1/chat/completions",
                                         data=b'{"model":"m","stream":true,"messages":[]}',
                                         headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(req, timeout=15) as r:
                body = r.read()  # must finish, not hang
            self.assertIn(b"Hel", body)
            self.assertIn("cut off", (state.run_dir / "events.log").read_text())
        finally:
            m.shutdown(); up.shutdown()


class BackupModel(unittest.TestCase):
    def fake(self, status, seen):
        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                seen.append((body["model"], self.headers.get("Authorization")))
                out = json.dumps({"choices": [{"message": {"content": "ok"}}],
                                  "usage": {"prompt_tokens": 5, "completion_tokens": 1}}).encode()
                self.send_response(status); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(out))); self.end_headers(); self.wfile.write(out)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        return srv

    def ask(self, m):
        import urllib.request
        req = urllib.request.Request(f"http://127.0.0.1:{m.server_address[1]}/v1/chat/completions",
                                     data=b'{"model":"qwen3-coder-next","messages":[]}',
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status

    def test_a_failing_event_model_falls_back_and_stays_on_backup(self):
        from factory import meter
        old = meter.RETRY_WAIT
        meter.RETRY_WAIT = [0, 0, 0, 0]
        event_seen, backup_seen = [], []
        event, backup = self.fake(503, event_seen), self.fake(200, backup_seen)
        state = State(Path(tempfile.mkdtemp()), STAGES)
        m = meter.start(f"http://127.0.0.1:{event.server_address[1]}/v1", "llm_x", state, 0,
                        {"name": "OpenRouter", "base": f"http://127.0.0.1:{backup.server_address[1]}/v1",
                         "key": "sk-or-test", "model": "deepseek/deepseek-v4.1-flash"})
        try:
            self.assertEqual(self.ask(m), 200)
            self.assertEqual(backup_seen, [("deepseek/deepseek-v4.1-flash", "Bearer sk-or-test")])
            tries = len(event_seen)
            self.assertEqual(self.ask(m), 200)  # the breaker is open: straight to the backup
            self.assertEqual(len(event_seen), tries)
            self.assertIn("using OpenRouter for 10 min", (state.run_dir / "events.log").read_text())
            self.assertIn("deepseek/deepseek-v4.1-flash", state.snapshot()["usage"]["by_model"])
        finally:
            meter.RETRY_WAIT = old
            m.shutdown(); event.shutdown(); backup.shutdown()

    def test_a_healthy_event_model_is_used_first(self):
        from factory import meter
        event_seen, backup_seen = [], []
        event, backup = self.fake(200, event_seen), self.fake(200, backup_seen)
        state = State(Path(tempfile.mkdtemp()), STAGES)
        m = meter.start(f"http://127.0.0.1:{event.server_address[1]}/v1", "llm_x", state, 0,
                        {"name": "OpenRouter", "base": f"http://127.0.0.1:{backup.server_address[1]}/v1",
                         "key": "sk-or-test", "model": "deepseek/deepseek-v4.1-flash"})
        try:
            self.assertEqual(self.ask(m), 200)
            self.assertEqual(event_seen, [("qwen3-coder-next", "Bearer llm_x")])
            self.assertEqual(backup_seen, [])
        finally:
            m.shutdown(); event.shutdown(); backup.shutdown()


class ScreenForgetsStages(unittest.TestCase):
    def test_stages_are_sent_again_when_the_screen_asks(self):
        from factory.reporter import Reporter
        got, known = [], {"stages": False}

        class Floor(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                e = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                got.append(e["type"])
                if e["type"] == "pipeline":
                    known["stages"] = True
                ok = known["stages"]
                body = b'{"ok":true}' if ok else b'{"error":"invalid event","problems":["send your stages first"]}'
                self.send_response(202 if ok else 400); self.send_header("Content-Length", str(len(body)))
                self.end_headers(); self.wfile.write(body)
        srv = ThreadingHTTPServer(("127.0.0.1", 0), Floor)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            state = State(Path(tempfile.mkdtemp()), STAGES)
            r = Reporter(f"http://127.0.0.1:{srv.server_address[1]}/v1/events", "ft_x", state)
            self.assertEqual(r.heartbeat(), 202)
            self.assertEqual(got, ["heartbeat", "pipeline", "heartbeat"])
        finally:
            srv.shutdown()


class NpmTokenPlaceholders(unittest.TestCase):
    def test_placeholder_in_docs_is_fine_but_a_real_token_is_caught(self):
        from factory.repo import Repo
        work = git_repo()
        repo = Repo(work, {"name": "t", "email": "t@example.com"})
        (work / "README.md").write_text("Add this line:\n  //npm.example.com/:_authToken=<YOUR_TOKEN>\n"
                                        "or  //npm.example.com/:_authToken=${NPM_TOKEN}\n")
        self.assertEqual(repo.secret_scan(["README.md"]), [])
        (work / "README.md").write_text("//npm.example.com/:_authToken=abcd1234efgh5678ijkl\n")
        self.assertEqual(repo.secret_scan(["README.md"]), ["README.md: possible npm registry token"])


if __name__ == "__main__":
    unittest.main()
