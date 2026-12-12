"""End-to-end check of the real harness: factory agent runner -> OpenCode -> meter -> a fake model.

Proves, without any real model or token, that OpenCode accepts the config the factory writes,
runs unattended, sends its calls through the meter, and that the tokens are counted.
Skipped when OpenCode is not installed.

Run:  python3 -m unittest tests.test_opencode_chain -v
"""
import json
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from factory import meter  # noqa: E402
from factory.agents import AgentRunner  # noqa: E402
from factory.config import DEFAULTS, STAGES  # noqa: E402
from factory.state import State  # noqa: E402


class FakeModel(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        out = json.dumps({"data": [{"id": "qwen3-coder", "object": "model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        base = {"id": "c1", "object": "chat.completion.chunk", "created": int(time.time()), "model": req.get("model")}
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.end_headers()
        for c in ({"choices": [{"index": 0, "delta": {"role": "assistant", "content": "LOOMLINE-OK"}, "finish_reason": None}]},
                  {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
                  {"choices": [], "usage": {"prompt_tokens": 1000, "completion_tokens": 7, "total_tokens": 1007}}):
            self.wfile.write(f"data: {json.dumps({**base, **c})}\n\n".encode())
            self.wfile.flush()
        self.wfile.write(b"data: [DONE]\n\n")


@unittest.skipUnless(shutil.which("opencode"), "OpenCode is not installed")
class OpenCodeChainTest(unittest.TestCase):
    def test_agent_call_goes_through_meter(self):
        work = Path(tempfile.mkdtemp())
        subprocess.run(["git", "init", "-q"], cwd=work, check=True)
        up = ThreadingHTTPServer(("127.0.0.1", 0), FakeModel)
        threading.Thread(target=up.serve_forever, daemon=True).start()
        state = State(work / ".loomline-run", STAGES)
        port = 18899
        proxy = meter.start(f"http://127.0.0.1:{up.server_address[1]}/v1", "test-key", state, port)
        try:
            cfg = json.loads(json.dumps(DEFAULTS))
            cfg.update(workspace=str(work), meter_port=port, agent_timeout_sec=240)
            reply = AgentRunner(cfg, state).call("scribe", "test", "Reply with the word OK.", work, work / "logs")
            self.assertIn("LOOMLINE-OK", reply)
            usage = state.snapshot()["usage"]
            self.assertGreaterEqual(usage["llm_calls"], 1)
            self.assertGreaterEqual(usage["by_model"]["qwen3-coder-next"]["input_tokens"], 1000)
            self.assertTrue(list((work / "logs").glob("*.prompt.md")))
            excluded = (work / ".git" / "info" / "exclude").read_text()
            self.assertIn("opencode.json", excluded)
        finally:
            proxy.shutdown()
            up.shutdown()


if __name__ == "__main__":
    unittest.main()
