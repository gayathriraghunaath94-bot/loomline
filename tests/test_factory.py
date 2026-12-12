"""Checks for the parts that must never be wrong: reporting, metering, parsing, secret scan.

Run:  python3 -m unittest discover -s tests -v
"""
import json
import sys
import tempfile
import threading
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from factory import meter  # noqa: E402
from factory.config import STAGES  # noqa: E402
from factory.reporter import Reporter  # noqa: E402
from factory.repo import Repo, count_tests  # noqa: E402
from factory.state import State  # noqa: E402
from factory.util import extract_json  # noqa: E402


def serve(handler_cls):
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{server.server_address[1]}"


class FakeFloor(BaseHTTPRequestHandler):
    received = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeFloor.received.append({"path": self.path, "auth": self.headers["Authorization"], "body": body})
        out = b'{"ok":true}'
        self.send_response(202)
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class FakeLLM(BaseHTTPRequestHandler):
    seen_auth = []

    def log_message(self, *a):
        pass

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        FakeLLM.seen_auth.append(self.headers.get("Authorization"))
        if req.get("stream"):
            assert req["stream_options"]["include_usage"] is True
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            chunks = [{"choices": [{"delta": {"content": "O"}}]}, {"choices": [{"delta": {"content": "K"}}]},
                      {"choices": [], "usage": {"prompt_tokens": 30, "completion_tokens": 2}}]
            for c in chunks:
                self.wfile.write(f"data: {json.dumps(c)}\n\n".encode())
            self.wfile.write(b"data: [DONE]\n\n")
            return
        out = json.dumps({"choices": [{"message": {"content": "OK"}}],
                          "usage": {"prompt_tokens": 10, "completion_tokens": 3,
                                    "prompt_tokens_details": {"cached_tokens": 4}}}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class ReporterTest(unittest.TestCase):
    def setUp(self):
        FakeFloor.received.clear()
        self.server, self.url = serve(FakeFloor)
        self.state = State(Path(tempfile.mkdtemp()), STAGES)
        self.r = Reporter(self.url, "ft_test", self.state)

    def tearDown(self):
        self.server.shutdown()

    def test_pipeline_heartbeat_done(self):
        self.assertEqual(self.r.pipeline(), 202)
        self.state.add_usage("qwen3-coder", 100, 20)
        self.assertEqual(self.r.heartbeat(), 202)
        self.assertEqual(self.r.done("Shipped"), 202)
        kinds = [e["body"]["type"] for e in FakeFloor.received]
        self.assertEqual(kinds, ["pipeline", "heartbeat", "done"])
        first = FakeFloor.received[0]
        self.assertEqual(first["path"], "/v1/events")
        self.assertEqual(first["auth"], "Bearer ft_test")
        self.assertEqual(first["body"]["stages"], STAGES)
        hb = FakeFloor.received[1]["body"]
        self.assertEqual(hb["usage"]["by_model"][0]["input_tokens"], 100)
        self.assertIn(hb["status"], ("working", "blocked", "waiting_on_human"))

    def test_stage_change_sends_at_once(self):
        self.state.set(stage="build", now="building")
        self.assertEqual(FakeFloor.received[-1]["body"]["type"], "stage_change")
        self.assertEqual(FakeFloor.received[-1]["body"]["stage"], "build")

    def test_no_working_after_done(self):
        self.state.set(status="done")
        n = len(FakeFloor.received)
        self.assertIsNone(self.r.heartbeat())
        self.assertEqual(len(FakeFloor.received), n)

    def test_unreachable_server_never_raises(self):
        r = Reporter("http://127.0.0.1:9", "t", self.state)
        self.assertIsNone(r.heartbeat())

    def test_stages_fit_the_rules(self):
        self.assertTrue(1 <= len(STAGES) <= 20)
        self.assertEqual(len(set(STAGES)), len(STAGES))
        self.assertTrue(all(len(s) <= 30 for s in STAGES))


class MeterTest(unittest.TestCase):
    def setUp(self):
        self.up, self.up_url = serve(FakeLLM)
        self.state = State(Path(tempfile.mkdtemp()), STAGES)
        self.proxy = meter.start(self.up_url + "/v1", "secret-key", self.state, 0)
        self.base = f"http://127.0.0.1:{self.proxy.server_address[1]}/v1"

    def tearDown(self):
        self.proxy.shutdown()
        self.up.shutdown()

    def post(self, body):
        req = urllib.request.Request(self.base + "/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return r.read()

    def test_counts_plain_calls(self):
        out = json.loads(self.post({"model": "qwen3-coder", "messages": []}))
        self.assertEqual(out["choices"][0]["message"]["content"], "OK")
        m = self.state.snapshot()["usage"]["by_model"]["qwen3-coder"]
        self.assertEqual((m["input_tokens"], m["output_tokens"], m["cache_read_tokens"]), (10, 3, 4))
        self.assertEqual(FakeLLM.seen_auth[-1], "Bearer secret-key")

    def test_counts_streaming_calls(self):
        raw = self.post({"model": "qwen3-coder", "stream": True, "messages": []}).decode()
        self.assertIn("[DONE]", raw)
        u = self.state.snapshot()["usage"]
        self.assertEqual(u["by_model"]["qwen3-coder"]["input_tokens"], 30)
        self.assertEqual(u["llm_calls"], 1)


class ParsingTest(unittest.TestCase):
    def test_extract_json(self):
        self.assertEqual(extract_json('blah\n```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(extract_json('text {"ok": true, "issues": []} end'), {"ok": True, "issues": []})
        self.assertIsNone(extract_json("no json here"))

    def test_count_tests(self):
        vitest = " Test Files  2 passed (2)\n      Tests  3 failed | 41 passed (44)\n"
        self.assertEqual(count_tests(vitest), (41, 3))
        two_packages = "      Tests  10 passed (10)\n...\n      Tests  5 passed (5)\n"
        self.assertEqual(count_tests(two_packages), (15, 0))
        coloured = "\x1b[2m      Tests \x1b[22m \x1b[1m\x1b[32m3 passed\x1b[39m\x1b[22m\x1b[90m (3)\x1b[39m\n"
        self.assertEqual(count_tests(coloured), (3, 0))

    def test_secret_scan(self):
        d = Path(tempfile.mkdtemp())
        (d / "a.ts").write_text('const k = "sk-abcdefghijklmnopqrstuvwxyz123";')
        (d / "b.ts").write_text("export const ok = 1;")
        found = Repo(d, {"name": "x", "email": "y"}).secret_scan(["a.ts", "b.ts"])
        self.assertEqual(len(found), 1)
        self.assertIn("a.ts", found[0])


if __name__ == "__main__":
    unittest.main()
