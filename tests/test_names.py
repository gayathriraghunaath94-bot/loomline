"""Nothing the factory publishes may carry this machine's folder names or a banned word.

Run:  python3 -m unittest tests.test_names -v
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from factory import util  # noqa: E402
from factory.config import STAGES  # noqa: E402
from factory.pipeline import Line  # noqa: E402
from factory.repo import Repo  # noqa: E402
from factory.state import State  # noqa: E402

WORD = "acmecorp"  # stands in for a banned word; the real list is git-ignored


class NamesTest(unittest.TestCase):
    def setUp(self):
        self._words = util.banned_words
        util.banned_words = lambda: [WORD]

    def tearDown(self):
        util.banned_words = self._words

    def test_scrub_removes_paths_and_words(self):
        work = Path(tempfile.mkdtemp())
        text = f"cd {work}/apps/api\n{util.HOME}/x\n/Users/someone/y\nbuilt for AcmeCorp\n{util.ROOT}/agents"
        out = util.scrub(text, work)
        self.assertIn("cd ./apps/api", out)
        self.assertNotIn(util.HOME, out)
        self.assertNotIn("/Users/", out)
        self.assertNotIn("acmecorp", out.lower())
        self.assertIn("<factory>/agents", out)

    def test_state_scrubs_big_screen_text(self):
        state = State(Path(tempfile.mkdtemp()), STAGES)
        state.set(now=f"Working in {util.HOME}/app for {WORD}")
        snap = state.snapshot()
        self.assertNotIn(util.HOME, snap["now"])
        self.assertNotIn(WORD, snap["now"].lower())
        self.assertNotIn(WORD, (state.run_dir / "events.log").read_text().lower())

    def test_name_guard_before_commit(self):
        work = Path(tempfile.mkdtemp())
        subprocess.run(["git", "init", "-q"], cwd=work, check=True)
        (work / "factory-logs" / "job").mkdir(parents=True)
        (work / "factory-logs" / "job" / "01.reply.md").write_text(f"ran in {work}/src for {WORD}")
        (work / "src").mkdir()
        (work / "src" / "app.ts").write_text(f'import x from "{WORD}-ui";\nconst p = "{util.HOME}";\n')
        (work / "shot.png").write_bytes(b"\x89PNG\x00\xff\xfe")
        line = SimpleNamespace(repo=Repo(work, {"name": "t", "email": "t@example.com"}),
                               state=State(Path(tempfile.mkdtemp()), STAGES))
        self.assertEqual(Line.name_guard(line), 2)
        log = (work / "factory-logs" / "job" / "01.reply.md").read_text()
        self.assertEqual(log, "ran in ./src for [name removed]")
        code = (work / "src" / "app.ts").read_text()
        self.assertIn(f'"{WORD}-ui"', code)  # the app's own imports are left alone
        self.assertNotIn(util.HOME, code)  # but never a machine path


if __name__ == "__main__":
    unittest.main()
