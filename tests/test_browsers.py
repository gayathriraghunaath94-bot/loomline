"""The design check opens the app in every browser engine (Chromium, Firefox, WebKit) and carries on
without an engine that is not installed, instead of blaming the builder.

Run:  python3 -m unittest tests.test_browsers -v
"""
import socket
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from factory.design_qa import run_qa  # noqa: E402

FAKE_PLAYWRIGHT = """
const page = () => ({ on() {}, async goto() { return { status: () => 200 }; },
  async evaluate() { return { overflow: false, smallTargets: 0, noAlt: 0, unlabeled: 0, title: 't' }; },
  async screenshot() {}, async close() {} });
const engine = (ok) => ({ async launch() { if (!ok) throw new Error("Executable doesn't exist: run install");
  return { newPage: async () => page(), close: async () => {} }; } });
module.exports = { chromium: engine(true), firefox: engine(ENGINE_FIREFOX), webkit: engine(true) };
"""


def free_port() -> int:
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    return port


class Browsers(unittest.TestCase):
    def app(self, firefox_installed: bool) -> Path:
        app = Path(tempfile.mkdtemp())
        (app / "package.json").write_text('{"name": "app"}')
        pw = app / "node_modules" / "playwright"
        pw.mkdir(parents=True)
        (pw / "package.json").write_text('{"name": "playwright", "main": "index.js"}')
        (pw / "index.js").write_text(FAKE_PLAYWRIGHT.replace("ENGINE_FIREFOX", str(firefox_installed).lower()))
        return app

    def qa(self, app: Path) -> dict:
        port = free_port()
        return run_qa(app, Path(tempfile.mkdtemp()), f"python3 -m http.server {port}",
                      f"http://127.0.0.1:{port}", ["/"])

    def test_every_engine_is_checked(self):
        result = self.qa(self.app(firefox_installed=True))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["browsers"], ["chromium", "firefox", "webkit"])
        self.assertEqual(len(result["report"]), 6)  # 3 engines x phone and desktop

    def test_a_missing_engine_is_skipped_not_blamed(self):
        result = self.qa(self.app(firefox_installed=False))
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["browsers"], ["chromium", "webkit"])
        self.assertIn("firefox", result["skipped"])


if __name__ == "__main__":
    unittest.main()
