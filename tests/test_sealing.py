"""Sealed acceptance tests must never replace or remove the app's own tests (a broken existing test costs points).

Run:  python3 -m unittest tests.test_sealing -v
"""
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from factory.config import STAGES  # noqa: E402
from factory.pipeline import Line  # noqa: E402
from factory.repo import Repo  # noqa: E402
from factory.state import State  # noqa: E402

ORIGINAL = 'it("existing", () => {});\n'
ADDED = 'it("new acceptance", () => {});\n'


def git(cwd, *args):
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


class SealingTest(unittest.TestCase):
    def make_line(self, test_author):
        work = Path(tempfile.mkdtemp())
        git(work, "init", "-q")
        (work / "src").mkdir()
        (work / "src" / "app.test.ts").write_text(ORIGINAL)
        git(work, "add", ".")
        git(work, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "start")
        line = SimpleNamespace(
            repo=Repo(work, {"name": "t", "email": "t@example.com"}),
            state=State(Path(tempfile.mkdtemp()), STAGES),
            agents=SimpleNamespace(call=lambda *a, **k: test_author(work)),
        )
        line.stage = lambda name, now: None
        line.clean_tree = lambda: Line.clean_tree(line)
        (work / "logs").mkdir()
        (work / "logs" / "spec.md").write_text("spec")
        return line, work

    def seal(self, line, work):
        sealed_dir = work.parent / (work.name + "-sealed")
        sealed = Line.seal_tests(line, {}, work / "logs", sealed_dir)
        return sealed, sealed_dir

    def test_edit_of_existing_test_file_is_sealed_as_new_file(self):
        def author(work):
            (work / "src" / "app.test.ts").write_text(ORIGINAL + ADDED)
        line, work = self.make_line(author)
        sealed, sealed_dir = self.seal(line, work)
        self.assertEqual(sealed, ["src/app.acceptance.test.ts"])
        self.assertEqual((work / "src" / "app.test.ts").read_text(), ORIGINAL)  # original untouched
        self.assertFalse((work / "src" / "app.acceptance.test.ts").exists())  # sealed away from the builder

        Line._unseal(line, sealed, sealed_dir)
        self.assertEqual((work / "src" / "app.test.ts").read_text(), ORIGINAL)
        self.assertIn("new acceptance", (work / "src" / "app.acceptance.test.ts").read_text())
        Line._reseal(line, sealed)
        self.assertEqual((work / "src" / "app.test.ts").read_text(), ORIGINAL)
        self.assertFalse((work / "src" / "app.acceptance.test.ts").exists())

    def test_new_test_file_is_sealed_as_is(self):
        def author(work):
            (work / "src" / "notes.acceptance.test.ts").write_text(ADDED)
        line, work = self.make_line(author)
        sealed, _ = self.seal(line, work)
        self.assertEqual(sealed, ["src/notes.acceptance.test.ts"])
        self.assertEqual((work / "src" / "app.test.ts").read_text(), ORIGINAL)

    def test_edit_of_an_earlier_acceptance_file_gets_a_clean_name(self):
        def author(work):
            (work / "src" / "app.test.ts").write_text(ORIGINAL + ADDED)
        line, work = self.make_line(author)
        (work / "src" / "app.acceptance.test.ts").write_text(ORIGINAL)  # from an earlier job
        git(work, "add", "."); git(work, "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "earlier")
        (work / "src" / "app.acceptance.test.ts").write_text(ORIGINAL + ADDED)
        line.agents = SimpleNamespace(call=lambda *a, **k: (work / "src" / "app.acceptance.test.ts").write_text(ORIGINAL + ADDED))
        sealed, _ = self.seal(line, work)
        self.assertEqual(sealed, ["src/app-2.acceptance.test.ts"])
        self.assertEqual((work / "src" / "app.acceptance.test.ts").read_text(), ORIGINAL)


if __name__ == "__main__":
    unittest.main()
